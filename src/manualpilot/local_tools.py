"""Offline tools only: no model clients, networking, gold labels or corpus writes."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from functools import wraps
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from typing import Any

import yaml
from rank_bm25 import BM25Okapi


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path: Path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def cached_tool(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._cache_lock:
            return method(self, *args, **kwargs)
    return locked


class LocalManualTools:
    def __init__(self, workspace: Path | None, upload_root: Path | None = None, *, data_dir: Path | None = None):
        self._cache_lock = threading.RLock()
        if workspace is None:
            if data_dir is None:
                raise ValueError("Standalone mode requires an explicit data directory")
            from .runtime import application_config, bind_data_directory, RESOURCES
            self.config, provenance = application_config()
            self.state_dir = bind_data_directory(data_dir, provenance)
            self.workspace = self.state_dir  # Child process working directory; never a guessed paper path.
            self.profile = "standalone"
            self.tokenizer_cache = RESOURCES / "tokenizer"
            self.manifests = {}
        else:
            self.workspace = workspace.resolve()
            self.state_dir = (data_dir or self.workspace / "manualpilot/_local").resolve()
            self.profile = "research"
            config_path = self.workspace / "configs/baseline.yaml"
            lock_path = self.workspace / "configs/baseline.lock.json"
            self.config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            pinned_python = self.workspace / self.config["environment"]["python_executable"]
            check = subprocess.run(
                [str(pinned_python), str(self.workspace / "scripts/verify_baseline.py")],
                cwd=self.workspace, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
            if check.returncode:
                raise RuntimeError("Frozen baseline verification failed; stop without modifying it.\n"
                                   + check.stdout + check.stderr)
            verification = json.loads(check.stdout)
            if not verification.get("passed"):
                raise RuntimeError("Frozen baseline verification did not pass")
            provenance = {"baseline_id": self.config["baseline_id"],
                          "baseline_yaml_sha256": sha256(config_path), "baseline_lock_sha256": sha256(lock_path),
                          "baseline_verified": True, "configuration_verified": True, "profile": "research"}
            self.manifests = {d["doc_id"]: d for d in json.loads(
                (self.workspace / self.config["corpus"]["manifest"]).read_text(encoding="utf-8"))}
            self.tokenizer_cache = (self.workspace / "phase3_evidence_20261010/.venv/Lib/site-packages/"
                                    "llama_index/core/_static/tiktoken_cache")
        retrieval = self.config["retrieval"]
        if retrieval["method"] != "BM25" or retrieval["scope"] != "known_manual":
            raise RuntimeError("Stage 1 supports the frozen BM25/known_manual arm only")
        self.pattern = re.compile(retrieval["bm25"]["lexical_regex"])
        self.provenance = {
            **provenance,
            "application_tools_sha256": sha256(Path(__file__)),
            "mode": "offline_tool_inspection_not_paper_evaluation",
            "retrieval_method": "BM25", "scope": "known_manual",
            "candidate_limit": retrieval["top_k"],
            "bm25": retrieval["bm25"],
            "paid_api_calls": 0, "gold_labels_loaded": False,
            "generation_executed": False, "packing_executed": False,
            "corpus_modified": False,
        }
        self._documents: dict[str, tuple[dict[int, dict], list[dict], BM25Okapi]] = {}
        self._metadata_loaded = False
        self._metadata_index = None
        self._page_metadata_cache = {}
        from .uploads import UploadStore, UploadedLibrary
        self.upload_store = UploadStore(upload_root or self.state_dir / "uploads")
        self.upload_library = UploadedLibrary(self.upload_store, self.provenance)

    @classmethod
    def standalone(cls, data_dir: Path):
        return cls(None, data_dir=data_dir)

    @cached_tool
    def refresh_uploads(self):
        ready = self.upload_library.ready(skip_invalid=True)
        for key in [k for k in self.manifests if k.startswith("local_") and k not in ready]:
            self.manifests.pop(key, None)
            self._documents.pop(key, None)
            self._page_metadata_cache = {k: v for k, v in self._page_metadata_cache.items() if k[0] != key}
        for key, manifest in ready.items():
            if self.manifests.get(key, {}).get("index_manifest_sha256") != manifest["index_manifest_sha256"]:
                self._documents.pop(key, None)
                self._page_metadata_cache = {k: v for k, v in self._page_metadata_cache.items() if k[0] != key}
            self.manifests[key] = manifest

    def _lexical(self, text: str) -> list[str]:
        return self.pattern.findall(text.lower())

    @cached_tool
    def _load_document(self, document_id: str):
        if document_id.startswith("local_"):
            job = self.upload_store.load(document_id)
            if self.upload_store.is_archived(document_id):
                raise ValueError('Document is archived; restore it before retrieval')
            if job["status"] != "ready":
                raise ValueError("Uploaded document is not ready for retrieval")
            self.upload_library.manifest(job)  # Fail explicitly on the selected source's integrity drift.
            self.refresh_uploads()  # Also checks integrity before returning a cached document.
        if document_id not in self.manifests:
            raise ValueError(f"Unknown document_id: {document_id}")
        if document_id not in self._documents:
            corpus = self.config["corpus"]
            manifest = self.manifests[document_id]
            uploaded = manifest.get("origin") == "local_upload"
            base = Path(manifest["index_directory"]) if uploaded else self.workspace
            pages_path = base / ("pages.jsonl" if uploaded else corpus["pages"])
            chunks_path = base / ("chunks.jsonl" if uploaded else corpus["chunks"])
            pages = {p["page"]: p for p in rows(pages_path)
                     if p["doc_id"] == document_id}
            chunks = [c for c in rows(chunks_path)
                      if c["doc_id"] == document_id]
            if not pages or not chunks:
                raise ValueError(f"No indexed pages/chunks for {document_id}")
            for chunk in chunks:
                page = pages.get(chunk["page"])
                start, end = chunk["char_start"], chunk["char_end"]
                if (page is None or not 0 <= start < end <= len(page["text"])
                        or page["text"][start:end] != chunk["text"]):
                    raise RuntimeError(f"Source interval mismatch: {chunk['chunk_id']}")
            bm25 = self.config["retrieval"]["bm25"]
            terms = [self._lexical(c["text"]) for c in chunks]
            if uploaded and terms != json.loads((base / "bm25_terms.json").read_text(encoding="utf-8")):
                raise RuntimeError("Uploaded BM25 terms differ from source chunks")
            index = BM25Okapi(terms,
                              k1=bm25["k1"], b=bm25["b"])
            self._documents[document_id] = pages, chunks, index
        return self._documents[document_id]

    @cached_tool
    def list_manuals(self) -> list[dict[str, Any]]:
        self.refresh_uploads()
        return [{k: d.get(k) for k in ("doc_id", "title", "manufacturer", "pages", "origin", "warnings")}
                for d in list(self.manifests.values())]

    @cached_tool
    def document_provenance(self, document_id):
        self._load_document(document_id)
        manifest = self.manifests[document_id]
        return {k: manifest.get(k) for k in ("doc_id", "sha256", "origin", "index_manifest_sha256", "protocol_sha256")}

    @cached_tool
    def _get_metadata_index(self):
        if self.profile == "standalone":
            return None  # Uploaded metadata is stored with each document, never in the research sidecar.
        if not self._metadata_loaded:
            from .evidence_metadata import MetadataIndex
            base = self.workspace / "manualpilot/_local/metadata"
            pointer = base / "CURRENT.json"
            if pointer.is_file():
                folder = json.loads(pointer.read_text(encoding="utf-8"))["directory"]
                directory = (base / folder).resolve()
                if directory.parent != base.resolve():
                    raise RuntimeError("Metadata index pointer is outside its version directory")
                sources = {k: self.workspace / self.config["corpus"][k] for k in ("manifest", "pages", "chunks")}
                self._metadata_index = MetadataIndex(directory, self.provenance, sources)
            self._metadata_loaded = True
        return self._metadata_index

    @cached_tool
    def page_metadata(self, document_id, page):
        from .evidence_metadata import digest, extract_page
        pages, _, _ = self._load_document(document_id)
        if page not in pages:
            raise ValueError("Unknown physical PDF page")
        key = document_id, page
        if key not in self._page_metadata_cache:
            manifest = self.manifests[document_id]
            index = None if manifest.get("origin") == "local_upload" else self._get_metadata_index()
            if manifest.get("origin") == "local_upload":
                values = {v["page"]: v for v in rows(Path(manifest["index_directory"]) / "page_metadata.jsonl")}
                metadata = values[page]
                if metadata["page_text_sha256"] != digest(pages[page]["text"]):
                    raise RuntimeError("Uploaded metadata source mismatch")
                metadata.update(storage="uploaded_document_index", index_version=manifest["index_manifest_sha256"])
            elif index:
                metadata = index.page(document_id, page, digest(pages[page]["text"]))
                metadata.update(storage="versioned_index", index_version=index.directory.name)
            else:
                metadata = {**extract_page(document_id, page, pages[page]["text"]), "storage": "on_demand"}
            self._page_metadata_cache[key] = metadata
        return self._page_metadata_cache[key]

    @cached_tool
    def chunk_metadata(self, evidence_id):
        from .evidence_metadata import digest, extract_chunk
        # Chunk ID is not parsed as a path; locate it in the already indexed source document.
        document_id = evidence_id.split(":", 1)[0]
        _, chunks, _ = self._load_document(document_id)
        source = next((c for c in chunks if c["chunk_id"] == evidence_id), None)
        if source is None:
            raise ValueError("Unknown evidence ID")
        index = None if self.manifests[document_id].get("origin") == "local_upload" else self._get_metadata_index()
        value = index.chunk(evidence_id) if index else extract_chunk(source, self.page_metadata(document_id, source["page"]))
        if value["chunk_text_sha256"] != digest(source["text"]):
            raise RuntimeError("Chunk metadata source mismatch")
        return value

    @cached_tool
    def lookup_models(self, document_id):
        if document_id.startswith("local_"):
            self.refresh_uploads()
        if document_id not in self.manifests:
            raise ValueError("Unknown document")
        if self.manifests[document_id].get("origin") == "local_upload":
            return {"document_id": document_id, "index_available": True, "models": [], "locations": [],
                    "source": "No certified model-heading adapter for uploaded documents", "semantic_applicability_verified": False}
        index = self._get_metadata_index()
        if index is None:
            return {"document_id": document_id, "index_available": False, "models": [], "locations": []}
        return {**index.models(document_id), "index_available": True, "index_version": index.directory.name}

    def metadata_info(self):
        index = self._get_metadata_index()
        if index is None:
            return {"available": False, "mode": "on_demand_extraction"}
        return {"available": True, "index_version": index.directory.name,
                **{k: index.manifest[k] for k in ("parser_id", "database_sha256", "page_count", "chunk_count")}}

    def search_manuals(self, query: str, document_id: str) -> dict[str, Any]:
        terms = self._lexical(query)
        if not terms:
            raise ValueError("Query has no searchable terms for the frozen English tokenizer")
        _, chunks, index = self._load_document(document_id)
        scores = index.get_scores(terms)
        # Stable corpus-order ties, as with the frozen engine's stable argsort.
        order = sorted(range(len(chunks)), key=lambda i: (-float(scores[i]), i))
        top = order[:self.config["retrieval"]["top_k"]]
        results = []
        for rank, i in enumerate(top, 1):
            c = chunks[i]
            results.append({
                "evidence_id": c["chunk_id"], "document_id": c["doc_id"],
                "page": c["page"], "char_start": c["char_start"],
                "char_end": c["char_end"], "text": c["text"],
                "rank": rank, "score": float(scores[i]),
                "source_text_verified": True,
            })
        return {"query": query, "document_id": document_id, "results": results,
                "answer_support_assessed": False,
                "note": "Retrieval scores do not establish answerability or model attribution."}

    def read_page(self, document_id: str, page: int) -> dict[str, Any]:
        pages, _, _ = self._load_document(document_id)
        if page not in pages:
            raise ValueError(f"PDF page {page} does not exist in {document_id}")
        source = pages[page]
        manifest = self.manifests[document_id]
        pdf_path = Path(manifest["pdf_path"])
        return {
            "document_id": document_id, "page": page,
            "page_numbering": "one_based_physical_pdf_page_not_printed_page_label",
            "text": source["text"],
            "text_sha256": hashlib.sha256(source["text"].encode("utf-8")).hexdigest(),
            "pdf_path": str(pdf_path), "pdf_exists": pdf_path.is_file(),
            "source_url": manifest.get("pdf_url"),
            "pdf_expected_sha256": manifest.get("sha256"),
            "pdf_hash_checked": False,
            "pdf_highlight_coordinates_available": False,
        }


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, help="Explicit research workspace; verification failures never fall back")
    parser.add_argument("--data-dir", type=Path, default=Path.cwd() / ".manualpilot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("manuals")
    search = commands.add_parser("search")
    search.add_argument("--document", required=True)
    search.add_argument("--query", required=True)
    page = commands.add_parser("page")
    page.add_argument("--document", required=True)
    page.add_argument("--page", required=True, type=int)
    metadata = commands.add_parser("metadata", help="Inspect source-located page metadata")
    metadata.add_argument("--document", required=True)
    metadata.add_argument("--page", required=True, type=int)
    models = commands.add_parser("models", help="List explicit model heading observations")
    models.add_argument("--document", required=True)
    answer = commands.add_parser("answer", help="Offline by default; --live makes one model request")
    answer.add_argument("--document", required=True)
    answer.add_argument("--query", required=True)
    mode = answer.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="Use a source-excerpt fixture, not a model answer")
    mode.add_argument("--response-file", type=Path, help="Validate a saved answer object")
    mode.add_argument("--live", action="store_true", help="Make one potentially billable DeepSeek request")
    answer.add_argument("--output", type=Path, help="Save a run without overwriting an existing file")
    args = parser.parse_args(argv)
    try:
        tools = LocalManualTools(args.workspace) if args.workspace else LocalManualTools.standalone(args.data_dir)
        if args.command == "manuals":
            result = tools.list_manuals()
        elif args.command == "search":
            result = tools.search_manuals(args.query, args.document)
        elif args.command == "page":
            result = tools.read_page(args.document, args.page)
        elif args.command == "metadata":
            result = tools.page_metadata(args.document, args.page)
        elif args.command == "models":
            result = tools.lookup_models(args.document)
        else:
            from .qa_pipeline import OfflineQA
            pipeline = OfflineQA(tools)
            client = None
            if args.live:
                if not args.output:
                    raise ValueError("--live requires --output to preserve the run and usage")
                from .model_client import DeepSeekClient
                client = DeepSeekClient()
            with ExitStack() as stack:
                out = None
                if args.output:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    # Reserve the output before any potentially billable request.
                    out = stack.enter_context(args.output.open("x", encoding="utf-8"))
                try:
                    result = pipeline.run(args.query, args.document, mock=args.mock,
                                          response_path=args.response_file, client=client)
                except Exception:
                    if out:
                        json.dump({"status": "interrupted_or_failed", "usage": None}, out)
                    raise
                if out:
                    json.dump(result, out, ensure_ascii=False, indent=2)
                    out.write("\n")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if result.get("validation", {}).get("contract_passed") is False:
                raise SystemExit(2)
            return
        print(json.dumps({"provenance": tools.provenance, "data": result},
                         ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()

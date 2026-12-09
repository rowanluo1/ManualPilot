"""Isolated PDF extraction process; never imports or calls a model client."""
import json
from pathlib import Path
import re
import sys

from .evidence_metadata import digest, extract_page, rules_fingerprint
from .uploads import UploadStore, file_sha, write_json


class IngestionError(ValueError):
    pass


def page_chunks(document_id, page, text, settings):
    words = list(re.finditer(r"\S+", text))
    stride, size, minimum = (settings[k] for k in ("stride_words", "size_words", "minimum_remaining_words"))
    for start in range(0, len(words), stride):
        if len(words) - start < minimum:
            break
        lo, hi = words[start].start(), words[min(start + size - 1, len(words) - 1)].end()
        yield {"chunk_id": f"{document_id}:p{page}:c{start // stride}", "doc_id": document_id,
               "page": page, "char_start": lo, "char_end": hi, "text": text[lo:hi]}


def extract(source, directory, protocol):
    import pymupdf
    from rank_bm25 import BM25Okapi
    doc_id = protocol["document_id"]
    if file_sha(source) != protocol["source_sha256"]:
        raise IngestionError("Source PDF checksum changed")
    if rules_fingerprint() != protocol["parser_fingerprint"]:
        raise IngestionError("Metadata rules changed during ingestion")
    limits, settings = protocol["limits"], protocol["chunking"]
    lexical = re.compile(protocol["retrieval"]["bm25"]["lexical_regex"])
    all_terms, empty_pages, chunk_count, total_chars = [], [], 0, 0
    with pymupdf.open(source) as pdf:
        if not pdf.is_pdf:
            raise IngestionError("File is not a PDF")
        if pdf.needs_pass:
            raise IngestionError("Encrypted PDFs require an unlocked copy")
        page_count = len(pdf)
        if not 1 <= page_count <= limits["max_pages"]:
            raise IngestionError("PDF exceeds the 1500-page limit or has no pages")
        with (directory / "pages.jsonl").open("x", encoding="utf-8") as pages, \
             (directory / "chunks.jsonl").open("x", encoding="utf-8") as chunks, \
             (directory / "page_metadata.jsonl").open("x", encoding="utf-8") as metadata:
            def emit(stream, value):
                stream.write(json.dumps(value, ensure_ascii=False) + "\n")
            for number, page in enumerate(pdf, 1):
                text = page.get_text("text", sort=True)
                total_chars += len(text)
                if len(text) > limits["max_page_chars"] or total_chars > limits["max_total_chars"]:
                    raise IngestionError("Extracted PDF text exceeds local limits")
                if not text.strip():
                    empty_pages.append(number)
                emit(pages, {"doc_id": doc_id, "page": number, "text": text, "text_sha256": digest(text)})
                emit(metadata, extract_page(doc_id, number, text))
                for chunk in page_chunks(doc_id, number, text, settings):
                    emit(chunks, chunk)
                    all_terms.append(lexical.findall(chunk["text"].lower()))
                    chunk_count += 1
    # Do not mark an image-only/short/unsearchable file as searchable. No silent OCR or translation.
    if not all_terms or not any(all_terms):
        write_json(directory / "result.json", {"status": "needs_ocr_or_text", "error":
                   "No searchable 15-word units; supply a text PDF or OCR it first"})
        return
    bm25 = protocol["retrieval"]["bm25"]
    BM25Okapi(all_terms, k1=bm25["k1"], b=bm25["b"])  # Validate the local index before publication.
    write_json(directory / "bm25_terms.json", all_terms)
    artifacts = {name: file_sha(directory / name) for name in
                 ("pages.jsonl", "chunks.jsonl", "page_metadata.jsonl", "bm25_terms.json")}
    write_json(directory / "manifest.json", {
        "doc_id": doc_id, "title": protocol["filename"], "manufacturer": "user_supplied_unverified",
        "sha256": protocol["source_sha256"], "pages": page_count, "chunks": chunk_count,
        "baseline": protocol["baseline"], "parser_fingerprint": protocol["parser_fingerprint"],
        "artifacts": artifacts, "empty_text_pages": empty_pages,
        "warnings": (["Some pages have no text; image-only content is not indexed"] if empty_pages else []),
        "extraction": "PyMuPDF get_text(text, sort=True)", "pymupdf_version": pymupdf.VersionBind,
        "protocol_sha256": file_sha(directory / "protocol.json"), "api_calls": 0,
        "semantic_applicability_verified": False, "paper_evaluation": False})
    write_json(directory / "result.json", {"status": "ready"})


def main():
    workspace, root, doc_id, attempt, profile = sys.argv[1:]
    store = UploadStore(root)
    job = store.load(doc_id)
    if job["attempt"] != attempt:
        raise RuntimeError("Stale ingestion attempt")
    directory = store.attempt_dir(job)
    protocol = json.loads((directory / "protocol.json").read_text(encoding="utf-8"))
    try:
        from .local_tools import LocalManualTools
        if profile not in {"research", "standalone"}:
            raise IngestionError("Unknown runtime profile")
        tools = LocalManualTools(None if profile == "standalone" else Path(workspace),
                                 upload_root=Path(root), data_dir=Path(workspace) if profile == "standalone" else None)
        for key in ("baseline_id", "baseline_yaml_sha256", "baseline_lock_sha256"):
            if protocol["baseline"][key] != tools.provenance[key]:
                raise IngestionError("Baseline changed during ingestion")
        if protocol["chunking"] != tools.config["chunking"] or protocol["retrieval"] != tools.config["retrieval"]:
            raise IngestionError("Ingestion settings differ from verified baseline")
        def deny_network(event, args):
            if event in {"socket.connect", "socket.getaddrinfo"}:
                raise RuntimeError("PDF ingestion is offline")
        sys.addaudithook(deny_network)
        extract(store.directory(doc_id) / "source.pdf", directory, protocol)
    except Exception as exc:
        error = str(exc) if isinstance(exc, IngestionError) else "PDF parsing failed: " + type(exc).__name__
        if not (directory / "result.json").exists():
            write_json(directory / "result.json", {"status": "failed", "error": error})
        raise SystemExit(1)


if __name__ == "__main__":
    main()

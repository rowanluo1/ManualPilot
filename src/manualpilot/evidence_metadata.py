"""Source-located metadata candidates. No table reconstruction or semantic certification."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from .attribution import HEADING, MODEL, POLICY_ID

PARSER_ID = "page_source_metadata_v1"
SCHEMA_VERSION = 1
HEADER_HINT = re.compile(r"\b(specifications?|output\s+type|input\s+type|rated\s+data|electrical\s+data|operating\s+conditions)\b", re.I)
CONDITION_HINT = re.compile(r"\b(if|when|unless|except|derat\w*|ambient|temperature|cable)\b", re.I)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rules_fingerprint():
    root = Path(__file__).parent
    return hashlib.sha256((root / "evidence_metadata.py").read_bytes()
                          + (root / "attribution.py").read_bytes()).hexdigest()


def extract_page(document_id, page, text):
    heading_matches = list(HEADING.finditer(text[:1200])) if document_id == "brx" else []
    headings = [{"model": m.group(1).upper(), "char_start": m.start(1), "char_end": m.end(1),
                 "heading": m.group(0).strip()} for m in heading_matches]
    models = sorted({h["model"] for h in headings})
    scope = ("single_heading" if len(models) == 1 else "multiple_headings" if models else
             "unknown" if document_id == "brx" else "unsupported")
    headers, conditions = [], []
    position = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        stripped = body.strip()
        if stripped:
            start = position + len(body) - len(body.lstrip())
            anchor = {"char_start": start, "char_end": start + len(stripped), "text": stripped}
            if len(headers) < 32 and HEADER_HINT.search(stripped):
                headers.append(anchor)
            if len(conditions) < 32 and CONDITION_HINT.search(stripped):
                conditions.append(anchor)
        position += len(line)
    mentions = [{"model": m.group().upper(), "char_start": m.start(), "char_end": m.end()}
                for m in list(MODEL.finditer(text))[:64]] if document_id == "brx" else []
    return {"schema_version": SCHEMA_VERSION, "parser_id": PARSER_ID, "document_id": document_id,
            "page": page, "page_text_sha256": digest(text),
            "applicability": {"status": scope, "models": models, "heading_locations": headings,
                              "guard_policy_id": POLICY_ID, "semantic_applicability_verified": False},
            "model_mentions": mentions, "table_header_candidates": headers, "condition_candidates": conditions,
            "limits": {"header_candidates": 32, "condition_candidates": 32, "model_mentions": 64},
            "table_columns_reconstructed": False, "condition_parameter_relations_verified": False}


def extract_chunk(chunk, page_metadata):
    start, end = chunk["char_start"], chunk["char_end"]
    def overlapping(anchors):
        return [{**a, "fully_inside_chunk": start <= a["char_start"] and a["char_end"] <= end}
                for a in anchors if a["char_start"] < end and start < a["char_end"]]
    return {"schema_version": SCHEMA_VERSION, "parser_id": PARSER_ID, "evidence_id": chunk["chunk_id"],
            "document_id": chunk["doc_id"], "page": chunk["page"], "char_start": start, "char_end": end,
            "chunk_text_sha256": digest(chunk["text"]), "page_text_sha256": page_metadata["page_text_sha256"],
            "page_applicability": page_metadata["applicability"],
            "heading_inside_chunk": overlapping(page_metadata["applicability"]["heading_locations"]),
            "table_header_candidates": overlapping(page_metadata["table_header_candidates"]),
            "condition_candidates": overlapping(page_metadata["condition_candidates"]),
            "scope_note": "Applicability is a page-heading observation, not a certified chunk/value binding."}


class MetadataIndex:
    def __init__(self, directory, expected_provenance, source_paths):
        self.directory = Path(directory).resolve()
        self.manifest = json.loads((self.directory / "manifest.json").read_text(encoding="utf-8"))
        for key in ("baseline_id", "baseline_yaml_sha256", "baseline_lock_sha256"):
            if self.manifest["baseline"][key] != expected_provenance[key]:
                raise RuntimeError("Metadata baseline changed; build a new index version")
        if self.manifest["parser_fingerprint"] != rules_fingerprint():
            raise RuntimeError("Metadata extraction rules changed; build a new index version")
        for name, path in source_paths.items():
            actual = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            if actual != self.manifest["source_sha256"][name]:
                raise RuntimeError("Metadata source changed: " + name)
        self.database = self.directory / "metadata.sqlite3"
        if hashlib.sha256(self.database.read_bytes()).hexdigest() != self.manifest["database_sha256"]:
            raise RuntimeError("Metadata index checksum mismatch")

    def _query(self, sql, args):
        # Read-only connection; queries cannot accidentally change a versioned artifact.
        db = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def page(self, document_id, page, expected_text_sha256):
        rows = self._query("SELECT data FROM pages WHERE doc_id=? AND page=?", (document_id, page))
        if not rows:
            raise ValueError("Page metadata unavailable")
        metadata = json.loads(rows[0][0])
        if metadata["page_text_sha256"] != expected_text_sha256:
            raise RuntimeError("Page metadata source mismatch")
        return metadata

    def chunk(self, evidence_id):
        rows = self._query("SELECT data FROM chunks WHERE id=?", (evidence_id,))
        if not rows:
            raise ValueError("Chunk metadata unavailable")
        return json.loads(rows[0][0])

    def models(self, document_id):
        rows = self._query("SELECT model, page FROM models WHERE doc_id=? ORDER BY model, page", (document_id,))
        return {"document_id": document_id, "models": sorted({r[0] for r in rows}),
                "locations": [{"model": m, "page": p} for m, p in rows],
                "source": "explicit_page_headings_only", "semantic_applicability_verified": False}

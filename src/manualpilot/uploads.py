"""Local-only upload registry and bounded ingestion jobs. No model client or gold data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

MAX_BYTES = 25 * 1024 * 1024
LIMITS = {"max_pages": 1500, "max_page_chars": 500000, "max_total_chars": 20000000,
          "timeout_seconds": 180}
DOCUMENT_ID = re.compile(r"local_[0-9a-f]{64}\Z")


def storage_path(path):
    """Use Windows extended paths locally, preserving the same on-disk location and old layout."""
    value=Path(path).resolve()
    text=str(value)
    if os.name=='nt' and not text.startswith('\\\\?\\'):
        text='\\\\?\\UNC\\'+text[2:] if text.startswith('\\\\') else '\\\\?\\'+text
        return Path(text)
    return value


def file_sha(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


class UploadStore:
    def __init__(self, root):
        self.root = storage_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "incoming").mkdir(exist_ok=True)
        (self.root / "documents").mkdir(exist_ok=True)
        self.database = self.root / "uploads.sqlite3"
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, filename TEXT, sha256 TEXT, size INTEGER,
                status TEXT, attempt TEXT, error TEXT, created REAL, updated REAL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, id TEXT, time REAL, status TEXT, attempt TEXT, detail TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS archived (id TEXT PRIMARY KEY, archived_at REAL)")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def directory(self, document_id):
        if not DOCUMENT_ID.fullmatch(document_id):
            raise ValueError("Unknown uploaded document")
        path = self.root / "documents" / document_id
        if path.resolve().parent != (self.root / "documents").resolve():
            raise RuntimeError("Uploaded document path escaped local storage")
        return path

    def incoming(self):
        return self.root / "incoming" / (uuid4().hex + ".part")

    def accept(self, path, filename):
        path = storage_path(path)
        if path.parent != (self.root / "incoming").resolve():
            raise ValueError("Invalid upload temporary path")
        size = path.stat().st_size
        with path.open("rb") as stream:
            signature = stream.read(5)
        if not 5 <= size <= MAX_BYTES or signature != b"%PDF-":
            raise ValueError("Please upload a PDF no larger than 25 MiB")
        digest = file_sha(path)
        document_id = "local_" + digest
        # Filename is display text only; neither paths nor PDF metadata choose storage locations.
        filename = re.split(r"[/\\]", filename)[-1]
        filename = "".join(c for c in filename if ord(c) >= 32)[:160] or "uploaded.pdf"
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM jobs WHERE id=?", (document_id,)).fetchone()
            if old:
                path.unlink()  # Only this incomplete request-owned temporary file.
                return dict(old), False
            directory = self.directory(document_id)
            directory.mkdir(exist_ok=True)
            source = directory / "source.pdf"
            if source.exists():
                if file_sha(source) != digest:
                    raise RuntimeError("An existing source has changed; refusing overwrite")
                path.unlink()
            else:
                path.replace(source)
            stamp, attempt = time.time(), uuid4().hex
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
                       (document_id, filename, digest, size, "queued", attempt, None, stamp, stamp))
            db.execute("INSERT INTO events(id,time,status,attempt) VALUES (?,?,?,?)",
                       (document_id, stamp, "queued", attempt))
        return self.load(document_id), True

    def load(self, document_id):
        self.directory(document_id)
        with self.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (document_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown uploaded document")
        return dict(row)

    def list_jobs(self):
        with self.db() as db:
            return [{**dict(row),'archived':row['archived_at'] is not None} for row in db.execute(
                "SELECT jobs.*,archived.archived_at FROM jobs LEFT JOIN archived ON jobs.id=archived.id ORDER BY created DESC")]

    def is_archived(self, document_id):
        with self.db() as db:
            return db.execute("SELECT 1 FROM archived WHERE id=?",(document_id,)).fetchone() is not None

    def archive(self, document_id, archived):
        self.load(document_id)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT status,attempt FROM jobs WHERE id=?',(document_id,)).fetchone()
            if current['status'] in {'queued','processing'}:
                raise ValueError('Wait for PDF parsing to finish before archiving')
            if archived:
                db.execute('INSERT OR IGNORE INTO archived VALUES (?,?)',(document_id,time.time()))
            else:
                db.execute('DELETE FROM archived WHERE id=?',(document_id,))
            db.execute('INSERT INTO events(id,time,status,attempt,detail) VALUES (?,?,?,?,?)',
                       (document_id,time.time(),current['status'],current['attempt'],'archived' if archived else 'restored'))

    def update(self, document_id, attempt, status, error=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE jobs SET status=?,error=?,updated=? WHERE id=? AND attempt=?",
                                 (status, error, time.time(), document_id, attempt)).rowcount
            if changed:
                db.execute("INSERT INTO events(id,time,status,attempt,detail) VALUES (?,?,?,?,?)",
                           (document_id, time.time(), status, attempt, error))

    def retry(self, document_id):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM jobs WHERE id=?", (document_id,)).fetchone()
            if current is None:
                raise ValueError("Unknown uploaded document")
            if db.execute('SELECT 1 FROM archived WHERE id=?',(document_id,)).fetchone():
                raise ValueError('Restore the document before rebuilding its index')
            if current["status"] not in {"failed", "interrupted", "ready"}:
                raise ValueError("Only failed, interrupted or ready indexes can be explicitly rebuilt")
            attempt = uuid4().hex
            db.execute("UPDATE jobs SET status='queued',attempt=?,error=NULL,updated=? WHERE id=?",
                       (attempt, time.time(), document_id))
            db.execute("INSERT INTO events(id,time,status,attempt) VALUES (?,?,?,?)",
                       (document_id, time.time(), "queued", attempt))
        return self.load(document_id)

    def recover_interrupted(self):
        for job in self.list_jobs():
            if job["status"] in {"queued", "processing"}:
                self.update(job["id"], job["attempt"], "interrupted", "Parser stopped; explicit retry required")

    def attempt_dir(self, job):
        if not re.fullmatch(r"[0-9a-f]{32}", job["attempt"]):
            raise RuntimeError("Invalid ingestion attempt")
        return self.directory(job["id"]) / "attempts" / job["attempt"]


class UploadedLibrary:
    """Only ready, integrity-checked attempts are exposed to QA tools."""
    def __init__(self, store, provenance):
        self.store, self.provenance = store, provenance
        self._verified = {}
        self._lock = threading.RLock()

    def manifest(self, job):
        from .evidence_metadata import rules_fingerprint
        directory = self.store.attempt_dir(job)
        path = directory / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest["doc_id"] != job["id"] or manifest["sha256"] != job["sha256"]:
            raise RuntimeError("Uploaded document identity mismatch")
        for key in ("baseline_id", "baseline_yaml_sha256", "baseline_lock_sha256"):
            if manifest["baseline"][key] != self.provenance[key]:
                raise RuntimeError("Uploaded index baseline changed; explicit new ingestion required")
        if manifest["parser_fingerprint"] != rules_fingerprint():
            raise RuntimeError("Uploaded metadata rules changed; explicit new ingestion required")
        expected = {"pages.jsonl", "chunks.jsonl", "page_metadata.jsonl", "bm25_terms.json"}
        if set(manifest["artifacts"]) != expected:
            raise RuntimeError("Unexpected uploaded index artifacts")
        files = {name: directory / name for name in expected}
        files["protocol.json"] = directory / "protocol.json"
        files["source.pdf"] = self.store.directory(job["id"]) / "source.pdf"
        # Hash on first access and whenever a local file changes. This is local integrity, not a security boundary.
        stamp = tuple((name, p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns)
                      for name, p in sorted(files.items())) + ((file_sha(path),),)
        with self._lock:
            if self._verified.get(job["id"]) != stamp:
                for name, source in files.items():
                    target = (job["sha256"] if name == "source.pdf" else manifest["protocol_sha256"]
                              if name == "protocol.json" else manifest["artifacts"][name])
                    if file_sha(source) != target:
                        raise RuntimeError("Uploaded index/source checksum mismatch: " + name)
                self._verified[job["id"]] = stamp
        return {**manifest, "pdf_path": str(files["source.pdf"]), "index_directory": str(directory),
                "index_manifest_sha256": file_sha(path), "origin": "local_upload"}

    def ready(self, skip_invalid=False):
        values = {}
        for job in self.store.list_jobs():
            if job["status"] != "ready" or job.get('archived'):
                continue
            try:
                values[job["id"]] = self.manifest(job)
            except (RuntimeError, OSError, ValueError, KeyError):
                if not skip_invalid:
                    raise
                # The upload status endpoint still reports invalid; other manuals remain usable.
        return values


class IngestionManager:
    def __init__(self, tools, store):
        self.tools, self.store = tools, store
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-ingestion")
        self.pending = set()
        self.lock = threading.Lock()

    def submit(self, document_id):
        with self.lock:
            if document_id in self.pending:
                return
            self.pending.add(document_id)
        self.executor.submit(self._work, document_id)

    def retry(self, document_id):
        with self.lock:
            if document_id in self.pending:
                raise ValueError("Previous parser is still stopping; try again shortly")
            if len(self.pending) >= 4:
                raise ValueError("Wait for the current PDF jobs to finish")
            job = self.store.retry(document_id)
        self.submit(document_id)
        return job

    def _work(self, document_id):
        job = self.store.load(document_id)
        attempt = job["attempt"]
        try:
            if job["status"] != "queued":
                return
            self.store.update(document_id, attempt, "processing")
            directory = self.store.attempt_dir(job)
            directory.mkdir(parents=True, exist_ok=False)
            from .evidence_metadata import rules_fingerprint
            protocol = {"protocol_id": "manualpilot_local_pdf_v1", "attempt_id": attempt,
                        "created_unix": time.time(), "baseline": self.tools.provenance,
                        "document_id": document_id, "source_sha256": job["sha256"], "filename": job["filename"],
                        "chunking": self.tools.config["chunking"], "retrieval": self.tools.config["retrieval"],
                        "limits": LIMITS, "parser_fingerprint": rules_fingerprint(), "api_calls": 0,
                        "source_sha256_code": {p.name: file_sha(p) for p in Path(__file__).parent.glob("*.py")},
                        "scope": "User-supplied local document; separate from frozen paper corpus and evaluations"}
            write_json(directory / "protocol.json", protocol)
            env = os.environ.copy()
            for name in list(env):
                if name.endswith("API_KEY") or name.startswith("LANGSMITH_"):
                    env.pop(name)
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            env["LANGSMITH_TRACING"] = env["LANGCHAIN_TRACING_V2"] = "false"
            command = [sys.executable, "-m", "manualpilot.ingest_worker", str(self.tools.workspace),
                       str(self.store.root), document_id, attempt, self.tools.profile]
            with (directory / "worker.log").open("xb") as log:
                result = subprocess.run(command, cwd=self.tools.workspace, env=env, stdout=log, stderr=log,
                                        timeout=LIMITS["timeout_seconds"], check=False,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            outcome = json.loads((directory / "result.json").read_text(encoding="utf-8"))
            if result.returncode or outcome["status"] != "ready":
                self.store.update(document_id, attempt, outcome.get("status", "failed"), outcome.get("error", "Parser failed"))
                return
            # Validate all emitted files before committing the ready state.
            UploadedLibrary(self.store, self.tools.provenance).manifest(job)
            self.store.update(document_id, attempt, "ready")
        except subprocess.TimeoutExpired:
            self.store.update(document_id, attempt, "failed", "PDF parsing exceeded the 180-second limit")
        except Exception as exc:
            self.store.update(document_id, attempt, "failed", "Ingestion failed: " + type(exc).__name__)
        finally:
            with self.lock:
                self.pending.discard(document_id)

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)

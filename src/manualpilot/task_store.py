"""Single-service durable task snapshots and a persistent model-call cap."""
import json
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4


class TaskStore:
    def __init__(self, path: Path, call_limit=24):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, data TEXT NOT NULL, updated REAL)")
            db.execute("CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY, used INTEGER, cap INTEGER)")
            db.execute("INSERT OR IGNORE INTO budget VALUES (1, 0, ?)", (call_limit,))
            db.execute("CREATE TABLE IF NOT EXISTS call_groups (id TEXT PRIMARY KEY, reserved INTEGER, consumed INTEGER, closed INTEGER)")

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def create(self, document_id, question, strategy="rank", retrieval_ranking="bm25"):
        if retrieval_ranking not in {"bm25", "local_minilm"}:
            raise ValueError("Unknown retrieval ranking")
        if strategy not in {"rank", "minimal_repair", "guarded_repair"}:
            raise ValueError("Unknown assembly strategy")
        task = {"id": uuid4().hex, "document_id": document_id, "question": question,
                "retrieval_ranking": retrieval_ranking,
                "assembly_strategy": strategy, "call_limit": 10 if strategy in {"minimal_repair", "guarded_repair"} else 6,
                "status": "queued", "messages": [{"role": "user", "content": question}],
                "events": [], "calls": [], "candidates": [], "queries": [], "read_pages": [],
                "target_model": None, "call_attempts": 0, "answer": None, "error": None}
        self.save(task)
        return task

    def save(self, task):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO tasks VALUES (?, ?, ?)",
                       (task["id"], json.dumps(task, ensure_ascii=False), time.time()))

    def load(self, task_id):
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("Invalid task ID")
        with self.connect() as db:
            row = db.execute("SELECT data FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise KeyError(task_id)
        return json.loads(row[0])

    def list_tasks(self):
        with self.connect() as db:
            rows = db.execute("SELECT data FROM tasks ORDER BY updated DESC LIMIT 50").fetchall()
        return [{k: task.get(k) for k in ("id", "question", "status", "call_attempts", "evaluation_execution_mode", "fixture_title")}
                for task in (json.loads(r[0]) for r in rows)]

    def reserve_call(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            used, cap = db.execute("SELECT used, cap FROM budget WHERE id=1").fetchone()
            if used >= cap:
                raise RuntimeError("Development model-call cap reached")
            db.execute("UPDATE budget SET used=used+1 WHERE id=1")

    def document_is_active(self, document_id):
        with self.connect() as db:
            for row in db.execute('SELECT data FROM tasks'):
                task=json.loads(row[0])
                if task['document_id']==document_id and task['status'] in {'queued','running'}:
                    return True
        return False

    def reserve_group(self, group_id, count):
        """Hold a bounded comparison's capacity atomically without raising the cap."""
        if type(count) is not int or count <= 0:
            raise ValueError("Positive integer reservation required")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            used, cap = db.execute("SELECT used, cap FROM budget WHERE id=1").fetchone()
            if used + count > cap:
                raise RuntimeError("Insufficient capacity for the complete comparison")
            db.execute("INSERT INTO call_groups VALUES (?, ?, 0, 0)", (group_id, count))
            db.execute("UPDATE budget SET used=used+? WHERE id=1", (count,))

    def consume_group_call(self, group_id):
        # Count the attempt before transport; a crash never silently frees an uncertain call.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT reserved, consumed, closed FROM call_groups WHERE id=?", (group_id,)).fetchone()
            if not row or row[2] or row[1] >= row[0]:
                raise RuntimeError("Comparison reservation unavailable")
            db.execute("UPDATE call_groups SET consumed=consumed+1 WHERE id=?", (group_id,))

    def close_group(self, group_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT reserved, consumed, closed FROM call_groups WHERE id=?", (group_id,)).fetchone()
            if not row:
                raise ValueError("Unknown comparison reservation")
            if not row[2]:
                db.execute("UPDATE budget SET used=used-? WHERE id=1", (row[0] - row[1],))
                db.execute("UPDATE call_groups SET closed=1 WHERE id=?", (group_id,))

    def budget(self):
        with self.connect() as db:
            used, cap = db.execute("SELECT used, cap FROM budget WHERE id=1").fetchone()
        return {"used": used, "cap": cap}

    def recover_interrupted(self):
        # Never silently retry a request that may already have been billed.
        with self.connect() as db:
            rows = db.execute("SELECT data FROM tasks").fetchall()
        for row in rows:
            task = json.loads(row[0])
            if task["status"] in {"queued", "running"}:
                task["status"] = "interrupted"
                task["error"] = "Service stopped during execution; inspect and explicitly resume. Usage may be unknown."
                self.save(task)

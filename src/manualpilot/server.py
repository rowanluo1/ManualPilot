"""Local development workbench. Run on 127.0.0.1, one service process only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import math
import os
import json
import threading
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .agent import AgentEngine
from .local_tools import LocalManualTools
from .model_client import DeepSeekClient
from .task_store import TaskStore
from .uploads import IngestionManager, MAX_BYTES
from .runtime import RESOURCES

APP_DIR = Path(__file__).resolve().parents[2]


def public_task(task):
    result = {k: task.get(k) for k in ("id", "document_id", "question", "status", "messages", "clarification",
              "target_model", "call_attempts", "call_limit", "assembly_strategy", "retrieval_ranking", "local_reranker", "attribution_guard", "answer", "error", "events", "read_pages", "evaluation_execution_mode", "fixture_title", "fixture_notice")}
    result["usage"] = {key: sum((c.get("usage") or {}).get(key, 0) for c in task["calls"])
                       for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    result["usage_complete"] = all(isinstance(c.get("usage"), dict) for c in task["calls"])
    run = task.get("answer_run", {})
    result["evidence"] = run.get("assembly", {}).get("selected", task.get("candidates", []))
    result["validation"] = run.get("validation")
    result["assembly"] = {k: run.get("assembly", {}).get(k) for k in
                          ("strategy", "requested_strategy", "fallback_reason", "repair_incomplete",
                           "repair_events", "full_prompt_tokens_proxy", "budget", "assessment_skip_reason", "attribution_policy")}
    return result


class CreateTask(BaseModel):
    document_id: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=3000)
    strategy: Literal["rank", "minimal_repair", "guarded_repair"] = "rank"
    retrieval_ranking: Literal["bm25", "local_minilm"] = "bm25"


class ResumeTask(BaseModel):
    reply: str | None = Field(default=None, max_length=2000)


class LocateQuote(BaseModel):
    quote: str = Field(min_length=1,max_length=4000)
    char_start: int | None = Field(default=None,ge=0)
    char_end: int | None = Field(default=None,ge=1)


def create_app(engine=None, *, profile="research", data_dir=None, research_workspace=None, enable_live=False):
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="manualpilot")
    pending = set()
    scheduling_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(app):
        if app.state.engine is None:
            if profile == "standalone":
                tools = LocalManualTools.standalone(Path(data_dir or Path.cwd() / ".manualpilot"))
            elif profile == "research":
                tools = LocalManualTools(Path(research_workspace or APP_DIR.parent))
            else:
                raise RuntimeError("Unknown application profile")
            store = TaskStore(tools.state_dir / "tasks.sqlite3")
            store.recover_interrupted()
            allowed = tools.profile == "research" or enable_live
            client = DeepSeekClient() if allowed and os.environ.get("DEEPSEEK_API_KEY", "").strip() else None
            app.state.engine = AgentEngine(tools, store, client)
        upload_store = app.state.engine.tools.upload_store
        upload_store.recover_interrupted()
        app.state.ingestion = IngestionManager(app.state.engine.tools, upload_store)
        yield
        app.state.ingestion.close()
        executor.shutdown(wait=True, cancel_futures=True)
        from .local_reranker import close_worker
        close_worker()

    app = FastAPI(title="ManualPilot Development Workbench", lifespan=lifespan)
    app.state.engine = engine

    @app.exception_handler(RuntimeError)
    async def integrity_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        if request.method == "POST" and request.headers.get("origin"):
            origin = request.headers["origin"]
            if origin.rstrip("/") != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "Use this workbench's own page"}, status_code=403)
        return await call_next(request)

    def get_engine():
        return app.state.engine

    def load(task_id):
        try:
            return get_engine().store.load(task_id)
        except (ValueError, KeyError):
            raise HTTPException(404, "Task not found")

    def enqueue(task_id, reply=None):
        if get_engine().client is None:
            raise HTTPException(409, "Configure DEEPSEEK_API_KEY before starting live tasks")
        with scheduling_lock:
            if task_id in pending:
                raise HTTPException(409, "Task is already scheduled")
            pending.add(task_id)

        def work():
            try:
                get_engine().advance(task_id, reply)
            finally:
                with scheduling_lock:
                    pending.discard(task_id)

        executor.submit(work)

    @app.get("/")
    def home():
        return FileResponse(RESOURCES / "web/index.html")

    @app.get("/workbench")
    def workbench():
        return FileResponse(RESOURCES / "web/v1/index.html")

    @app.get("/workbench/assets/{filename}")
    def workbench_asset(filename: str):
        if filename not in {"styles.css", "icons.js", "app.js", "favicon.svg"}:
            raise HTTPException(404, "Asset not found")
        return FileResponse(RESOURCES / "web/v1" / filename)

    @app.get("/api/info")
    def info():
        from .local_reranker import status
        return {"manuals": get_engine().tools.list_manuals(), "budget": get_engine().store.budget(),
                "local_reranker": status(),
                "metadata": get_engine().tools.metadata_info(),
                "profile": get_engine().tools.profile,
                "live_enabled": get_engine().tools.profile == "research" or enable_live,
                "model_ready": get_engine().client is not None, "model": "deepseek-flash"}

    @app.get("/api/tasks")
    def tasks():
        return get_engine().store.list_tasks()

    @app.post("/api/tasks", status_code=202)
    def create(body: CreateTask):
        get_engine().tools.refresh_uploads()
        if body.document_id not in get_engine().tools.manifests:
            raise HTTPException(400, "Unknown document")
        if get_engine().client is None:
            raise HTTPException(409, "当前为离线模式；真实问答需显式启用并配置模型密钥。")
        if not body.question.strip():
            raise HTTPException(400, "Question must not be blank")
        if body.strategy == "guarded_repair" and body.document_id != "brx":
            raise HTTPException(400, "当前型号标题核验仅支持原 brx 手册，请选择排名装包或最小修补。")
        budget = get_engine().store.budget()
        if budget["used"] >= budget["cap"]:
            raise HTTPException(409, "开发调用配额已用完，可查看历史任务；本次没有发起模型调用。")
        if body.retrieval_ranking == 'local_minilm':
            from .local_reranker import status
            if not status()['available']:
                raise HTTPException(409, '本地重排模型尚未配置。')
        task = get_engine().store.create(body.document_id, body.question, body.strategy, body.retrieval_ranking)
        enqueue(task["id"])
        return {"id": task["id"]}

    @app.get("/api/tasks/{task_id}")
    def task(task_id: str):
        return public_task(load(task_id))

    @app.get('/api/tasks/{task_id}/export')
    def export_task(task_id: str):
        current=load(task_id)
        result={'export_schema':'manualpilot_task_public_v1','task':public_task(current),
                'source_document':current.get('source_document'),
                'limits':'Contains source excerpts and user messages; excludes raw provider responses and request descriptors. Citation presence does not certify semantic support.'}
        from fastapi.responses import Response
        return Response(json.dumps(result,ensure_ascii=False,indent=2),media_type='application/json',
                        headers={'Content-Disposition':f'attachment; filename="manualpilot_{task_id}.json"'})

    @app.post("/api/tasks/{task_id}/resume", status_code=202)
    def resume(task_id: str, body: ResumeTask):
        current = load(task_id)
        if current.get('evaluation_execution_mode')=='scripted_fixture':
            raise HTTPException(409,'脚本演示记录只读，不能作为真实模型任务继续。')
        if current["status"] not in {"waiting_user", "interrupted"}:
            raise HTTPException(409, "Task is not waiting or interrupted")
        if current["status"] == "waiting_user" and not (body.reply or "").strip():
            raise HTTPException(400, "Reply is required")
        try:
            get_engine().tools.document_provenance(current['document_id'])
        except ValueError as exc:
            raise HTTPException(409,str(exc))
        budget=get_engine().store.budget()
        if budget['used']>=budget['cap']:
            raise HTTPException(409,'开发调用配额已用完；任务仍保留原等待状态。')
        enqueue(task_id, body.reply)
        return {"id": task_id}

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: str):
        current = load(task_id)
        if current.get('evaluation_execution_mode')=='scripted_fixture':
            raise HTTPException(409,'脚本演示记录只读。')
        get_engine().cancelled.add(task_id)
        if current["status"] in {"queued", "waiting_user", "interrupted"}:
            current["status"] = "cancelled"
            get_engine().store.save(current)
        return {"id": task_id, "note": "In-flight requests may complete and consume tokens"}

    @app.get("/api/manuals/{document_id}/pdf")
    def pdf(document_id: str):
        get_engine().tools.refresh_uploads()
        manifest = get_engine().tools.manifests.get(document_id)
        if not manifest or not Path(manifest["pdf_path"]).is_file():
            raise HTTPException(404, "PDF not available")
        return FileResponse(manifest["pdf_path"], media_type="application/pdf",
                            content_disposition_type="inline")

    @app.get("/api/manuals/{document_id}/pages/{page}")
    def page(document_id: str, page: int):
        try:
            result = get_engine().tools.read_page(document_id, page)
            return {k: result[k] for k in ("document_id", "page", "text", "text_sha256")}
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/manuals/{document_id}/pages/{page}/metadata")
    def metadata(document_id: str, page: int):
        try:
            return get_engine().tools.page_metadata(document_id, page)
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    @app.post('/api/manuals/{document_id}/pages/{page}/locate')
    async def locate_quote(document_id: str, page: int, body: LocateQuote):
        # PDF operations stay on the event-loop thread, separate from the ingestion process.
        import pymupdf
        from .quote_locator import locate
        try:
            source=get_engine().tools.read_page(document_id,page)
            with pymupdf.open(source['pdf_path']) as pdf:
                if not 1<=page<=len(pdf):
                    raise HTTPException(404,'Invalid PDF page')
                result=locate(pdf[page-1],source['text'],body.quote,body.char_start,body.char_end)
            return {**result,'document_id':document_id,'page':page}
        except (ValueError,OSError) as exc:
            raise HTTPException(404,str(exc))

    @app.get("/api/manuals/{document_id}/models")
    def models(document_id: str):
        try:
            return get_engine().tools.lookup_models(document_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/manuals/{document_id}/search")
    def search(document_id: str, query: str = Query(min_length=1, max_length=500), ranking: Literal['bm25', 'local_minilm'] = 'bm25'):
        try:
            result = get_engine().tools.search_manuals(query, document_id)
            if ranking == 'local_minilm':
                from .local_reranker import rerank
                return rerank(result, query)
            return {**result, 'ranking': 'bm25'}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    def public_upload(job):
        value = {k: job[k] for k in ("id", "filename", "sha256", "size", "status", "attempt", "error", "updated")}
        value['archived']=get_engine().tools.upload_store.is_archived(job['id'])
        if job["status"] == "ready" and not value['archived']:
            try:
                manifest = get_engine().tools.upload_library.manifest(job)
                value.update({k: manifest[k] for k in ("pages", "chunks", "warnings", "empty_text_pages")})
            except (RuntimeError, OSError, KeyError, ValueError):
                value.update(status="invalid", error="索引或来源校验未通过，请显式重建索引。")
        return value

    @app.get("/api/uploads")
    def uploads():
        return [public_upload(job) for job in get_engine().tools.upload_store.list_jobs()]

    @app.get("/api/uploads/{document_id}")
    def upload_status(document_id: str):
        try:
            return public_upload(get_engine().tools.upload_store.load(document_id))
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    def archive_document(document_id,archived):
        try:
            # Refuse to hide a source while an Agent task is actively using it.
            if archived and get_engine().store.document_is_active(document_id):
                raise ValueError('Wait for the current investigation to finish')
            get_engine().tools.upload_store.archive(document_id,archived)
            get_engine().tools.refresh_uploads()
            return {'id':document_id,'archived':archived,'files_deleted':False}
        except ValueError as exc:
            raise HTTPException(409,str(exc))

    @app.post('/api/uploads/{document_id}/archive')
    def archive_upload(document_id:str):
        return archive_document(document_id,True)

    @app.post('/api/uploads/{document_id}/restore')
    def restore_upload(document_id:str):
        return archive_document(document_id,False)

    @app.post("/api/uploads", status_code=202)
    async def upload(request: Request, filename: str = Query(default="uploaded.pdf", max_length=200)):
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/pdf":
            raise HTTPException(415, "Only application/pdf is accepted")
        if len(app.state.ingestion.pending) >= 4:
            raise HTTPException(429, "Wait for the current PDF jobs to finish")
        length = request.headers.get("content-length")
        if length and (not length.isdigit() or int(length) > MAX_BYTES):
            raise HTTPException(413, "PDF must not exceed 25 MiB")
        store, size = get_engine().tools.upload_store, 0
        path = store.incoming()
        try:
            with path.open("xb") as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise HTTPException(413, "PDF must not exceed 25 MiB")
                    stream.write(chunk)
            job, created = store.accept(path, filename)
            if created:
                app.state.ingestion.submit(job["id"])
            return {**public_upload(job), "duplicate": not created}
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        finally:
            if path.exists():
                path.unlink()  # Request-owned incomplete upload, never a stored manual.

    @app.post("/api/uploads/{document_id}/retry", status_code=202)
    def retry_upload(document_id: str):
        try:
            job = app.state.ingestion.retry(document_id)
            return public_upload(job)
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.get("/api/manuals/{document_id}/pages/{page}/image")
    async def page_image(document_id: str, page: int):
        import pymupdf as fitz
        # Render only on the event-loop thread. Parsing runs in another process: PyMuPDF is not thread-safe.
        get_engine().tools.refresh_uploads()
        manifest = get_engine().tools.manifests.get(document_id)
        if not manifest or not Path(manifest["pdf_path"]).is_file():
            raise HTTPException(404, "PDF not available")
        with fitz.open(manifest["pdf_path"]) as pdf:
            if not 1 <= page <= len(pdf):
                raise HTTPException(404, "Invalid PDF page")
            # Render the unmodified source page; no text reconstruction or highlights.
            source = pdf[page - 1]
            area = source.rect.width * source.rect.height
            if not math.isfinite(area) or area <= 0:
                raise HTTPException(422, "Invalid PDF page dimensions")
            zoom = min(1.5, math.sqrt(6000000 / area))
            png = source.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")
        from fastapi.responses import Response
        return Response(content=png, media_type="image/png")

    return app

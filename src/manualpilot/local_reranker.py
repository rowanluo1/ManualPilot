"""Optional local model bridge. The lightweight app keeps its own dependencies."""
import json
import math
import os
from pathlib import Path
import subprocess
import threading
import queue
import atexit
from uuid import uuid4

_lock = threading.Lock()
_worker = None


class ResidentWorker:
    def __init__(self, config):
        environment = {k: v for k, v in os.environ.items() if not k.endswith('API_KEY')}
        environment.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        self.fingerprint = fingerprint(config)
        self.process = subprocess.Popen([config[0], config[1], '--model', config[2], '--serve'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', bufsize=1, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.responses = queue.Queue()
        def read_output():
            try:
                for line in self.process.stdout:
                    self.responses.put(line)
            finally:
                self.responses.put(None)
        threading.Thread(target=read_output, daemon=True).start()

    def receive(self):
        try:
            line = self.responses.get(timeout=90)
        except queue.Empty as exc:
            raise RuntimeError('本地模型响应超时。') from exc
        if line is None:
            raise RuntimeError('本地模型进程已退出。')
        try:
            result = json.loads(line)
            if not isinstance(result, dict):
                raise ValueError('Expected response object')
            return result
        except (ValueError, TypeError) as exc:
            raise RuntimeError('本地模型返回了无效响应。') from exc

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                stream.close()


def fingerprint(config):
    files = [Path(config[1]), Path(config[1]).with_name('window_reranking.py'),
             Path(config[2]) / 'model.safetensors', Path(config[2]) / 'config.json',
             Path(config[2]) / 'tokenizer.json', Path(config[2]) / 'tokenizer_config.json']
    return tuple(config) + tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)


def close_worker():
    global _worker
    if _worker is not None:
        previous, _worker = _worker, None
        previous.close()


atexit.register(close_worker)


def request_scores(config, original, question):
    global _worker
    try:
        if _worker is None or _worker.process.poll() is not None or _worker.fingerprint != fingerprint(config):
            close_worker()
            _worker = ResidentWorker(config)
            if _worker.receive().get('ready') is not True:
                raise RuntimeError('本地模型未就绪。')
        request_id = uuid4().hex
        payload = {'id': request_id, 'rows': [{'evidence_id': r['evidence_id'], 'question': question, 'text': r['text']} for r in original]}
        _worker.process.stdin.write(json.dumps(payload) + '\n')
        _worker.process.stdin.flush()
        response = _worker.receive()
        if response.get('id') != request_id or 'error' in response:
            raise RuntimeError('本地模型评分失败或响应不匹配。')
        return response['scores']
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        close_worker()
        raise RuntimeError('本地重排失败；可重试新请求或切换 BM25，本次不会自动重复评分。') from exc


def settings():
    names = ['MANUALPILOT_RERANK_PYTHON', 'MANUALPILOT_RERANK_SCRIPT', 'MANUALPILOT_RERANK_MODEL']
    values = [os.environ.get(name, '') for name in names]
    return values if all(values) and all(Path(v).exists() for v in values) else None


def status():
    return {'available': settings() is not None, 'name': '领域微调 MiniLM',
            'mode': 'resident_local_cpu_window_max', 'paid_api_calls': 0,
            'loaded': _worker is not None and _worker.process.poll() is None,
            'worker_pid': _worker.process.pid if _worker is not None and _worker.process.poll() is None else None}


def rerank(result, question):
    config = settings()
    if config is None:
        raise RuntimeError('本地重排模型尚未配置，请使用 start-local.ps1 启动。')
    original = result.get('results', [])
    if not original:
        return {**result, 'ranking': 'local_minilm', 'results': []}
    if not _lock.acquire(blocking=False):
        raise RuntimeError('本地重排模型正在处理另一条请求，请稍后重试。')
    try:
        rows = request_scores(config, original, question)
        try:
            scores = {r['evidence_id']: r['score'] for r in rows}
            if len(rows) != len(original) or len(scores) != len(original) or set(scores) != {r['evidence_id'] for r in original} or not all(isinstance(s, (int, float)) and math.isfinite(s) for s in scores.values()):
                raise RuntimeError('本地模型评分与候选不匹配。')
            ranked = [{**row, 'bm25_rank': i + 1, 'reranker_score': scores[row['evidence_id']]} for i, row in enumerate(original)]
            ranked.sort(key=lambda r: (-r['reranker_score'], r['bm25_rank']))
            return {**result, 'ranking': 'local_minilm', 'reranker': status(), 'results': ranked}
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            close_worker()
            raise RuntimeError('本地模型评分格式无效。') from exc
    finally:
        _lock.release()

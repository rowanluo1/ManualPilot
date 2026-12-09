"""Single-attempt DeepSeek transport. Credentials never enter run records."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class DeepSeekClient:
    endpoint = "https://api.deepseek.com/chat/completions"

    def __init__(self, timeout=60):
        self._api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not self._api_key:
            raise ValueError("Set DEEPSEEK_API_KEY in the process environment before using --live")
        if not 0 < timeout <= 120:
            raise ValueError("timeout must be within (0, 120] seconds")
        self.timeout = timeout

    @staticmethod
    def payload(descriptor):
        fields = ("model", "messages", "temperature", "max_tokens", "response_format", "stream")
        payload = {key: descriptor[key] for key in fields}
        if payload["stream"] is not False or descriptor["thinking"] != "disabled":
            raise ValueError("This adapter supports non-streaming, thinking-disabled calls only")
        payload["thinking"] = {"type": "disabled"}
        return payload

    def _send(self, payload):
        request = Request(
            self.endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": "Bearer " + self._api_key,
                     "Content-Type": "application/json"}, method="POST")
        # A timeout may occur after server-side generation: do not retry automatically.
        with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
            return json.load(response)

    def complete(self, descriptor):
        payload = self.payload(descriptor)
        started = time.perf_counter()
        result = {"status": "failed", "requested_model": payload["model"],
                  "reported_model": None, "attempts": 1, "usage": None,
                  "response": None, "billing_status": "unknown"}
        try:
            body = self._send(payload)
            if not isinstance(body, dict):
                raise ValueError("invalid provider envelope")
            result.update(reported_model=body.get("model"), response_id=body.get("id"),
                          usage=body.get("usage"), billing_status="provider_usage_returned"
                          if isinstance(body.get("usage"), dict) else "unknown")
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError("missing completion")
            choice = choices[0]
            result["finish_reason"] = choice.get("finish_reason")
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            result["raw_content"] = content
            if choice.get("finish_reason") != "stop":
                result["error"] = "incomplete_or_nonstandard_finish"
            elif not isinstance(content, str) or not content.strip():
                result["error"] = "empty_content"
            else:
                result["response"] = json.loads(content)
                result["status"] = "completed"
        except HTTPError as exc:
            result["error"] = "http_error"
            result["http_status"] = exc.code
            exc.close()
        except (URLError, TimeoutError, OSError):
            result["error"] = "transport_error_or_timeout"
        except (ValueError, TypeError, KeyError):
            result["error"] = "invalid_provider_json_or_schema"
        result["elapsed_s"] = time.perf_counter() - started
        return result

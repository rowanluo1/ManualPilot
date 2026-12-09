import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "src"))
from manualpilot.model_client import DeepSeekClient


class ModelClientTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-secret-never-log"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = DeepSeekClient()
        self.request = {"model": "deepseek-flash", "messages": [], "temperature": 0,
                        "max_tokens": 1024, "response_format": {"type": "json_object"},
                        "stream": False, "thinking": "disabled"}

    def envelope(self, content, finish="stop"):
        return {"id": "test-id", "model": "provider-reported-model", "usage": {
            "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                "choices": [{"finish_reason": finish, "message": {"content": content}}]}

    def test_success_preserves_usage_and_both_model_ids(self):
        with patch.object(self.client, "_send", return_value=self.envelope('{"answer":"x"}')) as send:
            result = self.client.complete(self.request)
        self.assertEqual(send.call_args.args[0]["thinking"], {"type": "disabled"})
        self.assertEqual(result["usage"]["total_tokens"], 120)
        self.assertEqual(result["requested_model"], "deepseek-flash")
        self.assertEqual(result["reported_model"], "provider-reported-model")
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("test-secret-never-log", json.dumps(result))

    def test_bad_content_retains_usage(self):
        for content, finish in [('not JSON', 'stop'), ('   ', 'stop'), ('{}', 'length')]:
            with self.subTest(content=content, finish=finish), patch.object(
                self.client, "_send", return_value=self.envelope(content, finish)
            ):
                result = self.client.complete(self.request)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["usage"]["total_tokens"], 120)

    def test_timeout_is_not_retried_or_claimed_free(self):
        with patch.object(self.client, "_send", side_effect=TimeoutError("test-secret-never-log")) as send:
            result = self.client.complete(self.request)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(result["billing_status"], "unknown")
        self.assertNotIn("test-secret-never-log", json.dumps(result))

    def test_http_failure_excludes_response_body(self):
        error = HTTPError(self.client.endpoint, 429, "test-secret-never-log", {}, io.BytesIO(b"secret"))
        with patch.object(self.client, "_send", side_effect=error):
            result = self.client.complete(self.request)
        self.assertEqual(result["http_status"], 429)
        self.assertNotIn("secret", json.dumps(result))

    def test_missing_key_is_configuration_error(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}), self.assertRaises(ValueError):
            DeepSeekClient()


if __name__ == "__main__":
    unittest.main()

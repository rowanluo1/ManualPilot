import json
from pathlib import Path
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from manualpilot.local_reranker import rerank


class LocalRerankerTests(unittest.TestCase):
    def setUp(self):
        self.result = {'results': [{'evidence_id': 'a', 'text': 'first', 'page': 2, 'char_start': 10},
                                   {'evidence_id': 'b', 'text': 'second', 'page': 3, 'char_start': 20}]}

    def execute(self, rows):
        with patch('manualpilot.local_reranker.settings', return_value=['python', 'script', 'model']), patch('manualpilot.local_reranker.request_scores', return_value=rows):
            return rerank(self.result, 'question')

    def test_resident_reused_and_restarted_on_configuration_change(self):
        from manualpilot import local_reranker as module
        class FakeWorker:
            def __init__(self, config):
                self.fingerprint = module.fingerprint(config)
                self.process = SimpleNamespace(pid=123, poll=lambda: None, stdin=SimpleNamespace(write=self.write, flush=lambda: None))
                self.first = True
            def write(self, text):
                self.payload = json.loads(text)
            def receive(self):
                if self.first:
                    self.first = False
                    return {'ready': True}
                return {'id': self.payload['id'], 'scores': [{'evidence_id': 'a', 'score': 1}, {'evidence_id': 'b', 'score': 2}]}
            def close(self):
                pass
        with patch.object(module, 'settings', return_value=['python','script','model']), patch.object(module, 'fingerprint', return_value='first') as key, patch.object(module, 'ResidentWorker', side_effect=FakeWorker) as constructor:
            try:
                rerank(self.result, 'first question')
                rerank(self.result, 'different question')
                self.assertEqual(constructor.call_count, 1)
                key.return_value = 'second'
                rerank(self.result, 'changed configuration')
                self.assertEqual(constructor.call_count, 2)
            finally:
                module.close_worker()

    def test_busy_request_rejected(self):
        from manualpilot import local_reranker as module
        with patch.object(module, 'settings', return_value=['python','script','model']):
            module._lock.acquire()
            try:
                with self.assertRaises(RuntimeError):
                    rerank(self.result, 'question')
            finally:
                module._lock.release()

    def test_worker_failure_closes_without_retrying_same_request(self):
        from manualpilot import local_reranker as module
        fake = SimpleNamespace(fingerprint='same', process=SimpleNamespace(poll=lambda: None, stdin=SimpleNamespace(write=lambda x: None, flush=lambda: None)),
                               receive=unittest.mock.Mock(side_effect=RuntimeError('timeout')), close=unittest.mock.Mock())
        with patch.object(module, '_worker', fake), patch.object(module, 'fingerprint', return_value='same'), patch.object(module, 'ResidentWorker') as constructor:
            with self.assertRaises(RuntimeError):
                module.request_scores(['python','script','model'], self.result['results'], 'question')
            self.assertEqual(fake.receive.call_count, 1)
            self.assertEqual(fake.close.call_count, 1)
            constructor.assert_not_called()

    def test_source_identity_preserved_and_ranked_by_model(self):
        result = self.execute([{'evidence_id': 'a', 'score': 1}, {'evidence_id': 'b', 'score': 2}])
        self.assertEqual([r['evidence_id'] for r in result['results']], ['b', 'a'])
        self.assertEqual(result['results'][0]['page'], 3)
        self.assertEqual(result['results'][0]['bm25_rank'], 2)
        self.assertNotIn('reranker_score', self.result['results'][0])

    def test_missing_or_nan_scores_rejected(self):
        for rows in [[{'evidence_id': 'a', 'score': 1}], [{'evidence_id': 'a', 'score': float('nan')}, {'evidence_id': 'b', 'score': 2}]]:
            with self.assertRaises(RuntimeError):
                self.execute(rows)

    def test_unconfigured_model_does_not_silently_fallback(self):
        with patch('manualpilot.local_reranker.settings', return_value=None):
            with self.assertRaises(RuntimeError):
                rerank(self.result, 'question')


if __name__ == '__main__':
    unittest.main()

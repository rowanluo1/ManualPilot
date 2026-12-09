"""Standalone profile checks use only packaged resources and synthetic documents."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from manualpilot.app_cli import main
from manualpilot.local_tools import LocalManualTools
from manualpilot.qa_pipeline import OfflineQA
from manualpilot.runtime import application_config, RESOURCES, VOCABULARY_NAME
from manualpilot.task_store import TaskStore


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_no_research_files_or_subprocess_required_to_initialize(self):
        with patch('manualpilot.local_tools.subprocess.run', side_effect=AssertionError('Research subprocess forbidden')):
            tools = LocalManualTools.standalone(self.root / 'fresh')
            qa = OfflineQA(tools)
            self.assertTrue(qa._tokens('ManualPilot'))
        self.assertEqual(tools.manifests, {})
        self.assertFalse(tools.provenance['baseline_verified'])
        self.assertTrue(tools.provenance['configuration_verified'])
        self.assertEqual(tools.provenance['baseline_id'], 'manualpilot_application_v1')
        self.assertEqual(tools.config['chunking']['size_words'], 220)
        self.assertEqual(tools.config['retrieval']['top_k'], 20)
        self.assertEqual(tools.config['generation']['model'], 'deepseek-flash')

    def test_config_or_tokenizer_tamper_fails_without_fallback(self):
        target = self.root / 'resources'
        target.mkdir()
        shutil.copy(RESOURCES / 'application_v1.yaml', target)
        shutil.copy(RESOURCES / 'application_v1.lock.json', target)
        (target / 'tokenizer').mkdir()
        shutil.copy(RESOURCES / 'tokenizer' / VOCABULARY_NAME, target / 'tokenizer')
        application_config(target)
        config = target / 'application_v1.yaml'
        original = config.read_bytes()
        config.write_bytes(original + b'\n# changed')
        with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
            application_config(target)
        config.write_bytes(original)
        (target / 'tokenizer' / VOCABULARY_NAME).write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError, 'checksum mismatch'):
            application_config(target)

    def test_existing_research_state_is_not_rebound_or_reset(self):
        state = self.root / 'existing'
        state.mkdir()
        store = TaskStore(state / 'tasks.sqlite3')
        store.reserve_group('historical', 24)
        with self.assertRaisesRegex(RuntimeError, 'unbound application data'):
            LocalManualTools.standalone(state)
        self.assertEqual(store.budget(), {'used':24,'cap':24})
        self.assertFalse((state / 'runtime-profile.json').exists())

    def test_changed_profile_directory_is_rejected(self):
        tools = LocalManualTools.standalone(self.root)
        marker = self.root / 'runtime-profile.json'
        marker.write_text(json.dumps({'profile':'research'}), encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'different profile'):
            LocalManualTools.standalone(self.root)

    def test_demo_ingestion_search_and_preview_are_repeatable_offline(self):
        output = io.StringIO()
        # Python socket attempts in this process would fail; the ingestion worker separately denies connections.
        with patch('socket.socket.connect', side_effect=AssertionError('Networking forbidden')), contextlib.redirect_stdout(output):
            main(['demo','--data-dir',str(self.root)])
        doc = json.loads(output.getvalue())['document_id']
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            main(['demo','--data-dir',str(self.root)])
        self.assertTrue(json.loads(output.getvalue())['duplicate'])
        tools = LocalManualTools.standalone(self.root)
        hits = tools.search_manuals('overcurrent trip', doc)['results']
        self.assertEqual(hits[0]['page'], 1)
        run = OfflineQA(tools).run('MP-DEMO-24 overcurrent trip?', doc)
        self.assertEqual(run['mode'], 'request_preview')
        self.assertEqual(run['provenance']['candidate_source'], 'application_bm25_k20')
        self.assertFalse(run['provenance']['baseline_verified'])
        self.assertEqual(len(tools.list_manuals()), 1)

    def test_server_offline_even_if_model_key_exists_and_assets_packaged(self):
        from manualpilot.server import create_app
        # Merely having a key must not construct a live client or spend calls in the standalone default.
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY':'not-a-real-fixture-key'}), \
             patch('manualpilot.server.DeepSeekClient', side_effect=AssertionError('Live client forbidden')):
            with TestClient(create_app(profile='standalone',data_dir=self.root)) as client:
                info = client.get('/api/info').json()
                self.assertEqual(info['profile'], 'standalone')
                self.assertFalse(info['model_ready'])
                self.assertFalse(info['live_enabled'])
                self.assertEqual(info['manuals'], [])
                self.assertIn('本地文档库', client.get('/').text)
                self.assertEqual(info['budget']['used'], 0)

    def test_missing_research_workspace_does_not_switch_to_demo(self):
        with self.assertRaises(FileNotFoundError):
            LocalManualTools(self.root / 'missing-research')
        self.assertFalse((self.root / 'runtime-profile.json').exists())


if __name__ == '__main__':
    unittest.main()

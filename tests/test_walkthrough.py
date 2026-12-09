from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from manualpilot.local_tools import LocalManualTools
from manualpilot.task_store import TaskStore
from manualpilot.walkthrough import seed
from manualpilot.server import create_app


class WalkthroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.temp.name)/'standalone'
        cls.tools=LocalManualTools.standalone(cls.root)
        cls.result=seed(cls.tools)

    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()

    def test_repeated_walkthrough_is_reused_and_service_quota_is_untouched(self):
        repeated=seed(self.tools)
        self.assertTrue(repeated['reused'])
        self.assertEqual(repeated['task_ids'],self.result['task_ids'])
        store=TaskStore(self.root/'tasks.sqlite3')
        self.assertEqual(len(store.list_tasks()),8)
        self.assertEqual(store.budget(),{'used':0,'cap':24})
        for task_id in repeated['task_ids']:
            task=store.load(task_id)
            self.assertEqual(task['evaluation_execution_mode'],'scripted_fixture')
            self.assertTrue(all(c['usage'] is None for c in task['calls']))

    def test_offline_history_exports_and_read_only_rules(self):
        with TestClient(create_app(profile='standalone',data_dir=self.root)) as client:
            history=client.get('/api/tasks').json()
            self.assertEqual(len(history),8)
            self.assertTrue(all(t['evaluation_execution_mode']=='scripted_fixture' for t in history))
            task_id=self.result['task_ids'][0]
            task=client.get('/api/tasks/'+task_id).json()
            self.assertIn('固定脚本',task['fixture_notice'])
            self.assertEqual(client.post('/api/tasks/'+task_id+'/resume',json={'reply':'anything'}).status_code,409)
            self.assertEqual(client.post('/api/tasks/'+task_id+'/cancel').status_code,409)
            exported=client.get('/api/tasks/'+task_id+'/export').json()
            self.assertEqual(exported['task']['evaluation_execution_mode'],'scripted_fixture')
            self.assertEqual(client.get('/api/info').json()['budget']['used'],0)

    def test_negative_control_is_explicitly_disclosed(self):
        store=TaskStore(self.root/'tasks.sqlite3')
        task=store.load(self.result['task_ids'][-1])
        self.assertIn('人为注入语义错误',task['fixture_notice'])
        self.assertEqual(task['answer_run']['mode'],'scripted_fixture')


if __name__=='__main__':unittest.main()

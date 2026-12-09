"""Workbench API contracts: temporary standalone data and in-process model doubles only."""
from pathlib import Path
import shutil
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
from manualpilot.agent import AgentEngine
from manualpilot.demo_manual import create
from manualpilot.local_tools import LocalManualTools
from manualpilot.server import create_app
from manualpilot.task_store import TaskStore
from manualpilot.uploads import IngestionManager

class ScriptedClient:
    def __init__(self, responses):
        self.responses = iter(responses)

    def complete(self, descriptor):
        return {'status': 'completed', 'response': next(self.responses), 'attempts': 1,
                'requested_model': 'test-fixture', 'reported_model': 'test-fixture',
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}}



class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.tools = LocalManualTools.standalone(cls.root / 'application')
        source = create(cls.root / 'training.pdf')
        incoming = cls.tools.upload_store.incoming()
        shutil.copyfile(source, incoming)
        job, _ = cls.tools.upload_store.accept(incoming, 'training.pdf')
        manager = IngestionManager(cls.tools, cls.tools.upload_store)
        try:
            manager.submit(job['id'])
        finally:
            manager.close()
        cls.doc = job['id']
        if cls.tools.upload_store.load(cls.doc)['status'] != 'ready':
            raise RuntimeError('Fixture PDF ingestion failed')

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.store = TaskStore(self.root / (self.id().split('.')[-1] + '.sqlite3'))

    def wait_task(self, client, task_id, status):
        for _ in range(150):
            task = client.get('/api/tasks/' + task_id).json()
            if task['status'] not in {'queued', 'running'}:
                self.assertEqual(task['status'], status, task.get('error'))
                return task
            time.sleep(.02)
        self.fail('Local task did not finish')

    def test_assets_bootstrap_and_legacy_entry(self):
        engine = AgentEngine(self.tools, self.store, None)
        with TestClient(create_app(engine, profile='standalone')) as client:
            html = client.get('/workbench')
            self.assertEqual(html.status_code, 200)
            self.assertIn('/workbench/assets/app.js', html.text)
            self.assertNotIn('data.js', html.text)
            for filename in ('styles.css', 'icons.js', 'app.js', 'favicon.svg'):
                self.assertEqual(client.get('/workbench/assets/' + filename).status_code, 200)
            for filename in ('data.js', 'BRIEF.md', 'server.py'):
                self.assertEqual(client.get('/workbench/assets/' + filename).status_code, 404)
            self.assertIn('本地文档库', client.get('/').text)
            self.assertFalse(client.get('/api/info').json()['model_ready'])
            denied = client.post('/api/tasks', json={'document_id':self.doc, 'question':'MP-DEMO-24 trip?'})
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(client.get('/api/tasks').json(), [])
            self.assertEqual(self.store.budget()['used'], 0)

    def test_same_task_resume_answer_source_location_and_export(self):
        quote = 'The high-speed output overcurrent trip level is between 4 A and 8 A.'
        model = ScriptedClient([
            {'action':'clarify', 'question':'Which device model?'},
            {'action':'search', 'query':'MP-DEMO-24 overcurrent trip', 'target_model':'MP-DEMO-24'},
            {'action':'answer'},
            {'answer':'Fixture: between 4 A and 8 A.', 'abstain':False,
             'evidence':[{'doc_id':self.doc, 'page':1, 'quote':quote}]},
        ])
        with TestClient(create_app(AgentEngine(self.tools,self.store,model),profile='standalone',enable_live=True)) as client:
            created = client.post('/api/tasks',json={'document_id':self.doc,'question':'What is the trip level?'})
            self.assertEqual(created.status_code,202)
            task_id=created.json()['id']
            waiting=self.wait_task(client,task_id,'waiting_user')
            self.assertEqual(waiting['clarification'],'Which device model?')
            resumed=client.post('/api/tasks/'+task_id+'/resume',json={'reply':'MP-DEMO-24'})
            self.assertEqual(resumed.json()['id'],task_id)
            completed=self.wait_task(client,task_id,'completed')
            self.assertEqual(len(completed['messages']),2)
            self.assertTrue(completed['validation']['contract_passed'])
            self.assertEqual(completed['call_attempts'],4)
            located=client.post(f'/api/manuals/{self.doc}/pages/1/locate',json={'quote':quote}).json()
            self.assertEqual(located['status'],'located')
            self.assertTrue(located['rectangles'])
            exported=client.get('/api/tasks/'+task_id+'/export').json()
            self.assertEqual(exported['task']['answer'],completed['answer'])
            self.assertNotIn('calls',exported['task'])
            self.assertEqual(client.get('/api/manuals/'+self.doc+'/pages/1/image').status_code,200)

    def test_cancel_persists_and_scripted_records_remain_read_only(self):
        task=self.store.create(self.doc,'Temporary waiting task')
        task['status']='waiting_user';self.store.save(task)
        with TestClient(create_app(AgentEngine(self.tools,self.store,None),profile='standalone')) as client:
            self.assertEqual(client.post('/api/tasks/'+task['id']+'/cancel').status_code,200)
            self.assertEqual(client.get('/api/tasks/'+task['id']).json()['status'],'cancelled')
            task['evaluation_execution_mode']='scripted_fixture';self.store.save(task)
            self.assertEqual(client.post('/api/tasks/'+task['id']+'/cancel').status_code,409)
            self.assertEqual(client.post('/api/tasks/'+task['id']+'/resume',json={'reply':'x'}).status_code,409)
            self.assertEqual(self.store.budget()['used'],0)


if __name__=='__main__':
    unittest.main()

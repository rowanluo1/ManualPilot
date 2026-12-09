import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from manualpilot.agent import AgentEngine
from manualpilot.demo_manual import create
from manualpilot.local_tools import LocalManualTools
from manualpilot.server import create_app
from manualpilot.task_store import TaskStore
from manualpilot.uploads import IngestionManager


class LibraryLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.tools=LocalManualTools.standalone(self.root/'state')
        path=create(self.tools.upload_store.incoming())
        job,_=self.tools.upload_store.accept(path,'lifecycle.pdf');self.doc=job['id']
        manager=IngestionManager(self.tools,self.tools.upload_store)
        manager.submit(self.doc);manager.close()
        self.assertEqual(self.tools.upload_store.load(self.doc)['status'],'ready')
        self.store=TaskStore(self.root/'tasks.sqlite3')
        self.engine=AgentEngine(self.tools,self.store,None)

    def test_archive_restore_preserves_files_and_source_version(self):
        original=self.tools.document_provenance(self.doc)
        source=Path(self.tools.read_page(self.doc,1)['pdf_path']);content=source.read_bytes()
        with TestClient(create_app(self.engine)) as client:
            self.assertEqual(client.post(f'/api/uploads/{self.doc}/archive').status_code,200)
            self.assertEqual(client.get('/api/info').json()['manuals'],[])
            with self.assertRaisesRegex(ValueError,'archived'):
                self.tools.search_manuals('trip',self.doc)
            self.assertEqual(client.get(f'/api/manuals/{self.doc}/pdf').status_code,404)
            self.assertEqual(client.post(f'/api/uploads/{self.doc}/retry').status_code,409)
            self.assertTrue(client.get('/api/uploads').json()[0]['archived'])
            self.assertEqual(client.post(f'/api/uploads/{self.doc}/restore').status_code,200)
        self.assertEqual(content,source.read_bytes())
        self.assertEqual(original,self.tools.document_provenance(self.doc))
        self.assertEqual(self.store.budget()['used'],0)

    def test_active_task_beyond_history_page_prevents_archive(self):
        self.store.create(self.doc,'active')
        for i in range(51):
            task=self.store.create('other','history '+str(i));task['status']='completed';self.store.save(task)
        with TestClient(create_app(self.engine)) as client:
            self.assertEqual(client.post(f'/api/uploads/{self.doc}/archive').status_code,409)
        self.assertFalse(self.tools.upload_store.is_archived(self.doc))

    def test_locate_endpoint_uses_exact_source_and_never_calls_model(self):
        with TestClient(create_app(self.engine)) as client:
            response=client.post(f'/api/manuals/{self.doc}/pages/1/locate',json={'quote':'The trip condition is not reported to the CPU.'})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['status'],'located',response.text)
            bad=client.post(f'/api/manuals/{self.doc}/pages/1/locate',json={'quote':'made up 999 A'})
            self.assertEqual(bad.json()['status'],'unavailable')
        self.assertEqual(self.store.budget()['used'],0)

    def test_task_export_excludes_raw_requests_and_has_source(self):
        task=self.store.create(self.doc,'fixture question');task['status']='completed'
        task['source_document']=self.tools.document_provenance(self.doc)
        task['calls']=[{'usage':None,'request':{'private':'fake-secret-not-an-actual-key'},'raw_content':'raw provider content'}]
        self.store.save(task)
        with TestClient(create_app(self.engine)) as client:
            result=client.get(f'/api/tasks/{task["id"]}/export')
            self.assertEqual(result.status_code,200)
            self.assertIn('attachment',result.headers['content-disposition'])
            self.assertNotIn('fake-secret',result.text)
            self.assertNotIn('raw provider content',result.text)
            self.assertFalse(result.json()['task']['usage_complete'])
            self.assertEqual(result.json()['source_document']['doc_id'],self.doc)

    def test_waiting_task_resume_rejects_archived_source_without_losing_state(self):
        task=self.store.create(self.doc,'missing model');task['status']='waiting_user';self.store.save(task)
        with TestClient(create_app(self.engine)) as client:
            self.assertEqual(client.post(f'/api/uploads/{self.doc}/archive').status_code,200)
            result=client.post(f'/api/tasks/{task["id"]}/resume',json={'reply':'MP-DEMO-24'})
            self.assertEqual(result.status_code,409)
        stored=self.store.load(task['id'])
        self.assertEqual(stored['status'],'waiting_user')
        self.assertEqual(len(stored['messages']),1)

    def test_long_nested_windows_storage_keeps_index_files_accessible(self):
        tools=LocalManualTools.standalone(self.root/'nested_demo_state'/'walkthroughs'/'run_12345678'/'state')
        path=create(tools.upload_store.incoming())
        job,_=tools.upload_store.accept(path,'longpath.pdf')
        manager=IngestionManager(tools,tools.upload_store)
        manager.submit(job['id']);manager.close()
        self.assertEqual(tools.upload_store.load(job['id'])['status'],'ready')
        folder=tools.upload_store.attempt_dir(job)
        self.assertTrue((folder/'page_metadata.jsonl').is_file())
        self.assertTrue(tools.search_manuals('overcurrent',job['id'])['results'])


if __name__=='__main__':unittest.main()

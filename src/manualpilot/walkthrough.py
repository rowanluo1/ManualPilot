"""Import clearly labelled, read-only scripted walkthroughs into a standalone workbench."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
from uuid import uuid4


def seed(tools):
    if tools.profile!='standalone':
        raise ValueError('Walkthroughs use an isolated standalone directory, never the research service')
    from .evaluation import run
    from .runtime import RESOURCES
    from .task_store import TaskStore
    from .uploads import IngestionManager
    payload=b''.join((RESOURCES/name).read_bytes() for name in ('evaluation_suite_v1.json','evaluation_fixtures_v1.json'))
    payload+=b''.join(p.read_bytes() for p in sorted(Path(__file__).parent.glob('*.py')))
    key=hashlib.sha256(payload).hexdigest()
    root=tools.state_dir/'walkthroughs';root.mkdir(exist_ok=True)
    marker=root/(key+'.json')
    store=TaskStore(tools.state_dir/'tasks.sqlite3')
    if marker.exists():
        previous=json.loads(marker.read_text(encoding='utf-8'))
        for task_id in previous['task_ids']:
            task=store.load(task_id)
            if task.get('evaluation_execution_mode')!='scripted_fixture':
                raise RuntimeError('Walkthrough identity changed; inspect the local record')
        return {**previous,'reused':True,'document_archived':tools.upload_store.is_archived(previous['document_id'])}
    directory=root/('run_'+uuid4().hex[:8])
    report=run(directory)
    if report['contracts_met']!=len(report['cases']):
        raise RuntimeError('Scripted walkthrough integration failed; see the saved report')
    source=directory/'state/demo.pdf'
    pending=tools.upload_store.incoming();shutil.copyfile(source,pending)
    job,created=tools.upload_store.accept(pending,'ManualPilot_Walkthrough.pdf')
    manager=IngestionManager(tools,tools.upload_store)
    try:
        if created:manager.submit(job['id'])
    finally:manager.close()
    if tools.upload_store.load(job['id'])['status']!='ready':
        raise RuntimeError('Walkthrough source is not ready')
    source_document=tools.document_provenance(job['id'])
    task_ids=[]
    for case in report['cases']:
        task=json.loads((directory/'cases'/case['case_id']/'task.json').read_text(encoding='utf-8'))
        # Copy only newly generated fixture records. Never alter existing provider history.
        imported=deepcopy(task)
        imported['fixture_original_source_document']=task['source_document']
        imported['source_document']=source_document
        imported['fixture_case_id']=case['case_id']
        imported['fixture_title']=case['title']
        imported['fixture_notice']='固定脚本模拟响应，只展示工程流程，不代表真实模型效果或准确率。'
        if case['control']=='semantic_negative':
            imported['fixture_notice']+=' 本例人为注入语义错误：引文真实，但答案故意与引文相反。'
        if case['control']=='rejection_control':
            imported['fixture_notice']+=' 本例预期拦住非法型号，failed终态是所检查的拒绝路径。'
        imported['fixture_report_directory']=str(directory)
        try:store.load(imported['id'])
        except KeyError:pass
        else:raise RuntimeError('Refusing to overwrite an existing task')
        store.save(imported);task_ids.append(imported['id'])
    result={'walkthrough_id':key,'task_ids':task_ids,'case_count':len(task_ids),'document_id':job['id'],
            'evaluation_execution_mode':'scripted_fixture','real_api_calls':0,'report_directory':str(directory)}
    with marker.open('x',encoding='utf-8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
    return {**result,'reused':False}

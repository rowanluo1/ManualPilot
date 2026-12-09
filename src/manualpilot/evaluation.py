"""Offline scripted integration evaluation. Does not measure model accuracy."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import shutil
import sys
import time
from uuid import uuid4


class FixtureClient:
    """Deterministic model stand-in; expectations and answer keys are never accepted as input."""
    def __init__(self, responses):
        self.responses = iter(deepcopy(responses))
        self.consumed = 0

    def complete(self, descriptor):
        self.consumed += 1
        return {"status":"completed", "response":next(self.responses), "attempts":1,
                "requested_model":"offline-scripted-fixture", "reported_model":"offline-scripted-fixture",
                "usage":None, "execution_mode":"scripted_fixture", "external_request_sent":False}


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    with Path(path).open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)


def bind_document(value, doc_id):
    if isinstance(value,dict):
        return {k:bind_document(v,doc_id) for k,v in value.items()}
    if isinstance(value,list):
        return [bind_document(v,doc_id) for v in value]
    return doc_id if value == '$DOCUMENT' else value


def assess_contract(task, expected, statuses, remaining_responses):
    """Mechanical observations only; deliberately cannot grade semantic correctness."""
    actions = [e['action']['action'] for e in task['events'] if e['event']=='action_selected']
    checks = {'terminal_status':task['status']==expected['status'],
              'turn_statuses':statuses==expected['turn_statuses'],
              'action_trace':actions==expected['actions'],
              'call_count':task['call_attempts']==expected['calls'],
              'same_task_messages':len(task['messages'])==expected['user_message_count'],
              'script_exhausted':remaining_responses==0}
    rejected = sum(e['event']=='citation_rejected' for e in task['events'])
    checks['citation_rejection_count'] = rejected==expected.get('citation_rejections',0)
    if 'citation_contract_passed' in expected:
        checks['citation_contract'] = task.get('answer_run',{}).get('validation',{}).get('contract_passed') is expected['citation_contract_passed']
    if expected.get('error_contains'):
        checks['expected_error'] = expected['error_contains'] in (task.get('error') or '')
    return {'mechanical_checks':checks,'contract_expectation_met':all(checks.values()),
            'actual_actions':actions,'citation_rejections':rejected,
            'semantic_correctness':None,'semantic_review_status':'pending'}


def annotate_fixture(task):
    """Label newly created fixture artifacts accurately before saving them; no historical records touched."""
    task['evaluation_execution_mode'] = 'scripted_fixture'
    task['provenance'].update(mode='offline_scripted_integration_not_model_evaluation',paid_api_calls=0,generation_executed=False)
    run = task.get('answer_run')
    if run:
        run['mode'] = 'scripted_fixture'
        run['provenance'].update(mode='scripted_fixture',paid_api_calls=0,generation_executed=False)


def render_report(report):
    rows=[]
    for case in report['cases']:
        cells=[case['case_id'],case['title'],case['status'],str(case['fixture_call_attempts']),
               '符合预期' if case['contract_expectation_met'] else '未符合',
               '反例控制：引文真实但答案错误' if case['control']=='semantic_negative' else '待人工复核']
        rows.append('<tr>'+''.join('<td>'+html.escape(x)+'</td>' for x in cells)+'</tr>')
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>ManualPilot 离线流程评测</title>'
            '<style>body{font:16px system-ui;max-width:1150px;margin:36px auto;padding:20px;color:#20334d}'
            'table{border-collapse:collapse;width:100%}th,td{border:1px solid #d6deea;padding:12px;text-align:left}'
            'th{background:#edf3fb}p{line-height:1.8}.note{background:#fff3db;padding:18px}</style>'
            '<h1>ManualPilot · 离线流程评测</h1><p class="note">本页为脚本模拟验收，不是模型准确率。'
            '模型响应由固定夹具提供；语义评审尚未完成。引文存在不能证明答案正确。</p>'
            f'<p>流程预期符合 {report["contracts_met"]}/{len(report["cases"])} · 真实 API 调用 0 · '
            '真实 token 用量：不适用 · 所有结果使用独立评测数据库。</p>'
            '<table><tr><th>案例</th><th>目标</th><th>终态</th><th>模拟调用</th><th>流程检查</th><th>语义状态</th></tr>'
            +''.join(rows)+'</table><p>逐条证据、请求描述和事件见 cases 子目录；人工评审表为 human_review.json。'
            '评审表不提供给被测 Agent。耗时仅为本地模拟流程耗时，不能代表在线延迟或成本。</p></html>')


def run(output, suite_path=None, fixture_path=None):
    # No live option or model adapter import exists in this runner.
    os.environ['LANGSMITH_TRACING']=os.environ['LANGCHAIN_TRACING_V2']='false'
    from .runtime import RESOURCES
    from .local_tools import LocalManualTools
    from .demo_manual import create
    from .uploads import IngestionManager
    from .agent import AgentEngine
    from .task_store import TaskStore
    suite_path=Path(suite_path or RESOURCES/'evaluation_suite_v1.json')
    fixture_path=Path(fixture_path or RESOURCES/'evaluation_fixtures_v1.json')
    suite, fixtures=read_json(suite_path),read_json(fixture_path)
    ids=[c['case_id'] for c in suite['cases']]
    if len(ids)!=len(set(ids)) or set(ids)!=set(fixtures):
        raise ValueError('Suite and fixture identities must match uniquely')
    output=Path(output).resolve()
    output.mkdir(parents=True,exist_ok=False)
    state=output/'state'
    tools=LocalManualTools.standalone(state)
    write_json(output/'protocol.json',{'protocol_id':'manualpilot_offline_eval_v1','created_utc':datetime.now(timezone.utc).isoformat(),
               'execution_mode':'scripted_fixture','api_calls':0,'suite_sha256':digest(suite_path),
               'fixtures_sha256':digest(fixture_path),'configuration':tools.provenance,
               'source_sha256':{p.name:digest(p) for p in Path(__file__).parent.glob('*.py')},
               'scope':'Engineering contracts, not model quality, independent generalization, or paper experiments'})
    shutil.copy2(suite_path,output/'suite_snapshot.json')
    shutil.copy2(fixture_path,output/'fixture_snapshot.json')
    source=create(state/'demo.pdf')
    temporary=tools.upload_store.incoming();shutil.copyfile(source,temporary)
    job,_=tools.upload_store.accept(temporary,source.name)
    manager=IngestionManager(tools,tools.upload_store)
    try:
        manager.submit(job['id'])
    finally:
        manager.close()
    if tools.upload_store.load(job['id'])['status']!='ready':
        raise RuntimeError('Self-authored evaluation source failed ingestion')
    store=TaskStore(state/'evaluation_tasks.sqlite3',call_limit=sum(c['expected']['calls'] for c in suite['cases']))
    reports,review=[],[]
    for case in suite['cases']:
        directory=output/'cases'/case['case_id'];directory.mkdir(parents=True)
        responses=bind_document(fixtures[case['case_id']],job['id'])
        client=FixtureClient(responses)
        engine=AgentEngine(tools,store,client)
        # Only the initial question is sent. Replies are delivered when the task actually waits.
        task=store.create(job['id'],case['question'])
        started=time.perf_counter()
        task=engine.advance(task['id']);statuses=[task['status']]
        for reply in case['replies']:
            if task['status']!='waiting_user':
                break
            task=engine.advance(task['id'],reply);statuses.append(task['status'])
        elapsed=time.perf_counter()-started
        annotate_fixture(task);store.save(task)
        checks=assess_contract(task,case['expected'],statuses,len(responses)-client.consumed)
        row={'case_id':case['case_id'],'title':case['title'],'family_id':case['family_id'],
             'control':case['control'],'status':task['status'],'turn_statuses':statuses,
             'fixture_call_attempts':client.consumed,'actual_provider_usage':None,
             'local_fixture_elapsed_s':elapsed,'live_api_calls':0,**checks}
        write_json(directory/'task.json',task);write_json(directory/'checks.json',row)
        reports.append(row)
        review.append({'case_id':case['case_id'],'reference':case['reference'],
                       'answer':task.get('answer'),'contract_expectation_met':row['contract_expectation_met'],
                       'reviewer':None,'factual_correct':None,'conditions_preserved':None,
                       'answerability_behavior_appropriate':None,'citation_support_sufficient':None,
                       'review_status':'pending','notes':''})
    report={'protocol_id':'manualpilot_offline_eval_v1','execution_mode':'scripted_fixture',
            'source_document':tools.document_provenance(job['id']),
            'cases':reports,'contracts_met':sum(r['contract_expectation_met'] for r in reports),
            'live_api_calls':0,'actual_provider_usage':None,'model_accuracy':None,
            'human_review_status':'pending','claims':'No measured model quality, online latency or cost improvement'}
    write_json(output/'report.json',report);write_json(output/'human_review.json',review)
    (output/'report.html').write_text(render_report(report),encoding='utf-8')
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path.cwd()/'manualpilot/_local'/('evaluation_'+uuid4().hex[:8]))
    args=parser.parse_args()
    report=run(args.output)
    print(json.dumps({'output':str(args.output.resolve()),'contracts_met':report['contracts_met'],
                      'cases':len(report['cases']),'live_api_calls':0,'model_accuracy':None},ensure_ascii=False,indent=2))
    if report['contracts_met']!=len(report['cases']):
        raise SystemExit(1)


if __name__=='__main__':
    main()

"""Prepare matched RAG/Agent inputs without constructing a live model client."""
import argparse
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
from datetime import datetime
from uuid import uuid4


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]


def save(path,value):
    with Path(path).open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)


def agent_first_request(tools,qa,document_id,question):
    from .agent import DECISION_SYSTEM
    context={'user_messages':[{'role':'user','content':question}], 'confirmed_target_model':None,
             'selected_manual':{k:tools.manifests[document_id].get(k) for k in ('doc_id','title','manufacturer')},
             'queries_already_used':[], 'pages_already_read':[],
             'evidence':qa.assemble(question,[])['context'], 'last_validation_errors':[]}
    request={k:tools.config['generation'][k] for k in ('model','temperature','max_tokens','thinking','response_format','stream')}
    request['messages']=[{'role':'system','content':DECISION_SYSTEM},
                         {'role':'user','content':json.dumps(context,ensure_ascii=False)}]
    tokens=sum(qa._tokens(m['content']) for m in request['messages'])+16
    if tokens>6000:
        raise ValueError('Initial decision prompt exceeds 6000 proxy tokens')
    return request,tokens


def review_html(inputs,rubrics,identity):
    cards=[]
    for item in inputs:
        rubric=rubrics[item['case_id']]
        public={'question':item['initial_question'],'conditional_replies':item['continuations']}
        private={k:rubric[k] for k in ('semantic_goal','required_facts','supporting_quotes','acceptable_alternatives',
                                       'forbidden_behaviors','assistant_review_note','grading_rules')}
        cards.append('<article><h2>'+html.escape(item['case_id'])+'</h2><pre>'+html.escape(json.dumps(public,ensure_ascii=False,indent=2))+
                     '</pre><details open><summary>参考与评分规则（不发送给 Agent）</summary><pre>'+
                     html.escape(json.dumps(private,ensure_ascii=False,indent=2))+'</pre></details>'+
                     '<label>复核结论 <select data-id="'+item['case_id']+'"><option value="pending">待复核</option>'+
                     '<option value="approve">认可当前问题与评分口径</option><option value="revise">需修改</option>'+
                     '<option value="defer">暂不纳入</option></select></label><label>意见<textarea data-note="'+item['case_id']+'"></textarea></label></article>')
    seed=json.dumps(identity,ensure_ascii=False).replace('<','\\u003c')
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>ManualPilot 案例人工复核</title>
<style>body{font:16px system-ui;max-width:1000px;margin:30px auto;padding:18px;color:#233550}article{border:1px solid #d5deeb;border-radius:10px;padding:20px;margin:20px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f7fb;padding:15px;line-height:1.6}label{display:block;margin:12px 0}textarea{width:95%;min-height:60px}select,input,button{font:inherit;padding:8px}button{background:#224e88;color:white;border:0;border-radius:6px}.note{background:#fff1d8;padding:15px;line-height:1.7}</style>
<h1>20 题开发案例 · 人工复核</h1><p class="note">尚未运行真实模型，不显示准确率。全部来自同一份虚构手册，仅作开发集。请核对问题、引文支持与可接受答案；没有复核过的项保留待复核。认可案例不代表授权付费调用。</p>
<p>复核者 <input id="reviewer" placeholder="填写姓名或稳定标识"></p><label><input type="checkbox" id="attest">我已逐题核对选为认可的案例，认可当前问题和评分口径。</label>
<button id="export">导出复核记录</button><p id="notice">内容只在当前页面编辑，关闭前请导出；不会自动写回项目文件或发送到服务器。</p>'''+''.join(cards)+'''
<script>
const identity='''+seed+''';
document.getElementById('export').onclick=()=>{
 const reviewer=document.getElementById('reviewer').value.trim(), attested=document.getElementById('attest').checked;
 const decisions=[...document.querySelectorAll('select[data-id]')].map(e=>({case_id:e.dataset.id,decision:e.value,notes:document.querySelector('textarea[data-note="'+e.dataset.id+'"]').value}));
 if(decisions.some(x=>x.decision==='approve')&&(!reviewer||!attested)){document.getElementById('notice').textContent='导出认可项前，请填写复核者并勾选逐题复核声明。';return;}
 const result={...identity,reviewer,attested,reviewed_at:new Date().toISOString(),decisions};
 const blob=new Blob([JSON.stringify(result,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');
 a.href=url;a.download='manualpilot_case_review.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 document.getElementById('notice').textContent='已导出记录；原始候选集保持原样，真实调用仍未授权。';
};
</script></html>'''


def prepare(candidate_dir,output):
    os.environ['LANGSMITH_TRACING']=os.environ['LANGCHAIN_TRACING_V2']='false'
    from .local_tools import LocalManualTools
    from .qa_pipeline import OfflineQA
    from .demo_manual import create
    from .uploads import IngestionManager
    candidate_dir,output=Path(candidate_dir).resolve(),Path(output).resolve()
    inputs=load_rows(candidate_dir/'inputs.jsonl')
    ids=[r['case_id'] for r in inputs]
    if len(ids)!=20 or len(set(ids))!=20 or any(not re.fullmatch(r'DEMO_EVAL_\d{3}',i) for i in ids):
        raise ValueError('Expected the 20 uniquely identified demo development cases')
    for item in inputs:
        if set(item)!={'case_id','document_alias','initial_question','continuations'} or item['document_alias']!='DEMO_MANUAL':
            raise ValueError('Input-only schema mismatch; never mix scoring keys into execution inputs')
    output.mkdir(parents=True,exist_ok=False)
    tools=LocalManualTools.standalone(output/'state')
    protocol={'protocol_id':'manualpilot_matched_comparison_prepare_v1','execution_mode':'offline_request_preview',
              'configuration':tools.provenance,'candidate_sha256':{p.name:sha(p) for p in candidate_dir.iterdir() if p.is_file()},
              'source_sha256':{p.name:sha(p) for p in Path(__file__).parent.glob('*.py')},
              'generation':tools.config['generation'],'retrieval':tools.config['retrieval'],
              'chunking':tools.config['chunking'],'packing':tools.config['packing'],
              'arms':{'rag':'one initial BM25 K20 retrieval, rank packing, at most one generation request',
                      'agent':'rank strategy; adaptive search/read/clarify; at most six calls per task including continuations'},
              'controlled':'same source, initial question, model settings, final answer prompt and 4k prompt proxy budget',
              'declared_differences':['decision prompt','adaptive queries and page expansion','conditional clarification'],
              'primary_single_turn_cases':[i for i in ids if i not in {'DEMO_EVAL_013','DEMO_EVAL_014','DEMO_EVAL_015','DEMO_EVAL_016'}],
              'secondary_interaction_cases':['DEMO_EVAL_013','DEMO_EVAL_014','DEMO_EVAL_015','DEMO_EVAL_016'],
              'interaction_policy':'Do not give future replies to either arm upfront; record RAG as lacking a clarification loop. No pooled quality average across strata.',
              'agent_terminal_followup':'Not supported by resume; stop and record rather than silently creating a new task',
              'planned_max_calls_not_authorized':{'primary':112,'secondary':28,'total':140},
              'api_calls':0,'live_authorized':False,'approval_status':'pending','model_accuracy':None,
              'scope':'Same-source development comparison; no generalization or paper result claim'}
    save(output/'protocol.json',protocol)
    for name in ('inputs.jsonl','rubrics.jsonl','manifest.json'):
        shutil.copy2(candidate_dir/name,output/('candidate_'+name))
    source=create(output/'state/source.pdf')
    temporary=tools.upload_store.incoming();shutil.copyfile(source,temporary)
    job,_=tools.upload_store.accept(temporary,'ManualPilot_Demo.pdf')
    manager=IngestionManager(tools,tools.upload_store)
    try:
        manager.submit(job['id'])
    finally:
        manager.close()
    if tools.upload_store.load(job['id'])['status']!='ready':
        raise RuntimeError('Demonstration source ingestion failed')
    qa=OfflineQA(tools);previews=[]
    # Only inputs are used here. Rubrics are read later, exclusively for the human review page.
    for item in inputs:
        folder=output/'cases'/item['case_id'];folder.mkdir(parents=True)
        rag=qa.run(item['initial_question'],job['id'])
        agent,tokens=agent_first_request(tools,qa,job['id'],item['initial_question'])
        save(folder/'rag_preview.json',rag)
        save(folder/'agent_initial_request.json',{'request_descriptor':agent,'prompt_tokens_proxy':tokens,
                                                'actual_provider_usage':None,'execution_status':'not_run'})
        previews.append({'case_id':item['case_id'],'rag_candidates':len(rag['assembly']['selected'])+len(rag['assembly']['skipped']),
                         'rag_prompt_tokens_proxy':rag['assembly']['full_prompt_tokens_proxy'],
                         'agent_initial_tokens_proxy':tokens,'generation_executed':False,
                         'execution_status':'not_run','future_replies_delivered':0})
    rubric_rows=load_rows(candidate_dir/'rubrics.jsonl')
    rubrics={r['case_id']:r for r in rubric_rows}
    if len(rubric_rows)!=20 or set(rubrics)!=set(ids):
        raise ValueError('Review rubric IDs do not match the execution inputs')
    for rubric in rubrics.values():
        for cite in rubric['supporting_quotes']:
            text=tools.read_page(job['id'],cite['page'])['text']
            if ' '.join(cite['quote'].split()) not in ' '.join(text.split()):
                raise RuntimeError('Rubric quote does not match the newly ingested source')
    binding={'review_schema':'manualpilot_case_review_v1','inputs_sha256':sha(output/'candidate_inputs.jsonl'),
             'rubrics_sha256':sha(output/'candidate_rubrics.jsonl'),'protocol_sha256':sha(output/'protocol.json')}
    (output/'review.html').write_text(review_html(inputs,rubrics,binding),encoding='utf-8')
    save(output/'review_template.json',{**binding,'reviewer':None,'attested':False,'reviewed_at':None,
                                      'decisions':[{'case_id':i,'decision':'pending','notes':''} for i in ids]})
    save(output/'preflight_report.json',{'previews':previews,'source_document':tools.document_provenance(job['id']),
                                        'api_calls':0,'model_accuracy':None,'human_approved':False})
    files=[p for p in output.rglob('*') if p.is_file() and 'state' not in p.relative_to(output).parts]
    save(output/'artifact_lock.json',{p.relative_to(output).as_posix():sha(p) for p in files})
    return {'output':str(output),'cases_prepared':len(previews),'primary':16,'secondary':4,'api_calls':0,'live_authorized':False}


def check_review(prepared,review_file):
    prepared=Path(prepared)
    lock=json.loads((prepared/'artifact_lock.json').read_text(encoding='utf-8'))
    for name,expected in lock.items():
        if sha(prepared/name)!=expected:
            raise RuntimeError('Prepared artifact drift: '+name)
    protocol=json.loads((prepared/'protocol.json').read_text(encoding='utf-8'))
    if protocol['source_sha256']!={p.name:sha(p) for p in Path(__file__).parent.glob('*.py')}:
        raise RuntimeError('Prepared application code changed; prepare a new version')
    from .local_tools import LocalManualTools
    source=json.loads((prepared/'preflight_report.json').read_text(encoding='utf-8'))['source_document']
    tools=LocalManualTools.standalone(prepared/'state')
    if tools.document_provenance(source['doc_id'])!=source:
        raise RuntimeError('Prepared source/index version changed')
    review=json.loads(Path(review_file).read_text(encoding='utf-8'))
    template=json.loads((prepared/'review_template.json').read_text(encoding='utf-8'))
    for key in ('review_schema','inputs_sha256','rubrics_sha256','protocol_sha256'):
        if review.get(key)!=template[key]:
            raise ValueError('Review binding mismatch: '+key)
    rows=review.get('decisions',[])
    if not isinstance(rows,list) or not all(isinstance(r,dict) for r in rows):
        raise ValueError('Review decisions must be objects')
    ids=[r.get('case_id') for r in rows]
    if ids!=[r['case_id'] for r in template['decisions']]:
        raise ValueError('Review must cover each case exactly once in the assigned order')
    if any(r.get('decision') not in {'pending','approve','revise','defer'} for r in rows):
        raise ValueError('Unknown review decision')
    approved=[r['case_id'] for r in rows if r['decision']=='approve']
    if approved and (not isinstance(review.get('reviewer'),str) or not review['reviewer'].strip()
                     or review.get('attested') is not True or not review.get('reviewed_at')):
        raise ValueError('Approvals need reviewer identity, date and explicit attestation')
    if approved:
        try:
            if datetime.fromisoformat(review['reviewed_at']).tzinfo is None:
                raise ValueError('Timestamp requires a timezone')
        except (TypeError,ValueError) as exc:
            raise ValueError('Review date must be an ISO timestamp with timezone') from exc
    return {'approved_case_ids':approved,'human_review_present':bool(approved),'pending_or_excluded':20-len(approved),
            'reviewer_identity_authenticated':False,'live_authorized':False,'api_calls':0,
            'note':'Local review is an attestation, not identity authentication or paid-call authorization.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    prep=commands.add_parser('prepare');prep.add_argument('--candidates',type=Path,required=True)
    prep.add_argument('--output',type=Path,required=True)
    check=commands.add_parser('check-review');check.add_argument('--prepared',type=Path,required=True)
    check.add_argument('--review',type=Path,required=True)
    args=parser.parse_args()
    result=prepare(args.candidates,args.output) if args.command=='prepare' else check_review(args.prepared,args.review)
    print(json.dumps(result,ensure_ascii=False,indent=2))

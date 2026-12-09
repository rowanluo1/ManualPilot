'use strict';
(() => {
  const {icon, hydrateIcons, esc} = window.MP_UI;
  const $ = id => document.getElementById(id);
  const labels={queued:'排队中',running:'调查中',waiting_user:'等待补充',completed:'已完成',abstained:'证据不足',failed:'执行失败',cancelled:'已取消',interrupted:'执行中断'};
  const uploadLabels={queued:'等待解析',processing:'正在解析',ready:'可用',failed:'解析失败',interrupted:'解析中断',needs_ocr_or_text:'需要 OCR 或文本',invalid:'索引需重建'};
  const eventNames={task_started_or_resumed:'任务开始或继续',model_call_started:'模型调用开始',model_call_finished:'模型调用结束',action_selected:'选择工具动作',search_completed:'检索完成',page_read:'读取原页',evidence_assembled:'证据已组装',citation_rejected:'引用未通过来源校验',attribution_checked:'型号标题核验',assessment_skipped:'跳过额外判定',assessment_finished:'必要性判定完成',assessment_reused:'复用已有判定',assessment_pool_prepared:'准备候选池',assessment_pool_truncated:'截取候选池',task_stopped:'任务停止',attribution_needs_user_input:'需要补充归属信息'};
  const actionNames={search:'搜索手册',read_page:'读取原页',clarify:'请求补充',answer:'引用回答',abstain:'保留证据缺口'};
  const state={info:null,tasks:[],uploads:[],active:null,nav:'workspace',taskId:null,refs:[],selectedRef:null,source:null,zoom:125,showArchived:false,docQuery:'',busy:false,taskEpoch:0,sourceEpoch:0,searchEpoch:0,renderKey:'',newMode:true};
  let taskTimer,uploadTimer,toastTimer,sourceController,sourceObjectUrl,cluesController;
  const scripted=t=>t?.evaluation_execution_mode==='scripted_fixture';
  const docName=id=>state.info?.manuals.find(m=>m.doc_id===id)?.title || state.uploads.find(m=>m.id===id)?.filename || id || '未知文档';
  const tone=status=>status==='completed'?'success':status==='waiting_user'?'waiting':'neutral';
  function toast(text){clearTimeout(toastTimer);$('toast').textContent=text;$('toast').hidden=false;toastTimer=setTimeout(()=>$('toast').hidden=true,5000);}
  function notice(text){$('networkNotice').textContent=text||'';$('networkNotice').hidden=!text;}
  function formError(text){$('formError').textContent=text||'';$('formError').hidden=!text;}
  async function api(path,method='GET',body,signal){
    const response=await fetch(path,{method,signal,headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});
    let value;try{value=await response.json();}catch{throw new Error('服务未返回有效数据，请检查连接。');}
    if(!response.ok)throw new Error(typeof value.detail==='string'?value.detail:JSON.stringify(value.detail||`HTTP ${response.status}`));
    return value;
  }
  function canCall(){return !!state.info?.live_enabled&&!!state.info?.model_ready&&state.info.budget.used<state.info.budget.cap;}
  function callReason(){if(!state.info)return '服务未连接，请刷新服务状态。';if(!state.info.live_enabled)return '离线模式：可以查阅原文和历史。真实问答需显式启用。';if(!state.info.model_ready)return '尚未配置模型，当前可以查阅原文和历史。';if(state.info.budget.used>=state.info.budget.cap)return '调用额度已用完，当前可以查阅历史。';return '发送将调用 DeepSeek Flash；Ctrl + Enter 发送。';}
  function syncControls(){
    const t=state.active,readOnly=scripted(t),waiting=t?.status==='waiting_user';
    const running=t&&['queued','running'].includes(t.status);
    $('sendButton').disabled=state.busy||readOnly||running||!canCall()||!$('manualSelect').value||(t?.status==='interrupted');
    $('sendButton').setAttribute('aria-label',waiting?'补充并继续':'开始调查');
    $('questionInput').maxLength=waiting?2000:3000;
    $('questionInput').placeholder=waiting?'补充设备型号或使用条件…':'输入问题，请注明设备型号与使用条件…';
    $('questionInput').disabled=readOnly||running||state.busy||t?.status==='interrupted';
    $('composerHint').textContent=readOnly?'脚本演示记录只读；可以查看来源、执行过程并导出。':running?'任务正在执行。切换页面不会取消任务。':t?.status==='interrupted'?'任务曾中断，请核对记录后显式继续。':callReason();
    $('manualSelect').disabled=state.busy||readOnly||waiting||running||t?.status==='interrupted';
    $('exportButton').disabled=!t;
    const guarded=$('strategySelect').querySelector('[value="guarded_repair"]');guarded.disabled=$('manualSelect').value!=='brx';
    if(guarded.disabled&&$('strategySelect').value==='guarded_repair')$('strategySelect').value='rank';
  }
  function renderHistory(){
    const q=$('taskSearch').value.trim().toLowerCase();
    document.querySelector('.sidebar-section .count').textContent=state.tasks.length;
    const content=state.tasks.filter(t=>(t.fixture_title||t.question).toLowerCase().includes(q)).map(t=>`<button class="task-item ${t.id===state.taskId?'selected':''}" data-task="${esc(t.id)}" ${t.id===state.taskId?'aria-current="true"':''}>${icon(t.status==='waiting_user'?'clock':'message')}<span class="task-copy"><strong>${esc(t.fixture_title||t.question)}</strong><small class="${t.status==='completed'?'success-text':t.status==='waiting_user'?'waiting-text':''}"><span class="dot"></span>${esc(labels[t.status]||t.status)}${scripted(t)?' · 脚本':''}</small></span></button>`).join('')||'<p class="helper">没有匹配的任务。可新建调查或查看演示案例。</p>';
    $('taskList').innerHTML=content;$('mobileTasks').innerHTML=content;
  }
  async function refreshInfo(){
    const [info,tasks,uploads]=await Promise.all([api('/api/info'),api('/api/tasks'),api('/api/uploads')]);
    state.info=info;state.tasks=tasks;state.uploads=uploads;
    const chosen=$('manualSelect').value;
    $('manualSelect').innerHTML=info.manuals.map(m=>`<option value="${esc(m.doc_id)}">${esc(m.title||m.doc_id)}</option>`).join('')||'<option value="">请先添加文本 PDF</option>';
    const selected=state.active?.document_id||chosen;
    if(info.manuals.some(m=>m.doc_id===selected))$('manualSelect').value=selected;
    else if(state.active){const option=new Option(`${docName(selected)}（当前不可新建调查）`,selected);option.disabled=true;$('manualSelect').add(option);$('manualSelect').value=selected;}
    $('connectionBadge').textContent=!info.live_enabled?'离线模式 · 不调用付费接口':info.model_ready?'真实调用已启用':'模型未配置';
    $('runtimeModel').textContent=info.model==='deepseek-flash'?'DeepSeek Flash':info.model;
    $('runtimeMode').textContent=!info.live_enabled?'离线模式':info.model_ready?'真实调用已启用':'模型未配置';
    $('runtimeQuota').textContent=`${info.budget.used} / ${info.budget.cap} 次`;
    renderHistory();syncControls();
    if(state.nav==='library')renderLibraryRows();if(state.nav==='examples')renderExamples();
    clearTimeout(uploadTimer);if(uploads.some(u=>['queued','processing'].includes(u.status)))uploadTimer=setTimeout(()=>refreshInfo().catch(e=>notice(e.message)),1200);
  }
  function setView(view){$('workspace').classList.toggle('source-view',view==='source');$('answerTab').setAttribute('aria-selected',String(view!=='source'));$('sourceTab').setAttribute('aria-selected',String(view==='source'));}
  function setNav(nav){
    if(state.nav!==nav)++state.searchEpoch;
    state.nav=nav;$('workspace').hidden=nav!=='workspace';$('library').hidden=nav!=='library';$('examples').hidden=nav!=='examples';
    $('sectionTitle').textContent={workspace:'调查工作台',library:'本地文档库',examples:'脚本案例回放'}[nav];
    $('breadcrumb').hidden=nav!=='workspace';
    document.querySelectorAll('[data-nav]').forEach(el=>{el.classList.toggle('active',el.dataset.nav===nav);if(el.dataset.nav===nav)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');});
    if(nav==='library')renderLibrary();if(nav==='examples')renderExamples();closeDialog('historyDialog');
  }
  function clearSource(){
    closeDialog('pageCluesDialog');
    ++state.sourceEpoch;sourceController?.abort();state.source=null;$('viewer').hidden=true;$('sourceEmpty').hidden=false;
    $('highlightOverlay').replaceChildren();$('pageImage').removeAttribute('src');$('sourceDocument').textContent='选择引用或检索片段';
    if(sourceObjectUrl){URL.revokeObjectURL(sourceObjectUrl);sourceObjectUrl=null;}
  }
  function newTask(doc){
    ++state.taskEpoch;++state.searchEpoch;clearTimeout(taskTimer);state.taskId=null;state.active=null;state.renderKey='';state.newMode=true;state.refs=[];state.selectedRef=null;
    clearSource();renderCitationTabs();setNav('workspace');setView('answer');formError('');notice('');$('questionInput').value='';
    if(doc)$('manualSelect').value=doc;
    $('taskTitle').textContent='新建调查';$('taskTitle').removeAttribute('title');$('taskStatus').textContent='待提问';$('taskStatus').className='status neutral';$('taskMeta').textContent='选择手册后开始';$('breadcrumb').textContent='/ 新建调查';
    $('answerContent').innerHTML=`<div class="empty-answer">${icon('file-search')}<h2>从一个手册问题开始</h2><p>先选择手册，再写清设备型号、参数与使用条件。回答与引用来源会保留在同一任务里。</p><p class="training-note">${esc(callReason())}</p><div class="example-questions"><button data-nav="library">查阅文档与检索原文 ${icon('arrow-right')}</button><button data-nav="examples">查看已有脚本案例 ${icon('arrow-right')}</button></div></div>`;syncControls();
  }
  function references(t){return (t.answer?.evidence||[]).map((c,index)=>{
    const matches=t.validation?.citations?.find(x=>x.citation_index===index)?.quote_source_locations||[];
    const unique=[...new Map(matches.map(x=>[`${x.char_start}:${x.char_end}`,x])).values()];
    return {id:`citation-${index}`,document_id:c.doc_id,page:c.page,text:c.quote,span:unique.length===1?unique[0]:null};
  });}
  function renderCitationTabs(){
    const label=state.refs[0]?.kind==='search'?'片段':'引用';$('sourceCount').textContent=`${state.refs.length} 条${label}`;
    $('citationTabs').innerHTML=state.refs.map((c,i)=>`<button class="citation-tab ${state.selectedRef===c.id?'active':''}" data-cite="${esc(c.id)}" aria-pressed="${state.selectedRef===c.id}">${label} ${i+1} · PDF ${Number(c.page)}</button>`).join('');
  }
  function renderTask(t){
    state.active=t;state.newMode=false;state.taskId=t.id;const title=t.fixture_title||t.question;$('taskTitle').textContent=title.length>90?title.slice(0,90)+'…':title;$('taskTitle').title=title;
    $('taskStatus').textContent=labels[t.status]||t.status;$('taskStatus').className=`status ${tone(t.status)}`;
    $('taskMeta').textContent=`${docName(t.document_id)} · ${scripted(t)?'脚本案例（只读）':'持久化任务'}`;
    $('breadcrumb').textContent=`/ ${t.target_model||docName(t.document_id)}`;
    const key=JSON.stringify(t);if(key===state.renderKey){syncControls();return;}state.renderKey=key;
    const scroll=$('answerContent').scrollTop,opened=[...$('answerContent').querySelectorAll('details[open]')].map(d=>d.dataset.key);
    const messages=(t.messages||[]).map((m,i)=>`<div class="question-block"><div class="person-line">${icon('user')}${i?'补充信息':'你的问题'}</div><p>${esc(m.content)}</p></div>`).join('');
    let answer='';
    if(t.answer?.answer)answer=`<div class="answer-body"><h2>${t.status==='abstained'?'当前证据不足以确认':'回答'}</h2><p class="answer-text">${esc(t.answer.answer)}</p></div>`;
    else if(t.status==='waiting_user')answer=`<div class="clarify-box"><h3>需要补充信息</h3><p>${esc(t.clarification||'请补充设备型号或使用条件。')}</p></div>`;
    else if(['running','queued'].includes(t.status))answer=`<div class="answer-body"><h2>${labels[t.status]}</h2><p>${esc(eventNames[t.events?.at(-1)?.event]||'正在等待服务端返回进度…')}</p></div>`;
    else answer=`<div class="answer-body"><h2>${esc(labels[t.status]||t.status)}</h2><p>${esc(t.error||'此任务尚无可展示的回答。')}</p></div>`;
    const refs=references(t),newSignature=JSON.stringify(refs),oldSignature=JSON.stringify(state.refs);
    state.refs=refs;
    const citations=refs.map((c,i)=>`<button class="source-jump" data-cite="${c.id}"><span class="cite ${state.selectedRef===c.id?'active':''}">${i+1}</span><span><strong>${esc(docName(c.document_id))} · PDF ${Number(c.page)}</strong><small>${esc(c.text)}</small></span>${icon('arrow-right')}</button>`).join('');
    const events=(t.events||[]).map(e=>`<li><strong>${esc(eventNames[e.event]||e.event)}${e.action?.action?' · '+esc(actionNames[e.action.action]||e.action.action):''}</strong>${e.query?esc(e.query):e.page?'PDF '+Number(e.page):e.status?esc(e.status):''}<details><summary>查看记录</summary><pre>${esc(JSON.stringify(e,null,2))}</pre></details></li>`).join('');
    const usage=scripted(t)?'脚本响应步骤 '+t.call_attempts+' · 真实 API 调用 0 · token 用量不适用':`模型调用 ${t.call_attempts}/${t.call_limit} · 已报告 ${t.usage?.total_tokens??0} token${t.usage_complete?'':'（部分或全部用量未知）'}`;
    const controls=!scripted(t)?`${['queued','running','waiting_user','interrupted'].includes(t.status)?'<button id="cancelTask" class="button secondary">取消任务</button>':''}${t.status==='interrupted'?`<button id="recoverTask" class="button primary" ${canCall()?'':'disabled'}>继续中断任务</button>`:''}`:'';
    const snippets=(t.evidence||[]).slice(0,20).map((s,i)=>`<details><summary>${esc(docName(s.document_id))} · PDF ${Number(s.page)}</summary><p>${esc(s.text)}</p><button class="text-button" data-evidence="${i}">查看对应原页</button></details>`).join('');
    $('answerContent').innerHTML=messages+`<article><div class="assistant-line"><span class="assistant-mark">${icon('file-search')}</span>ManualPilot<span class="script-label">${scripted(t)?'固定脚本 · 非实时生成':'任务执行记录'}</span></div>${t.fixture_notice?`<p class="fixture-notice">${esc(t.fixture_notice)}</p>`:''}${answer}${citations}${t.error&&t.answer?`<p class="error-message">${esc(t.error)}</p>`:''}<div class="task-actions">${controls}</div></article><details class="execution" data-key="events"><summary>${icon('chevron-right')}执行过程<span>${scripted(t)?'预置回放':'服务端记录'}</span></summary><ol class="event-list">${events||'<li>暂无事件记录。</li>'}</ol></details><details class="usage" data-key="usage"><summary>${icon('chevron-right')}用量与任务详情</summary><div class="usage-content"><p>${esc(usage)}</p><p>任务 ID：${esc(t.id)}</p><p>检索排序：${t.retrieval_ranking==='local_minilm'?'领域微调 MiniLM':'BM25'}</p><p>证据策略：${esc(t.assembly?.strategy||t.assembly_strategy||'尚未装配')}</p>${t.assembly?.fallback_reason?`<p>回退原因：${esc(t.assembly.fallback_reason)}</p>`:''}${t.assembly?.repair_incomplete?'<p>仍有预测必需块未装入。</p>':''}${t.assembly?.full_prompt_tokens_proxy!=null?`<p>完整提示预算估算：${Number(t.assembly.full_prompt_tokens_proxy)} / ${Number(t.assembly.budget)} token（非供应商实际用量）</p>`:''}</div></details><details class="execution" data-key="evidence"><summary>${icon('chevron-right')}候选证据<span>${t.evidence?.length||0} 块</span></summary><div class="evidence-list">${snippets||'<p class="helper">暂无候选证据。</p>'}</div></details>`;
    opened.forEach(k=>$('answerContent').querySelector(`details[data-key="${k}"]`)?.setAttribute('open',''));
    $('answerContent').scrollTop=scroll;renderCitationTabs();syncControls();
    if(newSignature!==oldSignature){state.selectedRef=refs[0]?.id||null;if(refs.length)selectCitation(state.selectedRef,false);else clearSource();}
  }
  async function openTask(id){
    const epoch=++state.taskEpoch;++state.searchEpoch;clearTimeout(taskTimer);clearSource();state.taskId=id;state.active=null;state.refs=[];state.selectedRef=null;state.renderKey='';setNav('workspace');setView('answer');closeDialog('historyDialog');$('questionInput').value='';formError('');notice('');
    $('answerContent').innerHTML='<p class="helper">正在读取任务记录…</p>';$('sendButton').disabled=true;renderHistory();
    async function poll(){
      try{const t=await api(`/api/tasks/${encodeURIComponent(id)}`);if(epoch!==state.taskEpoch)return;renderTask(t);await refreshInfo();if(epoch===state.taskEpoch&&['queued','running'].includes(t.status))taskTimer=setTimeout(poll,1000);}
      catch(e){if(epoch===state.taskEpoch)notice(`读取任务失败：${e.message} 可点击当前任务重新读取，不会自动重试模型请求。`);}
    }
    await poll();
  }
  async function mutateTask(kind,reply){
    if(state.busy||!state.active||scripted(state.active))return;
    if(kind==='resume'&&!canCall()){formError(callReason());return;}
    const id=state.active.id;state.busy=true;syncControls();formError('');
    try{await api(`/api/tasks/${id}/${kind}`,'POST',kind==='resume'?{reply}:{});if(kind==='cancel')toast('已提交取消；已发出的模型请求仍可能完成并消耗 token。');if(state.taskId===id){$('questionInput').value='';await openTask(id);}}
    catch(e){formError(e.message+'；请核对历史状态后再操作，不会自动重试。');}
    finally{state.busy=false;syncControls();}
  }
  async function send(event){
    event.preventDefault();if(state.busy)return;formError('');const text=$('questionInput').value.trim();
    if(!text){formError('请先输入问题或补充信息。');return;}
    if(scripted(state.active)){formError('脚本案例只读，请新建真实调查。');return;}
    if(!canCall()){formError(callReason());return;}
    if(state.active?.status==='waiting_user'){await mutateTask('resume',text);return;}
    if(state.active&&['queued','running','interrupted'].includes(state.active.status))return;
    const document_id=$('manualSelect').value;if(!state.info.manuals.some(m=>m.doc_id===document_id)){formError('所选手册当前不可用，请在文档库检查。');return;}
    const epoch=state.taskEpoch;state.busy=true;syncControls();
    try{const response=await api('/api/tasks','POST',{document_id,question:text,strategy:$('strategySelect').value,retrieval_ranking:$('agentRanking').value});if(epoch===state.taskEpoch)await openTask(response.id);else await refreshInfo();}
    catch(e){formError(e.message+'；若请求结果不确定，请先查看任务历史，避免重复提交。');await refreshInfo().catch(()=>{});}
    finally{state.busy=false;syncControls();}
  }
  function selectCitation(id,reveal=true){
    const ref=state.refs.find(r=>r.id===id);if(!ref)return;state.selectedRef=id;renderCitationTabs();
    document.querySelectorAll('.source-jump[data-cite] .cite').forEach(el=>el.classList.toggle('active',el.parentElement.dataset.cite===id));
    loadSource(ref.document_id,ref.page,ref.text,ref.span);
    if(reveal&&matchMedia('(max-width:1099px)').matches){setView('source');$('sourceTab').focus();}
  }
  async function showPageClues(){
    const source=state.source;
    if(!source)return;
    cluesController?.abort();
    const controller=new AbortController();
    cluesController=controller;
    const content=$('pageCluesContent');
    $('pageCluesPage').textContent=`${docName(source.doc)} · PDF ${source.page}`;
    content.textContent='正在读取本页线索…';
    openDialog('pageCluesDialog');
    try{
      const path=`/api/manuals/${encodeURIComponent(source.doc)}/pages/${source.page}/metadata`;
      const metadata=await api(path,'GET',undefined,controller.signal);
      if(controller.signal.aborted||state.source!==source)return;
      const headings=(metadata.applicability?.heading_locations||[]).map(item=>({...item,text:item.model}));
      const groups=[
        ['型号标题',headings,metadata.applicability?.status==='unsupported'?'此手册暂不支持型号标题识别。':'本页未识别到明确型号标题。'],
        ['表头与规格线索',metadata.table_header_candidates||[],'本页未识别到表头线索。'],
        ['条件与脚注线索',metadata.condition_candidates||[],'本页未识别到条件线索。'],
      ];
      content.replaceChildren();
      for(const [title,candidates,empty] of groups){
        const section=document.createElement('section');
        const heading=document.createElement('h3');
        heading.textContent=title;
        section.append(heading);
        if(!candidates.length){
          const message=document.createElement('p');
          message.className='helper';
          message.textContent=empty;
          section.append(message);
        }
        for(const candidate of candidates){
          const button=document.createElement('button');
          button.type='button';
          button.className='page-clue';
          button.textContent=candidate.text;
          button.addEventListener('click',()=>{
            if(state.source!==source)return;
            closeDialog('pageCluesDialog');
            loadSource(source.doc,source.page,candidate.text,candidate,true);
          });
          section.append(button);
        }
        content.append(section);
      }
    }catch(error){
      if(controller.signal.aborted||state.source!==source)return;
      content.textContent='本页线索读取失败。';
      const retry=document.createElement('button');
      retry.type='button';
      retry.className='text-button';
      retry.textContent='重新读取线索';
      retry.addEventListener('click',showPageClues);
      content.append(retry);
    }
  }
  async function loadSource(doc,page,quote=null,span=null,isClue=false){
    closeDialog('pageCluesDialog');
    const epoch=++state.sourceEpoch;sourceController?.abort();sourceController=new AbortController();const signal=sourceController.signal;
    state.source={doc,page,quote,span,isClue};$('sourceEmpty').hidden=true;$('viewer').hidden=false;$('pageCanvas').hidden=true;$('imageError').hidden=true;
    const reference=state.refs.find(ref=>ref.id===state.selectedRef);
    $('returnToReference').hidden=!reference||(!isClue&&reference.document_id===doc&&reference.page===page&&reference.text===quote);
    $('highlightOverlay').replaceChildren();$('highlightOverlay').hidden=true;$('quoteText').textContent=quote||'当前展示原始页，未选择特定引用。';
    $('locationLabel').textContent='正在加载原页…';$('locationLabel').className='location-label';$('sourceDocument').textContent=docName(doc);
    const pages=state.info?.manuals.find(m=>m.doc_id===doc)?.pages||state.uploads.find(m=>m.id===doc)?.pages;
    $('pageLabel').textContent=pages?`${page} / ${pages}`:`PDF ${page}`;$('prevPage').disabled=page<=1;$('nextPage').disabled=!!pages&&page>=pages;
    $('pdfLink').href=`/api/manuals/${encodeURIComponent(doc)}/pdf#page=${page}`;applyZoom();
    const prefix=`/api/manuals/${encodeURIComponent(doc)}/pages/${page}`;
    const locationPromise=quote?api(prefix+'/locate','POST',{quote,...(span?{char_start:span.char_start,char_end:span.char_end}:{})},signal).catch(e=>({status:'unavailable',reason:e.message})):Promise.resolve(null);
    try{
      const response=await fetch(prefix+'/image',{signal});if(!response.ok)throw new Error(`原页读取失败（HTTP ${response.status}）`);
      const url=URL.createObjectURL(await response.blob());let transferred=false;
      try{const image=new Image();image.src=url;await image.decode();if(epoch!==state.sourceEpoch)return;
        if(sourceObjectUrl)URL.revokeObjectURL(sourceObjectUrl);sourceObjectUrl=url;transferred=true;$('pageImage').src=url;$('pageImage').alt=`${docName(doc)} · PDF 物理第 ${page} 页`;$('pageCanvas').hidden=false;
        const location=await locationPromise;if(epoch!==state.sourceEpoch)return;
        if(location?.status==='located'){
          $('highlightOverlay').setAttribute('viewBox',`0 0 ${Number(location.page_width)} ${Number(location.page_height)}`);
          for(const r of location.rectangles){const rect=document.createElementNS('http://www.w3.org/2000/svg','rect');for(const [key,value] of Object.entries({x:r[0],y:r[1],width:r[2]-r[0],height:r[3]-r[1]}))rect.setAttribute(key,String(value));$('highlightOverlay').append(rect);}
          $('highlightOverlay').hidden=false;$('locationLabel').innerHTML=icon('check')+(isClue?'已定位本页线索':'已定位原文');$('locationLabel').className='location-label';
          const marker=$('highlightOverlay').querySelector('rect');
          if(marker){
            const viewport=$('pdfViewport');
            const position=marker.getBoundingClientRect();
            const bounds=viewport.getBoundingClientRect();
            viewport.scrollTop+=position.top-bounds.top-32;
            viewport.scrollLeft+=position.left-bounds.left-32;
          }
        }else{
          $('locationLabel').textContent=quote?`仅展示原页 · 无法可靠定位${isClue?'线索':'文字'}`:reference&&reference.document_id===doc&&reference.page!==page?`当前 PDF ${page} · 所选来源在 PDF ${reference.page}`:'已打开原始页';
          $('locationLabel').className='location-label degraded';
          $('pdfViewport').scrollTop=0;
          $('pdfViewport').scrollLeft=0;
        }
      }finally{if(!transferred)URL.revokeObjectURL(url);}
    }catch(e){if(epoch===state.sourceEpoch&&e.name!=='AbortError'){$('pageCanvas').hidden=true;$('imageError').hidden=false;$('locationLabel').textContent=e.message;$('locationLabel').className='location-label degraded';}}
  }
  function applyZoom(){$('zoomLabel').textContent=state.zoom+'%';$('pageCanvas').style.width=state.zoom+'%';$('zoomOut').disabled=state.zoom<=100;$('zoomIn').disabled=state.zoom>=175;}
  function renderLibrary(){
    $('library').innerHTML=`<div class="page-intro"><div><h1>本地文档库</h1><p>上传文本 PDF，查看索引状态并检索原文。可选择 BM25 或本地微调模型重排，不调用付费接口。</p></div><button class="button primary" id="addPdf">${icon('upload')}添加 PDF</button></div><p id="uploadNotice" class="library-note" role="status"></p><div class="library-tools"><label class="search-box">${icon('search')}<input id="docSearch" type="search" aria-label="搜索文档名称" placeholder="搜索文档名称" value="${esc(state.docQuery)}"></label><label class="archive-filter"><input id="archiveFilter" type="checkbox" ${state.showArchived?'checked':''}>显示已归档文档</label></div><div id="docResults"></div><form id="searchForm" class="document-search"><label for="libraryQuery">在所选手册中检索</label><div><select id="searchManual" aria-label="检索手册">${(state.info?.manuals||[]).map(m=>`<option value="${esc(m.doc_id)}">${esc(m.title||m.doc_id)}</option>`).join('')}</select><input id="libraryQuery" placeholder="例如 overcurrent trip" maxlength="500" required><select id="rankingMode" aria-label="证据排序方式"><option value="bm25">BM25 检索</option><option value="local_minilm" ${state.info?.local_reranker?.available?'':'disabled'}>微调 MiniLM 重排${state.info?.local_reranker?.available?'':'（未配置）'}</option></select><button class="button secondary" id="searchButton">检索原文</button></div></form><p class="library-note">文本 PDF 上限 25 MiB；扫描页需先 OCR。归档保留文件，可以恢复。实际检索目前以英文为主。</p>`;
    renderLibraryRows();
  }
  function renderLibraryRows(){
    if(!$('docResults'))return;const q=state.docQuery.trim().toLowerCase();
    const bundled=(state.info?.manuals||[]).filter(m=>m.origin!=='local_upload').map(m=>({...m,id:m.doc_id,filename:m.title||m.doc_id,status:'ready'}));
    const rows=[...state.uploads,...bundled].filter(m=>(state.showArchived||!m.archived)&&m.filename.toLowerCase().includes(q));
    $('docResults').innerHTML=rows.length?`<table class="doc-table"><thead><tr><th scope="col">文档</th><th scope="col">状态</th><th scope="col">页数</th><th scope="col">操作</th></tr></thead><tbody>${rows.map(m=>`<tr><td class="doc-name">${esc(m.filename)}<small>${m.sha256?'本地上传':'已有语料'}${m.error?' · '+esc(m.error):''}${m.warnings?.length?' · 含解析警告，请核对原文':''}</small></td><td><span class="status ${m.status==='ready'&&!m.archived?'success':'neutral'}">${esc(m.archived?'已归档':uploadLabels[m.status]||m.status)}</span></td><td>${m.pages??'—'}</td><td><div class="table-actions">${m.status==='ready'&&!m.archived?`<button data-view-doc="${esc(m.id)}">查看</button><button data-ask-doc="${esc(m.id)}">调查</button>`:''}${m.sha256?`${m.archived||!['queued','processing'].includes(m.status)?`<button data-upload-action="${m.archived?'restore':'archive'}" data-doc="${esc(m.id)}">${m.archived?'恢复':'归档'}</button>`:''}${!m.archived&&['ready','failed','interrupted','invalid'].includes(m.status)?`<button data-upload-action="retry" data-doc="${esc(m.id)}">${m.status==='ready'?'重建索引':'重新解析'}</button>`:''}`:''}</div></td></tr>`).join('')}</tbody></table>`:'<div class="library-empty">暂无匹配文档。添加文本 PDF，或调整筛选条件。</div>';
    if($('searchManual')){const chosen=$('searchManual').value;$('searchManual').innerHTML=(state.info?.manuals||[]).map(m=>`<option value="${esc(m.doc_id)}">${esc(m.title||m.doc_id)}</option>`).join('');if([...$('searchManual').options].some(o=>o.value===chosen))$('searchManual').value=chosen;}
  }
  function renderExamples(){
    const examples=state.tasks.filter(scripted);
    $('examples').innerHTML=`<div class="page-intro"><div><h1>脚本案例回放</h1><p>读取服务端已有的固定脚本记录，仅检查工程流程，不代表真实模型效果。记录只读，不能继续为真实模型任务。</p></div></div><div class="example-list">${examples.map(t=>`<button class="example-row" data-task="${esc(t.id)}">${icon('file-search')}<span><strong>${esc(t.fixture_title||t.question)}</strong><small>${esc(labels[t.status]||t.status)} · 固定脚本</small></span>${icon('arrow-right')}</button>`).join('')||'<p class="helper">当前数据目录没有脚本案例；不会自动创建或运行评测。</p>'}</div>`;
  }
  async function search(event){
    event.preventDefault();const doc=$('searchManual').value,query=$('libraryQuery').value.trim();if(!doc||!query)return;
    const ranking=$('rankingMode')?.value||'bm25';const epoch=++state.searchEpoch;$('searchButton').disabled=true;$('searchButton').textContent=ranking==='local_minilm'?'本地模型评分中…':'检索中…';
    try{const result=await api(`/api/manuals/${encodeURIComponent(doc)}/search?query=${encodeURIComponent(query)}&ranking=${encodeURIComponent(ranking)}`);if(epoch!==state.searchEpoch)return;
      newTask(doc);setNav('workspace');$('taskTitle').textContent='原文检索结果';$('taskStatus').textContent='未生成答案';$('taskMeta').textContent=docName(doc);
      const hits=result.results||[];state.refs=hits.map((s,i)=>({id:`search-${i}`,kind:'search',document_id:s.document_id,page:s.page,text:s.text,span:s}));
      $('answerContent').innerHTML=`<div class="answer-body"><h2>原文检索结果</h2><p>搜索：${esc(query)}。${result.ranking==='local_minilm'?'已使用领域微调 MiniLM 在本机重新评分。':'使用 BM25 排序。'}以下是相关片段，不代表证据充分。</p></div>`+state.refs.map((s,i)=>`<button class="source-jump" data-cite="${s.id}"><span class="cite">${i+1}</span><span><strong>${esc(docName(s.document_id))} · PDF ${Number(s.page)}</strong>${s.span?.reranker_score!=null?`<small>模型分数 ${Number(s.span.reranker_score).toFixed(3)} · BM25 原排名 ${Number(s.span.bm25_rank)}（分数不是正确概率）</small>`:''}<small>${esc(s.text)}</small></span>${icon('arrow-right')}</button>`).join('')+(hits.length?'':'<p class="helper">没有找到匹配片段。</p>');
      state.selectedRef=state.refs[0]?.id||null;renderCitationTabs();if(state.selectedRef)selectCitation(state.selectedRef,false);
    }catch(e){toast(e.message);}finally{if($('searchButton')){$('searchButton').disabled=false;$('searchButton').textContent='检索原文';}}
  }
  async function upload(){
    const file=$('previewFile').files[0];if(!file)return;$('previewFile').value='';
    if(file.size>25*1024*1024){toast('文件不能超过 25 MiB。');return;}
    const button=$('addPdf');if(button)button.disabled=true;if($('uploadNotice'))$('uploadNotice').textContent='正在上传到本机文档库…';
    try{const response=await fetch('/api/uploads?filename='+encodeURIComponent(file.name),{method:'POST',headers:{'Content-Type':'application/pdf'},body:file});const job=await response.json();if(!response.ok)throw new Error(job.detail||'上传失败');
      if(job.archived){state.showArchived=true;if($('archiveFilter'))$('archiveFilter').checked=true;}
      await refreshInfo();if($('uploadNotice'))$('uploadNotice').textContent=job.duplicate?'已存在相同文件，复用现有接入记录。':'已接收文件，正在后台建立索引。';
    }catch(e){if($('uploadNotice'))$('uploadNotice').textContent=e.message;else toast(e.message);}finally{if(button)button.disabled=false;}
  }
  function openDialog(id){if(!$(id).open)$(id).showModal();}function closeDialog(id){if($(id).open)$(id).close();}
  document.addEventListener('click',async event=>{
    const el=event.target.closest('button,a');if(!el)return;
    if(el.dataset.nav){setNav(el.dataset.nav);return;}if(el.dataset.task){await openTask(el.dataset.task);return;}
    if(el.dataset.cite){selectCitation(el.dataset.cite);return;}if(el.classList.contains('new-task')){newTask();closeDialog('historyDialog');$('questionInput').focus();return;}
    if(el.dataset.close){closeDialog(el.dataset.close);return;}
    if(el.dataset.viewDoc){newTask(el.dataset.viewDoc);loadSource(el.dataset.viewDoc,1);if(matchMedia('(max-width:1099px)').matches)setView('source');return;}
    if(el.dataset.askDoc){newTask(el.dataset.askDoc);return;}
    if(el.dataset.evidence!=null){const s=state.active?.evidence?.[Number(el.dataset.evidence)];if(s){loadSource(s.document_id,s.page,s.text,s);if(matchMedia('(max-width:1099px)').matches)setView('source');}return;}
    if(el.dataset.uploadAction){el.disabled=true;try{await api(`/api/uploads/${encodeURIComponent(el.dataset.doc)}/${el.dataset.uploadAction}`,'POST',{});clearSource();await refreshInfo();toast('文档状态已更新。');}catch(e){toast(e.message);el.disabled=false;}return;}
    switch(el.id){
      case 'settingsButton':case 'advancedButton':case 'mobileSettings':closeDialog('historyDialog');openDialog('settingsDialog');break;
      case 'historyButton':openDialog('historyDialog');break;
      case 'cancelTask':await mutateTask('cancel');break;
      case 'recoverTask':await mutateTask('resume',null);break;
      case 'addPdf':$('previewFile').click();break;
      case 'pageClues':await showPageClues();break;
      case 'returnToReference':
        selectCitation(state.selectedRef,false);
        $('citationTabs').querySelector('[aria-pressed="true"]')?.focus();
        break;
      case 'retrySource':case 'retryImage':if(state.source){const s=state.source;loadSource(s.doc,s.page,s.quote,s.span,s.isClue);}break;
      case 'prevPage':case 'nextPage':if(state.source){const s=state.source,delta=el.id==='prevPage'?-1:1;loadSource(s.doc,s.page+delta);}break;
      case 'zoomOut':state.zoom=Math.max(100,state.zoom-25);applyZoom();break;
      case 'zoomIn':state.zoom=Math.min(175,state.zoom+25);applyZoom();break;
    }
  });
  document.addEventListener('submit',event=>{if(event.target.id==='searchForm')search(event);});
  document.addEventListener('input',event=>{if(event.target.id==='docSearch'){state.docQuery=event.target.value;renderLibraryRows();}});
  document.addEventListener('change',event=>{if(event.target.id==='archiveFilter'){state.showArchived=event.target.checked;renderLibraryRows();}});
  $('taskSearch').oninput=renderHistory;$('manualSelect').onchange=syncControls;$('questionForm').onsubmit=send;$('previewFile').onchange=upload;
  $('questionInput').onkeydown=event=>{if((event.ctrlKey||event.metaKey)&&event.key==='Enter'&&!event.isComposing){event.preventDefault();$('questionForm').requestSubmit();}};
  $('pageCluesDialog').addEventListener('close',()=>{if(!$('pageCluesDialog').open)cluesController?.abort();});
  $('answerTab').onclick=()=>setView('answer');$('sourceTab').onclick=()=>setView('source');
  $('answerTab').setAttribute('aria-controls','answerPanel');$('sourceTab').setAttribute('aria-controls','sourcePanel');
  $('exportButton').onclick=()=>{if(state.active){const link=document.createElement('a');link.href=`/api/tasks/${state.active.id}/export`;link.download='';link.click();toast('导出包含问题与引文，请检查后再分享。');}};
  hydrateIcons();newTask();
  refreshInfo().then(()=>newTask()).catch(e=>{state.info=null;notice(e.message+' 请刷新页面重新连接。');syncControls();});
})();

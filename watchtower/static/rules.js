const ruleTemplateInfo = {
 cpu_usage: {unit:'%', short:'主机 CPU 持续偏高时提醒。', icon:'◉'},
 memory_usage: {unit:'%', short:'主机可用内存不足时提醒。', icon:'▤'},
 disk_usage: {unit:'%', short:'逐个检查分区，自动覆盖新挂载的卷。', icon:'▰'},
 inode_usage: {unit:'%', short:'文件过多，分区剩余 inode 不足时提醒。', icon:'▦'},
 host_down: {unit:'状态值', short:'采集目标返回离线状态时提醒。', icon:'⌁'},
 latency_p95: {unit:'秒', short:'Prometheus 统计的请求耗时，按秒比较。', icon:'◷'},
 load15: {unit:'倍', short:'15 分钟负载相对 CPU 核数过高时提醒。', icon:'⌗'},
 probe_failure: {unit:'次', short:'HTTP 或 HttpRunner 用例连续失败时提醒。', icon:'↗'}
};

function serviceLabel(id) {
 return id==='*'?'全部用例':services.find(s=>s.id===id)?.name||id;
}
function associatedRules(s){
 return rules.filter(r=>r.type==='probe'&&(r.serviceId===s.id||r.serviceId==='*'));
}
function ruleLinks(s){
 if(auth.viewer)return associatedRules(s).map(r=>esc(r.name)+' · '+(r.enabled?'已启用':'已停用')).join('<br>')||'未关联';
 const entries=associatedRules(s).map(r=>`<button type="button" class="case-link" data-action="edit-rule" data-id="${esc(r.id)}">${esc(r.name)} · ${r.enabled?'已启用':'已停用'}</button>`).join('<br>');
 return (entries?entries+'<br>':'')+`<button type="button" class="case-link" data-probe-rule="${esc(s.id)}">＋ 关联新规则</button>`;
}
function ruleInfo(template){
 return ruleTemplateInfo[template?.id]||{unit:'数值',short:template?.description||'按 Prometheus 查询结果判断是否触发。',icon:'◇'};
}
function ruleValueLabel(template){
 const meta=ruleInfo(template);
 return meta.unit==='%'?'百分比阈值':meta.unit==='秒'?'延迟阈值（秒）':meta.unit==='次'?'连续失败次数':meta.unit==='状态值'?'状态阈值':'触发阈值';
}

const ruleDurationUnits={s:'秒',m:'分钟',h:'小时',d:'天'};
const ruleOperators={'>':'大于','>=':'大于或等于','<':'小于','<=':'小于或等于','==':'等于','=':'等于'};
function ruleDurationLabel(duration='0s'){
 const [_,value,unit]=String(duration).match(/^(\d+)([smhd])$/)||[];
 return value===undefined?duration:Number(value)?value+' '+ruleDurationUnits[unit]:'立即触发';
}
function ruleTemplateId(rule){
 if(rule.type==='probe')return 'probe_failure';
 if(rule.templateId==='custom')return 'custom';
 if(ruleTemplates.some(t=>t.id===rule.templateId))return rule.templateId;
 return ruleTemplates.find(t=>t.query&&t.query.trim()===rule.query?.trim())?.id||'custom';
}
function ruleCondition(rule){
 if(rule.type==='probe')return '连续失败 ≥ '+rule.threshold+' 次';
 const unit=ruleInfo({id:ruleTemplateId(rule)}).unit;
 const duration=ruleDurationLabel(rule.duration);
 return (ruleOperators[rule.operator||'>']||rule.operator)+' '+rule.threshold+
  (unit==='%'?'%':['秒','倍'].includes(unit)?' '+unit:'')+'，'+(duration==='立即触发'?duration:'持续 '+duration);
}
function ruleTemplateCard(template,selected){
 const meta=ruleInfo(template);
 const hint=template.id==='custom'?'自行填写 PromQL':ruleCondition({...template,templateId:template.id});
 return `<button type="button" class="rule-template-card ${selected?'is-selected':''}" data-rule-template="${esc(template.id)}">
  <span class="rule-template-icon">${meta.icon}</span><span class="rule-template-copy"><strong>${esc(template.name)}</strong><small>${esc(meta.short)}</small></span>
  <span class="rule-template-meta">${esc(hint)}</span><i class="rule-template-check">✓</i>
 </button>`;
}
function rulesView(){
 const templates=ruleTemplates, active=rules.filter(r=>r.enabled).length, probe=rules.filter(r=>r.type==='probe').length;
 const rows=filterRows(rules.map(r=>({...r,targetLabel:r.type==='probe'?serviceLabel(r.serviceId):''}))).map(r=>{
  const isProbe=r.type==='probe', templateId=ruleTemplateId(r),template=templates.find(t=>t.id===templateId);
  const target=isProbe?serviceLabel(r.serviceId):r.target_pattern&&r.target_pattern!=='*'?r.target_pattern:'全部实例';
  const condition=esc(ruleCondition(r));
  const channelText=routeSummary(r.channelIds);
  return `<article class="rule-row-card ${isProbe?'is-probe':''}">
   <div class="rule-row-main"><span class="rule-row-symbol">${isProbe?'↗':ruleInfo(template||{id:r.templateId}).icon}</span><div class="rule-row-title"><strong>${esc(r.name)}</strong><small>${esc(isProbe?'业务探测 · '+target:(template?.name||'Prometheus 指标规则')+' · '+target)}</small></div><span class="rule-severity sev-${esc(r.severity||'warning')}">${esc(({critical:'严重',warning:'警告',info:'提示'})[r.severity]||'警告')}</span><span class="rule-enabled ${r.enabled?'enabled':'disabled'}"><i></i>${r.enabled?'运行中':'已停用'}</span></div>
   <div class="rule-row-meta"><span><small>触发条件</small><b>${condition}</b></span><span><small>通知渠道</small><b>${channelText}</b></span><span><small>说明</small><b>${esc(r.description||'未填写排查建议')}</b></span>
    <div class="rule-row-actions"><button class="button button-small" data-action="edit-rule" data-id="${esc(r.id)}">编辑</button><button class="button button-small ${r.enabled?'':'button-soft'}" data-action="toggle-rule" data-id="${esc(r.id)}">${r.enabled?'停用':'启用'}</button><button class="button button-small button-danger" data-action="delete-rule" data-id="${esc(r.id)}">删除</button></div>
   </div>
  </article>`;
 }).join('');
 const groupCards=templates.map(t=>ruleTemplateCard(t,false)).join('');
 return `<section class="rules-workspace">
  <header class="rules-hero"><div><div class="rules-eyebrow">WATCHTOWER / ALERT RULES</div><h1>告警规则</h1><p>${auth.viewer?'查看监控对象、触发条件和规则运行状态。':'选择监控对象，设定触发条件，再指定接收告警的渠道。'}</p></div><button class="button rule-new-button" data-action="new-rule">＋ 创建规则</button></header>
  <div class="rule-stats"><div><span>全部规则</span><b>${rules.length}</b><small>${auth.viewer?'只读':'可随时编辑'}</small></div><div><span>已启用</span><b>${active}</b><small>按条件自动评估</small></div><div><span>业务探测规则</span><b>${probe}</b><small>统计用例连续失败次数</small></div><div class="rule-stat-tip"><b>通知渠道可以在规则中选择</b><small>支持同时发送到多个渠道，也可设为仅记录。</small><button data-go="channels">管理渠道 →</button></div></div>
  <section class="rule-template-section"><div class="rule-section-head"><div><span class="rules-kicker">START WITH A TEMPLATE</span><h2>从模板快速创建</h2><p>Prometheus 基础指标模板已预填查询表达式，创建时通常只需修改阈值和通知渠道。</p></div><button class="rule-custom-link" data-rule-template="custom">自定义 PromQL →</button></div>
   <div class="rule-template-grid">${groupCards}</div>
  </section>
  <section class="rules-list-section manager-panel"><div class="rule-list-head"><div><span class="rules-kicker">YOUR RULES</span><h2>已配置规则 <small>${rules.length}</small></h2></div><input class="rules-search" id="searchInput" aria-label="搜索规则" placeholder="搜索名称、指标或用例" value="${esc(searchTerm)}"></div>
   <div class="rule-list">${rows||'<div class="rule-empty"><span>◇</span><b>没有匹配的告警规则</b><small>从上方选择模板，设置阈值、渠道后启用。</small><button class="button button-primary" data-rule-template="cpu_usage">创建 CPU 规则</button></div>'}</div>
  </section>
  <footer class="rule-footnote"><span class="rule-info-dot">i</span><span>基础资源模板按平台设置定期查询 Prometheus。业务探测规则仅在关联用例执行完成后评估，单次执行中的重试不累加。</span><button data-go="channels">通知配置</button></footer>
 </section>`;
}

function ruleDestinations(ids, ruleId){
 const selected=new Set(ids);
 for(const sub of subscriptions){
  if(sub.enabled&&(sub.ruleId==='*'||sub.ruleId===ruleId)){
   for(const id of sub.channelIds)selected.add(id);
  }
 }
 const targets=channels.filter(c=>c.enabled&&(selected.has('*')||selected.has(c.id)));
 if(!targets.length)return '无可投递渠道，请到「通知配置」启用接收方式';
 const added=targets.some(c=>!ids.includes('*')&&!ids.includes(c.id));
 return '通知 '+targets.map(c=>c.name).join('、')+(added?'（含告警订阅追加的渠道）':'');
}

function ruleDialog(cur=null,serviceId=null,templateId=null){
 const customTemplate={id:'custom',name:'自定义 PromQL',description:'使用自定义查询表达式返回的数值。'};
 const templates=[...ruleTemplates,customTemplate];
 const initialId=templateId||(cur?ruleTemplateId(cur):serviceId?'probe_failure':'cpu_usage');
 const currentTemplate=id=>templates.find(t=>t.id===id)||customTemplate;
 function defaults(id){
  if(id==='custom')return {templateId:id,query:'up',operator:'>',duration:'5m',threshold:1};
  return {...currentTemplate(id),templateId:id};
 }
 let state=cur?{...cur,templateId:initialId}:{...defaults(initialId),channelIds:null};
 if(serviceId){
  state.serviceId=serviceId;
  state.name=`接口探测失败 · ${serviceLabel(serviceId)}`.slice(0,120);
 }
 let category='all';
 const drafts=new Map();
 const picker=()=>templates
  .filter(t=>category==='all'||(category==='probe'?t.type==='probe':t.type!=='probe'))
  .map(t=>ruleTemplateCard(t,t.id===state.templateId)).join('');
 const options=(items,value)=>items.map(([id,name])=>`<option value="${esc(id)}" ${String(value)===id?'selected':''}>${esc(name)}</option>`).join('');
 const selectedMode=()=>$('input[name="routeMode"]:checked').value;
 const readDuration=()=>$('#ruleDuration').value+$('#ruleDurationUnit').value;
 function readValues(){
  const probe=state.templateId==='probe_failure';
  const values={
   name:$('#ruleName').value.trim(),type:probe?'probe':'prometheus',templateId:state.templateId,
   threshold:Number($('#ruleThreshold').value),severity:$('#ruleSeverity').value,
   repeat_interval_minutes:Number($('#ruleRepeat').value),channelIds:readRoute(),
   description:$('#ruleDescription').value.trim(),enabled:$('#ruleEnabled').checked
  };
  if(probe)values.serviceId=$('#ruleServiceId').value;
  else Object.assign(values,{operator:$('#ruleOperator').value,duration:readDuration(),
   query:$('#ruleQuery').value.trim(),target_pattern:$('#ruleTarget').value.trim()||'*'});
  return values;
 }
 function updatePreview(){
  const data=readValues();
  const subject=data.type==='probe'?(data.serviceId==='*'?'各业务用例分别统计':serviceLabel(data.serviceId)):
   (data.templateId==='custom'?'查询结果':currentTemplate(data.templateId).name);
  const destination=selectedMode()==='none'?'仅记录，不发送':!data.channelIds.length?'请选择接收渠道':
   ruleDestinations(data.channelIds,cur?.id);
  $('#rulePreviewText').textContent=[subject,ruleCondition(data),destination].join(' · ');
 }
 function switchTemplate(id){
  if(id===state.templateId)return;
  const old=readValues();
  drafts.set(state.templateId,old);
  const next=drafts.get(id)||defaults(id);
  if(!drafts.has(id)&&id==='custom'&&old.type==='prometheus')Object.assign(next,old,{templateId:'custom'});
  state={...next,enabled:old.enabled,repeat_interval_minutes:old.repeat_interval_minutes,
   channelIds:selectedMode()==='selected'&&!old.channelIds.length?null:old.channelIds};
  renderDialog();
 }
 function renderDialog(){
  const selected=currentTemplate(state.templateId);
  const probe=selected.type==='probe',custom=selected.id==='custom';
  const unit=ruleInfo(selected).unit;
  const duration=String(state.duration??'0s');
  const servicesOptions=[['*','全部用例（逐个统计）'],...services.map(s=>[s.id,(s.engine==='httprunner'?'HttpRunner':'HTTP')+' · '+s.name])];
  const thresholdHelp=probe?'按每次完整执行的结果计数。成功后清零，重试不另计。':
   unit==='秒'?'例如 0.8 秒等于 800 毫秒。':unit==='%'?'例如 85 表示 85%。':
   selected.id==='host_down'?'采集成功为 1，采集失败为 0。':'与查询返回的数值比较。';
  const queryHelp=custom?'输入返回数值的 PromQL 查询。':'默认查询已填好。需要筛选分区、标签等目标时，可直接修改。';
  const queryEdited=!custom&&state.query!==selected.query;
  $('#modalRoot').innerHTML=`<div class="rule-dialog-backdrop" id="modalBackdrop"><section class="rule-dialog" role="dialog" aria-modal="true" aria-labelledby="ruleDialogTitle">
   <header class="rule-dialog-head"><div><h2 id="ruleDialogTitle">${cur?'编辑告警规则':'创建告警规则'}</h2><p>选择模板后，系统会填入常用阈值和告警级别。</p></div><button class="rule-dialog-close" type="button" data-action="close-modal" aria-label="关闭">×</button></header>
   <div class="rule-dialog-layout"><aside class="rule-dialog-picker">
    <div class="rule-dialog-label">1　选择监控对象</div>
    <div class="rule-category-tabs">${[['all','全部'],['basic','Prometheus'],['probe','业务探测']].map(([v,l])=>`<button type="button" data-rule-category="${v}" class="${category===v?'selected':''}">${l}</button>`).join('')}</div>
    <div class="rule-dialog-templates">${picker()}</div>
   </aside>
   <form class="rule-dialog-form" id="ruleWizardForm">
    <div class="rule-form-overview"><div><span class="rule-template-icon">${ruleInfo(selected).icon}</span><span><b>${esc(selected.name)}</b><small>${esc(ruleInfo(selected).short)}</small></span></div><span class="rule-form-type">${probe?'HTTP / HttpRunner':'Prometheus'}</span></div>
    <div class="rule-form-section"><div class="rule-form-section-title">2　什么情况下告警</div>
    <div class="rule-form-grid">
    <label class="rule-field rule-field-wide"><span>规则名称</span><input id="ruleName" maxlength="120" value="${esc(state.name||'')}" placeholder="例如 生产环境磁盘空间不足" required></label>
    ${probe?`<label class="rule-field rule-field-wide"><span>关联业务用例</span><select id="ruleServiceId">${options(servicesOptions,state.serviceId||'*')}</select><small>手动和定时执行都会计数。启用后，匹配的告警规则将接管用例通知。</small></label>`:
     `<label class="rule-field"><span>比较条件</span><select id="ruleOperator">${options(Object.entries(ruleOperators).filter(([v])=>v!=='='||state.operator==='=').map(([v,l])=>[v,l+'（'+v+'）']),state.operator||'>')}</select></label>`}
    <label class="rule-field"><span>${esc(ruleValueLabel(selected))}</span><div class="rule-number-wrap"><input id="ruleThreshold" type="number" ${probe?'min="1" step="1"':'step="any"'} value="${esc(state.threshold)}" required><i>${esc(unit)}</i></div><small>${esc(thresholdHelp)}</small></label>
    ${probe?'':`<div class="rule-field"><label for="ruleDuration">持续时间</label><div class="rule-duration"><input id="ruleDuration" type="number" min="0" max="999999" step="1" required value="${esc(duration.slice(0,-1))}"><select id="ruleDurationUnit" aria-label="持续时间单位">${options(Object.entries(ruleDurationUnits),duration.slice(-1))}</select></div><small>持续满足条件才触发。填 0 会立即触发。</small></div>
    <label class="rule-field"><span>匹配目标</span><input id="ruleTarget" value="${esc(state.target_pattern??'*')}" placeholder="*"><small>默认 * 匹配所有实例，可填写 192.168.* 等模式。</small></label>`}
    <label class="rule-field"><span>告警级别</span><select id="ruleSeverity">${options([['info','提示'],['warning','警告'],['critical','严重']],state.severity||'warning')}</select></label>
    <label class="rule-field"><span>重复提醒间隔</span><div class="rule-number-wrap"><input id="ruleRepeat" type="number" min="0" max="525600" step="1" value="${esc(state.repeat_interval_minutes??0)}" required><i>分钟</i></div><small>填 0 只在触发和恢复时通知。</small></label>
    <label class="rule-field rule-field-wide"><span>排查说明（可选）</span><textarea id="ruleDescription" rows="2" placeholder="写下建议的处理方式">${esc(state.description||'')}</textarea></label>
    </div></div>
    ${!probe?`<details class="rule-query-details" ${custom||queryEdited?'open':''}><summary>${custom?'填写 PromQL 查询':queryEdited?'查看已修改的查询':'高级设置 · 修改 PromQL 查询'}</summary><label class="rule-field"><textarea id="ruleQuery" aria-label="PromQL 查询" rows="3" maxlength="2048" spellcheck="false">${esc(state.query||'')}</textarea><small>${esc(queryHelp)} 各条返回时序单独评估。</small></label></details>`:''}
    <div class="rule-form-section rule-notify-section"><div class="rule-form-section-title">3　告警发给谁</div>${routePicker(state.channelIds)}</div>
    <div class="rule-trigger-preview"><span class="rule-preview-mark">✓</span><div><b>触发条件预览</b><span id="rulePreviewText" aria-live="polite"></span></div></div>
    <footer class="rule-dialog-foot"><label class="rule-enabled-toggle"><input id="ruleEnabled" type="checkbox" ${state.enabled?'checked':''}><span class="rule-check-ui">✓</span><span><b>保存后启用</b></span></label><button class="button rule-route-jump" type="button">选择渠道 ↓</button><button class="button" type="button" data-action="close-modal">取消</button><button class="button button-primary" type="submit">${cur?'保存修改':'创建规则'}</button></footer>
   </form></div>
  </section></div>`;
  const dialog=$('#modalBackdrop'),form=$('#ruleWizardForm');
  bindRoute();
  const routeHint=$('.route-hint');
  function syncDeliveryHint(){
   if(selectedMode()!=='selected'||!readRoute().length)return;
   const destination=ruleDestinations(readRoute(),cur?.id);
   if(destination.includes('（含告警订阅追加的渠道）')){
    routeHint.classList.remove('warn');
    routeHint.textContent='此规则还有订阅接收人，已在下方合并显示。';
   }
  }
  $('.route-picker').addEventListener('change',syncDeliveryHint);
  syncDeliveryHint();
  const jump=$('.rule-route-jump'), notify=$('.rule-notify-section');
  const atChannels=()=>notify.getBoundingClientRect().top<form.getBoundingClientRect().top+form.clientHeight/2;
  form.onscroll=()=>{jump.textContent=atChannels()?'返回条件 ↑':'选择渠道 ↓'};
  jump.onclick=()=>{if(atChannels())form.scrollTop=0;else notify.scrollIntoView({block:'start'})};
  updatePreview();
  dialog.onclick=e=>{
   if(e.target===dialog){$('#modalRoot').innerHTML='';return}
   const filter=e.target.closest('[data-rule-category]');
   if(filter){
    category=filter.dataset.ruleCategory;
    dialog.querySelectorAll('[data-rule-category]').forEach(b=>b.classList.toggle('selected',b===filter));
    $('.rule-dialog-templates').innerHTML=picker();
   }
   const choice=e.target.closest('[data-rule-template]');
   if(choice)switchTemplate(choice.dataset.ruleTemplate);
  };
  dialog.onkeydown=e=>{if(e.key==='Escape')$('#modalRoot').innerHTML=''};
  form.addEventListener('input',updatePreview);
  form.addEventListener('change',updatePreview);
  form.onsubmit=async e=>{
   e.preventDefault();
   const submit=form.querySelector('[type="submit"]');
   if(submit.disabled)return;
   const body=readValues();
   if(!body.name){toast('请填写规则名称',true);$('#ruleName').focus();return}
   if(!probe&&!body.query){toast('请填写 PromQL 查询表达式',true);$('.rule-query-details').open=true;$('#ruleQuery').focus();return}
   if(selectedMode()==='selected'&&!body.channelIds.length){
    $('.route-hint').textContent='请勾选通知渠道，或选择「仅记录，不发送」。';
    $('.route-picker').scrollIntoView({block:'center'});
    return;
   }
   submit.disabled=true;
   try{
    await api('/rules'+(cur?'/'+encodeURIComponent(cur.id):''),{method:cur?'PUT':'POST',body:JSON.stringify(body)});
    if(dialog.isConnected)$('#modalRoot').innerHTML='';
    searchTerm='';
    await refresh();
    toast(cur?'规则已更新':'规则已创建');
   }catch(err){toast(err.message,true)}finally{if(submit.isConnected)submit.disabled=false}
  };
  dialog.querySelector('.rule-dialog-close').focus({preventScroll:true});
 }
 renderDialog();
}

document.addEventListener('click',e=>{
 const chosen=e.target.closest('.rules-workspace [data-rule-template]');
 if(chosen)ruleDialog(null,null,chosen.dataset.ruleTemplate);
 const probeButton=e.target.closest('[data-probe-rule]');
 if(probeButton)ruleDialog(null,probeButton.dataset.probeRule,'probe_failure');
});

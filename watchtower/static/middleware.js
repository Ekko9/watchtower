function middlewareState(card){
 if(!card)return '<span class="tag">未发现</span>';
 if(card.instances.every(x=>x.reachable===false))return '<span class="pill pill-bad">采集不可达</span>';
 if(card.status==='unknown')return '<span class="pill pill-warn">业务健康未知</span>';
 return card.status==='healthy'?'<span class="pill pill-ok">业务正常</span>':'<span class="pill pill-bad">业务异常</span>';
}
function middlewareInstances(card){
 if(!card?.instances?.length)return '<span class="name-sub">暂无实例</span>';
 return '<details class="mw-instances"><summary>'+card.instances.length+' 个实例</summary>'+card.instances.map(x=>'<div><span class="mono">'+esc(x.instance)+'</span><span>'+(x.reachable===false?'抓取不可达':x.healthy===true?'业务正常':x.healthy===false?'业务异常':'健康未知')+'</span></div>').join('')+'</details>';
}
function middlewarePage(){
 const cards=new Map((infra?.middleware||[]).map(x=>[x.id,x]));
 const discovered=(infra?.middleware||[]).filter(x=>String(x.id).startsWith('job:'));
 const rowsSource=[...(middlewareTemplates||[]),...discovered.map(x=>({id:x.id,name:x.name,detail:x.detail,query:'',enabled:true,builtin:false,discovered:true}))];
 const rows=filterRows(rowsSource.map(t=>({...t,instances:cards.get(t.id)?.instances}))).map(t=>{
  const card=cards.get(t.id);const source=infra.errors?.includes(t.id)?'查询失败，请检查 PromQL 和返回类型':card?.source||'等待匹配 Prometheus 指标';
  return '<tr><td><div class="name-main">'+esc(t.name)+'</div><div class="name-sub">'+esc(t.detail||'中间件健康模板')+'</div></td><td><span class="mono" title="'+esc(t.query||'未知 job')+'">'+esc(t.query?(t.query.length>48?t.query.slice(0,45)+'…':t.query):'自动发现 · '+t.id.slice(4))+'</span><div class="name-sub">'+esc(source)+'</div></td><td>'+middlewareState(card)+'</td><td>'+(card?.healthAvailable?card.healthy+' / '+card.total+' · '+Math.round(card.ratio*100)+'%':card?.total?card.total+' 个采集目标':'—')+'</td><td>'+middlewareInstances(card)+'</td><td>'+(t.discovered?'<span class="tag tag-amber">待配置</span>':'<button class="switch '+(t.enabled?'on':'')+'" data-middleware="toggle" '+(auth.viewer?'disabled ':'')+'data-id="'+esc(t.id)+'" aria-label="切换模板" aria-pressed="'+!!t.enabled+'"></button>')+'</td><td><div class="data-actions"><button class="button button-small" data-middleware="edit" data-id="'+esc(t.id)+'">'+ico(t.discovered?'plus':'edit')+(t.discovered?'创建模板':'编辑')+'</button>'+(!t.discovered?'<button class="button button-small button-danger" data-middleware="delete" data-id="'+esc(t.id)+'">'+ico('trash')+(t.builtin?'恢复':'')+'</button>':'')+'</div></td></tr>';
 }).join('');
 return head('MIDDLEWARE DISCOVERY','中间件模板','从 Prometheus exporter 自动发现实例，模板定义健康指标、job 与标签筛选。',btn('新建模板','middleware-new',true,'plus'))+
 '<article class="card manager-panel"><div class="toolbar"><input class="search" id="searchInput" placeholder="搜索模板、PromQL、job 或实例" value="'+esc(searchTerm)+'"><span class="panel-caption">'+(infra?.middleware?.length||0)+' 类已发现中间件</span></div><table class="data"><thead><tr><th>中间件</th><th>健康指标 / 来源</th><th>状态</th><th>健康比例</th><th>实例</th><th>启用</th><th>操作</th></tr></thead><tbody>'+(rows||'<tr><td colspan="7" class="empty-table">暂无中间件模板或发现结果。</td></tr>')+'</tbody></table></article>';
}
function middlewareLabels(value){
 if(!value)return {};
 const result={};for(const line of value.split(/\r?\n/)){if(!line.trim())continue;const at=line.indexOf('=');if(at<1)throw Error('标签筛选每行应为 label=pattern');result[line.slice(0,at).trim()]=line.slice(at+1).trim()}return result;
}
function openMiddleware(id){
 const discovered=String(id||'').startsWith('job:');
 const current=discovered?null:(middlewareTemplates||[]).find(x=>x.id===id);
 const job=discovered?id.slice(4):'';
 const initial=current||{id:job.toLowerCase().replace(/[^a-z0-9_-]+/g,'_')||'',name:job,detail:'Prometheus 自动发现中间件',query:'',jobPattern:job?'^'+job.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'$':'',labels:{},enabled:true};
 const fields=[['id','模板 ID',initial.id,'text',false,'例如 kafka_cluster'],['name','显示名称',initial.name,'text',false,'例如 Kafka'],['detail','说明',initial.detail,'text',false,'例如 消息流平台'],['query','健康 PromQL',initial.query,'textarea',true,'例如 pg_up，正数表示健康，0 表示异常','返回向量并保留 job 和 instance 标签，避免把不同实例汇总为一个值。'],['jobPattern','Job 正则',initial.jobPattern||'','text',true,'例如 ^kafka-prod$','可选。用于关联 Prometheus up 目标。'],['labels','标签筛选',Object.entries(initial.labels||{}).map(([k,v])=>k+'='+v).join('\n'),'textarea',true,'environment=prod','可选，每行一个 label=通配符，支持 * 和 ?。'],['enabled','启用模板',initial.enabled!==false,'checkbox',true]];
 openForm(current?'编辑中间件模板':'创建中间件模板',fields,{...initial,labels:fields.find(f=>f[0]==='labels')[2]},async body=>{
  body.labels=middlewareLabels(body.labels);body.enabled=!!body.enabled;
  if(current)delete body.id;
  await api('/middleware-templates'+(current?'/'+encodeURIComponent(current.id):''),{method:current?'PUT':'POST',body:JSON.stringify(body)});
 },discovered?'up 仅反映抓取状态。填写业务健康 PromQL 后，平台才会计算业务健康比例。':'内置模板删除时会恢复为系统默认值。');
 const idField=$('#f-id');if(idField&&current)idField.disabled=true;
}
document.addEventListener('click',async event=>{
 const action=event.target.closest('[data-middleware]');
 if(action){
  const kind=action.dataset.middleware,id=action.dataset.id;
  try{
   if(kind==='edit'){openMiddleware(id);return}
   const current=(middlewareTemplates||[]).find(x=>x.id===id);if(!current)return;
   if(kind==='toggle'){await api('/middleware-templates/'+encodeURIComponent(id),{method:'PUT',body:JSON.stringify({enabled:!current.enabled})});await refresh();toast(current.enabled?'模板已禁用':'模板已启用');return}
   if(kind==='delete')return askDelete(current.builtin?current.name+' 的默认配置':current.name,async()=>{await api('/middleware-templates/'+encodeURIComponent(id),{method:'DELETE'})},current.builtin?'恢复':'删除');
  }catch(error){toast(error.message,true)}
 }
 const generic=event.target.closest('[data-action="middleware-new"]');if(generic)openMiddleware('');
});

const middlewareStyle=document.createElement('style');middlewareStyle.textContent='.mw-instances summary{cursor:pointer;color:#4d806c;font-size:12px}.mw-instances div{display:flex;justify-content:space-between;gap:12px;padding:5px 0;border-bottom:1px solid #eff1f3;font-size:11px}.mw-instances div:last-child{border:0}.mw-instances span:last-child{white-space:nowrap;color:#7f8791}';document.head.append(middlewareStyle);

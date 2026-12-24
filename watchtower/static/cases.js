let caseView = 'list', caseId = '', caseEngine = 'httprunner';
const sampleYaml = `config:
  name: 服务健康检查
  base_url: https://api.example.com
teststeps:
  - name: 检查服务是否可用
    request:
      method: GET
      url: /health
      timeout: 5
    validate:
      - eq: [status_code, 200]`;
const bjTime = t => t ? new Date(t).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}) : '—';
const runnerCase = s => s.engine==='httprunner';
function caseButton(a,id,label,icon,style=''){
 if(auth.viewer&&!['list','detail'].includes(a))return '';
 return `<button type="button" class="button ${style}" data-case="${a}" data-key="${esc(id)}" title="${esc(label)}">${icon?ico(icon):''}${esc(label)}</button>`;
}
function caseSwitch(s){
 if(auth.viewer)return '<span class="tag '+(s.enabled?'tag-green':'')+'">'+(s.enabled?'已启用':'已禁用')+'</span>';
 return `<button type="button" role="switch" aria-label="${s.enabled?'禁用':'启用'}自动执行" aria-checked="${!!s.enabled}" title="${s.enabled?'禁用':'启用'}自动执行" class="switch ${s.enabled?'on':''}" data-case="toggle" data-key="${esc(s.id)}"></button>`;
}
function frequency(s){
 const n=s.intervalSeconds??30;
 return '每 '+(n%3600===0?n/3600+' 小时':n%60===0?n/60+' 分钟':n+' 秒');
}
function period(s){
 const start=s.windowStart||'00:00',end=s.windowEnd||'00:00';
 return start===end?'全天':start+' – '+(start>end?'次日 ':'')+end;
}
function servicesPage(){
 const current=services.find(s=>s.id===caseId);
 if(caseView==='edit')return caseEditor(current);
 if(current && caseView!=='list')return caseDetail(current);
 const n=services.filter(s=>s.enabled).length;
 const rows=filterRows(services).map(s=>`<tr>
 <td><button class="case-link" data-case="detail" data-key="${esc(s.id)}">${esc(s.name)}</button><div class="name-sub">${esc(s.group||'未分组')} · ${runnerCase(s)?'HttpRunner':esc(s.method||'GET')}</div></td>
 <td>${caseSwitch(s)}</td><td>${period(s)}<div class="name-sub">${frequency(s)}</div></td>
 <td>${status(s.status)}${s.failedStep?`<div class="fault">${esc(s.failedStep)}</div>`:'' }<div class="name-sub">${s.lastProbe?bjTime(s.lastProbe).slice(5)+' · '+Number(s.latency)+' ms':'—'}</div></td>
 <td class="mono">${s.enabled?(s.nextRunAt?bjTime(s.nextRunAt).slice(5):'等待调度'):'已禁用'}</td>
 <td><div class="data-actions">${caseButton('run',s.id,'执行','play','button-small button-soft')}${caseButton('edit',s.id,'编辑','edit','button-small')}${caseButton('runs',s.id,'记录','history','button-small')}${auth.viewer?caseButton('detail',s.id,'详情','layers','button-small'):`<button class="button button-small" data-probe-rule="${esc(s.id)}">＋ 规则</button>`}${caseButton('delete',s.id,'删除','','button-small button-danger')}</div></td></tr>`).join('');
 return head('BUSINESS PROBES','业务探测',`共 ${services.length} 条用例 · ${n} 条已启用自动执行 · 北京时间`,
 caseButton('new-http','','添加 HTTP','plus')+caseButton('new','','新建 HttpRunner 用例','plus','button-primary'))+
 `<section class="card manager-panel"><div class="toolbar"><input class="search" id="searchInput" aria-label="搜索用例" placeholder="搜索用例、分组或地址" value="${esc(searchTerm)}"><span class="case-note">点击用例名称查看详情</span></div>
 <div class="case-scroll"><table class="data"><thead><tr><th>用例 / 分组</th><th>自动执行</th><th>执行时段</th><th>最近结果</th><th>下次执行</th><th>操作</th></tr></thead>
 <tbody>${rows||'<tr><td colspan="6" class="empty-table">没有匹配的用例</td></tr>'}</tbody></table></div></section>`;
}
function caseCode(yaml,editing){
 const lines=yaml.split('\n');
 const code=lines.map(line=>esc(line).replace(/^(\s*(?:-\s+)?)([\w.-]+)(:)/,'$1<span>$2</span>$3')).join('\n');
 return `<div class="case-code"><div class="code-top"><strong>YAML</strong>　测试用例 <span>${editing?'编辑中 · Tab 缩进':'只读'}</span></div>
 <div class="code-grid"><pre id="lineNos" aria-hidden="true">${lines.map((_,i)=>i+1).join('\n')}</pre>
 ${editing?`<textarea id="yamlText" name="testYaml" spellcheck="false" wrap="off" aria-label="YAML 测试用例">${esc(yaml)}</textarea>`:`<pre id="yamlText">${code}</pre>`}</div></div>`;
}
function caseDetail(s){
 const hist=caseView==='runs', id=s.id;
 const actions=caseButton('edit',id,'编辑','edit')+(runnerCase(s)?caseButton('validate',id,'验证','check'):'')+caseButton('run',id,'执行','play','button-primary');
 const info=[
 ['自动执行',caseSwitch(s)+(auth.viewer?'':s.enabled?' 已启用':' 已禁用')],['执行时段',period(s)],['执行间隔',frequency(s)],['下次执行',s.enabled?bjTime(s.nextRunAt):'—'],
 ['业务分组',esc(s.group||'未分组')],['关联告警规则',ruleLinks(s)],['用例通知',associatedRules(s).some(r=>r.enabled)?'由已启用的规则接管':routeSummary(s.channelIds)],['创建时间',bjTime(s.createdAt)],['更新时间',bjTime(s.updatedAt)],
 ['最近结果',status(s.status)],['最近执行',bjTime(s.lastProbe)],['耗时',s.lastProbe?Number(s.latency)+' ms':'—']];
 if(!auth.viewer&&!runnerCase(s))info.push(['请求超时',Number(s.timeout||5000)+' ms']);
 return caseButton('list','','← 返回业务探测','','button-small')+
 head(runnerCase(s)?'HTTPRUNNER / 测试用例详情':'HTTP / 探测详情',esc(s.name),esc(s.description||'时间均为北京时间'),actions)+
 `<div class="case-tabs">${caseButton('detail',id,'用例详情','layers',hist?'':'button-soft') }${caseButton('runs',id,'执行记录','history',hist?'button-soft':'')}</div>
 ${hist?recordsPanel():`<section class="card case-box"><h3>基本信息</h3><div class="case-info">${info.map(([k,v])=>`<div><small>${k}</small>${v}</div>`).join('')}</div>
 ${s.error?`<p class="case-error">${s.failedStep?`<strong>失败步骤　${esc(s.failedStep)}</strong><br>${esc(s.error)}`:esc(s.testOutput||s.error)}</p>`:''}</section>
 ${auth.viewer?'':runnerCase(s)?caseCode(s.testYaml||'',false):`<div class="card case-box"><h3>HTTP 请求</h3><b>${esc(s.method||'GET')}</b>　${esc(s.url)}　·　预期 HTTP ${Number(s.expectedStatus||200)}</div>`}`}`;
}
function caseEditor(old){
 const s=old||{engine:caseEngine,intervalSeconds:1800,windowStart:'06:30',windowEnd:'22:30',channelIds:[]};
 const n=s.intervalSeconds??30, unit=n%60?1:60;
 const field=(label,key,value='',attrs='')=>`<label>${label}<input name="${key}" value="${esc(value)}" ${attrs}></label>`;
 return head('TEST CASE / '+(runnerCase(s)?'HTTPRUNNER':'HTTP'),old?'编辑用例':'新建用例','保存后生效。禁用自动执行后仍可手动执行。',caseButton(old?'detail':'list',old?.id,'取消')+
 (runnerCase(s)?caseButton('validate',old?.id,'验证 YAML','check'):'')+'<button class="button button-primary" type="submit" form="caseForm">保存用例</button>')+
 `<form id="caseForm"><div class="card case-box"><h3>基本信息</h3><div class="case-fields">
 ${field('用例名称','name',s.name,'required maxlength="120"') }${field('业务分组','group',s.group,'maxlength="100"') }
 ${field('说明','description',s.description)}${runnerCase(s)?'<div class="case-timeout-note">每步按 YAML 中的 request.timeout 执行，单位为秒，省略时默认 30 秒。</div>':field('请求超时（毫秒）','timeout',s.timeout??5000,'type="number" min="200" max="600000" required')}
 </div><h3>定时探测 <span class="case-note">北京时间 · 起止相同表示全天，结束早于开始表示跨天</span></h3>
 <div class="case-fields"><label>自动执行<span class="case-enable"><input type="checkbox" name="enabled" ${s.enabled?'checked':''}><i></i><span></span></span></label>
 ${field('开始时间','windowStart',s.windowStart||'00:00','type="time" required') }${field('结束时间','windowEnd',s.windowEnd||'00:00','type="time" required')}
 <label>执行间隔<span class="case-interval"><input type="number" name="interval" min="1" max="86400" required value="${n/unit}"><select aria-label="间隔单位" name="unit"><option value="60">分钟</option><option value="1" ${unit===1?'selected':''}>秒</option></select></span></label></div></div>
 ${runnerCase(s)?caseCode(s.testYaml??sampleYaml,true):`<div class="card case-box"><h3>HTTP 请求</h3><div class="case-fields"><label>请求方法<select name="method">${['GET','POST','PUT','DELETE','PATCH','HEAD','OPTIONS'].map(m=>`<option ${s.method===m?'selected':''}>${m}</option>`).join('')}</select></label>
 ${field('探测地址','url',s.url,'type="url" required placeholder="https://api.example.com/health"') }${field('预期状态码','expectedStatus',s.expectedStatus??200,'type="number" min="100" max="599" required')}</div></div>`}
 <div class="card case-box"><p class="case-note">没有启用的匹配告警规则时，使用以下渠道直接发送失败和恢复通知。可在用例详情中关联规则。</p>${routePicker(s.channelIds)}</div>
 <div class="case-tabs">${runnerCase(s)?caseButton('validate',old?.id,'验证 YAML','check'):''}<button class="button button-primary" type="submit">保存用例</button></div></form>`;
}
function bindCases(){
 const text=$('#yamlText'), gutter=$('#lineNos');
 if(text){
  text.onscroll=()=>gutter.scrollTop=text.scrollTop;
  text.oninput=()=>gutter.textContent=text.value.split('\n').map((_,i)=>i+1).join('\n');
  if(text.tagName==='TEXTAREA')text.onkeydown=e=>{
   if(e.key==='Tab'&&!e.shiftKey){e.preventDefault();text.setRangeText('  ',text.selectionStart,text.selectionEnd,'end');text.oninput()}
  };
 }
 const form=$('#caseForm');
 if(!form)return;
 bindRoute();
 form.onsubmit=async e=>{
  e.preventDefault();
  if(form.dataset.busy)return;
  const f=new FormData(form), data={engine:caseEngine,enabled:f.has('enabled'),channelIds:readRoute(),intervalSeconds:Number(f.get('interval'))*Number(f.get('unit'))};
  if(f.get('routeMode')==='selected'&&!data.channelIds.length)return toast('请选择通知渠道，或切换到仅记录',true);
  for(const k of ['name','group','description','windowStart','windowEnd','testYaml','url','method'])if(f.has(k))data[k]=f.get(k);
  for(const k of ['timeout','expectedStatus'])if(f.has(k))data[k]=Number(f.get(k));
  form.dataset.busy='1';
  try{
   const saved=await api('/services'+(caseId?'/'+encodeURIComponent(caseId):''),{method:caseId?'PUT':'POST',body:JSON.stringify(data)});
   caseId=saved.id;caseView='detail';await refresh();toast('用例已保存');window.scrollTo(0,0);
  }catch(err){toast(err.message,true)}finally{delete form.dataset.busy}
 };
}
document.addEventListener('click',async e=>{
 const el=e.target.closest('[data-case]');
 if(!el)return;
 if(auth.viewer&&!['list','detail'].includes(el.dataset.case))return;
 const a=el.dataset.case,id=el.dataset.key,s=services.find(x=>x.id===id),url='/services/'+encodeURIComponent(id);
 try{
  if(a==='delete')return askDelete(s.name+'（含执行记录）',()=>api(url,{method:'DELETE'}));
  if(a==='validate'){
   const testYaml=$('#caseForm')?$('#yamlText').value:s.testYaml;
   const r=await api('/services/validate',{method:'POST',body:JSON.stringify({testYaml})});
   return toast(`结构验证通过 · ${r.steps} 个步骤 · ${r.assertions} 条断言，未发送请求`);
  }
  if(a==='toggle'||a==='run'){
   el.disabled=true;
   if(a==='run'){
    el.textContent='执行中…';
    const r=await api(url+'/run',{method:'POST'});
    toast([r.status,r.latency+' ms',r.testOutput||r.error].filter(Boolean).join(' · '),r.status!=='正常');
   }else{
    await api(url,{method:'PUT',body:JSON.stringify({enabled:!s.enabled})});toast(s.enabled?'自动执行已禁用':'自动执行已启用');
   }
   await refresh();return;
  }
  caseId=id;caseEngine=s?.engine||(s||a==='new-http'?'http':'httprunner');
  pageNumber=1;searchTerm='';
  caseView=a.startsWith('new')?'edit':a;
  render();window.scrollTo(0,0);
 }catch(err){el.disabled=false;if(a==='run')el.textContent='执行';toast(err.message,true)}
});
setInterval(async()=>{
 if(!auth.user)return;
 if(page!=='services'||caseView==='edit'||$('#recordSearch')===document.activeElement||$('[data-log]:checked')||$('#modalBackdrop')||$('#searchInput')===document.activeElement||$('[data-case]:disabled'))return;
 const before=caseView;
 try{
  const latest=await api('/services');
  if(page!=='services'||caseView!==before||$('#recordSearch')===document.activeElement||$('[data-log]:checked')||$('#modalBackdrop')||$('[data-case]:disabled'))return;
  if(JSON.stringify(latest)!==JSON.stringify(services)){
   services=latest;
   const code=$('#yamlText'), pos=code&&[code.scrollLeft,code.scrollTop];
   render();
   if(pos)$('#yamlText')?.scrollTo(...pos);
  }
 }catch{}
},5000);

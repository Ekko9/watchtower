// Configuration lists are already loaded for cross-references. Histories use server paging.
let pageNumber=1, pageSize=10, listTotal=null;
function filterRows(items){
 const q=searchTerm.trim().toLowerCase();
 const list=q?items.filter(x=>JSON.stringify(x).toLowerCase().includes(q)):items;
 listTotal=list.length;
 pageNumber=Math.min(pageNumber,Math.max(1,Math.ceil(listTotal/pageSize)));
 return list.slice((pageNumber-1)*pageSize,pageNumber*pageSize);
}
function pagination(n){
 const pages=Math.max(1,Math.ceil(n/pageSize));
 const link=(to,text,disabled=false)=>`<button class="button button-small" data-page-no="${to}" ${disabled?'disabled':''}>${text}</button>`;
 return `<footer class="pages"><span>共 ${n} 条</span>
 <select aria-label="每页条数" id="pageSize">${[10,20,50,100].map(k=>`<option value="${k}" ${k===pageSize?'selected':''}>${k} 条 / 页</option>`).join('')}</select>
 ${link(1,'首页',pageNumber<=1)}${link(pageNumber-1,'上一页',pageNumber<=1)}
 <b>${pageNumber} / ${pages}</b>${link(pageNumber+1,'下一页',pageNumber>=pages)}${link(pages,'末页',pageNumber>=pages)}</footer>`;
}
function recordsPage(){
 const audit=page==='audit';
 return head(audit?'AUDIT LOG':'DELIVERY LOG',titles[page],audit?'按时间倒序查询操作、探测与告警。删除操作会单独留痕。':'投递与测试记录来自审计日志，删除后两个列表同步更新。',btn('刷新','refresh-audit'))+recordsPanel();
}
function recordsPanel(){
 return `<section class="card manager-panel" id="recordPanel"><div class="toolbar">
 <input class="search" id="recordSearch" placeholder="搜索时间、操作或详情" aria-label="搜索记录" value="${esc(searchTerm)}">
 ${auth.admin?'<button class="button button-danger" disabled id="deleteChecked">删除所选</button>':''}</div><div id="recordRows">正在读取记录…</div></section>`;
}
let logTimer, logRequest=0;
async function fetchRecords(){
 const box=$('#recordRows');
 if(!box)return;
 const run=page==='services',audit=page==='audit';
 const url=run?'/services/'+encodeURIComponent(caseId)+'/runs':audit?'/audit':'/notifications';
 const seq=++logRequest;
 const remove=$('#deleteChecked');
 if(remove)remove.disabled=true;
 box.inert=true;
 try{
  const result=await api(url+'?'+new URLSearchParams({page:pageNumber,pageSize,q:searchTerm}));
  if(!box.isConnected||seq!==logRequest)return;
  pageNumber=result.page;
  const title=run?'执行记录':titles[page];
  const heads=run?['开始时间','来源','结果','耗时','结束时间','执行详情 / 失败步骤']:['时间','操作者','操作','对象','详情'];
  const rows=result.items.map(row=>{
   const cols=run?[bjTime(row.started),esc(row.source),status(row.status),Number(row.latency)+' ms',bjTime(row.finished),esc(row.detail||(row.http_status?'HTTP '+row.http_status:'—'))]:
    [bjTime(row.at),esc(row.actor),esc(row.action),esc(row.subject),esc(row.detail)];
   return `<tr>${remove?`<td><input type="checkbox" data-log="${row.id}" aria-label="选择记录 ${row.id}"></td>`:''}
    ${cols.map((v,i)=>`<td class="${i===cols.length-1?'log-detail':''} ${run&&row.status==='异常'&&i===5?'fault':''}">${v}</td>`).join('')}
    ${remove?`<td><button class="button button-small button-danger" data-remove-log="${row.id}">删除</button></td>`:''}</tr>`;
  }).join('');
  box.innerHTML=`<div class="log-scroll"><table class="data"><thead><tr>${remove?'<th><input type="checkbox" aria-label="选择本页" id="checkPage"></th>':''}${heads.map(h=>'<th>'+h+'</th>').join('')}${remove?'<th>管理</th>':''}</tr></thead>
   <tbody>${rows||`<tr><td class="empty-table" colspan="${heads.length+(remove?2:0)}">暂无匹配记录</td></tr>`}</tbody></table></div>${pagination(result.total)}`;
  if(!remove)return;
  const all=$('#checkPage'),boxes=[...box.querySelectorAll('[data-log]')];
  const selection=()=>boxes.filter(b=>b.checked).map(b=>Number(b.dataset.log));
  const confirm=ids=>askDelete(title+' · '+ids.length+' 条'+(run?'': '（同步删除对应审计及通知记录）'),()=>api(url,{method:'DELETE',body:JSON.stringify({ids})}));
  box.onchange=e=>{
   if(e.target===all)boxes.forEach(b=>b.checked=all.checked);
   const n=selection().length;
   all.checked=n>0&&n===boxes.length;
   all.indeterminate=n>0&&!all.checked;
   remove.disabled=!n;
   remove.textContent=n?'删除所选 ('+n+')':'删除所选';
  };
  remove.textContent='删除所选';
  remove.onclick=()=>confirm(selection());
  box.onclick=e=>{if(e.target.dataset.removeLog)confirm([Number(e.target.dataset.removeLog)])};
 }catch(e){if(seq===logRequest)box.textContent=e.message}
 finally{if(seq===logRequest)box.inert=false}
}
function pageChange(n){
 pageNumber=n;
 if($('#recordRows'))fetchRecords();else render();
}
document.addEventListener('click',e=>{
 const b=e.target.closest('[data-page-no]');
 if(b)pageChange(Number(b.dataset.pageNo));
});
document.addEventListener('change',e=>{
 if(e.target.id==='pageSize'){pageSize=Number(e.target.value);pageChange(1)}
});
document.addEventListener('input',e=>{
 if(e.target.id!=='recordSearch')return;
 searchTerm=e.target.value;pageNumber=1;logRequest++;
 $('#recordRows').inert=true;if($('#deleteChecked'))$('#deleteChecked').disabled=true;
 clearTimeout(logTimer);
 logTimer=setTimeout(fetchRecords,230);
});

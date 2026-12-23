// Prometheus values stay independent of the local run history.
async function loadInfrastructure(cfg,templates){
 if(!cfg.enabled)return {reachable:false,targets:[],middleware:[],network:[],errors:[]};
 const base=id=>templates.find(t=>t.id===id)?.query;
 const [data,cpu,memory,disk]=await Promise.all([
  api('/infrastructure').catch(()=>({reachable:false,targets:[],middleware:[],network:[],errors:['prometheus']})),
  queryMetric(cfg.cpu||base('cpu_usage')),queryMetric(cfg.memory||base('memory_usage')),queryMetric(cfg.disk||base('disk_usage'))
 ]);
 return buildHostSnapshot(data,{cpu,memory,disk});
}
function buildHostSnapshot(data,resources){
 const byHost=new Map(),network=data.network||[];
 function host(instance){
  if(!instance)return null;
  if(!byHost.has(instance))byHost.set(instance,{instance,healthy:null,network:{},cpu:[],memory:[],disk:[]});
  return byHost.get(instance);
 }
 // An exporter may have a custom job name or supply no network metrics.
 // Index all resource series by the complete instance label, including the port.
 const all={cpu:[],memory:[],disk:[]};
 for(const [key,rows] of Object.entries(resources)){
  for(const row of rows){
   const labels=row?.metric||{},raw=row?.value?.[1];
   const sample={value:raw==null||raw===''?NaN:Number(raw),labels};
   all[key].push(sample);
   host(labels.instance)?.[key].push(sample);
  }
 }
 for(const row of network){
  const item=host(row.instance);
  if(item){item.network=row;item.healthy=row.reachable??null}
 }
 for(const node of data.targets||[]){
  if(!byHost.has(node.instance)&&!/^node(?:[-_]exporter)?$/i.test(node.job))continue;
  const item=host(node.instance);
  if(item&&typeof node.healthy==='boolean')item.healthy=item.healthy===true||node.healthy;
 }
 function summarize(rows){
  const valid=sample=>Number.isFinite(sample.value)&&sample.value>=0&&sample.value<=100;
  const avg=list=>list.length?list.reduce((sum,sample)=>sum+sample.value,0)/list.length:null;
  const peak=rows.disk.filter(valid).reduce((best,row)=>!best||row.value>best.value?row:best,null);
  return {cpu:avg(rows.cpu.filter(valid)),memory:avg(rows.memory.filter(valid)),
   disk:peak?.value??null,mount:peak?.labels.mountpoint,
   metricWarnings:{cpu:rows.cpu.length>0,memory:rows.memory.length>0,disk:rows.disk.length>0}};
 }
 const hostMetrics=Object.create(null),hosts=[];
 for(const item of byHost.values()){
  const {instance,healthy,network}=item;
  hosts.push({instance,healthy});
  hostMetrics[instance]={...summarize(item),network,healthy};
 }
 hosts.sort((a,b)=>a.instance.localeCompare(b.instance,undefined,{numeric:true}));
 rememberHostMetrics(hostMetrics);
 return {...data,...summarize(all),hostMetrics,hosts,
  hostsSummary:{online:hosts.filter(n=>n.healthy===true).length,total:hosts.length}};
}
const hostMetricHistory=new Map();
function rememberHostMetrics(hostMetrics){
 const time=new Date().toISOString();
 for(const [instance,metrics] of Object.entries(hostMetrics)){
  const history=hostMetricHistory.get(instance)||{};
  for(const key of ['cpu','memory','disk','rx','tx','tcp']){
   const value=key==='rx'||key==='tx'||key==='tcp'?metrics.network?.[key]:metrics[key];
   if(!Number.isFinite(value))continue;
   const points=history[key]||[];points.push({time,value});history[key]=points.slice(-60);
  }
  hostMetricHistory.set(instance,history);
 }
}
function setSelectedHost(instance){
 selectedHost=instance;
 try{localStorage.setItem('watchtower.dashboardHost',instance)}catch{}
}
const charts={
 cpu:['CPU','%','var(--cpu)'],memory:['内存','%','var(--memory)'],disk:['磁盘','%','var(--disk)'],
 latency:['接口延迟',' ms','var(--latency)'],rx:['接收','B/s','var(--rx)'],tx:['发送','B/s','var(--tx)'],tcp:['TCP 连接','','var(--tcp)']
};
function formatSpeed(rate){
 if(!Number.isFinite(rate))return ['—',''];
 let i=0;
 while(rate>=1024&&i<4){rate/=1024;i++}
 return [rate.toFixed(rate>=100?0:rate>=10?1:2),['B/s','KiB/s','MiB/s','GiB/s','TiB/s'][i]];
}
function metricText(key,v){
 if(!Number.isFinite(v))return '—';
 if(['rx','tx'].includes(key))return formatSpeed(v).join(' ');
 return v.toLocaleString('zh-CN',{maximumFractionDigits:charts[key][1]==='%'?2:0})+charts[key][1];
}
function pointsFor(key){
 // HttpRunner latency is an application probe series and has no Prometheus
 // host label. Keep it on the shared probe history when a host is selected.
 if(page==='dashboard'&&selectedHost&&key!=='latency'){
  return infra.hostMetrics?.[selectedHost]?hostMetricHistory.get(selectedHost)?.[key]||[]:[];
 }
 return (key==='latency'?overview.probeHistory:overview.metricHistory[key]||[])?.filter(p=>Number.isFinite(p.value))||[];
}
function trend(key){
 const points=pointsFor(key),color=charts[key][2];
 if(!points.length)return `<div class="blank">${key==='latency'?'等待 HttpRunner 执行记录':'暂无历史采样'}</div>`;
 const vals=points.map(x=>x.value), peak=Math.max(...vals), bound=Math.max(peak,0.01);
 const step=Math.pow(10,Math.floor(Math.log10(bound)));
 const top=Math.ceil(bound*1.12/step*2)*step/2;
 const coords=vals.map((v,i)=>[points.length===1?500:i/(points.length-1)*1000,Math.max(0,Math.min(200,200-v/top*200))]);
 const path='M'+coords.map(p=>p.join(',')).join(' L');
 const labels=[...new Set([0,0.25,0.5,0.75,1].map(f=>Math.round(f*(points.length-1))))];
 return `<div class="plot" style="--series:${color}" data-series="${key}">
  <div class="axis">${[4,3,2,1,0].map(n=>`<span>${metricText(key,n*top/4)}</span>`).join('')}</div>
  <div class="plot-area">
   <svg viewBox="0 0 1000 200" preserveAspectRatio="none" role="img" aria-label="${charts[key][0]}历史趋势">
    <defs><linearGradient id="g-${key}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".30"/><stop offset="1" stop-color="${color}" stop-opacity=".01"/></linearGradient></defs>
    ${[0,50,100,150,200].map(y=>`<path d="M0 ${y}H1000" stroke="#273a50" stroke-dasharray="4 5" vector-effect="non-scaling-stroke"/>`).join('')}
    <path d="${path} V200 H${coords[0][0]} Z" fill="url(#g-${key})"/>
    <path d="${path}" fill="none" stroke="${color}" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
   </svg>
   <i class="end-point" style="left:${coords.at(-1)[0]/10}%;top:${coords.at(-1)[1]/2}%"></i>
   <div class="x-labels">${labels.map(i=>`<span>${bjTime(points[i].time).slice(11,19)}</span>`).join('')}</div>
   <div class="cross"><span></span></div>
  </div>
 </div>`;
}
document.addEventListener('pointermove',e=>{
 const area=e.target.closest('.plot-area');
 if(!area)return;
 const series=area.parentElement.dataset.series,points=pointsFor(series),rect=area.getBoundingClientRect();
 const i=Math.round(Math.min(1,Math.max(0,(e.clientX-rect.x)/rect.width))*(points.length-1));
 const cross=area.querySelector('.cross'),pct=points.length===1?50:i/(points.length-1)*100;
 cross.style.left=pct+'%';cross.firstElementChild.style.transform=pct>55?'translateX(calc(-100% - 16px))':'';
 cross.firstElementChild.textContent=bjTime(points[i].time).slice(5)+' · '+metricText(series,points[i].value);
});
function panelTitle(icon,title,extra=''){
 return `<header class="board-title"><h2>${ico(icon)}${title}</h2>${extra}</header>`;
}
function chartCard(key,keys){
 const pts=pointsFor(key),vals=pts.map(p=>p.value);
 const buttons=keys.map(k=>`<button data-chart="${k}" class="${k===key?'selected':''}">${charts[k][0]}</button>`).join('');
 return `<section class="board-card graph">${panelTitle('activity',key==='latency'?(selectedHost?'HttpRunner 延迟 · 全局':'HttpRunner 延迟'):page==='network'?'网络趋势':selectedHost?'单机资源趋势':'资源趋势',`<div class="chart-tabs">${buttons}</div>`)}
 <div class="graph-info"><span style="color:${charts[key][2]}">最近 <b>${metricText(key,vals.at(-1))}</b></span>
 <span>峰值 <b>${metricText(key,vals.length?Math.max(...vals):null)}</b></span>
 <span>${pts.length} ${key==='latency'?'次探测':'个采样点'} · 北京时间</span></div>
 ${trend(key)}</section>`;
}
function dial(label,v,icon,color,caption){
 const pct=Number.isFinite(v)?Math.min(100,Math.max(0,v)):0;
 return `<article class="board-card gauge-box" style="--accent:${color}">
 <div><div class="gauge-label">${label}</div><strong>${Number.isFinite(v)?v.toFixed(1)+'<small>%</small>':'—'}</strong><div class="caption" title="${esc(caption)}">${esc(caption)}</div></div>
 <div class="dial"><svg viewBox="0 0 96 96"><circle cx="48" cy="48" r="39" stroke="#23384e" fill="none" stroke-width="7"/>
 <circle cx="48" cy="48" r="39" stroke="currentColor" fill="none" stroke-width="7" pathLength="100" stroke-dasharray="${pct} 100" stroke-linecap="${pct?'round':'butt'}" transform="rotate(-90 48 48)"/>
 <circle cx="48" cy="48" r="29" stroke="currentColor" opacity=".4" fill="none" stroke-width="3" stroke-dasharray="1 5.075"/></svg>${ico(icon)}</div></article>`;
}
function boardHead(isNet=false){
 const n=overview.activeAlerts||0,full=document.body.classList.contains('wall');
 const state=!promConfig.enabled?'未接入':!infra.reachable?'连接失败':infra.errors?.length?'部分查询失败':'已连接';
 return `<div class="board-head"><div><div class="board-eyebrow"><i></i> WATCHTOWER / ${isNet?'NETWORK':'OVERVIEW'}</div><h1>${isNet?'网络监控':'运行监控大屏'}</h1></div>
  <div class="board-actions">${isNet?'':hostPicker()}<span class="feed ${state==='已连接'?'':'caution'}"><i></i>Prometheus ${state}</span>
  <span class="synced">${lastRefresh?bjTime(lastRefresh).slice(11,19):'—'} 更新 · 30s</span>
  <button data-go="alerts" class="${n?'alarm':''}">${ico('bell')}活动告警 <b>${n}</b></button>
  ${isNet?'<button data-go="dashboard">返回大屏</button>':`<button data-action="fullscreen">${ico(full?'close':'external')}${full?'退出全屏':'全屏'}</button>`}</div></div>`;
}
function hostPicker(){
 const hosts=infra.hosts||[];
 // Preserve scope when the selected target disappears. Switching silently to
 // aggregate data would make the dashboard misleading during an outage.
 const unavailable=selectedHost&&!infra.hostMetrics?.[selectedHost]
  ?`<option value="${esc(selectedHost)}" selected>${esc(selectedHost)} · 暂无数据</option>`:'';

 return `<label class="host-picker">查看范围<select data-host-select aria-label="选择查看主机"><option value="" ${selectedHost?'':'selected'}>集群总览 · ${hosts.length} 台主机</option>${unavailable}${hosts.map(host=>`<option value="${esc(host.instance)}" ${selectedHost===host.instance?'selected':''}>${esc(host.instance)}</option>`).join('')}</select></label>`;
}
function networkStats(host){
 // An omitted argument means the cluster aggregate. An explicit null means
 // that the selected host has no network sample and must stay empty.
 const source=host===undefined?(infra.network||[]):host?[host]:[];
 return ['rx','tx','tcp'].map(key=>{
  const nums=source.map(x=>x[key]).filter(Number.isFinite),value=nums.length?nums.reduce((a,b)=>a+b,0):null;
  const [amount,unit]=key==='tcp'?[metricText(key,value),'条']:formatSpeed(value);
  const label=key==='tcp'?'TCP 当前连接':key==='rx'?'接收速率':'发送速率';
  return `<div class="net-stat" style="--accent:${charts[key][2]}"><span class="net-icon ${key}">${ico(key==='tcp'?'layers':'arrow')}</span>
    <span>${label}</span><strong>${amount} <small>${value===null?'':unit}</small></strong></div>`;
 }).join('');
}
function middlewareRows(list){
 return list.map(m=>{
  const down=m.instances.filter(i=>i.reachable===false).length;
  const [state,desc]=down?['bad',down+' 采集失败']:m.status==='unhealthy'?['bad','业务异常']:m.status==='healthy'?['good','正常']:['caution','健康未知'];
  const meta=m.healthAvailable?m.healthy+' / '+m.total+' 健康':m.total+' 个目标';
  return `<button class="middleware-row" data-middleware="edit" data-id="${esc(m.id)}" title="${esc(m.detail+' · '+m.source)}">
   <span class="mw-symbol mw-${['mysql','elasticsearch','redis'].includes(m.id)?m.id:'other'}">${ico(({redis:'zap',elasticsearch:'search'})[m.id]||'database')}</span>
   <strong>${esc(m.name)}</strong><span>${meta}</span><span class="indicator ${state}"><i></i>${desc}</span></button>`;
 }).join('')||'<div class="blank">暂无中间件采集目标</div>';
}
let servicePage=1,mwPage=1,networkMetric='rx',networkOrder='tcp';
function sectionPage(name,n,size){
 const count=Math.max(1,Math.ceil(n/size)),p=Math.min(name==='service'?servicePage:mwPage,count);
 const button=(i,text)=>`<button data-board-list="${name}" data-to="${i}" ${i<1||i>count?'disabled':''}>${text}</button>`;
 return {start:(p-1)*size,controls:count<=1?'':`<div class="board-pages">${button(p-1,'‹')}${p}/${count}${button(p+1,'›')}</div>`};
}
function recentRuns(){
 const list=overview.recentRuns||[];
 if(!list.length)return '';
 const ratio=Math.round(100*list.filter(r=>r.status==='正常').length/list.length);
 return `<div class="run-strip">最近 ${list.length} 次探测<div>${list.map(r=>
  `<i class="${r.status==='正常'?'good':'bad'}" title="${esc(r.name+' · '+bjTime(r.finished)+' · '+r.status+' · '+r.latency+' ms')}"></i>`).join('')}</div>通过率 ${ratio}%</div>`;
}
function dashboard(){
 const summary=infra.hostsSummary||{online:0,total:0},current=selectedHost?infra.hostMetrics?.[selectedHost]:null,cards=infra.middleware||[];
 const metricCaption=(key,defaultText)=>{
  const scope=selectedHost?current:infra;
  if(Number.isFinite(scope?.[key])){
   if(!selectedHost)return defaultText;
   return key==='disk'?'最高使用率分区 '+(current.mount||'未标注'):selectedHost;
  }
  if(scope?.metricWarnings?.[key])return 'PromQL 返回无效使用率，请检查查询';
  return selectedHost?'当前主机没有独立指标':'暂无采样';
 };
 const active=services.filter(s=>s.status!=='演示中').sort((a,b)=>(b.status==='异常')-(a.status==='异常'));
 const ok=active.filter(s=>s.status==='正常').length,failed=active.filter(s=>s.status==='异常').length;
 const size=document.body.classList.contains('wall')&&innerHeight<850?2:3;
 const svc=sectionPage('service',active.length,size),mw=sectionPage('mw',cards.length,4);
 const top=active.slice(svc.start,svc.start+size).map(s=>{
  const state=s.status==='正常'?'good':s.status==='异常'?'bad':'caution';
  return `<button class="service-row" data-service-link="${esc(s.id)}" title="${esc([s.name,s.failedStep,s.error].filter(Boolean).join(' · '))}">
   <span><strong>${esc(s.name)}</strong><small class="${s.status==='异常'?'bad':''}">${esc(s.failedStep||s.error||(runnerCase(s)?'HttpRunner':'HTTP')+' · '+(s.enabled?frequency(s):'自动执行已停用'))}</small></span>
   <span class="indicator ${state}"><i></i>${esc(s.status||'待探测')}</span><span>${s.lastProbe?Number(s.latency).toLocaleString('zh-CN')+' ms':'—'}</span><span>${bjTime(s.lastProbe).slice(5)||'—'}</span></button>`;
 }).join('');
 return `<div class="board">${boardHead()}
 <section class="gauges">${dial('CPU 使用率',current?.cpu??(selectedHost?null:infra.cpu),'cpu',charts.cpu[2],metricCaption('cpu','主机平均 · 5 分钟'))}
 ${dial('内存使用率',current?.memory??(selectedHost?null:infra.memory),'layers',charts.memory[2],metricCaption('memory','主机平均'))}
 ${dial('磁盘使用率',current?.disk??(selectedHost?null:infra.disk),'database',charts.disk[2],metricCaption('disk','最高使用率分区 '+(infra.mount||'')))}
 ${selectedHost?hostStatusCard(current):dial('主机在线率',summary.total?summary.online/summary.total*100:null,'server','var(--online)',summary.online+' / '+summary.total+' 台在线')}</section>
 <div class="board-grid">
 ${chartCard(metricChoice,['cpu','memory','disk','latency'])}
 <section class="board-card network-summary">${panelTitle('trend',selectedHost?'单台网络连接':'网络连接',selectedHost?'<button data-go="network">所有主机明细 →</button>':'<button data-go="network">主机明细 →</button>')}<div class="net-values">${networkStats(selectedHost?(current?.network??null):undefined)}</div>
 <div class="caption">${selectedHost?esc(selectedHost)+' · 当前接收、发送和 TCP 连接':(infra.network||[]).length+' 台主机 · 收发速率为近 5 分钟均值'}</div></section>
 <section class="board-card business">${panelTitle('pulse',selectedHost?'业务探测 · 全局':'业务探测',svc.controls+'<button data-go="services">全部用例 →</button>')}
 <div class="service-caption"><b class="good">${ok} 正常</b> <b class="${failed?'bad':''}">${failed} 异常</b> <span>${active.length-ok-failed} 待探测</span></div>
 <div class="service-row service-head"><span>用例 / 最近结果</span><span>状态</span><span>探测耗时</span><span>最近探测</span></div>
 ${top||'<div class="blank">还没有业务探测用例</div>'}
 ${active.length<=1?recentRuns():''}
 </section>
 <section class="board-card middleware">${panelTitle('database',(selectedHost?'中间件 · 全局 · ':'中间件 · ')+cards.length,mw.controls+'<button data-go="middleware">管理模板 →</button>')}
 <div class="middleware-list">${middlewareRows(cards.slice(mw.start,mw.start+4))}</div></section>
 </div></div>`;
}
function hostStatusCard(host){
 const healthy=host?.healthy,state=healthy===true?'在线':healthy===false?'离线':'未知';
 const color=healthy===true?'var(--online)':healthy===false?'#ff8490':'#ffbf79';
 const arc=healthy===true?100:healthy===false?0:48;
 return `<article class="board-card gauge-box host-status" style="--accent:${color}"><div><div class="gauge-label">主机状态</div><strong>${state}</strong><div class="caption" title="${esc(selectedHost)}">${esc(selectedHost)}</div></div><div class="dial"><svg viewBox="0 0 96 96"><circle cx="48" cy="48" r="39" stroke="#23384e" fill="none" stroke-width="7"/><circle cx="48" cy="48" r="39" stroke="currentColor" fill="none" stroke-width="7" pathLength="100" stroke-dasharray="${arc} 100" stroke-linecap="round" transform="rotate(-90 48 48)"/></svg>${ico('server')}</div></article>`;
}
function networkPage(){
 const rows=[...(infra.network||[])];
 for(const t of infra.targets||[]){
  if(/^node(?:[-_]exporter)?$/i.test(t.job)&&!rows.some(x=>x.instance===t.instance))rows.push({instance:t.instance,reachable:t.healthy});
 }
 rows.sort((a,b)=>(b[networkOrder]??-1)-(a[networkOrder]??-1));
 const body=filterRows(rows).map(x=>`<tr><td>${esc(x.instance)}</td>
 <td><span class="indicator ${x.reachable===true?'good':x.reachable===false?'bad':'caution'}"><i></i>${x.reachable===true?'采集正常':x.reachable===false?'采集失败':'未知'}</span></td>
 <td>${metricText('rx',x.rx)}</td><td>${metricText('tx',x.tx)}</td><td>${metricText('tcp',x.tcp)}</td></tr>`).join('');
 return `<div class="board net-page">${boardHead(true)}
 <section class="board-card net-strip">${networkStats()}</section>
 ${chartCard(networkMetric,['rx','tx','tcp'])}
 <section class="board-card manager-panel">
 ${panelTitle('server','主机网络明细','<input class="search" id="searchInput" placeholder="搜索主机实例" value="'+esc(searchTerm)+'">')}
 <div class="caption">按主机汇总 · 收发速率为近 5 分钟均值，排除回环、Docker 和虚拟桥接接口。缺失值显示为 —。</div>
 <div class="log-scroll"><table class="data"><thead><tr><th>实例</th><th>采集状态</th>${['rx','tx','tcp'].map(k=>`<th><button data-order="${k}">${charts[k][0]}${k==='tcp'?'数':'速率'} ${networkOrder===k?'↓':''}</button></th>`).join('')}</tr></thead>
 <tbody>${body||'<tr><td colspan="5" class="empty-table">暂无主机网络指标</td></tr>'}</tbody></table></div></section></div>`;
}
document.addEventListener('click',e=>{
 const b=e.target.closest('button');
 if(!b)return;
 const d=b.dataset;
 if(d.chart){if(page==='network')networkMetric=d.chart;else metricChoice=d.chart;render()}
 if(d.order){networkOrder=d.order;pageNumber=1;render()}
 if(d.boardList){if(d.boardList==='service')servicePage=Number(d.to);else mwPage=Number(d.to);render()}
 if(d.serviceLink){
  go('services');caseId=d.serviceLink;caseView='detail';caseEngine=services.find(s=>s.id===caseId)?.engine||'http';render();
 }
});
document.addEventListener('change',e=>{
 if(!e.target.matches('[data-host-select]'))return;
 setSelectedHost(e.target.value);render();
 document.querySelector('[data-host-select]')?.focus({preventScroll:true});
});

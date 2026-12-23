// Templates are a starting point for a channel, never a second configuration step.
const deliveryHints = {
  wecom: ['群机器人地址','企业微信群'], feishu: ['群机器人地址','飞书群'],
  dingtalk: ['群机器人地址','钉钉群'], smtp: ['发件邮箱和授权码','邮箱'],
  sms: ['短信网关、手机号和模板编号','短信'], voice: ['语音网关和手机号','电话'],
  email: ['网关地址和收件邮箱','邮件 API'], webhook: ['接收消息的接口地址','Webhook']
};

function deliveryReady(c) {
  if(c.type==='smtp')return Boolean(c.smtpHost&&c.smtpFrom&&c.recipient);
  if(!c.url)return false;
  const k=deliveryKind(c);
  if(k==='email'&&!c.recipient)return false;
  if(['sms','voice'].includes(k)&&!c.phone)return false;
  if(k==='sms'){
    try{
      const payload=deliveryProtocol(c.payloadTemplate);
      if('templateCode' in payload&&(!payload.templateCode||payload.templateCode==='SMS_000000'))return false;
    }catch{return false}
  }
  return true;
}

function deliverySummary(text){
  const words={
    headline:'【级别 · 状态】规则名称', details:'告警对象、触发条件、失败步骤与时间等详情',
    summary:'告警对象、异常摘要和时间', speech:'适合电话播报的告警摘要', rule_name:'规则名称',
    step:'失败步骤', reason:'异常原因', target:'告警对象', value:'当前值', threshold:'阈值', time:'通知时间'
  };
  return text.replace(/\{\{([a-z_]+)}}|\{([a-z_]+)}/g,(raw,a,b)=>words[a||b]||raw);
}
function deliveryRow(c){
  const k=deliveryKind(c), format=deliveryFormat(c), ready=deliveryReady(c);
  const id=esc(c.id), label=deliveryLabels[k];
  const address=ready?(c.type==='smtp'?c.smtpHost+' · '+c.recipient:
    k==='email'?c.recipient:['sms','voice'].includes(k)?c.phone:'已填写接收地址'):'待填写'+deliveryHints[k][0];
  const status=c.enabled?'已启用':ready?'已停用':'待配置';
  return `<article class="delivery-row">
    <div class="delivery-meta"><h3>${esc(c.name)}</h3><span>${esc(label)} · ${esc(address)}</span></div>
    <span class="delivery-status ${c.enabled?'live':ready?'paused':''}">${status}</span>
    <div class="delivery-message">
      <div><span>标题</span><code title="${esc(format.title)}">${esc(deliverySummary(format.title))}</code></div>
      <div><span>正文</span><span title="${esc(format.body)}">${esc(deliverySummary(format.body))}</span></div>
    </div>
    <div class="rule-row-actions">
      <button class="button button-small button-soft" data-action="edit-channel" data-id="${id}">${ready?'编辑':'去配置'}</button>
      <button class="button button-small" data-action="test-channel" data-id="${id}" ${ready?'':'disabled'} title="${ready?'实际发送一条测试消息':'请先保存接收信息'}">测试</button>
      ${ready||c.enabled?`<button class="button button-small" data-action="toggle-channel" data-id="${id}">${c.enabled?'停用':'启用'}</button>`:''}
      <button class="button button-small button-danger" data-action="delete-channel" data-id="${id}">删除</button>
    </div>
  </article>`;
}
function channelsPage(){
  const ordered=channels.map(c=>({...c,platform:deliveryLabels[deliveryKind(c)]}))
    .sort((a,b)=>Number(b.enabled)-Number(a.enabled)||Number(deliveryReady(b))-Number(deliveryReady(a)));
  const rows=filterRows(ordered).map(deliveryRow).join('');
  const shortcuts=Object.keys(deliveryLabels).map(k=>{
    const draft=channels.find(c=>c.id===k&&!c.enabled&&!deliveryReady(c)&&!c.url&&!c.smtpHost);
    const [hint,label]=deliveryHints[k];
    return `<button type="button" class="delivery-shortcut" data-preset="${k}" data-action="${draft?'edit-channel':'new-channel'}" ${draft?'data-id="'+k+'"':''}>
      <strong>${label}</strong><span>${hint}</span><i aria-hidden="true">↗</i></button>`;
  }).join('');
  return `<section class="rules-workspace delivery-workspace">
    <header class="rules-hero"><div><div class="rules-eyebrow">WATCHTOWER / NOTIFICATIONS</div><h1>通知配置</h1>
      <p>选择通知方式，填写接收信息，预览消息后保存。启用渠道后，在告警规则中选择该渠道。</p></div>
      <button class="button rule-new-button" data-action="new-channel">＋ 新增渠道</button></header>
    <section class="rule-template-section">
      <div class="rule-section-head"><div><h2>从常用方式开始</h2><p>标题和正文已预填，点选一种方式即可配置。预览使用示例数据，点击测试会实际发送。</p></div>
      <button class="rule-custom-link" data-go="rules">设置告警规则 →</button></div>
      <div class="delivery-presets">${shortcuts}</div>
    </section>
    <section class="rules-list-section manager-panel"><div class="rule-list-head">
      <h2>通知渠道 <small>已启用 ${channels.filter(c=>c.enabled).length} / ${channels.length}</small></h2>
      <input class="rules-search" id="searchInput" aria-label="搜索通知渠道" placeholder="搜索名称、平台或消息内容" value="${esc(searchTerm)}"></div>
      <div class="rule-list">${rows||'<div class="rule-empty">没有匹配的渠道，请更换关键词或从上方添加。</div>'}</div>
    </section>
    <footer class="rule-footnote"><span class="rule-info-dot">i</span><span>同一规则要额外通知其他团队时，可用告警订阅追加接收渠道。仅记录的规则不会发送消息。</span><button data-go="subscriptions">管理订阅（${subscriptions.length}）</button></footer>
  </section>`;
}

function subscriptionForm(id){
  const cur=subscriptions.find(x=>x.id===id);
  const fields=[
    ['name','订阅名称','','text',true],
    ['ruleId','关注的告警规则','*','select',true,[['*','全部规则'],...rules.map(r=>[r.id,r.name])]],
    ['channelIds','接收渠道',cur?.channelIds??null,'route'],['enabled','保存后启用',false,'checkbox',true]
  ];
  openForm((cur?'编辑':'新增')+'告警订阅',fields,cur||{},async b=>{
    if(!b.channelIds.length)throw Error('请选择至少一个通知渠道');
    await api('/subscriptions'+(cur?'/'+encodeURIComponent(id):''),{method:cur?'PUT':'POST',body:JSON.stringify(b)});
  },'规则本身指定的渠道依然有效，相同渠道只会收到一条通知。');
  $('.route-modes label:last-child').style.display='none';
  bindRoute();
}
function subscriptionsPage(){
  const rows=filterRows(subscriptions).map(s=>`<article class="delivery-row subscription-row">
    <div class="delivery-meta"><h3>${esc(s.name)}</h3><span>${s.ruleId==='*'?'全部规则':esc(rules.find(r=>r.id===s.ruleId)?.name||s.ruleId)}</span></div>
    <span class="delivery-status ${s.enabled?'live':'paused'}">${s.enabled?'已启用':'已停用'}</span>
    <div class="subscription-targets">${routeSummary(s.channelIds)}</div>
    <div class="rule-row-actions"><button class="button button-small" data-action="route-edit" data-id="${esc(s.id)}">编辑</button>
      <button class="button button-small button-danger" data-action="route-delete" data-id="${esc(s.id)}">删除</button></div>
    </article>`).join('');
  return `<section class="rules-workspace"><header class="rules-hero"><div><button class="delivery-link" data-go="channels">← 返回通知配置</button>
    <h1>告警订阅</h1><p>为一条或全部规则追加通知渠道。选择「仅记录」的规则不会发送消息。</p></div>
    <button class="button rule-new-button" data-action="route-create">＋ 新增订阅</button></header>
    <section class="rules-list-section manager-panel"><div class="rule-list-head"><h2>订阅列表</h2>
    <input class="rules-search" id="searchInput" aria-label="搜索订阅" placeholder="搜索订阅名称" value="${esc(searchTerm)}"></div>
    <div class="rule-list">${rows||'<div class="rule-empty">暂无匹配的订阅</div>'}</div></section></section>`;
}

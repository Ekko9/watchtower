// Channel formats and platform protocols are edited together. Preview never sends a message.
const deliveryLabels = {
  wecom: '企业微信', feishu: '飞书', dingtalk: '钉钉', smtp: '邮箱 · SMTP',
  sms: '短信', voice: '语音电话', email: '邮件网关', webhook: '通用 Webhook'
};
function deliveryKind(c) {
  if (Object.hasOwn(deliveryLabels, c.presetId)) return c.presetId;
  if (Object.hasOwn(deliveryLabels, c.id)) return c.id;
  if (c.type === 'smtp' || c.type === 'wecom') return c.type;
  try {
    const p = JSON.parse(c.payloadTemplate);
    if (p.msg_type) return 'feishu';
    if (p.msgtype) return 'dingtalk';
    if (p.tts) return 'voice';
    if (p.templateCode) return 'sms';
    if (p.to && p.subject) return 'email';
  } catch { /* The editor can repair a malformed custom payload. */ }
  return 'webhook';
}
function deliveryFormat(c) {
  const k = deliveryKind(c);
  const old = typeof messageTemplates !== 'undefined' && messageTemplates.find(t => t.id === c.templateId);
  return {
    title: c.messageTitleTemplate || old?.title || c.subjectTemplate || '{headline}',
    body: c.messageBodyTemplate || old?.body || c.bodyTemplate ||
      ({voice:'{speech}', sms:'{summary}'})[k] || '{details}',
    style: c.messageStyle || (old ? '自定义通知格式' : ({sms:'短信简报', voice:'电话口播'})[k] || '详细告警')
  };
}
function deliveryProtocol(text) {
  try {
    const obj = JSON.parse(text);
    if (obj && typeof obj === 'object' && !Array.isArray(obj)) return obj;
  } catch { /* Report a readable error in the form. */ }
  throw Error('请展开高级设置，检查消息格式是否为有效的 JSON 对象');
}
function deliveryRecipientCheck(body) {
  const k = body.presetId;
  if (!body.name) throw Error('请给渠道起一个便于识别的名称');
  if (!body.messageTitleTemplate || !body.messageBodyTemplate) throw Error('请填写通知标题和正文，或直接使用推荐格式');
  if (body.type === 'smtp') {
    if (!Number.isInteger(body.smtpPort) || body.smtpPort < 1 || body.smtpPort > 65535)
      throw Error('请填写 1 到 65535 之间的邮件端口');
    if (body.enabled && !body.smtpHost) throw Error('请填写邮箱服务商提供的 SMTP 服务器');
    if (body.enabled && !body.smtpFrom) throw Error('请填写发件邮箱');
  } else {
    if (body.enabled && !body.url) throw Error('请填写接收通知的地址');
    const p = deliveryProtocol(body.payloadTemplate);
    if (body.enabled && k === 'sms' && ['', 'SMS_000000'].includes(p.templateCode))
      throw Error('请填写服务商审核通过的短信模板编号');
  }
  if (!body.enabled) return;
  if (['sms', 'voice'].includes(k) && !/[\d]/.test(body.phone || ''))
    throw Error('请填写接收通知的手机号码');
  if (['email', 'smtp'].includes(k)) {
    const list = (body.recipient || '').split(/[,，;；\r\n]+/).map(s => s.trim()).filter(Boolean);
    if (!list.length || list.length > 50 || list.some(v => !/^[^@\s]+@[^@\s]+$/.test(v)))
      throw Error('请填写 1 到 50 个有效收件邮箱，多个地址用逗号分隔');
  }
}
async function editDelivery(cur = null, choice = 'wecom', presets = null) {
  presets = presets || await api('/channels/presets');
  const k = cur ? deliveryKind(cur) : choice;
  const preset = presets.find(p => p.id === k);
  const channel = cur || preset;
  if (!channel || !preset) throw Error('未找到对应的平台格式，请刷新后重试');
  const type = channel.type;
  const isSMTP = type === 'smtp';
  const format = deliveryFormat(channel);
  const shortcuts = {
    详细告警: [isSMTP ? '[Watchtower] {headline}' : '{headline}', '{details}'],
    短信简报: ['{headline}', '{summary}'],
    电话口播: ['{headline}', '{speech}']
  };
  const styles = [['详细告警','详细告警 · 适合群聊和邮件'],['短信简报','简短提醒 · 适合短信'],
    ['电话口播','电话口播 · 适合语音通知'],['自定义通知格式','自定义文案']];
  const fields = [], advanced = [];
  const initial = {...channel, messageTitleTemplate: format.title, messageBodyTemplate: format.body,
    messageStyle: shortcuts[format.style] ? format.style : '自定义通知格式'};
  if (!cur) fields.push(['channelTemplate','通知方式',k,'select',true,
    Object.entries(deliveryLabels).filter(([id]) => presets.some(p => p.id === id))]);
  fields.push(['name','渠道名称',channel.name,'text',true,'例如 生产值班群']);
  if (isSMTP) {
    fields.push(
      ['smtpHost','SMTP 服务器','','text',true,'如 smtp.exmail.qq.com','在发件邮箱设置中开启 SMTP，复制服务器地址并申请授权码。'],
      ['smtpUser','邮箱登录账号','','text',false,'alerts@example.com'],
      ['smtpPassword','授权码或应用密码','','password',false,'由邮箱服务商提供'],
      ['smtpFrom','发件邮箱','','email',true,'alerts@example.com'],
      ['recipient','收件邮箱','','text',true,'ops@example.com, oncall@example.com','最多 50 位，多人用逗号分隔。收件人之间可见邮箱地址。']
    );
    advanced.push(['smtpSecurity','加密方式','ssl','select',false,'ssl::SSL/TLS|starttls::STARTTLS'],
      ['smtpPort','邮件端口',465,'number',false,'465 或 587']);
  } else {
    const urls = {
      wecom:['群机器人地址','https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…','在企业微信群中添加群机器人，复制机器人的完整 HTTPS Webhook 地址。'],
      feishu:['群机器人地址','https://open.feishu.cn/open-apis/bot/v2/hook/…','在飞书群设置中添加自定义机器人，复制完整 Webhook 地址。'],
      dingtalk:['群机器人地址','https://oapi.dingtalk.com/robot/send?access_token=…','在钉钉群中添加自定义机器人，复制完整 Webhook 地址。'],
      email:['邮件网关地址','https://…','由邮件服务商提供。普通邮箱请选「邮箱 · SMTP」。'],
      voice:['语音网关地址','https://…','需要已开通的语音网关，请按服务商文档检查高级设置。'],
      sms:['短信网关地址','https://…','需要已开通的短信网关，请按服务商文档检查高级设置。'],
      webhook:['接收地址','https://…','平台会把告警内容以 JSON 格式发送至该地址。']
    };
    const [label, example, note] = urls[k];
    fields.push(['url',label,'','password',true,example,note]);
    if (['feishu','dingtalk'].includes(k))
      fields.push(['signingSecret','加签密钥（可选）','','password',true,'仅在机器人启用签名校验时填写']);
    if (['sms','voice'].includes(k))
      fields.push(['phone','接收手机号','','tel',true,'多个号码用逗号分隔','按号码逐一投递。短信或电话可能产生费用。']);
    if (k === 'email') fields.push(['recipient','收件邮箱','','text',true,'多个地址用逗号分隔']);
    try {
      const obj = deliveryProtocol(channel.payloadTemplate);
      initial.payloadTemplate = JSON.stringify(obj, null, 2);
      if (k === 'sms' && Object.hasOwn(obj, 'templateCode')) {
        initial.smsCode = obj.templateCode === 'SMS_000000' ? '' : obj.templateCode;
        fields.push(['smsCode','短信模板编号','','text',true,'填写服务商审核通过的编号','会同步更新网关请求里的 templateCode 字段。']);
      }
    } catch { initial.payloadTemplate = channel.payloadTemplate || ''; }
    if (k === 'webhook') advanced.push(['type','发送方式',type,'select',true,'webhook::通用 Webhook|http::服务商 HTTP API']);
    if (type !== 'wecom') {
      if (k === 'webhook' || (channel.phone && !['voice','sms'].includes(k)))
        advanced.push(['phone','接收手机号','','tel',true,'多个号码用逗号分隔']);
      if (k === 'webhook' || (channel.recipient && k !== 'email'))
        advanced.push(['recipient','接收人','','text',true]);
      advanced.push(['secret','访问令牌（可选）','','password',true,'Bearer Token'],
        ['authHeader','自定义认证（可选）','','password',true,'如 Basic …','此项优先于访问令牌。']);
      if (!['feishu','dingtalk'].includes(k) && channel.signingSecret)
        advanced.push(['signingSecret','加签密钥（可选）','','password',true]);
    }
    advanced.push(['payloadTemplate','网关请求格式（JSON）','','textarea',true,'',
      '群机器人通常无需修改。请在字符串中保留标题 {headline}、正文 {details}，手机号用 {phone}，收件人用 {recipient}。']);
  }
  const content = [
    ['messageStyle','消息格式',initial.messageStyle,'select',true,styles],
    ['messageTitleTemplate',isSMTP?'邮件主题':'通知标题','','text',true],
    ['messageBodyTemplate',k==='voice'?'口播内容':'通知正文','','textarea',true,'',
      '花括号里的内容会在发送时自动替换。可直接使用推荐格式。']
  ];
  const enabled = ['enabled','保存后启用',false,'checkbox',true,'','保存不会发送测试。启用后，已关联的规则可以向此渠道发出通知。'];
  openForm((cur ? '编辑渠道 · ' : '新增渠道 · ') + deliveryLabels[k],
    [...fields,...content,...advanced,enabled],initial,async body => {
      body.type = body.type || type;
      body.presetId = k;
      if (!cur) body.description = preset.description;
      delete body.channelTemplate;
      body.templateId = ''; // Old templates are copied, not linked.
      if (isSMTP) {
        body.smtpPort = Number(body.smtpPort);
        body.subjectTemplate = body.messageTitleTemplate;
        body.bodyTemplate = body.messageBodyTemplate;
      } else {
        body.url = body.url.trim();
        const obj = deliveryProtocol(body.payloadTemplate);
        if (k === 'sms' && Object.hasOwn(obj,'templateCode') && 'smsCode' in body) obj.templateCode = body.smsCode;
        body.payloadTemplate = JSON.stringify(obj);
        delete body.smsCode;
      }
      deliveryRecipientCheck(body);
      await api('/channels'+(cur?'/'+encodeURIComponent(cur.id):''),{method:cur?'PUT':'POST',body:JSON.stringify(body)});
    });
  const form = $('#editForm');
  form.classList.add('delivery-modal');
  const q = name => form.querySelector('#f-'+name);
  const columns = document.createElement('div');
  columns.className = 'delivery-columns';
  columns.innerHTML = '<div class="delivery-left"><div class="delivery-step">1　接收人和地址</div><div class="form-grid" id="deliverySource"></div>'+
    '<div class="delivery-step">2　确认通知内容</div><div class="form-grid" id="deliveryText"></div>'+
    '<div class="delivery-chips"></div><details class="delivery-advanced"><summary>高级设置 · '+(isSMTP?'邮件连接':'网关格式和认证')+'</summary>'+
    '<div class="form-grid" id="deliveryTech"></div></details><div id="deliveryState"></div></div>'+
    '<aside class="delivery-preview"><div class="delivery-step">消息预览</div>'+
    '<div class="field"><label for="deliveryExample">告警场景</label><select id="deliveryExample" disabled><option value="">正在加载规则…</option></select></div>'+
    '<div class="delivery-events" role="group" aria-label="预览通知状态"><button type="button" data-preview-action="firing" aria-pressed="true">触发告警</button><button type="button" data-preview-action="repeat" aria-pressed="false">重复提醒</button><button type="button" data-preview-action="resolved" aria-pressed="false">告警恢复</button></div>'+
    '<div id="deliveryPreviewScope" class="delivery-preview-scope" aria-live="polite"></div><strong id="deliveryPreviewTitle"></strong><div id="deliveryPreviewBody" class="delivery-preview-body" aria-live="polite">正在生成示例…</div>'+
    '<small id="deliveryPreviewNote">仅预览，不发送。</small></aside>';
  const base = form.querySelector('.modal-body > .form-grid');
  function move(fieldList,id) {
    for (const [name] of fieldList) columns.querySelector('#'+id).append(q(name).closest('.field'));
  }
  move(fields,'deliverySource');
  move(content,'deliveryText');
  move(advanced,'deliveryTech');
  move([enabled],'deliveryState');
  base.replaceWith(columns);
  const toggle=q('enabled');
  const status=toggle.closest('.field');
  const enableLabel=status.querySelector('label[for="f-enabled"]');
  toggle.removeAttribute('style');
  enableLabel.prepend(toggle);
  form.querySelector('.modal-foot').prepend(columns.querySelector('#deliveryState'));
  status.querySelector('label:not([for])').remove();
  form.setAttribute('role','dialog');
  form.setAttribute('aria-modal','true');
  form.setAttribute('aria-label',form.querySelector('.modal-title').textContent);
  form.querySelector('.modal-close').setAttribute('aria-label','关闭');
  form.onkeydown=e=>{if(e.key==='Escape')$('#modalRoot').innerHTML=''};
  if (!cur) q('channelTemplate').onchange = e => editDelivery(null,e.target.value,presets).catch(err=>toast(err.message,true));
  if (isSMTP) {
    q('smtpSecurity').onchange = e => {q('smtpPort').value = e.target.value === 'ssl' ? 465 : 587;};
    q('smtpUser').onchange = e => {
      if (!q('smtpFrom').value && e.target.value.includes('@')) q('smtpFrom').value=e.target.value.trim();
    };
  } else {
    q('payloadTemplate').rows=8;
    if (q('smsCode')) {
      q('smsCode').oninput = () => {
        try {
          const p = deliveryProtocol(q('payloadTemplate').value);
          p.templateCode=q('smsCode').value.trim();
          q('payloadTemplate').value=JSON.stringify(p,null,2);
        } catch { /* The form will surface the invalid JSON. */ }
      };
      q('payloadTemplate').oninput = () => {
        try {
          const p = deliveryProtocol(q('payloadTemplate').value);
          q('smsCode').closest('.field').hidden=!Object.hasOwn(p,'templateCode');
          q('smsCode').value=p.templateCode || '';
        } catch { /* While editing JSON, wait for a valid object. */ }
      };
    }
  }
  q('messageBodyTemplate').rows=3;
  let active = q('messageBodyTemplate');
  function applyText(title,body,style) {
    q('messageTitleTemplate').value=title;
    q('messageBodyTemplate').value=body;
    q('messageStyle').value=style;
    schedulePreview();
  }
  q('messageStyle').onchange = e => {
    const opt=shortcuts[e.target.value];
    if (opt) applyText(...opt,e.target.value);
  };
  for (const name of ['messageTitleTemplate','messageBodyTemplate']) {
    q(name).onfocus = e => {active=e.target;};
    q(name).oninput = () => {q('messageStyle').value='自定义通知格式';};
  }
  const chips=columns.querySelector('.delivery-chips');
  const variables={headline:'标题',details:'详情',summary:'简报',rule_name:'规则名',target:'告警对象',value:'当前值',
    threshold:'阈值',service_name:'用例名',step:'失败步骤',reason:'原因',latency:'耗时（毫秒）',time:'通知时间'};
  chips.innerHTML='<span>点击插入</span>'+Object.entries(variables).map(([key,label])=>
    '<button type="button" title="{'+key+'}" data-token="'+key+'">'+label+'</button>').join('')+
    '<button type="button" id="deliveryReset">恢复推荐格式</button>';
  chips.onclick = e => {
    const key=e.target.closest('[data-token]')?.dataset.token;
    if (key) {
      active.setRangeText('{'+key+'}',active.selectionStart,active.selectionEnd,'end');
      active.focus();
      active.dispatchEvent(new Event('input',{bubbles:true}));
    } else if(e.target.id==='deliveryReset') {
      const recommended=deliveryFormat(preset);
      applyText(recommended.title,recommended.body,recommended.style);
    }
  };
  if (typeof messageTemplates !== 'undefined' && messageTemplates.length) {
    const tech=columns.querySelector('#deliveryTech');
    tech.insertAdjacentHTML('afterbegin',field('importFormat','从历史模板复制文案','','select',true,
      [['','选择历史模板'],...messageTemplates.map(t=>[t.id,t.name])],
      '仅复制标题和正文。保存后可以在本渠道独立修改。'));
    q('importFormat').onchange=e=>{
      const old=messageTemplates.find(t=>t.id===e.target.value);
      if (old) applyText(old.title,old.body,'自定义通知格式');
      e.target.value='';
    };
  }
  const scenarioSelect = form.querySelector('#deliveryExample');
  const title = form.querySelector('#deliveryPreviewTitle');
  const body = form.querySelector('#deliveryPreviewBody');
  const note = form.querySelector('#deliveryPreviewNote');
  const scope = form.querySelector('#deliveryPreviewScope');
  let timer, sequence=0, previewAction='firing';

  async function loadPreviewScenarios() {
    try {
      const catalog = await api('/channels/preview-scenarios');
      if (!form.isConnected) return;
      scenarioSelect.replaceChildren();
      for (const [source, groupName, items] of [
        ['template', '内置模板', catalog.templates], ['rule', '已保存规则', catalog.rules]
      ]) {
        if (!items.length) continue;
        const group = document.createElement('optgroup');
        group.label = groupName+'（'+items.length+'）';
        for (const item of items) {
          const option = new Option(item.name + (item.enabled === false ? ' · 已停用' : ''), source+':'+item.id);
          option.title = item.scope;
          group.append(option);
        }
        scenarioSelect.append(group);
      }
      if (!scenarioSelect.options.length) throw Error('没有可预览的告警场景');
      scenarioSelect.disabled = false;
      schedulePreview();
    } catch (err) {
      if (!form.isConnected) return;
      scenarioSelect.replaceChildren(new Option('无法加载告警场景',''));
      title.textContent = '预览加载失败';
      body.textContent = err.message;
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'button button-small';
      retry.textContent = '重新加载';
      retry.onclick = () => {retry.remove(); loadPreviewScenarios()};
      body.append(' ', retry);
    }
  }

  function schedulePreview() {
    if (scenarioSelect.disabled) return;
    const token=++sequence;
    clearTimeout(timer);
    const scenario = scenarioSelect.value;
    scope.textContent = scenarioSelect.selectedOptions[0]?.title || '';
    title.textContent = '';
    body.textContent = '正在生成示例…';
    note.textContent = '仅预览，不发送。';
    timer=setTimeout(async()=>{
      if (!form.isConnected) return;
      const draft={type,presetId:k,messageStyle:q('messageStyle').value,messageTitleTemplate:q('messageTitleTemplate').value.trim(),
        messageBodyTemplate:q('messageBodyTemplate').value.trim(),payloadTemplate:q('payloadTemplate')?.value};
      try {
        const result=await api('/channels/preview',{method:'POST',body:JSON.stringify({channel:draft,scenario,action:previewAction})});
        if (sequence!==token || !form.isConnected) return;
        title.textContent = result.title;
        body.textContent = result.body;
        note.textContent = result.note;
        scope.textContent = result.scope;
      } catch(err) {
        if (sequence!==token || !form.isConnected) return;
        title.textContent = '暂时无法预览';
        body.textContent = err.message;
      }
    },150);
  }
  scenarioSelect.onchange=schedulePreview;
  form.querySelectorAll('[data-preview-action]').forEach(button=>button.onclick=()=>{
    previewAction=button.dataset.previewAction;
    form.querySelectorAll('[data-preview-action]').forEach(item=>item.setAttribute('aria-pressed',String(item===button)));
    schedulePreview();
  });
  form.addEventListener('input',e=>{
    if (['messageTitleTemplate','messageBodyTemplate','payloadTemplate','smsCode'].includes(e.target.name)) schedulePreview();
  });
  loadPreviewScenarios();
}

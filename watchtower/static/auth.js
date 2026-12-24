// The server validates every request. Keep session credentials in its HttpOnly cookie.
const auth = (() => {
  const $ = selector => document.querySelector(selector);
  const gate = document.querySelector('#authGate');
  const form = gate.querySelector('#authForm');
  const inputs = form.elements;
  const dialog = document.querySelector('#passwordDialog');
  const changeForm = dialog.querySelector('form');
  const menu = document.querySelector('#accountMenu');
  const usernamePattern = '[A-Za-z0-9][A-Za-z0-9._\\x2d]{2,47}';
  let user = null, previous = null, generation = 0, setup = false;
  let broadcast;
  try { broadcast = new BroadcastChannel('watchtower-auth'); } catch {}

  // Reuse the real brand and theme controls; applyTheme binds both sets at startup.
  const header = gate.querySelector('.auth-head');
  header.append(document.querySelector('.brand').cloneNode(true),
                document.querySelector('.theme-toggle').cloneNode(true));

  function canView(name) {
    if (!user) return false;
    if (['users', 'audit', 'settings'].includes(name)) return user.role === '管理员';
    if (['channels', 'subscriptions', 'records'].includes(name)) return user.role !== '查看者';
    return true;
  }

  async function request(path, options = {}) {
    const response = await fetch('/api' + path, {
      ...options, credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', ...options.headers }
    });
    if (response.status === 204) return null;
    const text = await response.text();
    let data;
    try { data = JSON.parse(text); } catch {}
    if (!response.ok) {
      const message = data?.message || data?.error || (typeof data?.detail === 'string' && data.detail);
      const fallback = response.status === 403 ? '当前账号无权执行此操作' : '请求失败 (' + response.status + ')';
      throw Object.assign(new Error(message || fallback), { status: response.status });
    }
    if (data === undefined) throw Error('服务返回格式不正确，请检查部署配置');
    return data;
  }

  const post = (action, body) => request('/auth/' + action, { method: 'POST', body: JSON.stringify(body) });

  function showForm(firstRun, message = '') {
    setup = firstRun;
    gate.classList.toggle('is-setup', setup);
    $('#authTitle').textContent = setup ? '创建首位管理员' : '登录 Watchtower';
    $('#authIntro').textContent = message || (setup
      ? '首次使用，请先验证服务器权限并设置管理员账号。'
      : '使用工作空间账号访问监控平台。');
    $('#authRetry').hidden = true;
    form.hidden = false;
    $('#setupFields').hidden = $('#setupConfirm').hidden = $('#usernameHint').hidden = !setup;
    inputs.setupCode.disabled = inputs.name.disabled = inputs.confirmation.disabled = !setup;
    if (setup) inputs.username.pattern = usernamePattern;
    else inputs.username.removeAttribute('pattern');
    inputs.password.minLength = setup ? 12 : 1;
    inputs.password.maxLength = 128;
    inputs.password.placeholder = setup ? '12–128 个字符' : '请输入密码';
    inputs.password.autocomplete = setup ? 'new-password' : 'current-password';
    $('#authSubmit').textContent = setup ? '创建管理员' : '登录';
    $('#authError').textContent = '';
    (setup ? inputs.setupCode : inputs.username).focus({ preventScroll: true });
  }

  function lock(message = '登录已过期，请重新登录。') {
    if (!user) return;
    previous = user;
    user = null;
    ++generation;
    ++refreshSeq;
    document.body.setAttribute('data-locked', '');
    document.body.classList.remove('wall');
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    menu.open = false;
    dialog.close();
    $('#sidebar').classList.remove('open');
    $('#toastWrap').replaceChildren();
    form.reset();
    showForm(false, message);
    window.dispatchEvent(new CustomEvent('watchtower:logout'));
  }

  async function api(path, options = {}) {
    if (!user) throw Error('请先登录');
    if (user.role === '查看者' && options.method && options.method !== 'GET') {
      throw Error('查看者仅可读取监控数据');
    }
    const ticket = generation;
    try {
      const result = await request(path, options);
      if (ticket !== generation) throw Error('登录状态已变化，请重新操作');
      return result;
    } catch (error) {
      if (error.status === 401 && ticket === generation) lock();
      if (error.status === 403) throw Error('当前账号无权执行此操作，请联系管理员');
      throw error;
    }
  }

  function displayUser(account) {
    user = account;
    const name = user.name || user.username;
    const fields = {
      '[data-user-name]': name, '[data-username]': user.username,
      '[data-user-initial]': Array.from(name)[0], '[data-user-role]': user.role
    };
    for (const [selector, value] of Object.entries(fields)) {
      document.querySelectorAll(selector).forEach(el => { el.textContent = value; });
    }
    document.body.classList.toggle('is-admin', user.role === '管理员');
    document.body.classList.toggle('is-viewer', user.role === '查看者');
    document.querySelectorAll('.nav [data-page]').forEach(link => {
      link.hidden = !canView(link.dataset.page);
    });
  }

  async function check(submitted = false) {
    const ticket = generation;
    const status = await request('/auth/status');
    if (ticket !== generation) return;
    if (typeof status?.configured !== 'boolean') throw Error('无法读取账号初始化状态');
    if (!status.authenticated || !status.user) {
      if (user) lock();
      else showForm(!status.configured, submitted ? '请使用账号密码登录。若无法登录，请确认浏览器允许 Cookie。' : '');
      return;
    }
    // Keep an expired editor's in-memory draft for the same identity only.
    // A different user or access level always gets a clean page and fresh data.
    const prior = user || previous;
    if (prior && (prior.id !== status.user.id || prior.role !== status.user.role)) {
      document.body.setAttribute('data-locked', '');
      location.reload();
      return;
    }
    const returning = !!user;
    displayUser(status.user);
    if (returning) return;
    previous = null;
    ++generation;
    form.reset();
    document.body.removeAttribute('data-locked');
    window.dispatchEvent(new CustomEvent('watchtower:login', { detail: { user: { ...user } } }));
    if (!$('#caseForm') && !$('#modalBackdrop') && !$('#promUrl')) refresh();
  }

  async function start() {
    $('#authRetry').hidden = true;
    $('#authTitle').textContent = '正在验证登录状态';
    $('#authIntro').textContent = '';
    try { await check(); }
    catch (error) {
      $('#authTitle').textContent = '无法连接到监控平台';
      $('#authIntro').textContent = error.message;
      $('#authRetry').hidden = false;
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    const submit = $('#authSubmit');
    if (submit.disabled) return;
    const body = { username: inputs.username.value.trim(), password: inputs.password.value };
    submit.disabled = true;
    $('#authError').textContent = '';
    try {
      if (setup) {
        if (Array.from(body.password).length < 12 || Array.from(body.password).length > 128 || !body.password.trim()) throw Error('密码须为 12–128 个字符，不能全为空白');
        if (body.password !== inputs.confirmation.value) throw Error('两次输入的密码不一致');
        body.name = inputs.name.value.trim();
        body.setupCode = inputs.setupCode.value.trim();
        if (!body.name || !body.setupCode) throw Error('请输入姓名和初始化码');
      }
      await post(setup ? 'setup' : 'login', body);
      form.reset();
      broadcast?.postMessage('changed');
      await check(true);
    } catch (error) {
      if (setup && error.status === 409) {
        await start();
      } else {
        $('#authError').textContent = error.message;
        if (error.status === 401 && !setup) inputs.password.select();
      }
    } finally { submit.disabled = false; }
  };

  $('#authRetry').onclick = start;

  document.querySelectorAll('[data-logout]').forEach(button => {
    button.onclick = async () => {
      button.disabled = true;
      try {
        await post('logout');
      } catch (error) {
        if (error.status !== 401) return toast('退出失败，请重试。' + error.message, true);
      } finally { button.disabled = false; }
      lock('你已退出登录。');
      broadcast?.postMessage('logout');
      location.reload();
    };
  });
  document.addEventListener('click', e => { if (!menu.contains(e.target)) menu.open = false; });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') menu.open = false; });
  $('#changePassword').onclick = () => {
    menu.open = false;
    $('#passwordError').textContent = '';
    changeForm.elements.username.value = user.username;
    dialog.showModal();
  };
  $('#cancelPassword').onclick = () => dialog.close();
  dialog.onclose = () => changeForm.reset();
  changeForm.onsubmit = async event => {
    event.preventDefault();
    const submit = changeForm.querySelector('[type="submit"]');
    if (submit.disabled) return;
    const { currentPassword, newPassword, confirmation } = changeForm.elements;
    $('#passwordError').textContent = '';
    submit.disabled = true;
    try {
      if (newPassword.value !== confirmation.value) throw Error('两次输入的新密码不一致');
      if (Array.from(newPassword.value).length < 12 || Array.from(newPassword.value).length > 128 || !newPassword.value.trim()) throw Error('密码须为 12–128 个字符，不能全为空白');
      await post('password', { currentPassword: currentPassword.value, newPassword: newPassword.value });
      lock('密码已修改，请使用新密码重新登录。');
      broadcast?.postMessage('logout');
    } catch (error) {
      $('#passwordError').textContent = error.message;
      if (error.status === 401) await check().catch(() => lock());
    } finally { submit.disabled = false; }
  };

  // Share only a state change, never account details or credentials.
  if (broadcast) broadcast.onmessage = event => {
    if (event.data === 'logout') {
      lock('此账号已在其他标签页退出。');
      location.reload();
    } else check().catch(() => lock());
  };
  window.addEventListener('pageshow', event => {
    if (event.persisted) check().catch(() => lock());
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && user) check().catch(() => {});
  });
  // Editors may stay open for a long time without any other network traffic.
  setInterval(() => { if (user && !document.hidden) check().catch(() => {}); }, 60000);

  return {
    start, api, canView, check, usernamePattern,
    get user() { return user; },
    get admin() { return user?.role === '管理员'; },
    get viewer() { return user?.role === '查看者'; }
  };
})();

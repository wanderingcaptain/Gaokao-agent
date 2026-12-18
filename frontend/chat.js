'use strict';

const $ = id => document.getElementById(id);
const TOKEN = 'gaokao_auth_token';
const USER = 'gaokao_auth_user';
const TERMINAL = new Set(['completed', 'waiting', 'degraded', 'failed', 'cancelled', 'insufficient_data']);
const STATUS = {
  queued: '排队中', running: '研究中', waiting: '待确认', completed: '已完成',
  degraded: '已到执行上限', failed: '未完成', cancelled: '已停止', insufficient_data: '资料不足',
};
const ROLES = {coordinator: '协调', major_research: '专业研究', admissions: '招生研究', planner: '志愿规划', reviewer: '方案审核'};
const FIELDS = {interest: '兴趣', career_goal: '职业方向', learning_preference: '学习偏好', excluded_city: '排除城市', annual_budget_max: '年度预算上限'};
const SUBJECTS = ['物理', '历史', '化学', '生物', '地理', '政治'];
let account = null;
let authEpoch = 0;
let selection = 0;
let sid = null;
let current = null;
let sessions = [];
let activeRun = null;
let submitting = false;
let cancelling = false;
let watcher = null;
let listRequest = 0;
let detailsRequest = 0;
let knowledgeRequest = 0;
let knowledge = {profile: {}, memories: []};
let coverage = [];
let showingArchive = false;
let authMode = 'login';
let authPending = false;
let historyRequest = 0;
let historyQuery = null;
let historyContext = null;
let signedInToken = null;

let replyRun = null;
let replyFrame = 0;
const devPanel = {selected: null, runId: null, generation: 0, timer: null, rows: new Map()};
const comparison = new Map();
const formLogin = location.pathname === '/' && new URLSearchParams(location.search).get('next') === 'form';
let noticeTimer;

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'icon');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', '/static/assets/icons.svg#' + name);
  svg.append(use);
  return svg;
}

function iconLabel(control, name, label) {
  control.replaceChildren(icon(name), document.createTextNode(label));
  return control;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, action, className = 'quiet') {
  const node = element('button', text, className);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function feedback(id, text = '') {
  $(id).textContent = text;
  $(id).hidden = !text;
}

function notify(text = '') {
  clearTimeout(noticeTimer);
  feedback('notice', text);
  if (!text) return;
  const success = /^(已复制|已退出|考生条件已保存|对话已|标题已)/.test(text);
  $('notice').classList.toggle('success', success);
  $('notice').prepend(icon(success ? 'check' : 'info'));
  const close = button('', () => notify(), 'quiet icon-button');
  close.setAttribute('aria-label', '关闭提示');
  close.append(icon('close'));
  $('notice').append(close);
  noticeTimer = setTimeout(() => notify(), success ? 2800 : 9000);
}

function handleError(error) {
  if (error.name !== 'AbortError') notify(error.message);
}

function key(name, id = sid) {
  return `gaokao_v2_${account.id}_${name}${id ? '_' + id : ''}`;
}

function stored(name) {
  try { return JSON.parse(localStorage.getItem(name)); } catch { return null; }
}

function errorText(detail, fallback) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map(item => {
      const message = item.msg?.replace(/^Value error, /, '');
      return message && /[\u3400-\u9fff]/.test(message) ? message : fallback;
    }).filter((text, i, all) => all.indexOf(text) === i).join('。') || fallback;
  }
  return fallback;
}

async function request(path, {method = 'GET', body, auth = true} = {}) {
  const epoch = authEpoch;
  const token = localStorage.getItem(TOKEN);
  const headers = {};
  if (auth && token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetch(path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(15000), cache: 'no-store'});
  } catch (error) {
    if (epoch !== authEpoch) throw new DOMException('', 'AbortError');
    throw new Error(error.name === 'TimeoutError' ? '连接超时，请重试。' : '无法连接服务，请检查网络后重试。');
  }
  if (epoch !== authEpoch) throw new DOMException('', 'AbortError');
  if (auth && response.status === 401) {
    clearAccount(token);
    throw new Error('登录已失效，请重新登录。');
  }
  const data = await response.json().catch(() => null);
  if (epoch !== authEpoch) throw new DOMException('', 'AbortError');
  if (!response.ok || data === null) {
    const error = new Error(errorText(data?.detail, response.status === 422 ? '请检查输入内容。' : '服务暂时无法处理请求，请重试。'));
    error.status = response.status;
    throw error;
  }
  return data;
}

const api = (path, options) => request('/api/v2/agent' + path, options);
const sessionPath = id => '/sessions/' + encodeURIComponent(id);
const selectedSession = () => sessions.find(session => session.id === sid);
const selectedRun = () => activeRun?.session_id === sid ? activeRun : null;
const currentSelection = (epoch, version) => epoch === authEpoch && version === selection;

function changeUrl(id, replace = false, removeProfile = false) {
  const url = new URL(location.href);
  if (id) url.searchParams.set('session', id);
  else url.searchParams.delete('session');
  if (removeProfile) url.searchParams.delete('profile');
  history[replace ? 'replaceState' : 'pushState'](null, '', url);
}

function clearAccount(token, stripSession = false) {
  clearFillingTab();
  if (token && localStorage.getItem(TOKEN) === token) {
    localStorage.removeItem(TOKEN);
    localStorage.removeItem(USER);
  }
  authEpoch++;
  notify();
  document.title = '高考 Agent · 志愿研究室';
  watcher?.controller.abort();
  watcher = null;
  account = signedInToken = null;
  $('dev-panel').hidden = true;
  $('dev-panel').open = false;
  $('dev-run').replaceChildren();
  $('dev-run').disabled = true;
  devPanel.selected = null;
  resetDevTrace();
  current = null;
  sid = null;
  sessions = [];
  activeRun = null;
  submitting = cancelling = false;
  showingArchive = false;
  knowledge = {profile: {}, memories: []};
  coverage = [];
  historyContext = currentArtifact = null;
  resetHistory();
  comparison.clear();
  renderComparison();
  $('workspace').hidden = $('loading').hidden = $('logout').hidden = $('account-name').hidden = true;
  $('conversation-head').hidden = true;
  $('model-select').replaceChildren();
  $('auth').hidden = false;
  $('account-name').textContent = '';
  $('account-name').removeAttribute('title');
  delete $('account-name').dataset.initial;
  $('session-search').value = $('message').value = $('username').value = '';
  $('conversation-title').textContent = '新对话';
  feedback('session-context');
  $('memory-summary').textContent = $('coverage').textContent = '';
  $('profile-form').reset();
  closePanel('sidebar');
  closePanel('inspector');
  $('session-form').reset();
  for (const id of ['messages', 'sessions', 'memories', 'artifact-content', 'history-results', 'confirmations',
    'profile-summary', 'profile-extra', 'last-plan', 'choice-body', 'adjust-fields', 'confirmation-text', 'version-comparison']) $(id).replaceChildren();
  document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
  setAuthMode('login');
  $('plan-page').hidden = $('plans-home').hidden = true;
  $('plan-library').replaceChildren();
  $('print-plan-page')?.remove();
  $('artifact-title').textContent = '我的志愿方案';
  $('back-to-chat').href = '/';
  if (stripSession) history.replaceState(null, '', location.pathname);
}

function setAuthMode(mode) {
  authMode = mode;
  const register = mode === 'register';
  $('auth-title').textContent = register ? '创建账号' : formLogin ? '登录后开始填表' : '登录志愿研究室';
  $('auth-subtitle').textContent = register ? '保存你的考生条件、对话和每版志愿方案' :
    formLogin ? '使用同一个账号管理填报信息与志愿方案' : '登录后可随时查看对话和志愿方案';
  iconLabel($('auth-submit'), 'arrow', register ? '创建并登录' : '登录');
  $('auth-switch-text').textContent = register ? '已有账号？' : '还没有账号？';
  $('auth-switch').textContent = register ? '返回登录' : '创建账号';
  $('password').placeholder = register ? '设置 8–32 位密码' : '请输入密码';
  $('password').autocomplete = register ? 'new-password' : 'current-password';
  $('password').value = $('password-confirm').value = '';
  $('auth-again').hidden = $('auth-rules').hidden = !register;
  for (const control of document.querySelectorAll('[data-password]')) passwordVisibility(control, false);
  $('password-confirm').required = register;
  checkCredentials();
  feedback('auth-error');
}

function passwordVisibility(control, visible) {
  const input = $(control.dataset.password);
  input.type = visible ? 'text' : 'password';
  control.setAttribute('aria-label', (visible ? '隐藏' : '显示') + (input.id === 'password' ? '密码' : '确认密码'));
  control.replaceChildren(icon(visible ? 'eye-off' : 'eye'));
}

function checkCredentials() {
  const username = $('username').value.trim(), password = $('password').value;
  const validUser = /^[A-Za-z0-9_]{3,20}$/.test(username);
  const validPassword = /^(?=.*[A-Za-z])(?=.*\d)\S{8,32}$/u.test(password);
  $('username-rule').classList.toggle('valid', validUser);
  $('password-rule').classList.toggle('valid', validPassword);
  if (authMode !== 'register') return true;
  if (!validUser) return 'username';
  if (!validPassword) return 'password';
  return true;
}

async function authenticate(event) {
  event.preventDefault();
  if (authPending) return;
  const username = $('username').value.trim();
  const password = $('password').value;
  const credentials = checkCredentials();
  if (credentials !== true) {
    feedback('auth-error', $(credentials + '-rule').textContent + '。');
    $(credentials).focus();
    return;
  }
  if (authMode === 'register' && password !== $('password-confirm').value) {
    feedback('auth-error', '两次输入的密码不一致。');
    $('password-confirm').focus();
    return;
  }
  authPending = true;
  $('auth-submit').setAttribute('aria-busy', 'true');
  $('auth-submit').disabled = $('auth-switch').disabled = true;
  feedback('auth-error');
  notify();
  try {
    const result = await request('/api/v1/auth/' + authMode, {method: 'POST', body: {username, password}, auth: false});
    localStorage.setItem(TOKEN, result.data.token);
    localStorage.setItem(USER, JSON.stringify(result.data.user));
    $('password').value = $('password-confirm').value = '';
    await start();
  } catch (error) {
    if (error.name !== 'AbortError') feedback('auth-error', error.message);
  } finally {
    authPending = false;
    $('auth-submit').removeAttribute('aria-busy');
    $('auth-submit').disabled = $('auth-switch').disabled = false;
  }
}

function renderSessions() {
  const search = $('session-search').value.trim().toLocaleLowerCase();
  const visible = sessions.filter(session => session.archived === showingArchive && (session.title || '新对话').toLocaleLowerCase().includes(search));
  $('show-archive').setAttribute('aria-pressed', showingArchive);
  iconLabel($('show-archive'), showingArchive ? 'back' : 'archive', showingArchive ? '返回' : '归档');
  $('show-archive').title = showingArchive ? '返回最近对话' : '查看已归档的对话';
  $('archive-hint').hidden = !showingArchive;
  $('session-heading').textContent = showingArchive ? '已归档' : '最近对话';
  $('sessions').replaceChildren();
  if (!visible.length) {
    const empty = element('div', null, 'empty');
    empty.append(icon(search ? 'search' : showingArchive ? 'archive' : 'chat'),
      element('p', search ? '没有匹配的对话' : showingArchive ? '暂无归档' : '对话记录会保存在这里'));
    if (search) empty.append(button('清空搜索', () => {
      $('session-search').value = '';
      renderSessions();
      $('session-search').focus();
    }));
    $('sessions').append(empty);
  }
  for (const session of visible) {
    const title = session.title || '新对话';
    const item = button(title, () => selectSession(session.id).catch(handleError), 'session-item');
    item.title = title + (session.updated_at ? ' · ' + new Date(session.updated_at * 1000).toLocaleString('zh-CN') : '');
    item.prepend(icon('chat'));
    if (session.running || activeRun?.session_id === session.id) {
      item.prepend(element('span', '● ', 'run-dot'));
      item.setAttribute('aria-label', title + '，研究中');
    }
    if (session.id === sid) item.setAttribute('aria-current', 'page');
    const more = button('⋯', () => openSessionSettings(session), 'quiet session-more');
    more.setAttribute('aria-label', '对话设置：' + title);
    more.setAttribute('aria-haspopup', 'dialog');
    more.setAttribute('aria-controls', 'session-dialog');
    const row = element('div', null, 'session-row');
    row.append(item, more);
    $('sessions').append(row);
  }
}

async function loadSessions() {
  const index = ++listRequest;
  const data = await api('/sessions');
  if (index !== listRequest) return;
  sessions = data.sessions;
  if (data.active_run) setActive(data.active_run);
  renderSessions();
  renderControls();
}

async function loadModels(epoch) {
  const {models, default_provider} = await api('/models');
  if (epoch !== authEpoch) return;
  const picker = $('model-select');
  picker.replaceChildren(...models.map(model => {
    const option = new Option(model.name + (model.configured ? '' : '（未配置）'), model.provider);
    option.disabled = !model.configured;
    return option;
  }));
  const saved = localStorage.getItem(key('model', null));
  const enabled = models.filter(model => model.configured);
  picker.value = [saved, default_provider].find(provider => enabled.some(model => model.provider === provider)) ||
    enabled[0]?.provider || default_provider;
}

const personalEndpoint = '/settings/deepseek';
const settingsSubmit = $('settings-form').querySelector('[type=submit]');
$('settings-dialog').addEventListener('close', () => $('personal-key').value = '');
$('open-settings').addEventListener('click', async () => {
  const dialog = $('settings-dialog');
  $('settings-form').reset();
  feedback('settings-error');
  $('settings-status').textContent = '正在读取配置…';
  $('delete-key').hidden = true;
  settingsSubmit.disabled = true;
  dialog.showModal();
  try {
    const {model, persistent} = await api(personalEndpoint);
    if (!dialog.open) return;
    $('personal-model').value = model || 'deepseek-v4-pro';
    $('delete-key').hidden = !model;
    $('personal-key').placeholder = model ? '重新输入密钥以更新配置' : '粘贴以 sk- 开头的密钥';
    $('settings-status').textContent = (model ? '当前账号已配置。' : '当前账号未配置。') +
      (persistent ? '密钥由 Windows 加密保存在本机。' : '密钥仅在本次服务运行期间有效。');
    settingsSubmit.disabled = false;
  } catch (error) {
    if (error.name !== 'AbortError') feedback('settings-error', error.message);
  }
});

async function updatePersonalModel(remove) {
  const epoch = authEpoch;
  const field = $('personal-key');
  const options = remove ? {method: 'DELETE'} :
    {method: 'PUT', body: {model: $('personal-model').value, api_key: field.value.trim()}};
  field.value = '';
  settingsSubmit.disabled = $('delete-key').disabled = true;
  feedback('settings-error');
  try {
    await api(personalEndpoint, options);
    if (!remove) localStorage.setItem(key('model', null), 'deepseek');
    else if (localStorage.getItem(key('model', null)) === 'deepseek') localStorage.removeItem(key('model', null));
    await loadModels(epoch);
    if (epoch !== authEpoch) return;
    renderControls();
    $('settings-dialog').close();
    notify(remove ? '已移除个人密钥。' : '已保存并选用 DeepSeek，首次发送时验证密钥。');
  } catch (error) {
    if (epoch === authEpoch) feedback('settings-error', error.message);
  } finally {
    settingsSubmit.disabled = $('delete-key').disabled = false;
  }
}

$('settings-form').addEventListener('submit', event => {
  event.preventDefault();
  updatePersonalModel(false);
});
$('delete-key').addEventListener('click', () => {
  if (confirm('确定移除此账号保存的 DeepSeek 密钥吗？')) updatePersonalModel(true);
});

function setDraft(text) {
  $('message').value = text;
  if (text) localStorage.setItem(key('draft'), text);
  else {
    localStorage.removeItem(key('draft'));
    localStorage.removeItem(key('history_candidate'));
  }
  renderControls();
}

async function selectSession(id, {replace = false, writeUrl = true, focus = false} = {}) {
  const epoch = authEpoch;
  const version = ++selection;
  replyRun = null;
  cancelAnimationFrame(replyFrame);
  const session = sessions.find(item => item.id === id);
  if (session) showingArchive = session.archived;
  sid = id;
  current = null;
  devPanel.selected = null;
  resetDevTrace();
  $('message').value = localStorage.getItem(key('draft')) || '';
  if (writeUrl) changeUrl(id, replace);
  localStorage.setItem(key('session', null), id || '');
  renderSessions();
  renderConversation(true);
  closePanel('sidebar');
  if (id) await refreshSession();
  if (focus && currentSelection(epoch, version)) $('message').focus();
}

async function refreshSession() {
  if (!sid) return;
  const epoch = authEpoch;
  const version = selection;
  const index = ++detailsRequest;
  const data = await api(sessionPath(sid));
  if (!currentSelection(epoch, version) || index !== detailsRequest) return;
  current = data;
  const pendingKey = key('submission');
  const pending = stored(pendingKey);
  if (pending && data.runs.some(run => run.request_id === pending.request_id)) {
    acknowledge(pending, pendingKey, key('draft'), key('history_candidate'));
  }
  const run = data.runs.find(item => !TERMINAL.has(item.status));
  if (run) setActive(run);
  renderConversation();
}

function statusOf(run) {
  return run?.cancel_requested && !TERMINAL.has(run.status) ? '正在停止' : STATUS[run?.status] || '';
}

function renderControls() {
  const session = selectedSession();
  const run = selectedRun();
  const previous = current?.runs[0];
  const picker = $('model-select');
  const model = picker.selectedOptions[0];
  const modelReady = !!model && !model.disabled;
  const hasConfirmations = Object.values(current?.state.pending || {}).some(item => item.profile_version === current.state.profile_version);
  const status = session?.archived ? '已归档' : statusOf(run || (previous?.status === 'waiting' && !hasConfirmations ? null : previous));
  $('conversation-title').textContent = session?.title || '新对话';
  $('conversation-title').title = $('conversation-title').textContent;
  feedback('task-status', status);
  $('task-status').dataset.status = (run || previous)?.status || '';
  $('other-run').hidden = !activeRun || !!run;
  $('message-form').hidden = !!session?.archived;
  $('archived-composer').hidden = !session?.archived;
  picker.disabled = submitting || !!activeRun || !modelReady;
  picker.title = model?.textContent || '';
  $('send').disabled = !modelReady || submitting || !!activeRun || !$('message').value.trim() || (!!sid && !current);
  $('send').setAttribute('aria-busy', String(submitting));
  $('send').setAttribute('aria-label', submitting ? '正在提交' : '发送');
  $('send').hidden = !!run;
  const reference = account && stored(key('history_candidate'));
  const hasReference = reference?.prompt && $('message').value.includes(reference.prompt);
  const value = $('message').value;
  $('composer-hint').textContent = !modelReady ? '请在系统设置中配置模型' :
    run ? '可以离开页面，进度会保留' :
    activeRun ? '研究结束后可发送，草稿会自动保存。' :
    hasReference ? (reference.plan && $('message').value.trim() === reference.prompt ? '为所选候选生成志愿方案' : '已关联所选历年录取候选') :
    value.length > 3500 ? value.length + ' / 4000' :
    matchMedia('(pointer: coarse)').matches ? '' : 'Enter 发送 · Shift + Enter 换行';
  $('composer-hint').classList.toggle('important', !modelReady || !!hasReference || value.length > 3500);
  $('message').placeholder = session ? '继续提问，或告诉我想调整哪些志愿…' : '想读什么专业，想去哪里上大学？';
  $('edit-profile').disabled = !!activeRun;
  $('cancel').disabled = !run || !!run.cancel_requested || cancelling;
  $('cancel').hidden = !run;
  $('cancel').textContent = run?.cancel_requested ? '正在停止…' : '停止';
  for (const control of $('confirmations').querySelectorAll('button')) {
    control.disabled = !!activeRun || submitting || (!modelReady && control.classList.contains('primary'));
  }
  for (const control of $('memories').querySelectorAll('input,button')) control.disabled = !!activeRun;
}

function renderConversation(forceScroll = false) {
  cancelAnimationFrame(replyFrame);
  const log = $('messages');
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  const oldTop = log.scrollTop;
  const state = current?.state;
  const conversation = state?.conversation || [];
  const run = selectedRun();
  log.replaceChildren();
  const welcomeVisible = !conversation.length && !run && (!sid || !!current) && !selectedSession()?.archived;
  $('workspace').classList.toggle('starting', welcomeVisible);
  $('start-tools').hidden = !welcomeVisible;
  if (!conversation.length && !run) {
    if (welcomeVisible) {
      const welcome = element('div', null, 'welcome');
      welcome.append(element('h2', '今天想了解什么？'),
        element('p', '从兴趣聊起，或用省位次找合适的大学。'));
      log.append(welcome);
    } else log.append(element('p', current ? '这段对话还没有消息。' : '正在读取对话…', 'empty'));
  }
  const reportsByRun = new Map();
  const artifacts = Object.values(state?.artifacts || {});
  const plans = artifacts.filter(a => a.rows);
  const plansByRun = new Map(plans.filter(p => p.contract?.run_id).map(p => [p.contract.run_id, p]));
  const attachedReviews = new Set(plans.map(a => a.review_id));
  const runs = new Map((current?.runs || []).map(item => [item.id, item]));
  if (run) runs.set(run.id, run);
  const pendingPlanTexts = new Set(Object.values(state?.pending || {}).filter(item =>
    item.kind === 'plan' && item.profile_version === state.profile_version).map(item => item.text));
  for (const artifact of artifacts.sort((a, b) => a.created_at - b.created_at)) {
    if (artifact.rows || attachedReviews.has(artifact.artifact_id)) continue;
    const runId = artifact.contract?.run_id || 'legacy';
    const owner = runs.get(runId);
    if (plansByRun.has(runId) || owner?.plan_stage || owner?.result?.confirmation_id) continue;
    if (!reportsByRun.has(runId)) reportsByRun.set(runId, []);
    reportsByRun.get(runId).push(artifact);
  }
  const latest = current?.runs[0];
  for (const [index, message] of conversation.entries()) {
    if (message.role === 'user') {
      const next = conversation[index + 1];
      const confirmed = next?.role === 'assistant' && runs.get(next.run_id);
      if (confirmed?.input_text === message.content &&
          (confirmed.plan_stage === 'generation' || (confirmed.confirmed && plansByRun.has(confirmed.id)))) continue;
    }
    const messageRun = runs.get(message.run_id);
    if (message.role === 'assistant') {
      const plan = state.artifacts?.[message.artifact_id] || plansByRun.get(message.run_id);
      if (plan?.rows) {
        log.append(planMessage(plan));
        continue;
      }
      if (messageRun?.plan_stage === 'generation' && messageRun.status === 'failed' && messageRun.id !== latest?.id) {
        const past = element('details', null, 'past-attempt');
        past.append(element('summary', '查看上次制表未完成的原因'), element('p', message.content));
        log.append(past);
        continue;
      }
      if ((messageRun?.status === 'waiting' && messageRun.result?.confirmation_id) ||
          (messageRun?.plan_stage === 'confirmation' && pendingPlanTexts.has(message.content))) continue;
    }
    const reveal = index === conversation.length - 1 && message.role === 'assistant'
      && replyRun?.id === latest?.id && terminalReply(latest, message);
    const node = messageNode(message.role, message.content, reveal ? replyRun : null);
    if (message.role === 'assistant') {
      for (const report of reportsByRun.get(message.run_id) || []) node.append(reportNode(report, state));
      reportsByRun.delete(message.run_id);
    }
    log.append(node);
  }
  if (run && run.plan_stage !== 'generation' && !current?.input_saved
      && !current?.runs.some(item => item.id === run.id && TERMINAL.has(item.status))) {
    log.append(messageNode('user', run.input_text));
  }
  for (const reports of reportsByRun.values()) {
    for (const report of reports) log.append(reportNode(report, state));
  }
  renderRunActivity();
  if (watcher?.id === run?.id && watcher?.reply && !current?.input_saved) {
    renderStreamReply(watcher);
  }
  if (latest && !run && ['failed', 'degraded', 'cancelled'].includes(latest.status)) {
    const actions = element('div', null, 'actions');
    const retry = current.runs.find(item => item.input_text && !item.confirmed);
    const canRetryConfirmation = latest.confirmed && Object.values(state?.pending || {}).some(
      item => item.retry_after_provider_error && item.profile_version === state.profile_version);
    if (retry && !canRetryConfirmation && !selectedSession()?.archived) {
      actions.append(button('将问题放回输入框', () => {
        if (appendDraft(retry.input_text)) $('message').focus();
      }, 'secondary'));
    }
    actions.append(button('查历年录取', openHistory, 'secondary'));
    log.append(actions);
  }
  renderConfirmations(state);
  const shortcuts = $('last-plan');
  shortcuts.replaceChildren();
  shortcuts.hidden = !plans.length;
  if (plans.length) {
    const plan = state.artifacts[state.plans?.at(-1)] || plans.at(-1);
    const link = planLink(plan);
    iconLabel(link, 'arrow', '查看第 ' + (plan.plan_version || 1) + ' 版');
    shortcuts.append(iconLabel(element('h2'), 'file', '本次对话的方案'), link);
  }
  $('plans-home').href = sid ? '/plans?from=' + encodeURIComponent(sid) : '/plans';
  renderProfileSummary();
  renderControls();
  syncDevPanel();
  log.scrollTop = welcomeVisible ? 0 : forceScroll || nearBottom ? log.scrollHeight : oldTop;
  updateJumpControl();
}

function updateJumpControl() {
  const log = $('messages');
  $('to-latest').hidden = $('workspace').classList.contains('starting') ||
    log.scrollHeight - log.scrollTop - log.clientHeight < 100;
}

function terminalReply(run, message) {
  return run && ['completed', 'waiting'].includes(run.status) && run.result?.text === message.content;
}

function renderStreamReply(stream) {
  if (selectedRun()?.id !== stream.id || selectedRun()?.plan_stage || current?.input_saved) return;
  const log = $('messages');
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  let row = $('stream-reply');
  if (!stream.reply) {
    row?.remove();
    return;
  }
  if (!row) {
    row = element('article', null, 'message assistant');
    row.id = 'stream-reply';
    row.setAttribute('aria-live', 'off');
    row.append(element('div', '志愿研究助手', 'message-label'));
    row.append(element('div', null, 'message-text'));
    log.append(row);
  }
  renderAnswer(row.lastElementChild, stream.reply, true);
  if (atBottom) log.scrollTop = log.scrollHeight;
}

function messageNode(role, text, reveal = null) {
  const row = element('article', null, 'message ' + (role === 'user' ? 'user' : 'assistant'));
  const label = element('div', null, 'message-label');
  label.append(element('strong', role === 'user' ? '你' : '志愿研究助手'),
    iconLabel(button('', () => copy(text).catch(handleError)), 'copy', '复制'));
  row.append(label);
  const content = element('div', null, 'message-text');
  if (role === 'user') content.textContent = text;
  else if (reveal && !reveal.done && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    revealAnswer(content, text, reveal);
  } else renderAnswer(content, text || '');
  row.append(content);
  return row;
}

function revealAnswer(content, text, reveal) {
  const log = $('messages');
  const characters = [...text];
  const interval = Math.min(18, 3200 / characters.length);
  reveal.started ??= performance.now();
  content.setAttribute('aria-live', 'off');
  content.style.whiteSpace = 'pre-wrap';
  function tick(now) {
    if (!content.isConnected || replyRun !== reveal) return;
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    const count = Math.max(1, Math.floor((now - reveal.started) / interval));
    if (count < characters.length) {
      const partial = characters.slice(0, count).join('');
      if (partial.includes('|') && partial.includes('\n')) renderAnswer(content, partial, true);
      else content.textContent = partial;
      replyFrame = requestAnimationFrame(tick);
    } else {
      reveal.done = true;
      content.style.whiteSpace = '';
      content.removeAttribute('aria-live');
      renderAnswer(content, text);
    }
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
  replyFrame = requestAnimationFrame(tick);
}

function safeLink(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' && !parsed.username && !parsed.password ? parsed.href : null;
  } catch { return null; }
}

function appendInline(node, text) {
  for (const part of text.split(/(\*\*[^*]+\*\*|`[^`\n]+`|\[[^\]]+\]\(https:\/\/[^\s)]+\))/g)) {
    const link = /^\[([^\]]+)\]\((.+)\)$/.exec(part);
    const href = link && safeLink(link[2]);
    if (href) {
      const anchor = element('a', link[1]);
      anchor.href = href;
      anchor.target = '_blank';
      anchor.rel = 'noopener noreferrer';
      node.append(anchor);
    } else if (part.startsWith('**') && part.endsWith('**')) node.append(element('strong', part.slice(2, -2)));
    else if (/^`[^`\n]+`$/.test(part)) node.append(element('code', part.slice(1, -1)));
    else node.append(document.createTextNode(part));
  }
}

function splitTableRow(line) {
  if (!line?.includes('|')) return null;
  const cells = [];
  let cell = '';
  for (let index = 0; index < line.length; index++) {
    const char = line[index];
    if (char === '\\' && ['\\', '|'].includes(line[index + 1])) cell += line[++index];
    else if (char === '|') {
      cells.push(cell.trim());
      cell = '';
    } else cell += char;
  }
  if (!cells.length) return null;
  cells.push(cell.trim());
  if (!cells[0]) cells.shift();
  if (!cells.at(-1)) cells.pop();
  return cells.length ? cells : null;
}

function answerFragment(text, streaming = false) {
  const fragment = document.createDocumentFragment();
  const lines = text.split(/\r?\n/);
  let fence = '';
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1];
    if (fence || marker) {
      fragment.append(element('div', line, 'answer-line'));
      if (!fence) fence = marker;
      else if (marker?.startsWith(fence) && line.trim() === marker) fence = '';
      continue;
    }

    const headings = splitTableRow(line);
    const rule = headings && (!streaming || index + 2 < lines.length) && splitTableRow(lines[index + 1]);
    if (rule && rule.length === headings.length && rule.every(cell => /^:?-+:?$/.test(cell))) {
      const alignments = rule.map(cell => cell.endsWith(':') ? (cell.startsWith(':') ? 'center' : 'right') : 'left');
      const rows = [];
      index++; // Skip the table delimiter row.
      while (index + 1 < lines.length) {
        const cells = splitTableRow(lines[index + 1]);
        if (!cells || cells.length > headings.length) break;
        rows.push(headings.map((_, column) => cells[column] ?? ''));
        index++;
      }
      const table = makeTable(headings, rows, null, (cell, value, column) => {
        cell.style.textAlign = alignments[column];
        appendInline(cell, value);
      });
      table.setAttribute('tabindex', '0');
      table.setAttribute('role', 'region');
      table.setAttribute('aria-label', '回复表格，可横向滚动');
      fragment.append(table);
      continue;
    }
    const heading = /^(#{1,4}) (.+)$/.exec(line);
    const row = element(heading ? 'h3' : 'div', null, heading ? '' : 'answer-line');
    appendInline(row, (heading ? heading[2] : line).replace(/^\s*[-*] /, '• '));
    fragment.append(row);
  }
  return fragment;
}

function renderAnswer(container, text, streaming = false) {
  container.replaceChildren(answerFragment(text, streaming));
}

function renderConfirmations(state) {
  const container = $('confirmations');
  container.replaceChildren();
  const entries = Object.entries(state?.pending || {}).filter(([, item]) => item.profile_version === state.profile_version
    && (!('base_plan_id' in item) || item.base_plan_id === (state.plans?.at(-1) || null)));
  container.hidden = !entries.length || !!selectedSession()?.archived;
  for (const [id, item] of entries) {
    const original = item.kind === 'hard' ? `记录${FIELDS[item.field] || item.field}：${item.value}` : item.text;
    const description = item.kind === 'plan' ? original.replace(/志愿(?:研究|测试)?草案|(?:研究|测试)草案|志愿表/g, '志愿方案') : original;
    const card = element('div', null, 'confirmation');
    const body = element('p', description);
    body.tabIndex = 0;
    const actions = element('div', null, 'actions');
    const retry = item.retry_after_provider_error;
    actions.append(button(retry ? '按原范围重试' : '确认并继续', () => send(item.edit ? '确认修改第 ' + (state.artifacts[item.base_plan_id]?.plan_version || 1) + ' 版志愿方案' : '确认：' + original, [id]).catch(handleError), 'primary'),
      button('略过', () => dismissConfirmation(id).catch(handleError)));
    const title = retry ? '志愿方案尚未生成，可重试原范围' : item.edit ? '修改预览' : item.kind === 'plan' ? '制表请求' : '待你确认';
    const heading = element('div', null, 'section-top');
    heading.append(element('strong', title));
    if (description.length > 70 || description.split('\n').length > 2) {
      const expand = button('展开全文', () => {
        $('confirmation-title').textContent = title;
        $('confirmation-text').textContent = description;
        $('confirmation-dialog').showModal();
        $('confirmation-dialog').scrollTop = 0;
      });
      expand.setAttribute('aria-haspopup', 'dialog');
      heading.append(expand);
    }
    card.append(heading, body, actions);
    container.append(card);
  }
}

async function dismissConfirmation(id) {
  await api(sessionPath(sid) + '/confirmations/' + encodeURIComponent(id), {method: 'DELETE'});
  await refreshSession();
}

function acknowledge(pending, submissionKey, draftKey, historyKey) {
  if (stored(submissionKey)?.request_id !== pending.request_id) return;
  localStorage.removeItem(submissionKey);
  if (!pending.content.confirmed_ids.length && (localStorage.getItem(draftKey) || '').trim() === pending.content.text) {
    localStorage.removeItem(draftKey);
    localStorage.removeItem(historyKey);
    if (account && draftKey === key('draft') && $('message').value.trim() === pending.content.text) $('message').value = '';
  }
}

async function send(raw, confirmedIds = []) {
  const text = raw.trim();
  const model = $('model-select').selectedOptions[0];
  if (!text || !model || model.disabled || submitting || activeRun || selectedSession()?.archived || (sid && !current)) return;
  const epoch = authEpoch;
  submitting = true;
  notify();
  renderControls();
  try {
    if (!sid) {
      const version = selection;
      const emptyDraft = key('draft');
      const emptyHistory = key('history_candidate');
      const creationKey = key('create', null);
      const request_id = localStorage.getItem(creationKey) || requestId();
      localStorage.setItem(creationKey, request_id);
      const data = await api('/sessions', {method: 'POST', body: {request_id}});
      if (!currentSelection(epoch, version)) return;
      const textInDraft = localStorage.getItem(emptyDraft);
      if (textInDraft) {
        localStorage.setItem(key('draft', data.id), textInDraft);
        localStorage.removeItem(emptyDraft);
      }
      const selectedHistory = localStorage.getItem(emptyHistory);
      if (selectedHistory) {
        localStorage.setItem(key('history_candidate', data.id), selectedHistory);
        localStorage.removeItem(emptyHistory);
      }
      if (!sessions.some(session => session.id === data.id)) {
        sessions.unshift({id: data.id, title: '', archived: false, running: false});
      }
      const selected = selectSession(data.id);
      localStorage.removeItem(creationKey);
      await selected;
      if (sid !== data.id || !currentSelection(epoch, version + 1)) return;
    }
    const target = sid;
    const submissionKey = key('submission', target);
    const draftKey = key('draft', target);
    const historyKey = key('history_candidate', target);
    const content = {text, confirmed_ids: confirmedIds};
    const history = stored(historyKey);
    if (!confirmedIds.length && history?.prompt && text.includes(history.prompt)) {
      content.history_candidate_id = history.id;
      if (history.plan && text === history.prompt) content.history_plan = true;
    }
    const saved = stored(submissionKey);
    const {model_provider: savedModel, ...savedContent} = saved?.content || {};
    const sameRequest = JSON.stringify(savedContent) === JSON.stringify(content) && (!savedModel || savedModel === model.value);
    const pending = sameRequest ? saved : {request_id: requestId(), content: {...content, model_provider: model.value}};
    localStorage.setItem(submissionKey, JSON.stringify(pending));
    const run = await api(sessionPath(target) + '/messages', {method: 'POST', body: {...pending.content, request_id: pending.request_id}});
    acknowledge(pending, submissionKey, draftKey, historyKey);
    if (target === sid && replyRun?.id !== run.id) replyRun = {id: run.id};
    if (!TERMINAL.has(run.status)) setActive(run);
    await Promise.all([loadSessions(), refreshSession()]);
  } catch (error) {
    if (error.status === 409 || error.status === 422) await Promise.allSettled([loadSessions(), refreshSession()]);
    throw error;
  } finally {
    if (epoch === authEpoch) {
      submitting = false;
      renderControls();
    }
  }
}

const finishedRuns = new Set();

function setActive(run) {
  if (run && finishedRuns.has(run.id)) return;
  if (!run) {
    if (activeRun) finishedRuns.add(activeRun.id);
    activeRun = null;
    watcher?.controller.abort();
    watcher = null;
    renderRunActivity();
    renderControls();
    return;
  }
  const changed = activeRun?.id !== run.id;
  if (changed && run.session_id === sid && replyRun?.id !== run.id) replyRun = {id: run.id};
  if (changed || run.updated_at >= activeRun.updated_at) {
    activeRun = activeRun?.id === run.id && activeRun.cancel_requested ? {...run, cancel_requested: true} : run;
  }
  if (watcher?.id !== run.id) {
    watcher?.controller.abort();
    watcher = {id: run.id, controller: new AbortController(), cursor: 0, connected: true, epoch: authEpoch, reply: ''};
    watch(watcher).catch(handleError);
  }
  if (changed) renderConversation();
  else renderRunActivity();
  renderControls();
}

function renderRunActivity() {
  const run = selectedRun();
  const stream = watcher?.id === run?.id ? watcher : null;
  let line = $('run-activity');
  const label = !run ? '' : run.cancel_requested ? '正在停止…' : stream?.connected === false ? '正在重新连接…' :
    run.plan_stage ? stream?.planActivity || (run.plan_stage === 'generation' ? '正在核对候选和报考条件…' : '正在整理制表范围…') :
    stream?.reply ? '' : run.status === 'queued' ? '已提交，等待执行…' : '思考中…';
  if (!label) {
    line?.remove();
    return;
  }
  const log = $('messages');
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  if (!line) {
    line = element('div', null, 'message run-activity');
    line.id = 'run-activity';
    line.setAttribute('role', 'status');
    log.insertBefore(line, $('stream-reply'));
  }
  if (line.textContent !== label) line.textContent = label;
  if (nearBottom) log.scrollTop = log.scrollHeight;
}

function resetDevTrace() {
  clearTimeout(devPanel.timer);
  devPanel.generation++;
  devPanel.runId = null;
  devPanel.rows.clear();
  for (const id of ['dev-summary', 'dev-subtasks', 'dev-timeline']) $(id).replaceChildren();
  $('dev-summary').hidden = $('dev-subtasks').hidden = true;
  feedback('dev-status');
}

function syncDevPanel() {
  if (!account || $('dev-panel').hidden || !$('dev-panel').open) return;
  const active = selectedRun();
  const runs = (current?.runs || []).filter(run => run.id !== active?.id);
  if (active) runs.unshift(active);
  const run = runs.find(item => item.id === devPanel.selected) || runs[0];
  const menu = $('dev-run');
  const options = runs.map(item => new Option(new Date(item.created_at * 1000).toLocaleString('zh-CN') +
    ' · ' + statusOf(item), item.id));
  if (options.length !== menu.options.length || options.some((item, index) =>
    item.value !== menu.options[index].value || item.text !== menu.options[index].text)) menu.replaceChildren(...options);
  menu.disabled = !run;
  if (!run) {
    resetDevTrace();
    feedback('dev-status', '当前对话暂无任务。');
    return;
  }
  menu.value = run.id;
  if (devPanel.runId === run.id) return;
  resetDevTrace();
  devPanel.runId = run.id;
  feedback('dev-status', '正在读取调试记录…');
  refreshDevTrace(run.id, devPanel.generation);
}

const DEV_STATUS = {...STATUS, running: '进行中', pending: '待执行', failed: '失败', interrupted: '已中断'};
const devDuration = value => value == null ? '未提供' : `${(value / 1000).toFixed(2)} 秒`;

function renderDevStep(row) {
  const {step, heading, details, content} = row;
  details.dataset.status = step.status;
  heading.textContent = [ROLES[step.role] || step.role, step.name, DEV_STATUS[step.status] || step.status,
    step.duration_ms == null ? '' : devDuration(step.duration_ms)].filter(Boolean).join(' · ');
  if (!details.open) return;
  const lines = [new Date(step.started_at * 1000).toLocaleTimeString('zh-CN'), `第 ${step.attempt} 次执行`];
  if (step.subtask_id) lines.push(`子任务 ${step.subtask_id}`);
  if (step.truncated) lines.push('部分详情已截断');
  const summary = Object.entries(step.summary || {}).filter(([, value]) => value != null);
  if (summary.length) lines.push(JSON.stringify(Object.fromEntries(summary), null, 2));
  if (step.input != null) lines.push('输入\n' + JSON.stringify(step.input, null, 2));
  if (step.output != null) lines.push('结果\n' + JSON.stringify(step.output, null, 2));
  const text = lines.join('\n\n');
  if (content.textContent !== text) content.textContent = text;
}

function renderDevTrace(trace) {
  feedback('dev-status', trace.available ? (DEV_STATUS[trace.status] || trace.status) : '暂无调试记录或记录已过期。');
  $('dev-summary').hidden = !trace.available;
  if (!trace.available) {
    devPanel.rows.clear();
    $('dev-summary').replaceChildren();
    $('dev-subtasks').replaceChildren();
    $('dev-subtasks').hidden = true;
    $('dev-timeline').replaceChildren();
    return;
  }
  const fields = [
    ['供应商', trace.provider], ['请求模型', trace.requested_model], ['返回模型', trace.reported_models.join('、') || null],
    ['总耗时', devDuration(trace.duration_ms)], ['模型 / 工具调用', `${trace.model_calls} / ${trace.tool_calls}`],
    ['输入 Token', trace.tokens.prompt_tokens], ['输出 Token', trace.tokens.completion_tokens],
    ['合计 Token', trace.tokens.total_tokens],
  ];
  $('dev-summary').replaceChildren(...fields.flatMap(([label, value]) => [element('dt', label), element('dd', value ?? '未提供')]));
  $('dev-subtasks').hidden = !trace.subtasks.length;
  $('dev-subtasks').replaceChildren(...trace.subtasks.map(task => element('li',
    `${ROLES[task.role] || task.role} · ${DEV_STATUS[task.status] || task.status} · ${task.id}`)));
  for (const step of trace.steps) {
    const key = `${step.attempt}:${step.id}`;
    let row = devPanel.rows.get(key);
    if (!row) {
      const listItem = element('li');
      listItem.dataset.kind = step.kind;
      const details = element('details');
      const heading = element('summary');
      const content = element('pre');
      row = {step, details, heading, content};
      details.append(heading, content);
      details.addEventListener('toggle', () => renderDevStep(row));
      listItem.append(details);
      $('dev-timeline').append(listItem);
      devPanel.rows.set(key, row);
    }
    row.step = step;
    renderDevStep(row);
  }
}

async function refreshDevTrace(id, generation) {
  if (generation !== devPanel.generation || !$('dev-panel').open) return;
  let running = !TERMINAL.has((selectedRun()?.id === id ? selectedRun() : current?.runs.find(run => run.id === id))?.status);
  try {
    const trace = await api(`/runs/${encodeURIComponent(id)}/debug`);
    if (generation !== devPanel.generation || !$('dev-panel').open) return;
    renderDevTrace(trace);
    running = trace.available && !TERMINAL.has(trace.status);
  } catch (error) {
    if (generation !== devPanel.generation || !$('dev-panel').open) return;
    feedback('dev-status', error.status === 404 ? '开发者模式不可用。' : '暂时无法读取调试记录。');
    if (error.status === 404) {
      renderDevTrace({available: false});
      feedback('dev-status', '开发者模式不可用。');
      running = false;
    }
  }
  if (running) devPanel.timer = setTimeout(() => refreshDevTrace(id, generation), 1000);
}

async function loadDevCapability(epoch) {
  let enabled = false;
  try { enabled = (await api('/debug/capabilities')).enabled; } catch { /* Ordinary chat remains available. */ }
  if (epoch === authEpoch && account) $('dev-panel').hidden = !enabled;
}

function parseEvent(block) {
  let kind = '', id = 0;
  const payload = [];
  for (const line of block.split('\n')) {
    if (line.startsWith('event: ')) kind = line.slice(7);
    if (line.startsWith('id: ')) id = Number(line.slice(4));
    if (line.startsWith('data: ')) payload.push(line.slice(6));
  }
  return payload.length ? {kind, id, data: JSON.parse(payload.join('\n'))} : null;
}

async function readEvents(stream) {
  const token = localStorage.getItem(TOKEN);
  const response = await fetch(`/api/v2/agent/runs/${encodeURIComponent(stream.id)}/events?after=${stream.cursor}`, {
    headers: {Authorization: `Bearer ${token}`},
    signal: AbortSignal.any([stream.controller.signal, AbortSignal.timeout(45000)]), cache: 'no-store',
  });
  if (response.status === 401 && stream.epoch === authEpoch && !stream.controller.signal.aborted) {
    clearAccount(token);
    notify('登录已失效，请重新登录。');
    return false;
  }
  if (!response.ok || !response.body) throw new Error('进度连接中断');
  stream.connected = true;
  renderRunActivity();
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (watcher === stream) {
      const {value, done} = await reader.read();
      if (done) return false;
      buffer += decoder.decode(value, {stream: true});
      let cut;
      while ((cut = buffer.indexOf('\n\n')) !== -1 && watcher === stream) {
        const event = parseEvent(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 2);
        if (!event) continue;
        stream.cursor = event.id || stream.cursor;
        if (event.kind === 'result') return true;
        if (event.kind === 'queued' || event.kind === 'running') activeRun = {...activeRun, status: event.kind};
        if (['queued', 'running', 'reply_reset'].includes(event.kind)) {
          stream.reply = '';
          renderStreamReply(stream);
        }
        if (event.kind === 'progress' && activeRun?.plan_stage === 'generation') {
          if (event.data.name === 'prepare_portfolio' && event.data.ok) {
            stream.planActivity = '正在比较学校和专业，编排志愿顺序…';
          } else if (event.data.name === 'submit_plan' && stream.planActivity) {
            stream.planActivity = event.data.ok ? '校验通过，正在读取志愿方案…' : '正在根据审核意见调整志愿方案…';
          }
        }
        if (event.kind === 'progress' && ['submit_plan', 'submit_report'].includes(event.data.name) && event.data.ok
            && selectedRun()?.id === stream.id) await refreshSession();
        if (event.kind === 'reply_delta') {
          stream.reply += event.data.text;
          if (selectedRun()?.id === stream.id && replyRun?.id === stream.id) replyRun.done = true;
          renderStreamReply(stream);
        }
        if (event.kind === 'cancelling') activeRun = {...activeRun, cancel_requested: true};
        renderRunActivity();
        renderControls();
      }
    }
    return false;
  } finally {
    await reader.cancel().catch(() => {});
  }
}

async function watch(stream) {
  let delay = 800;
  while (watcher === stream) {
    let done = false;
    try {
      done = await readEvents(stream);
      delay = 800;
    } catch {
      if (watcher !== stream) return;
      stream.connected = false;
      renderRunActivity();
    }
    if (watcher !== stream) return;
    if (!done) {
      try {
        const run = await api('/runs/' + encodeURIComponent(stream.id));
        if (watcher !== stream) return;
        done = TERMINAL.has(run.status);
        if (!done) setActive(run);
      } catch (error) {
        if (watcher !== stream) return;
        stream.connected = false;
        renderRunActivity();
      }
    }
    if (done) {
      setActive(null);
      const results = await Promise.allSettled([loadSessions(), refreshSession(), loadKnowledge()]);
      if (stream.epoch === authEpoch && results.some(result => result.status === 'rejected')) {
        notify('研究已结束，部分内容暂未加载。请重新打开对话查看。');
      }
      return;
    }
    await new Promise(resolve => setTimeout(resolve, delay));
    delay = Math.min(delay * 2, 8000);
  }
}

async function cancelRun() {
  const run = selectedRun();
  if (!run || cancelling) return;
  const epoch = authEpoch;
  cancelling = true;
  renderControls();
  try {
    const result = await api('/runs/' + encodeURIComponent(run.id) + '/cancel', {method: 'POST'});
    if (activeRun?.id === run.id && TERMINAL.has(result.status)) {
      setActive(null);
      await Promise.all([loadSessions(), refreshSession(), loadKnowledge()]);
    } else if (!TERMINAL.has(result.status)) setActive(result);
  } finally {
    if (epoch === authEpoch) {
      cancelling = false;
      renderControls();
    }
  }
}

function makeTable(headings, rows, caption, renderCell) {
  const wrap = element('div', null, 'table-scroll');
  const table = element('table');
  if (caption) table.append(element('caption', caption, 'sr-only'));
  const header = table.createTHead().insertRow();
  for (const [column, value] of headings.entries()) {
    const cell = element('th', renderCell ? null : value);
    cell.scope = 'col';
    if (renderCell) renderCell(cell, value, column);
    header.append(cell);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const [column, value] of row.entries()) {
      const cell = line.insertCell();
      if (renderCell) renderCell(cell, value, column);
      else cell.textContent = value ?? '未提供';
    }
  }
  wrap.append(table);
  return wrap;
}

function historyTable(rows) {
  return makeTable(['年份', '最低位次', '最低分', '录取人数'],
    rows.map(row => [row.year, row.min_rank?.toLocaleString('zh-CN'), row.min_score, row.enrollment_count]), '历史录取记录');
}

function appendDraft(prompt) {
  const currentText = $('message').value.trimEnd();
  const draft = currentText.endsWith(prompt) ? currentText : [currentText, prompt].filter(Boolean).join('\n');
  if (draft.length > $('message').maxLength) {
    const dialog = document.querySelector('dialog[open]');
    if (dialog) {
      let feedback = dialog.querySelector('.draft-error');
      if (!feedback) {
        feedback = element('p', null, 'draft-error form-error');
        feedback.setAttribute('role', 'alert');
        dialog.querySelector('.dialog-body').append(feedback);
      }
      feedback.textContent = '草稿空间不足，请先精简输入框中的文字。';
      feedback.scrollIntoView({block: 'nearest'});
    } else notify('草稿空间不足，请先精简输入框中的文字。');
    return false;
  }
  setDraft(draft);
  return true;
}

async function copy(value) {
  if (navigator.clipboard) {
    await navigator.clipboard.writeText(value);
  } else {
    const selection = document.createElement('textarea');
    selection.value = value;
    selection.className = 'sr-only';
    (document.querySelector('dialog[open]') || document.body).append(selection);
    selection.select();
    const copied = document.execCommand('copy');
    selection.remove();
    if (!copied) throw new Error('无法复制，请手动选中内容。');
  }
  notify('已复制。');
}

function profileSummary(profile) {
  const basic = profile?.basic_info;
  if (!basic?.province) return '';
  return [basic.province, basic.subject_type, basic.target_year && `${basic.target_year} 年`,
    basic.province_rank && `省位次 ${basic.province_rank.toLocaleString('zh-CN')}`,
    basic.gaokao_score != null && `${basic.gaokao_score} 分`].filter(Boolean).join(' · ');
}

function renderProfileSummary() {
  const summary = profileSummary(knowledge.profile);
  const imported = current?.state.uses_account_profile === false;
  feedback('session-context', imported ? `本次对话使用表单中的考生条件 · ${profileSummary(current.state.profile)}` : '');
  const accountInfo = knowledge.profile?.basic_info;
  $('profile-summary').textContent = summary || '填写省份、科类和省位次，按你的条件对照往年录取。';
  $('edit-profile').textContent = summary ? '编辑' : '填写';
  $('profile-extra').replaceChildren();
  const subjects = accountInfo?.selected_subjects || [];
  if (subjects.length) {
    for (const subject of subjects) $('profile-extra').append(element('span', subject, 'subject-tag'));
  }
  const cities = knowledge.profile?.constraints?.preferred_cities || [];
  if (cities.length) $('profile-extra').append(iconLabel(element('p', '', 'subtle'), 'pin', cities.join('、')));
  const basic = (imported ? current.state.profile : knowledge.profile)?.basic_info;
  const scope = basic?.province ? coverage.filter(item => item.province === basic.province &&
    (!basic.subject_type || item.subject_type === basic.subject_type)) : coverage;
  const regions = [...new Set(scope.map(item => item.province))];
  const years = [...new Set(scope.flatMap(item => item.years))].sort((a, b) => a - b);
  const dates = years.length > 1 && years.at(-1) - years[0] === years.length - 1
    ? years[0] + '–' + years.at(-1) : years.join('、');
  feedback('coverage', years.length ? regions.join('、') + ' · ' + dates + ' 年' :
    basic?.province ? '录取库暂无该省份与科类的记录。' : '录取库暂无已导入的记录。');
  $('memory-summary').textContent = knowledge.memories.length ? `已记录 ${knowledge.memories.length} 条偏好，可更正或删除。` :
    '在对话中提到的兴趣和偏好，可在这里查看和修改。';
}

async function loadKnowledge() {
  const index = ++knowledgeRequest;
  const data = await api('/knowledge');
  if (index !== knowledgeRequest) return;
  knowledge = data;
  renderProfileSummary();
  if ($('memory-dialog').open) renderMemories();
}

async function loadCoverage() {
  const data = await api('/coverage');
  coverage = data.admissions;
  const regions = [...new Set(coverage.map(item => item.province))];
  $('province-list').replaceChildren(...regions.map(region => new Option(region, region)));
  const placeholder = new Option(regions.length ? '请选择省份' : '暂无录取数据', '');
  placeholder.disabled = true;
  $('history-form').elements.province.replaceChildren(placeholder, ...regions.map(region => new Option(region, region)));
  renderProfileSummary();
}

function defaultYear() {
  const fields = new Intl.DateTimeFormat('en', {timeZone: 'Asia/Shanghai', month: 'numeric', year: 'numeric'})
    .formatToParts(new Date());
  const month = Number(fields.find(field => field.type === 'month').value);
  const year = Number(fields.find(field => field.type === 'year').value);
  return year + (month >= 9 ? 1 : 0);
}

function missingPlanFields(basic = {}) {
  return [['province', '招生省份'], ['target_year', '目标年份'], ['subject_type', '科类'], ['province_rank', '省位次']]
    .filter(([key]) => !basic?.[key]).map(([, name]) => name);
}

function openProfile({planning = false} = {}) {
  const {basic_info: basic = {}, constraints = {}} = knowledge.profile;
  const fields = $('profile-form').elements;
  for (const name of ['province', 'subject_type', 'province_rank', 'gaokao_score']) fields[name].value = basic[name] ?? '';
  if (basic.subject_type_inferred) fields.subject_type.value = '';
  fields.target_year.value = basic.target_year ?? defaultYear();
  fields.annual_budget_max.value = constraints.annual_budget_max ?? '';
  fields.preferred_cities.value = (constraints.preferred_cities || []).join('、');
  fields.excluded_cities.value = (constraints.excluded_cities || []).join('、');
  fields.accept_sino_foreign.checked = !!constraints.accept_sino_foreign;
  for (const check of $('subjects').querySelectorAll('input')) {
    check.checked = (basic.selected_subjects || []).some(subject => subject.replace('思想政治', '政治') === check.value);
  }
  feedback('profile-error');
  $('profile-dialog').dataset.planning = String(planning);
  $('profile-help').textContent = planning ?
    '志愿表请求已放入草稿。制表需要省份、年份、科类和省位次，可以在这里补齐，也可以回到对话说明。' :
    current?.state.uses_account_profile === false ?
    '当前对话使用分步填报的条件。这里的修改只应用于使用账号条件的对话。' :
    '保存后，使用账号条件的对话会同步更新。省位次可以稍后补充。';
  $('profile-dialog').showModal();
  $('profile-dialog').scrollTop = 0;
}

async function saveProfile(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const fields = form.elements;
  const submit = form.querySelector('[type=submit]');
  if (submit.disabled) return;
  const subjects = [...$('subjects').querySelectorAll('input:checked')].map(input => input.value);
  const split = value => [...new Set(value.split(/[,，、；;]/).map(item => item.trim()).filter(Boolean))];
  const number = input => input.value === '' ? null : input.valueAsNumber;
  feedback('profile-error');
  submit.disabled = true;
  submit.textContent = '保存中…';
  try {
    await api('/knowledge/profile', {method: 'PUT', body: {
      basic_info: {province: fields.province.value, subject_type: fields.subject_type.value || null,
        target_year: number(fields.target_year), province_rank: number(fields.province_rank),
        gaokao_score: number(fields.gaokao_score), selected_subjects: subjects},
      constraints: {annual_budget_max: number(fields.annual_budget_max),
        preferred_cities: split(fields.preferred_cities.value), excluded_cities: split(fields.excluded_cities.value),
        accept_sino_foreign: fields.accept_sino_foreign.checked},
    }});
    $('profile-dialog').close();
    closePanel('inspector');
    const planning = $('profile-dialog').dataset.planning === 'true';
    await Promise.all([loadKnowledge(), refreshSession()]);
    if (planning) {
      const missing = missingPlanFields(knowledge.profile.basic_info);
      notify(missing.length ? '还需在对话中补充' + missing.join('、') + '。' : '考生条件已保存，核对草稿后即可发送。');
      $('message').focus();
    } else notify('考生条件已保存。');
  } catch (error) {
    if (error.name !== 'AbortError') {
      if ($('profile-dialog').open) feedback('profile-error', error.message);
      else handleError(error);
    }
  } finally {
    submit.disabled = false;
    submit.textContent = '保存条件';
  }
}

function renderMemories() {
  const container = $('memories');
  container.replaceChildren();
  if (!knowledge.memories.length) container.append(element('p', '暂无已记录的偏好。', 'empty'));
  for (const memory of knowledge.memories) {
    const name = FIELDS[memory.field] || memory.field;
    const card = element('form', null, 'memory-card');
    const field = element('label', name);
    const input = element('input');
    input.value = memory.value;
    input.required = true;
    input.maxLength = 300;
    field.append(input);
    const actions = element('div', null, 'actions');
    const save = element('button', '保存更正', 'secondary');
    save.type = 'submit';
    const error = element('p', '', 'form-error');
    error.setAttribute('role', 'alert');
    error.hidden = true;
    let updating = false;
    async function update(remove) {
      if (updating || activeRun) return;
      updating = true;
      save.disabled = discard.disabled = true;
      error.hidden = true;
      try {
        const options = remove ? {method: 'DELETE'} : {method: 'PATCH', body: {value: input.value}};
        await api('/knowledge/memories/' + encodeURIComponent(memory.id), options);
        await Promise.all([loadKnowledge(), refreshSession()]);
      } catch (exception) {
        if (exception.name !== 'AbortError') {
          error.textContent = exception.message;
          error.hidden = false;
        }
      } finally {
        updating = false;
        save.disabled = discard.disabled = !!activeRun;
      }
    }
    const discard = button('删除', () => update(true));
    card.addEventListener('submit', event => { event.preventDefault(); update(false); });
    actions.append(save, discard);
    card.append(field, error, actions);
    container.append(card);
  }
  renderControls();
}

function openSessionSettings(session) {
  const dialog = $('session-dialog');
  dialog.dataset.sessionId = session.id;
  $('session-title').value = session.title || '新对话';
  $('archive-session').textContent = session.archived ? '恢复对话' : '归档';
  for (const control of $('session-form').querySelectorAll('button')) control.disabled = false;
  $('archive-session').disabled = session.running || activeRun?.session_id === session.id;
  feedback('session-error');
  dialog.showModal();
}

async function editSession(id, body) {
  if (!id) return;
  const epoch = authEpoch;
  const dialog = $('session-dialog');
  const matchesDialog = () => dialog.open && dialog.dataset.sessionId === id;
  const fromDialog = matchesDialog();
  const controls = (fromDialog ? [...$('session-form').querySelectorAll('button')] : [$('restore-session')])
    .filter(control => !control.disabled);
  controls.forEach(control => control.disabled = true);
  try {
    await api(sessionPath(id), {method: 'PATCH', body});
    if (matchesDialog()) dialog.close();
    if (typeof body.archived === 'boolean' && sid === id) showingArchive = body.archived;
    await loadSessions();
    renderConversation();
    notify(body.archived === true ? '对话已归档。' : body.archived === false ? '对话已恢复。' : '标题已保存。');
  } catch (error) {
    if (epoch === authEpoch && matchesDialog()) feedback('session-error', error.message);
    else handleError(error);
  } finally {
    if (!fromDialog || matchesDialog()) controls.forEach(control => control.disabled = false);
  }
}

function historyProfile() {
  return current?.state.uses_account_profile === false ? current.state.profile?.basic_info || {} : knowledge.profile.basic_info || {};
}

function setHistorySubjects(preferred) {
  const {province, subject_type: subject} = $('history-form').elements;
  const available = coverage.filter(item => item.province === province.value).map(item => item.subject_type);
  const types = ['物理类', '历史类', '理科', '文科'].filter(type => available.includes(type));
  subject.replaceChildren(...types.map(type => new Option(type, type)));
  if (types.includes(preferred)) subject.value = preferred;
  subject.disabled = !types.length;
}

function clearHistoryResults() {
  historyRequest++;
  historyQuery = null;
  $('history-form').querySelector('[type=submit]').disabled = !coverage.length;
  $('history-status').textContent = '';
  $('history-results').replaceChildren();
  $('history-next').hidden = $('history-prev').hidden = true;
}

function resetHistory() {
  const form = $('history-form');
  form.reset();
  clearHistoryResults();
  if (!account) return;
  const basic = historyProfile();
  const fields = form.elements;
  const region = basic.province?.trim().replace(/省$/, '') || coverage[0]?.province;
  fields.province.value = coverage.some(item => item.province === region) ? region : '';
  setHistorySubjects(basic.subject_type);
  if (basic.province && fields.province.value && basic.subject_type === fields.subject_type.value) {
    fields.near_rank.value = basic.province_rank ?? '';
  }
  fields.target_year.value = basic.target_year ?? defaultYear();
  if (!fields.province.value) $('history-status').textContent = coverage.length
    ? '当前考生省份暂无录取记录，请选择其他招生省份。' : '录取库暂无已导入的记录。';
}

function openHistory() {
  const {province, subject_type, province_rank, target_year} = historyProfile();
  const context = JSON.stringify([sid, province, subject_type, province_rank, target_year, selectedSession()?.archived]);
  if (historyContext !== context) {
    historyContext = context;
    comparison.clear();
    renderComparison();
    resetHistory();
  }
  $('history-dialog').querySelector('.draft-error')?.remove();
  $('history-dialog').showModal();
  $('history-dialog').scrollTop = 0;
}

function renderComparison() {
  const items = [...comparison.values()];
  $('history-comparison').hidden = $('go-comparison').hidden = items.length === 0;
  $('go-comparison').textContent = '查看对照 ' + items.length + '/3';
  $('comparison-count').textContent = `对照候选（${items.length}/3）`;
  const years = [...new Set(items.flatMap(item => item.admission_history.map(row => row.year)))].sort((a, b) => b - a);
  const titles = items.map(item => `${item.university_name} · ${item.major_name}\n${item.province} · ${item.subject_type} · ${item.enrollment_type}`);
  const values = years.map(year => [year, ...items.map(item => {
    const row = item.admission_history.find(entry => entry.year === year);
    return row ? `位次 ${row.min_rank?.toLocaleString('zh-CN') ?? '未提供'} / 分数 ${row.min_score ?? '未提供'}` : '无该年记录';
  })]);
  const container = $('comparison-table');
  container.replaceChildren();
  if (items.length) {
    const wrap = makeTable(['年份', ...titles], values, '历史录取候选对照');
    const actions = wrap.querySelector('table').createTFoot().insertRow();
    actions.insertCell().textContent = '操作';
    for (const item of items) {
      const remove = button('移出', () => {
        comparison.delete(String(item.candidate_id));
        renderComparison();
        $(comparison.size ? 'comparison-count' : 'history-status').focus();
      });
      remove.setAttribute('aria-label', '从对照移除' + item.university_name + '的' + item.major_name);
      actions.insertCell().append(remove);
    }
    container.append(wrap);
  }
  for (const control of $('history-results').querySelectorAll('[data-candidate]')) {
    const checked = comparison.has(control.dataset.candidate);
    control.setAttribute('aria-pressed', String(checked));
    control.textContent = checked ? '移出对照' : '加入对照';
    control.disabled = !checked && items.length >= 3;
  }
}

async function searchHistory(params, offset = 0) {
  const index = ++historyRequest;
  const submit = $('history-form').querySelector('[type=submit]');
  const body = $('history-results');
  const query = new URLSearchParams(Object.entries({...params, offset: String(offset)}).filter(([, value]) => value !== ''));
  $('history-prev').hidden = $('history-next').hidden = true;
  submit.disabled = true;
  body.replaceChildren();
  $('history-status').textContent = '正在查询历史录取…';
  try {
    const result = await api('/history?' + query);
    if (index !== historyRequest) return;
    historyQuery = {params, offset, next: result.next_offset};
    const rankBasis = result.rank_year ? ` · 按 ${result.rank_year} 年记录与输入位次的差值排序` : '';
    $('history-status').textContent = !result.covered_years.length ? '录取库暂无该省份与科类的数据。' :
      params.near_rank && !result.rank_year ? '目标年份之前暂无可用于对照的位次记录。' :
      !result.total ? '未找到匹配记录，请调整关键词或清空对照省位次。' :
      `${result.province} · ${params.subject_type} · 共 ${result.total} 条候选 · 显示 ${offset + 1}–${offset + result.returned} · 覆盖 ${result.covered_years.join('、')} 年${rankBasis}`;
    for (const candidate of result.candidates) {
      const card = element('section', null, 'source-card');
      const name = `${candidate.university_name} · ${candidate.major_name}`;
      card.append(element('h3', name), element('p', [candidate.city, candidate.subject_type, candidate.enrollment_type].filter(Boolean).join(' · '), 'subtle'));
      const rank = candidate.admission_history.find(row => row.year === result.rank_year)?.min_rank;
      if (rank && params.near_rank) {
        const gap = rank - Number(params.near_rank);
        const comparison = gap === 0 ? '与该专业最低位次相同' :
          '比该专业最低位次' + (gap > 0 ? '靠前 ' : '靠后 ') + Math.abs(gap).toLocaleString('zh-CN') + ' 名';
        card.append(element('p', result.rank_year + ' 年 · 你的位次' + comparison, 'rank-comparison'));
      }
      card.append(historyTable(candidate.admission_history));
      function attachHistory(plan) {
        const label = `${candidate.university_name}的${candidate.major_name}（${candidate.subject_type}，${candidate.enrollment_type}）`;
        const prompt = plan ? `请为${label}生成一份带历史来源的志愿方案，生成前请我确认。` :
          `请研究${label}，帮我核对历史位次与目标年度的报考条件。`;
        if (!appendDraft(prompt)) return;
        localStorage.setItem(key('history_candidate'), JSON.stringify({id: candidate.candidate_id, prompt, plan}));
        renderControls();
        $('history-dialog').close();
        closePanel('sidebar');
        closePanel('inspector');
        $('message').focus();
      }
      const ask = button('放入对话', () => attachHistory(false), 'secondary');
      const plan = button('生成志愿方案', () => attachHistory(true), 'secondary');
      ask.disabled = plan.disabled = !!selectedSession()?.archived;
      const candidateKey = String(candidate.candidate_id);
      const compare = button('加入对照', () => {
        if (comparison.has(candidateKey)) comparison.delete(candidateKey);
        else if (comparison.size < 3) comparison.set(candidateKey, candidate);
        renderComparison();
        if (comparison.size) $('history-comparison').open = true;
      });
      compare.dataset.candidate = candidateKey;
      const actions = element('div', null, 'actions');
      actions.append(ask, plan, compare);
      card.append(actions);
      body.append(card);
    }
    renderComparison();
    $('history-prev').hidden = offset === 0;
    $('history-next').hidden = result.next_offset == null;
    if ($('history-dialog').open) {
      $('history-status').scrollIntoView({block: 'start'});
      $('history-status').focus({preventScroll: true});
    }
  } catch (error) {
    if (index === historyRequest && error.name !== 'AbortError') $('history-status').textContent = error.message;
  } finally {
    if (index === historyRequest) submit.disabled = false;
  }
}

function closePanel(id) {
  $(id).classList.remove('mobile-open');
  $(id === 'sidebar' ? 'toggle-sessions' : 'toggle-details').setAttribute('aria-expanded', 'false');
  if (id === 'inspector' && $('toggle-details').getClientRects().length) $('dev-panel').open = false;
  const visible = !!document.querySelector('.mobile-open');
  $('panel-shade').hidden = !visible;
  document.querySelector('.conversation').inert = visible;
}

function togglePanel(id, control) {
  if ($(id).classList.contains('mobile-open')) return closePanel(id);
  $(id).classList.add('mobile-open');
  $(control).setAttribute('aria-expanded', 'true');
  closePanel(id === 'sidebar' ? 'inspector' : 'sidebar');
  $(id).querySelector('button:not(:disabled)')?.focus();
}

async function start() {
  const token = localStorage.getItem(TOKEN);
  if (!token) {
    clearAccount();
    return;
  }
  const epoch = ++authEpoch;
  $('loading').hidden = false;
  $('workspace').hidden = $('conversation-head').hidden = $('auth').hidden = true;
  $('retry-start').hidden = true;
  $('loading-text').textContent = '正在连接服务…';
  try {
    const me = await request('/api/v1/auth/me');
    account = me.data.user;
    signedInToken = token;
    localStorage.setItem(USER, JSON.stringify(account));
    if (formLogin) return location.replace('/form?start=1');
    $('account-name').dataset.initial = account.username[0].toUpperCase();
    $('account-name').title = account.username;
    if (location.pathname === '/plans') {
      await openPlanLibrary();
      if (epoch !== authEpoch) return;
      $('loading').hidden = true;
      $('plan-page').hidden = $('logout').hidden = $('account-name').hidden = false;
      $('account-name').textContent = account.username;
      return;
    }
    loadDevCapability(epoch);
    finishedRuns.clear();
    $('account-name').textContent = account.username;
    const query = new URL(location.href).searchParams;
    await Promise.all([loadSessions(), loadKnowledge(), loadCoverage(), loadModels(epoch)]);
    let requested = query.get('session');
    const profile = query.get('profile');
    if (profile && !requested) {
      const importKey = key('import', profile);
      const request_id = localStorage.getItem(importKey) || requestId();
      localStorage.setItem(importKey, request_id);
      try {
        const result = await api('/sessions', {method: 'POST', body: {profile_uuid: profile, request_id}});
        requested = result.id;
        changeUrl(requested, true, true);
        localStorage.removeItem(importKey);
        await loadSessions();
      } catch (error) {
        if (error.status !== 404) throw error;
        changeUrl(null, true, true);
        localStorage.removeItem(importKey);
        notify('当前账号无法打开这份填报信息。');
      }
    }
    const saved = localStorage.getItem(key('session', null));
    const exists = id => sessions.some(item => item.id === id);
    if (requested && !exists(requested)) notify('当前账号无法打开该对话。');
    const preferred = exists(requested) ? requested : exists(saved) ? saved :
      saved === '' ? null : activeRun?.session_id || sessions.find(item => !item.archived)?.id || null;
    await selectSession(preferred, {replace: true});
    if (epoch !== authEpoch) return;
    $('loading').hidden = true;
    $('workspace').hidden = $('conversation-head').hidden = $('plans-home').hidden = $('logout').hidden = $('account-name').hidden = false;
    if (requested && requested === preferred && $('message').value && query.get('draft') === '1') {
      const url = new URL(location.href);
      url.searchParams.delete('draft');
      history.replaceState(null, '', url);
      $('message').focus();
      $('message').setSelectionRange($('message').value.length, $('message').value.length);
      notify('已放入草稿，核对后再发送。');
    }
    requestAnimationFrame(() => {
      if (!current || $('workspace').hidden) return;
      $('messages').scrollTop = $('messages').scrollHeight;
      updateJumpControl();
    });
  } catch (error) {
    if (epoch !== authEpoch) {
      if (error.message === '登录已失效，请重新登录。') notify(error.message);
      return;
    }
    $('loading-text').textContent = error.message;
    $('retry-start').hidden = false;
  }
}

for (const control of document.querySelectorAll('[data-icon]')) control.prepend(icon(control.dataset.icon));
for (const control of document.querySelectorAll('[data-password]')) {
  control.addEventListener('click', () => passwordVisibility(control, $(control.dataset.password).type === 'password'));
}
for (const [symbol, label, description, prompt] of [
  ['compass', '探索专业方向', '从兴趣和擅长的科目入手', '我还没有明确的专业方向，可以从我的兴趣开始问我吗？'],
  ['compare', '比较两个专业', '了解课程和就业差异', '计算机和电子信息在课程、就业方向和适合的人群上有什么区别？'],
  ['file', '生成志愿表', '按位次和偏好选择院校', '请根据我的考生条件和偏好生成一份志愿表，并列出还需要核实的资格和招生计划。'],
]) {
  const control = button('', () => {
    if (!appendDraft(prompt)) return;
    if (symbol === 'file' && !activeRun && current?.state.uses_account_profile !== false &&
        missingPlanFields(knowledge.profile.basic_info).length) {
      openProfile({planning: true});
    } else $('message').focus();
  }, 'suggestion');
  control.append(icon(symbol), element('strong', label), element('span', description), icon('out'));
  $('start-tools').append(control);
}
if (!/Mac|iPad|iPhone/.test(navigator.platform)) document.querySelector('.session-search kbd').textContent = 'Ctrl K';
if (formLogin) {
  const link = document.querySelector('.header-legacy');
  link.href = '/';
  link.removeAttribute('aria-label');
  iconLabel(link, 'back', '返回研究室');
}
for (const name of SUBJECTS) {
  const label = element('label', null, 'check');
  const check = element('input');
  check.type = 'checkbox';
  check.value = name;
  label.append(check, document.createTextNode(name));
  $('subjects').append(label);
}

document.querySelectorAll('[data-close]').forEach(control => {
  control.classList.add('icon-button');
  control.setAttribute('aria-label', '关闭');
  control.replaceChildren(icon('close'));
  control.addEventListener('click', () => control.closest('dialog').close());
});
$('auth-form').addEventListener('input', () => {
  checkCredentials();
  feedback('auth-error');
});
$('auth-form').addEventListener('submit', authenticate);
$('auth-switch').addEventListener('click', () => {
  setAuthMode(authMode === 'login' ? 'register' : 'login');
  $('username').focus();
});
$('dev-panel').addEventListener('toggle', () => {
  if ($('dev-panel').open) syncDevPanel();
  else resetDevTrace();
});
$('dev-run').addEventListener('change', () => {
  devPanel.selected = $('dev-run').value;
  syncDevPanel();
});
$('logout').addEventListener('click', () => {
  clearAccount(localStorage.getItem(TOKEN), true);
  notify('已退出登录。');
  $('username').focus();
});
$('retry-start').addEventListener('click', start);
$('new-session').addEventListener('click', () => {
  showingArchive = false;
  selectSession(null, {focus: true}).catch(handleError);
});
$('show-archive').addEventListener('click', () => { showingArchive = !showingArchive; renderSessions(); });
$('session-search').addEventListener('input', renderSessions);
$('session-form').addEventListener('submit', event => {
  event.preventDefault();
  editSession($('session-dialog').dataset.sessionId, {title: $('session-title').value});
});
$('copy-link').addEventListener('click', () => {
  const url = new URL(location.href);
  url.searchParams.set('session', $('session-dialog').dataset.sessionId);
  copy(url.href).catch(error => feedback('session-error', error.message));
});
$('archive-session').addEventListener('click', () => {
  const session = sessions.find(item => item.id === $('session-dialog').dataset.sessionId);
  if (session) editSession(session.id, {archived: !session.archived});
});
$('restore-session').addEventListener('click', () => editSession(sid, {archived: false}));
$('toggle-sessions').addEventListener('click', () => togglePanel('sidebar', 'toggle-sessions'));
$('toggle-details').addEventListener('click', () => togglePanel('inspector', 'toggle-details'));
function dismissPanel() {
  const open = document.querySelector('.mobile-open');
  if (!open) return;
  closePanel(open.id);
  $(open.id === 'sidebar' ? 'toggle-sessions' : 'toggle-details').focus();
}
$('panel-shade').addEventListener('click', dismissPanel);
matchMedia('(max-width: 820px)').addEventListener('change', () => {
  closePanel('sidebar');
  closePanel('inspector');
});
document.addEventListener('keydown', event => {
  if ($('workspace').hidden || document.querySelector('dialog[open]')) return;
  if (event.key === 'Escape') dismissPanel();
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault();
    if (matchMedia('(max-width: 820px)').matches && !$('sidebar').classList.contains('mobile-open')) {
      togglePanel('sidebar', 'toggle-sessions');
    }
    $('session-search').focus();
    $('session-search').select();
  }
});
$('to-latest').addEventListener('click', () => {
  $('messages').scrollTop = $('messages').scrollHeight;
  $('message').focus({preventScroll: true});
});
$('messages').addEventListener('scroll', updateJumpControl, {passive: true});
new ResizeObserver(updateJumpControl).observe($('messages'));
$('go-to-run').addEventListener('click', () => selectSession(activeRun?.session_id || null).catch(handleError));
$('message').addEventListener('input', () => setDraft($('message').value));
$('model-select').addEventListener('change', event => {
  localStorage.setItem(key('model', null), event.target.value);
  renderControls();
});
$('message').addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  if (matchMedia('(pointer: coarse)').matches && !event.ctrlKey && !event.metaKey) return;
  event.preventDefault();
  if (!$('send').disabled) $('message-form').requestSubmit();
});
$('message-form').addEventListener('submit', event => {
  event.preventDefault();
  send($('message').value).catch(handleError);
});
$('cancel').addEventListener('click', () => cancelRun().catch(handleError));
$('edit-profile').addEventListener('click', openProfile);
$('profile-form').addEventListener('submit', saveProfile);
$('open-memory').addEventListener('click', () => { renderMemories(); $('memory-dialog').showModal(); });
$('export-artifact').addEventListener('click', exportArtifact);
$('adjust-form').addEventListener('submit', draftAdjustment);
for (const id of ['history-open', 'mobile-history', 'side-history']) $(id).addEventListener('click', openHistory);
$('history-reset').addEventListener('click', resetHistory);
$('history-form').addEventListener('submit', event => {
  event.preventDefault();
  searchHistory(Object.fromEntries(new FormData(event.currentTarget)));
});
for (const name of ['province', 'subject_type']) {
  $('history-form').elements[name].addEventListener('change', () => {
    const fields = $('history-form').elements;
    if (name === 'province') setHistorySubjects(fields.subject_type.value);
    fields.near_rank.value = '';
    clearHistoryResults();
  });
}
$('history-prev').addEventListener('click', () => searchHistory(historyQuery.params, Math.max(0, historyQuery.offset - 10)));
$('history-next').addEventListener('click', () => searchHistory(historyQuery.params, historyQuery.next));
$('go-comparison').addEventListener('click', () => {
  $('history-comparison').open = true;
  $('history-comparison').scrollIntoView({block: 'start'});
  $('comparison-count').focus({preventScroll: true});
});
$('clear-comparison').addEventListener('click', () => {
  comparison.clear();
  renderComparison();
  $('history-status').focus();
});
window.addEventListener('popstate', () => {
  if (!account || location.pathname === '/plans') return;
  const id = new URL(location.href).searchParams.get('session');
  selectSession(sessions.some(session => session.id === id) ? id : null, {writeUrl: false}).catch(handleError);
});
function syncAccount() {
  if (localStorage.getItem(TOKEN) === signedInToken) return;
  clearAccount(undefined, !!signedInToken);
  start();
}
window.addEventListener('storage', event => {
  if (event.key === TOKEN || event.key === null) syncAccount();
});
window.addEventListener('pageshow', event => {
  if (!event.persisted) return;
  if (account && location.pathname === '/plans' && localStorage.getItem(TOKEN) === signedInToken) {
    // A newly saved version may have made this one read-only while we were away.
    location.reload();
  } else syncAccount();
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && account && !$('workspace').hidden) {
    Promise.all([loadSessions(), refreshSession()]).catch(handleError);
  }
});

start();

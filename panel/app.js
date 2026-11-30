'use strict';
let csrf = '', authenticated = false, launchBusy = false, authVersion = 0;
let shutdownBusy = false;
let loginBusy = false, statusTask = null;
let statusBusy = false, statusQueued = false, logsBusy = false, logsQueued = false;
let selectedLog = null, logVersion = 0;
const cards = new Map();
const observedShutdowns = new Set(), shownSafetyWarnings = new Set();
const shownShutdownCompletions = new Set();
let shutdownToastTimer = null;
function clearShutdownToast() {
  clearTimeout(shutdownToastTimer); shutdownToastTimer = null;
  $('shutdown-toast').hidden = true; $('shutdown-toast').textContent = '';
}
function showShutdownToast(name) {
  clearShutdownToast();
  $('shutdown-toast').textContent = name + '：服务器已保存并关闭';
  $('shutdown-toast').hidden = false;
  shutdownToastTimer = setTimeout(clearShutdownToast, 3000);
}
const $ = id => document.getElementById(id);
function showSafetyPolicy() {
  $('safety-title').textContent = '服务器安全策略中心';
  $('safety-content').textContent = '服务器正在使用，请等待玩家全部退出后关闭。';
  const dialog = $('safety-policy');
  if (!dialog.open) dialog.showModal();
}
let messageTimer = null;
function message(text, duration = 0) {
  clearTimeout(messageTimer);
  messageTimer = null;
  $('message').textContent = text;
  if (text && duration > 0) {
    messageTimer = setTimeout(() => {
      $('message').textContent = '';
      messageTimer = null;
    }, duration);
  }
}
function timeLabel(value = Date.now()) {
  const date = new Date(value), pad = part => String(part).padStart(2, '0');
  return pad(date.getDate()) + '/' + pad(date.getMonth() + 1) + '/' + date.getFullYear() + ' ' +
    pad(date.getHours()) + ':' + pad(date.getMinutes()) + ':' + pad(date.getSeconds());
}
function sizeLabel(bytes) {
  return bytes >= 1073741824 ? (bytes / 1073741824).toFixed(2) + ' GB' : (bytes / 1048576).toFixed(1) + ' MB';
}

async function request(path, body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  const options = {cache: 'no-store', credentials: 'same-origin', signal: controller.signal};
  if (body !== undefined) Object.assign(options, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify(body)});
  try {
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) { const error = new Error(data.error || '请求失败'); error.status = response.status; error.code = data.code; throw error; }
    return data;
  } catch (error) {
    if (controller.signal.aborted) { const failure = new Error('连接超时，请检查 Tailscale 连接。'); failure.timeout = true; throw failure; }
    throw error;
  } finally { clearTimeout(timeout); }
}

function loggedIn(active) {
  authenticated = active;
  $('login').hidden = active; $('servers').hidden = !active; $('logout').hidden = !active;
  if (!active) {
    if (window.PageLoading) window.PageLoading.dismiss();
    csrf = ''; authVersion++; selectedLog = null; logVersion++;
    $('log-viewer').hidden = true; $('log-text').textContent = ''; $('log-info').textContent = '';
    $('cards').replaceChildren(); cards.clear(); $('status-updated').textContent = '';
    observedShutdowns.clear();
    shownShutdownCompletions.clear(); clearShutdownToast();
    if ($('safety-policy').open) $('safety-policy').close();
  }
  if (window.ImportPanel) {
    window.ImportPanel.setCsrf(csrf);
    window.ImportPanel.setAuthenticated(active);
  }
}

function updateButtons() {
  for (const entry of cards.values()) {
    const plan = entry.server.shutdown;
    const pending = plan && ['scheduled', 'stopping'].includes(plan.status);
    entry.start.disabled = launchBusy || shutdownBusy || pending || !entry.server.can_start;
    entry.stop.hidden = !(entry.server.state === 'running' || entry.server.can_stop || pending);
    entry.stop.textContent = plan && plan.status === 'scheduled' ? '取消关服' : plan && plan.status === 'stopping' ? '正在关服…' : '关服';
    entry.stop.disabled = launchBusy || shutdownBusy || (plan && plan.status === 'stopping') || !(plan && plan.status === 'scheduled') && !entry.server.can_stop;
  }
  refreshShutdownCountdown();
}

function refreshShutdownCountdown() {
  if (!authenticated) return;
  for (const entry of cards.values()) {
    const plan = entry.server.shutdown;
    if (plan && plan.status === 'scheduled') {
      const seconds = Math.max(0, Math.ceil(plan.deadline - Date.now() / 1000));
      const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
      entry.shutdownInfo.textContent = seconds ? minutes + ':' + String(seconds % 60).padStart(2, '0') + ' 后保存并关服' : '倒计时结束，正在保存并关服';
    } else {
      entry.shutdownInfo.textContent = plan && plan.status !== 'completed' ? plan.message : '';
    }
    entry.shutdownInfo.hidden = !plan || plan.status === 'completed';
  }
}

function renderServers(servers) {
  const present = new Set();
  for (const server of servers) {
    present.add(server.id);
    let entry = cards.get(server.id);
    if (!entry) {
      const card = document.createElement('article'), title = document.createElement('h2'), status = document.createElement('p'), port = document.createElement('p');
      const actions = document.createElement('div'), start = document.createElement('button'), logs = document.createElement('button'), download = document.createElement('a');
      const stop = document.createElement('button'), shutdownInfo = document.createElement('p');
      status.className = 'state'; port.className = 'port'; actions.className = 'card-actions'; logs.className = 'secondary';
      logs.textContent = '查看日志'; start.type = logs.type = 'button';
      download.className = 'client-download';
      stop.type = 'button'; stop.className = 'shutdown-button'; shutdownInfo.className = 'shutdown-info';
      entry = {card, title, status, port, start, logs, download, stop, shutdownInfo, server}; cards.set(server.id, entry);
      start.onclick = () => startServer(server.id);
      logs.onclick = () => selectLogs(server.id);
      stop.onclick = () => shutdownServer(server.id);
      actions.append(start, logs, stop, download); card.append(title, status, port, shutdownInfo, actions); $('cards').append(card);
    }
    entry.server = server;
    const plan = server.shutdown, planKey = plan ? server.id + ':' + plan.deadline : '';
    if (plan && ['scheduled','stopping'].includes(plan.status)) observedShutdowns.add(planKey);
    if (plan && plan.status === 'completed' && observedShutdowns.has(planKey) && !shownShutdownCompletions.has(planKey)) {
      shownShutdownCompletions.add(planKey); showShutdownToast(server.name);
    }
    if (plan && plan.status === 'cancelled' && plan.code === 'players_online' && observedShutdowns.has(planKey) && !shownSafetyWarnings.has(planKey)) {
      shownSafetyWarnings.add(planKey);
      showSafetyPolicy();
    }
    entry.title.textContent = server.name; entry.status.textContent = server.label;
    entry.status.className = 'state ' + server.state; entry.port.textContent = '游戏端口 ' + server.port + ' · RCON ' + (server.rcon_port || server.port + 20);
    entry.start.textContent = server.can_start ? '启动服务器' : server.label;
    renderDownload(entry.download, server.client, server.id, false);
  }
  for (const [id, entry] of cards) {
    if (!present.has(id)) { entry.card.remove(); cards.delete(id); }
  }
  updateButtons();
}

function renderDownload(element, metadata, id) {
  const prefix = '/api/downloads/';
  if (/^[a-z0-9-]{1,40}$/.test(id || '') && metadata && metadata.download_url === prefix + id &&
      Number.isFinite(metadata.size) && metadata.size > 0) {
    element.href = metadata.download_url; element.download = '';
    element.textContent = '下载客户端 · CurseForge · ' + sizeLabel(metadata.size);
    element.title = String(metadata.name || '') + (metadata.version ? ' ' + String(metadata.version) : '');
    element.removeAttribute('aria-disabled');
  } else {
    element.removeAttribute('href'); element.removeAttribute('download');
    element.setAttribute('aria-disabled', 'true');
    element.textContent = '客户端暂不可用'; element.title = '';
  }
}

async function refreshStatus(force = false) {
  if (!authenticated) return false;
  if (statusBusy) { if (force) statusQueued = true; return statusTask; }
  statusBusy = true; $('refresh-status').disabled = true;
  const version = authVersion;
  statusTask = (async () => {
  try {
    const data = await request('/api/status');
    if (version !== authVersion) return false;
    csrf = data.csrf; loggedIn(true); renderServers(data.servers);
    $('status-updated').textContent = '状态更新于 ' + timeLabel();
    return true;
  } catch (error) {
    if (version !== authVersion) return false;
    if (error.status === 401) loggedIn(false);
    else $('status-updated').textContent = '状态刷新失败，将自动重试。' + (error.timeout ? ' 请求已超时。' : '');
    return false;
  } finally {
    statusBusy = false; $('refresh-status').disabled = false;
    if (statusQueued) { statusQueued = false; void refreshStatus(); }
  }
  })();
  return statusTask;
}

async function loadServers() {
  if (!authenticated) return;
  const loading = window.PageLoading;
  const token = loading ? loading.begin('正在加载服务器…') : null;
  try {
    const loaded = await refreshStatus(true);
    if (!loaded && authenticated && loading) {
      loading.fail('服务器列表暂时无法加载，请检查 Tailscale 连接后重试。', () => void loadServers());
    }
  } finally { if (loading) loading.end(token); }
}

async function startServer(id) {
  const entry = cards.get(id);
  if (launchBusy || shutdownBusy || !authenticated || !entry || !entry.server.can_start) return;
  const server = entry.server;
  if (!window.confirm('确定启动“' + server.name + '”吗？\n\n启动整合包需要几分钟，请不要重复点击。')) return;
  launchBusy = true; updateButtons();
  const version = authVersion;
  try {
    const result = await request('/api/start', {id});
    if (version !== authVersion) return;
    message(result.message, 5000); selectLogs(id);
  } catch (error) {
    if (version !== authVersion) return;
    if (error.status === 401) loggedIn(false);
    message(error.timeout ? '启动请求已超时，结果暂时未知。页面会继续核实状态，请勿盲目重复点击。' : error.message);
  } finally {
    launchBusy = false; updateButtons();
    if (version === authVersion) await refreshStatus(true);
  }
}

async function shutdownServer(id) {
  const entry = cards.get(id);
  if (!authenticated || launchBusy || shutdownBusy || !entry) return;
  const plan = entry.server.shutdown;
  const cancelling = plan && plan.status === 'scheduled';
  if (!cancelling && (!entry.server.can_stop || plan && plan.status === 'stopping')) return;
  if (!cancelling && !window.confirm('确定让“' + entry.server.name + '”在 1 分钟后保存并关闭吗？\n\n倒计时期间可以取消关服。')) return;
  shutdownBusy = true; updateButtons();
  const version = authVersion;
  try {
    const result = await request(cancelling ? '/api/cancel-shutdown' : '/api/shutdown', {id});
    if (version !== authVersion) return;
    entry.server.shutdown = result;
    message(result.message, 5000);
  } catch (error) {
    if (version !== authVersion) return;
    if (error.status === 401) loggedIn(false);
    if (error.code === 'players_online') showSafetyPolicy();
    else message(error.timeout ? '关服请求超时，结果暂时未知。页面会继续核实，请勿重复提交。' : error.message);
  } finally {
    shutdownBusy = false; updateButtons();
    if (version === authVersion) await refreshStatus(true);
  }
}

function selectLogs(id) {
  const entry = cards.get(id);
  if (!entry || !authenticated) return;
  selectedLog = id; logVersion++;
  $('log-title').textContent = entry.server.name + ' · 只读日志';
  $('log-viewer').hidden = false; $('log-text').textContent = '正在读取日志…';
  $('log-info').textContent = ''; $('log-text').scrollTop = 0;
  void refreshLogs(true);
}

async function refreshLogs(force = false) {
  if (!authenticated || !selectedLog || (!force && !$('auto-logs').checked)) return;
  if (logsBusy) { if (force) logsQueued = true; return; }
  logsBusy = true; $('refresh-logs').disabled = true;
  const id = selectedLog, version = logVersion, auth = authVersion;
  try {
    const data = await request('/api/logs/' + encodeURIComponent(id));
    if (id !== selectedLog || version !== logVersion || auth !== authVersion) return;
    const pane = $('log-text'), nearBottom = pane.scrollHeight - pane.clientHeight - pane.scrollTop < 48;
    const top = pane.scrollTop, text = data.text || (data.exists ? '日志暂时为空。' : '还没有游戏日志。启动服务器后可在这里查看。');
    if (pane.textContent !== text) {
      pane.textContent = text;
      pane.scrollTop = nearBottom ? pane.scrollHeight : top;
    }
    const updated = data.updated_at ? '日志写入于 ' + timeLabel(data.updated_at * 1000) : '暂无日志写入时间';
    $('log-info').textContent = updated + (data.truncated ? ' · 仅显示末尾部分' : '') + ' · 检查于 ' + timeLabel();
  } catch (error) {
    if (id !== selectedLog || version !== logVersion || auth !== authVersion) return;
    if (error.status === 401) loggedIn(false);
    else $('log-info').textContent = error.message + ' 将自动重试。';
  } finally {
    logsBusy = false; $('refresh-logs').disabled = false;
    if (logsQueued) { logsQueued = false; void refreshLogs(true); }
  }
}

$('login-form').onsubmit = async event => {
  event.preventDefault();
  if (loginBusy) return;
  loginBusy = true;
  const loading = window.PageLoading, token = loading ? loading.begin('正在登录…') : null;
  const button = event.currentTarget.querySelector('button'); button.disabled = true;
  authVersion++;
  try { const data = await request('/api/login', {password: $('password').value}); csrf = data.csrf; $('password').value = ''; message(''); loggedIn(true); await loadServers(); }
  catch (error) {
    message(error.message);
    if (loading && (error.timeout || !error.status || error.status >= 500)) loading.fail(error.message);
  } finally { loginBusy = false; button.disabled = false; if (loading) loading.end(token); }
};
$('logout').onclick = async () => {
  try { await request('/api/logout', {}); loggedIn(false); message('已退出登录', 5000); }
  catch (error) { message(error.message); }
};
$('refresh-status').onclick = () => loadServers();
$('refresh-logs').onclick = () => refreshLogs(true);
$('auto-logs').onchange = () => { if ($('auto-logs').checked) void refreshLogs(true); };
$('close-logs').onclick = () => { selectedLog = null; logVersion++; $('log-viewer').hidden = true; $('log-text').textContent = ''; };
$('close-safety').onclick = () => $('safety-policy').close();
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { void refreshStatus(true); void refreshLogs(); }
});
setInterval(() => { if (!document.hidden) void refreshStatus(); }, 3000);
setInterval(() => { if (!document.hidden) void refreshLogs(); }, 3000);
setInterval(() => { if (!document.hidden && authenticated) refreshShutdownCountdown(); }, 1000);
clearShutdownToast();
if (window.PageLoading) window.PageLoading.finishBoot();

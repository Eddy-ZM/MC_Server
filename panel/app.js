'use strict';
let csrf = '', authenticated = false, launchBusy = false, authVersion = 0;
let maintenanceActive = false;
let adminEntryMaintenanceEnabled = Boolean(document.body && document.body.dataset && document.body.dataset.maintenanceEntry === 'true');
let shutdownBusy = false;
let serverDeleteBusy = false, deletingServerId = null;
function worldBusy() { return Boolean(window.WorldPanel && window.WorldPanel.isBusy()); }
function gatewayBusy() { return Boolean(window.GatewayPanel && window.GatewayPanel.isBusy()); }
let loginBusy = false, statusTask = null, statusTaskVersion = null;
let sessionRestoreVersion = 0;
let passwordBusy = false, passwordDialogVersion = 0;
let currentUser = null, selectedUser = null, usersVersion = 0, userActionBusy = false;
let publicUsers = [];
let deviceViewsVersion = 0;
const deviceViews = new Map();
let statusBusy = false, statusQueued = false, logsBusy = false, logsQueued = false;
let selectedLog = null, logVersion = 0;
const cards = new Map();
const observedShutdowns = new Set();
const shownShutdownCompletions = new Set();
const observedGatewayFailures = new Map(), shownGatewayFailures = new Set(), pendingGatewayLaunches = new Map();
let gatewayLaunchSequence = 0;
function startupFailureMessage(text) {
  if (text.includes('请联系管理员')) return text;
  return text + (/[。！？.!?]$/.test(text) ? '' : '。') + '请联系管理员。';
}
function gatewayFailure(value) {
  if (!value || typeof value !== 'object' || !/^[a-f0-9]{32}$/.test(value.id || '') ||
      !['lobby','proxy','backend'].includes(value.kind)) return null;
  let text = typeof value.message === 'string' ? value.message.replace(/[\x00-\x1f\x7f]/g, '').trim().slice(0, 700) : '';
  if (/(?:[a-zA-Z]:[\\/]|\\\\|(?:secret|password|api[_-]?key|token)\s*[:=])/i.test(text)) text = '';
  return {id:value.id, kind:value.kind, message:text || (value.kind === 'lobby' ? '大厅启动失败，请查看服务器日志。' : '存档入口启动失败，请查看服务器日志。')};
}
function observeGatewayFailure(server) {
  const failure = gatewayFailure(server.gateway_failure), previous = observedGatewayFailures.get(server.id);
  const key = failure ? 'gateway-failure:' + server.id + ':' + failure.id : null;
  if (!observedGatewayFailures.has(server.id)) {
    if (key) shownGatewayFailures.add(key);
  } else if (failure && previous !== failure.id && !shownGatewayFailures.has(key)) {
    shownGatewayFailures.add(key); pendingGatewayLaunches.delete(server.id);
    message(startupFailureMessage(server.name + '：' + failure.message), 0, {kind:'error', key, title:failure.kind === 'lobby' ? '大厅启动失败' : '服务器启动失败'});
  }
  observedGatewayFailures.set(server.id, failure ? failure.id : null);
  const launch = pendingGatewayLaunches.get(server.id);
  if (launch && !failure && (server.state === 'failed' || /启动未完成|启动失败/.test(server.label || ''))) {
    pendingGatewayLaunches.delete(server.id);
    message(startupFailureMessage(server.name + '：服务器启动失败，请查看服务器日志。'), 0,
      {kind:'error', key:'gateway-failure:' + server.id + ':launch-' + launch, title:'服务器启动失败'});
  } else if (server.state === 'running') pendingGatewayLaunches.delete(server.id);
}
function clearShutdownToast() {
  window.PanelNotice.clear();
}
function showShutdownToast(name, key) {
  window.PanelNotice.show(name + '：服务器已保存并关闭', {key, kind:'success'});
}
const $ = id => document.getElementById(id);
function setElement(element, property, value) {
  if (element[property] !== value) element[property] = value;
}
function setAttributeValue(element, name, value) {
  const previous = element.getAttribute(name);
  if (value === null) { if (previous !== null) element.removeAttribute(name); }
  else if (previous !== String(value)) element.setAttribute(name, String(value));
}
function showSafetyPolicy(key) {
  window.PanelNotice.show('服务器正在使用，请等待玩家全部退出后关闭。', {title:'服务器安全策略中心', kind:'error', key});
}
function clearInlineNotices() {
  for (const id of ['message','password-message','user-admin-message']) {
    const element = $(id);
    if (element) { element.textContent = ''; element.hidden = true; }
  }
}
function message(text, duration = 0, options = {}) {
  if (maintenanceActive) return;
  clearInlineNotices();
  if (text) window.PanelNotice.show(text, options);
  else window.PanelNotice.clear();
}
function timeLabel(value = Date.now()) {
  const date = new Date(value), pad = part => String(part).padStart(2, '0');
  return pad(date.getDate()) + '/' + pad(date.getMonth() + 1) + '/' + date.getFullYear() + ' ' +
    pad(date.getHours()) + ':' + pad(date.getMinutes()) + ':' + pad(date.getSeconds());
}
function sizeLabel(bytes) {
  return bytes >= 1073741824 ? (bytes / 1073741824).toFixed(2) + ' GB' : (bytes / 1048576).toFixed(1) + ' MB';
}

function deviceInformation() {
  const device = {};
  const text = (key, read, maximum) => {
    try {
      const value = read();
      if (typeof value === 'string') {
        const clean = value.replace(/[\x00-\x1f\x7f]/g, '').trim().slice(0, maximum);
        if (clean) device[key] = clean;
      }
    } catch (_) { /* Browser privacy settings may hide individual fields. */ }
  };
  const number = (key, read, maximum, integer = true) => {
    try {
      const value = read();
      if (typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= maximum &&
          (!integer || Number.isInteger(value))) device[key] = value;
    } catch (_) { /* Missing device information never prevents login. */ }
  };
  text('platform', () => navigator.platform, 80);
  text('language', () => navigator.language, 40);
  text('timezone', () => Intl.DateTimeFormat().resolvedOptions().timeZone, 80);
  number('screen_width', () => screen.width, 65536);
  number('screen_height', () => screen.height, 65536);
  number('color_depth', () => screen.colorDepth, 128);
  number('hardware_concurrency', () => navigator.hardwareConcurrency, 1024);
  number('device_memory', () => navigator.deviceMemory, 4096, false);
  number('max_touch_points', () => navigator.maxTouchPoints, 1024);
  return device;
}

function maintenanceFailure() {
  const error = new Error('Your request has been received. The website is undergoing routine maintenance. Please try again later.');
  error.status = 503; error.code = 'maintenance'; return error;
}

function updateAdminMaintenanceNotice() {
  const notice = $('admin-maintenance-notice');
  if (!notice) return;
  const show = Boolean(window.location && window.location.pathname === '/admin' && adminEntryMaintenanceEnabled &&
    !(authenticated && currentUser && currentUser.role === 'admin'));
  notice.hidden = !show;
  if (document.body && typeof document.body.setAttribute === 'function') {
    if (show) document.body.setAttribute('data-maintenance-entry', 'true');
    else document.body.removeAttribute('data-maintenance-entry');
  }
  if (window.MaintenanceRecovery) window.MaintenanceRecovery.sync();
}

function observeAdminMaintenance(path, data, version) {
  if (version !== authVersion || !window.location || window.location.pathname !== '/admin' || !data) return;
  if (typeof data.maintenance_enabled === 'boolean') adminEntryMaintenanceEnabled = data.maintenance_enabled;
  else if (path === '/api/admin/maintenance' && data.is_admin === true && typeof data.enabled === 'boolean') adminEntryMaintenanceEnabled = data.enabled;
  updateAdminMaintenanceNotice();
}

function handleMaintenance(error) {
  if (error.code !== 'maintenance') return;
  if (maintenanceActive) return;
  maintenanceActive = true; sessionRestoreVersion++; loggedIn(false);
  $('page-content').hidden = true; $('maintenance-view').hidden = false;
  $('maintenance-message').textContent = maintenanceFailure().message;
  if (window.location && typeof window.location.replace === 'function') window.location.replace('/');
}

async function request(path, body, timeoutMs = 10000) {
  if (maintenanceActive) throw maintenanceFailure();
  if (window.location && window.location.pathname === '/admin') {
    if (path === '/api/session') path = '/api/admin/session';
    else if (path === '/api/login') path = '/api/admin/login';
    else if (path === '/api/users' && !authenticated) path = '/api/admin/accounts';
  }
  const controller = new AbortController();
  const requestVersion = authVersion;
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  const options = {cache: 'no-store', credentials: 'same-origin', signal: controller.signal};
  if (body !== undefined) Object.assign(options, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify(body)});
  try {
    const response = await fetch(path, options);
    const data = await response.json();
    observeAdminMaintenance(path, data, requestVersion);
    if (!response.ok) { const error = new Error(data.error || '请求失败'); error.status = response.status; error.code = data.code; if (requestVersion === authVersion) handleMaintenance(error); throw error; }
    return data;
  } catch (error) {
    if (controller.signal.aborted) { const failure = new Error('请求处理超时，网站或网络可能繁忙，请稍后重试。'); failure.timeout = true; throw failure; }
    throw error;
  } finally { clearTimeout(timeout); }
}

function loggedIn(active, user, canImport) {
  const scopeChanged = authenticated !== active || Boolean(active && user && currentUser && user.id !== currentUser.id);
  if (scopeChanged) {
    window.PanelNotice.clearScope(); observedShutdowns.clear(); shownShutdownCompletions.clear();
    observedGatewayFailures.clear(); shownGatewayFailures.clear(); pendingGatewayLaunches.clear();
  }
  const previousAdmin = currentUser && currentUser.role === 'admin';
  const previousId = currentUser && currentUser.id;
  if (active && user) currentUser = user;
  if (!active) currentUser = null;
  authenticated = active;
  setElement($('login'), 'hidden', active); setElement($('servers'), 'hidden', !active); setElement($('logout'), 'hidden', !active);
  setElement($('current-user'), 'hidden', !active);
  setElement($('change-password'), 'hidden', !active);
  setElement($('current-user'), 'textContent', active && currentUser ? currentUser.username + (currentUser.role === 'admin' ? ' · 管理员' : '') : '');
  const admin = Boolean(active && currentUser && currentUser.role === 'admin');
  setElement($('user-admin'), 'hidden', !admin);
  if (previousAdmin && !admin) {
    clearDeviceViews();
    usersVersion++; $('admin-users').replaceChildren();
    $('new-user-password').value = ''; $('new-username').value = ''; $('new-minecraft-name').value = '';
  }
  if (admin && (!previousAdmin || previousId !== currentUser.id)) void refreshUsers();
  if (!active) {
    closePasswordDialog();
    clearDeviceViews();
    usersVersion++; selectedUser = null; $('password').value = ''; $('selected-username').textContent = '';
    $('login-form').hidden = true; $('user-picker').hidden = false;
    $('admin-users').replaceChildren(); $('user-admin-message').textContent = '';
    $('new-user-password').value = ''; $('new-username').value = ''; $('new-minecraft-name').value = '';
    renderUserPicker();
    if (window.PageLoading) window.PageLoading.dismiss();
    csrf = ''; authVersion++; selectedLog = null; logVersion++;
    $('log-viewer').hidden = true; $('log-text').textContent = ''; $('log-info').textContent = '';
    $('cards').replaceChildren(); cards.clear(); $('status-updated').textContent = '';
    observedShutdowns.clear();
    shownShutdownCompletions.clear();
    observedGatewayFailures.clear(); shownGatewayFailures.clear(); pendingGatewayLaunches.clear();
  }
  if (window.ImportPanel) {
    window.ImportPanel.setCsrf(csrf);
    window.ImportPanel.setAuthenticated(active);
    if (window.ImportPanel.setAvailability) window.ImportPanel.setAvailability(Boolean(active &&
      ((currentUser && currentUser.role === 'admin') || canImport === undefined || canImport === true)));
  }
  if (window.WorldPanel) window.WorldPanel.setAuthenticated(active,active && currentUser ? currentUser.id : null,active && currentUser ? currentUser.role : null);
  if (window.GatewayPanel) window.GatewayPanel.setAuthenticated(active,active && currentUser ? currentUser.id : null,active && currentUser ? currentUser.role : null);
  if (window.AdminPanel) window.AdminPanel.setAuthenticated(active,active && currentUser ? currentUser.id : null,active && currentUser ? currentUser.role : null);
  updateAdminMaintenanceNotice();
  updateButtons();
}

function clearPasswordFields() {
  passwordDialogVersion++;
  for (const id of ['current-password', 'new-password', 'confirm-password']) $(id).value = '';
  $('password-message').textContent = '';
}

function closePasswordDialog() {
  clearPasswordFields();
  if ($('password-dialog').open) $('password-dialog').close();
}

function openPasswordDialog() {
  if (!authenticated || !currentUser || passwordBusy) return;
  clearPasswordFields(); $('password-dialog').showModal();
  if (typeof $('current-password').focus === 'function') $('current-password').focus();
}

function validNewPassword(value) {
  const match = /^[\x21-\x7e]{8,128}$/.exec(value);
  // JavaScript's $ also matches before a final newline; require the full value.
  return Boolean(match && match[0] === value);
}

async function changeOwnPassword(event) {
  event.preventDefault();
  if (passwordBusy || !authenticated || !currentUser || !$('password-dialog').open) return;
  const current = $('current-password').value, next = $('new-password').value, confirm = $('confirm-password').value;
  if (!current || Array.from(current).length > 128) { message('请填写当前密码，最多 128 个字符。'); return; }
  if (Array.from(next).length < 8 || Array.from(next).length > 128) { message('新密码需为 8–128 个字符。'); return; }
  if (!validNewPassword(next)) { message('新密码只能包含英文字母、数字和英文符号，且不能包含空格。'); return; }
  if (next !== confirm) { message('两次输入的新密码不一致。'); return; }
  const version = authVersion, dialogVersion = passwordDialogVersion, userId = currentUser.id;
  passwordBusy = true; $('password-submit').disabled = true; $('change-password').disabled = true;
  try {
    await request('/api/account/password', {current_password:current, new_password:next, confirm_password:confirm});
    if (version !== authVersion || !authenticated || !currentUser || currentUser.id !== userId) return;
    closePasswordDialog(); loggedIn(false); void refreshUsers(); message('密码已修改，请重新登录');
  } catch (error) {
    if (version !== authVersion || !authenticated || !currentUser || currentUser.id !== userId) return;
    if (error.status === 401) {
      loggedIn(false); void refreshUsers(); message(error.message);
    } else if (dialogVersion === passwordDialogVersion && $('password-dialog').open) {
      message(error.message + ' 请核实后重试。');
    }
  } finally {
    passwordBusy = false; $('password-submit').disabled = false; $('change-password').disabled = false;
  }
}

function renderUserPicker() {
  $('user-list').replaceChildren();
  for (const user of publicUsers) {
    const button = document.createElement('button'), avatar = document.createElement('span'), name = document.createElement('span');
    button.type = 'button'; button.className = 'user-choice'; avatar.className = 'user-avatar'; name.className = 'user-choice-name';
    avatar.textContent = String(user.username).slice(0, 1).toUpperCase(); name.textContent = user.username;
    button.append(avatar, name);
    button.onclick = () => {
      if (authenticated || loginBusy) return;
      selectedUser = {id:user.id, username:user.username}; $('selected-username').textContent = user.username;
      $('password').value = ''; $('user-picker').hidden = true; $('login-form').hidden = false; message('');
      if (typeof $('password').focus === 'function') $('password').focus();
    };
    $('user-list').append(button);
  }
  $('users-info').textContent = publicUsers.length ? '选择你的用户' : '暂无可用用户，请联系管理员。';
}

async function refreshUsers() {
  const version = ++usersVersion, auth = authVersion;
  const admin = Boolean(authenticated && currentUser && currentUser.role === 'admin');
  $('refresh-users').disabled = true;
  try {
    const data = await request('/api/users');
    if (version !== usersVersion || auth !== authVersion) return;
    const list = Array.isArray(data) ? data : data.users;
    if (!Array.isArray(list)) throw new Error('用户列表格式不正确');
    const users = list.filter(user => user && typeof user.id === 'string' && typeof user.username === 'string');
    publicUsers = users.map(user => ({id:user.id, username:user.username})); renderUserPicker();
    if (admin && authenticated && currentUser && currentUser.role === 'admin') {
      clearDeviceViews();
      $('admin-users').replaceChildren();
      for (const user of users) {
        const row = document.createElement('div'), label = document.createElement('span'), remove = document.createElement('button');
        const controls = document.createElement('div'), role = document.createElement('select'), save = document.createElement('button');
        row.className = 'admin-user-row'; remove.type = 'button'; remove.className = 'secondary';
        label.textContent = user.username + (user.minecraft_name ? ' · ' + user.minecraft_name : '') + (user.role === 'admin' ? ' · 管理员' : '');
        remove.textContent = user.role === 'admin' ? '管理员' : '删除'; remove.disabled = user.role === 'admin' || protectedAdmin(user);
        controls.className = 'user-role-controls'; role.setAttribute('aria-label', user.username + '的用户权限');
        for (const [value, text] of [['user', '标准用户'], ['admin', '管理员']]) {
          const option = document.createElement('option'); option.value = value; option.textContent = text; role.append(option);
        }
        role.value = user.role === 'admin' ? 'admin' : 'user'; role.disabled = protectedAdmin(user);
        save.type = 'button'; save.className = 'secondary'; save.textContent = '保存权限'; save.disabled = true;
        role.onchange = () => { save.disabled = userActionBusy || protectedAdmin(user) || role.value === user.role; };
        save.onclick = () => changeUserRole(user, role.value, {role, save});
        controls.append(role, save);
        const devices = document.createElement('button'), panel = document.createElement('details');
        devices.type = 'button'; devices.className = 'secondary user-devices-button'; devices.textContent = '查看设备';
        panel.className = 'user-devices-panel'; panel.hidden = true;
        const view = {button:devices, panel, busy:false}; deviceViews.set(user.id, view);
        devices.onclick = () => showUserDevices(user, view);
        remove.onclick = () => deleteUser(user); row.append(label, remove, controls, devices, panel); $('admin-users').append(row);
      }
    }
  } catch (error) {
    if (version !== usersVersion || auth !== authVersion) return;
    if (error.status === 401 && authenticated) loggedIn(false);
    else message(error.message + (admin ? '' : ' 请点击刷新用户重试。'));
  } finally { if (version === usersVersion) $('refresh-users').disabled = false; }
}

function clearDeviceViews() {
  deviceViewsVersion++;
  for (const view of deviceViews.values()) {
    view.panel.replaceChildren(); view.panel.hidden = true; view.panel.open = false;
    view.button.textContent = '查看设备'; view.button.disabled = false;
  }
  deviceViews.clear();
}

function deviceValue(value) {
  if (typeof value === 'string' && value.trim()) return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '未提供';
}

function deviceTime(value) {
  if (value === null || value === undefined || value === '') return '未提供';
  const timestamp = typeof value === 'number' && Number.isFinite(value) ? value * 1000 :
    typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(timestamp) && !Number.isNaN(new Date(timestamp).getTime()) ? timeLabel(timestamp) : '未提供';
}

function deviceFields(parent, entries) {
  const list = document.createElement('dl'); list.className = 'device-fields';
  for (const [name, value] of entries) {
    const term = document.createElement('dt'), definition = document.createElement('dd');
    term.textContent = name; definition.textContent = deviceValue(value); list.append(term, definition);
  }
  parent.append(list);
}

function deviceSnapshot(parent, title, snapshot) {
  const details = document.createElement('details'), summary = document.createElement('summary');
  details.className = 'device-snapshot'; summary.textContent = title; details.append(summary);
  const node = snapshot && snapshot.tailscale || {}, browser = snapshot && snapshot.browser || {};
  const resolution = Number.isFinite(browser.screen_width) && Number.isFinite(browser.screen_height) ?
    browser.screen_width + ' × ' + browser.screen_height : '未提供';
  deviceFields(details, [
    ['设备名', node.hostname], ['Tailscale 节点', node.node_id], ['设备系统', node.os], ['Tailscale IP', node.ip],
    ['浏览器', browser.ua], ['浏览器平台', browser.platform], ['语言', browser.language], ['时区', browser.timezone],
    ['屏幕分辨率', resolution], ['色深', browser.color_depth], ['逻辑处理器数量', browser.hardware_concurrency],
    ['浏览器报告内存（GB）', browser.device_memory], ['触控点数量', browser.max_touch_points],
  ]);
  parent.append(details);
}

async function showUserDevices(user, suppliedView) {
  if (!authenticated || !currentUser || currentUser.role !== 'admin') return;
  const view = suppliedView || deviceViews.get(user.id);
  if (!view || deviceViews.get(user.id) !== view || view.busy) return;
  const auth = authVersion, users = usersVersion, generation = deviceViewsVersion, actor = currentUser.id;
  const active = () => auth === authVersion && users === usersVersion && generation === deviceViewsVersion &&
    authenticated && currentUser && currentUser.id === actor && currentUser.role === 'admin' && deviceViews.get(user.id) === view;
  view.busy = true; view.button.disabled = true;
  view.panel.replaceChildren(); view.panel.hidden = false; view.panel.open = true;
  const pending = document.createElement('summary'); pending.textContent = '正在读取设备记录…'; view.panel.append(pending);
  try {
    const data = await request('/api/users/devices');
    if (!active()) return;
    if (!Array.isArray(data.devices)) throw new Error('设备记录格式不正确');
    const records = data.devices.filter(record => record && record.user_id === user.id);
    view.panel.replaceChildren();
    const summary = document.createElement('summary'); summary.textContent = user.username + '：设备 ' + records.length + '/2';
    view.panel.append(summary); view.button.textContent = '查看设备（' + records.length + '/2）';
    if (!records.length) {
      const empty = document.createElement('p'); empty.textContent = '尚无设备记录。'; view.panel.append(empty);
    }
    for (const [index, record] of records.entries()) {
      const item = document.createElement('section'), heading = document.createElement('h4');
      const last = record.last_device || {}, first = record.first_device || {};
      const node = last.tailscale || first.tailscale || {};
      heading.textContent = '设备 ' + (index + 1) + ' · ' + deviceValue(node.hostname); item.className = 'device-record'; item.append(heading);
      deviceFields(item, [['设备系统', node.os], ['Tailscale IP', node.ip],
        ['首次登录时间', deviceTime(record.first_seen)], ['最近登录时间', deviceTime(record.last_seen)]]);
      deviceSnapshot(item, '首次设备信息', record.first_device);
      deviceSnapshot(item, '最近设备信息', record.last_device); view.panel.append(item);
    }
  } catch (error) {
    if (!active()) return;
    if (error.status === 401) loggedIn(false);
    else if (error.status === 403) {
      clearDeviceViews(); $('user-admin').hidden = true;
      message(error.message);
      void refreshStatus(true);
    } else {
      view.panel.replaceChildren(); const failure = document.createElement('summary');
      failure.textContent = '设备信息'; view.panel.append(failure);
      message(error.message + ' 请点击“查看设备”重试。');
    }
  } finally {
    view.busy = false;
    if (active()) view.button.disabled = false;
  }
}

function protectedAdmin(user) {
  return String(user.username || '').trim().toLowerCase() === 'admin';
}

async function changeUserRole(user, role, controls) {
  if (userActionBusy || !authenticated || !currentUser || currentUser.role !== 'admin') return;
  if (!['user', 'admin'].includes(role) || role === user.role) return;
  if (protectedAdmin(user) && role !== 'admin') { message('Admin 账号不能降为标准用户。'); return; }
  const label = role === 'admin' ? '管理员' : '标准用户';
  if (!window.confirm('确定将用户“' + user.username + '”的权限改为“' + label + '”吗？')) return;
  userActionBusy = true; const version = authVersion;
  if (controls) { controls.role.disabled = true; controls.save.disabled = true; }
  try {
    const data = await request('/api/users/role', {id:user.id, role});
    if (version !== authVersion) return;
    if (data.user && data.user.id === currentUser.id) {
      authVersion++; loggedIn(true, data.user, data.user.role === 'admin' || data.can_import === true);
    }
    message('“' + user.username + '”的权限已改为' + label + '。');
    if (currentUser && currentUser.role === 'admin') await refreshUsers();
    else message('你的权限已改为标准用户。', 5000);
  } catch (error) {
    if (version === authVersion) message(error.message);
  } finally {
    userActionBusy = false;
    if (controls) { controls.role.disabled = protectedAdmin(user); controls.save.disabled = controls.role.disabled || controls.role.value === user.role; }
  }
}

async function deleteUser(user) {
  if (userActionBusy || !authenticated || !currentUser || currentUser.role !== 'admin') return;
  if (user.role === 'admin' || protectedAdmin(user)) { message('管理员用户不能删除，请先将其改为标准用户；Admin 账号不能删除。'); return; }
  if (!window.confirm('确定删除用户“' + user.username + '”吗？')) return;
  userActionBusy = true; const version = authVersion;
  try {
    await request('/api/users/delete', {id:user.id});
    if (version !== authVersion) return;
    message('用户已删除。'); await refreshUsers();
  } catch (error) { if (version === authVersion) message(error.message); }
  finally { userActionBusy = false; }
}

function canDeleteServer(server) {
  const plan = server.shutdown;
  return Boolean(server.can_start && ['stopped','ended'].includes(server.state) && !server.can_stop &&
    !(plan && ['scheduled','stopping'].includes(plan.status)));
}

function updateButtons() {
  const admin = Boolean(authenticated && currentUser && currentUser.role === 'admin');
  const changingWorld = worldBusy() || gatewayBusy();
  for (const entry of cards.values()) {
    const plan = entry.server.shutdown;
    const pending = plan && ['scheduled', 'stopping'].includes(plan.status);
    setElement(entry.start, 'disabled', Boolean(launchBusy || shutdownBusy || serverDeleteBusy || changingWorld || pending || !entry.server.can_start));
    setElement(entry.stop, 'hidden', !(entry.server.state === 'running' || entry.server.can_stop || pending));
    setElement(entry.stop, 'textContent', plan && plan.status === 'scheduled' ? '取消关服' : plan && plan.status === 'stopping' ? '正在关服…' : '关服');
    setElement(entry.stop, 'disabled', Boolean(launchBusy || shutdownBusy || serverDeleteBusy || changingWorld || (plan && plan.status === 'stopping') || !(plan && plan.status === 'scheduled') && !entry.server.can_stop));
    setElement(entry.remove, 'hidden', !admin);
    setElement(entry.remove, 'textContent', serverDeleteBusy && deletingServerId === entry.server.id ? '正在备份…' : '删除服务器');
    setElement(entry.remove, 'disabled', !admin || launchBusy || shutdownBusy || serverDeleteBusy || changingWorld || !canDeleteServer(entry.server));
    setElement(entry.worlds, 'disabled', !window.WorldPanel || !authenticated || launchBusy || shutdownBusy || serverDeleteBusy || changingWorld);
    setElement(entry.gateway, 'disabled', !window.GatewayPanel || !authenticated || launchBusy || shutdownBusy || serverDeleteBusy || changingWorld);
  }
  if (window.WorldPanel) window.WorldPanel.updateControls();
  if (window.GatewayPanel) window.GatewayPanel.updateControls();
  refreshShutdownCountdown();
}

function refreshShutdownCountdown() {
  if (!authenticated) return;
  for (const entry of cards.values()) {
    const plan = entry.server.shutdown;
    if (plan && plan.status === 'scheduled') {
      const seconds = Math.max(0, Math.ceil(plan.deadline - Date.now() / 1000));
      const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
      setElement(entry.shutdownInfo, 'textContent', seconds ? minutes + ':' + String(seconds % 60).padStart(2, '0') + ' 后保存并关服' : '倒计时结束，正在保存并关服');
    } else {
      setElement(entry.shutdownInfo, 'textContent', plan && plan.status === 'stopping' ? '正在保存并关服…' : '');
    }
    setElement(entry.shutdownInfo, 'hidden', !plan || !['scheduled','stopping'].includes(plan.status));
  }
}

function renderServers(servers, refreshing = false) {
  const present = new Set();
  for (const server of servers) {
    present.add(server.id);
    let entry = cards.get(server.id);
    if (!entry) {
      const card = document.createElement('article'), title = document.createElement('h2'), status = document.createElement('p'), port = document.createElement('p');
      const actions = document.createElement('div'), start = document.createElement('button'), logs = document.createElement('button'), download = document.createElement('a');
      const stop = document.createElement('button'), remove = document.createElement('button'), worlds = document.createElement('button'), gateway = document.createElement('button'), shutdownInfo = document.createElement('p');
      const selector = document.createElement('a'), selectorHint = document.createElement('p');
      const downloadsRow = document.createElement('div'), worldsRow = document.createElement('div');
      const downloadLabel = document.createElement('span'), downloadMeta = document.createElement('small');
      status.className = 'state'; port.className = 'port'; actions.className = 'card-actions'; logs.className = 'secondary';
      logs.textContent = '查看日志'; start.type = logs.type = 'button';
      download.className = 'client-download';
      downloadsRow.className = 'card-downloads'; worldsRow.className = 'card-world-actions';
      downloadLabel.className = 'download-label'; downloadMeta.className = 'download-meta'; download.append(downloadLabel, downloadMeta);
      selector.className = 'client-download selector-download'; selector.hidden = true;
      selectorHint.className = 'hint selector-help'; selectorHint.hidden = true;
      selectorHint.textContent = '已有客户端：将选档组件 JAR 放入 CurseForge 实例的 mods 文件夹，然后重启客户端。';
      stop.type = 'button'; stop.className = 'shutdown-button'; shutdownInfo.className = 'shutdown-info';
      remove.type = 'button'; remove.className = 'server-delete-button'; remove.textContent = '删除服务器'; remove.hidden = true;
      worlds.type = 'button'; worlds.className = 'secondary world-open'; worlds.textContent = '世界存档';
      gateway.type = 'button'; gateway.className = 'secondary gateway-open'; gateway.textContent = '存档入口';
      entry = {card, title, status, port, actions, start, logs, download, downloadLabel, downloadMeta, downloadsRow, selector, selectorHint, stop, remove, worlds, gateway, worldsRow, shutdownInfo, server}; cards.set(server.id, entry);
      start.onclick = () => startServer(server.id);
      logs.onclick = () => selectLogs(server.id);
      stop.onclick = () => shutdownServer(server.id);
      remove.onclick = () => deleteServer(server.id);
      worlds.onclick = () => { if (authenticated && !launchBusy && !shutdownBusy && !serverDeleteBusy && !worldBusy() && !gatewayBusy() && window.WorldPanel) window.WorldPanel.open(server.id); };
      gateway.onclick = () => { if (authenticated && !launchBusy && !shutdownBusy && !serverDeleteBusy && !worldBusy() && !gatewayBusy() && window.GatewayPanel) window.GatewayPanel.open(server.id); };
      downloadsRow.append(download, selector); worldsRow.append(worlds, gateway);
      actions.append(start, logs, stop, downloadsRow, remove, worldsRow); card.append(title, status, port, shutdownInfo, actions, selectorHint); $('cards').append(card);
    }
    entry.server = server;
    if (!refreshing) {
      observeGatewayFailure(server);
      const plan = server.shutdown, planKey = plan ? server.id + ':' + plan.deadline : '';
      if (plan && ['scheduled','stopping'].includes(plan.status)) observedShutdowns.add(planKey);
      const terminalKey = planKey + ':' + (plan && plan.status);
      if (plan && ['completed','cancelled','failed'].includes(plan.status) && observedShutdowns.has(planKey) && !shownShutdownCompletions.has(terminalKey)) {
        shownShutdownCompletions.add(terminalKey);
        if (plan.status === 'completed') showShutdownToast(server.name, terminalKey);
        else if (plan.code === 'players_online') showSafetyPolicy(terminalKey);
        else message(server.name + '：' + (plan.message || (plan.status === 'cancelled' ? '关服计划已取消。' : '关服失败，请查看服务器状态。')), 0, {key:terminalKey,kind:'error'});
      }
    }
    setElement(entry.title, 'textContent', server.name); setElement(entry.status, 'textContent', server.label);
    setElement(entry.status, 'className', 'state ' + server.state); setElement(entry.port, 'textContent', '游戏端口 ' + server.port + ' · RCON ' + (server.rcon_port || server.port + 20));
    setElement(entry.start, 'textContent', server.can_start ? '启动服务器' : server.label);
    const clientAvailable = renderDownload(entry, server.client, server.id);
    renderClientSelector(entry);
    setElement(entry.download, 'hidden', !clientAvailable && !entry.selector.hidden);
  }
  for (const [id, entry] of cards) {
    if (!present.has(id)) { clearServerLogs(id); entry.card.remove(); cards.delete(id); observedGatewayFailures.delete(id); pendingGatewayLaunches.delete(id); }
  }
  if (window.WorldPanel) window.WorldPanel.setServers(servers);
  if (window.GatewayPanel) window.GatewayPanel.setServers(servers);
  updateButtons();
}

function renderClientSelector(entry) {
  const server = entry.server, metadata = server.client_selector, url = '/api/client-components/' + server.id;
  const available = Boolean(authenticated && server.gateway_enabled === true && /^[a-z0-9-]{1,40}$/.test(server.id || '') &&
    metadata && metadata.available === true && metadata.download_url === url &&
    typeof metadata.filename === 'string' && /^[A-Za-z0-9][A-Za-z0-9._+-]{0,160}[.]jar$/.test(metadata.filename) &&
    Number.isFinite(metadata.size) && metadata.size > 0 && metadata.size <= 8 * 1024 * 1024);
  setElement(entry.selector, 'hidden', !available); setElement(entry.selectorHint, 'hidden', !available);
  if (available) {
    setAttributeValue(entry.selector, 'href', url); setAttributeValue(entry.selector, 'download', metadata.filename);
    setElement(entry.selector, 'textContent', '下载选档组件');
    setElement(entry.selector, 'title', '客户端组件 ' + String(metadata.version || '').slice(0,40) + ' · ' + sizeLabel(metadata.size));
  } else {
    setAttributeValue(entry.selector, 'href', null); setAttributeValue(entry.selector, 'download', null); setElement(entry.selector, 'title', ''); setElement(entry.selector, 'textContent', '');
  }
}

function renderDownload(entry, metadata, id) {
  const element = entry.download;
  const prefix = '/api/downloads/';
  if (/^[a-z0-9-]{1,40}$/.test(id || '') && metadata && metadata.download_url === prefix + id &&
      Number.isFinite(metadata.size) && metadata.size > 0) {
    setAttributeValue(element, 'href', metadata.download_url); setAttributeValue(element, 'download', '');
    setElement(entry.downloadLabel, 'textContent', '下载客户端');
    setElement(entry.downloadMeta, 'textContent', 'CurseForge · ' + sizeLabel(metadata.size)); setElement(entry.downloadMeta, 'hidden', false);
    setAttributeValue(element, 'aria-label', '下载客户端 · ' + entry.downloadMeta.textContent);
    setElement(element, 'title', String(metadata.name || '') + (metadata.version ? ' ' + String(metadata.version) : ''));
    setAttributeValue(element, 'aria-disabled', null);
    return true;
  } else {
    setAttributeValue(element, 'href', null); setAttributeValue(element, 'download', null);
    setAttributeValue(element, 'aria-disabled', 'true');
    setElement(entry.downloadLabel, 'textContent', '客户端暂不可用'); setElement(entry.downloadMeta, 'textContent', ''); setElement(entry.downloadMeta, 'hidden', true);
    setAttributeValue(element, 'aria-label', '客户端暂不可用'); setElement(element, 'title', '');
    return false;
  }
}

async function refreshStatus(force = false) {
  if (!authenticated) return false;
  if (statusBusy) {
    if (statusTaskVersion !== authVersion) {
      const requestedVersion = authVersion;
      return statusTask.then(() => requestedVersion === authVersion && authenticated ? refreshStatus(force) : false);
    }
    if (force) statusQueued = true;
    return statusTask;
  }
  statusBusy = true;
  if (force) $('refresh-status').disabled = true;
  const version = authVersion;
  statusTaskVersion = version;
  statusTask = (async () => {
  try {
    for (;;) {
      const data = await request('/api/status');
      if (version !== authVersion || !authenticated) return false;
      if (data.pending === true) {
        if (typeof data.csrf === 'string' && data.csrf) csrf = data.csrf;
        if (data.user) loggedIn(true, data.user, data.can_import);
        await new Promise(resolve => {
          const retry = setTimeout(() => { clearTimeout(retry); resolve(); }, 1000);
        });
        if (version !== authVersion || !authenticated) return false;
        continue;
      }
      csrf = data.csrf; loggedIn(true, data.user, data.can_import); renderServers(data.servers, data.refreshing === true);
      setElement($('status-updated'), 'textContent', data.refreshing === true ? '正在刷新，显示最近一次状态' : '状态更新于 ' + timeLabel());
      window.PanelNotice.forget('status-error');
      return true;
    }
  } catch (error) {
    if (version !== authVersion) return false;
    if (error.status === 401) { loggedIn(false); message('登录已过期，请重新登录。'); }
    else {
      if (window.WorldPanel) window.WorldPanel.setStatusUnavailable();
      if (window.GatewayPanel) window.GatewayPanel.setStatusUnavailable();
      $('status-updated').textContent = '';
      message('状态刷新失败。' + error.message, 0, {key:'status-error',kind:'error'});
    }
    return false;
  } finally {
    statusBusy = false;
    if (force) $('refresh-status').disabled = false;
    if (statusQueued) { statusQueued = false; if (version === authVersion && authenticated) void refreshStatus(true); }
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

async function restoreSession(foreground = true) {
  const version = authVersion, restore = ++sessionRestoreVersion;
  const loading = window.PageLoading, token = foreground && loading ? loading.begin('正在恢复登录…') : null;
  const active = () => restore === sessionRestoreVersion && version === authVersion;
  try {
    const data = await request('/api/session');
    if (!active()) return;
    if (!data.user || typeof data.user.id !== 'string' || typeof data.user.username !== 'string' ||
        !['user', 'admin'].includes(data.user.role) || typeof data.csrf !== 'string' || !data.csrf) {
      throw new Error('登录会话信息不完整');
    }
    csrf = data.csrf; loggedIn(true, data.user, data.can_import); message('');
    await loadServers();
  } catch (error) {
    if (!active()) return;
    if (error.status === 401) {
      loggedIn(false); await refreshUsers();
    } else {
      const text = '自动登录暂不可用，可选择用户登录或重试。' + error.message;
      message(text); await refreshUsers();
      if (active() && loading) loading.fail(text, () => void restoreSession());
    }
  } finally {
    if (loading) {
      if (token !== null) loading.end(token);
      if (restore === sessionRestoreVersion) loading.finishBoot();
    }
  }
}

async function startServer(id) {
  const entry = cards.get(id);
  if (launchBusy || shutdownBusy || serverDeleteBusy || worldBusy() || gatewayBusy() || !authenticated || !entry || !entry.server.can_start) return;
  const server = entry.server;
  if (!window.confirm('确定启动“' + server.name + '”吗？\n\n启动整合包需要几分钟，请不要重复点击。')) return;
  launchBusy = true; updateButtons();
  const version = authVersion;
  const launch = ++gatewayLaunchSequence;
  pendingGatewayLaunches.set(id, launch);
  try {
    const result = await request('/api/start', {id}, 120000);
    if (version !== authVersion) return;
    message(result.message, 5000); selectLogs(id);
  } catch (error) {
    if (version !== authVersion) return;
    if (error.status === 401) loggedIn(false);
    if (!error.timeout) pendingGatewayLaunches.delete(id);
    message(error.timeout ? '启动请求已超时，结果暂时未知。页面会继续核实状态，请勿盲目重复点击。' : error.status === 401 ? error.message : startupFailureMessage(error.message), 0, {kind:'error'});
  } finally {
    launchBusy = false; updateButtons();
    if (version === authVersion) await refreshStatus(true);
  }
}

async function shutdownServer(id) {
  const entry = cards.get(id);
  if (!authenticated || launchBusy || shutdownBusy || serverDeleteBusy || worldBusy() || gatewayBusy() || !entry) return;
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

function clearServerLogs(id) {
  if (selectedLog !== id) return;
  selectedLog = null; logVersion++;
  $('log-viewer').hidden = true; $('log-text').textContent = ''; $('log-info').textContent = '';
  $('log-title').textContent = '只读日志';
}

async function deleteServer(id) {
  const entry = cards.get(id);
  if (!authenticated || !currentUser || currentUser.role !== 'admin' || serverDeleteBusy || launchBusy || shutdownBusy || worldBusy() || gatewayBusy() || !entry || !canDeleteServer(entry.server)) return;
  if (!window.confirm('将服务器移出列表并备份到 D:\\MinecraftServer_Backup，确定删除“' + entry.server.name + '”吗？')) return;
  serverDeleteBusy = true; deletingServerId = id; updateButtons();
  const version = authVersion;
  try {
    const result = await request('/api/servers/delete', {id}, 60000);
    if (version !== authVersion || !authenticated) return;
    clearServerLogs(id); entry.card.remove(); cards.delete(id);
    message(result.message || '服务器已删除并保留备份。', 0, {kind:'success'});
  } catch (error) {
    if (version !== authVersion || !authenticated) return;
    if (error.status === 401) loggedIn(false);
    message(error.timeout ? '删除请求超时，结果暂时未知。请刷新服务器列表核实，请勿重复提交。' : error.message, 0, {kind:'error'});
  } finally {
    serverDeleteBusy = false; deletingServerId = null; updateButtons();
    if (version === authVersion && authenticated) await refreshStatus(true);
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
  logsBusy = true;
  if (force) $('refresh-logs').disabled = true;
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
    window.PanelNotice.forget('logs-error:' + id);
  } catch (error) {
    if (id !== selectedLog || version !== logVersion || auth !== authVersion) return;
    if (error.status === 401) { loggedIn(false); message('登录已过期，请重新登录。'); }
    else message(error.message + ' 将自动重试。', 0, {key:'logs-error:' + id,kind:'error'});
  } finally {
    logsBusy = false;
    if (force) $('refresh-logs').disabled = false;
    if (logsQueued) { logsQueued = false; void refreshLogs(true); }
  }
}

$('login-form').onsubmit = async event => {
  event.preventDefault();
  if (loginBusy) return;
  if (!selectedUser) { message('请先选择用户'); return; }
  loginBusy = true;
  const loading = window.PageLoading, token = loading ? loading.begin('正在登录…') : null;
  const button = event.currentTarget.querySelector('button'); button.disabled = true;
  const version = ++authVersion;
  try { const data = await request('/api/login', {username: selectedUser.username, password: $('password').value, device: deviceInformation(), remember: Boolean($('remember-me').checked)}); if (version !== authVersion) return; csrf = data.csrf; $('password').value = ''; message(''); loggedIn(true, data.user, data.can_import); await loadServers(); }
  catch (error) {
    if (version !== authVersion) return;
    message(error.message);
    if (loading && (error.timeout || !error.status || error.status >= 500)) loading.fail(error.message);
  } finally { loginBusy = false; button.disabled = false; if (loading) loading.end(token); }
};
$('logout').onclick = async () => {
  const version = ++authVersion;
  try { await request('/api/logout', {}); if (version !== authVersion) return; loggedIn(false); void refreshUsers(); message('已退出登录', 5000); }
  catch (error) { if (version === authVersion) message(error.message); }
};
$('change-user').onclick = () => {
  if (loginBusy) return;
  selectedUser = null; $('password').value = ''; $('login-form').hidden = true; $('user-picker').hidden = false; message('');
};
$('change-password').onclick = openPasswordDialog;
$('password-form').onsubmit = changeOwnPassword;
$('cancel-password').onclick = closePasswordDialog;
$('password-dialog').oncancel = clearPasswordFields;
$('password-dialog').onclose = clearPasswordFields;
$('refresh-users').onclick = () => refreshUsers();
$('new-user-form').onsubmit = async event => {
  event.preventDefault();
  if (userActionBusy || !authenticated || !currentUser || currentUser.role !== 'admin') return;
  const username = $('new-username').value.trim(), password = $('new-user-password').value, minecraft_name = $('new-minecraft-name').value.trim();
  if (!username || !password || !minecraft_name) { message('请填写用户名、密码和 Minecraft 玩家名。'); return; }
  if (!validNewPassword(password)) { message('新密码只能包含英文字母、数字和英文符号，且不能包含空格，长度需为 8–128 位。'); return; }
  userActionBusy = true; const version = authVersion, button = event.currentTarget.querySelector('button'); button.disabled = true;
  try {
    await request('/api/users', {username, password, minecraft_name});
    if (version !== authVersion) return;
    $('new-user-password').value = ''; $('new-username').value = ''; $('new-minecraft-name').value = '';
    message('用户已创建。'); await refreshUsers();
  } catch (error) { if (version === authVersion) message(error.message); }
  finally { userActionBusy = false; button.disabled = false; }
};
$('refresh-status').onclick = () => loadServers();
$('refresh-logs').onclick = () => refreshLogs(true);
$('auto-logs').onchange = () => { if ($('auto-logs').checked) void refreshLogs(true); };
$('close-logs').onclick = () => { selectedLog = null; logVersion++; $('log-viewer').hidden = true; $('log-text').textContent = ''; };
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { void refreshStatus(true); void refreshLogs(); }
});
setInterval(() => { if (!document.hidden) void refreshStatus(); }, 3000);
setInterval(() => { if (!document.hidden) void refreshLogs(); }, 3000);
setInterval(() => { if (!document.hidden && authenticated) refreshShutdownCountdown(); }, 1000);
clearShutdownToast();
clearInlineNotices();
if (window.WorldPanel) window.WorldPanel.configure({
  request,
  onBusyChange:updateButtons,
  onUnauthorized:() => loggedIn(false),
  refreshStatus:() => refreshStatus(true),
  isBlocked:() => launchBusy || shutdownBusy || serverDeleteBusy || gatewayBusy()
});
if (window.GatewayPanel) window.GatewayPanel.configure({
  request,
  onBusyChange:updateButtons,
  onUnauthorized:() => loggedIn(false),
  refreshStatus:() => refreshStatus(true),
  isBlocked:() => launchBusy || shutdownBusy || serverDeleteBusy || worldBusy()
});
if (window.AdminPanel) window.AdminPanel.configure({
  request,
  onUnauthorized:() => loggedIn(false),
  refreshSession:() => refreshStatus(true)
});
updateAdminMaintenanceNotice();
void restoreSession(false);

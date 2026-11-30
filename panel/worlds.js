'use strict';
(function () {
  const $ = id => document.getElementById(id);
  const dialog = $('world-dialog');
  if (!dialog) return;
  const serverId = /^[a-z0-9-]{1,40}$/, worldId = /^[1-9][0-9]{0,8}$/;
  const templateId = /^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$/;
  let authenticated = false, identity = null, role = null, generation = 0, selected = null;
  let loading = false, mutation = false, action = '', snapshot = null, statusKnown = false;
  let loadVersion = 0;
  let servers = new Map(), switches = [], editing = null;
  let hooks = {request:null, onBusyChange(){}, onUnauthorized(){}, refreshStatus(){}, isBlocked(){return false;}};

  function say(text, kind = 'error') {
    if (text) window.PanelNotice.show(String(text), {kind});
  }
  function active(version, id) {
    return authenticated && dialog.open && generation === version && selected === id;
  }
  function hostReady() {
    const server = servers.get(selected), plan = server && server.shutdown;
    return Boolean(statusKnown && server && server.can_start && ['stopped','ended'].includes(server.state) &&
      !server.can_stop && !(plan && ['scheduled','stopping'].includes(plan.status)));
  }
  function canManage() {
    return authenticated && hostReady() && snapshot && snapshot.can_manage === true &&
      !snapshot.pending_recovery && !loading && !mutation && !editing && !hooks.isBlocked();
  }
  function canRename() {
    return authenticated && snapshot && snapshot.can_rename === true && !snapshot.pending_recovery &&
      !loading && !mutation && !hooks.isBlocked();
  }
  function canDelete(item) {
    return role === 'admin' && canManage() && snapshot.can_delete === true &&
      item && !item.current && item.world.available === true;
  }
  function updateControls() {
    const enabled = canManage();
    $('world-create').disabled = !enabled;
    $('world-name').disabled = mutation;
    $('world-template').disabled = mutation;
    $('world-refresh').disabled = loading || mutation;
    $('world-create').textContent = mutation && action === 'create' ? '正在创建…' : '新建并切换';
    for (const item of switches) {
      item.button.disabled = !enabled || item.current || item.unavailable;
      item.button.textContent = mutation && action === item.id ? '正在切换…' : item.current ? '当前存档' : item.unavailable ? '存档文件不在主机上' : '切换到此存档';
      const isEditing = editing && editing.id === item.id;
      item.heading.hidden = Boolean(isEditing); item.editor.hidden = !isEditing;
      item.rename.hidden = Boolean(isEditing); item.remove.hidden = role !== 'admin' || Boolean(isEditing);
      item.save.hidden = item.cancel.hidden = !isEditing;
      item.rename.disabled = !canRename(); item.remove.disabled = !canDelete(item);
      item.save.disabled = !canRename(); item.cancel.disabled = mutation;
      item.input.disabled = loading || mutation;
      item.save.textContent = mutation && action === 'rename:' + item.id ? '保存中…' : '保存';
      item.remove.textContent = mutation && action === 'delete:' + item.id ? '正在备份…' : '删除';
      item.hint.hidden = role !== 'admin' || !item.current || Boolean(isEditing);
    }
    if (!selected || !dialog.open) { $('world-state').textContent = ''; $('world-state').hidden = true; return; }
    let reason = '';
    if (mutation) reason = action === 'create' ? '正在创建世界存档，请稍候…' : action.startsWith('rename:') ? '正在保存存档名称…' : action.startsWith('delete:') ? '正在备份并删除存档，请稍候…' : '正在切换世界存档，请稍候…';
    else if (loading) reason = '正在读取世界存档…';
    else if (snapshot && snapshot.pending_recovery) reason = snapshot.reason || '上次存档操作尚未完成，请关闭服务器后重新打开存档窗口。';
    else if (!statusKnown) reason = '暂时无法确认服务器状态，请刷新状态后再操作。';
    else if (!hostReady()) reason = '服务器完全关闭后，才可新建、切换或删除存档；名称仍可修改。';
    else if (snapshot && (snapshot.can_manage !== true || snapshot.pending_recovery)) reason = snapshot.reason || '存档暂不可修改，请刷新后重试。';
    else if (hooks.isBlocked()) reason = '其他服务器操作正在进行，请稍候。';
    $('world-state').textContent = reason;
    $('world-state').hidden = !reason;
  }
  function clear() {
    generation++; loadVersion++; selected = null; snapshot = null; loading = false; switches = []; editing = null;
    $('world-title').textContent = '世界存档';
    $('world-list').replaceChildren(); $('world-name').value = '';
    $('world-template').replaceChildren(); $('world-template').value = '';
    $('world-template-field').hidden = true; $('world-empty').hidden = true;
    $('world-state').textContent = ''; $('world-state').hidden = true;
    updateControls();
  }
  function close() {
    if (dialog.open) dialog.close();
    else clear();
  }
  function participantText(player) {
    const name = typeof player.name === 'string' ? player.name.slice(0,128) : '';
    const uuid = typeof player.uuid === 'string' ? player.uuid.slice(0,80) : '';
    return name || (uuid ? '未识别玩家 · ' + uuid : '未识别玩家');
  }
  function beginRename(item) {
    if (!canRename()) return;
    if (editing) cancelRename();
    editing = {id:item.id,value:String(item.world.name || '')};
    item.input.value = editing.value; updateControls();
    if (item.input.focus) { item.input.focus(); if (item.input.select) item.input.select(); }
  }
  function cancelRename() {
    if (mutation) return;
    editing = null; updateControls();
  }
  async function saveRename(item) {
    if (!canRename() || !editing || editing.id !== item.id) return;
    const name = item.input.value.trim();
    if (!name || name.length > 80 || /[\x00-\x1f\x7f]/.test(name)) {
      say('存档名称需为 1–80 个字符，不能含控制字符。'); return;
    }
    if (name === String(item.world.name || '')) { cancelRename(); return; }
    editing.value = name;
    return mutate('rename',{world_id:item.id,name});
  }
  async function deleteWorld(item) {
    if (!canDelete(item)) return;
    if (!window.confirm('确定删除存档 #' + item.id + '“' + String(item.world.name || '') + '”吗？\n完整存档将保留备份在 D:\\MinecraftServer_Backup\\worlds。')) return;
    return mutate('delete',{world_id:item.id});
  }
  function render(data) {
    if (data && data.pending_recovery === true && data.current_id === null &&
        Array.isArray(data.worlds) && data.worlds.length === 0) {
      snapshot = data; switches = []; editing = null; $('world-list').replaceChildren();
      $('world-template').replaceChildren(); $('world-template').value = '';
      $('world-template-field').hidden = true; $('world-empty').hidden = true;
      updateControls(); return;
    }
    if (!data || !Array.isArray(data.worlds) || data.worlds.length > 1000 ||
        !worldId.test(String(data.current_id || ''))) throw new Error('存档列表暂不可用，请刷新后重试。');
    const seen = new Set(), rows = [];
    for (const world of data.worlds) {
      if (!world || typeof world.id !== 'string' || !worldId.test(world.id) || seen.has(world.id) ||
          !Number.isInteger(world.number) || world.number !== Number(world.id) ||
          !Array.isArray(world.participants)) throw new Error('存档列表暂不可用，请刷新后重试。');
      seen.add(world.id); rows.push(world);
    }
    if (!seen.has(data.current_id)) throw new Error('当前存档信息不完整，请刷新后重试。');
    snapshot = data; switches = []; $('world-list').replaceChildren();
    $('world-empty').hidden = rows.length > 0;
    for (const world of rows) {
      const card = document.createElement('article'), heading = document.createElement('h3');
      const state = document.createElement('p'), label = document.createElement('p'), players = document.createElement('ul');
      const button = document.createElement('button'), current = world.id === data.current_id;
      const tools = document.createElement('div'), editor = document.createElement('div'), input = document.createElement('input'), editNumber = document.createElement('span');
      const rename = document.createElement('button'), remove = document.createElement('button'), save = document.createElement('button'), cancel = document.createElement('button'), hint = document.createElement('span');
      const unavailable = world.can_switch === false || (world.can_switch === undefined && world.available === false);
      card.className = 'world-card' + (current ? ' is-current' : '');
      heading.textContent = '存档 #' + world.number + (world.name ? ' · ' + String(world.name).slice(0,160) : '');
      state.className = 'world-meta';
      state.textContent = (current ? '当前存档' : '可切换存档') + (unavailable ? ' · 存档文件不在主机上' : world.generated ? '' : ' · 待首次开服生成');
      label.className = 'world-player-label';
      const count = Number.isInteger(world.participant_count) ? Math.max(0,world.participant_count) : world.participants.length;
      label.textContent = '参与玩家 · ' + (world.participant_count_exact === false ? '至少 ' : '') + count + ' 人'; players.className = 'world-players';
      for (const player of world.participants.slice(0,256)) {
        const item = document.createElement('li'); item.textContent = participantText(player || {}); players.append(item);
      }
      if (!world.participants.length) { const item = document.createElement('li'); item.textContent = '暂无玩家记录'; players.append(item); }
      if (world.players_truncated || world.participants.length > 256) {
        const item = document.createElement('li'); item.textContent = '仅显示部分玩家记录'; players.append(item);
      }
      button.type = 'button'; button.className = current ? 'secondary' : 'world-switch';
      tools.className = 'world-row-actions'; editor.className = 'world-name-editor'; editor.hidden = true;
      input.type = 'text'; input.maxLength = 80; input.autocomplete = 'off'; input.ariaLabel = '存档 #' + world.number + '名称';
      editNumber.className = 'world-edit-number'; editNumber.textContent = '#' + world.number;
      editor.append(input,editNumber); rename.textContent = '改名'; rename.className = cancel.className = 'secondary'; remove.className = 'world-delete';
      save.textContent = '保存'; cancel.textContent = '取消'; hint.className = 'world-action-help'; hint.textContent = '先切换后删除';
      for (const control of [rename,remove,save,cancel]) control.type = 'button';
      const item = {id:world.id,world,current,unavailable,button,heading,editor,input,rename,remove,save,cancel,hint};
      rename.onclick = () => beginRename(item); remove.onclick = () => deleteWorld(item);
      save.onclick = () => saveRename(item); cancel.onclick = cancelRename;
      input.oninput = () => { if (editing && editing.id === item.id) editing.value = input.value; };
      input.onkeydown = event => {
        if (event.key === 'Enter') { event.preventDefault(); void saveRename(item); }
        if (event.key === 'Escape' && !mutation) { event.preventDefault(); if (event.stopPropagation) event.stopPropagation(); cancelRename(); }
      };
      if (editing && editing.id === item.id) input.value = editing.value;
      button.onclick = () => changeWorld(world.id); switches.push(item);
      tools.append(rename,remove,save,cancel,hint); card.append(heading,state,label,players,editor,tools,button); $('world-list').append(card);
    }
    if (editing && !switches.some(item=>item.id===editing.id)) editing = null;
    const templates = Array.isArray(data.templates) ? data.templates : [];
    const previousTemplate = $('world-template').value;
    $('world-template').replaceChildren();
    let validTemplates = 0;
    for (const template of templates.slice(0,100)) {
      if (!template || typeof template.id !== 'string' || !templateId.test(template.id)) continue;
      const option = document.createElement('option'); option.value = template.id;
      option.textContent = String(template.name || '地图模板').slice(0,160); $('world-template').append(option); validTemplates++;
    }
    $('world-template-field').hidden = !validTemplates;
    const options = Array.from($('world-template').children);
    $('world-template').value = options.some(option => option.value === previousTemplate) ? previousTemplate : options.length ? options[0].value : '';
    updateControls();
  }
  async function refresh() {
    if (!authenticated || !dialog.open || !selected || loading || mutation || !hooks.request) return;
    const version = generation, id = selected, requestVersion = ++loadVersion;
    loading = true; updateControls();
    try {
      const data = await hooks.request('/api/servers/' + id + '/worlds');
      if (active(version,id) && requestVersion === loadVersion) render(data);
    } catch (error) {
      if (!active(version,id) || requestVersion !== loadVersion) return;
      snapshot = null;
      if (error.status === 401) { hooks.onUnauthorized(); close(); }
      say(error.message || '读取存档失败，请重试。');
    } finally {
      if (active(version,id) && requestVersion === loadVersion) { loading = false; updateControls(); }
    }
  }
  function open(id) {
    if (!authenticated || !serverId.test(id || '') || !servers.has(id) || mutation) return;
    clear(); selected = id;
    $('world-title').textContent = String(servers.get(id).name || '') + ' · 世界存档';
    if (!dialog.open) dialog.showModal();
    updateControls(); void refresh();
  }
  async function mutate(kind, payload) {
    const row = switches.find(item=>item.id===payload.world_id);
    if (!(kind === 'rename' ? canRename() : kind === 'delete' ? canDelete(row) : canManage()) || !selected || !hooks.request) return;
    const id = selected, version = generation;
    mutation = true; action = kind === 'create' ? 'create' : kind === 'switch' ? payload.world_id : kind + ':' + payload.world_id;
    hooks.onBusyChange(); updateControls();
    try {
      const data = await hooks.request('/api/servers/' + id + '/worlds/' + kind,payload,120000);
      if (!active(version,id)) return;
      say(data.message || (kind === 'create' ? '新存档已创建，下次开服将使用此存档。' : kind === 'rename' ? '存档名称已修改。' : kind === 'delete' ? '存档已删除并保留备份。' : '存档已切换，下次开服生效。'),'success');
      if (kind === 'rename') editing = null;
      $('world-name').value = '';
    } catch (error) {
      if (!active(version,id)) return;
      if (error.status === 401) { hooks.onUnauthorized(); close(); }
      say(error.timeout ? '存档操作请求超时，结果暂时未知。请刷新存档核实，勿重复提交。' : error.message || '存档操作未完成，请重试。');
    } finally {
      mutation = false; action = ''; hooks.onBusyChange();
      if (active(version,id)) { updateControls(); await refresh(); void hooks.refreshStatus(); }
    }
  }
  async function changeWorld(id) {
    if (!canManage() || !worldId.test(id || '') || id === snapshot.current_id || !switches.some(row=>row.id===id&&!row.unavailable)) return;
    if (!window.confirm('确定切换到存档 #' + id + ' 吗？\n下次开服将使用此存档。')) return;
    return mutate('switch',{world_id:id});
  }
  async function create(event) {
    if (event) event.preventDefault();
    if (!canManage()) return;
    const name = $('world-name').value.trim();
    if (name.length > 80 || /[\x00-\x1f\x7f]/.test(name)) { say('存档名称最多 80 个字符，不能含控制字符。'); return; }
    const template = $('world-template-field').hidden ? null : $('world-template').value;
    if (template !== null && !templateId.test(template)) { say('请选择有效地图模板。'); return; }
    if (!window.confirm('确定新建世界存档并切换吗？\n下次开服将使用新存档。')) return;
    return mutate('create',{name,template_id:template});
  }
  $('world-close').onclick = close;
  $('world-refresh').onclick = () => void refresh();
  $('world-form').onsubmit = create;
  dialog.onclose = clear;
  dialog.oncancel = () => clear();
  window.WorldPanel = Object.freeze({
    configure(options) { hooks = {...hooks,...options}; }, open, close, refresh,
    isBusy() { return mutation; }, updateControls,
    setAuthenticated(active,userId,userRole='user') {
      const nextRole = active && userRole === 'admin' ? 'admin' : active ? 'user' : null;
      if (authenticated !== Boolean(active) || identity !== userId || role !== nextRole) close();
      authenticated = Boolean(active); identity = active ? userId : null; role = nextRole; updateControls();
    },
    setServers(list) {
      servers = new Map((Array.isArray(list) ? list : []).map(server=>[server.id,server])); statusKnown = true;
      if (selected && !servers.has(selected)) close();
      updateControls();
    },
    setStatusUnavailable() { statusKnown = false; updateControls(); }
  });
  clear();
})();

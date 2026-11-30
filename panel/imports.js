'use strict';
(function () {
  const $ = id => document.getElementById(id);
  const MAX_UPLOAD = 10 * 1024 * 1024 * 1024;
  const DEFAULT_CHUNK = 4 * 1024 * 1024;
  const jobPattern = /^[a-f0-9]{32}$/;
  const namePattern = /^(.+?)[\s_+\-]*v?\d+(?:\.\d+)*(?:[-_][A-Za-z][A-Za-z0-9.]*)?[\s_+\-]*(?:NeoForge|Forge|Fabric|Quilt|Vanilla|原版)[\s_+\-]*v?\d+(?:\.\d+)+(?:[-_][A-Za-z][A-Za-z0-9.]*)?$/i;
  const nameError = '请按“整合包名 + 版本号 + 所用 Forge/Fabric 版本号”命名，或留空由网站自动命名。';
  const labels = {queued:'等待处理', uploading:'正在上传', analyzing:'正在检查', preparing:'正在准备服务端', testing:'正在开服测试', packaging:'制作 CurseForge 客户端下载', registering:'正在创建服务器', ready:'已加入服务器', failed:'检查未通过', interrupted:'处理已中断'};
  const controllers = new Set(), writeControllers = new Set(), notifiedReady = new Set();
  let authenticated = false, csrf = '', generation = 0, polling = null;
  let opened = false, uploading = false, detailBusy = false, detailQueued = false, selected = null;
  let submitted = false, terminal = false;
  let nameChecked = false;
  let available = true;

  function update(element, property, value) {
    if (element[property] !== value) element[property] = value;
  }
  function attribute(element, name, value) {
    const previous = element.getAttribute(name);
    if (value === null) { if (previous !== null) element.removeAttribute(name); }
    else if (previous !== String(value)) element.setAttribute(name, String(value));
  }

  function validProjectName(value) {
    const original = value.trim();
    if (!original) return true;
    if (original.length > 80) return false;
    const normalized = original.replace(/[\x00-\x1f\\/:*?"<>|%&^!]/g, '_').replace(/^[ .]+|[ .]+$/g, '');
    const match = namePattern.exec(normalized);
    return Boolean(match && /\p{L}/u.test(match[1]));
  }
  function nameWarning(invalid) {
    update($('import-name-rule'), 'className', 'import-name-note' + (invalid ? ' is-invalid' : ''));
    attribute($('import-name'), 'aria-invalid', String(invalid));
  }
  function checkName() {
    nameChecked = true;
    const valid = validProjectName($('import-name').value);
    nameWarning(!valid);
    return valid;
  }

  function publicText(value) {
    return String(value == null ? '' : value)
      .replace(/[A-Za-z]:[\\/][^\r\n"<>]+/g, '[本机路径已隐藏]')
      .replace(/\/(?:Users|home|tmp|srv|var|opt|mnt)\/[^\s"'<>]+/g, '[本机路径已隐藏]');
  }
  function say(value, options = {}) {
    update($('import-message'), 'textContent', ''); update($('import-message'), 'hidden', true);
    if (value) window.PanelNotice.show(publicText(value),options);
  }
  const observedJobs = new Set(), notifiedTerminal = new Set();
  function size(bytes) { return bytes >= 1024 ** 3 ? (bytes / 1024 ** 3).toFixed(2) + ' GB' : (bytes / 1024 ** 2).toFixed(1) + ' MB'; }
  function downloadLink(element, metadata, serverId) {
    const prefix = '/api/downloads/';
    const valid = /^[a-z0-9-]{1,40}$/.test(serverId || '') && metadata &&
      metadata.download_url === prefix + serverId && Number.isFinite(metadata.size) && metadata.size > 0;
    if (valid) {
      attribute(element, 'href', metadata.download_url); attribute(element, 'download', '');
      update(element, 'textContent', '下载客户端 · CurseForge · ' + size(metadata.size));
      update(element, 'title', publicText(metadata.name || '') + (metadata.version ? ' ' + publicText(metadata.version) : ''));
      attribute(element, 'aria-disabled', null);
    } else {
      attribute(element, 'href', null); attribute(element, 'download', null);
      attribute(element, 'aria-disabled', 'true'); update(element, 'title', '');
      update(element, 'textContent', '客户端下载暂不可用');
    }
    return Boolean(valid);
  }
  function clearDownloads() {
    update($('import-detail-downloads'), 'hidden', true);
    downloadLink($('import-client-download'), null, '');
    update($('import-download-info'), 'textContent', '');
  }
  function clearDiagnosis() {
    update($('import-diagnosis'), 'hidden', true);
    for (const id of ['import-diagnosis-title','import-diagnosis-summary','import-diagnosis-mod','import-diagnosis-details','import-diagnosis-repairs']) {
      update($(id), 'textContent', ''); update($(id), 'hidden', true);
    }
    const suggestions = $('import-diagnosis-suggestions');
    if (suggestions.children.length) suggestions.replaceChildren();
    update(suggestions, 'hidden', true);
  }
  function renderDiagnosis(job) {
    const diagnosis = job.diagnosis;
    if (!diagnosis || typeof diagnosis !== 'object' || Array.isArray(diagnosis)) { clearDiagnosis(); return; }
    const text = (value, limit) => typeof value === 'string' ?
      publicText(value.slice(0,limit*4)).replace(/[\x00-\x08\x0b-\x1f\x7f]/g,'').trim().slice(0,limit) : '';
    const values = [
      ['import-diagnosis-title', text(diagnosis.title,120)],
      ['import-diagnosis-summary', text(diagnosis.summary,800)],
      ['import-diagnosis-mod', text(diagnosis.mod,120)],
      ['import-diagnosis-details', text(diagnosis.details,2400)]
    ];
    let visible = false;
    for (const [id, value] of values) {
      update($(id), 'textContent', id === 'import-diagnosis-mod' && value ? '相关模组：' + value : value);
      update($(id), 'hidden', !value); visible = visible || Boolean(value);
    }
    const suggestions = (Array.isArray(diagnosis.suggestions) ? diagnosis.suggestions.slice(0,8) : []).map(value => text(value,400)).filter(Boolean);
    const list = $('import-diagnosis-suggestions');
    if (list.children.length !== suggestions.length || suggestions.some((value,index) => list.children[index].textContent !== value)) {
      const items = suggestions.map(value => { const item = document.createElement('li'); item.textContent = value; return item; });
      list.replaceChildren(...items);
    }
    update(list, 'hidden', !suggestions.length); visible = visible || suggestions.length > 0;
    const attempts = job.repair_attempts;
    const repaired = Number.isSafeInteger(attempts) && attempts > 0 && attempts <= 5;
    update($('import-diagnosis-repairs'), 'textContent', repaired ? '已执行自动修复复测 ' + attempts + ' 次' : '');
    update($('import-diagnosis-repairs'), 'hidden', !repaired);
    update($('import-diagnosis'), 'hidden', !visible);
  }
  function stale(version) { return version !== generation || !authenticated; }
  function importDisabled() { const error = new Error('Service Unavailable'); error.status = 503; error.code = 'import_disabled'; return error; }
  function resetUploadControls() {
    update($('import-open'), 'disabled', !authenticated || !available);
    update($('import-unavailable'), 'textContent', 'Service Unavailable');
    update($('import-unavailable'), 'hidden', !authenticated || available);
    update($('import-submit'), 'disabled', uploading || !available);
    update($('import-close'), 'disabled', uploading);
    for (const id of ['import-file','import-kind','import-name','import-eula']) update($(id), 'disabled', uploading || !available);
  }
  function setAvailability(value) {
    available = value === true;
    if (!available) for (const controller of writeControllers) controller.abort();
    resetUploadControls();
  }

  async function api(path, body, options = {}) {
    if (!authenticated) { const error = new Error('请先登录'); error.status = 401; throw error; }
    if (body !== undefined && !available) throw importDisabled();
    const version = generation, controller = new AbortController();
    controllers.add(controller);
    const timeout = setTimeout(() => controller.abort(), options.binary ? 30000 : 10000);
    const request = {credentials:'same-origin', cache:'no-store', signal:controller.signal};
    if (body !== undefined) {
      writeControllers.add(controller);
      request.method = 'POST';
      request.headers = {'X-CSRF-Token':csrf, 'Content-Type':options.binary ? 'application/octet-stream' : 'application/json'};
      if (options.binary) request.headers['X-Upload-Offset'] = String(options.offset);
      request.body = options.binary ? body : JSON.stringify(body);
    }
    try {
      const response = await fetch(path, request), data = await response.json();
      if (stale(version)) { const error = new Error('登录状态已变化'); error.stale = true; throw error; }
      if (!response.ok) {
        const error = new Error(publicText(data.error || data.message || '导入请求失败'));
        error.status = response.status; error.code = data.code;
        if (error.code === 'import_disabled') setAvailability(false);
        throw error;
      }
      return data;
    } catch (error) {
      if (controller.signal.aborted) {
        if (!stale(version) && body !== undefined && !available) throw importDisabled();
        const aborted = new Error(stale(version) ? '操作已停止' : '请求超时，任务状态可能已更新，请刷新查看。');
        aborted.stale = stale(version); aborted.timeout = !aborted.stale; throw aborted;
      }
      throw error;
    } finally { clearTimeout(timeout); controllers.delete(controller); writeControllers.delete(controller); }
  }

  function stopPolling() {
    if (polling !== null) clearInterval(polling);
    polling = null;
  }
  function startPolling() {
    if (polling !== null || !authenticated || !opened || !selected || !submitted || terminal) return;
    polling = setInterval(() => { if (!document.hidden) void refreshDetail(); }, 3000);
  }
  function renderJob(job) {
    if (!opened || !job || job.id !== selected || !jobPattern.test(job.id || '')) return;
    terminal = ['ready','failed','interrupted'].includes(job.status);
    if (terminal) {
      stopPolling();
      const key = job.id + ':' + job.status;
      if (observedJobs.has(job.id) && !notifiedTerminal.has(key)) {
        notifiedTerminal.add(key);
        say((job.name || job.filename || '整合包') + '：' + (job.message || (job.status === 'ready' ? '服务器已创建。' : '导入未完成，请查看测试日志。')), {key:'import-terminal:' + key,kind:job.status === 'ready' ? 'success' : 'error'});
      }
    } else observedJobs.add(job.id);
    if (job.status === 'ready' && !notifiedReady.has(job.id)) {
      notifiedReady.add(job.id);
      if (typeof window.refreshStatus === 'function') void window.refreshStatus(true);
    }
  }

  function renderDetail(job) {
    if (!opened || !job || job.id !== selected) return;
    update($('import-detail'), 'hidden', false);
    update($('import-detail-title'), 'textContent', publicText(job.name || job.filename || '整合包导入'));
    update($('import-detail-stage'), 'textContent', (labels[job.status] || '处理中') +
      (job.stage && job.stage !== job.status ? ' · ' + (labels[job.stage] || publicText(job.stage)) : ''));
    const analysis = job.analysis || {}, parts = [];
    if (analysis.source_format) parts.push('来源 ' + publicText(analysis.source_format));
    if (analysis.minecraft) parts.push('Minecraft ' + publicText(analysis.minecraft));
    if (analysis.loader_kind) parts.push(publicText(analysis.loader_kind) + (analysis.loader_version ? ' ' + publicText(analysis.loader_version) : ''));
    const removed = analysis.removed_client_mods;
    if (removed !== undefined) parts.push('已排除客户端专用模组 ' + (Array.isArray(removed) ? removed.length : Number(removed) || 0) + ' 个');
    if (Array.isArray(analysis.compatibility_fixes) && analysis.compatibility_fixes.length) {
      parts.push('已应用兼容修复 ' + analysis.compatibility_fixes.length + ' 项');
    }
    update($('import-detail-analysis'), 'textContent', parts.join(' · '));
    renderDiagnosis(job);
    const result = job.result;
    update($('import-detail-result'), 'textContent', job.status === 'ready' && result ?
      publicText(result.name || job.name) + ' · 游戏端口 ' + result.port + ' · RCON ' + result.rcon_port : '');
    if (job.status === 'ready' && result) {
      const clientReady = downloadLink($('import-client-download'), result.client, result.id);
      update($('import-detail-downloads'), 'hidden', false);
      update($('import-download-info'), 'textContent', clientReady ?
        '将客户端 ZIP 导入 CurseForge。客户端包已检查结构与版本信息，实际客户端启动仍需在你的电脑上验证；服务端仅在主机部署，不提供下载。' :
        '配套下载尚未就绪；若包内只有配置或模组、缺少所需信息，请查看任务失败原因与日志。');
    } else clearDownloads();
    const pane = $('import-log'), top = pane.scrollTop, atEnd = pane.scrollHeight - pane.clientHeight - top < 48;
    const text = publicText(job.log_tail || '暂无检查或测试日志。');
    if (pane.textContent !== text) { pane.textContent = text; update(pane, 'scrollTop', atEnd ? pane.scrollHeight : top); }
  }

  async function refreshDetail(force = false) {
    if (!authenticated || !opened || !selected || uploading) return;
    if (detailBusy) { if (force) detailQueued = true; return; }
    detailBusy = true;
    if (force) update($('import-refresh'), 'disabled', true);
    const id = selected, version = generation;
    try {
      const data = await api('/api/imports/' + id);
      if (stale(version) || id !== selected) return;
      if (!data.job || data.job.id !== id) throw new Error('服务器返回的任务编号不正确。');
      window.PanelNotice.forget('import-detail-error:' + id);
      renderJob(data.job); renderDetail(data.job);
    } catch (error) {
      if (stale(version) || id !== selected || error.stale) return;
      if (error.status === 401) { setAuthenticated(false); say('登录已过期，请重新登录。'); } else say(error.message,{key:'import-detail-error:' + id,kind:'error'});
    } finally {
      if (version === generation) {
        detailBusy = false;
        if (force) update($('import-refresh'), 'disabled', false);
        if (detailQueued) { detailQueued = false; void refreshDetail(true); }
      }
    }
  }

  function resetTask() {
    generation++; stopPolling();
    for (const controller of controllers) controller.abort();
    controllers.clear(); writeControllers.clear();
    detailBusy = false; detailQueued = false; selected = null; submitted = false; terminal = false;
    observedJobs.clear(); notifiedTerminal.clear(); notifiedReady.clear();
    for (const id of ['import-log','import-detail-title','import-detail-stage','import-detail-analysis','import-detail-result']) $(id).textContent = '';
    $('import-upload').hidden = true; $('import-progress').value = 0; $('import-upload-label').textContent = '';
    $('import-detail').hidden = true; $('import-refresh').hidden = true; $('import-refresh').disabled = false;
    clearDownloads(); clearDiagnosis(); say('');
    $('import-dialog').removeAttribute('data-task'); $('import-dialog').scrollTop = 0;
    $('import-form').hidden = false;
  }
  function resetForm() {
    $('import-file').value = ''; $('import-name').value = ''; $('import-kind').value = 'auto'; $('import-eula').checked = false;
    nameChecked = false; nameWarning(false);
  }
  function open() {
    if (!authenticated || !available) return false;
    if (opened) return true;
    resetTask(); resetForm(); uploading = false; resetUploadControls(); window.PanelNotice.clear();
    opened = true; $('import-dialog').showModal();
    return true;
  }
  function close(force = false) {
    if (uploading && !force) {
      say('文件正在上传，请等待提交完成后再关闭窗口。');
      return false;
    }
    if (!opened) return true;
    opened = false; resetTask(); resetForm(); uploading = false; resetUploadControls(); window.PanelNotice.clear();
    if ($('import-dialog').open) $('import-dialog').close();
    return true;
  }

  async function upload(event) {
    event.preventDefault();
    if (!authenticated || !opened || uploading) return;
    if (!available) return say('Service Unavailable',{kind:'error'});
    const file = $('import-file').files && $('import-file').files[0], name = $('import-name').value.trim(), kind = $('import-kind').value;
    if (!file) return say('请选择整合包文件。');
    if (!/\.(zip|mrpack|7z|rar|tar|tar\.gz|tgz)$/i.test(file.name)) return say('请选择 ZIP、MRPACK、7Z、RAR、TAR、TAR.GZ 或 TGZ 文件。');
    if (!Number.isSafeInteger(file.size) || file.size <= 0 || file.size > MAX_UPLOAD) return say('文件大小需大于 0 且不超过 10 GB。');
    if (!$('import-eula').checked) return say('请先确认 Minecraft EULA 和安装测试授权。');
    if (!['auto','server','client'].includes(kind)) return say('请选择有效的整合包类型。');
    if (!checkName()) return say(nameError);
    resetTask();
    const version = generation;
    uploading = true; resetUploadControls(); say('正在创建导入任务…');
    $('import-upload').hidden = false; $('import-progress').value = 0;
    $('import-upload-label').textContent = '0% · 0 MB / ' + size(file.size);
    try {
      const created = await api('/api/imports', {filename:file.name, size:file.size, kind, name, accept_eula:true});
      if (stale(version)) return;
      const job = created.job;
      if (!job || !jobPattern.test(job.id || '')) throw new Error('服务器返回的任务编号不正确。');
      const chunkSize = created.chunk_size || DEFAULT_CHUNK;
      if (!Number.isSafeInteger(chunkSize) || chunkSize < 65536 || chunkSize > 8 * 1024 * 1024) throw new Error('服务器返回的上传分块大小不正确。');
      selected = job.id; renderJob(job); renderDetail(job); $('import-refresh').hidden = false;
      $('import-form').hidden = true; $('import-dialog').setAttribute('data-task','true'); $('import-dialog').scrollTop = 0;
      for (let offset = 0; offset < file.size;) {
        if (stale(version)) return;
        const end = Math.min(offset + chunkSize, file.size), chunk = file.slice(offset, end);
        const data = await api('/api/imports/' + job.id + '/upload', chunk, {binary:true, offset});
        if (stale(version)) return;
        const accepted = data.uploaded === undefined ? data.job && data.job.uploaded : data.uploaded;
        if (accepted !== end) throw new Error('上传进度不一致，请刷新任务查看状态。');
        offset = end;
        const percent = Math.floor(offset / file.size * 100);
        $('import-progress').value = percent;
        $('import-upload-label').textContent = percent + '% · ' + size(offset) + ' / ' + size(file.size);
        if (data.job) { renderJob(data.job); renderDetail(data.job); }
      }
      $('import-upload').hidden = true;
      submitted = true;
      say('上传完成，正在提交检查与开服测试…');
      const started = await api('/api/imports/' + job.id + '/start', {});
      if (stale(version)) return;
      if (started.job) { renderJob(started.job); renderDetail(started.job); }
      say('已开始检查。通过测试后，服务器会自动加入列表。');
      $('import-file').value = '';

    } catch (error) {
      if (stale(version) || error.stale) return;
      if (error.code === 'invalid_project_name') { nameChecked = true; nameWarning(true); }
      if (error.status === 401) setAuthenticated(false);
      else if (error.code === 'import_disabled') { setAvailability(false); say('Service Unavailable',{kind:'error'}); }
      else say(error.message + ' 不会自动重复提交，请刷新任务确认处理状态。');
    } finally {
      if (version === generation) {
        uploading = false; resetUploadControls();
        if (submitted) { startPolling(); void refreshDetail(); }
      }
    }
  }

  function setAuthenticated(active) {
    active = Boolean(active);
    if (active === authenticated) return;
    authenticated = active;
    $('import-panel').hidden = !active;
    window.PanelNotice.clearScope();
    if (!active) {
      close(true); resetTask(); resetForm(); csrf = ''; uploading = false; resetUploadControls();
    }
    resetUploadControls();
  }

  $('import-form').onsubmit = upload;
  $('import-name').oninput = () => {
    if (!nameChecked) return;
    const wasInvalid = $('import-name-rule').className.includes('is-invalid');
    if (checkName() && wasInvalid) say('');
  };
  nameWarning(false);
  clearDownloads();
  resetTask();
  $('import-open').onclick = open;
  $('import-close').onclick = () => close();
  $('import-dialog').oncancel = event => { event.preventDefault(); close(); };
  $('import-dialog').onclose = () => { if (!$('import-dialog').open && opened) close(true); };
  $('import-refresh').onclick = () => refreshDetail(true);
  document.addEventListener('visibilitychange', () => { if (authenticated && opened && selected && !terminal && !document.hidden) void refreshDetail(); });
  window.ImportPanel = Object.freeze({setAuthenticated, setAvailability, open, close, setCsrf(value) { csrf = typeof value === 'string' ? value : ''; }});
})();

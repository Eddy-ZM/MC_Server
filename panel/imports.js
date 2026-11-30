'use strict';
(function () {
  const $ = id => document.getElementById(id);
  const MAX_UPLOAD = 10 * 1024 * 1024 * 1024;
  const DEFAULT_CHUNK = 4 * 1024 * 1024;
  const jobPattern = /^[a-f0-9]{32}$/;
  const namePattern = /^(.+?)[\s_+\-]*v?\d+(?:\.\d+)*(?:[-_][A-Za-z][A-Za-z0-9.]*)?[\s_+\-]*(?:NeoForge|Forge|Fabric|Quilt|Vanilla|原版)[\s_+\-]*v?\d+(?:\.\d+)+(?:[-_][A-Za-z][A-Za-z0-9.]*)?$/i;
  const nameError = '请按“整合包名 + 版本号 + 所用 Forge/Fabric 版本号”命名，或留空由网站自动命名。';
  const labels = {queued:'等待处理', uploading:'正在上传', analyzing:'正在检查', preparing:'正在准备服务端', testing:'正在开服测试', packaging:'制作 CurseForge 客户端下载', registering:'正在创建服务器', ready:'已加入服务器', failed:'检查未通过', interrupted:'处理已中断'};
  const controllers = new Set(), rows = new Map(), notifiedReady = new Set();
  let authenticated = false, csrf = '', generation = 0, polling = null;
  let uploading = false, pollBusy = false, detailBusy = false, detailQueued = false, selected = null;
  let nameChecked = false;

  function validProjectName(value) {
    const original = value.trim();
    if (!original) return true;
    if (original.length > 80) return false;
    const normalized = original.replace(/[\x00-\x1f\\/:*?"<>|%&^!]/g, '_').replace(/^[ .]+|[ .]+$/g, '');
    const match = namePattern.exec(normalized);
    return Boolean(match && /\p{L}/u.test(match[1]));
  }
  function nameWarning(invalid) {
    $('import-name-rule').className = 'import-name-note' + (invalid ? ' is-invalid' : '');
    $('import-name').setAttribute('aria-invalid', String(invalid));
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
    $('import-message').textContent = ''; $('import-message').hidden = true;
    if (value) window.PanelNotice.show(publicText(value),options);
  }
  const observedJobs = new Set(), notifiedTerminal = new Set();
  function size(bytes) { return bytes >= 1024 ** 3 ? (bytes / 1024 ** 3).toFixed(2) + ' GB' : (bytes / 1024 ** 2).toFixed(1) + ' MB'; }
  function downloadLink(element, metadata, serverId) {
    const prefix = '/api/downloads/';
    const valid = /^[a-z0-9-]{1,40}$/.test(serverId || '') && metadata &&
      metadata.download_url === prefix + serverId && Number.isFinite(metadata.size) && metadata.size > 0;
    if (valid) {
      element.href = metadata.download_url; element.download = '';
      element.textContent = '下载客户端 · CurseForge · ' + size(metadata.size);
      element.title = publicText(metadata.name || '') + (metadata.version ? ' ' + publicText(metadata.version) : '');
      element.removeAttribute('aria-disabled');
    } else {
      element.removeAttribute('href'); element.removeAttribute('download');
      element.setAttribute('aria-disabled', 'true'); element.title = '';
      element.textContent = '客户端下载暂不可用';
    }
    return Boolean(valid);
  }
  function clearDownloads() {
    $('import-detail-downloads').hidden = true;
    downloadLink($('import-client-download'), null, '');
    $('import-download-info').textContent = '';
  }
  function stale(version) { return version !== generation || !authenticated; }
  function resetUploadControls() {
    $('import-submit').disabled = uploading;
    for (const id of ['import-file','import-kind','import-name','import-eula']) $(id).disabled = uploading;
  }

  async function api(path, body, options = {}) {
    if (!authenticated) { const error = new Error('请先登录'); error.status = 401; throw error; }
    const version = generation, controller = new AbortController();
    controllers.add(controller);
    const timeout = setTimeout(() => controller.abort(), options.binary ? 30000 : 10000);
    const request = {credentials:'same-origin', cache:'no-store', signal:controller.signal};
    if (body !== undefined) {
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
        error.status = response.status; error.code = data.code; throw error;
      }
      return data;
    } catch (error) {
      if (controller.signal.aborted) {
        const aborted = new Error(stale(version) ? '操作已停止' : '请求超时，任务状态可能已更新，请刷新查看。');
        aborted.stale = stale(version); aborted.timeout = !aborted.stale; throw aborted;
      }
      throw error;
    } finally { clearTimeout(timeout); controllers.delete(controller); }
  }

  function renderJob(job) {
    if (!job || !jobPattern.test(job.id || '')) return;
    let row = rows.get(job.id);
    if (!row) {
      const button = document.createElement('button'), name = document.createElement('span'), state = document.createElement('span');
      button.type = 'button'; button.className = 'import-job'; name.className = 'import-job-name'; state.className = 'import-job-state';
      button.append(name,state); $('import-jobs').append(button);
      row = {button,name,state,job}; rows.set(job.id,row);
      button.onclick = () => selectJob(job.id);
    }
    if (['ready','failed','interrupted'].includes(job.status)) {
      const key = job.id + ':' + job.status;
      if (observedJobs.has(job.id) && !notifiedTerminal.has(key)) {
        notifiedTerminal.add(key);
        say((job.name || job.filename || '整合包') + '：' + (job.message || (job.status === 'ready' ? '服务器已创建。' : '导入未完成，请查看测试日志。')), {key:'import-terminal:' + key,kind:job.status === 'ready' ? 'success' : 'error'});
      }
    } else observedJobs.add(job.id);
    row.job = job; row.name.textContent = publicText(job.name || job.filename || '整合包导入');
    row.state.textContent = labels[job.stage] || labels[job.status] || '处理中';
    row.button.setAttribute('aria-current', String(selected === job.id));
    if (job.status === 'ready' && !notifiedReady.has(job.id)) {
      notifiedReady.add(job.id);
      if (typeof window.refreshStatus === 'function') void window.refreshStatus(true);
    }
  }

  function renderDetail(job) {
    if (!job || job.id !== selected) return;
    $('import-detail').hidden = false;
    $('import-detail-title').textContent = publicText(job.name || job.filename || '整合包导入');
    $('import-detail-stage').textContent = (labels[job.status] || '处理中') +
      (job.stage && job.stage !== job.status ? ' · ' + (labels[job.stage] || publicText(job.stage)) : '');
    const analysis = job.analysis || {}, parts = [];
    if (analysis.source_format) parts.push('来源 ' + publicText(analysis.source_format));
    if (analysis.minecraft) parts.push('Minecraft ' + publicText(analysis.minecraft));
    if (analysis.loader_kind) parts.push(publicText(analysis.loader_kind) + (analysis.loader_version ? ' ' + publicText(analysis.loader_version) : ''));
    const removed = analysis.removed_client_mods;
    if (removed !== undefined) parts.push('已排除客户端专用模组 ' + (Array.isArray(removed) ? removed.length : Number(removed) || 0) + ' 个');
    $('import-detail-analysis').textContent = parts.join(' · ');
    const result = job.result;
    $('import-detail-result').textContent = job.status === 'ready' && result ?
      publicText(result.name || job.name) + ' · 游戏端口 ' + result.port + ' · RCON ' + result.rcon_port : '';
    if (job.status === 'ready' && result) {
      const clientReady = downloadLink($('import-client-download'), result.client, result.id);
      $('import-detail-downloads').hidden = false;
      $('import-download-info').textContent = clientReady ?
        '将客户端 ZIP 导入 CurseForge。客户端包已检查结构与版本信息，实际客户端启动仍需在你的电脑上验证；服务端仅在主机部署，不提供下载。' :
        '配套下载尚未就绪；若包内只有配置或模组、缺少所需信息，请查看任务失败原因与日志。';
    } else clearDownloads();
    const pane = $('import-log'), top = pane.scrollTop, atEnd = pane.scrollHeight - pane.clientHeight - top < 48;
    const text = publicText(job.log_tail || '暂无检查或测试日志。');
    if (pane.textContent !== text) { pane.textContent = text; pane.scrollTop = atEnd ? pane.scrollHeight : top; }
  }

  function selectJob(id) {
    if (!authenticated || !jobPattern.test(id)) return;
    selected = id;
    for (const [key,row] of rows) row.button.setAttribute('aria-current', String(key === id));
    $('import-detail').hidden = false; $('import-log').textContent = '正在读取任务…';
    const row = rows.get(id); if (row) renderDetail(row.job);
    void refreshDetail(true);
  }

  async function refreshDetail(force = false) {
    if (!authenticated || !selected) return;
    if (detailBusy) { if (force) detailQueued = true; return; }
    detailBusy = true;
    const id = selected, version = generation;
    try {
      const data = await api('/api/imports/' + id);
      if (stale(version) || id !== selected) return;
      window.PanelNotice.forget('import-detail-error:' + id);
      renderJob(data.job); renderDetail(data.job);
    } catch (error) {
      if (stale(version) || id !== selected || error.stale) return;
      if (error.status === 401) { setAuthenticated(false); say('登录已过期，请重新登录。'); } else say(error.message,{key:'import-detail-error:' + id,kind:'error'});
    } finally {
      if (version === generation) {
        detailBusy = false;
        if (detailQueued) { detailQueued = false; void refreshDetail(); }
      }
    }
  }

  async function refreshJobs() {
    if (!authenticated || pollBusy) return;
    const version = generation;
    pollBusy = true; $('import-refresh').disabled = true;
    try {
      const data = await api('/api/imports');
      if (stale(version)) return;
      window.PanelNotice.forget('import-list-error');
      const jobs = Array.isArray(data.jobs) ? data.jobs : [], valid = new Set();
      for (const job of jobs) { if (job && jobPattern.test(job.id || '')) { valid.add(job.id); renderJob(job); } }
      for (const [id,row] of rows) if (!valid.has(id)) { row.button.remove(); rows.delete(id); }
      $('import-empty').hidden = rows.size > 0;
      if (selected && !valid.has(selected) && !uploading) { selected = null; $('import-detail').hidden = true; $('import-log').textContent = ''; clearDownloads(); }
      if (!selected && rows.size) selectJob(rows.keys().next().value);
      else if (selected) void refreshDetail();
    } catch (error) {
      if (stale(version) || error.stale) return;
      if (error.status === 401) { setAuthenticated(false); say('登录已过期，请重新登录。'); } else say(error.message,{key:'import-list-error',kind:'error'});
    } finally { if (version === generation) { pollBusy = false; $('import-refresh').disabled = false; } }
  }

  async function upload(event) {
    event.preventDefault();
    if (!authenticated || uploading) return;
    const file = $('import-file').files && $('import-file').files[0], name = $('import-name').value.trim(), kind = $('import-kind').value;
    if (!file) return say('请选择整合包文件。');
    if (!/\.(zip|mrpack|7z|rar|tar|tar\.gz|tgz)$/i.test(file.name)) return say('请选择 ZIP、MRPACK、7Z、RAR、TAR、TAR.GZ 或 TGZ 文件。');
    if (!Number.isSafeInteger(file.size) || file.size <= 0 || file.size > MAX_UPLOAD) return say('文件大小需大于 0 且不超过 10 GB。');
    if (!$('import-eula').checked) return say('请先确认 Minecraft EULA 和安装测试授权。');
    if (!['auto','server','client'].includes(kind)) return say('请选择有效的整合包类型。');
    if (!checkName()) return say(nameError);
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
      selected = job.id; renderJob(job); renderDetail(job); $('import-empty').hidden = true;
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
      say('上传完成，正在提交检查与开服测试…');
      const started = await api('/api/imports/' + job.id + '/start', {});
      if (stale(version)) return;
      if (started.job) { renderJob(started.job); renderDetail(started.job); }
      say('已开始检查。通过测试后，服务器会自动加入列表。');
      $('import-file').value = '';
      void refreshJobs();
    } catch (error) {
      if (stale(version) || error.stale) return;
      if (error.code === 'invalid_project_name') { nameChecked = true; nameWarning(true); }
      if (error.status === 401) setAuthenticated(false);
      else say(error.message + ' 不会自动重复提交，请刷新任务确认处理状态。');
    } finally { if (version === generation) { uploading = false; resetUploadControls(); } }
  }

  function setAuthenticated(active) {
    active = Boolean(active);
    if (active === authenticated) return;
    authenticated = active; generation++;
    $('import-panel').hidden = !active;
    window.PanelNotice.clearScope();
    if (active) {
      polling = setInterval(() => { if (!document.hidden) void refreshJobs(); }, 3000);
      void refreshJobs();
    } else {
      if (polling !== null) clearInterval(polling);
      polling = null;
      for (const controller of controllers) controller.abort();
      controllers.clear(); csrf = ''; uploading = false; pollBusy = false; detailBusy = false; detailQueued = false; selected = null;
      rows.clear(); notifiedReady.clear(); observedJobs.clear(); notifiedTerminal.clear(); $('import-jobs').replaceChildren();
      $('import-file').value = ''; $('import-name').value = ''; $('import-eula').checked = false;
      nameChecked = false; nameWarning(false);
      $('import-log').textContent = ''; $('import-detail-title').textContent = ''; $('import-detail-stage').textContent = '';
      $('import-detail-analysis').textContent = ''; $('import-detail-result').textContent = ''; say('');
      clearDownloads();
      $('import-upload').hidden = true; $('import-detail').hidden = true; $('import-empty').hidden = false;
      $('import-refresh').disabled = false; resetUploadControls();
    }
  }

  $('import-form').onsubmit = upload;
  $('import-name').oninput = () => {
    if (!nameChecked) return;
    const wasInvalid = $('import-name-rule').className.includes('is-invalid');
    if (checkName() && wasInvalid) say('');
  };
  nameWarning(false);
  clearDownloads();
  $('import-refresh').onclick = () => refreshJobs();
  document.addEventListener('visibilitychange', () => { if (authenticated && !document.hidden) void refreshJobs(); });
  window.ImportPanel = Object.freeze({setAuthenticated, setCsrf(value) { csrf = typeof value === 'string' ? value : ''; }});
})();

'use strict';
(function () {
  const $ = id => document.getElementById(id);
  const overlay = $('page-loading'), content = $('page-content');
  const pending = new Set();
  let sequence = 0, booting = true, failed = false, watchdog = null;
  let retry = null, previousFocus = null, previousOverflow = null;

  function show() {
    if (overlay.hidden) previousFocus = document.activeElement;
    overlay.hidden = false;
    content.inert = true;
    content.setAttribute('inert', '');
    content.setAttribute('aria-busy', 'true');
    if (document.documentElement && previousOverflow === null) {
      previousOverflow = document.documentElement.style.overflow;
      document.documentElement.style.overflow = 'hidden';
    }
  }
  function hide() {
    overlay.hidden = true;
    content.inert = false;
    content.removeAttribute('inert');
    content.setAttribute('aria-busy', 'false');
    if (document.documentElement && previousOverflow !== null) {
      document.documentElement.style.overflow = previousOverflow;
      previousOverflow = null;
    }
    if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
    previousFocus = null;
  }
  function clearWatchdog() {
    clearTimeout(watchdog); watchdog = null;
  }
  function fail(text, action) {
    failed = true; clearWatchdog(); show();
    $('loading-spinner').hidden = true;
    $('loading-title').textContent = '加载遇到问题';
    $('loading-detail').textContent = text || '连接暂时不可用，请检查 Tailscale 后重试。';
    retry = typeof action === 'function' ? action : () => window.location.reload();
    $('loading-retry').hidden = false;
    $('loading-dismiss').hidden = false;
    if (typeof $('loading-retry').focus === 'function') $('loading-retry').focus();
  }
  function armWatchdog(milliseconds) {
    clearWatchdog();
    watchdog = setTimeout(() => fail('加载时间较长，请检查 Tailscale 连接后重试。'), milliseconds);
  }
  function begin(text) {
    const needsWatchdog = !pending.size || failed;
    const token = ++sequence;
    pending.add(token); failed = false; retry = null;
    show();
    $('loading-spinner').hidden = false;
    $('loading-title').textContent = text || '正在加载…';
    $('loading-detail').textContent = '请稍候，加载完成后会自动进入页面。';
    $('loading-retry').hidden = true;
    $('loading-dismiss').hidden = true;
    if (needsWatchdog) armWatchdog(30000);
    return token;
  }
  function end(token) {
    if (!pending.delete(token)) return;
    if (!pending.size && !booting && !failed) { clearWatchdog(); hide(); }
  }
  function finishBoot() {
    booting = false;
    if (!pending.size && !failed) { clearWatchdog(); hide(); }
  }
  function dismiss() {
    pending.clear(); booting = false; failed = false; retry = null;
    clearWatchdog(); hide();
  }
  $('loading-dismiss').onclick = dismiss;
  $('loading-retry').onclick = () => {
    const action = retry;
    if (!action) return;
    dismiss();
    action();
  };
  window.PageLoading = Object.freeze({begin, end, finishBoot, fail, dismiss});
  show(); armWatchdog(15000);
})();

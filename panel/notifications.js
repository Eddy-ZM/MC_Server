(function (window, document) {
  'use strict';

  const seen = new Set();
  let timer = null;
  let generation = 0;

  function nodes() {
    if (!document || typeof document.getElementById !== 'function') return {};
    return {
      banner: document.getElementById('notice-banner'),
      title: document.getElementById('notice-title'),
      text: document.getElementById('notice-text'),
      retry: document.getElementById('notice-retry')
    };
  }

  function moveToVisibleHost(banner) {
    if (!banner || !document) return;
    const dialog = typeof document.querySelector === 'function'
      ? document.querySelector('dialog[open]') : null;
    const host = dialog || document.body;
    if (host && host !== banner && host !== banner.parentNode && typeof host.appendChild === 'function') {
      host.appendChild(banner);
    }
  }

  function clear() {
    generation += 1;
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    const { banner, title, text, retry } = nodes();
    if (banner) banner.hidden = true;
    if (title) {
      title.textContent = '';
      title.hidden = true;
    }
    if (text) text.textContent = '';
    if (retry) { retry.hidden = true; retry.onclick = null; }
  }

  function show(value, options = {}) {
    const message = value == null ? '' : String(value);
    if (!message.trim()) {
      clear();
      return;
    }
    options = options && typeof options === 'object' ? options : {};
    const key = options.key == null ? null : String(options.key);
    if (key !== null && seen.has(key)) return;
    const { banner, title, text, retry } = nodes();
    if (!banner || !text) return;
    clear();
    if (key !== null) seen.add(key);
    text.textContent = message;
    if (title) {
      title.textContent = options.title == null ? '' : String(options.title);
      title.hidden = !title.textContent;
    }
    if (retry && typeof options.action === 'function') {
      retry.hidden = false;
      retry.onclick = () => { const action = options.action; clear(); action(); };
    }
    const kind = ['info', 'success', 'error', 'warning'].includes(options.kind) ? options.kind : 'info';
    if (banner.dataset) banner.dataset.kind = kind;
    else if (typeof banner.setAttribute === 'function') banner.setAttribute('data-kind', kind);
    moveToVisibleHost(banner);
    banner.hidden = false;
    const current = generation;
    timer = window.setTimeout(function () {
      if (generation === current) clear();
    }, 3000);
  }

  function forget(key) {
    if (key != null) seen.delete(String(key));
  }

  function clearScope() {
    clear();
    seen.clear();
  }

  if (document && typeof document.addEventListener === 'function') {
    document.addEventListener('close', function () {
      const { banner } = nodes();
      if (banner && !banner.hidden) moveToVisibleHost(banner);
    }, true);
  }

  window.PanelNotice = Object.freeze({ show, clear, forget, clearScope });
})(window, typeof document === 'undefined' ? null : document);

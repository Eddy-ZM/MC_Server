'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..','..','panel', 'notifications.js'), 'utf8');

function fixture({ body = true, markup = true } = {}) {
  let now = 0;
  let nextId = 0;
  const timers = new Map();
  const allTimers = new Map();
  const listeners = new Map();
  class Element {
    constructor(id) {
      this.id = id;
      this.hidden = true;
      this.dataset = {};
      this.textContent = '';
      this.parentNode = null;
      this.children = [];
    }
    appendChild(child) {
      if (child.parentNode) child.parentNode.children = child.parentNode.children.filter(node => node !== child);
      this.children.push(child);
      child.parentNode = this;
    }
    set innerHTML(value) { throw new Error('Notifications must never use innerHTML'); }
  }
  const banner = new Element('notice-banner');
  const title = new Element('notice-title');
  const text = new Element('notice-text');
  const retry = new Element('notice-retry');
  const elements = markup ? new Map([banner, title, text, retry].map(node => [node.id, node])) : new Map();
  const document = {
    body: body ? new Element('body') : null,
    openDialog: null,
    getElementById(id) { return elements.get(id) || null; },
    querySelector(selector) {
      assert.equal(selector, 'dialog[open]');
      return this.openDialog;
    },
    addEventListener(name, callback, capture) { listeners.set(name, { callback, capture }); }
  };
  if (document.body) document.body.appendChild(banner);
  const window = {
    setTimeout(callback, delay) {
      const id = ++nextId;
      const item = { callback, at: now + delay, delay };
      timers.set(id, item);
      allTimers.set(id, item);
      return id;
    },
    clearTimeout(id) { timers.delete(id); }
  };
  for (const key of ['localStorage', 'sessionStorage']) {
    Object.defineProperty(window, key, { get() { throw new Error('Notification persistence is forbidden'); } });
  }
  Object.defineProperty(document, 'cookie', { get() { throw new Error('Notification cookies are forbidden'); }, set() { throw new Error('Notification cookies are forbidden'); } });
  vm.runInNewContext(source, { window, document });
  return {
    window, document, banner, title, text, retry, timers, allTimers, listeners, Element,
    notice: window.PanelNotice,
    tick(milliseconds) {
      const end = now + milliseconds;
      for (;;) {
        const due = [...timers.entries()].filter(([, item]) => item.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        now = due[1].at;
        timers.delete(due[0]);
        due[1].callback();
      }
      now = end;
    },
    closeDialog(nextOpen = null) {
      document.openDialog = nextOpen;
      listeners.get('close').callback({ target: nextOpen });
    }
  };
}

test('all notifications last exactly five seconds and ignore caller duration', () => {
  const f = fixture();
  f.notice.show('开始启动', { duration: 90000, kind: 'success' });
  assert.equal(f.banner.hidden, false);
  assert.equal(f.banner.dataset.kind, 'success');
  assert.equal([...f.timers.values()][0].delay, 5000);
  f.tick(3000);
  assert.equal(f.banner.hidden, false);
  f.tick(1999);
  assert.equal(f.text.textContent, '开始启动');
  f.tick(1);
  assert.equal(f.banner.hidden, true);
  assert.equal(f.text.textContent, '');
  assert.equal(f.title.textContent, '');
  assert.equal(f.timers.size, 0);
});

test('last notification wins and old callback cannot clear its replacement', () => {
  const f = fixture();
  f.notice.show('first');
  const stale = [...f.allTimers.values()][0].callback;
  f.tick(2000);
  f.notice.show('second');
  stale();
  assert.equal(f.banner.hidden, false);
  assert.equal(f.text.textContent, 'second');
  f.tick(4999);
  assert.equal(f.banner.hidden, false);
  f.tick(1);
  assert.equal(f.banner.hidden, true);
});

test('keyed events remain deduplicated after timeout or explicit clear', () => {
  const f = fixture();
  f.notice.show('network unavailable', { key: 'network' });
  f.tick(5000);
  f.notice.show('same old event', { key: 'network' });
  assert.equal(f.banner.hidden, true);
  f.notice.show('another event', { key: 'server' });
  f.notice.clear();
  f.notice.show('same cleared event', { key: 'server' });
  assert.equal(f.banner.hidden, true);
  assert.equal(f.timers.size, 0);
});

test('duplicate event cannot replace or extend an unrelated visible notification', () => {
  const f = fixture();
  f.notice.show('earlier failure', { key: 'failure' });
  f.notice.show('latest successful action');
  f.tick(2000);
  f.notice.show('earlier failure repeated', { key: 'failure' });
  assert.equal(f.text.textContent, 'latest successful action');
  f.tick(3000);
  assert.equal(f.banner.hidden, true);
});

test('forget after recovery permits a genuinely new keyed error', () => {
  const f = fixture();
  f.notice.show('first outage', { key: 'network' });
  f.tick(5000);
  f.notice.forget('network');
  assert.equal(f.banner.hidden, true);
  f.notice.show('new outage', { key: 'network' });
  assert.equal(f.text.textContent, 'new outage');
  assert.equal(f.banner.hidden, false);
});

test('empty show clears current message without replaying history or clearing dedupe', () => {
  const f = fixture();
  f.notice.show('older', { key: 'older' });
  f.notice.show('newer');
  f.notice.show('');
  f.tick(10000);
  assert.equal(f.banner.hidden, true);
  assert.equal(f.text.textContent, '');
  f.notice.show('older again', { key: 'older' });
  assert.equal(f.banner.hidden, true);
});

test('identity scope reset clears current and seen keys without replaying anything', () => {
  const f = fixture();
  f.notice.show('previous user event', { key: 'event', title: 'previous user' });
  const stale = [...f.allTimers.values()][0].callback;
  f.notice.clearScope();
  assert.equal(f.banner.hidden, true);
  assert.equal(f.title.textContent, '');
  assert.equal(f.text.textContent, '');
  f.tick(5000);
  assert.equal(f.banner.hidden, true);
  f.notice.show('new user event', { key: 'event' });
  stale();
  assert.equal(f.text.textContent, 'new user event');
  assert.equal(f.banner.hidden, false);
});

test('titles and messages use literal safe text and clear all title state', () => {
  const f = fixture();
  const payload = '<img src=x onerror=alert(1)>';
  f.notice.show(payload, { title: '<script>danger()</script>', kind: 'error' });
  assert.equal(f.text.textContent, payload);
  assert.equal(f.title.textContent, '<script>danger()</script>');
  assert.equal(f.title.hidden, false);
  f.notice.show('next');
  assert.equal(f.title.hidden, true);
  assert.equal(f.title.textContent, '');
  assert.equal(f.banner.dataset.kind, 'info');
  f.notice.clear();
  assert.equal(f.text.textContent, '');
});

test('banner enters native open dialog and returns to body on captured close', () => {
  const f = fixture();
  const dialog = new f.Element('password-dialog');
  f.document.openDialog = dialog;
  f.notice.show('password validation error', { title: 'error' });
  assert.equal(f.banner.parentNode, dialog);
  assert.equal(f.listeners.get('close').capture, true);
  f.closeDialog();
  assert.equal(f.banner.parentNode, f.document.body);
  assert.equal(f.text.textContent, 'password validation error');
  assert.equal(f.banner.hidden, false);
});

test('closing a dialog can migrate a visible notice into another open dialog', () => {
  const f = fixture();
  const first = new f.Element('first-dialog');
  const second = new f.Element('second-dialog');
  f.document.openDialog = first;
  f.notice.show('notice');
  f.closeDialog(second);
  assert.equal(f.banner.parentNode, second);
  f.notice.clear();
  f.closeDialog();
  assert.equal(f.banner.parentNode, second);
  f.notice.show('new notice');
  assert.equal(f.banner.parentNode, f.document.body);
});

test('missing fake DOM body or markup is harmless and never stores notifications', () => {
  const f = fixture({ body: false });
  assert.doesNotThrow(() => f.notice.show('message'));
  assert.equal(f.text.textContent, 'message');
  f.notice.clearScope();
  const missing = fixture({ markup: false });
  assert.doesNotThrow(() => missing.notice.show('message', { key: 'key' }));
  assert.doesNotThrow(() => missing.notice.clearScope());
  assert.equal(missing.timers.size, 0);
});

test('retry requires an explicit click and disappears with the five-second notification',()=>{
  const f=fixture();let calls=0;
  f.notice.show('请求失败',{action:()=>{calls++;}});
  assert.equal(f.retry.hidden,false);f.tick(5000);
  assert.equal(calls,0);assert.equal(f.retry.hidden,true);assert.equal(f.retry.onclick,null);
  f.notice.show('再次失败',{action:()=>{calls++;}});f.retry.onclick();
  assert.equal(calls,1);assert.equal(f.banner.hidden,true);f.tick(60000);assert.equal(calls,1);
});

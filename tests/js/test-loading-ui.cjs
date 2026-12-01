'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '..','..','panel');
const ids = ['page-loading', 'loading-title', 'loading-detail', 'loading-spinner',
  'loading-retry', 'loading-dismiss', 'page-content'];

class Element {
  constructor(id) {
    this.id = id; this.hidden = false; this.disabled = false; this.inert = false;
    this.textContent = ''; this.attributes = new Map(); this.events = new Map();
    this.style = {}; this.dataset = {}; this.className = ''; this.focusCount = 0;
    this.children = []; this.value = ''; this.open = false; this.checked = true;
    this.classList = {
      add: (...names) => { this.className = [...new Set([...this.className.split(/\s+/), ...names])].filter(Boolean).join(' '); },
      remove: (...names) => { this.className = this.className.split(/\s+/).filter(name => !names.includes(name)).join(' '); },
      toggle: (name, force) => {
        const present = this.className.split(/\s+/).includes(name), value = force === undefined ? !present : force;
        this.classList[value ? 'add' : 'remove'](name); return value;
      },
      contains: name => this.className.split(/\s+/).includes(name),
    };
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === 'inert') this.inert = true;
    if (name === 'hidden') this.hidden = true;
  }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  hasAttribute(name) { return this.attributes.has(name); }
  removeAttribute(name) {
    this.attributes.delete(name);
    if (name === 'inert') this.inert = false;
    if (name === 'hidden') this.hidden = false;
  }
  addEventListener(name, listener) {
    if (!this.events.has(name)) this.events.set(name, []);
    this.events.get(name).push(listener);
  }
  focus() { this.focusCount++; }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(node => node !== this); }
  querySelector(tag) { return this.children.find(node => node.tagName === tag); }
  showModal() { this.open = true; }
  close() { const opened=this.open;this.open = false;if(opened&&typeof this.onclose==='function')this.onclose(); }
  click() {
    if (this.disabled) return;
    const event = {target: this, currentTarget: this, preventDefault() {}};
    if (typeof this.onclick === 'function') this.onclick(event);
    for (const listener of this.events.get('click') || []) listener(event);
  }
  set innerHTML(value) { throw new Error('Loading UI must render text without HTML injection'); }
}

function environment(integrated = false, options = {}) {
  const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
  const source = fs.readFileSync(path.join(root, 'loading.js'), 'utf8');
  const htmlIds = [...html.matchAll(/\bid=["']([^"']+)["']/g)].map(match => match[1]);
  const elements = new Map([...new Set([...ids, ...htmlIds])].map(id => [id, new Element(id)]));
  for (const [id, element] of elements) {
    const tag = html.match(new RegExp('<[^>]+\\bid=["\']' + id + '["\'][^>]*>'));
    assert.ok(tag, 'Required loading element missing from HTML: ' + id);
    if (/\shidden(?:\s|>|=)/.test(tag[0])) element.hidden = true;
    if (/\sinert(?:\s|>|=)/.test(tag[0])) element.setAttribute('inert', '');
    for (const match of tag[0].matchAll(/\b(aria-[\w-]+|class|role)=["']([^"']*)["']/g)) {
      element.setAttribute(match[1], match[2]);
      if (match[1] === 'class') element.className = match[2];
    }
  }
  let clock = 0, sequence = 0, reloads = 0, requests = 0;
  const calls = [], routes = new Map();
  const timers = new Map(), intervals = new Map(), events = new Map();
  const location = {reload() { reloads++; }};
  const window = {location, confirm() { return true; }, addEventListener(name, listener) { events.set(name, listener); }};
  const document = {
    readyState: 'complete', body: new Element('body'), documentElement: new Element('html'),
    getElementById(id) { assert.ok(elements.has(id), 'Unexpected DOM lookup ' + id); return elements.get(id); },
    createElement(tag) { const element = new Element(''); element.tagName = tag; return element; },
    addEventListener(name, listener) { events.set(name, listener); },
  };
  class VirtualDate extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])); }
    static now() { return clock; }
  }
  const sandbox = {
    window, document, location, console, Date: VirtualDate, AbortController,
    setTimeout(callback, delay) { const id = ++sequence; timers.set(id, {callback, at: clock + Number(delay), delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval(callback, delay) { const id = ++sequence; intervals.set(id, {callback, delay}); return id; },
    clearInterval(id) { intervals.delete(id); },
    fetch(url, requestOptions) {
      requests++; calls.push({url, options:requestOptions});
      if (!integrated) throw new Error('Loading UI must not send network requests');
      if (routes.has(url)) return routes.get(url)(requestOptions);
      if (url === '/api/session') return options.sessionReply ? options.sessionReply(requestOptions) : Promise.resolve(response({error:'请先登录'},401));
      if (url === '/api/users') return Promise.resolve(response({users:[{id:'player',username:'Player'}]}));
      if (url === '/api/login') return Promise.resolve(response({csrf: 'fixture-csrf',user:{id:'player',username:'Player',role:'user'}}));
      if (url === '/api/status') return Promise.resolve(response({csrf: 'fixture-csrf', servers: [],user:{id:'player',username:'Player',role:'user'}}));
      throw new Error('Unexpected request ' + url);
    },
  };
  window.setTimeout = sandbox.setTimeout; window.clearTimeout = sandbox.clearTimeout;
  const context = vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(root,'notifications.js'),'utf8'),context,{filename:'notifications.js'});
  vm.runInContext(source, context, {filename: 'loading.js'});
  assert.ok(window.PageLoading, 'PageLoading public API is missing');
  for (const name of ['begin', 'end', 'finishBoot', 'fail', 'dismiss']) {
    assert.equal(typeof window.PageLoading[name], 'function', 'Missing PageLoading.' + name);
  }
  const env = {
    api: window.PageLoading, timers, intervals, events, html, calls, routes, context,
    $: id => elements.get(id),
    get reloads() { return reloads; }, get requests() { return requests; },
    advance(milliseconds) {
      const target = clock + milliseconds;
      let iterations = 0;
      while (true) {
        const pending = [...timers].filter(([, timer]) => timer.at <= target).sort((a, b) => a[1].at - b[1].at);
        if (!pending.length) break;
        assert.ok(iterations++ < 100, 'Loading watchdog scheduled a timer loop');
        const [id, timer] = pending[0]; timers.delete(id); clock = timer.at; timer.callback();
      }
      clock = target;
    },
  };
  if (integrated) {
    const submit = document.createElement('button');
    elements.get('login-form').append(submit);
    elements.get('new-user-form').append(document.createElement('button'));
    env.selectUser = async () => { await settle(); elements.get('user-list').children[0].click(); };
    env.submit = () => elements.get('login-form').onsubmit({preventDefault() {}, currentTarget: elements.get('login-form')});
    vm.runInContext(fs.readFileSync(path.join(root, 'app.js'), 'utf8'), context, {filename: 'app.js'});
  }
  return env;
}

function response(data, status = 200) { return {ok: status < 400, status, json: async () => data}; }
function deferred() { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return {promise, resolve, reject}; }
async function settle() { for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve)); }

function visible(env) {
  assert.equal(env.$('page-loading').hidden, false, 'Expected loading overlay to be visible');
  assert.equal(env.$('page-content').inert, true, 'Visible loading overlay must disable background interaction');
  assert.equal(env.$('page-content').getAttribute('aria-busy'), 'true');
}
function released(env) {
  assert.equal(env.$('page-loading').hidden, true, 'Expected loading overlay to be dismissed');
  assert.equal(env.$('page-content').inert, false, 'Background must become interactive after dismissing loading');
  assert.notEqual(env.$('page-content').getAttribute('aria-busy'), 'true');
}
function failed(env) {
  released(env);
  assert.equal(env.$('notice-banner').hidden,false,'Failure must show a banner');
  assert.notEqual(env.$('notice-text').textContent,'');
  assert.equal(env.$('notice-retry').hidden,false,'Failure must offer manual retry');
}

let passed = 0;
function test(name, run) { run(); passed++; console.log('PASS: ' + name); }

test('boot starts with spinner and inaccessible background, then finishBoot releases the page', () => {
  const env = environment(); visible(env);
  assert.equal(env.$('loading-spinner').hidden, false);
  env.api.finishBoot(); released(env);
  env.advance(60000); released(env);
});

test('overlapping foreground tokens keep loading until the final request ends', () => {
  const env = environment(); env.api.finishBoot();
  const first = env.api.begin('正在登录'), second = env.api.begin('正在读取服务器');
  assert.notEqual(first, second); visible(env);
  env.api.end(first); visible(env);
  env.api.end(second); released(env);
});

test('finishBoot preserves an active foreground request', () => {
  const env = environment(), token = env.api.begin('正在读取状态');
  env.api.finishBoot(); visible(env);
  env.api.end(token); released(env);
});

test('duplicate and unknown token completion cannot finish a newer request', () => {
  const env = environment(); env.api.finishBoot();
  const old = env.api.begin('旧请求'); env.api.end(old);
  const current = env.api.begin('新请求');
  env.api.end(old); env.api.end(undefined); env.api.end({unknown: true}); visible(env);
  env.api.end(current); released(env);
});

test('failed request releases loading while late completion leaves the five-second banner intact', () => {
  const env = environment(); env.api.finishBoot();
  const token = env.api.begin('正在启动'); env.api.fail('连接失败，请检查网络');
  const text = env.$('notice-text').textContent;
  assert.ok(text.includes('连接失败')); failed(env);
  env.api.end(token); env.api.finishBoot(); failed(env);
  assert.equal(env.reloads, 0);
});

test('custom retry happens only on a user click and never automatically replays a request', () => {
  const env = environment(); env.api.finishBoot();
  let retries = 0;
  env.api.fail('启动结果未知', () => { retries++; }); failed(env);
  env.advance(120000); assert.equal(retries, 0); assert.equal(env.reloads, 0); released(env);
  assert.equal(env.$('notice-banner').hidden,true);
  env.api.fail('重试失败',()=>{retries++;});
  env.$('notice-retry').click(); assert.equal(retries, 1); assert.equal(env.reloads, 0);
  assert.equal(env.requests, 0);
});

test('default retry reloads only when the retry button is clicked', () => {
  const env = environment(); env.api.finishBoot(); env.api.fail('加载失败');
  env.advance(60000); assert.equal(env.reloads, 0);assert.equal(env.$('notice-banner').hidden,true);
  env.api.fail('再次加载失败');env.$('notice-retry').click(); assert.equal(env.reloads, 1);
});

test('failure dismiss button releases page and stale requests cannot affect a new loading session', () => {
  const env = environment(); env.api.finishBoot();
  const old = env.api.begin('旧请求'); env.api.fail('旧请求失败');
  env.api.dismiss(); released(env);
  const current = env.api.begin('新请求'); visible(env);
  assert.equal(env.$('loading-spinner').hidden, false);
  env.api.end(old); visible(env);
  env.api.end(current); released(env);
});

test('public dismiss releases boot and cancels its watchdog', () => {
  const env = environment(); env.api.dismiss(); released(env);
  env.advance(60000); released(env);
});

test('boot watchdog shows recoverable failure at 15 seconds without network traffic', () => {
  const env = environment(); env.advance(14999); visible(env);
  assert.equal(env.$('loading-spinner').hidden, false);
  env.advance(1); failed(env); assert.equal(env.reloads, 0);
  assert.equal(env.requests, 0); assert.equal(env.intervals.size, 0);
  env.api.dismiss(); released(env);
});

test('foreground watchdog shows recoverable failure at 30 seconds and late completion preserves it', () => {
  const env = environment(); env.api.finishBoot();
  const token = env.api.begin('正在读取状态'); env.advance(29999); visible(env);
  assert.equal(env.$('loading-spinner').hidden, false);
  env.advance(1); failed(env); env.api.end(token); failed(env);
  assert.equal(env.reloads, 0); assert.equal(env.requests, 0);
});

test('new overlapping foreground requests cannot postpone an existing 30-second deadline', () => {
  const env = environment(); env.api.finishBoot();
  const first = env.api.begin('第一个请求'); env.advance(29000);
  const second = env.api.begin('后续请求'); env.advance(1000); failed(env);
  env.api.end(first); env.api.end(second); failed(env);
});

test('completed foreground watchdog cannot later cover an interactive page', () => {
  const env = environment(); env.api.finishBoot();
  const token = env.api.begin('短请求'); env.advance(100); env.api.end(token); released(env);
  env.advance(60000); released(env);
});

test('loading messages render literal text and module creates no fetch or polling traffic', () => {
  const env = environment(); env.api.finishBoot();
  const unsafe = '<img src=x onerror=alert(1)>';
  const token = env.api.begin(unsafe);
  assert.ok((env.$('loading-title').textContent + env.$('loading-detail').textContent).includes(unsafe));
  env.api.fail(unsafe);
  assert.equal(env.$('notice-text').textContent,unsafe);
  env.api.end(token); env.api.dismiss(); env.advance(120000);
  assert.equal(env.requests, 0); assert.equal(env.intervals.size, 0);
});

(async () => {
  async function integration(name, run) { await run(); passed++; console.log('PASS: ' + name); }

  await integration('app completes boot and anonymous timers never request status or show loading', async () => {
    const env = environment(true); visible(env); await settle(); released(env);
    for (const timer of env.intervals.values()) timer.callback();
    env.events.get('visibilitychange')(); await settle();
    assert.equal(env.calls.filter(call=>!['/api/users','/api/session'].includes(call.url)).length, 0);
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/users').length,1); released(env);
  });
  await integration('remembered session keeps boot loading visible until automatic server status finishes',async()=>{
    const user={id:'remembered',username:'Remembered',role:'user'},pending=deferred();
    const env=environment(true,{sessionReply:()=>Promise.resolve(response({csrf:'remembered-csrf',user}))});
    env.routes.set('/api/status',()=>pending.promise);visible(env);await settle();visible(env);
    assert.equal(env.calls.filter(call=>call.url==='/api/status').length,1);assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    pending.resolve(response({csrf:'remembered-csrf',servers:[],user}));await settle();released(env);
  });
  await integration('pending status keeps initial loading until a valid snapshot without retry banners or another login',async()=>{
    const user={id:'remembered',username:'Remembered',role:'user'};let reads=0;
    const env=environment(true,{sessionReply:()=>Promise.resolve(response({csrf:'remembered',user}))});
    env.routes.set('/api/status',()=>Promise.resolve(++reads<=2?response({pending:true,retry_after:1,csrf:'remembered',user},202):response({csrf:'ready',user,servers:[]})));
    await settle();visible(env);assert.equal(reads,1);assert.equal(env.$('notice-banner').hidden,true);
    env.advance(1000);await settle();visible(env);assert.equal(reads,2);assert.equal(env.$('notice-banner').hidden,true);
    env.advance(1000);await settle();released(env);assert.equal(reads,3);assert.equal(env.$('notice-banner').hidden,true);
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,1);assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
  });
  await integration('session restore failure offers manual retry and returns to usable password login',async()=>{
    const env=environment(true,{sessionReply:()=>Promise.resolve(response({error:'fixture restore failed'},503))});await settle();failed(env);
    assert.equal(env.$('user-list').children.length,1);assert.equal(env.calls.filter(call=>call.options.method==='POST').length,0);
    env.routes.set('/api/session',()=>Promise.resolve(response({error:'expired'},401)));
    env.$('notice-retry').click();await settle();released(env);
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,2);assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    await env.selectUser();await env.submit();released(env);
    const body=JSON.parse(env.calls.find(call=>call.url==='/api/login').options.body);assert.equal(typeof body.remember,'boolean');
  });

  await integration('deferred login displays loading, prevents duplicate POST, and waits for server status', async () => {
    const env = environment(true), login = deferred(), status = deferred();
    env.routes.set('/api/login', () => login.promise);
    env.routes.set('/api/status', () => status.promise);
    await env.selectUser();
    const submitted = env.submit(); visible(env);
    await env.submit(); assert.equal(env.calls.filter(call => call.url === '/api/login').length, 1);
    login.resolve(response({csrf: 'fixture-csrf'})); await settle(); visible(env);
    assert.equal(env.calls.filter(call => call.url === '/api/status').length, 1);
    status.resolve(response({csrf: 'fixture-csrf', servers: []})); await submitted; released(env);
    assert.equal(env.$('login-form').querySelector('button').disabled, false);
  });

  await integration('login timeout leaves recoverable failure without replaying login and allows dismiss', async () => {
    const env = environment(true);
    env.routes.set('/api/login', options => new Promise((resolve, reject) => {
      options.signal.addEventListener('abort', () => reject(new Error('fixture abort')));
    }));
    await env.selectUser();
    const submitted = env.submit(); visible(env); env.advance(10000); await submitted; failed(env);
    env.advance(60000); released(env);assert.equal(env.$('notice-banner').hidden,true);
    assert.equal(env.calls.filter(call => call.url === '/api/login').length, 1);
    assert.equal(env.reloads, 0);
    env.api.dismiss(); released(env);
    assert.equal(env.$('login-form').querySelector('button').disabled, false);
  });

  await integration('background status refresh leaves page interactive throughout deferred network response', async () => {
    const env = environment(true); await env.selectUser(); await env.submit(); released(env);
    const status = deferred(); env.routes.set('/api/status', () => status.promise);
    const refresh = env.context.refreshStatus(); released(env);
    status.resolve(response({csrf: 'fixture-csrf', servers: []})); await refresh; released(env);
  });

  await integration('failed foreground status retries only GET on click while preserving single login POST', async () => {
    const env = environment(true);
    env.routes.set('/api/status', async () => response({error: 'fixture unavailable'}, 503));
    await env.selectUser();
    await env.submit(); failed(env);
    assert.equal(env.calls.filter(call => call.url === '/api/status').length, 1);
    assert.equal(env.calls.filter(call => call.url === '/api/login').length, 1);
    env.routes.set('/api/status', async () => response({csrf: 'fixture-csrf', servers: []}));
    env.$('notice-retry').click(); await settle(); released(env);
    assert.equal(env.calls.filter(call => call.url === '/api/status').length, 2);
    assert.equal(env.calls.filter(call => call.url === '/api/login').length, 1);
  });

  console.log(`${passed} loading UI behavior tests passed; fake DOM and clock only, no real server or browser requests`);
})().catch(error => { console.error(error); process.exitCode = 1; });

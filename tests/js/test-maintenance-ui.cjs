'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..','..','panel', 'maintenance.js'), 'utf8');
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve)); };
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
function response(data, status = 200) { return {ok: status >= 200 && status < 300, status, json: async () => data}; }

function environment(options = {}) {
  let now = 0, sequence = 0;
  const timers = new Map(), events = new Map();
  const dataset = {};
  if (options.page) dataset.maintenancePage = 'true';
  if (options.entry) dataset.maintenanceEntry = 'true';
  const body = {dataset, getAttribute(name) { return name === 'data-maintenance-page' ? dataset.maintenancePage : dataset.maintenanceEntry; }};
  const document = {body, readyState: 'complete', hidden: false, visibilityState: 'visible',
    addEventListener(name, callback) { events.set(name, callback); },
    removeEventListener(name, callback) { if (events.get(name) === callback) events.delete(name); }};
  const e = {calls: [], redirects: [], timers, events, body, document, route: options.route || (() => response({enabled: true}))};
  const window = {location: {replace(url) { e.redirects.push(url); }},
    addEventListener(name, callback) { events.set(name, callback); },
    removeEventListener(name, callback) { if (events.get(name) === callback) events.delete(name); }};
  const setTimer = (callback, delay) => { const id = ++sequence; timers.set(id, {at: now + Number(delay), callback}); return id; };
  const clearTimer = id => timers.delete(id);
  const fetch = (url, opts = {}) => {
    const call = {url, options: opts}; e.calls.push(call);
    const result = Promise.resolve().then(() => e.route(url, opts));
    if (options.ignoreAbort || !opts.signal) return result;
    return new Promise((resolve, reject) => {
      const abort = () => reject(Object.assign(new Error('aborted'), {name: 'AbortError'}));
      if (opts.signal.aborted) return abort();
      opts.signal.addEventListener('abort', abort, {once: true});
      result.then(resolve, reject).finally(() => opts.signal.removeEventListener('abort', abort));
    });
  };
  Object.assign(window, {fetch, setTimeout: setTimer, clearTimeout: clearTimer});
  const sandbox = {window, document, location: window.location, fetch, AbortController, console,
    setTimeout: setTimer, clearTimeout: clearTimer};
  vm.runInNewContext(source, sandbox, {filename: 'maintenance.js'});
  assert.equal(typeof window.MaintenanceRecovery?.sync, 'function', 'MaintenanceRecovery.sync must be available to the login lifecycle');
  e.sync = () => window.MaintenanceRecovery.sync();
  e.emit = name => events.get(name)?.({type: name});
  e.advance = async milliseconds => {
    const target = now + milliseconds;
    let steps = 0;
    for (;;) {
      const pending = [...timers].filter(([, timer]) => timer.at <= target).sort((a, b) => a[1].at - b[1].at)[0];
      if (!pending) break;
      assert.ok(++steps <= 100, 'Maintenance checking must not schedule a busy timer loop');
      const [id, timer] = pending;
      timers.delete(id); now = timer.at; timer.callback(); await settle();
    }
    now = target;
  };
  return e;
}

(async () => {
  let passed = 0;
  const test = async (name, run) => { await run(); passed++; console.log('PASS: ' + name); };

  await test('normal unsigned login never polls maintenance or server status', async () => {
    const e = environment(); await settle(); await e.advance(12000); e.sync(); await settle();
    assert.equal(e.calls.length, 0); assert.equal(e.timers.size, 0); assert.deepEqual(e.redirects, []);
  });
  await test('both standalone notice and administrator announcement check only the public maintenance endpoint', async () => {
    for (const mode of ['page', 'entry']) {
      const e = environment({[mode]: true}); await settle();
      assert.equal(e.calls.length, 1); const call = e.calls[0];
      assert.equal(call.url, '/api/maintenance'); assert.equal(call.options.credentials, 'same-origin');
      assert.equal(call.options.cache, 'no-store'); assert.ok(!call.options.method || call.options.method === 'GET');
      assert.equal(call.options.body, undefined); assert.ok(call.options.signal); assert.deepEqual(e.redirects, []);
    }
  });
  await test('maintenance closing restores the root login automatically at the next three second check', async () => {
    for (const mode of ['page', 'entry']) {
      let enabled = true;
      const e = environment({[mode]: true, route: () => response({enabled})}); await settle();
      enabled = false; await e.advance(2999); assert.deepEqual(e.redirects, []); assert.equal(e.calls.length, 1);
      await e.advance(1); assert.deepEqual(e.redirects, ['/']); assert.equal(e.calls.length, 2);
      await e.advance(12000); e.sync(); e.emit('visibilitychange'); await settle();
      assert.deepEqual(e.redirects, ['/']); assert.equal(e.calls.length, 2); assert.equal(e.timers.size, 0);
    }
  });
  await test('an already closed maintenance page immediately restores login without manual refresh', async () => {
    const e = environment({page: true, route: () => response({enabled: false})}); await settle();
    assert.deepEqual(e.redirects, ['/']); assert.equal(e.calls.length, 1); assert.equal(e.timers.size, 0);
  });
  await test('non-boolean or missing state never dismisses the maintenance page and keeps retrying', async () => {
    for (const data of [{}, {enabled: null}, {enabled: 0}, {enabled: 'false'}, null, []]) {
      const e = environment({page: true, route: () => response(data)}); await settle(); await e.advance(3000);
      assert.deepEqual(e.redirects, []); assert.equal(e.calls.length, 2);
    }
  });
  await test('non-success responses cannot redirect even if their body claims maintenance ended', async () => {
    for (const status of [401, 403, 500, 503]) {
      const e = environment({page: true, route: () => response({enabled: false}, status)}); await settle();
      await e.advance(3000); assert.deepEqual(e.redirects, []); assert.equal(e.calls.length, 2);
    }
  });
  await test('network and invalid JSON failures preserve the notice then recover on a later valid reply', async () => {
    for (const route of [() => Promise.reject(new Error('offline')), () => ({ok: true, json: async () => { throw new Error('invalid JSON'); }})]) {
      const e = environment({entry: true, route}); await settle(); assert.deepEqual(e.redirects, []);
      e.route = () => response({enabled: false}); await e.advance(3000); assert.deepEqual(e.redirects, ['/']);
    }
  });
  await test('slow requests never overlap and the next check waits three seconds after completion', async () => {
    const pending = deferred(); const e = environment({page: true, route: () => pending.promise}); await settle();
    await e.advance(9000); e.sync(); e.emit('visibilitychange'); await settle(); assert.equal(e.calls.length, 1);
    pending.resolve(response({enabled: true})); await settle(); e.route = () => response({enabled: true});
    await e.advance(2999); assert.equal(e.calls.length, 1); await e.advance(1); assert.equal(e.calls.length, 2);
  });
  await test('a ten second stalled check is aborted and later checks can still recover', async () => {
    const pending = deferred(); const e = environment({page: true, route: () => pending.promise}); await settle();
    await e.advance(9999); assert.equal(e.calls[0].options.signal.aborted, false);
    await e.advance(1); assert.equal(e.calls[0].options.signal.aborted, true); assert.deepEqual(e.redirects, []);
    e.route = () => response({enabled: false}); await e.advance(3000); assert.deepEqual(e.redirects, ['/']);
  });
  await test('successful administrator authentication cancels recovery and ignores a late inactive response', async () => {
    const pending = deferred(); const e = environment({entry: true, ignoreAbort: true, route: () => pending.promise}); await settle();
    delete e.body.dataset.maintenanceEntry; e.sync(); assert.equal(e.calls[0].options.signal.aborted, true);
    pending.resolve(response({enabled: false})); await settle(); await e.advance(12000);
    assert.deepEqual(e.redirects, []); assert.equal(e.calls.length, 1); assert.equal(e.timers.size, 0);
  });
  await test('a newly visible administrator notice starts checking after sync but repeated sync is harmless', async () => {
    const e = environment(); await settle(); e.body.dataset.maintenanceEntry = 'true'; e.sync(); e.sync(); await settle();
    assert.equal(e.calls.length, 1); await e.advance(3000); assert.equal(e.calls.length, 2);
    delete e.body.dataset.maintenanceEntry; e.sync(); await e.advance(12000); assert.equal(e.calls.length, 2);
  });
  await test('returning to a visible tab checks maintenance immediately without duplicate concurrent reads', async () => {
    const e = environment({page: true}); await settle();
    e.document.hidden = true; e.document.visibilityState = 'hidden'; e.emit('visibilitychange'); await settle();
    const before = e.calls.length; e.document.hidden = false; e.document.visibilityState = 'visible';
    e.route = () => response({enabled: false}); e.emit('visibilitychange'); e.emit('visibilitychange'); await settle();
    assert.equal(e.calls.length, before + 1); assert.deepEqual(e.redirects, ['/']);
  });
  await test('leaving the page cancels reads and never redirects from a stale server reply', async () => {
    const pending = deferred(); const e = environment({page: true, ignoreAbort: true, route: () => pending.promise}); await settle();
    e.emit('pagehide'); assert.equal(e.calls[0].options.signal.aborted, true);
    pending.resolve(response({enabled: false})); await settle(); e.sync(); e.emit('visibilitychange'); await e.advance(12000);
    assert.deepEqual(e.redirects, []); assert.equal(e.calls.length, 1); assert.equal(e.timers.size, 0);
  });
  console.log(`${passed} maintenance recovery checks passed.`);
})().catch(error => { console.error(error); process.exitCode = 1; });

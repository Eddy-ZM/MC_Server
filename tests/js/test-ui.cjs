'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '..','..','panel', 'app.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '..','..','panel', 'index.html'), 'utf8');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.hidden = false; this.disabled = false;
    this.checked = true; this.value = ''; this.textContent = ''; this.className = '';
    this.scrollTop = 0; this.scrollHeight = 1000; this.clientHeight = 200;
    this.open = false; this.showCount = 0;
  }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(x => x !== this); }
  querySelector(tag) { return this.children.find(child => child.tagName === tag); }
  setAttribute(name, value) { this[name] = value; }
  getAttribute(name) { return Object.hasOwn(this, name) ? String(this[name]) : null; }
  removeAttribute(name) { delete this[name]; }
  showModal() { this.open = true; this.showCount++; }
  close() { const opened=this.open;this.open = false;if(opened&&typeof this.onclose==='function')this.onclose(); }
  focus() {}
  set innerHTML(value) { throw new Error('Untrusted HTML rendering is forbidden'); }
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
function deferred() { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return {promise, resolve, reject}; }
function makeEnvironment(login = true, browser = {}, options = {}) {
  const elements = new Map(), events = new Map(), timers = new Map(), intervals = [], calls = [], confirms = [];
  const server = (id, can = true, state = 'stopped') => ({id, name: id === 'first' ? 'First Server' : 'Second Server', port: 25565, state, label: state === 'ended' ? '已结束' : state, can_start: can});
  const env = {calls, confirms, timers, intervals, events, server, confirmValue: true, devices:[],user:{id:'player',username:'Player',role:'user'}, users:[{id:'player',username:'Player'}], servers: [server('first'), server('second')], routes: new Map()};
  const document = {hidden: false, getElementById(id) { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); }, createElement(tag) { return new Element(tag); }, addEventListener(name, callback) { events.set(name, callback); }};
  document.getElementById('login-form').append(new Element('button'));
  document.getElementById('new-user-form').append(new Element('button'));
  let nextTimer = 0;
  const context = vm.createContext({...browser, document, window: {confirm(text) { confirms.push(text); return env.confirmValue; }}, AbortController,
    setTimeout(callback, milliseconds) { const id = ++nextTimer; timers.set(id, {callback, milliseconds}); return id; },
    clearTimeout(id) { timers.delete(id); }, setInterval(callback) { intervals.push(callback); return ++nextTimer; },
    fetch: async (url, options) => {
      calls.push({url, options});
      if (env.routes.has(url)) return env.routes.get(url)(options);
      if (url === '/api/session') return typeof env.sessionReply === 'function' ? env.sessionReply(options) : response({error:'请先登录'},401);
      if (url === '/api/users') return response({users: env.users});
      if (url === '/api/users/devices') return response({devices:env.devices,max_devices:2});
      if (url === '/api/status') return response({csrf: 'csrf-fixture', servers: env.servers,user:env.user});
      if (url === '/api/login') return response({csrf: 'csrf-fixture',user:env.user});
      if (url.startsWith('/api/logs/')) return response({id: url.split('/').pop(), text: 'Initial log', exists: true, updated_at: 1000, truncated: false});
      if (url === '/api/start') return response({message: '已启动'}, 202);
      if (url === '/api/logout') return response({});
      if (url === '/api/account/password') return response({message:'密码已修改，请重新登录'});
      throw new Error('Unexpected endpoint: ' + url);
    }});
  env.sessionReply = options.sessionReply;
  context.window.setTimeout=context.setTimeout; context.window.clearTimeout=context.clearTimeout;
  vm.runInContext(fs.readFileSync(path.join(__dirname,'..','..','panel','notifications.js'),'utf8'),context,{filename:'notifications.js'});
  vm.runInContext(source, context, {filename: 'app.js'});
  if (login) vm.runInContext('authVersion++; loggedIn(true); void refreshStatus();', context);
  env.context = context; env.$ = id => document.getElementById(id); env.get = expression => vm.runInContext(expression, context);
  env.fireTimeout = (milliseconds = 10000) => { const timer = [...timers.values()].find(item => item.milliseconds === milliseconds); assert.ok(timer, 'Missing request timeout: '+milliseconds); timer.callback(); };
  return env;
}
function hanging(options) {
  return new Promise((resolve, reject) => options.signal.addEventListener('abort', () => { const error = new Error('Aborted'); error.name = 'AbortError'; reject(error); }));
}
function content(element){return element.textContent+(element.children||[]).map(content).join('\n');}
async function adminEnvironment(){
  const env=makeEnvironment();await settle();env.user={id:'admin',username:'Admin',role:'admin'};
  env.users=[{id:'player',username:'Player',role:'user'},env.user];await env.context.refreshStatus();await settle();return env;
}
function deviceRecord(user='player',overrides={}){
  const first={tailscale:{node_id:'node-123',hostname:'First Laptop',os:'windows',ip:'100.100.100.10'},browser:{ua:'Fixture browser 1',platform:'Win32',language:'zh-CN',timezone:'Europe/London',screen_width:1920,screen_height:1080,color_depth:24,hardware_concurrency:16,device_memory:8,max_touch_points:0}};
  const last={tailscale:{...first.tailscale,hostname:'Current Laptop'},browser:{...first.browser,ua:'Fixture browser 2',device_memory:16}};
  return{id:'device-1',user_id:user,username:'Player',first_seen:1767225600,last_seen:'2026-02-01T12:00:00Z',first_device:first,last_device:last,...overrides};
}
function fillPasswordForm(env,current='fixture-current',next='fixture-new-password',confirmation=next){
  env.$('current-password').value=current;env.$('new-password').value=next;env.$('confirm-password').value=confirmation;
}
function assertEmptyPasswordForm(env){
  for(const id of ['current-password','new-password','confirm-password'])assert.equal(env.$(id).value,'',id+' must be cleared');
}
function submitPassword(env){return env.$('password-form').onsubmit({preventDefault(){}});}
function watchWrites(nodes){
  const writes=[];
  for(const [id,node] of nodes){
    for(const key of ['textContent','className','hidden','disabled','title','href','download']){
      if(!Object.hasOwn(node,key))continue;
      let value=node[key];Object.defineProperty(node,key,{configurable:true,get(){return value;},set(next){writes.push({id,key});value=next;}});
    }
    for(const method of ['setAttribute','removeAttribute','replaceChildren']){
      const original=node[method];node[method]=function(...args){writes.push({id,key:method});return original.apply(this,args);};
    }
  }
  return writes;
}

(async () => {
  let passed = 0;
  async function test(name, run) { await run(); passed++; console.log('PASS: ' + name); }
  await test('anonymous page makes no status or log requests until login and stops after logout', async () => {
    const env = makeEnvironment(false); await settle();
    for (const tick of env.intervals) tick();
    env.events.get('visibilitychange')(); await env.context.refreshStatus(true); await settle();
    assert.equal(env.calls.filter(call=>!['/api/users','/api/session'].includes(call.url)).length, 0);
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/users').length,1);
    env.$('user-list').children[0].onclick();
    await env.$('login-form').onsubmit({preventDefault(){}, currentTarget:env.$('login-form')});
    assert.equal(env.calls.filter(c => c.url === '/api/status').length, 1);
    await env.$('logout').onclick(); const count = env.calls.length;
    for (const tick of env.intervals) tick(); env.events.get('visibilitychange')(); await settle();
    assert.equal(env.calls.length, count);
  });
  await test('user selection precedes login and only the selected username and entered password are posted',async()=>{
    const env=makeEnvironment(false);await settle();
    assert.equal(env.$('password').value,'');
    await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
    assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    env.$('user-list').children[0].onclick();
    assert.equal(env.$('selected-username').textContent,'Player');
    assert.equal(env.$('user-picker').hidden,true);assert.equal(env.$('login-form').hidden,false);
    env.$('password').value='typed-fixture-password';
    await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
    const login=env.calls.find(call=>call.url==='/api/login');
    const body=JSON.parse(login.options.body);
    assert.equal(body.username,'Player');assert.equal(body.password,'typed-fixture-password');assert.equal(typeof body.device,'object');
    assert.equal(env.$('password').value,'');assert.equal(env.$('current-user').textContent,'Player');
    assert.equal(env.$('user-admin').hidden,true);
  });
  await test('remember checkbox defaults to thirty days and login sends the exact selected boolean',async()=>{
    assert.match(html,/id="remember-me"[^>]*checked/);assert.ok(html.includes('记住我（30 天）'));
    for(const remember of [true,false]){
      const env=makeEnvironment(false);await settle();env.$('user-list').children[0].onclick();env.$('remember-me').checked=remember;
      await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
      const body=JSON.parse(env.calls.find(call=>call.url==='/api/login').options.body);assert.equal(body.remember,remember);assert.equal(typeof body.remember,'boolean');
    }
    assert.ok(!/localStorage|sessionStorage/.test(source),'Never retain browser passwords or session credentials in JS storage');
  });
  await test('remembered session restores once and loads status automatically without a password POST',async()=>{
    const user={id:'remembered',username:'Remembered User',role:'user'};
    const env=makeEnvironment(false,{}, {sessionReply:()=>response({csrf:'remembered-csrf',user})});await settle();
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/status').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    assert.equal(env.calls.filter(call=>call.url==='/api/users').length,0);
    assert.equal(env.$('login').hidden,true);assert.equal(env.$('password').value,'');
  });
  await test('expired remembered session opens chooser once and never polls status while signed out',async()=>{
    const env=makeEnvironment(false);await settle();
    for(const tick of env.intervals)tick();env.events.get('visibilitychange')();await settle();
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/users').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/status'||call.url==='/api/login').length,0);
    assert.equal(env.$('login').hidden,false);assert.equal(env.$('user-picker').hidden,false);
  });
  await test('session failure leaves password login usable and can be manually retried without replaying POST',async()=>{
    const env=makeEnvironment(false,{}, {sessionReply:()=>response({error:'fixture session unavailable'},503)});await settle();
    assert.ok(env.$('notice-text').textContent.includes('自动登录暂不可用'));
    assert.equal(env.$('user-list').children.length,1);assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    env.$('user-list').children[0].onclick();await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
    assert.equal(env.calls.filter(call=>call.url==='/api/login').length,1);assert.equal(env.$('login').hidden,true);
    const retry=makeEnvironment(false,{}, {sessionReply:()=>response({error:'fixture unavailable'},500)});await settle();
    retry.routes.set('/api/session',()=>response({csrf:'retried-csrf',user:{id:'player',username:'Player',role:'user'}}));await retry.context.restoreSession();
    assert.equal(retry.calls.filter(call=>call.url==='/api/session').length,2);assert.equal(retry.calls.filter(call=>call.url==='/api/login').length,0);
    assert.equal(retry.$('login').hidden,true);
  });
  await test('stale remembered-session responses cannot replace a newer login or restore after logout',async()=>{
    for(const action of ['login','logout']){
      const pending=deferred(),env=makeEnvironment(false,{}, {sessionReply:()=>pending.promise});
      if(action==='login'){
        await env.context.refreshUsers();env.$('user-list').children[0].onclick();
        await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
      }else await env.$('logout').onclick();
      pending.resolve(response({csrf:'stale-csrf',user:{id:'old',username:'Stale Admin',role:'admin'}}));await settle();
      assert.equal(env.$('current-user').textContent.includes('Stale Admin'),false);
      assert.equal(env.$('login').hidden,action==='login');
      assert.equal(env.calls.filter(call=>call.url==='/api/status').length,action==='login'?1:0);
    }
  });
  await test('standard users can change their own password with CSRF and must explicitly log in again afterward',async()=>{
    const env=makeEnvironment();await settle();assert.equal(env.$('change-password').hidden,false);
    env.$('change-password').onclick();assert.equal(env.$('password-dialog').open,true);fillPasswordForm(env);
    await submitPassword(env);
    const request=env.calls.find(call=>call.url==='/api/account/password');assert.ok(request);
    assert.deepEqual(JSON.parse(request.options.body),{current_password:'fixture-current',new_password:'fixture-new-password',confirm_password:'fixture-new-password'});
    assert.equal(request.options.headers['X-CSRF-Token'],'csrf-fixture');assert.equal(request.options.credentials,'same-origin');
    assertEmptyPasswordForm(env);assert.equal(env.$('password-dialog').open,false);assert.equal(env.$('change-password').hidden,true);
    assert.equal(env.$('login').hidden,false);assert.equal(env.$('user-picker').hidden,false);assert.equal(env.$('notice-text').textContent,'密码已修改，请重新登录');
    assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    assert.equal(env.calls.filter(call=>call.url==='/api/session').length,1,'Password change must not try remembered-session recovery');
    assert.ok(env.calls.filter(call=>call.url==='/api/users').length>=1);
  });
  await test('password confirmation and current or new password bounds reject invalid forms before POST',async()=>{
    const env=makeEnvironment();await settle();env.$('change-password').onclick();
    for(const values of [['','valid-pass','valid-pass'],['c'.repeat(129),'valid-pass','valid-pass'],['current','short','short'],['current','n'.repeat(129),'n'.repeat(129)],['current','valid-pass','different-pass']]){
      fillPasswordForm(env,...values);await submitPassword(env);assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,0);
      assert.ok(env.$('notice-text').textContent.length>0);
    }
    assert.ok(html.includes('新密码需为 8–128 位英文字母、数字或英文符号，不含空格。修改后请重新登录。'));
    for(const size of [8,128]){
      const boundary=makeEnvironment();await settle();boundary.$('change-password').onclick();fillPasswordForm(boundary,'c','x'.repeat(size));await submitPassword(boundary);
      assert.equal(boundary.calls.filter(call=>call.url==='/api/account/password').length,1);
    }
  });
  await test('new passwords reject Chinese non-ASCII whitespace and controls while allowing English symbols',async()=>{
    const env=makeEnvironment();await settle();env.$('change-password').onclick();
    for(const candidate of ['新密码abc123','abcdefg中','abcdefgé','abcdefg😀',' abcdefgh','abcdefgh ','abcd efgh','abcd\nefgh','abcdefgh\n','abcdefgh\r\n','abcdefgh\u2028','abcd\tefgh','abcd\u007fefgh']){
      fillPasswordForm(env,'旧密码保持兼容',candidate);await submitPassword(env);
      assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,0,candidate);
      assert.equal(env.$('notice-text').textContent,'新密码只能包含英文字母、数字和英文符号，且不能包含空格。');
    }
    const punctuation='Ab12@/_!~#$%&*()+-={}[]:;,.?<>"\'\\`|';
    fillPasswordForm(env,'旧密码保持兼容',punctuation);await submitPassword(env);
    const request=env.calls.find(call=>call.url==='/api/account/password');assert.ok(request);
    assert.equal(JSON.parse(request.options.body).new_password,punctuation);assert.equal(JSON.parse(request.options.body).current_password,'旧密码保持兼容');
    assert.match(html,/<input id="new-password"[^>]*pattern="\[!-~\]\{8,128\}"/);
  });
  await test('creating user rejects Chinese and whitespace passwords before POST and accepts existing English punctuation',async()=>{
    const env=await adminEnvironment();env.$('new-username').value='New User';env.$('new-minecraft-name').value='NewMC';
    for(const candidate of ['中文密码abcd1234','Abcd1234é','Abcd 1234','Abcd1234 ','Abcd\n1234','Abcd1234\n','Abcd1234\r\n','Abcd1234\u2029','short','x'.repeat(129)]){
      env.$('new-user-password').value=candidate;
      await env.$('new-user-form').onsubmit({preventDefault(){},currentTarget:env.$('new-user-form')});
      assert.equal(env.calls.filter(call=>call.url==='/api/users'&&call.options.method==='POST').length,0,candidate);
      assert.ok(env.$('notice-text').textContent.includes('英文字母、数字和英文符号'));
    }
    env.$('new-user-password').value='Fixture@/_123';env.routes.set('/api/users',options=>options.method?response({id:'new'},201):response({users:env.users}));
    await env.$('new-user-form').onsubmit({preventDefault(){},currentTarget:env.$('new-user-form')});
    const request=env.calls.find(call=>call.url==='/api/users'&&call.options.method==='POST');assert.ok(request);assert.equal(JSON.parse(request.options.body).password,'Fixture@/_123');
    assert.match(html,/<input id="new-user-password"[^>]*pattern="\[!-~\]\{8,128\}"/);
  });
  await test('password submission prevents duplicates and server errors remain safe with manual retry only',async()=>{
    const env=makeEnvironment();await settle();env.$('change-password').onclick();fillPasswordForm(env);
    const pending=deferred();env.routes.set('/api/account/password',()=>pending.promise);const first=submitPassword(env);await submitPassword(env);
    assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,1);assert.equal(env.$('password-submit').disabled,true);
    pending.resolve(response({error:'<img src=x> 当前密码不正确'},403));await first;
    assert.equal(env.$('password-dialog').open,true);assert.equal(env.$('password-submit').disabled,false);
    assert.ok(env.$('notice-text').textContent.includes('<img src=x> 当前密码不正确'));assert.equal(env.$('login').hidden,true);
    await settle();assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,1);
    env.routes.set('/api/account/password',()=>response({ok:true}));await submitPassword(env);
    assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,2);assertEmptyPasswordForm(env);
  });
  await test('cancel close and Escape clear password fields and reopening never restores prior input',async()=>{
    const env=makeEnvironment();await settle();
    for(const action of ['cancel','close','escape']){
      env.$('change-password').onclick();fillPasswordForm(env);env.$('password-message').textContent='private error';
      if(action==='cancel')env.$('cancel-password').onclick();
      if(action==='close')env.$('password-dialog').close();
      if(action==='escape'){env.$('password-dialog').oncancel({});env.$('password-dialog').close();}
      assertEmptyPasswordForm(env);assert.equal(env.$('password-message').textContent,'');assert.equal(env.$('password-dialog').open,false);
      env.$('change-password').onclick();assertEmptyPasswordForm(env);env.$('cancel-password').onclick();
    }
    assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,0);
  });
  await test('logout and expired sessions close the password dialog and remove every secret field',async()=>{
    for(const action of ['logout','expired']){
      const env=makeEnvironment();await settle();env.$('change-password').onclick();fillPasswordForm(env);
      if(action==='logout')await env.$('logout').onclick();
      else {env.routes.set('/api/status',()=>response({error:'登录已过期'},401));await env.context.refreshStatus();}
      assertEmptyPasswordForm(env);assert.equal(env.$('password-dialog').open,false);assert.equal(env.$('change-password').hidden,true);
    }
  });
  await test('password endpoint session expiry clears dialog while late responses never overwrite a new login',async()=>{
    const expired=makeEnvironment();await settle();expired.$('change-password').onclick();fillPasswordForm(expired);
    expired.routes.set('/api/account/password',()=>response({error:'登录已过期'},401));await submitPassword(expired);
    assertEmptyPasswordForm(expired);assert.equal(expired.$('login').hidden,false);assert.equal(expired.$('password-dialog').open,false);
    for(const responseStatus of [200,403]){
      const env=makeEnvironment();await settle();env.$('change-password').onclick();fillPasswordForm(env);
      const pending=deferred();env.routes.set('/api/account/password',()=>pending.promise);const request=submitPassword(env);
      env.context.loggedIn(false);
      env.context.loggedIn(true,{id:'other',username:'Other Player',role:'user'});
      pending.resolve(response(responseStatus===200?{ok:true}:{error:'Old password error'},responseStatus));await request;
      assert.equal(env.$('current-user').textContent,'Other Player');assert.equal(env.$('login').hidden,true);assertEmptyPasswordForm(env);
      assert.equal(env.$('notice-text').textContent,'');assert.equal(env.$('notice-text').textContent.includes('密码已修改'),false);
      assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
    }
  });
  await test('anonymous callers cannot open or invoke password change even with filled fields',async()=>{
    const env=makeEnvironment(false);await settle();assert.equal(env.$('change-password').hidden,true);
    env.$('change-password').onclick();assert.equal(env.$('password-dialog').open,false);
    fillPasswordForm(env);await submitPassword(env);assert.equal(env.calls.filter(call=>call.url==='/api/account/password').length,0);
  });
  await test('login sends only bounded basic device fields and never supplies a client-side User-Agent',async()=>{
    const env=makeEnvironment(false,{navigator:{platform:'Win32',language:'zh-CN',hardwareConcurrency:16,deviceMemory:0.5,maxTouchPoints:0},screen:{width:1920,height:1080,colorDepth:24},Intl:{DateTimeFormat:()=>({resolvedOptions:()=>({timeZone:'Europe/London'})})}});await settle();
    env.$('user-list').children[0].onclick();env.$('password').value='fixture';
    await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
    const request=env.calls.find(call=>call.url==='/api/login');
    assert.deepEqual(JSON.parse(request.options.body).device,{platform:'Win32',language:'zh-CN',timezone:'Europe/London',screen_width:1920,screen_height:1080,color_depth:24,hardware_concurrency:16,device_memory:0.5,max_touch_points:0});
    assert.equal(Object.keys(request.options.headers).some(name=>name.toLowerCase()==='user-agent'),false);
  });
  await test('missing or privacy-blocked device APIs cannot prevent password login',async()=>{
    const blocked=new Proxy({},{get(){throw new Error('Privacy blocked');}});
    for(const browser of [{navigator:undefined,screen:undefined,Intl:undefined},{navigator:blocked,screen:blocked,Intl:blocked}]){
      const env=makeEnvironment(false,browser);await settle();env.$('user-list').children[0].onclick();
      await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
      const login=env.calls.find(call=>call.url==='/api/login');assert.ok(login);
      assert.deepEqual(JSON.parse(login.options.body).device,{});assert.equal(env.$('login').hidden,true);
    }
  });
  await test('malformed device fields are independently omitted and strings are short and free of controls',async()=>{
    const navigator={platform:'A'.repeat(200)+'\n',language:'zh\u0000-CN',hardwareConcurrency:Infinity,deviceMemory:NaN,maxTouchPoints:-1};
    Object.defineProperty(navigator,'unusedSerial',{get(){throw new Error('Must never read serial identifiers');}});
    const env=makeEnvironment(false,{navigator,screen:{width:999999999,height:1080.5,colorDepth:'24'},Intl:{DateTimeFormat:()=>({resolvedOptions:()=>({timeZone:'T'.repeat(200)})})}});await settle();env.$('user-list').children[0].onclick();
    await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
    const body=JSON.parse(env.calls.find(call=>call.url==='/api/login').options.body);
    assert.deepEqual(body.device,{platform:'A'.repeat(80),language:'zh-CN',timezone:'T'.repeat(80)});
  });
  await test('backend device-binding rejection remains an ordinary visible login error without polling or retries',async()=>{
    const env=makeEnvironment(false);await settle();env.$('user-list').children[0].onclick();
    env.routes.set('/api/login',()=>response({error:'此账号已绑定其他 Tailscale 设备'},403));
    await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});
    assert.ok(env.$('notice-text').textContent.includes('已绑定其他'));assert.equal(env.calls.filter(call=>call.url==='/api/status').length,0);
    assert.equal(env.calls.filter(call=>call.url==='/api/login').length,1);assert.equal(env.$('login-form').querySelector('button').disabled,false);
  });
  await test('switching selected users clears passwords and literal usernames cannot inject HTML',async()=>{
    const env=makeEnvironment(false);await settle();
    env.users=[{id:'unsafe',username:'<img src=x onerror=alert(1)>'}];
    await env.$('refresh-users').onclick();
    assert.equal(env.$('user-list').children[0].children[1].textContent,env.users[0].username);
    env.$('user-list').children[0].onclick();env.$('password').value='private';env.$('change-user').onclick();
    assert.equal(env.$('password').value,'');assert.equal(env.$('user-picker').hidden,false);assert.equal(env.$('login-form').hidden,true);
    assert.equal(env.calls.filter(call=>call.url==='/api/login').length,0);
  });
  await test('administrator sees full user list and can create users with csrf without retaining passwords',async()=>{
    const env=makeEnvironment(false);await settle();
    env.user={id:'admin',username:'Admin',role:'admin'};
    env.users=[{...env.user,minecraft_name:'AdminMC'},{id:'player',username:'Player',role:'user',minecraft_name:'PlayerMC'}];
    await env.context.refreshUsers();env.$('user-list').children[0].onclick();
    await env.$('login-form').onsubmit({preventDefault(){},currentTarget:env.$('login-form')});await settle();
    assert.equal(env.$('user-admin').hidden,false);assert.ok(env.$('current-user').textContent.includes('管理员'));
    assert.equal(env.$('admin-users').children[0].children[1].disabled,true);
    assert.ok(env.$('admin-users').children[1].children[0].textContent.includes('PlayerMC'));
    const userGets=env.calls.filter(call=>call.url==='/api/users'&&!call.options.method).length;
    await env.context.refreshStatus();await env.context.refreshStatus();
    assert.equal(env.calls.filter(call=>call.url==='/api/users'&&!call.options.method).length,userGets,'Status polling must not poll user directory');
    env.routes.set('/api/users',options=>options.method?response({user:{id:'new'}},201):response({users:env.users}));
    env.$('new-username').value='New User';env.$('new-user-password').value='created-fixture-password';env.$('new-minecraft-name').value='NewMC';
    await env.$('new-user-form').onsubmit({preventDefault(){},currentTarget:env.$('new-user-form')});
    const create=env.calls.find(call=>call.url==='/api/users'&&call.options.method==='POST');
    assert.deepEqual(JSON.parse(create.options.body),{username:'New User',password:'created-fixture-password',minecraft_name:'NewMC'});
    assert.equal(create.options.headers['X-CSRF-Token'],'csrf-fixture');assert.equal(env.$('new-user-password').value,'');
    await env.$('logout').onclick();
    assert.equal(env.$('user-admin').hidden,true);assert.equal(env.$('current-user').textContent,'');assert.equal(env.$('admin-users').children.length,0);
  });
  await test('deleting ordinary users requires confirmation csrf and displays backend errors while admin cannot be deleted',async()=>{
    const env=makeEnvironment();await settle();env.user={id:'admin',username:'Admin',role:'admin'};
    env.users=[env.user,{id:'player',username:'Player',role:'user'}];await env.context.refreshStatus();await settle();
    await env.context.deleteUser(env.user);
    assert.equal(env.calls.filter(call=>call.url==='/api/users/delete').length,0);
    assert.ok(env.$('notice-text').textContent.includes('不能删除'));
    env.routes.set('/api/users/delete',()=>response({error:'fixture delete rejected'},409));
    env.confirmValue=false;await env.context.deleteUser(env.users[1]);
    assert.equal(env.calls.filter(call=>call.url==='/api/users/delete').length,0);
    env.confirmValue=true;await env.context.deleteUser(env.users[1]);
    const request=env.calls.find(call=>call.url==='/api/users/delete');
    assert.deepEqual(JSON.parse(request.options.body),{id:'player'});assert.equal(request.options.headers['X-CSRF-Token'],'csrf-fixture');
    assert.ok(env.$('notice-text').textContent.includes('fixture delete rejected'));
  });
  await test('ordinary players cannot invoke user administration even by calling handlers directly',async()=>{
    const env=makeEnvironment();await settle();
    env.$('new-username').value='Bad';env.$('new-user-password').value='fixture';env.$('new-minecraft-name').value='BadMC';
    await env.$('new-user-form').onsubmit({preventDefault(){},currentTarget:env.$('new-user-form')});
    await env.context.deleteUser({id:'player',username:'Player',role:'user'});
    await env.context.changeUserRole({id:'player',username:'Player',role:'user'},'admin');
    assert.equal(env.calls.filter(call=>call.url.startsWith('/api/users')&&call.options.method==='POST').length,0);
    assert.equal(env.$('user-admin').hidden,true);
  });
  await test('all administrators can change another user role with confirmation csrf and busy protection',async()=>{
    const env=makeEnvironment();await settle();env.user={id:'moderator',username:'Moderator',role:'admin'};
    env.users=[{id:'player',username:'Player',role:'user'},env.user];await env.context.refreshStatus();await settle();
    assert.equal(env.$('user-admin').hidden,false);
    const controls=env.$('admin-users').children[0].children[2],select=controls.children[0],save=controls.children[1];
    assert.equal(select.value,'user');assert.equal(save.disabled,true);
    select.value='admin';select.onchange();assert.equal(save.disabled,false);
    env.confirmValue=false;await save.onclick();assert.equal(env.calls.filter(call=>call.url==='/api/users/role').length,0);
    env.confirmValue=true;const pending=deferred();env.routes.set('/api/users/role',()=>pending.promise);
    const first=save.onclick();await env.context.changeUserRole(env.users[0],'admin');
    assert.equal(env.calls.filter(call=>call.url==='/api/users/role').length,1);assert.equal(select.disabled,true);assert.equal(save.disabled,true);
    const request=env.calls.find(call=>call.url==='/api/users/role');assert.deepEqual(JSON.parse(request.options.body),{id:'player',role:'admin'});
    assert.equal(request.options.headers['X-CSRF-Token'],'csrf-fixture');assert.ok(env.confirms.at(-1).includes('Player')&&env.confirms.at(-1).includes('管理员'));
    env.users[0]={...env.users[0],role:'admin'};pending.resolve(response({user:env.users[0]}));await first;
    assert.equal(env.$('admin-users').children[0].children[2].children[0].value,'admin');
    assert.equal(env.$('admin-users').children[0].children[1].disabled,true);
    assert.ok(env.$('current-user').textContent.includes('Moderator'));
  });
  await test('Admin account is case-insensitively protected against downgrade and deletion',async()=>{
    const env=makeEnvironment();await settle();env.user={id:'moderator',username:'Moderator',role:'admin'};
    env.users=[{id:'root',username:'aDmIn',role:'admin'}];await env.context.refreshStatus();await settle();
    const row=env.$('admin-users').children[0];assert.equal(row.children[2].children[0].disabled,true);
    await env.context.changeUserRole(env.users[0],'user');await env.context.deleteUser(env.users[0]);
    assert.equal(env.calls.filter(call=>call.url==='/api/users/role'||call.url==='/api/users/delete').length,0);
    assert.ok(env.$('notice-text').textContent.includes('不能删除'));
  });
  await test('administrator can downgrade self and immediately loses management controls and stale status cannot restore them',async()=>{
    const env=makeEnvironment();await settle();env.user={id:'mod',username:'Moderator',role:'admin'};
    env.users=[env.user];await env.context.refreshStatus();await settle();
    const oldStatus=deferred();env.routes.set('/api/status',()=>oldStatus.promise);const refresh=env.context.refreshStatus();
    env.routes.set('/api/users/role',()=>response({user:{id:'mod',username:'Moderator',role:'user'}}));
    await env.context.changeUserRole(env.user,'user');
    assert.equal(env.$('user-admin').hidden,true);assert.equal(env.$('admin-users').children.length,0);
    assert.equal(env.$('current-user').textContent,'Moderator');assert.ok(env.$('notice-text').textContent.includes('标准用户'));
    oldStatus.resolve(response({csrf:'csrf-fixture',servers:env.servers,user:env.user}));await refresh;
    assert.equal(env.$('user-admin').hidden,true);
    await env.context.changeUserRole({id:'player',username:'Player',role:'user'},'admin');
    assert.equal(env.calls.filter(call=>call.url==='/api/users/role').length,1);
  });
  await test('role errors preserve existing privileges and allow correcting or retrying explicitly',async()=>{
    const env=makeEnvironment();await settle();env.user={id:'mod',username:'Moderator',role:'admin'};
    env.users=[{id:'player',username:'Player',role:'user'}];await env.context.refreshStatus();await settle();
    const controls=env.$('admin-users').children[0].children[2],select=controls.children[0],save=controls.children[1];select.value='admin';select.onchange();
    env.routes.set('/api/users/role',()=>response({error:'fixture role denied'},403));await save.onclick();
    assert.ok(env.$('notice-text').textContent.includes('fixture role denied'));
    assert.equal(select.disabled,false);assert.equal(save.disabled,false);assert.equal(env.$('user-admin').hidden,false);
    assert.equal(env.calls.filter(call=>call.url==='/api/users/role').length,1);
    await env.context.changeUserRole(env.users[0],'owner');assert.equal(env.calls.filter(call=>call.url==='/api/users/role').length,1);
  });
  await test('device records load only on click and filter by target user id with two-device limit',async()=>{
    const env=await adminEnvironment();env.devices=[deviceRecord(),deviceRecord('other',{id:'hidden',username:'Other',last_device:{tailscale:{hostname:'OTHER PRIVATE NODE'}}})];
    const row=env.$('admin-users').children[0],button=row.children[3],panel=row.children[4];
    assert.equal(button.textContent,'查看设备');assert.equal(panel.hidden,true);assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,0);
    await button.onclick();
    assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,1);assert.equal(panel.hidden,false);assert.equal(panel.open,true);
    assert.ok(content(panel).includes('设备 1/2'));assert.ok(!content(panel).includes('OTHER PRIVATE NODE'));assert.equal(button.textContent,'查看设备（1/2）');
    await env.context.refreshStatus();await env.context.refreshStatus();
    assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,1,'Status refresh must never poll device records');
    assert.equal(env.calls.filter(call=>call.url==='/api/users/devices'&&call.options.method==='POST').length,0);
  });
  await test('device details show first and latest snapshots resource values dates and literal text safely',async()=>{
    const env=await adminEnvironment(),record=deviceRecord();record.last_device.tailscale.hostname='<img src=x onerror=alert(1)>';
    env.devices=[record];await env.$('admin-users').children[0].children[3].onclick();
    const text=content(env.$('admin-users').children[0].children[4]);
    for(const field of ['<img src=x onerror=alert(1)>','首次设备信息','最近设备信息','First Laptop','100.100.100.10','node-123','windows','Fixture browser 1','Fixture browser 2','1920 × 1080','逻辑处理器数量','浏览器报告内存（GB）','触控点数量','Europe/London','首次登录时间','最近登录时间'])assert.ok(text.includes(field),'Missing device detail '+field);
    assert.ok(text.includes(env.get('timeLabel(1767225600000)')));
    assert.ok(text.includes(env.get("timeLabel(Date.parse('2026-02-01T12:00:00Z'))")));
    assert.ok(!/MAC|序列号/.test(text));
  });
  await test('empty and partial device records use explicit missing values and zero devices for every account',async()=>{
    const env=await adminEnvironment();await env.$('admin-users').children[1].children[3].onclick();
    const adminPanel=env.$('admin-users').children[1].children[4];assert.ok(content(adminPanel).includes('0/2'));assert.ok(content(adminPanel).includes('尚无设备记录'));
    env.devices=[{id:'partial',user_id:'player',first_seen:null,last_seen:'not a timestamp',first_device:{},last_device:{}}];
    await env.$('admin-users').children[0].children[3].onclick();
    const panel=env.$('admin-users').children[0].children[4];assert.ok(content(panel).includes('未提供'));assert.ok(!content(panel).includes('Invalid Date'));
    assert.ok(content(panel).includes('1/2'));
  });
  await test('ordinary users and anonymous callers cannot fetch device records through direct handlers',async()=>{
    for(const signedIn of [false,true]){
      const env=makeEnvironment(signedIn);await settle();
      await env.context.showUserDevices({id:'player',username:'Player'},{});
      assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,0);
    }
  });
  await test('logout clears loaded private device DOM and stale device requests cannot refill it',async()=>{
    const env=await adminEnvironment();env.devices=[deviceRecord()];
    const row=env.$('admin-users').children[0],panel=row.children[4];await row.children[3].onclick();assert.ok(content(panel).includes('First Laptop'));
    const pending=deferred();env.routes.set('/api/users/devices',()=>pending.promise);const loading=row.children[3].onclick();
    env.context.loggedIn(false);assert.equal(panel.hidden,true);assert.equal(content(panel),'');assert.equal(env.$('admin-users').children.length,0);
    pending.resolve(response({devices:[deviceRecord()],max_devices:2}));await loading;
    assert.equal(content(panel),'');assert.equal(env.$('admin-users').children.length,0);
  });
  await test('administrator downgrade invalidates pending private device requests immediately',async()=>{
    const env=await adminEnvironment(),pending=deferred();env.routes.set('/api/users/devices',()=>pending.promise);
    const row=env.$('admin-users').children[0],panel=row.children[4],loading=row.children[3].onclick();
    env.context.loggedIn(true,{id:'admin',username:'Admin',role:'user'});
    assert.equal(panel.hidden,true);assert.equal(content(panel),'');assert.equal(env.$('user-admin').hidden,true);
    pending.resolve(response({devices:[deviceRecord()],max_devices:2}));await loading;
    assert.equal(content(panel),'');assert.equal(env.$('admin-users').children.length,0);
  });
  await test('device fetch errors allow explicit retry and unauthorized responses clear private data',async()=>{
    const env=await adminEnvironment(),row=env.$('admin-users').children[0],button=row.children[3],panel=row.children[4];
    env.routes.set('/api/users/devices',()=>response({error:'fixture unavailable'},503));await button.onclick();
    assert.ok(env.$('notice-text').textContent.includes('fixture unavailable'));assert.equal(button.disabled,false);
    env.routes.set('/api/users/devices',()=>response({devices:[deviceRecord()],max_devices:2}));await button.onclick();assert.ok(content(panel).includes('First Laptop'));
    assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,2);
    env.user={id:'admin',username:'Admin',role:'user'};
    env.routes.set('/api/users/devices',()=>response({error:'设备记录访问权限不足'},403));await button.onclick();await settle();
    assert.equal(panel.hidden,true);assert.equal(content(panel),'');assert.equal(env.$('user-admin').hidden,true);
    assert.ok(env.$('notice-text').textContent.includes('权限不足'));
    const expired=await adminEnvironment(),oldPanel=expired.$('admin-users').children[0].children[4];
    expired.routes.set('/api/users/devices',()=>response({error:'登录已过期'},401));await expired.$('admin-users').children[0].children[3].onclick();
    assert.equal(oldPanel.hidden,true);assert.equal(content(oldPanel),'');assert.equal(expired.$('login').hidden,false);
  });
  await test('duplicate device clicks share no extra request and replacing user rows discards stale results',async()=>{
    const env=await adminEnvironment(),pending=deferred();env.routes.set('/api/users/devices',()=>pending.promise);
    const row=env.$('admin-users').children[0],panel=row.children[4],loading=row.children[3].onclick();await row.children[3].onclick();
    assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,1);
    await env.context.refreshUsers();pending.resolve(response({devices:[deviceRecord()],max_devices:2}));await loading;
    assert.equal(content(panel),'');assert.equal(panel.hidden,true);
    assert.ok(!content(env.$('admin-users')).includes('First Laptop'));
  });
  await test('anonymous user directory failure is retryable and never starts status polling',async()=>{
    const env=makeEnvironment(false);await settle();
    env.routes.set('/api/users',()=>response({error:'fixture unavailable'},503));await env.$('refresh-users').onclick();
    assert.ok(env.$('notice-text').textContent.includes('fixture unavailable'));assert.equal(env.$('refresh-users').disabled,false);
    env.routes.set('/api/users',()=>response([{id:'plain',username:'Plain array user'}]));await env.$('refresh-users').onclick();
    assert.equal(env.$('user-list').children[0].children[1].textContent,'Plain array user');
    assert.equal(env.calls.filter(call=>call.url==='/api/status').length,0);
  });
  await test('timestamps use numeric day/month/year and fixed 24-hour time', async () => {
    const env = makeEnvironment(); await settle();
    assert.equal(env.get('timeLabel(new Date(2026, 1, 1, 3, 4, 5).getTime())'), '01/02/2026 03:04:05');
    assert.ok(!source.includes('toLocaleString') && !source.includes('toLocaleTimeString'));
  });
  await test('historical completed shutdowns stay absent from cards and never show a login banner',async()=>{
    const env=makeEnvironment();await settle();
    env.servers[0].shutdown={status:'completed',deadline:1000,message:'服务器已保存并关闭'};
    await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').shutdownInfo.textContent"),'');
    assert.equal(env.get("cards.get('first').shutdownInfo.hidden"),true);
    assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('observed shutdown completion shows one five-second banner then disappears without replay',async()=>{
    const env=makeEnvironment();await settle();const deadline=Date.now()/1000+60;
    env.servers[0].shutdown={status:'scheduled',deadline,message:'Scheduled'};
    await env.context.refreshStatus();
    env.servers[0].shutdown={status:'completed',deadline,message:'服务器已保存并关闭'};
    await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,false);
    assert.ok(env.$('notice-text').textContent.includes('First Server')&&env.$('notice-text').textContent.includes('服务器已保存并关闭'));
    const timers=[...env.timers.values()].filter(item=>item.milliseconds===5000);
    assert.equal(timers.length,1);timers[0].callback();
    assert.equal(env.$('notice-banner').hidden,true);
    await env.context.refreshStatus();await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,true);
    assert.equal(env.get("cards.get('first').shutdownInfo.hidden"),true);
  });
  await test('logout clears shutdown banner and completed history never reappears on next login',async()=>{
    const env=makeEnvironment();await settle();const deadline=Date.now()/1000;
    env.servers[0].shutdown={status:'stopping',deadline,message:'Saving'};await env.context.refreshStatus();
    env.servers[0].shutdown={status:'completed',deadline,message:'服务器已保存并关闭'};await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,false);
    env.context.loggedIn(false);assert.equal(env.$('notice-banner').hidden,true);
    env.context.loggedIn(true);await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('cached shutdown completion waits for fresh confirmation without consuming its one-time banner',async()=>{
    const env=makeEnvironment();await settle();const deadline=Date.now()/1000+60;
    env.servers[0].shutdown={status:'scheduled',deadline,message:'Scheduled'};await env.context.refreshStatus();
    env.servers[0].shutdown={status:'completed',deadline,message:'服务器已保存并关闭'};
    env.routes.set('/api/status',()=>response({refreshing:true,snapshot_age_seconds:2,csrf:'fixture',user:env.user,servers:env.servers}));
    await env.context.refreshStatus();await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,true);assert.equal(env.get('shownShutdownCompletions.size'),0);
    env.routes.delete('/api/status');await env.context.refreshStatus();
    assert.match(env.$('notice-text').textContent,/服务器已保存并关闭/);assert.equal(env.get('shownShutdownCompletions.size'),1);
    [...env.timers.values()].find(value=>value.milliseconds===5000).callback();await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('available client uses same-origin ZIP link and missing or untrusted URL is disabled', async () => {
    const env = makeEnvironment(); await settle();
    env.servers[0].client = {name:'First Client',version:'1.0',size:1073741824,download_url:'/api/downloads/first'};
    await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').download.href"), '/api/downloads/first');
    assert.equal(env.get("cards.get('first').downloadLabel.textContent"),'下载客户端');
    assert.equal(env.get("cards.get('first').downloadMeta.textContent"),'CurseForge · 1.00 GB');
    assert.equal(env.get("cards.get('second').download.href"), undefined);
    env.servers[0].client.download_url = 'https://untrusted.invalid/file.zip';
    await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').download.href"), undefined);
    assert.equal(env.calls.filter(c=>c.options.method==='POST').length, 0);
  });
  await test('server archive metadata never produces a public download control',async()=>{
    const env=makeEnvironment();await settle();
    env.servers[0].server_download={size:1024,download_url:'/api/server-downloads/first'};
    await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').serverDownload"),undefined);
    assert.ok(!source.includes('/api/server-downloads/'));
  });
  await test('shutdown cancellation confirmation sends no request and offline servers cannot stop', async () => {
    const env = makeEnvironment(); await settle();
    assert.equal(env.get("cards.get('first').stop.hidden"),true);
    await env.context.shutdownServer('first');
    assert.equal(env.confirms.length, 0);
    env.servers[0].can_stop = true; env.servers[0].can_start = false;
    await env.context.refreshStatus(); env.confirmValue = false;
    assert.equal(env.get("cards.get('first').stop.hidden"),false);
    assert.equal(env.get("cards.get('first').stop.textContent"),'关服');
    await env.context.shutdownServer('first');
    assert.ok(env.confirms[0].includes('First Server') && env.confirms[0].includes('1 分钟'));
    assert.equal(env.calls.filter(c=>c.url==='/api/shutdown').length, 0);
  });
  await test('confirmed shutdown submits once, shows countdown and allows cancellation', async () => {
    const env = makeEnvironment(); await settle();
    env.servers[0].can_stop = true; env.servers[0].can_start = false;
    await env.context.refreshStatus(); const pending = deferred();
    env.routes.set('/api/shutdown',()=>pending.promise);
    const task = env.context.shutdownServer('first');
    await env.context.shutdownServer('first');
    assert.equal(env.calls.filter(c=>c.url==='/api/shutdown').length, 1);
    const plan = {status:'scheduled',deadline:Date.now()/1000+60,message:'Scheduled'};
    env.servers[0].shutdown = plan; env.servers[0].can_stop = false;
    pending.resolve(response(plan,202)); await task;
    assert.equal(env.get("cards.get('first').stop.textContent"), '取消关服');
    assert.equal(env.get("cards.get('first').start.disabled"), true);
    assert.ok(env.get("cards.get('first').shutdownInfo.textContent").startsWith('01:00'));
    const count = env.calls.length;
    plan.deadline = Date.now()/1000+49.5;
    env.context.refreshShutdownCountdown();
    assert.ok(env.get("cards.get('first').shutdownInfo.textContent").startsWith('00:50'));
    assert.equal(env.calls.length, count);
    env.routes.set('/api/cancel-shutdown',()=>{
      const result={status:'cancelled',deadline:plan.deadline,message:'Cancelled'};
      env.servers[0].shutdown=result; env.servers[0].can_stop=true;
      return response(result);
    });
    await env.context.shutdownServer('first');
    assert.equal(env.calls.filter(c=>c.url==='/api/cancel-shutdown').length,1);
    assert.equal(env.get("cards.get('first').stop.textContent"),'关服');
    assert.equal(env.get('shutdownBusy'),false);
  });
  await test('stopping disables controls and shutdown timeout does not stop status refresh', async () => {
    const env=makeEnvironment(); await settle();
    env.servers[0].can_stop=true; env.servers[0].can_start=false;
    await env.context.refreshStatus(); env.routes.set('/api/shutdown',hanging);
    const task=env.context.shutdownServer('first'); env.fireTimeout(); await task;
    assert.equal(env.get('shutdownBusy'),false);
    assert.ok(env.$('notice-text').textContent.includes('结果暂时未知'));
    env.servers[0].shutdown={status:'stopping',deadline:Date.now()/1000,message:'Saving'};
    await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').stop.disabled"),true);
    assert.equal(env.get("cards.get('first').start.disabled"),true);
    assert.equal(env.get("cards.get('first').stop.textContent"),'正在关服…');
  });
  await test('online-player policy uses an exact five-second banner without scheduling or retrying', async () => {
    const env=makeEnvironment(); await settle();
    env.servers[0].can_stop=true; env.servers[0].can_start=false; await env.context.refreshStatus();
    env.routes.set('/api/shutdown',()=>response({code:'players_online',title:'untrusted title',error:'untrusted body'},409));
    await env.context.shutdownServer('first');
    assert.equal(env.$('notice-banner').hidden,false);
    assert.equal(env.$('notice-title').textContent,'服务器安全策略中心');
    assert.equal(env.$('notice-text').textContent,'服务器正在使用，请等待玩家全部退出后关闭。');
    assert.equal(env.calls.filter(c=>c.url==='/api/shutdown').length,1);
    assert.equal(env.get("cards.get('first').server.shutdown"),undefined);
    assert.equal(env.get('shutdownBusy'),false);
    const timeout=[...env.timers.values()].find(timer=>timer.milliseconds===5000);assert.ok(timeout);timeout.callback();
    assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('observed cancellation appears once and polling or relogin cannot replay it', async () => {
    const env=makeEnvironment();await settle();const deadline=Date.now()/1000+60;
    env.servers[0].shutdown={status:'scheduled',deadline,message:'Scheduled'};await env.context.refreshStatus();
    env.servers[0].shutdown={status:'cancelled',deadline,code:'players_online',message:'服务器正在使用，请等待玩家全部退出后关闭。'};
    await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,false);
    [...env.timers.values()].find(timer=>timer.milliseconds===5000).callback();
    await env.context.refreshStatus();await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
    assert.equal(env.get("cards.get('first').shutdownInfo.textContent"),'');
    env.context.loggedIn(false);env.context.loggedIn(true,env.user);await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('historical cancelled and failed shutdown messages are absent on login', async () => {
    for(const status of ['cancelled','failed']){
      const env=makeEnvironment();await settle();env.servers[0].shutdown={status,deadline:1000,code:'players_online',message:'Old cancellation'};
      await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
      assert.equal(env.get("cards.get('first').shutdownInfo.textContent"),'');
      assert.ok(!html.includes('<dialog id="safety-policy"'));
    }
  });
  await test('confirmation cancellation never posts a start request', async () => {
    const env = makeEnvironment(); await settle(); env.confirmValue = false;
    await env.context.startServer('first');
    assert.equal(env.calls.filter(call => call.url === '/api/start').length, 0);
    assert.ok(env.confirms[0].includes('First Server'));
    assert.equal(env.get('launchBusy'), false);
  });
  await test('confirmation posts exactly once and double click is blocked', async () => {
    const env = makeEnvironment(); await settle(); const pending = deferred();
    env.routes.set('/api/start', () => pending.promise);
    const start = env.context.startServer('first');
    await env.context.startServer('first');
    assert.equal(env.calls.filter(call => call.url === '/api/start').length, 1);
    pending.resolve(response({message: '已启动'}, 202)); await start; await settle();
    const post = env.calls.find(call => call.url === '/api/start');
    assert.equal(post.options.method, 'POST'); assert.deepEqual(JSON.parse(post.options.body), {id: 'first'});
    assert.equal(env.get('launchBusy'), false); assert.ok(!env.$('log-viewer').hidden);
  });
  await test('status request timeout releases lock and later stopped/ended status restores same card', async () => {
    const env = makeEnvironment(); await settle(); const card = env.get("cards.get('first').card");
    env.routes.set('/api/status', hanging);
    const request = env.context.refreshStatus(); env.fireTimeout(); await request;
    assert.equal(env.get('statusBusy'), false); assert.ok(env.$('notice-text').textContent.includes('超时'));
    env.routes.delete('/api/status'); env.servers = [env.server('first', false, 'running')]; await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').start.disabled"), true);
    env.servers = [env.server('first', true, 'ended')]; await env.context.refreshStatus();
    assert.equal(env.get("cards.get('first').start.disabled"), false);
    assert.equal(env.get("cards.get('first').status.textContent"), '已结束');
    assert.equal(env.get("cards.get('first').card"), card);
  });
  await test('start timeout reports unknown result and leaves status refresh operational', async () => {
    const env = makeEnvironment(); await settle(); env.routes.set('/api/start', hanging);
    const start = env.context.startServer('first'); env.fireTimeout(120000); await start;
    assert.equal(env.get('launchBusy'), false); assert.equal(env.get('statusBusy'), false);
    assert.ok(env.$('notice-text').textContent.includes('结果暂时未知'));
    assert.ok(env.$('notice-text').textContent.includes('请勿盲目重复点击'));
    assert.ok(env.$('status-updated').textContent.startsWith('状态更新于'));
  });
  await test('logs use GET and literal text, preserve scroll, and honor auto-refresh switch', async () => {
    const env = makeEnvironment(); await settle(); const pane = env.$('log-text');
    env.routes.set('/api/logs/first', () => response({text: '<img src=x onerror=alert(1)>', exists: true, updated_at: 1, truncated: true}));
    env.context.selectLogs('first'); await settle();
    assert.equal(pane.textContent, '<img src=x onerror=alert(1)>');
    const logCall = env.calls.find(call => call.url === '/api/logs/first');
    assert.equal(logCall.options.method, undefined); assert.equal(logCall.options.body, undefined);
    pane.scrollTop = 150;
    env.routes.set('/api/logs/first', () => response({text: 'new lines', exists: true, updated_at: 2}));
    await env.context.refreshLogs(true); assert.equal(pane.scrollTop, 150);
    pane.scrollTop = 790;
    env.routes.set('/api/logs/first', () => response({text: 'newer lines', exists: true, updated_at: 3}));
    await env.context.refreshLogs(true); assert.equal(pane.scrollTop, pane.scrollHeight);
    env.$('auto-logs').checked = false; const count = env.calls.length;
    await env.context.refreshLogs(); assert.equal(env.calls.length, count);
    await env.context.refreshLogs(true); assert.equal(env.calls.length, count + 1);
  });
  await test('switching servers ignores stale log response and loads selected server', async () => {
    const env = makeEnvironment(); await settle(); const pending = deferred();
    env.routes.set('/api/logs/first', () => pending.promise);
    env.routes.set('/api/logs/second', () => response({text: 'SECOND_SERVER', exists: true}));
    env.context.selectLogs('first'); env.context.selectLogs('second');
    pending.resolve(response({text: 'STALE_FIRST_SERVER', exists: true})); await settle(); await settle();
    assert.equal(env.$('log-text').textContent, 'SECOND_SERVER');
    assert.ok(env.$('log-title').textContent.includes('Second Server'));
    assert.equal(env.get('logsBusy'), false);
  });
  await test('log timeout releases lock and can refresh again', async () => {
    const env = makeEnvironment(); await settle(); env.routes.set('/api/logs/first', hanging);
    env.context.selectLogs('first'); env.fireTimeout(); await settle();
    assert.equal(env.get('logsBusy'), false);
    env.routes.delete('/api/logs/first'); await env.context.refreshLogs(true);
    assert.equal(env.$('log-text').textContent, 'Initial log');
  });
  await test('logout clears logs and stale replies cannot repopulate them', async () => {
    const env = makeEnvironment(); await settle(); const pending = deferred();
    env.routes.set('/api/logs/first', () => pending.promise); env.context.selectLogs('first');
    await env.$('logout').onclick(); pending.resolve(response({text: 'PRIVATE_OLD_LOG', exists: true})); await settle();
    assert.equal(env.$('log-text').textContent, ''); assert.equal(env.$('log-viewer').hidden, true);
    assert.equal(env.get('cards.size'), 0); assert.equal(env.get('authenticated'), false);
  });
  await test('status and log polling report each outage once and allow a new banner after recovery',async()=>{
    const env=makeEnvironment();await settle();
    const expire=()=>{const timer=[...env.timers.values()].find(item=>item.milliseconds===5000);assert.ok(timer);timer.callback();};
    env.routes.set('/api/status',()=>response({error:'status fixture unavailable'},503));
    await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,false);
    assert.equal(env.$('message').hidden,true);assert.equal(env.$('message').textContent,'');
    expire();await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
    env.routes.delete('/api/status');await env.context.refreshStatus();
    env.routes.set('/api/status',()=>response({error:'status fixture unavailable'},503));
    await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,false);expire();
    env.routes.set('/api/logs/first',()=>response({error:'logs fixture unavailable'},503));
    env.context.selectLogs('first');await settle();assert.match(env.$('notice-text').textContent,/logs fixture/);
    expire();await env.context.refreshLogs(true);assert.equal(env.$('notice-banner').hidden,true);
    env.routes.delete('/api/logs/first');await env.context.refreshLogs(true);
    env.routes.set('/api/logs/first',()=>response({error:'logs fixture unavailable'},503));
    await env.context.refreshLogs(true);assert.equal(env.$('notice-banner').hidden,false);
  });
  await test('server deletion controls are administrator-only and direct ordinary or anonymous calls never request deletion',async()=>{
    const env=makeEnvironment();await settle();assert.equal(env.get("cards.get('first').remove.hidden"),true);
    await env.context.deleteServer('first');assert.equal(env.calls.filter(call=>call.url==='/api/servers/delete').length,0);assert.equal(env.confirms.length,0);
    const admin=await adminEnvironment();const first=admin.get("cards.get('first').remove");
    assert.equal(first.hidden,false);assert.equal(first.disabled,false);assert.equal(first.textContent,'删除服务器');
    await admin.context.refreshStatus();await admin.context.refreshStatus();assert.equal(admin.get("cards.get('first').remove"),first);
    assert.equal(admin.get("cards.get('first').card.children[4].children.filter(child=>child.textContent==='删除服务器').length"),1);
    admin.user={...admin.user,role:'user'};admin.context.loggedIn(true,admin.user);
    assert.equal(first.hidden,true);await admin.context.deleteServer('first');
    assert.equal(admin.calls.filter(call=>call.url==='/api/servers/delete').length,0);
    admin.context.loggedIn(false);await admin.context.deleteServer('first');assert.equal(admin.get('cards.size'),0);
    assert.equal(admin.calls.filter(call=>call.url==='/api/servers/delete').length,0);
  });
  await test('server deletion requires a definitely stopped startable state and no shutdown plan',async()=>{
    const env=await adminEnvironment();
    for(const server of [
      {...env.server('first',false,'running'),can_stop:true},env.server('first',false,'starting'),
      env.server('first',true,'unknown'),env.server('first',false,'stopped'),
      {...env.server('first'),shutdown:{status:'scheduled',deadline:Date.now()/1000+60}},
      {...env.server('first'),shutdown:{status:'stopping',deadline:Date.now()/1000}},
    ]){
      env.servers[0]=server;await env.context.refreshStatus();assert.equal(env.get("cards.get('first').remove.disabled"),true);
      await env.context.deleteServer('first');
    }
    assert.equal(env.calls.filter(call=>call.url==='/api/servers/delete').length,0);assert.equal(env.confirms.length,0);
    env.servers[0]=env.server('first',true,'ended');await env.context.refreshStatus();assert.equal(env.get("cards.get('first').remove.disabled"),false);
  });
  await test('server deletion confirmation names the selected server and backup folder and cancellation sends nothing',async()=>{
    const env=await adminEnvironment();env.confirmValue=false;
    await env.context.deleteServer('first');assert.equal(env.calls.filter(call=>call.url==='/api/servers/delete').length,0);
    assert.match(env.confirms[0],/First Server/);assert.ok(env.confirms[0].includes('D:\\MinecraftServer_Backup'));
    assert.equal(env.get('serverDeleteBusy'),false);assert.equal(env.get("cards.get('first').remove.disabled"),false);
  });
  await test('confirmed deletion sends only the server ID with CSRF and clears removed cards and late private logs',async()=>{
    const env=await adminEnvironment(),pending=deferred();
    env.routes.set('/api/logs/first',()=>pending.promise);env.context.selectLogs('first');
    env.routes.set('/api/servers/delete',()=>{env.servers=env.servers.filter(server=>server.id!=='first');return response({message:'服务器已删除并保留备份。',backup_name:'First_20261130'});});
    const before=env.calls.filter(call=>call.url==='/api/status').length;
    await env.context.deleteServer('first');
    const calls=env.calls.filter(call=>call.url==='/api/servers/delete');assert.equal(calls.length,1);
    assert.equal(calls[0].options.method,'POST');assert.deepEqual(JSON.parse(calls[0].options.body),{id:'first'});
    assert.equal(calls[0].options.headers['X-CSRF-Token'],'csrf-fixture');assert.equal(calls[0].options.credentials,'same-origin');
    assert.equal(env.get("cards.has('first')"),false);assert.equal(env.get('selectedLog'),null);
    assert.equal(env.$('log-viewer').hidden,true);assert.equal(env.$('log-text').textContent,'');assert.equal(env.$('log-info').textContent,'');
    assert.ok(env.calls.filter(call=>call.url==='/api/status').length>before);
    pending.resolve(response({text:'PRIVATE_DELETED_SERVER_LOG',exists:true}));await settle();assert.equal(env.$('log-text').textContent,'');
    assert.equal(env.$('notice-text').textContent,'服务器已删除并保留备份。');
    const expiry=[...env.timers.values()].find(timer=>timer.milliseconds===5000);assert.ok(expiry);expiry.callback();assert.equal(env.$('notice-banner').hidden,true);
    assert.equal(env.get('serverDeleteBusy'),false);assert.equal(env.get('deletingServerId'),null);
  });
  await test('deletion waits up to sixty seconds while ordinary status requests retain their ten-second timeout',async()=>{
    const env=await adminEnvironment();env.routes.set('/api/servers/delete',hanging);
    const deletion=env.context.deleteServer('first');
    const deletionCall=env.calls.find(call=>call.url==='/api/servers/delete');
    const deletionTimer=[...env.timers.values()].find(timer=>timer.milliseconds===60000);
    assert.ok(deletionTimer);assert.equal(deletionCall.options.signal.aborted,false);
    assert.equal([...env.timers.values()].some(timer=>timer.milliseconds===10000),false);
    assert.equal(env.get("cards.get('first').remove.textContent"),'正在备份…');
    env.routes.set('/api/status',hanging);const status=env.context.refreshStatus();env.fireTimeout();await status;
    assert.equal(deletionCall.options.signal.aborted,false);assert.equal(env.get('serverDeleteBusy'),true);
    assert.equal(env.get("cards.get('first').remove.textContent"),'正在备份…');
    env.routes.delete('/api/status');deletionTimer.callback();await deletion;
    assert.equal(deletionCall.options.signal.aborted,true);assert.equal(env.get('serverDeleteBusy'),false);assert.equal(env.get('deletingServerId'),null);
    assert.equal(env.get("cards.has('first')"),true);assert.equal(env.get("cards.get('first').remove.textContent"),'删除服务器');
    assert.equal(env.get("cards.get('first').remove.disabled"),false);assert.match(env.$('notice-text').textContent,/结果暂时未知/);
    assert.equal(env.calls.filter(call=>call.url==='/api/servers/delete').length,1);
    assert.equal([...env.timers.values()].some(timer=>timer.milliseconds===60000),false);
  });
  await test('deletion blocks duplicate requests and concurrent start or shutdown actions until the request finishes',async()=>{
    const env=await adminEnvironment(),pending=deferred();env.routes.set('/api/servers/delete',()=>pending.promise);
    const task=env.context.deleteServer('first');await env.context.deleteServer('first');await env.context.deleteServer('second');
    await env.context.startServer('second');await env.context.shutdownServer('second');
    assert.equal(env.calls.filter(call=>call.url==='/api/servers/delete').length,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/start'||call.url==='/api/shutdown').length,0);
    assert.equal(env.get('serverDeleteBusy'),true);assert.equal(env.get("cards.get('second').start.disabled"),true);assert.equal(env.get("cards.get('second').remove.disabled"),true);
    assert.equal(env.get("cards.get('first').remove.textContent"),'正在备份…');assert.equal(env.get("cards.get('second').remove.textContent"),'删除服务器');
    pending.resolve(response({error:'服务器仍在运行，不能删除'},409));await task;
    assert.equal(env.get('serverDeleteBusy'),false);assert.equal(env.get("cards.has('first')"),true);
    assert.match(env.$('notice-text').textContent,/仍在运行/);assert.equal(env.get("cards.get('first').remove.disabled"),false);
    assert.equal(env.get("cards.get('first').remove.textContent"),'删除服务器');assert.equal(env.get('deletingServerId'),null);
  });
  await test('a pending start or shutdown prevents deletion of another card',async()=>{
    const starting=await adminEnvironment(),start=deferred();starting.routes.set('/api/start',()=>start.promise);
    const startTask=starting.context.startServer('first');await starting.context.deleteServer('second');
    assert.equal(starting.calls.filter(call=>call.url==='/api/servers/delete').length,0);
    start.resolve(response({message:'启动中'}));await startTask;await settle();
    const stopping=await adminEnvironment(),stop=deferred();stopping.servers[0]={...stopping.server('first',false,'running'),can_stop:true};await stopping.context.refreshStatus();
    stopping.routes.set('/api/shutdown',()=>stop.promise);const stopTask=stopping.context.shutdownServer('first');await stopping.context.deleteServer('second');
    assert.equal(stopping.calls.filter(call=>call.url==='/api/servers/delete').length,0);
    stop.resolve(response({status:'scheduled',deadline:Date.now()/1000+60,message:'已预约'}));await stopTask;
  });
  await test('backup rejection keeps the server and shows a transient error without automatic retries',async()=>{
    const env=await adminEnvironment();env.routes.set('/api/servers/delete',()=>response({error:'备份失败，服务器保留'},409));
    await env.context.deleteServer('first');assert.equal(env.get("cards.has('first')"),true);assert.equal(env.get('serverDeleteBusy'),false);
    assert.match(env.$('notice-text').textContent,/备份失败/);const timer=[...env.timers.values()].find(item=>item.milliseconds===5000);assert.ok(timer);timer.callback();
    assert.equal(env.$('notice-banner').hidden,true);assert.equal(env.calls.filter(call=>call.url==='/api/servers/delete').length,1);
    await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('expired deletion sessions clear private state while a late response cannot affect a new login',async()=>{
    const env=await adminEnvironment();env.routes.set('/api/servers/delete',()=>response({error:'请先登录'},401));
    await env.context.deleteServer('first');assert.equal(env.get('authenticated'),false);assert.equal(env.get('cards.size'),0);assert.equal(env.get('serverDeleteBusy'),false);
    const late=await adminEnvironment(),pending=deferred();late.routes.set('/api/servers/delete',()=>pending.promise);
    const task=late.context.deleteServer('first');late.context.loggedIn(false);late.get("authVersion++; loggedIn(true,{id:'new-player',username:'NewPlayer',role:'user'});");
    pending.resolve(response({message:'OLD_DELETE_RESULT'}));await task;assert.equal(late.get('currentUser.id'),'new-player');assert.notEqual(late.$('notice-text').textContent,'OLD_DELETE_RESULT');
  });
  await test('status removal by another administrator also clears the selected server log',async()=>{
    const env=makeEnvironment();await settle();env.context.selectLogs('first');await settle();assert.equal(env.$('log-viewer').hidden,false);
    env.servers=env.servers.filter(server=>server.id!=='first');await env.context.refreshStatus();
    assert.equal(env.get('selectedLog'),null);assert.equal(env.$('log-viewer').hidden,true);assert.equal(env.$('log-text').textContent,'');
  });
  await test('world manager is available to ordinary users and serializes with start shutdown and administrator deletion',async()=>{
    const env=await adminEnvironment();let busy=false;const opens=[],states=[];
    env.context.window.WorldPanel={isBusy:()=>busy,updateControls(){},setAuthenticated(active,id){states.push({active,id});},setServers(){},setStatusUnavailable(){},open(id){opens.push(id);}};
    env.context.updateButtons();const entry=env.get("cards.get('first')");entry.worlds.onclick();assert.deepEqual(opens,['first']);
    busy=true;env.context.updateButtons();assert.equal(entry.start.disabled,true);assert.equal(entry.stop.disabled,true);assert.equal(entry.remove.disabled,true);assert.equal(entry.worlds.disabled,true);
    const before=env.calls.length;await env.context.startServer('first');await env.context.shutdownServer('first');await env.context.deleteServer('first');entry.worlds.onclick();assert.equal(env.calls.length,before);assert.deepEqual(opens,['first']);
    busy=false;env.context.loggedIn(true,{id:'ordinary',username:'Player',role:'user'});env.context.updateButtons();assert.equal(entry.worlds.disabled,false);entry.worlds.onclick();assert.equal(opens.length,2);
    env.context.loggedIn(false);entry.worlds.onclick();assert.equal(opens.length,2);assert.equal(states.at(-1).active,false);
  });
  await test('a failed status poll marks world actions unknown until a successful refresh',async()=>{
    const env=makeEnvironment();await settle();let unknown=0,updates=0;
    env.context.window.WorldPanel={isBusy:()=>false,updateControls(){},setAuthenticated(){},setServers(){updates++;},setStatusUnavailable(){unknown++;}};
    env.routes.set('/api/status',()=>response({error:'fixture connection error'},503));await env.context.refreshStatus();assert.equal(unknown,1);assert.equal(updates,0);
    env.routes.delete('/api/status');await env.context.refreshStatus();assert.equal(updates,1);
  });
  await test('visible tab refreshes status and UI includes readonly log and author footer', async () => {
    const env = makeEnvironment(); await settle(); const before = env.calls.filter(call => call.url === '/api/status').length;
    env.events.get('visibilitychange')(); await settle();
    assert.equal(env.calls.filter(call => call.url === '/api/status').length, before + 1);
    assert.ok(html.includes('© 2026 Minecraft Server Manage System')); assert.ok(html.includes('不支持输入或执行指令'));
    assert.ok(!/contenteditable|<textarea|id="command"/.test(html));
  });
  await test('gateway management receives current role and serializes with game and world operations',async()=>{
    const env=await adminEnvironment();let busy=false;const opens=[],states=[];
    env.context.window.GatewayPanel={isBusy:()=>busy,updateControls(){},setAuthenticated(active,id,role){states.push({active,id,role});},setServers(){},setStatusUnavailable(){},open(id){opens.push(id);}};
    env.context.loggedIn(true,env.user);env.context.updateButtons();const entry=env.get("cards.get('first')");
    entry.gateway.onclick();assert.deepEqual(opens,['first']);assert.equal(states.at(-1).role,'admin');
    busy=true;env.context.updateButtons();for(const control of ['start','stop','remove','worlds','gateway'])assert.equal(entry[control].disabled,true);
    const before=env.calls.length;await env.context.startServer('first');await env.context.shutdownServer('first');await env.context.deleteServer('first');entry.worlds.onclick();entry.gateway.onclick();assert.equal(env.calls.length,before);assert.deepEqual(opens,['first']);
    busy=false;env.context.loggedIn(true,{id:'ordinary',username:'Player',role:'user'});entry.gateway.onclick();assert.equal(opens.length,2);assert.equal(states.at(-1).role,'user');
    env.context.loggedIn(false);entry.gateway.onclick();assert.equal(opens.length,2);assert.equal(states.at(-1).active,false);
  });
  await test('gateway controls receive status failure and recovery without anonymous polling',async()=>{
    const env=makeEnvironment();await settle();let unknown=0,updates=0;
    env.context.window.GatewayPanel={isBusy:()=>false,updateControls(){},setAuthenticated(){},setServers(){updates++;},setStatusUnavailable(){unknown++;}};
    env.routes.set('/api/status',()=>response({error:'fixture connection error'},503));await env.context.refreshStatus();assert.equal(unknown,1);
    env.routes.delete('/api/status');await env.context.refreshStatus();assert.equal(updates,1);
  });
  await test('new asynchronous lobby failures show a red warning once after a submitted start',async()=>{
    const env=makeEnvironment();await settle();env.routes.set('/api/start',()=>{env.servers[0]={...env.server('first',false,'starting'),gateway_enabled:true};return response({message:'正在启动大厅'},202);});
    await env.context.startServer('first');env.servers[0]={...env.server('first',true,'failed'),label:'大厅启动未完成',gateway_enabled:true,
      gateway_failure:{id:'a'.repeat(32),kind:'lobby',message:'大厅运行进程异常退出，请查看服务器日志。'}};
    await env.context.refreshStatus();assert.equal(env.$('notice-title').textContent,'大厅启动失败');assert.equal(env.$('notice-banner')['data-kind'],'error');assert.match(env.$('notice-text').textContent,/First Server.*大厅运行进程异常退出/);
    const timer=[...env.timers.values()].find(value=>value.milliseconds===5000);assert.ok(timer);timer.callback();assert.equal(env.$('notice-banner').hidden,true);
    await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('an immediate failed startup is caught by the first status following the accepted POST',async()=>{
    const env=makeEnvironment();await settle();env.routes.set('/api/start',()=>{env.servers[0]={...env.server('first',true,'failed'),gateway_failure:{id:'b'.repeat(32),kind:'lobby',message:'立即启动失败'}};return response({message:'开始启动'},202);});
    await env.context.startServer('first');assert.equal(env.$('notice-banner')['data-kind'],'error');assert.match(env.$('notice-text').textContent,/立即启动失败/);
  });
  await test('cached failure metadata cannot finish a pending launch or consume the next fresh failure warning',async()=>{
    const env=makeEnvironment();await settle();
    env.routes.set('/api/start',()=>response({message:'开始启动'},202));
    env.servers[0]={...env.server('first',true,'failed'),gateway_failure:{id:'6'.repeat(32),kind:'backend',message:'缓存中的旧失败'}};
    env.routes.set('/api/status',()=>response({refreshing:true,snapshot_age_seconds:2,csrf:'fixture',user:env.user,servers:env.servers}));
    await env.context.startServer('first');await env.context.refreshStatus();
    assert.equal(env.get("pendingGatewayLaunches.has('first')"),true);
    assert.doesNotMatch(env.$('notice-text').textContent,/缓存中的旧失败/);
    assert.equal(env.get("observedGatewayFailures.get('first')"),null);
    env.routes.delete('/api/status');env.servers[0].gateway_failure={id:'7'.repeat(32),kind:'backend',message:'本次启动依赖失败'};
    await env.context.refreshStatus();assert.equal(env.get("pendingGatewayLaunches.has('first')"),false);
    assert.match(env.$('notice-text').textContent,/本次启动依赖失败.*请联系管理员/);
    [...env.timers.values()].find(value=>value.milliseconds===5000).callback();await env.context.refreshStatus();
    assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('a historical startup failure is silent on the initial login snapshot and after relogin',async()=>{
    const env=makeEnvironment(false);await settle();env.servers[0].gateway_failure={id:'c'.repeat(32),kind:'lobby',message:'HISTORICAL_FAILURE'};
    env.get("authVersion++;loggedIn(true,{id:'player',username:'Player',role:'user'});");await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
    env.context.loggedIn(false);env.get("authVersion++;loggedIn(true,{id:'player',username:'Player',role:'user'});");await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('a second launch can show a new event but cannot replay the previous failure',async()=>{
    const env=makeEnvironment();await settle();env.servers[0].gateway_failure={id:'d'.repeat(32),kind:'proxy',message:'第一次代理失败'};await env.context.refreshStatus();
    const timer=[...env.timers.values()].find(value=>value.milliseconds===5000);timer.callback();env.servers[0].gateway_failure=null;await env.context.refreshStatus();
    env.servers[0].gateway_failure={id:'e'.repeat(32),kind:'backend',message:'新的后端失败'};await env.context.refreshStatus();assert.match(env.$('notice-text').textContent,/新的后端失败/);
    [...env.timers.values()].find(value=>value.milliseconds===5000).callback();env.servers[0].gateway_failure={id:'d'.repeat(32),kind:'proxy',message:'旧失败'};await env.context.refreshStatus();assert.equal(env.$('notice-banner').hidden,true);
  });
  await test('legacy startup failure labels still warn for a pending client launch without failure metadata',async()=>{
    const env=makeEnvironment();await settle();env.routes.set('/api/start',()=>{env.servers[0]={...env.server('first',true,'failed'),label:'大厅启动未完成'};return response({message:'启动中'},202);});
    await env.context.startServer('first');assert.equal(env.$('notice-banner')['data-kind'],'error');assert.match(env.$('notice-text').textContent,/启动失败.*查看服务器日志/);
  });
  await test('startup rejection responses are errors and never trigger repeated write retries',async()=>{
    const env=makeEnvironment();await settle();env.routes.set('/api/start',()=>response({error:'大厅端口已被占用'},409));await env.context.startServer('first');
    assert.equal(env.$('notice-banner')['data-kind'],'error');assert.match(env.$('notice-text').textContent,/端口已被占用/);assert.equal(env.calls.filter(call=>call.url==='/api/start').length,1);
  });
  await test('startup warnings cannot expose private paths or credentials from malformed server metadata',async()=>{
    const env=makeEnvironment();await settle();env.servers[0].gateway_failure={id:'f'.repeat(32),kind:'lobby',message:'C:\\PRIVATE\\lobby password=HIDDEN'};await env.context.refreshStatus();
    assert.match(env.$('notice-text').textContent,/大厅启动失败.*查看服务器日志/);assert.doesNotMatch(env.$('notice-text').textContent,/PRIVATE|HIDDEN/);
  });
  await test('dialog and server card failure messages share a deduplication key',async()=>{
    const env=makeEnvironment();await settle();env.get("window.PanelNotice.show('dialog warning',{key:'gateway-failure:first:'+'1'.repeat(32),kind:'error'});");
    const firstTimer=[...env.timers.values()].find(value=>value.milliseconds===5000);env.servers[0].gateway_failure={id:'1'.repeat(32),kind:'lobby',message:'card warning'};await env.context.refreshStatus();
    assert.equal(env.$('notice-text').textContent,'dialog warning');assert.equal([...env.timers.values()].find(value=>value.milliseconds===5000),firstTimer);
  });
  await test('a stale status response containing a startup failure cannot warn in a later login scope',async()=>{
    const env=makeEnvironment();await settle();const pending=deferred();env.routes.set('/api/status',()=>pending.promise);const task=env.context.refreshStatus();
    env.context.loggedIn(false);env.get("authVersion++;loggedIn(true,{id:'new-player',username:'NewPlayer',role:'user'});");
    pending.resolve(response({csrf:'old',user:{id:'player',username:'Player',role:'user'},servers:[{...env.server('first'),gateway_failure:{id:'2'.repeat(32),kind:'lobby',message:'STALE_FAILURE'}}]}));await task;assert.equal(env.$('notice-banner').hidden,true);assert.equal(env.get('currentUser.id'),'new-player');
  });
  await test('startup failure banners retain the specific reason and append administrator guidance only once',async()=>{
    const env=makeEnvironment();await settle();env.servers[0].gateway_failure={id:'3'.repeat(32),kind:'lobby',message:'大厅启动时依赖加载失败。'};await env.context.refreshStatus();
    assert.equal(env.$('notice-text').textContent,'First Server：大厅启动时依赖加载失败。请联系管理员。');
    env.servers[0].gateway_failure={id:'4'.repeat(32),kind:'proxy',message:'代理端口占用。请联系管理员。'};await env.context.refreshStatus();assert.equal(env.$('notice-text').textContent,'First Server：代理端口占用。请联系管理员。');assert.equal((env.$('notice-text').textContent.match(/请联系管理员/g)||[]).length,1);
  });
  await test('synchronous startup failures include administrator guidance without changing uncertain timeouts',async()=>{
    const env=makeEnvironment();await settle();env.routes.set('/api/start',()=>response({error:'大厅必需文件缺失。'},500));await env.context.startServer('first');assert.equal(env.$('notice-text').textContent,'大厅必需文件缺失。请联系管理员。');
    const uncertain=makeEnvironment();await settle();uncertain.routes.set('/api/start',()=>hanging(uncertain.calls.at(-1).options));const task=uncertain.context.startServer('first');uncertain.fireTimeout(120000);await task;assert.match(uncertain.$('notice-text').textContent,/结果暂时未知/);assert.doesNotMatch(uncertain.$('notice-text').textContent,/请联系管理员/);
  });
  await test('enabled supported gateways offer an authenticated tiny selector update alongside the full client',async()=>{
    const env=makeEnvironment();await settle();
    const metadata={available:true,download_url:'/api/client-components/first',filename:'mc-world-selector-client-forge-1.20.1-1.1.0.jar',version:'1.1.0',size:20420};
    env.servers[0]={...env.servers[0],gateway_enabled:true,client_selector:metadata,
      client:{available:true,download_url:'/api/downloads/first',filename:'fixture-client.zip',size:1048576}};
    await env.context.refreshStatus();const entry=env.get("cards.get('first')");
    assert.equal(entry.selector.hidden,false);assert.equal(entry.selector.textContent,'下载选档组件');
    assert.equal(entry.selector.href,metadata.download_url);assert.equal(entry.selector.download,metadata.filename);
    assert.equal(entry.selectorHint.hidden,false);assert.match(entry.selectorHint.textContent,/CurseForge.*mods.*重启客户端/);
    assert.equal(entry.download.hidden,false);assert.equal(entry.download.href,'/api/downloads/first');
    assert.equal(env.calls.filter(call=>call.url.startsWith('/api/client-components/')).length,0,'status polling must not trigger automatic downloads');
    env.servers[0]={...env.servers[0],gateway_enabled:false};await env.context.refreshStatus();
    assert.equal(entry.selector.hidden,true);assert.equal(entry.selectorHint.hidden,true);assert.equal(entry.selector.href,undefined);assert.equal(entry.selector.download,undefined);
    env.servers[0]={...env.servers[0],gateway_enabled:true,client_selector:null};await env.context.refreshStatus();assert.equal(entry.selector.hidden,true);
  });
  await test('selector downloads reject external URLs malformed filenames and invalid metadata',async()=>{
    const env=makeEnvironment();await settle();const good={available:true,download_url:'/api/client-components/first',filename:'selector.jar',version:'1.1.0',size:20420};
    for(const changed of [{download_url:'https://outside.example/selector.jar'},{download_url:'javascript:alert(1)'},
      {download_url:'/api/client-components/second'},{filename:'../selector.jar'},{filename:'selector.jar\r\nX-Test: evil'},
      {filename:'<img>.jar'},{size:0},{size:8*1024*1024+1},{size:'20420'},{available:false}]){
      env.servers[0]={...env.servers[0],gateway_enabled:true,client_selector:{...good,...changed}};await env.context.refreshStatus();
      const entry=env.get("cards.get('first')");assert.equal(entry.selector.hidden,true,JSON.stringify(changed));assert.equal(entry.selector.href,undefined);
    }
    env.servers[0]={...env.servers[0],gateway_enabled:true,client_selector:good};await env.context.refreshStatus();assert.equal(env.get("cards.get('first').selector.hidden"),false);
    env.context.loggedIn(false);assert.equal(env.get('cards.size'),0);assert.equal(env.$('servers').children.length,0);
  });
  await test('a late status with selector metadata cannot repopulate cards after logout',async()=>{
    const env=makeEnvironment();await settle();const pending=deferred();env.routes.set('/api/status',()=>pending.promise);
    const task=env.context.refreshStatus();env.context.loggedIn(false);
    pending.resolve(response({csrf:'old',user:env.user,servers:[{...env.server('first'),gateway_enabled:true,
      client_selector:{available:true,download_url:'/api/client-components/first',filename:'selector.jar',version:'1.1.0',size:20000}}]}));
    await task;assert.equal(env.get('authenticated'),false);assert.equal(env.get('cards.size'),0);assert.equal(env.$('servers').children.length,0);
  });
  await test('card downloads and world actions occupy two stable paired rows while primary actions stay direct',async()=>{
    const env=await adminEnvironment(),entry=env.get("cards.get('first')");
    assert.deepEqual(entry.downloadsRow.children,[entry.download,entry.selector]);assert.deepEqual(entry.worldsRow.children,[entry.worlds,entry.gateway]);
    for(const control of ['start','logs','stop','remove'])assert.equal(entry[control].parentNode,entry.actions);
    assert.equal(entry.downloadsRow.parentNode,entry.actions);assert.equal(entry.worldsRow.parentNode,entry.actions);
    const row=entry.downloadsRow,label=entry.downloadLabel,worlds=entry.worldsRow;
    await env.context.refreshStatus();assert.equal(entry.downloadsRow,row);assert.equal(entry.downloadLabel,label);assert.equal(entry.worldsRow,worlds);
  });
  await test('a single available download fills its row and unavailable clients never gain a link',async()=>{
    const env=makeEnvironment();await settle();const entry=env.get("cards.get('first')");
    env.servers[0]={...env.servers[0],gateway_enabled:true,client_selector:{available:true,download_url:'/api/client-components/first',filename:'selector.jar',version:'1.1.0',size:20420}};
    await env.context.refreshStatus();assert.equal(entry.download.hidden,true);assert.equal(entry.selector.hidden,false);assert.equal(entry.download.href,undefined);
    env.servers[0].client={download_url:'/api/downloads/first',size:1073741824};await env.context.refreshStatus();
    assert.equal(entry.download.hidden,false);assert.equal(entry.selector.hidden,false);assert.equal(entry.download['aria-label'],'下载客户端 · CurseForge · 1.00 GB');
    env.servers[0].gateway_enabled=false;await env.context.refreshStatus();assert.equal(entry.download.hidden,false);assert.equal(entry.selector.hidden,true);
    env.servers[0].client=null;await env.context.refreshStatus();assert.equal(entry.download.hidden,false);assert.equal(entry.selector.hidden,true);assert.equal(entry.downloadLabel.textContent,'客户端暂不可用');assert.equal(entry.downloadMeta.hidden,true);assert.equal(entry.download.href,undefined);
  });
  await test('background status and log polls keep controls steady while explicit refresh remains guarded',async()=>{
    const env=makeEnvironment();await settle();const status=deferred();env.routes.set('/api/status',()=>status.promise);
    const silent=env.context.refreshStatus();assert.equal(env.$('refresh-status').disabled,false);assert.equal(env.get('statusBusy'),true);
    status.resolve(response({csrf:'fixture',user:env.user,servers:env.servers}));await silent;assert.equal(env.$('refresh-status').disabled,false);
    const manualStatus=deferred();env.routes.set('/api/status',()=>manualStatus.promise);const explicit=env.context.refreshStatus(true);assert.equal(env.$('refresh-status').disabled,true);
    manualStatus.resolve(response({csrf:'fixture',user:env.user,servers:env.servers}));await explicit;assert.equal(env.$('refresh-status').disabled,false);
    env.context.selectLogs('first');await settle();const logs=deferred();env.routes.set('/api/logs/first',()=>logs.promise);
    const silentLogs=env.context.refreshLogs();assert.equal(env.$('refresh-logs').disabled,false);assert.equal(env.get('logsBusy'),true);
    logs.resolve(response({text:'Initial log',exists:true}));await silentLogs;assert.equal(env.$('refresh-logs').disabled,false);
    const manualLogs=deferred();env.routes.set('/api/logs/first',()=>manualLogs.promise);const explicitLogs=env.context.refreshLogs(true);assert.equal(env.$('refresh-logs').disabled,true);
    manualLogs.resolve(response({text:'Initial log',exists:true}));await explicitLogs;assert.equal(env.$('refresh-logs').disabled,false);
  });
  await test('ordinary status polling preserves open password fields device panels and unchanged log scroll',async()=>{
    const env=await adminEnvironment();env.devices=[deviceRecord('player')];const view=env.get("deviceViews.get('player')");
    await env.context.showUserDevices({id:'player',username:'Player'},view);const first=view.panel.children[0];
    env.context.selectLogs('first');await settle();env.$('log-text').scrollTop=175;
    env.context.openPasswordDialog();fillPasswordForm(env,'unchanged-current','unchanged-next');env.$('password-dialog').scrollTop=40;
    const showCount=env.$('password-dialog').showCount;
    for(let i=0;i<3;i++){await env.context.refreshStatus();await env.context.refreshLogs();}
    assert.equal(env.$('password-dialog').open,true);assert.equal(env.$('password-dialog').showCount,showCount);assert.equal(env.$('password-dialog').scrollTop,40);
    assert.equal(env.$('current-password').value,'unchanged-current');assert.equal(env.$('new-password').value,'unchanged-next');assert.equal(env.$('confirm-password').value,'unchanged-next');
    assert.equal(view.panel.open,true);assert.equal(view.panel.hidden,false);assert.equal(view.panel.children[0],first);assert.equal(env.$('log-text').scrollTop,175);
    assert.equal(env.calls.filter(call=>call.url==='/api/users/devices').length,1);
  });
  await test('pending initial snapshots retry once per second inside one chain without errors or undefined cards',async()=>{
    const env=makeEnvironment(false);await settle();env.context.loggedIn(true,env.user);let reads=0;
    env.routes.set('/api/status',()=>++reads<=2?response({pending:true,retry_after:1,csrf:'pending-csrf',user:env.user},202):response({csrf:'ready-csrf',user:env.user,servers:env.servers}));
    const task=env.context.refreshStatus(true);await settle();assert.equal(reads,1);assert.equal(env.get('cards.size'),0);assert.equal(env.get('authenticated'),true);assert.equal(env.$('notice-banner').hidden,true);
    for(const tick of env.intervals)tick();await settle();assert.equal(reads,1);
    env.fireTimeout(1000);await settle();assert.equal(reads,2);assert.equal(env.$('notice-banner').hidden,true);
    env.fireTimeout(1000);assert.equal(await task,true);assert.equal(reads,3);assert.equal(env.get('cards.size'),2);assert.equal(env.get('csrf'),'ready-csrf');assert.equal(env.$('refresh-status').disabled,false);
  });
  await test('pending background snapshots keep existing cards and a queued manual request remains single flight',async()=>{
    const env=makeEnvironment();await settle();const entry=env.get("cards.get('first')");let reads=0;
    env.routes.set('/api/status',()=>++reads===1?response({pending:true,retry_after:1,csrf:'pending',user:env.user},202):response({csrf:'ready',user:env.user,servers:env.servers}));
    const task=env.context.refreshStatus();await settle();const queued=env.context.refreshStatus(true),shared=env.context.refreshStatus(false);await settle();
    assert.equal(reads,1);assert.equal(env.get("cards.get('first')"),entry);assert.equal(env.$('notice-banner').hidden,true);assert.equal(env.$('refresh-status').disabled,false);
    env.fireTimeout(1000);await Promise.all([task,queued,shared]);await settle();assert.equal(reads,3);assert.equal(env.get("cards.get('first')"),entry);assert.equal(env.$('refresh-status').disabled,false);
  });
  await test('a pending retry cannot fetch an old session and a newer login receives its own snapshot',async()=>{
    const env=makeEnvironment();await settle();let reads=0;
    env.routes.set('/api/status',()=>++reads===1?response({pending:true,user:env.user,csrf:'old'},202):response({user:env.user,csrf:'new',servers:env.servers}));
    const old=env.context.refreshStatus();await settle();env.context.loggedIn(false);env.user={id:'new-user',username:'NewUser',role:'user'};env.get('authVersion++');env.context.loggedIn(true,env.user);
    const current=env.context.refreshStatus(true);env.fireTimeout(1000);await Promise.all([old,current]);await settle();
    assert.equal(reads,2);assert.equal(env.get('currentUser.id'),'new-user');assert.equal(env.get('csrf'),'new');assert.equal(env.$('notice-banner').hidden,true);assert.equal(env.get('cards.size'),2);
    env.routes.set('/api/status',()=>response({pending:true},202));const last=env.context.refreshStatus();await settle();env.context.loggedIn(false);const before=env.calls.length;env.fireTimeout(1000);await last;assert.equal(env.calls.length,before);
  });
  await test('unchanged warm and degraded cached snapshots retain every card node without DOM churn',async()=>{
    const env=makeEnvironment();await settle();env.servers[0]={...env.servers[0],gateway_enabled:true,
      client:{download_url:'/api/downloads/first',size:1048576},client_selector:{available:true,download_url:'/api/client-components/first',filename:'selector.jar',size:20000,version:'1.1.0'}};
    await env.context.refreshStatus();const entry=env.get("cards.get('first')");let age=.3;
    env.routes.set('/api/status',()=>response({refreshing:true,snapshot_age_seconds:age,csrf:'fixture',user:env.user,servers:env.servers}));
    const nodes=['title','status','port','start','stop','remove','worlds','gateway','shutdownInfo','download','downloadLabel','downloadMeta','selector','selectorHint'].map(key=>[key,entry[key]]);
    const writes=watchWrites(nodes);for(let i=0;i<5;i++)await env.context.refreshStatus();assert.deepEqual(writes,[]);assert.equal(entry.start.disabled,false);
    age=6;env.servers[0]={...env.servers[0],can_start:false,can_stop:false};await env.context.refreshStatus();assert.equal(entry.start.disabled,true);
    writes.length=0;for(let i=0;i<5;i++)await env.context.refreshStatus();assert.deepEqual(writes,[]);assert.equal(env.get("cards.get('first')"),entry);assert.equal(env.$('notice-banner').hidden,true);
    env.routes.delete('/api/status');env.servers[0]={...env.servers[0],can_start:true};await env.context.refreshStatus();assert.equal(entry.start.disabled,false);
  });
  await test('cached snapshots keep a stable refresh label instead of claiming a new observation time',async()=>{
    const env=makeEnvironment();await settle();assert.match(env.$('status-updated').textContent,/^状态更新于 /);
    env.routes.set('/api/status',()=>response({refreshing:true,snapshot_age_seconds:2,csrf:'fixture',user:env.user,servers:env.servers}));
    await env.context.refreshStatus();assert.equal(env.$('status-updated').textContent,'正在刷新，显示最近一次状态');
    const writes=watchWrites([['status-updated',env.$('status-updated')]]);
    for(let index=0;index<5;index++)await env.context.refreshStatus();
    assert.deepEqual(writes,[]);
    env.routes.delete('/api/status');await env.context.refreshStatus();
    assert.match(env.$('status-updated').textContent,/^状态更新于 /);assert.equal(writes.length,1);
  });
  await test('an old session maintenance response cannot redirect or sign out a newer session',async()=>{
    const env=makeEnvironment();await settle();const redirects=[];env.context.window.location={pathname:'/',replace:value=>redirects.push(value)};const pending=deferred();env.routes.set('/api/status',()=>pending.promise);
    const task=env.context.refreshStatus();env.context.loggedIn(false);env.get('authVersion++');env.user={id:'new-user',username:'NewUser',role:'admin'};env.context.loggedIn(true,env.user);
    pending.resolve(response({code:'maintenance',error:'旧维护响应',maintenance_enabled:true},503));await task;
    assert.equal(env.get('authenticated'),true);assert.equal(env.get('currentUser.id'),'new-user');assert.equal(env.get('maintenanceActive'),false);assert.deepEqual(redirects,[]);
  });
  await test('network deadlines remain ten seconds and timeout text permits server-side busy processing',async()=>{
    const env=makeEnvironment();await settle();env.routes.set('/api/status',()=>hanging(env.calls.at(-1).options));const task=env.context.refreshStatus();env.fireTimeout(10000);await task;
    assert.match(env.$('notice-text').textContent,/网站或网络可能繁忙/);assert.doesNotMatch(env.$('notice-text').textContent,/请检查 Tailscale/);assert.equal(env.get('statusBusy'),false);
  });
  console.log(`${passed} frontend behavior tests passed; no real servers or browser sessions touched`);
})().catch(error => { console.error(error); process.exitCode = 1; });

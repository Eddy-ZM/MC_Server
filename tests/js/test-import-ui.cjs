'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname,'..','..','panel','imports.js'),'utf8');
const html = fs.readFileSync(path.join(__dirname,'..','..','panel','imports.html.fragment'),'utf8');
const ID = 'a'.repeat(32);
const observedProperties=new Set(['hidden','disabled','value','checked','textContent','open','scrollTop','className','title','href','download']);
class Element {
  constructor(tag='div',record=()=>{}) { this.tagName=tag; this.children=[]; this.hidden=false; this.disabled=false; this.value=''; this.checked=false; this.files=[]; this.textContent=''; this.open=false; this.scrollTop=0; this.scrollHeight=500; this.clientHeight=100; this.className=''; this.attributes=new Map(); this.events=new Map(); this.record=record; this.classList={contains:name=>this.className.split(/\s+/).includes(name),toggle:(name,enabled)=>{const names=new Set(this.className.split(/\s+/).filter(Boolean)); if(enabled===undefined)enabled=!names.has(name); if(enabled)names.add(name);else names.delete(name);this.className=[...names].join(' ');return enabled;}};
    return new Proxy(this,{set(target,key,value,receiver){if(observedProperties.has(key))record(target,key,value);return Reflect.set(target,key,value,receiver);}});
  }
  append(...nodes) { this.record(this,'append',nodes.length);for(const node of nodes){node.parentNode=this;this.children.push(node);} }
  replaceChildren(...nodes) { this.record(this,'replaceChildren',nodes.length);this.children=[];this.append(...nodes); }
  remove() { if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(x=>x!==this); }
  setAttribute(name,value){this.record(this,'attribute:'+name,String(value));this.attributes.set(name,String(value));if(!['href','download'].includes(name))this[name]=String(value);}
  getAttribute(name){return this.attributes.has(name)?this.attributes.get(name):null;}
  removeAttribute(name){this.record(this,'removeAttribute:'+name,null);this.attributes.delete(name);delete this[name];}
  get href(){return this.attributes.has('href')?this.attributes.get('href'):undefined;}
  set href(value){this.setAttribute('href',value);}
  get download(){return this.attributes.has('download')?this.attributes.get('download'):undefined;}
  set download(value){this.setAttribute('download',value);}
  addEventListener(name,callback){this.events.set(name,callback);}
  showModal(){this.open=true;}
  close(){const active=this.open;this.open=false;if(active&&typeof this.onclose==='function')this.onclose();if(active&&this.events.has('close'))this.events.get('close')({target:this});}
  focus(){}
  get value(){return this._value;}
  set value(value){this._value=value;if(value==='')this.files=[];}
  set innerHTML(value){throw new Error('Unsafe HTML rendering');}
}
const settle=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const response=(data,status=200)=>({ok:status<400,status,json:async()=>data});
function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return{promise,resolve,reject};}
function file(name='Pack.zip',size=9*1024*1024){return{name,size,slices:[],slice(start,end){this.slices.push([start,end]);return{size:end-start,start,end};},arrayBuffer(){throw new Error('Whole-file reads are forbidden');}};}
function environment(){
  const elements=new Map(),intervals=new Map(),timers=new Map(),events=new Map(),calls=[],routes=new Map(),writes=[];let counter=0;
  const record=(element,key,value)=>writes.push({id:element.fixtureId||element.tagName,key,value});
  const env={calls,routes,intervals,timers,writes,jobs:[],readyRefreshes:0,job:{id:ID,filename:'Pack.zip',name:'Pack',status:'uploading',uploaded:0,size:0,message:'Uploading'}};
  const document={hidden:false,getElementById(id){if(!elements.has(id)){const element=new Element('div',record),tag=html.match(new RegExp('<[^>]+\\bid=["\']'+id+'["\'][^>]*>'));element.fixtureId=id;if(tag){const style=tag[0].match(/\bclass=["']([^"']*)["']/);if(style)element.className=style[1];if(/\shidden(?:\s|>|=)/.test(tag[0]))element.hidden=true;for(const value of tag[0].matchAll(/\b(aria-[\w-]+)=["']([^"']*)["']/g))element.setAttribute(value[1],value[2]);}elements.set(id,element);}return elements.get(id);},createElement(tag){return new Element(tag,record);},addEventListener(name,callback){events.set(name,callback);}};
  env.$=id=>document.getElementById(id);env.$('import-kind').value='auto';env.$('import-panel').hidden=true;
  const window={refreshStatus(){env.readyRefreshes++;}};
  const sandbox={document,window,AbortController,console,
    setTimeout(callback,ms){const id=++counter;timers.set(id,{callback,ms});return id;},clearTimeout(id){timers.delete(id);},
    setInterval(callback,ms){const id=++counter;intervals.set(id,{callback,ms});return id;},clearInterval(id){intervals.delete(id);},
    fetch:async(url,options)=>{
      calls.push({url,options});if(routes.has(url))return routes.get(url)(options);
      if(url==='/api/imports'&&!options.method)return response({jobs:env.jobs});
      if(url==='/api/imports'){const data=JSON.parse(options.body);env.job={...env.job,size:data.size,filename:data.filename,status:'uploading',uploaded:0};env.jobs=[env.job];return response({job:env.job,chunk_size:4194304});}
      if(url===`/api/imports/${ID}/upload`){env.job={...env.job,uploaded:Number(options.headers['X-Upload-Offset'])+options.body.size};env.jobs=[env.job];return response({job:env.job,uploaded:env.job.uploaded});}
      if(url===`/api/imports/${ID}/start`){env.job={...env.job,status:'analyzing',message:'Checking'};env.jobs=[env.job];return response({job:env.job});}
      if(url===`/api/imports/${ID}`)return response({job:env.job});
      throw new Error('Unexpected endpoint '+url);
    }};
  window.setTimeout=sandbox.setTimeout;window.clearTimeout=sandbox.clearTimeout;
  const context=vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'..','..','panel','notifications.js'),'utf8'),context);
  vm.runInContext(source,context);
  env.panel=window.ImportPanel;env.events=events;
  env.open=()=>env.panel.open();
  env.close=()=>env.panel.close();
  env.login=async(open=true)=>{env.panel.setCsrf('fixture-csrf');env.panel.setAuthenticated(true);if(open)env.open();await settle();};
  env.submit=()=>env.$('import-form').onsubmit({preventDefault(){}});
  env.choose=(selected=file())=>{env.$('import-file').files=[selected];env.$('import-eula').checked=true;return selected;};
  env.inputName=value=>{const input=env.$('import-name');input.value=value;const handler=input.oninput||input.events.get('input');assert.equal(typeof handler,'function','Project name requires an input handler');handler({target:input,currentTarget:input});};
  env.fireTimer=ms=>{const timer=[...timers.values()].find(value=>value.ms===ms);assert.ok(timer);timer.callback();};
  env.refresh=async()=>{await env.$('import-refresh').onclick();await settle();};
  env.poll=async()=>{for(const timer of [...intervals.values()])timer.callback();await settle();};
  env.track=async(job={})=>{await env.login();env.choose(file('Pack.zip',128));await env.submit();env.job={...env.job,...job};await env.refresh();};
  return env;
}
(async()=>{
  let passed=0;async function test(name,run){await run();passed++;console.log('PASS: '+name);}
  await test('anonymous import UI makes no requests and no polling timer',async()=>{
    const env=environment();await settle();env.events.get('visibilitychange')();await env.submit();await settle();
    assert.equal(env.calls.length,0);assert.equal(env.intervals.size,0);assert.equal(env.$('import-panel').hidden,true);
  });
  await test('login only exposes the import button without opening a dialog or loading historical jobs',async()=>{
    const env=environment();await env.login(false);env.panel.setAuthenticated(true);env.panel.setCsrf('updated');await settle();
    assert.equal(env.intervals.size,0);assert.equal(env.calls.length,0);assert.equal(env.$('import-panel').hidden,false);assert.equal(env.$('import-dialog').open,false);
    env.open();assert.equal(env.$('import-dialog').open,true);assert.equal(env.calls.length,0);assert.equal(env.$('import-detail').hidden,true);
  });
  await test('file, extension, size, project-name and EULA validation happen before upload',async()=>{
    const env=environment();await env.login();const count=env.calls.length;
    await env.submit();assert.ok(env.$('notice-text').textContent.includes('请选择'));
    env.choose(file('Bad.exe'));await env.submit();assert.ok(env.$('notice-text').textContent.includes('ZIP'));
    env.choose(file('Large.zip',11*1024**3));await env.submit();assert.ok(env.$('notice-text').textContent.includes('10 GB'));
    env.choose();env.$('import-eula').checked=false;await env.submit();assert.ok(env.$('notice-text').textContent.includes('EULA'));
    env.$('import-eula').checked=true;env.$('import-name').value='D:\\server';await env.submit();
    assert.equal(env.calls.length,count);assert.match(env.$('notice-text').textContent,/命名|格式/);
  });
  await test('common archive extensions upload through the same bounded chunk API',async()=>{
    for(const filename of ['Client.zip','Client.MRPACK','Client.7z','Client.rar','Instance.tar','Instance.tar.gz','Instance.TGZ']){
      const env=environment();await env.login();env.choose(file(filename,128));await env.submit();
      const created=env.calls.find(call=>call.url==='/api/imports'&&call.options.method==='POST');
      assert.ok(created,'Archive extension should be accepted: '+filename);
      assert.equal(JSON.parse(created.options.body).filename,filename);
      assert.equal(env.calls.filter(call=>call.url.endsWith('/upload')).length,1);
      assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,1);
    }
    for(const filename of ['Client.exe','Client.zip.exe','Client.gz','Client.rar.001']){
      const env=environment();await env.login();env.choose(file(filename,128));await env.submit();
      assert.equal(env.calls.filter(call=>call.options.method==='POST').length,0,filename);
      assert.ok(env.$('notice-text').textContent.includes('ZIP'));
    }
  });
  await test('project-name hint is gray by default and first input does not turn invalid text red',async()=>{
    const env=environment();await env.login();
    const rule=env.$('import-name-rule');assert.ok(rule.className.split(/\s+/).includes('import-name-note'));
    assert.equal(rule.className.split(/\s+/).includes('is-invalid'),false);
    assert.notEqual(env.$('import-name').getAttribute('aria-invalid'),'true');
    env.inputName('Only Pack');
    assert.equal(rule.className.split(/\s+/).includes('is-invalid'),false);
    assert.notEqual(env.$('import-name').getAttribute('aria-invalid'),'true');
  });
  await test('invalid project name turns hint red and blocks every upload request until corrected',async()=>{
    const env=environment();await env.login();env.choose(file('Pack.zip',128));env.inputName('Only Pack');
    await env.submit();
    assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),true);
    assert.equal(env.$('import-name').getAttribute('aria-invalid'),'true');
    assert.equal(env.calls.filter(call=>call.options.method==='POST').length,0);
    env.inputName('Pack 1.2 Forge47.3.12');
    assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),false);
    assert.notEqual(env.$('import-name').getAttribute('aria-invalid'),'true');
    await env.submit();
    assert.equal(env.calls.filter(call=>call.url==='/api/imports'&&call.options.method==='POST').length,1);
    assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,1);
  });
  await test('clearing an invalid project name restores gray hint and permits automatic naming',async()=>{
    const env=environment();await env.login();env.choose(file('Pack.zip',128));env.inputName('Only Pack');await env.submit();
    env.inputName('');
    assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),false);
    assert.notEqual(env.$('import-name').getAttribute('aria-invalid'),'true');
    await env.submit();
    const create=env.calls.find(call=>call.url==='/api/imports'&&call.options.method==='POST');
    assert.ok(create);assert.equal(JSON.parse(create.options.body).name,'');
    assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,1);
  });
  await test('Forge NeoForge Fabric versions accept v prefixes adjacent tokens and safe punctuation normalization',async()=>{
    for(const name of ['Pack 1.2 Forge47.3.12','Pack v2.0 NeoForge21.1.172','Pack1.2Fabric0.16.10','Pack 1.2 Fabric v0.16.10','Pack:2 Forge47.4','Pack 1.2 Quilt0.24.0','Pack 1.2 Vanilla1.20.1','整合包 2 原版1.21.1']){
      const env=environment();await env.login();env.choose(file('Pack.zip',128));env.inputName(name);await env.submit();
      const create=env.calls.find(call=>call.url==='/api/imports'&&call.options.method==='POST');
      assert.ok(create,'Valid project name was blocked: '+name);
      assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),false,name);
      assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,1,name);
      if(name.includes(':'))assert.equal(JSON.parse(create.options.body).name,name,'Validation normalizes punctuation while preserving the submitted display name');
    }
  });
  await test('missing pack name pack version or supported loader version cannot create import jobs',async()=>{
    for(const name of ['Only Pack','Pack Forge47.3.12','Pack 1.2 Forge','1.2 Forge47.3.12','Pack 1.2']){
      const env=environment();await env.login();env.choose(file('Pack.zip',128));env.inputName(name);await env.submit();
      assert.equal(env.calls.filter(call=>call.options.method==='POST').length,0,'Invalid project name was accepted: '+name);
      assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),true,name);
      assert.equal(env.$('import-name').getAttribute('aria-invalid'),'true',name);
    }
  });
  await test('backend invalid_project_name marks name red and never uploads or starts a job',async()=>{
    const env=environment();await env.login();env.choose(file('Pack.zip',128));env.inputName('Pack 1.2 Forge47.3.12');
    env.routes.set('/api/imports',options=>options.method?response({error:'项目命名格式不正确',code:'invalid_project_name'},400):response({jobs:[]}));
    await env.submit();
    assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),true);
    assert.equal(env.$('import-name').getAttribute('aria-invalid'),'true');
    assert.equal(env.calls.filter(call=>call.url.endsWith('/upload')||call.url.endsWith('/start')).length,0);
    assert.equal(env.calls.filter(call=>call.options.method==='POST').length,1);
    assert.equal(env.$('import-submit').disabled,false);
  });
  await test('logout clears invalid name and restores neutral hint including first-edit behavior',async()=>{
    const env=environment();await env.login();env.choose();env.inputName('Only Pack');await env.submit();
    assert.equal(env.$('import-name').getAttribute('aria-invalid'),'true');
    env.panel.setAuthenticated(false);
    assert.equal(env.$('import-name').value,'');
    assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),false);
    assert.notEqual(env.$('import-name').getAttribute('aria-invalid'),'true');
    await env.login();env.inputName('Only Pack');
    assert.equal(env.$('import-name-rule').className.split(/\s+/).includes('is-invalid'),false);
  });
  await test('upload slices sequential chunks, sends exact offsets and starts processing once',async()=>{
    const env=environment();await env.login();const chosen=env.choose();await env.submit();await settle();
    assert.deepEqual(chosen.slices,[[0,4194304],[4194304,8388608],[8388608,9437184]]);
    const uploads=env.calls.filter(c=>c.url.endsWith('/upload'));
    assert.deepEqual(uploads.map(c=>c.options.headers['X-Upload-Offset']),['0','4194304','8388608']);
    assert.ok(uploads.every(c=>c.options.headers['X-CSRF-Token']==='fixture-csrf'&&c.options.headers['Content-Type']==='application/octet-stream'&&c.options.credentials==='same-origin'));
    const create=env.calls.find(c=>c.url==='/api/imports'&&c.options.method==='POST');
    assert.deepEqual(JSON.parse(create.options.body),{filename:'Pack.zip',size:9437184,kind:'auto',name:'',accept_eula:true});
    assert.equal(env.calls.filter(c=>c.url.endsWith('/start')).length,1);assert.equal(env.$('import-progress').value,100);assert.equal(env.$('import-submit').disabled,false);
  });
  await test('double submit does not create duplicate jobs',async()=>{
    const env=environment();await env.login();env.choose();const pending=deferred();env.routes.set('/api/imports',options=>options.method?pending.promise:response({jobs:[]}));
    const first=env.submit();await env.submit();assert.equal(env.calls.filter(c=>c.url==='/api/imports'&&c.options.method==='POST').length,1);
    pending.resolve(response({error:'fixture rejected'},400));await first;assert.equal(env.$('import-submit').disabled,false);
  });
  await test('failed upload is never automatically retried or started',async()=>{
    const env=environment();await env.login();env.choose();env.routes.set(`/api/imports/${ID}/upload`,()=>response({error:'Chunk rejected'},409));
    await env.submit();assert.equal(env.calls.filter(c=>c.url.endsWith('/upload')).length,1);assert.equal(env.calls.filter(c=>c.url.endsWith('/start')).length,0);
    assert.ok(env.$('notice-text').textContent.includes('Chunk rejected'));assert.equal(env.$('import-submit').disabled,false);
  });
  await test('timed-out start is reported as uncertain and never repeated',async()=>{
    const env=environment();await env.login();env.choose(file('Pack.zip',128));
    env.routes.set(`/api/imports/${ID}/start`,options=>new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new Error('Abort')))));
    const pending=env.submit();await settle();env.fireTimer(10000);await pending;
    assert.equal(env.calls.filter(c=>c.url.endsWith('/start')).length,1);assert.ok(env.$('notice-text').textContent.includes('不会自动重复提交'));
  });
  await test('logout aborts upload and clears private job logs and selected file',async()=>{
    const env=environment();await env.login();env.choose();let signal;
    env.routes.set(`/api/imports/${ID}/upload`,options=>{signal=options.signal;return new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(new Error('Abort'))));});
    const pending=env.submit();await settle();env.$('import-log').textContent='PRIVATE_LOG';env.$('import-file').value='private.zip';
    env.panel.setAuthenticated(false);await pending;await settle();
    assert.equal(signal.aborted,true);assert.equal(env.intervals.size,0);assert.equal(env.$('import-log').textContent,'');assert.equal(env.$('import-file').value,'');assert.equal(env.$('import-panel').hidden,true);
    const count=env.calls.length;env.events.get('visibilitychange')();await settle();assert.equal(env.calls.length,count);
  });
  await test('task names and logs render literal text, mask local paths, and report useful analysis',async()=>{
    const env=environment();await env.track({status:'testing',name:'<img src=x onerror=alert(1)>',log_tail:'Failed at D:\\MinecraftServer\\private\\server.jar',analysis:{minecraft:'1.20.1',loader_kind:'forge',loader_version:'47.3.12',removed_client_mods:['a.jar','b.jar']}});
    assert.equal(env.$('import-detail-title').textContent,'<img src=x onerror=alert(1)>');assert.equal(env.$('import-log').textContent,'Failed at [本机路径已隐藏]');
    assert.ok(env.$('import-detail-analysis').textContent.includes('1.20.1')&&env.$('import-detail-analysis').textContent.includes('2 个'));
  });
  await test('ready job refreshes server list only once across repeated polls',async()=>{
    const env=environment();await env.track({status:'ready',result:{name:'New Pack',port:25572,rcon_port:25592}});
    for(let i=0;i<3;i++){for(const timer of env.intervals.values())timer.callback();await settle();}
    assert.equal(env.readyRefreshes,1);assert.ok(env.$('import-detail-result').textContent.includes('25572'));assert.ok(env.$('import-detail-result').textContent.includes('25592'));
  });
  await test('packaging stage and launcher source format explain paired download preparation',async()=>{
    const env=environment();await env.track({status:'preparing',stage:'packaging',analysis:{source_format:'Prism/MultiMC',minecraft:'1.20.1'},message:'正在整理下载文件'});
    assert.ok(env.$('import-detail-stage').textContent.includes('制作 CurseForge 客户端下载'));
    assert.ok(env.$('import-detail-analysis').textContent.includes('Prism/MultiMC'));
    assert.equal(env.$('import-detail-downloads').hidden,true);
    assert.equal(env.$('import-client-download').href,undefined);
    assert.equal(env.$('import-server-download').href,undefined);
  });
  await test('ready imports expose paired fixed endpoint ZIP links and accurate client validation scope',async()=>{
    const env=environment();await env.track({status:'ready',result:{id:'new-pack',name:'New Pack',port:25572,rcon_port:25592,
      client:{name:'<img src=x>',version:'1.2',size:1073741824,sha256:'a'.repeat(64),download_url:'/api/downloads/new-pack'},
      server_download:{name:'New Server',version:'1.2',size:1048576,sha256:'b'.repeat(64),download_url:'/api/server-downloads/new-pack'}}});
    assert.equal(env.$('import-detail-downloads').hidden,false);
    assert.equal(env.$('import-client-download').href,'/api/downloads/new-pack');
    assert.ok(!html.includes('id="import-server-download"'));
    assert.ok(env.$('import-client-download').textContent.includes('CurseForge')&&env.$('import-client-download').textContent.includes('1.00 GB'));
    assert.ok(env.$('import-download-info').textContent.includes('不提供下载'));
    assert.ok(env.$('import-download-info').textContent.includes('实际客户端启动仍需'));
    assert.ok(!env.$('import-download-info').textContent.includes('客户端已启动'));
    env.panel.setAuthenticated(false);
    assert.equal(env.$('import-detail-downloads').hidden,true);
    assert.equal(env.$('import-client-download').href,undefined);
    assert.equal(env.$('import-server-download').href,undefined);
    assert.equal(env.$('import-download-info').textContent,'');
  });
  await test('paired download links reject external script query wrong-id and malformed metadata URLs',async()=>{
    const env=environment();await env.track({status:'ready',result:{id:'new-pack',name:'Pack',port:25572,rcon_port:25592}});
    for(const url of ['https://example.invalid/file.zip','//example.invalid/file.zip','javascript:alert(1)','/api/downloads/other','/api/downloads/new-pack?token=x','/api/server-downloads/new-pack']){
      env.job={...env.job,result:{...env.job.result,client:{size:1024,download_url:url},server_download:{size:1024,download_url:url}}};env.jobs=[env.job];
      await env.$('import-refresh').onclick();await settle();
      assert.equal(env.$('import-client-download').href,undefined,url);
      assert.equal(env.$('import-server-download').href,undefined,url);
    }
    env.job={...env.job,result:{...env.job.result,client:{size:-1,download_url:'/api/downloads/new-pack'},server_download:{size:NaN,download_url:'/api/server-downloads/new-pack'}}};env.jobs=[env.job];
    await env.$('import-refresh').onclick();await settle();
    assert.equal(env.$('import-client-download').href,undefined);
    assert.equal(env.$('import-server-download').href,undefined);
    assert.ok(!source.includes('/api/server-downloads/'));
  });
  await test('missing downloads and failed conversion show reasons without claiming client boot success',async()=>{
    const env=environment();await env.track({status:'failed',stage:'analyzing',message:'实例只有配置或模组，缺少版本信息；加密或分卷压缩包不受支持。',log_tail:'Missing loader metadata'});
    assert.ok(!env.$('import-detail-stage').textContent.includes('缺少版本信息'));
    assert.ok(!env.$('import-detail-stage').textContent.includes('加密或分卷'));
    assert.equal(env.$('import-detail-downloads').hidden,true);
    assert.equal(env.$('import-client-download').href,undefined);
    assert.equal(env.$('import-server-download').href,undefined);
    assert.ok(env.$('import-log').textContent.includes('Missing loader metadata'));
  });
  await test('historical terminal jobs never replay notices after login',async()=>{
    for(const status of ['ready','failed','interrupted']){
      const env=environment();env.job={...env.job,status,message:'OLD RESULT'};env.jobs=[env.job];
      await env.login();assert.equal(env.$('notice-text').textContent,'');
      env.panel.setAuthenticated(false);await env.login();assert.equal(env.$('notice-banner').hidden,true);
      assert.equal(env.calls.length,0);assert.equal(env.$('import-detail').hidden,true);
      assert.ok(!env.$('import-detail-stage').textContent.includes('OLD RESULT'));
    }
  });
  await test('observed completion shows once for five seconds and is not replayed by polling or relogin',async()=>{
    for(const status of ['ready','failed','interrupted']){
      const env=environment();await env.track({status:'analyzing'});
      env.job={...env.job,status,message:'NEW RESULT'};env.jobs=[env.job];
      await env.refresh();
      assert.equal(env.$('notice-banner').hidden,false);assert.match(env.$('notice-text').textContent,/NEW RESULT/);
      env.fireTimer(5000);assert.equal(env.$('notice-banner').hidden,true);
      await env.refresh();assert.equal(env.$('notice-banner').hidden,true);
      env.panel.setAuthenticated(false);await env.login();assert.equal(env.$('notice-banner').hidden,true);
    }
  });
  await test('background failure is reported once until recovery without persistent inline errors',async()=>{
    const env=environment();await env.track();env.routes.set(`/api/imports/${ID}`,()=>response({error:'fixture unavailable'},503));
    await env.$('import-refresh').onclick();assert.equal(env.$('notice-banner').hidden,false);
    assert.equal(env.$('import-message').hidden,true);assert.equal(env.$('import-message').textContent,'');
    env.fireTimer(5000);await env.$('import-refresh').onclick();assert.equal(env.$('notice-banner').hidden,true);
    env.routes.delete(`/api/imports/${ID}`);await env.$('import-refresh').onclick();
    env.routes.set(`/api/imports/${ID}`,()=>response({error:'fixture unavailable'},503));
    await env.$('import-refresh').onclick();assert.equal(env.$('notice-banner').hidden,false);
  });
  await test('expired session hides imports and does not retain confidential logs',async()=>{
    const env=environment();await env.track();env.$('import-log').textContent='PRIVATE';env.routes.set(`/api/imports/${ID}`,()=>response({error:'Login required'},401));
    await env.$('import-refresh').onclick();await settle();assert.equal(env.$('import-panel').hidden,true);assert.equal(env.$('import-log').textContent,'');assert.equal(env.intervals.size,0);
  });
  await test('anonymous callers cannot open or submit an import dialog even through its public handlers',async()=>{
    const env=environment();assert.equal(env.open(),false);env.choose(file('Pack.zip',128));await env.submit();
    assert.equal(env.$('import-dialog').open,false);assert.equal(env.calls.length,0);
    await env.login(false);env.choose(file('Pack.zip',128));await env.submit();assert.equal(env.calls.length,0);
  });
  await test('each fresh dialog starts with empty progress logs form and downloads without historical requests',async()=>{
    const env=environment();await env.login();env.choose();env.inputName('Pack 1.2 Forge47.3.12');
    env.$('import-log').textContent='PREVIOUS_PRIVATE_LOG';env.$('import-progress').value=75;
    env.$('import-upload-label').textContent='PREVIOUS_PROGRESS';env.$('import-file').value='previous.zip';
    env.$('import-client-download').href='/api/downloads/old-pack';env.close();env.open();
    assert.equal(env.$('import-dialog').open,true);assert.equal(env.$('import-file').value,'');
    assert.equal(env.$('import-name').value,'');assert.equal(env.$('import-kind').value,'auto');assert.equal(env.$('import-eula').checked,false);
    assert.equal(env.$('import-detail').hidden,true);assert.equal(env.$('import-upload').hidden,true);
    assert.equal(env.$('import-refresh').hidden,true);assert.equal(env.$('import-log').textContent,'');
    assert.equal(env.$('import-upload-label').textContent,'');assert.equal(env.$('import-progress').value,0);
    assert.equal(env.$('import-client-download').href,undefined);assert.equal(env.calls.length,0);
  });
  await test('only the task created in the current dialog gets a three-second progress poll',async()=>{
    const env=environment();env.jobs=[{id:'b'.repeat(32),status:'testing',log_tail:'UNRELATED_TASK'}];
    await env.login();assert.equal(env.intervals.size,0);
    env.choose(file('Pack.zip',128));await env.submit();await settle();
    assert.equal(env.intervals.size,1);assert.equal([...env.intervals.values()][0].ms,3000);
    env.job={...env.job,status:'testing',log_tail:'CURRENT_TASK'};
    for(const timer of [...env.intervals.values()])timer.callback();await settle();
    assert.equal(env.$('import-log').textContent,'CURRENT_TASK');
    assert.equal(env.calls.filter(call=>call.url==='/api/imports'&&!call.options.method).length,0);
    assert.ok(env.calls.filter(call=>!call.options.method).every(call=>call.url===`/api/imports/${ID}`));
    assert.equal(env.$('import-upload').hidden,true,'Upload percentage is not retained during server preparation');
  });
  await test('closing a submitted task clears its progress and stops polling without cancelling the background job',async()=>{
    const env=environment();await env.track({status:'testing',log_tail:'CURRENT_PRIVATE_LOG'});
    assert.equal(env.intervals.size,1);const calls=env.calls.length;assert.equal(env.close(),true);
    assert.equal(env.$('import-dialog').open,false);assert.equal(env.intervals.size,0);
    assert.equal(env.$('import-log').textContent,'');assert.equal(env.$('import-detail').hidden,true);
    env.events.get('visibilitychange')();await settle();assert.equal(env.calls.length,calls);
    env.open();env.events.get('visibilitychange')();await settle();assert.equal(env.calls.length,calls);
    assert.equal(env.$('import-detail').hidden,true);assert.equal(env.intervals.size,0);
    assert.equal(env.calls.filter(call=>/cancel|stop|delete/.test(call.url)).length,0);
  });
  await test('Escape and close cannot discard bytes while a file upload is in flight',async()=>{
    const env=environment();await env.login();env.choose(file('Pack.zip',128));const pending=deferred();
    env.routes.set(`/api/imports/${ID}/upload`,()=>pending.promise);
    const upload=env.submit();await settle();assert.equal(env.$('import-close').disabled,true);
    assert.equal(env.close(),false);assert.equal(env.$('import-dialog').open,true);assert.match(env.$('notice-text').textContent,/上传/);
    let prevented=false;env.$('import-dialog').oncancel({preventDefault(){prevented=true;}});
    assert.equal(prevented,true);assert.equal(env.$('import-dialog').open,true);
    pending.resolve(response({uploaded:128,job:{...env.job,uploaded:128}}));await upload;await settle();
    assert.equal(env.$('import-close').disabled,false);assert.equal(env.close(),true);
    assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,1);
  });
  await test('Escape after submission behaves like closing a modal without a cancel request',async()=>{
    const env=environment();await env.track();let prevented=false;
    env.$('import-dialog').oncancel({preventDefault(){prevented=true;}});
    assert.equal(prevented,true);assert.equal(env.$('import-dialog').open,false);assert.equal(env.intervals.size,0);
    assert.equal(env.calls.filter(call=>/cancel|delete/.test(call.url)).length,0);
  });
  await test('terminal current tasks stop automatic polling while their readonly result remains available in that dialog',async()=>{
    for(const status of ['ready','failed','interrupted']){
      const env=environment();await env.track({status,log_tail:'FINAL_LOG'});
      assert.equal(env.intervals.size,0);assert.equal(env.$('import-detail').hidden,false);
      assert.equal(env.$('import-log').textContent,'FINAL_LOG');const calls=env.calls.length;
      env.events.get('visibilitychange')();await settle();assert.equal(env.calls.length,calls);
      env.close();env.open();assert.equal(env.$('import-detail').hidden,true);assert.equal(env.$('import-log').textContent,'');
    }
  });
  await test('a late detail response cannot repopulate a closed or reopened dialog',async()=>{
    const env=environment();await env.track();const pending=deferred();env.routes.set(`/api/imports/${ID}`,()=>pending.promise);
    const refresh=env.refresh();await settle();env.close();env.open();
    pending.resolve(response({job:{...env.job,status:'failed',log_tail:'STALE_PRIVATE_LOG'}}));await refresh;
    assert.equal(env.$('import-log').textContent,'');assert.equal(env.$('import-detail').hidden,true);
    assert.equal(env.$('notice-text').textContent.includes('STALE_PRIVATE_LOG'),false);assert.equal(env.intervals.size,0);
  });
  await test('a previous request cannot overwrite a newly submitted task even if the returned task ID is reused',async()=>{
    const env=environment();await env.track();const pending=deferred();env.routes.set(`/api/imports/${ID}`,()=>pending.promise);
    const stale=env.refresh();await settle();env.close();env.open();env.routes.delete(`/api/imports/${ID}`);
    env.choose(file('Fresh.zip',128));await env.submit();env.job={...env.job,status:'testing',log_tail:'FRESH_TASK'};await env.refresh();
    pending.resolve(response({job:{...env.job,status:'failed',log_tail:'OLD_TASK'}}));await stale;
    assert.equal(env.$('import-log').textContent,'FRESH_TASK');assert.equal(env.intervals.size,1);
    assert.equal(env.calls.filter(call=>call.url==='/api/imports'&&call.options.method==='POST').length,2);
  });
  await test('a mismatched server response task ID never displays another task progress or logs',async()=>{
    const env=environment();await env.track({log_tail:'CURRENT_TASK'});
    env.routes.set(`/api/imports/${ID}`,()=>response({job:{...env.job,id:'b'.repeat(32),log_tail:'OTHER_TASK'}}));
    await env.refresh();assert.equal(env.$('import-log').textContent,'CURRENT_TASK');assert.match(env.$('notice-text').textContent,/任务编号/);
  });
  await test('logout closes the current modal and signing in again does not restore the submitted task',async()=>{
    const env=environment();await env.track({log_tail:'PRIVATE_TASK'});env.panel.setAuthenticated(false);
    assert.equal(env.$('import-dialog').open,false);assert.equal(env.intervals.size,0);
    const calls=env.calls.length;await env.login(false);assert.equal(env.$('import-dialog').open,false);
    env.open();assert.equal(env.$('import-detail').hidden,true);assert.equal(env.$('import-log').textContent,'');
    assert.equal(env.calls.length,calls);assert.equal(env.intervals.size,0);
  });
  await test('successful task creation switches to task-only content while rejected creation leaves a retryable form',async()=>{
    const env=environment();await env.login();env.choose(file('Pack.zip',128));
    assert.equal(env.$('import-form').hidden,false);assert.equal(env.$('import-dialog').getAttribute('data-task'),null);
    const chunk=deferred();env.routes.set(`/api/imports/${ID}/upload`,()=>chunk.promise);
    const pending=env.submit();await settle();
    assert.equal(env.$('import-form').hidden,true);assert.equal(env.$('import-dialog').getAttribute('data-task'),'true');
    assert.equal(env.$('import-upload').hidden,false);assert.equal(env.$('import-detail').hidden,false);
    chunk.resolve(response({uploaded:128,job:{...env.job,uploaded:128}}));await pending;await settle();
    env.close();env.open();assert.equal(env.$('import-form').hidden,false);
    assert.equal(env.$('import-dialog').getAttribute('data-task'),null);assert.equal(env.$('import-file').files.length,0);
    assert.equal(env.$('import-log').textContent,'');assert.equal(env.$('import-detail').hidden,true);
    env.choose(file('Retry.zip',128));env.routes.set('/api/imports',()=>response({error:'fixture create rejected'},400));
    await env.submit();assert.equal(env.$('import-form').hidden,false);
    assert.equal(env.$('import-dialog').getAttribute('data-task'),null);assert.equal(env.$('import-submit').disabled,false);
    assert.equal(env.$('import-file').files.length,1);assert.match(env.$('notice-text').textContent,/fixture create rejected/);
    env.routes.delete('/api/imports');env.routes.delete(`/api/imports/${ID}/upload`);await env.submit();
    assert.equal(env.$('import-form').hidden,true);assert.equal(env.$('import-dialog').getAttribute('data-task'),'true');
    assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,2);
  });
  await test('current task diagnosis renders literal safe bounded text and repair results without HTML or private paths',async()=>{
    const env=environment();await env.track({status:'failed',repair_attempts:1,
      analysis:{compatibility_fixes:['a','b']},
      diagnosis:{code:'client_only_class',title:'<img src=x onerror=alert(1)>',summary:'发现客户端专用类\u0000',mod:'<script>literal</script>',
        details:'Failed at C:\\Users\\private\\server.jar\nThen failed at /home/private/server.jar',
        suggestions:['<svg onload=alert(1)>','查看 /tmp/private/loader.log',{},123,'']}});
    assert.equal(env.$('import-diagnosis').hidden,false);
    assert.equal(env.$('import-diagnosis-title').textContent,'<img src=x onerror=alert(1)>');
    assert.equal(env.$('import-diagnosis-summary').textContent,'发现客户端专用类');
    assert.equal(env.$('import-diagnosis-mod').textContent,'相关模组：<script>literal</script>');
    assert.ok(!/Users|home\/private/.test(env.$('import-diagnosis-details').textContent));
    assert.ok(env.$('import-diagnosis-details').textContent.includes('[本机路径已隐藏]'));
    assert.equal(env.$('import-diagnosis-suggestions').children.length,2);
    assert.equal(env.$('import-diagnosis-suggestions').children[0].textContent,'<svg onload=alert(1)>');
    assert.equal(env.$('import-diagnosis-suggestions').children[1].textContent,'查看 [本机路径已隐藏]');
    assert.equal(env.$('import-diagnosis-repairs').textContent,'已执行自动修复复测 1 次');
    assert.ok(env.$('import-detail-analysis').textContent.includes('已应用兼容修复 2 项'));
  });
  await test('diagnosis rejects malformed shapes and limits every visible field and suggestion count',async()=>{
    const env=environment();await env.track();
    for(const diagnosis of [null,[],true,'failure',{title:{},summary:3,mod:[],details:false,suggestions:[{},null,42]}]){
      env.job={...env.job,diagnosis,repair_attempts:999999};await env.refresh();
      assert.equal(env.$('import-diagnosis').hidden,true);
      assert.equal(env.$('import-diagnosis-suggestions').children.length,0);
      assert.equal(env.$('import-diagnosis-repairs').hidden,true);
    }
    env.job={...env.job,diagnosis:{title:'x'.repeat(9999),summary:'y'.repeat(9999),mod:'m'.repeat(9999),details:'z'.repeat(99999),suggestions:Array(50).fill('s'.repeat(9999))},repair_attempts:NaN};await env.refresh();
    assert.equal(env.$('import-diagnosis-title').textContent.length,120);
    assert.equal(env.$('import-diagnosis-summary').textContent.length,800);
    assert.equal(env.$('import-diagnosis-mod').textContent.length,125);
    assert.equal(env.$('import-diagnosis-details').textContent.length,2400);
    assert.equal(env.$('import-diagnosis-suggestions').children.length,8);
    assert.ok(env.$('import-diagnosis-suggestions').children.every(item=>item.textContent.length===400));
    assert.equal(env.$('import-diagnosis-repairs').hidden,true);
  });
  await test('diagnosis clears when the current result no longer includes it or the modal is closed reopened or relogged',async()=>{
    const env=environment();await env.track({diagnosis:{title:'CURRENT_DIAGNOSIS',details:'CURRENT_DETAILS',suggestions:['CURRENT_HELP']}});
    const empty=()=>{
      assert.equal(env.$('import-diagnosis').hidden,true);
      for(const id of ['import-diagnosis-title','import-diagnosis-summary','import-diagnosis-mod','import-diagnosis-details','import-diagnosis-repairs'])assert.equal(env.$(id).textContent,'');
      assert.equal(env.$('import-diagnosis-suggestions').children.length,0);
    };
    env.job={...env.job,diagnosis:undefined};await env.refresh();empty();
    env.job={...env.job,diagnosis:{title:'NEW_REPORT'}};await env.refresh();assert.equal(env.$('import-diagnosis').hidden,false);
    env.close();empty();env.open();empty();
    env.job={...env.job,diagnosis:undefined};env.choose(file('Fresh.zip',128));await env.submit();await settle();empty();
    env.job={...env.job,diagnosis:{title:'ANOTHER_REPORT'}};await env.refresh();
    env.panel.setAuthenticated(false);empty();await env.login();empty();
  });
  await test('a late diagnosis from an earlier task cannot appear after a new task is submitted',async()=>{
    const env=environment();await env.track();const pending=deferred();env.routes.set(`/api/imports/${ID}`,()=>pending.promise);
    const previous=env.refresh();await settle();env.close();env.open();env.routes.delete(`/api/imports/${ID}`);
    env.job={...env.job,diagnosis:undefined};env.choose(file('Fresh.zip',128));await env.submit();await settle();
    pending.resolve(response({job:{...env.job,diagnosis:{title:'OLD_PRIVATE_DIAGNOSIS'}}}));await previous;
    assert.equal(env.$('import-diagnosis').hidden,true);assert.equal(env.$('import-diagnosis-title').textContent,'');
  });
  await test('disabled availability greys the entry and shows only the exact Service Unavailable hint',async()=>{const env=environment();await env.login(false);env.panel.setAvailability(false);assert.equal(env.$('import-open').disabled,true);assert.equal(env.$('import-unavailable').textContent,'Service Unavailable');assert.equal(env.$('import-unavailable').hidden,false);assert.equal(env.open(),false);assert.equal(env.$('import-dialog').open,false);assert.equal(env.calls.length,0);});
  await test('direct submit calls cannot bypass disabled availability even with a valid selected package',async()=>{const env=environment();await env.login();env.choose(file('Pack.zip',128));env.panel.setAvailability(false);await env.submit();assert.equal(env.calls.length,0);assert.equal(env.$('notice-text').textContent,'Service Unavailable');assert.equal(env.$('import-submit').disabled,true);assert.equal(env.$('import-file').disabled,true);});
  await test('reenabling restores controls without creating a job or automatically submitting',async()=>{const env=environment();await env.login(false);env.panel.setAvailability(false);env.panel.setAvailability(true);assert.equal(env.$('import-open').disabled,false);assert.equal(env.$('import-unavailable').hidden,true);assert.equal(env.calls.length,0);assert.equal(env.open(),true);env.choose(file('Pack.zip',128));await env.submit();assert(env.calls.some(call=>call.url==='/api/imports'&&call.options.method==='POST'));});
  await test('already submitted jobs retain read-only progress polling when player importing is disabled',async()=>{const env=environment();await env.track();const posts=env.calls.filter(call=>call.options.method==='POST').length;env.panel.setAvailability(false);env.job={...env.job,status:'testing',log_tail:'只读开服测试进度'};await env.refresh();assert.equal(env.$('import-dialog').open,true);assert.equal(env.$('import-log').textContent,'只读开服测试进度');assert(env.intervals.size>0);assert.equal(env.calls.filter(call=>call.options.method==='POST').length,posts);assert.equal(env.$('import-close').disabled,false);});
  await test('policy rejection on task creation disables access without ending the website login',async()=>{const env=environment();await env.login();env.choose(file('Pack.zip',128));env.routes.set('/api/imports',()=>response({code:'import_disabled',error:'Service Unavailable'},503));await env.submit();assert.equal(env.calls.length,1);assert.equal(env.$('notice-text').textContent,'Service Unavailable');assert.equal(env.$('import-open').disabled,true);assert.equal(env.$('import-unavailable').hidden,false);assert.equal(env.$('import-panel').hidden,false);env.panel.setAvailability(true);assert.equal(env.open(),true);});
  await test('revoking access during a chunk aborts the current write and never uploads or starts again',async()=>{const env=environment();await env.login();env.choose(file());env.routes.set(`/api/imports/${ID}/upload`,options=>new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new Error('aborted')))));const task=env.submit();await settle();const before=env.calls.length;env.panel.setAvailability(false);await task;assert.equal(env.calls.length,before);assert.equal(env.calls.filter(call=>call.url.endsWith('/upload')).length,1);assert.equal(env.calls.filter(call=>call.url.endsWith('/start')).length,0);assert.equal(env.$('notice-text').textContent,'Service Unavailable');assert.equal(env.$('import-close').disabled,false);});
  await test('revoking access after create but before chunk submission prevents all remaining writes',async()=>{const env=environment();await env.login();env.choose(file('Pack.zip',128));env.routes.set('/api/imports',()=>{env.panel.setAvailability(false);return response({job:env.job,chunk_size:4194304});});await env.submit();assert.equal(env.calls.length,1);assert.equal(env.$('notice-text').textContent,'Service Unavailable');assert.equal(env.$('import-open').disabled,true);});
  await test('start rejection remains import-specific while current job progress can still be read',async()=>{const env=environment();await env.login();env.choose(file('Pack.zip',128));env.routes.set(`/api/imports/${ID}/start`,()=>response({code:'import_disabled',error:'Service Unavailable'},503));await env.submit();await settle();const before=env.calls.filter(call=>call.options.method==='POST').length;assert.equal(env.$('notice-text').textContent,'Service Unavailable');assert.equal(env.$('import-panel').hidden,false);env.job={...env.job,log_tail:'现有任务的只读进度'};await env.refresh();assert.equal(env.$('import-log').textContent,'现有任务的只读进度');assert.equal(env.calls.filter(call=>call.options.method==='POST').length,before);});
  await test('availability changes while logged out never show a disabled hint or make requests',async()=>{const env=environment();env.panel.setAvailability(false);assert.equal(env.$('import-open').disabled,true);assert.equal(env.$('import-unavailable').hidden,true);assert.equal(env.open(),false);await env.submit();assert.equal(env.calls.length,0);});
  await test('the new hint is accessible in actual HTML and disabled colors override the Minecraft theme',async()=>{const page=fs.readFileSync(path.join(__dirname,'..','..','panel','index.html'),'utf8'),css=fs.readFileSync(path.join(__dirname,'..','..','panel','imports.css'),'utf8');assert.match(page,/id="import-open"[^>]*aria-describedby="import-unavailable"/);assert.match(page,/id="import-unavailable" hidden>Service Unavailable<\/small>/);assert.match(css,/#import-panel #import-open:disabled/);});
  await test('five unchanged background polls and main availability updates perform no DOM or disabled writes',async()=>{
    const env=environment();await env.track({status:'testing',stage:'testing',log_tail:'CURRENT_LOG',repair_attempts:1,
      analysis:{source_format:'curseforge',minecraft:'1.20.1',loader_kind:'forge'},
      diagnosis:{title:'当前检查',summary:'保留当前说明',details:'正在测试',suggestions:['等待测试完成','查看实时日志']}});
    const suggestions=[...env.$('import-diagnosis-suggestions').children];env.$('import-dialog').scrollTop=120;env.$('import-log').scrollTop=123;env.writes.length=0;
    for(let i=0;i<5;i++){env.panel.setAuthenticated(true);env.panel.setAvailability(true);env.panel.setCsrf('current');await env.poll();}
    assert.deepEqual(env.writes,[]);assert.deepEqual(env.$('import-diagnosis-suggestions').children,suggestions);
    assert.equal(env.$('import-dialog').scrollTop,120);assert.equal(env.$('import-log').scrollTop,123);assert.equal(env.$('import-refresh').disabled,false);
  });
  await test('a new log line updates only log text while actual stage and analysis changes remain visible',async()=>{
    const env=environment();await env.track({status:'testing',log_tail:'FIRST',analysis:{minecraft:'1.20.1'},diagnosis:{summary:'稳定诊断',suggestions:['保留建议']}});
    env.$('import-log').scrollTop=100;const suggestion=env.$('import-diagnosis-suggestions').children[0];env.writes.length=0;
    env.job={...env.job,log_tail:'FIRST\nSECOND'};await env.poll();
    assert.deepEqual(env.writes,[{id:'import-log',key:'textContent',value:'FIRST\nSECOND'}]);assert.equal(env.$('import-log').scrollTop,100);
    env.writes.length=0;env.job={...env.job,status:'preparing',analysis:{minecraft:'1.21.1'},diagnosis:{...env.job.diagnosis,summary:'新检查说明'}};await env.poll();
    assert.match(env.$('import-detail-stage').textContent,/正在准备服务端/);assert.match(env.$('import-detail-analysis').textContent,/1.21.1/);assert.equal(env.$('import-diagnosis-summary').textContent,'新检查说明');
    assert.equal(env.$('import-diagnosis-suggestions').children[0],suggestion);
    assert.deepEqual(env.writes.map(value=>value.id).sort(),['import-detail-analysis','import-detail-stage','import-diagnosis-summary'].sort());
  });
  await test('diagnosis suggestion nodes rebuild only for changed sanitized suggestions and clearing is idempotent',async()=>{
    const env=environment();await env.track({status:'testing',diagnosis:{title:'诊断',suggestions:['同一建议']}});
    const suggestion=env.$('import-diagnosis-suggestions').children[0];env.writes.length=0;
    env.job={...env.job,diagnosis:{title:'新标题',suggestions:['同一建议']}};await env.poll();
    assert.equal(env.$('import-diagnosis-suggestions').children[0],suggestion);assert.deepEqual(env.writes,[{id:'import-diagnosis-title',key:'textContent',value:'新标题'}]);
    env.writes.length=0;env.job={...env.job,diagnosis:{title:'新标题',suggestions:['已更新建议','新增建议']}};await env.poll();
    assert.deepEqual(env.$('import-diagnosis-suggestions').children.map(item=>item.textContent),['已更新建议','新增建议']);
    assert.equal(env.writes.filter(value=>value.id==='import-diagnosis-suggestions'&&value.key==='replaceChildren').length,1);
    env.job={...env.job,diagnosis:null};await env.poll();assert.equal(env.$('import-diagnosis').hidden,true);assert.equal(env.$('import-diagnosis-suggestions').children.length,0);
    env.writes.length=0;await env.poll();assert.deepEqual(env.writes,[]);
  });
  await test('ready download comparisons use raw attributes despite browser absolute href normalization',async()=>{
    const env=environment();await env.track({status:'ready',result:{id:'new-pack',name:'Fixture',port:25572,rcon_port:25592,client:{name:'Fixture client',version:'1.0',size:1048576,download_url:'/api/downloads/new-pack'}}});
    const link=env.$('import-client-download');Object.defineProperty(link,'href',{configurable:true,get(){const value=this.getAttribute('href');return value===null?undefined:'https://fixture.invalid'+value;},set(value){this.setAttribute('href',value);}});
    env.writes.length=0;for(let i=0;i<5;i++)await env.refresh();
    assert.equal(link.getAttribute('href'),'/api/downloads/new-pack');assert.equal(link.href,'https://fixture.invalid/api/downloads/new-pack');
    assert.deepEqual(env.writes.map(value=>[value.id,value.key,value.value]),Array.from({length:10},(_,i)=>['import-refresh','disabled',i%2===0]));
    env.job={...env.job,result:{...env.job.result,client:{...env.job.result.client,name:'Updated client'}}};await env.refresh();assert.equal(link.title,'Updated client 1.0');
    env.job={...env.job,result:{...env.job.result,client:null}};await env.refresh();assert.equal(link.getAttribute('href'),null);assert.equal(link.getAttribute('download'),null);
    env.writes.length=0;await env.refresh();assert.deepEqual(env.writes.map(value=>[value.id,value.key]),[['import-refresh','disabled'],['import-refresh','disabled']]);
  });
  await test('manual refresh queued behind a silent poll stays manual and duplicate clicks share one follow-up',async()=>{
    const env=environment();await env.track({status:'testing',log_tail:'UNCHANGED'});const first=deferred(),second=deferred();let reads=0;
    env.routes.set(`/api/imports/${ID}`,()=>++reads===1?first.promise:second.promise);env.writes.length=0;
    await env.poll();await env.refresh();await env.refresh();assert.equal(reads,1);assert.equal(env.$('import-refresh').disabled,false);
    first.resolve(response({job:env.job}));await settle();assert.equal(reads,2);assert.equal(env.$('import-refresh').disabled,true);
    second.resolve(response({job:env.job}));await settle();assert.equal(env.$('import-refresh').disabled,false);
    assert.deepEqual(env.writes,[{id:'import-refresh',key:'disabled',value:true},{id:'import-refresh',key:'disabled',value:false}]);
  });
  await test('closing a queued read discards old content and cannot trigger its follow-up in a new dialog',async()=>{
    const env=environment();await env.track({status:'testing'});const pending=deferred();env.routes.set(`/api/imports/${ID}`,()=>pending.promise);
    await env.poll();await env.refresh();env.close();env.open();const reads=env.calls.length;env.writes.length=0;
    pending.resolve(response({job:{...env.job,log_tail:'OLD_PRIVATE_LOG',diagnosis:{title:'OLD_REPORT'}}}));await settle();
    assert.equal(env.calls.length,reads);assert.deepEqual(env.writes,[]);assert.equal(env.$('import-log').textContent,'');assert.equal(env.$('import-diagnosis').hidden,true);assert.equal(env.intervals.size,0);
  });
  assert.ok(html.includes('accept=".zip,.mrpack,.7z,.rar,.tar,.tar.gz,.tgz"')&&html.includes('Minecraft EULA')&&html.includes('隔离开服测试'));
  for(const launcher of ['CurseForge','Modrinth','Prism','MultiMC','HMCL','PCL'])assert.ok(html.includes(launcher));
  assert.ok(html.includes('暂不支持加密或分卷')&&html.includes('无法转换时会显示原因'));
  assert.ok(!/contenteditable|<textarea|id="command"/.test(html));
  assert.ok(html.includes('id="import-dialog"')&&html.includes('id="import-open"')&&html.includes('id="import-close"'));
  assert.ok(!html.includes('id="import-jobs"')&&!html.includes('id="import-empty"'));
  console.log(`${passed} import UI behavior tests passed; no real uploads, server processes or RCON traffic`);
})().catch(error=>{console.error(error);process.exitCode=1;});

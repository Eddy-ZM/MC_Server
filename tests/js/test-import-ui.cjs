'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname,'..','..','panel','imports.js'),'utf8');
const html = fs.readFileSync(path.join(__dirname,'..','..','panel','imports.html.fragment'),'utf8');
const ID = 'a'.repeat(32);
class Element {
  constructor(tag='div') { this.tagName=tag; this.children=[]; this.hidden=false; this.disabled=false; this.value=''; this.checked=false; this.files=[]; this.textContent=''; this.scrollTop=0; this.scrollHeight=500; this.clientHeight=100; this.className=''; this.attributes=new Map(); this.events=new Map(); this.classList={contains:name=>this.className.split(/\s+/).includes(name),toggle:(name,enabled)=>{const names=new Set(this.className.split(/\s+/).filter(Boolean)); if(enabled===undefined)enabled=!names.has(name); if(enabled)names.add(name);else names.delete(name);this.className=[...names].join(' ');return enabled;}}; }
  append(...nodes) { for(const node of nodes){node.parentNode=this;this.children.push(node);} }
  replaceChildren(...nodes) { this.children=[];this.append(...nodes); }
  remove() { if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(x=>x!==this); }
  setAttribute(name,value){this.attributes.set(name,String(value));this[name]=String(value);}
  getAttribute(name){return this.attributes.has(name)?this.attributes.get(name):null;}
  removeAttribute(name){this.attributes.delete(name);delete this[name];}
  addEventListener(name,callback){this.events.set(name,callback);}
  focus(){}
  set innerHTML(value){throw new Error('Unsafe HTML rendering');}
}
const settle=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const response=(data,status=200)=>({ok:status<400,status,json:async()=>data});
function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return{promise,resolve,reject};}
function file(name='Pack.zip',size=9*1024*1024){return{name,size,slices:[],slice(start,end){this.slices.push([start,end]);return{size:end-start,start,end};},arrayBuffer(){throw new Error('Whole-file reads are forbidden');}};}
function environment(){
  const elements=new Map(),intervals=new Map(),timers=new Map(),events=new Map(),calls=[],routes=new Map();let counter=0;
  const env={calls,routes,intervals,timers,jobs:[],readyRefreshes:0,job:{id:ID,filename:'Pack.zip',name:'Pack',status:'uploading',uploaded:0,size:0,message:'Uploading'}};
  const document={hidden:false,getElementById(id){if(!elements.has(id)){const element=new Element(),tag=html.match(new RegExp('<[^>]+\\bid=["\']'+id+'["\'][^>]*>'));if(tag){const style=tag[0].match(/\bclass=["']([^"']*)["']/);if(style)element.className=style[1];for(const value of tag[0].matchAll(/\b(aria-[\w-]+)=["']([^"']*)["']/g))element.setAttribute(value[1],value[2]);}elements.set(id,element);}return elements.get(id);},createElement(tag){return new Element(tag);},addEventListener(name,callback){events.set(name,callback);}};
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
  env.login=async()=>{env.panel.setCsrf('fixture-csrf');env.panel.setAuthenticated(true);await settle();};
  env.submit=()=>env.$('import-form').onsubmit({preventDefault(){}});
  env.choose=(selected=file())=>{env.$('import-file').files=[selected];env.$('import-eula').checked=true;return selected;};
  env.inputName=value=>{const input=env.$('import-name');input.value=value;const handler=input.oninput||input.events.get('input');assert.equal(typeof handler,'function','Project name requires an input handler');handler({target:input,currentTarget:input});};
  env.fireTimer=ms=>{const timer=[...timers.values()].find(value=>value.ms===ms);assert.ok(timer);timer.callback();};
  return env;
}
(async()=>{
  let passed=0;async function test(name,run){await run();passed++;console.log('PASS: '+name);}
  await test('anonymous import UI makes no requests and no polling timer',async()=>{
    const env=environment();await settle();env.events.get('visibilitychange')();await env.submit();await settle();
    assert.equal(env.calls.length,0);assert.equal(env.intervals.size,0);assert.equal(env.$('import-panel').hidden,true);
  });
  await test('login starts polling once and repeated authentication updates do not multiply timers',async()=>{
    const env=environment();await env.login();env.panel.setAuthenticated(true);env.panel.setCsrf('updated');await settle();
    assert.equal(env.intervals.size,1);assert.equal(env.calls.filter(c=>c.url==='/api/imports').length,1);assert.equal(env.$('import-panel').hidden,false);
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
    const env=environment();env.job={...env.job,status:'testing',name:'<img src=x onerror=alert(1)>',log_tail:'Failed at D:\\MinecraftServer\\private\\server.jar',analysis:{minecraft:'1.20.1',loader_kind:'forge',loader_version:'47.3.12',removed_client_mods:['a.jar','b.jar']}};env.jobs=[env.job];
    await env.login();await settle();
    assert.equal(env.$('import-detail-title').textContent,'<img src=x onerror=alert(1)>');assert.equal(env.$('import-log').textContent,'Failed at [本机路径已隐藏]');
    assert.ok(env.$('import-detail-analysis').textContent.includes('1.20.1')&&env.$('import-detail-analysis').textContent.includes('2 个'));
  });
  await test('ready job refreshes server list only once across repeated polls',async()=>{
    const env=environment();env.job={...env.job,status:'ready',result:{name:'New Pack',port:25572,rcon_port:25592}};env.jobs=[env.job];await env.login();await settle();
    for(let i=0;i<3;i++){for(const timer of env.intervals.values())timer.callback();await settle();}
    assert.equal(env.readyRefreshes,1);assert.ok(env.$('import-detail-result').textContent.includes('25572'));assert.ok(env.$('import-detail-result').textContent.includes('25592'));
  });
  await test('packaging stage and launcher source format explain paired download preparation',async()=>{
    const env=environment();env.job={...env.job,status:'preparing',stage:'packaging',analysis:{source_format:'Prism/MultiMC',minecraft:'1.20.1'},message:'正在整理下载文件'};env.jobs=[env.job];
    await env.login();await settle();
    assert.ok(env.$('import-detail-stage').textContent.includes('制作 CurseForge 客户端下载'));
    assert.ok(env.$('import-detail-analysis').textContent.includes('Prism/MultiMC'));
    assert.equal(env.$('import-detail-downloads').hidden,true);
    assert.equal(env.$('import-client-download').href,undefined);
    assert.equal(env.$('import-server-download').href,undefined);
  });
  await test('ready imports expose paired fixed endpoint ZIP links and accurate client validation scope',async()=>{
    const env=environment();env.job={...env.job,status:'ready',result:{id:'new-pack',name:'New Pack',port:25572,rcon_port:25592,
      client:{name:'<img src=x>',version:'1.2',size:1073741824,sha256:'a'.repeat(64),download_url:'/api/downloads/new-pack'},
      server_download:{name:'New Server',version:'1.2',size:1048576,sha256:'b'.repeat(64),download_url:'/api/server-downloads/new-pack'}}};env.jobs=[env.job];
    await env.login();await settle();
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
    const env=environment();env.job={...env.job,status:'ready',result:{id:'new-pack',name:'Pack',port:25572,rcon_port:25592}};env.jobs=[env.job];
    await env.login();await settle();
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
    const env=environment();env.job={...env.job,status:'failed',stage:'analyzing',message:'实例只有配置或模组，缺少版本信息；加密或分卷压缩包不受支持。',log_tail:'Missing loader metadata'};env.jobs=[env.job];
    await env.login();await settle();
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
      await env.login();assert.equal(env.$('notice-banner').hidden,true);
      env.panel.setAuthenticated(false);await env.login();assert.equal(env.$('notice-banner').hidden,true);
      assert.ok(!env.$('import-detail-stage').textContent.includes('OLD RESULT'));
    }
  });
  await test('observed completion shows once for three seconds and is not replayed by polling or relogin',async()=>{
    for(const status of ['ready','failed','interrupted']){
      const env=environment();env.job={...env.job,status:'analyzing'};env.jobs=[env.job];await env.login();
      env.job={...env.job,status,message:'NEW RESULT'};env.jobs=[env.job];
      await env.$('import-refresh').onclick();await settle();
      assert.equal(env.$('notice-banner').hidden,false);assert.match(env.$('notice-text').textContent,/NEW RESULT/);
      env.fireTimer(3000);assert.equal(env.$('notice-banner').hidden,true);
      await env.$('import-refresh').onclick();await settle();assert.equal(env.$('notice-banner').hidden,true);
      env.panel.setAuthenticated(false);await env.login();assert.equal(env.$('notice-banner').hidden,true);
    }
  });
  await test('background failure is reported once until recovery without persistent inline errors',async()=>{
    const env=environment();await env.login();env.routes.set('/api/imports',()=>response({error:'fixture unavailable'},503));
    await env.$('import-refresh').onclick();assert.equal(env.$('notice-banner').hidden,false);
    assert.equal(env.$('import-message').hidden,true);assert.equal(env.$('import-message').textContent,'');
    env.fireTimer(3000);await env.$('import-refresh').onclick();assert.equal(env.$('notice-banner').hidden,true);
    env.routes.delete('/api/imports');await env.$('import-refresh').onclick();
    env.routes.set('/api/imports',()=>response({error:'fixture unavailable'},503));
    await env.$('import-refresh').onclick();assert.equal(env.$('notice-banner').hidden,false);
  });
  await test('expired session hides imports and does not retain confidential logs',async()=>{
    const env=environment();await env.login();env.$('import-log').textContent='PRIVATE';env.routes.set('/api/imports',()=>response({error:'Login required'},401));
    await env.$('import-refresh').onclick();await settle();assert.equal(env.$('import-panel').hidden,true);assert.equal(env.$('import-log').textContent,'');assert.equal(env.intervals.size,0);
  });
  assert.ok(html.includes('accept=".zip,.mrpack,.7z,.rar,.tar,.tar.gz,.tgz"')&&html.includes('Minecraft EULA')&&html.includes('隔离开服测试'));
  for(const launcher of ['CurseForge','Modrinth','Prism','MultiMC','HMCL','PCL'])assert.ok(html.includes(launcher));
  assert.ok(html.includes('暂不支持加密或分卷')&&html.includes('无法转换时会显示原因'));
  assert.ok(!/contenteditable|<textarea|id="command"/.test(html));
  console.log(`${passed} import UI behavior tests passed; no real uploads, server processes or RCON traffic`);
})().catch(error=>{console.error(error);process.exitCode=1;});

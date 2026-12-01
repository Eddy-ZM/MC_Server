'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'..','..','panel','gateways.js'),'utf8');
class Element{
 constructor(tag='div'){this.tagName=tag;this.children=[];this.hidden=false;this.disabled=false;this.value='';this.textContent='';this.open=false;this.dataset={};}
 append(...items){for(const item of items){if(item.parentNode)item.parentNode.children=item.parentNode.children.filter(value=>value!==item);item.parentNode=this;this.children.push(item);}}
 appendChild(item){this.append(item);return item;}
 replaceChildren(...items){this.children=[];this.append(...items);}
 showModal(){this.open=true;}
 close(){const was=this.open;this.open=false;if(was&&this.onclose)this.onclose();if(was&&this.closed)this.closed();}
 removeAttribute(name){delete this[name];}
 hasAttribute(name){return Object.hasOwn(this,name);}
 set innerHTML(value){throw new Error('HTML injection '+value);}
}
const settle=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return{promise,resolve,reject};};
function environment(){
 const elements=new Map(),timers=new Map();let serial=0,now=0;
 const env={calls:[],confirmations:[],answer:true,blocked:false,changes:0,refreshes:0,unauthorized:0,
  servers:[{id:'first',name:'测试整合包',state:'stopped',can_start:true,can_stop:false}],
  data:{id:'first',status:'unprepared',enabled:false,public_address:'100.100.100.100:25565',is_admin:true,
   can_prepare:true,can_enable:false,can_disable:false,can_remove:false,reason:'',runtime_verified:false,
   plan:{minecraft:'26.1.2',loader:'neoforge',forwarding_mode:'modern',components:[{name:'Velocity',version:'fixture'}],warnings:[]},
   worlds:[{id:'1',number:1,name:'朋友世界',state:'stopped',players:0},{id:'2',number:2,name:'第二世界',state:'stopped',players:0}]}};
 const document={body:new Element('body'),getElementById(id){if(!elements.has(id)){const e=new Element();e.id=id;e.hidden=id!=='gateway-dialog';elements.set(id,e);}return elements.get(id);},createElement(tag){return new Element(tag);},querySelector(){return document.getElementById('gateway-dialog').open?document.getElementById('gateway-dialog'):null;},addEventListener(name,callback){if(name==='close')document.getElementById('gateway-dialog').closed=callback;}};
 env.$=id=>document.getElementById(id);
 const window={confirm(text){env.confirmations.push(text);return env.answer;},setTimeout(callback,ms){const id=++serial;timers.set(id,{callback,at:now+ms,ms});return id;},clearTimeout(id){timers.delete(id);}};
 const context=vm.createContext({window,document,console});
 vm.runInContext(fs.readFileSync(path.join(__dirname,'..','..','panel','notifications.js'),'utf8'),context);vm.runInContext(source,context);
 env.panel=window.GatewayPanel;env.timers=timers;
 env.panel.configure({request:async(url,body,timeout)=>{env.calls.push({url,body,timeout});if(env.route)return env.route(url,body,timeout);return body?{message:'入口操作已提交'}:structuredClone(env.data);},
  onBusyChange(){env.changes++;},isBlocked(){return env.blocked;},refreshStatus(){env.refreshes++;},onUnauthorized(){env.unauthorized++;env.panel.setAuthenticated(false,null);}});
 env.open=async(id='first')=>{env.panel.open(id);await settle();};
 env.login=async(role='admin')=>{env.panel.setAuthenticated(true,'player',role);env.panel.setServers(env.servers);await env.open();};
 env.click=name=>env.$('gateway-'+name).onclick();
 env.posts=()=>env.calls.filter(value=>value.body!==undefined);
 env.text=()=>{const read=e=>e.textContent+' '+e.children.map(read).join(' ');return['gateway-plan','gateway-world-list','gateway-warnings','gateway-reason','gateway-status'].map(id=>read(env.$(id))).join(' ');};
 env.advance=async ms=>{const end=now+ms;for(;;){const next=[...timers.entries()].filter(([,timer])=>timer.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];if(!next)break;now=next[1].at;timers.delete(next[0]);next[1].callback();await settle();}now=end;};
 return env;
}
module.exports={environment,settle,deferred};
function watchGatewayWrites(env){
 const writes=[];
 for(const id of ['gateway-status','gateway-reason','gateway-address','gateway-address-section','gateway-loading','gateway-refresh','gateway-progress-section','gateway-progress-label','gateway-validation','gateway-worlds-empty','gateway-plan','gateway-warnings','gateway-world-list','gateway-admin-actions','gateway-check','gateway-prepare','gateway-enable','gateway-disable','gateway-remove']){
  const element=env.$(id);
  for(const key of ['textContent','hidden','disabled']){let value=element[key];Object.defineProperty(element,key,{configurable:true,get(){return value;},set(next){writes.push({id,key});value=next;}});}
  element.dataset=new Proxy(element.dataset,{set(target,key,value){writes.push({id,key:'data-'+key});target[key]=value;return true;}});
  const original=element.replaceChildren;element.replaceChildren=function(...items){writes.push({id,key:'replaceChildren'});return original.apply(this,items);};
 }
 return writes;
}
if(require.main===module)(async()=>{
 let passed=0;const test=async(name,run)=>{await run();passed++;console.log('PASS: '+name);};
 await test('anonymous callers never open fetch poll or submit gateway actions',async()=>{const e=environment();e.panel.setServers(e.servers);await e.open();await e.click('prepare');await e.advance(9000);assert.equal(e.calls.length,0);assert.equal(e.$('gateway-dialog').open,false);});
 await test('ordinary users can view a fixed address but cannot invoke administrator handlers',async()=>{const e=environment();await e.login('user');assert.equal(e.$('gateway-address').textContent,'100.100.100.100:25565');assert.equal(e.$('gateway-admin-actions').hidden,true);for(const action of ['check','prepare','enable','disable','remove']){assert.equal(e.$('gateway-'+action).hidden,true);await e.click(action);}assert.equal(e.posts().length,0);});
 await test('administrator controls require both the actual role and server-returned authority',async()=>{const e=environment();e.data.is_admin=false;await e.login();assert.equal(e.$('gateway-admin-actions').hidden,true);await e.click('check');assert.equal(e.posts().length,0);});
 await test('capability flags permit preparation while unsupported enable remains disabled',async()=>{const e=environment();await e.login();assert.equal(e.$('gateway-prepare').disabled,false);assert.equal(e.$('gateway-check').disabled,false);assert.equal(e.$('gateway-enable').disabled,true);await e.click('enable');assert.equal(e.posts().length,0);});
 await test('prepare confirmation clearly distinguishes independent progress from the retained original',async()=>{const e=environment();await e.login();await e.click('prepare');assert.equal(e.posts()[0].url,'/api/servers/first/gateway/prepare');assert.deepEqual(JSON.parse(JSON.stringify(e.posts()[0].body)),{});assert.equal(e.posts()[0].timeout,120000);assert.match(e.confirmations[0],/独立服务端和存档副本/);assert.match(e.confirmations[0],/原服和原存档保留/);assert.equal(e.refreshes,1);assert.match(e.$('notice-text').textContent,/准备任务已提交/);assert.equal(e.$('notice-banner').dataset.kind,'info');await e.advance(5000);assert.equal(e.$('notice-banner').hidden,true);});
 await test('cancelled preparation enable disable or removal sends no POST',async()=>{const e=environment();Object.assign(e.data,{can_enable:true,can_disable:true,can_remove:true});await e.login();e.answer=false;for(const action of ['prepare','enable','disable','remove'])await e.click(action);assert.equal(e.confirmations.length,4);assert.equal(e.posts().length,0);});
 await test('checking submits exact empty JSON without a destructive confirmation',async()=>{const e=environment();await e.login();await e.click('check');assert.equal(e.confirmations.length,0);assert.equal(e.posts()[0].url,'/api/servers/first/gateway/check');assert.deepEqual(JSON.parse(JSON.stringify(e.posts()[0].body)),{});});
 await test('running unknown and pending shutdown states forbid gateway activation or removal',async()=>{for(const state of ['running','starting','unknown','blocked','cooldown']){const e=environment();Object.assign(e.data,{can_enable:true,can_prepare:true,can_remove:true});e.servers[0]={...e.servers[0],state,can_start:false,can_stop:state==='running'};await e.login();for(const action of ['prepare','enable','remove']){assert.equal(e.$('gateway-'+action).disabled,true);await e.click(action);}assert.equal(e.posts().length,0);}const e=environment();e.servers[0].shutdown={status:'scheduled'};await e.login();assert.equal(e.$('gateway-prepare').disabled,true);});
 await test('a stale main status disables management until a fresh server observation',async()=>{const e=environment();await e.login();e.panel.setStatusUnavailable();await e.click('check');assert.equal(e.posts().length,0);e.panel.setServers(e.servers);assert.equal(e.$('gateway-check').disabled,false);});
 await test('prepared components do not claim actual client transfer validation',async()=>{const e=environment();e.data.status='prepared';e.data.can_enable=true;await e.login();assert.equal(e.$('gateway-validation').hidden,false);e.data.runtime_verified=true;await e.panel.refresh();assert.equal(e.$('gateway-validation').hidden,true);});
 await test('renderer selects only public fields and treats content as literal text',async()=>{const e=environment();e.data.plan.components[0]={name:'<img onerror=never>',version:'1',path:'C:\\PRIVATE\\artifact.jar',secret:'MUST_NOT_RENDER'};e.data.plan.secret='HIDDEN';e.data.reason='C:\\PRIVATE\\reason';e.data.plan.warnings=['token=PRIVATE_TOKEN'];e.data.worlds[0].name='<script>NO_EXECUTE</script>';await e.login();assert.match(e.text(),/<img onerror=never>/);assert.match(e.text(),/<script>NO_EXECUTE/);assert.doesNotMatch(e.text(),/PRIVATE|MUST_NOT_RENDER|HIDDEN/);});
 await test('unsafe or malformed public addresses cannot become connection links',async()=>{const e=environment();e.data.public_address='javascript:alert(1)';await e.login();assert.equal(e.$('gateway-address-section').hidden,true);assert.equal(e.$('gateway-address').textContent,'');});
 await test('only an open authenticated dialog polls and closing clears the timer',async()=>{const e=environment();await e.login();assert.equal(e.calls.length,1);await e.advance(3000);assert.equal(e.calls.length,2);e.panel.close();const before=e.calls.length;await e.advance(9000);assert.equal(e.calls.length,before);assert.equal(e.timers.size,0);assert.equal(e.$('gateway-world-list').children.length,0);});
 await test('the initial load has feedback while repeated reads keep the displayed dialog steady',async()=>{
  const e=environment(),first=deferred();e.route=()=>first.promise;
  e.panel.setAuthenticated(true,'player','admin');e.panel.setServers(e.servers);e.panel.open('first');
  assert.equal(e.$('gateway-loading').hidden,false);assert.equal(e.$('gateway-check').disabled,true);
  first.resolve(structuredClone(e.data));await settle();
  const row=e.$('gateway-world-list').children[0],pending=deferred();e.route=()=>pending.promise;
  await e.advance(3000);
  assert.equal(e.$('gateway-loading').hidden,true);assert.equal(e.$('gateway-check').disabled,false);
  assert.equal(e.$('gateway-refresh').disabled,false);assert.equal(e.$('gateway-world-list').children[0],row);
  await e.panel.refresh();assert.equal(e.calls.length,2);
  pending.resolve(structuredClone(e.data));await settle();assert.equal(e.$('gateway-loading').hidden,true);
 });
 await test('identical periodic responses preserve plan warnings and world nodes and scroll position',async()=>{
  const e=environment();e.data.plan.warnings=['正版客户端仍需验收'];await e.login();
  const ids=['gateway-plan','gateway-warnings','gateway-world-list'];
  const before=ids.map(id=>e.$(id).children.slice());e.$('gateway-dialog').scrollTop=240;
  e.data.internal_revision='unrelated metadata';await e.advance(12000);
  for(let i=0;i<ids.length;i++){assert.equal(e.$(ids[i]).children.length,before[i].length);for(let j=0;j<before[i].length;j++)assert.equal(e.$(ids[i]).children[j],before[i][j]);}
  assert.equal(e.$('gateway-dialog').scrollTop,240);assert.equal(e.$('gateway-loading').hidden,true);assert.equal(e.calls.length,5);
 });
 await test('unchanged polls and main status callbacks write no scalar modal DOM properties',async()=>{
  for(const progress of [false,true]){
   const e=environment();if(progress){e.data.status='preparing';e.data.progress={stage:'copying',message:'正在复制',percent:37.5};}
   await e.login();const writes=[];
   for(const id of ['gateway-refresh','gateway-admin-actions','gateway-check','gateway-prepare','gateway-enable','gateway-disable','gateway-remove','gateway-loading','gateway-status','gateway-reason','gateway-address-section','gateway-address','gateway-validation','gateway-worlds-empty','gateway-progress-section','gateway-progress-label']){
    const node=e.$(id);for(const property of ['hidden','disabled','textContent']){let value=node[property];Object.defineProperty(node,property,{configurable:true,get:()=>value,set:next=>{writes.push(id+':'+property);value=next;}});}
    node.dataset=new Proxy(node.dataset,{set(target,key,value){writes.push(id+':data-'+String(key));target[key]=value;return true;}});
   }
   for(let i=0;i<4;i++){await e.advance(3000);e.panel.setServers(e.servers);e.panel.setAuthenticated(true,'player','admin');}
   assert.deepEqual(writes,[]);
  }
 });
 await test('changed visible facts and worlds update without rebuilding unaffected sections',async()=>{
  const e=environment();e.data.plan.warnings=['仍需验证'];await e.login();
  const warning=e.$('gateway-warnings').children[0],world=e.$('gateway-world-list').children[0];
  e.data.plan.components[0].version='next';e.data.worlds[0].state='running';e.data.worlds[0].players=2;
  await e.advance(3000);assert.match(e.text(),/next/);assert.match(e.text(),/运行中 · 2 人/);
  assert.notEqual(e.$('gateway-world-list').children[0],world);assert.equal(e.$('gateway-warnings').children[0],warning);
  e.data.worlds=[];await e.advance(3000);assert.equal(e.$('gateway-world-list').children.length,0);assert.equal(e.$('gateway-worlds-empty').hidden,false);
 });
 await test('a failed background read keeps the last content visible but withdraws action authority',async()=>{
  const e=environment();await e.login();const row=e.$('gateway-world-list').children[0];
  e.route=()=>{throw new Error('temporary read failure');};await e.advance(3000);
  assert.equal(e.$('gateway-loading').hidden,true);assert.equal(e.$('gateway-world-list').children[0],row);
  await e.click('prepare');assert.equal(e.posts().length,0);
  e.route=()=>structuredClone(e.data);await e.advance(3000);
  assert.equal(e.$('gateway-world-list').children[0],row);assert.equal(e.$('gateway-check').disabled,false);
 });
 await test('an action supersedes a silent read and ignores its late response',async()=>{
  const e=environment();await e.login();const pending=deferred(),stale=structuredClone(e.data);let reads=0;
  e.route=(url,body)=>{if(body){Object.assign(e.data,{status:'prepared',can_enable:true});return{message:'queued'};}return ++reads===1?pending.promise:structuredClone(e.data);};
  await e.advance(3000);assert.equal(e.calls.length,2);await e.click('check');
  assert.equal(e.posts().length,1);assert.equal(e.$('gateway-status').textContent,'组件已准备');
  pending.resolve(stale);await settle();assert.equal(e.$('gateway-status').textContent,'组件已准备');
  assert.equal(e.$('gateway-enable').disabled,false);await e.advance(3000);assert.equal(e.$('gateway-status').textContent,'组件已准备');
 });
 await test('background preparation remains busy while observed and stops upon completion',async()=>{const e=environment();e.data.status='preparing';e.data.progress={message:'正在复制独立副本',percent:35};e.data.can_prepare=false;await e.login();assert.equal(e.panel.isBusy(),true);assert.equal(e.$('gateway-progress-section').hidden,false);assert.equal(e.$('gateway-progress').value,35);await e.click('check');assert.equal(e.posts().length,0);e.data.status='prepared';e.data.can_enable=true;await e.advance(3000);assert.equal(e.panel.isBusy(),false);assert.equal(e.$('gateway-enable').disabled,false);});
 await test('check and preparation immediately show persistent indeterminate progress during submission',async()=>{
  for(const action of ['check','prepare']){
   const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);
   const task=e.click(action);assert.equal(e.$('gateway-progress-section').hidden,false);assert.match(e.$('gateway-progress-label').textContent,/正在提交/);
   assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);
   await e.advance(5000);assert.equal(e.$('notice-banner').hidden,true);assert.equal(e.$('gateway-progress-section').hidden,false);
   pending.resolve({message:'queued'});await task;
  }
 });
 await test('accepted preparation keeps progress through the first status gap and hides it upon completion',async()=>{
  const e=environment();await e.login();await e.click('prepare');
  assert.equal(e.$('gateway-progress-section').hidden,false);assert.match(e.$('gateway-progress-label').textContent,/已提交.*等待/);
  e.data.status='preparing';await e.advance(3000);assert.equal(e.$('gateway-progress-section').hidden,false);
  assert.match(e.$('gateway-progress-label').textContent,/正在准备/);assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);
  e.data.status='prepared';await e.advance(3000);assert.equal(e.$('gateway-progress-section').hidden,true);
  e.panel.close();await e.open();assert.equal(e.$('gateway-progress-section').hidden,true);
 });
 await test('active backend phases show indeterminate progress even without a progress object',async()=>{
  for(const [status,label] of [['checking',/正在检查/],['preparing',/正在准备/],['stopping',/正在保存/]]){
   const e=environment();e.data.status=status;delete e.data.progress;await e.login();
   assert.equal(e.$('gateway-progress-section').hidden,false);assert.match(e.$('gateway-progress-label').textContent,label);
   assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);
  }
 });
 await test('real progress values and phase messages update without retaining an invented percentage',async()=>{
  const e=environment();e.data.status='preparing';e.data.progress={message:'正在获取组件',percent:0};await e.login();
  assert.equal(e.$('gateway-progress').value,0);assert.equal(e.$('gateway-progress-label').textContent,'0%（当前步骤） · 正在获取组件');
  e.data.progress={message:'正在创建独立实例和存档副本'};await e.advance(3000);
  assert.equal(e.$('gateway-progress-label').textContent,e.data.progress.message);assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);
  e.data.status='prepared';e.data.progress={message:'HISTORICAL_PROGRESS',percent:100};await e.advance(3000);
  assert.equal(e.$('gateway-progress-section').hidden,true);assert.equal(e.$('gateway-progress-label').textContent,'');
 });
 await test('temporary read errors keep current preparation progress until a failed result is observed',async()=>{
  const e=environment();await e.login();await e.click('prepare');
  e.route=()=>{throw new Error('temporary read failure');};await e.advance(3000);
  assert.equal(e.$('gateway-progress-section').hidden,false);assert.match(e.$('gateway-progress-label').textContent,/等待/);
  e.data.status='failed';e.route=()=>structuredClone(e.data);await e.advance(3000);
  assert.equal(e.$('gateway-progress-section').hidden,true);assert.equal(e.$('gateway-progress-label').textContent,'');
 });
 await test('measured phase progress displays the current step actual percentage and exact counters',async()=>{
  const e=environment();e.data.status='preparing';e.data.progress={stage:'components',message:'正在下载并校验桥接组件',percent:37.125,completed:297,total:800,unit:'bytes'};await e.login();
  assert.equal(e.$('gateway-progress').value,37.125);assert.equal(e.$('gateway-progress-label').textContent,'组件下载与校验 · 37.13%（当前步骤） · 297 / 800 字节 · 正在下载并校验桥接组件');
  e.data.progress={stage:'copying',message:'正在复制存档文件',percent:50,completed:3,total:6,unit:'items'};await e.advance(3000);
  assert.equal(e.$('gateway-progress').value,50);assert.match(e.$('gateway-progress-label').textContent,/创建组件和存档副本 · 50%（当前步骤） · 3 \/ 6 项 · 正在复制存档文件/);
 });
 await test('a new measurable phase resets its own percentage without implying overall completion',async()=>{
  const e=environment();e.data.status='preparing';e.data.progress={stage:'components',message:'所有组件校验完成',percent:100,completed:2,total:2,unit:'items'};await e.login();
  assert.match(e.$('gateway-progress-label').textContent,/组件下载与校验 · 100%（当前步骤）/);
  e.data.progress={stage:'copying',message:'正在枚举副本文件',percent:null};await e.advance(3000);
  assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);assert.match(e.$('gateway-progress-label').textContent,/创建组件和存档副本 · 正在枚举/);assert.doesNotMatch(e.$('gateway-progress-label').textContent,/%/);
  e.data.progress={stage:'copying',message:'开始复制',percent:0,completed:0,total:8,unit:'files'};await e.advance(3000);
  assert.equal(e.$('gateway-progress').value,0);assert.match(e.$('gateway-progress-label').textContent,/0%（当前步骤） · 0 \/ 8 个文件/);
 });
 await test('malformed progress counters never become arbitrary text or reveal private data',async()=>{
  const e=environment();e.data.status='preparing';e.data.progress={stage:'C:\\PRIVATE\\stage',message:'token=HIDDEN',percent:NaN,completed:9,total:2,unit:'PASSWORD_VALUE'};await e.login();
  assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);assert.match(e.$('gateway-progress-label').textContent,/正在准备/);assert.doesNotMatch(e.$('gateway-progress-label').textContent,/PRIVATE|HIDDEN|PASSWORD_VALUE|9 \/ 2/);
 });
 await test('a newly observed lobby failure raises one five second error banner and updates status',async()=>{
  const e=environment();e.data.status='starting';await e.login();assert.equal(e.$('notice-banner').hidden,true);
  e.data.status='failed';e.data.failure={id:'a'.repeat(32),kind:'lobby',message:'大厅进程启动后退出，请查看日志。'};await e.advance(3000);
  assert.equal(e.$('gateway-status').textContent,'大厅启动未完成');assert.equal(e.$('notice-title').textContent,'大厅启动失败');assert.equal(e.$('notice-banner').dataset.kind,'error');assert.match(e.$('notice-text').textContent,/大厅进程启动后退出/);
  await e.advance(5000);assert.equal(e.$('notice-banner').hidden,true);await e.advance(6000);assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('historical startup failures never replay when opening a dialog or changing login scope',async()=>{
  const e=environment();Object.assign(e.data,{status:'failed',failure:{id:'b'.repeat(32),kind:'lobby',message:'HISTORICAL_FAILURE'}});await e.login();assert.equal(e.$('notice-banner').hidden,true);
  e.panel.close();await e.open();assert.equal(e.$('notice-banner').hidden,true);
  e.panel.setAuthenticated(false,null);await e.login();assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('each later startup attempt has its own failure warning while an old event cannot reappear',async()=>{
  const e=environment();await e.login();e.data.status='failed';e.data.failure={id:'c'.repeat(32),kind:'proxy',message:'代理启动失败'};await e.advance(3000);assert.match(e.$('notice-text').textContent,/代理启动失败/);
  await e.advance(3000);e.data.status='starting';e.data.failure=null;await e.advance(3000);
  e.data.status='failed';e.data.failure={id:'d'.repeat(32),kind:'lobby',message:'第二次大厅启动失败'};await e.advance(3000);assert.match(e.$('notice-text').textContent,/第二次大厅启动失败/);
  await e.advance(3000);e.data.failure={id:'c'.repeat(32),kind:'proxy',message:'旧代理失败'};await e.advance(5000);assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('runtime failure warnings reject unknown IDs and sanitize private reasons',async()=>{
  const e=environment();await e.login();e.data.status='failed';e.data.failure={id:'INVALID',kind:'lobby',message:'ignored'};await e.advance(5000);assert.equal(e.$('notice-banner').hidden,true);
  e.data.failure={id:'e'.repeat(32),kind:'lobby',message:'C:\\PRIVATE\\lobby token=HIDDEN'};await e.advance(3000);assert.equal(e.$('notice-banner').dataset.kind,'error');assert.match(e.$('notice-text').textContent,/大厅启动失败.*查看服务器日志/);assert.doesNotMatch(e.$('notice-text').textContent,/PRIVATE|HIDDEN/);
 });
 await test('a stale failure response cannot emit a warning after the dialog closes',async()=>{
  const e=environment();await e.login();const pending=deferred();e.route=()=>pending.promise;const task=e.panel.refresh();e.panel.close();
  pending.resolve({...structuredClone(e.data),status:'failed',failure:{id:'f'.repeat(32),kind:'lobby',message:'STALE_FAILURE'}});await task;assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('enable disable and backup removal display progress while their foreground request is pending',async()=>{
  for(const action of ['enable','disable','remove']){
   const e=environment();Object.assign(e.data,{can_enable:true,can_disable:true,can_remove:true});await e.login();
   const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);const task=e.click(action);
   assert.equal(e.$('gateway-progress-section').hidden,false);assert.match(e.$('gateway-progress-label').textContent,/正在/);
   assert.equal(Object.hasOwn(e.$('gateway-progress'),'value'),false);pending.resolve({message:'done'});await task;
   assert.equal(e.$('gateway-progress-section').hidden,true);
  }
 });
 await test('closing or logging out removes current progress and cannot restore it from a late response',async()=>{
  for(const logout of [false,true]){
   const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);
   const task=e.click('prepare');assert.equal(e.$('gateway-progress-section').hidden,false);
   if(logout)e.panel.setAuthenticated(false,null);else e.panel.close();
   assert.equal(e.$('gateway-progress-section').hidden,true);pending.resolve({message:'queued'});await task;
   assert.equal(e.$('gateway-progress-section').hidden,true);assert.equal(e.$('gateway-progress-label').textContent,'');
  }
 });
 await test('deferred mutation prevents repeated submission refresh or reopening',async()=>{const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);const task=e.click('prepare');assert.equal(e.panel.isBusy(),true);assert.equal(e.$('gateway-prepare').textContent,'正在提交…');await e.click('prepare');await e.click('check');await e.panel.refresh();await e.open();assert.equal(e.posts().length,1);e.data.status='prepared';pending.resolve({message:'submitted'});await task;assert.equal(e.panel.isBusy(),false);});
 await test('closing before a late GET cannot repopulate an old dialog',async()=>{const e=environment(),pending=deferred();e.route=()=>pending.promise;e.panel.setAuthenticated(true,'player','admin');e.panel.setServers(e.servers);e.panel.open('first');e.panel.close();pending.resolve(structuredClone(e.data));await settle();assert.equal(e.$('gateway-dialog').open,false);assert.equal(e.$('gateway-world-list').children.length,0);assert.equal(e.timers.size,0);});
 await test('downgrade closes administrator UI and suppresses an old mutation result',async()=>{const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);const task=e.click('prepare');e.panel.setAuthenticated(true,'player','user');pending.resolve({message:'OLD_ADMIN_RESULT'});await task;assert.equal(e.$('gateway-dialog').open,false);assert.equal(e.$('gateway-admin-actions').hidden,true);assert.notEqual(e.$('notice-text').textContent,'OLD_ADMIN_RESULT');});
 await test('server removal and logout stop polling without replaying prior results',async()=>{const e=environment();await e.login();e.panel.setServers([]);assert.equal(e.$('gateway-dialog').open,false);e.panel.setAuthenticated(false,null);await e.advance(6000);assert.equal(e.calls.length,1);assert.equal(e.$('notice-banner').hidden,true);});
 await test('timeouts explain an unknown outcome and never retry a POST',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){const error=new Error('timeout');error.timeout=true;throw error;}return structuredClone(e.data);};await e.click('prepare');assert.match(e.$('notice-text').textContent,/结果暂时未知/);await e.advance(6000);assert.equal(e.posts().length,1);});
 await test('401 expiry clears the dialog through the shared login handler',async()=>{const e=environment();await e.login();e.route=()=>{const error=new Error('expired');error.status=401;throw error;};await e.click('check');assert.equal(e.unauthorized,1);assert.equal(e.$('gateway-dialog').open,false);assert.equal(e.$('gateway-admin-actions').hidden,true);});
 await test('malformed status or ID stays disabled and cannot create guessed configurations',async()=>{for(const change of [{id:'other'},{status:'unknown-new-status'}]){const e=environment();Object.assign(e.data,change);await e.login();assert.equal(e.$('gateway-check').disabled,true);await e.click('prepare');assert.equal(e.posts().length,0);assert.match(e.$('notice-text').textContent,/状态暂不可用/);}});
 await test('a foreground world start shutdown or deletion blocks gateway handlers',async()=>{const e=environment();await e.login();e.blocked=true;e.panel.updateControls();for(const action of ['check','prepare'])await e.click(action);assert.equal(e.posts().length,0);assert.equal(e.$('gateway-check').disabled,true);});
 await test('reopening a completed preparation displays state without a historical banner',async()=>{const e=environment();e.data.status='prepared';e.data.message='HISTORICAL_RESULT';await e.login();assert.equal(e.$('notice-banner').hidden,true);e.panel.close();await e.open();assert.equal(e.$('notice-banner').hidden,true);assert.doesNotMatch(e.text(),/HISTORICAL_RESULT/);});
 await test('checking immediately shows visible progress while the request is pending',async()=>{const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);const task=e.click('check');assert.match(e.$('notice-text').textContent,/正在检查适配/);assert.equal(e.$('notice-banner').dataset.kind,'info');assert.equal(e.$('gateway-check').textContent,'正在检查适配…');assert.equal(e.panel.isBusy(),true);await e.advance(5000);assert.equal(e.$('notice-banner').hidden,true);pending.resolve({message:'queued'});await task;assert.match(e.$('notice-text').textContent,/检查完成，可以准备/);assert.equal(e.$('notice-banner').dataset.kind,'success');});
 await test('an immediate completed check reports readiness without requiring an observed checking state',async()=>{const e=environment();await e.login();e.data.reason='适配检查通过，可以准备组件和存档副本。';await e.click('check');assert.equal(e.$('notice-text').textContent,e.data.reason);assert.equal(e.$('notice-banner').dataset.kind,'success');assert.equal(e.$('gateway-prepare').disabled,false);assert.equal(e.panel.isBusy(),false);});
 await test('an asynchronous check reports completion once and never replays it after reopening or login',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){e.data.status='checking';return{message:'queued'};}return structuredClone(e.data);};await e.click('check');assert.equal(e.$('gateway-status').textContent,'正在检查适配');assert.equal(e.$('gateway-check').textContent,'正在检查适配…');e.data.status='unprepared';e.data.reason='适配检查通过，可以准备组件和存档副本。';await e.advance(3000);assert.equal(e.$('notice-text').textContent,e.data.reason);await e.advance(6000);assert.equal(e.$('notice-banner').hidden,true);e.panel.close();await e.open();assert.equal(e.$('notice-banner').hidden,true);e.panel.setAuthenticated(false,null);await e.login();assert.equal(e.$('notice-banner').hidden,true);});
 await test('checking an already prepared gateway reports preserved copies without inventing a new preparation',async()=>{const e=environment();e.data.status='prepared';e.data.can_prepare=false;e.data.can_enable=true;await e.login();e.data.reason='适配检查通过，已准备的入口副本已保留。';await e.click('check');assert.equal(e.$('notice-text').textContent,e.data.reason);assert.equal(e.$('notice-banner').dataset.kind,'success');assert.equal(e.posts().length,1);assert.equal(e.$('gateway-prepare').disabled,true);});
 await test('failed or blocked check results display the specific reason as an error',async()=>{for(const status of ['blocked','failed']){const e=environment();await e.login();e.route=(url,body)=>{if(body){Object.assign(e.data,{status,can_prepare:false,reason:'此版本的桥接组件尚不可用。'});return{message:'queued'};}return structuredClone(e.data);};await e.click('check');assert.match(e.$('notice-text').textContent,/适配检查未通过.*此版本的桥接组件尚不可用/);assert.equal(e.$('notice-banner').dataset.kind,'error');assert.equal(e.$('gateway-status').dataset.state,status);assert.equal(e.$('gateway-reason').dataset.state,status);assert.equal(e.panel.isBusy(),false);}});
 await test('a preparation submission is informative and never claims success before the background job finishes',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){e.data.status='preparing';return{message:'准备成功'};}return structuredClone(e.data);};await e.click('prepare');assert.equal(e.$('notice-banner').dataset.kind,'info');assert.match(e.$('notice-text').textContent,/任务已提交/);assert.doesNotMatch(e.$('notice-text').textContent,/准备成功/);assert.equal(e.panel.isBusy(),true);assert.equal(e.$('gateway-prepare').textContent,'正在准备…');});
 await test('background preparation failure reports the current task once and keeps status and reason marked red',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){e.data.status='preparing';return{message:'queued'};}return structuredClone(e.data);};await e.click('prepare');Object.assign(e.data,{status:'failed',reason:'入口适配标识无效，无法建立副本。'});await e.advance(3000);assert.equal(e.$('notice-text').textContent,'准备失败：'+e.data.reason+'请联系管理员。');assert.equal(e.$('notice-banner').dataset.kind,'error');assert.equal(e.$('gateway-status').dataset.state,'failed');assert.equal(e.$('gateway-reason').dataset.state,'failed');assert.equal(e.$('gateway-reason').textContent,e.data.reason);assert.equal(e.panel.isBusy(),false);await e.advance(6000);assert.equal(e.$('notice-banner').hidden,true);e.panel.close();await e.open();assert.equal(e.$('notice-banner').hidden,true);});
 await test('completed preparation reports actual prepared state and retains the client verification caveat',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){Object.assign(e.data,{status:'prepared',can_enable:true});return{message:'queued'};}return structuredClone(e.data);};await e.click('prepare');assert.equal(e.$('notice-banner').dataset.kind,'success');assert.match(e.$('notice-text').textContent,/已准备.*还需实际客户端登录及选档验收/);assert.equal(e.$('gateway-validation').hidden,false);assert.equal(e.panel.isBusy(),false);await e.advance(6000);assert.equal(e.$('notice-banner').hidden,true);});
 await test('a queued task blocks duplicate actions before its first preparing snapshot arrives',async()=>{const e=environment();await e.login();await e.click('prepare');assert.equal(e.panel.isBusy(),true);assert.equal(e.$('gateway-check').disabled,true);await e.click('prepare');await e.click('check');assert.equal(e.posts().length,1);e.data.status='preparing';await e.advance(3000);assert.equal(e.panel.isBusy(),true);e.data.status='prepared';await e.advance(3000);assert.equal(e.panel.isBusy(),false);});
 await test('historical failure snapshots show their reason without replaying an operation banner',async()=>{const e=environment();e.data.status='failed';e.data.reason='上次准备因版本不兼容而失败。';await e.login();assert.equal(e.$('notice-banner').hidden,true);assert.equal(e.$('gateway-reason').textContent,e.data.reason);assert.equal(e.$('gateway-status').dataset.state,'failed');assert.equal(e.$('gateway-reason').dataset.state,'failed');e.panel.close();await e.open();assert.equal(e.$('notice-banner').hidden,true);});
 await test('closing or logging out during background preparation drops task notifications',async()=>{for(const logout of [false,true]){const e=environment();await e.login();e.route=(url,body)=>{if(body){e.data.status='preparing';return{message:'queued'};}return structuredClone(e.data);};await e.click('prepare');await e.advance(3000);if(logout)e.panel.setAuthenticated(false,null);else e.panel.close();e.data.status='failed';e.data.reason='OLD_FAILURE';await e.advance(6000);if(logout)await e.login();else await e.open();assert.equal(e.$('notice-banner').hidden,true);assert.equal(e.$('gateway-reason').textContent,'OLD_FAILURE');}});
 await test('temporary state read failures retain current task tracking until the result can be read',async()=>{const e=environment();await e.login();let failRead=false;e.route=(url,body)=>{if(body){e.data.status='preparing';return{message:'queued'};}if(failRead)throw new Error('temporary read error');return structuredClone(e.data);};await e.click('prepare');failRead=true;await e.advance(3000);assert.equal(e.panel.isBusy(),true);failRead=false;Object.assign(e.data,{status:'failed',reason:'已验证的组件下载校验失败。'});await e.advance(3000);assert.equal(e.$('notice-text').textContent,'准备失败：'+e.data.reason+'请联系管理员。');assert.equal(e.panel.isBusy(),false);});
 await test('task failure banners do not disclose unsafe private paths or secrets',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){Object.assign(e.data,{status:'failed',reason:'C:\\PRIVATE\\component.jar token=HIDDEN'});return{message:'queued'};}return structuredClone(e.data);};await e.click('prepare');assert.equal(e.$('notice-banner').dataset.kind,'error');assert.doesNotMatch(e.$('notice-text').textContent,/PRIVATE|HIDDEN|component.jar/);assert.match(e.$('notice-text').textContent,/准备失败.*请联系管理员/);});
 await test('failure messages already carrying a backend prefix are not prefixed twice',async()=>{for(const action of ['check','prepare']){const e=environment();await e.login();const reason=action==='check'?'适配检查失败：加载器版本无法核实。':'准备失败：组件哈希校验未通过。';e.route=(url,body)=>{if(body){Object.assign(e.data,{status:'failed',reason});return{message:'queued'};}return structuredClone(e.data);};await e.click(action);assert.equal(e.$('notice-text').textContent,reason+'请联系管理员。');assert.equal(e.$('notice-banner').dataset.kind,'error');}});
 await test('red failure styles apply only to failed and blocked states',async()=>{const css=fs.readFileSync(path.join(__dirname,'..','..','panel','gateways.css'),'utf8');for(const id of ['gateway-status','gateway-reason'])for(const state of ['failed','blocked'])assert(css.includes('#'+id+'[data-state="'+state+'"]'));const e=environment();e.data.status='failed';await e.login();e.data.status='prepared';await e.panel.refresh();assert.equal(e.$('gateway-status').dataset.state,'prepared');assert.equal(e.$('gateway-reason').dataset.state,'prepared');e.panel.close();assert.equal(e.$('gateway-reason').dataset.state,'');});
 await test('independent accessible assets load before the main application',async()=>{const html=fs.readFileSync(path.join(__dirname,'..','..','panel','index.html'),'utf8');assert(html.indexOf('/gateways.js')<html.indexOf('/app.js'));assert.match(html,/id="gateway-dialog" aria-labelledby="gateway-title"/);assert.match(html,/原服务端和原存档保留/);assert.match(fs.readFileSync(path.join(__dirname,'..','..','panel','gateways.css'),'utf8'),/max-height:calc\(100dvh - 32px\)/);});
 await test('lobby proxy and backend warning banners preserve the failure reason and ask the administrator once',async()=>{
  for(const [index,kind] of ['lobby','proxy','backend'].entries()){
   const e=environment();await e.login();e.data.status='failed';e.data.failure={id:String(index+5).repeat(32),kind,message:'具体处理步骤失败。'};await e.advance(3000);
   assert.equal(e.$('notice-text').textContent,'测试整合包：具体处理步骤失败。请联系管理员。');
   e.data.failure={id:String(index+5).repeat(31)+'a',kind,message:'原因为组件校验失败。请联系管理员。'};await e.advance(3000);
   assert.equal(e.$('notice-text').textContent,'测试整合包：原因为组件校验失败。请联系管理员。');assert.equal((e.$('notice-text').textContent.match(/请联系管理员/g)||[]).length,1);
  }
 });
 await test('check preparation and submission failures include contact guidance while retaining the concrete reason',async()=>{
  for(const action of ['check','prepare']){
   const e=environment();await e.login();e.route=(url,body)=>{if(body){e.data.status='failed';e.data.reason='下载组件的校验值不匹配。';return{};}return structuredClone(e.data);};await e.click(action);
   assert.match(e.$('notice-text').textContent,/下载组件的校验值不匹配。请联系管理员。$/);
  }
  const e=environment();await e.login();e.route=(url,body)=>{if(body)throw new Error('组件签名校验失败。');return structuredClone(e.data);};await e.click('prepare');assert.equal(e.$('notice-text').textContent,'组件签名校验失败。请联系管理员。');
 });
 await test('retryable reads and uncertain submission timeouts do not claim an established failure or add contact guidance',async()=>{
  const e=environment();await e.login();e.route=()=>{throw new Error('temporary network issue');};await e.panel.refresh();assert.equal(e.$('notice-text').textContent,'temporary network issue');
  const timeout=environment();await timeout.login();timeout.route=(url,body)=>{if(body){const error=new Error('timeout');error.timeout=true;throw error;}return structuredClone(timeout.data);};await timeout.click('prepare');assert.match(timeout.$('notice-text').textContent,/结果暂时未知/);assert.doesNotMatch(timeout.$('notice-text').textContent,/请联系管理员/);
 });
 if(process.env.MC_PANEL_BROWSER_TEST==='1')await require('./test-admin-ui.cjs').browserModalStability('gateway');
 await test('initial pending snapshots retain loading and retry every second before returning to healthy polling',async()=>{
  const e=environment();let reads=0;e.route=()=>++reads<=2?{pending:true,retry_after:1}:structuredClone(e.data);await e.login();
  assert.equal(reads,1);assert.equal(e.$('gateway-loading').hidden,false);assert.equal(e.$('gateway-status').textContent,'');assert.equal(e.$('notice-banner').hidden,true);
  await e.advance(999);assert.equal(reads,1);await e.advance(1);assert.equal(reads,2);assert.equal(e.$('gateway-loading').hidden,false);
  await e.advance(1000);assert.equal(reads,3);assert.equal(e.$('gateway-loading').hidden,true);assert.equal(e.$('gateway-status').textContent,'尚未准备');
  await e.advance(2999);assert.equal(reads,3);await e.advance(1);assert.equal(reads,4);
 });
 await test('a pending response retains rendered content scroll and nodes without DOM or control churn',async()=>{
  const e=environment();await e.login();const row=e.$('gateway-world-list').children[0];e.$('gateway-dialog').scrollTop=80;const writes=watchGatewayWrites(e);
  e.route=()=>({pending:true,retry_after:1});await e.panel.refresh();assert.deepEqual(writes,[]);assert.equal(e.$('gateway-loading').hidden,true);assert.equal(e.$('gateway-world-list').children[0],row);
  e.route=()=>structuredClone(e.data);await e.advance(1000);assert.deepEqual(writes,[]);assert.equal(e.$('gateway-dialog').scrollTop,80);assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('closing or signing out cancels pending retry timers without any old-scope reads',async()=>{
  for(const logout of [false,true]){const e=environment();e.route=()=>({pending:true,retry_after:1});await e.login();const reads=e.calls.length;
   if(logout)e.panel.setAuthenticated(false,null);else e.panel.close();await e.advance(9000);assert.equal(e.calls.length,reads);assert.equal(e.$('gateway-dialog').open,false);}
 });
 await test('warm cached refreshes do not grey controls while stale snapshots disable actions once without churn',async()=>{
  const e=environment();await e.login();e.data.refreshing=true;e.data.snapshot_age_seconds=.3;const row=e.$('gateway-world-list').children[0],writes=watchGatewayWrites(e);
  for(let i=0;i<5;i++)await e.panel.refresh();assert.deepEqual(writes,[]);assert.equal(e.$('gateway-check').disabled,false);assert.equal(e.$('gateway-prepare').disabled,false);
  e.data.snapshot_age_seconds=5;e.data.can_prepare=false;await e.panel.refresh();assert.equal(e.$('gateway-check').disabled,true);assert.equal(e.$('gateway-prepare').disabled,true);
  writes.length=0;for(let i=0;i<5;i++)await e.panel.refresh();assert.deepEqual(writes,[]);assert.equal(e.$('gateway-world-list').children[0],row);
  e.data.refreshing=false;e.data.can_prepare=true;await e.panel.refresh();assert.equal(e.$('gateway-check').disabled,false);assert.equal(e.$('gateway-prepare').disabled,false);
 });
 await test('a stale cached pre-operation state cannot complete or fail a newly accepted task',async()=>{
  const e=environment();await e.login();let cached=true;
  e.route=(url,body)=>body?{message:'queued'}:cached?{...structuredClone(e.data),refreshing:true,snapshot_age_seconds:.3}:{...structuredClone(e.data),status:'prepared',can_enable:true};
  await e.click('prepare');assert.equal(e.panel.isBusy(),true);await e.advance(3000);assert.equal(e.panel.isBusy(),true);assert.doesNotMatch(e.$('notice-text').textContent,/准备失败/);
  cached=false;await e.advance(3000);assert.equal(e.panel.isBusy(),false);assert.match(e.$('notice-text').textContent,/已准备/);
 });
 console.log(`${passed} gateway UI behavior tests passed; mocked API only, no real game operations`);
})().catch(error=>{console.error(error);process.exitCode=1;});

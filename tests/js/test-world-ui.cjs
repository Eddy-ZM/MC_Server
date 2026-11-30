'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'..','..','panel','worlds.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'..','..','panel','index.html'),'utf8');
class Element{
 constructor(tag='div',document=null){this.tagName=tag;this.ownerDocument=document;this.children=[];this.writes={};this.hidden=false;this.disabled=false;this.value='';this.textContent='';this.className='';this.open=false;this.dataset={};this.scrollTop=0;this.selectionStart=0;this.selectionEnd=0;this.selectionDirection='none';}
 append(...items){for(const item of items){if(item.parentNode)item.parentNode.children=item.parentNode.children.filter(node=>node!==item);item.parentNode=this;this.children.push(item);}}
 appendChild(item){this.append(item);return item;}
 replaceChildren(...items){for(const child of [...this.children])child.remove();this.append(...items);}
 contains(node){return this===node||this.children.some(child=>child.contains(node));}
 remove(){if(this.parentNode){this.parentNode.children=this.parentNode.children.filter(node=>node!==this);this.parentNode=null;}if(this.ownerDocument&&this.contains(this.ownerDocument.activeElement))this.ownerDocument.activeElement=null;}
 insertBefore(item,before){if(item===before)return item;if(item.parentNode)item.remove();const index=before?this.children.indexOf(before):this.children.length;if(index<0)throw new Error('Unknown insertion anchor');this.children.splice(index,0,item);item.parentNode=this;return item;}
 focus(){if(this.ownerDocument)this.ownerDocument.activeElement=this;}
 select(){this.selectionStart=0;this.selectionEnd=this.value.length;}
 setSelectionRange(start,end,direction='none'){this.selectionStart=start;this.selectionEnd=end;this.selectionDirection=direction;}
 showModal(){this.open=true;}
 close(){const opened=this.open;this.open=false;if(opened&&this.onclose)this.onclose();if(opened&&this.closed)this.closed();}
 set innerHTML(value){throw new Error('HTML injection: '+value);}
}
for(const property of ['hidden','disabled','value','textContent','className'])Object.defineProperty(Element.prototype,property,{get(){return this['_'+property];},set(value){this.writes[property]=(this.writes[property]||0)+1;this['_'+property]=value;}});
const settle=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return{promise,resolve,reject};};
const world=(id,name,players=[])=>({id:String(id),number:id,name,current:id===1,generated:id===1,participants:players,participant_count:players.length,players_truncated:false});
function environment(){
 const elements=new Map(),timers=new Map();let serial=0;
 const env={calls:[],confirmations:[],answer:true,blocked:false,changes:0,refreshes:0,unauthorized:0,notices:[],
  data:{current_id:'1',worlds:[world(1,'原世界',[{name:'Alex',uuid:'1234'}]),world(2,'新世界')],templates:[],can_manage:true},
  servers:[{id:'first',name:'世界测试服务器',state:'stopped',can_start:true,can_stop:false}]};
 const document={activeElement:null,body:new Element('body'),getElementById(id){if(!elements.has(id)){const e=new Element('div',document);e.hidden=['notice-banner','world-state','world-empty','world-template-field'].includes(id);elements.set(id,e);}return elements.get(id);},createElement(tag){return new Element(tag,document);},querySelector(){return document.getElementById('world-dialog').open?document.getElementById('world-dialog'):null;},addEventListener(name,callback){if(name==='close')document.getElementById('world-dialog').closed=callback;}};
 env.document=document;
 env.$=id=>document.getElementById(id);
 const window={confirm(text){env.confirmations.push(text);return env.answer;},setTimeout(callback,ms){const id=++serial;timers.set(id,{callback,ms});return id;},clearTimeout(id){timers.delete(id);}};
 const context=vm.createContext({window,document,console});
 vm.runInContext(fs.readFileSync(path.join(__dirname,'..','..','panel','notifications.js'),'utf8'),context);
 vm.runInContext(source,context);
 env.panel=window.WorldPanel;env.timers=timers;
 env.panel.configure({request:async(url,body,timeout)=>{env.calls.push({url,body,timeout});if(env.route)return env.route(url,body,timeout);return body?{message:'存档操作已完成'}:structuredClone(env.data);},
  onBusyChange(){env.changes++;},isBlocked(){return env.blocked;},refreshStatus(){env.refreshes++;},onUnauthorized(){env.unauthorized++;env.panel.setAuthenticated(false,null);}});
 env.open=async()=>{env.panel.open('first');await settle();};
 env.login=async()=>{env.panel.setAuthenticated(true,'player');env.panel.setServers(env.servers);await env.open();};
 env.submit=()=>env.$('world-form').onsubmit({preventDefault(){}});
 env.switch=(index=1)=>env.$('world-list').children[index].children.at(-1).onclick();
 env.text=()=>{const read=e=>e.textContent+' '+e.children.map(read).join(' ');return read(env.$('world-list'));};
 env.expire=()=>{for(const[id,timer]of timers){assert.equal(timer.ms,5000);timers.delete(id);timer.callback();}};
 return env;
}
module.exports={environment,world,settle,deferred};
if(require.main===module)(async()=>{
 let passed=0;const test=async(name,run)=>{await run();passed++;console.log('PASS: '+name);};
 await test('anonymous callers never open or read worlds',async()=>{const e=environment();e.panel.setServers(e.servers);await e.open();await e.submit();assert.equal(e.calls.length,0);assert.equal(e.$('world-dialog').open,false);});
 await test('ordinary login opens independent dialog and shows stable numbers players and ungenerated world',async()=>{const e=environment();await e.login();assert.equal(e.$('world-dialog').open,true);assert.equal(e.calls[0].url,'/api/servers/first/worlds');assert.match(e.text(),/存档 #1/);assert.match(e.text(),/Alex/);assert.match(e.text(),/待首次开服生成/);assert.match(e.text(),/暂无玩家记录/);assert.equal(e.$('world-list').children[0].children.at(-1).disabled,true);});
 await test('HTML in world and participant names is rendered only as literal text',async()=>{const e=environment();e.data.worlds[0].name='<script>never</script>';e.data.worlds[0].participants=[{name:'<img onerror=evil>',uuid:null}];await e.login();assert.match(e.text(),/<script>never/);assert.match(e.text(),/<img onerror=evil>/);});
 await test('unknown UUID and truncated participants remain visible without fabricating names',async()=>{const e=environment();e.data.worlds[0].participants=[{name:null,uuid:'unresolved-uuid'}];e.data.worlds[0].players_truncated=true;await e.login();assert.match(e.text(),/未识别玩家 · unresolved-uuid/);assert.match(e.text(),/仅显示部分玩家/);});
 await test('bounded participant scans label their count as a minimum rather than an exact total',async()=>{const e=environment();e.data.worlds[0].participant_count_exact=false;e.data.worlds[0].players_truncated=true;await e.login();assert.match(e.text(),/参与玩家 · 至少 1 人/);assert.match(e.text(),/仅显示部分玩家记录/);assert.match(e.$('world-list').children[1].children[2].textContent,/参与玩家 · 0 人/);});
 await test('running unknown cooldown and pending shutdown permit viewing but never mutation',async()=>{for(const state of ['running','unknown','cooldown','starting']){const e=environment();e.servers[0]={...e.servers[0],state,can_start:false};await e.login();await e.submit();await e.switch();assert.equal(e.calls.length,1);assert.equal(e.$('world-create').disabled,true);}const e=environment();e.servers[0].shutdown={status:'scheduled'};await e.login();await e.submit();assert.equal(e.calls.length,1);});
 await test('live status transitions and unavailable polling immediately disable stale world actions',async()=>{const e=environment();await e.login();assert.equal(e.$('world-create').disabled,false);e.panel.setServers([{...e.servers[0],state:'running',can_start:false}]);assert.equal(e.$('world-create').disabled,true);e.panel.setServers(e.servers);assert.equal(e.$('world-create').disabled,false);e.panel.setStatusUnavailable();assert.equal(e.$('world-create').disabled,true);assert.match(e.$('world-state').textContent,/无法确认/);});
 await test('pending recovery reason and server refusal are respected even when host is stopped',async()=>{const e=environment();e.data.can_manage=false;e.data.pending_recovery=true;e.data.reason='请关闭服务器后恢复存档';await e.login();assert.equal(e.$('world-create').disabled,true);assert.match(e.$('world-state').textContent,/恢复存档/);await e.submit();assert.equal(e.calls.length,1);});
 await test('an unfinished recovery can show no current world without inventing world one',async()=>{const e=environment();e.data={current_id:null,worlds:[],templates:[],can_manage:false,pending_recovery:true,reason:'上次存档操作尚未完成，请关闭服务器后重新打开存档窗口'};e.servers[0]={...e.servers[0],state:'running',can_start:false};await e.login();assert.equal(e.$('world-list').children.length,0);assert.equal(e.$('world-create').disabled,true);assert.match(e.$('world-state').textContent,/上次存档操作尚未完成/);assert.equal(e.$('notice-banner').hidden,true);});
 await test('a missing historical save cannot be selected and is never presented as a fresh world',async()=>{const e=environment();e.data.worlds[1].can_switch=false;e.data.worlds[1].available=false;await e.login();assert.equal(e.$('world-list').children[1].children.at(-1).disabled,true);assert.match(e.$('world-list').children[1].children[1].textContent,/文件不在主机上/);await e.switch();assert.equal(e.calls.length,1);});
 await test('the current ungenerated placeholder honors explicit switch permission and shows pending generation',async()=>{const e=environment();Object.assign(e.data.worlds[0],{generated:false,available:false,can_switch:true});await e.login();const card=e.$('world-list').children[0];assert.match(card.children[1].textContent,/待首次开服生成/);assert.doesNotMatch(card.children[1].textContent,/文件不在主机上/);assert.equal(card.children.at(-1).textContent,'当前存档');assert.equal(card.children.at(-1).disabled,true);});
 await test('cancelling switch or creation makes no POST',async()=>{const e=environment();await e.login();e.answer=false;await e.switch();await e.submit();assert.equal(e.calls.length,1);assert.equal(e.confirmations.length,2);});
 await test('switch sends only selected stable ID and refreshes current dialog without starting a server',async()=>{const e=environment();await e.login();await e.switch();const call=e.calls.find(call=>call.body);assert.equal(call.url,'/api/servers/first/worlds/switch');assert.deepEqual(JSON.parse(JSON.stringify(call.body)),{world_id:'2'});assert.equal(call.timeout,120000);assert.equal(e.refreshes,1);assert.equal(e.calls.filter(call=>!call.body).length,2);assert.equal(e.$('notice-text').textContent,'存档操作已完成');e.expire();assert.equal(e.$('notice-banner').hidden,true);});
 await test('new world sends optional trimmed name and null template with no implicit start',async()=>{const e=environment();await e.login();e.$('world-name').value='  夏日世界  ';await e.submit();const call=e.calls.find(call=>call.body);assert.equal(call.url,'/api/servers/first/worlds/create');assert.deepEqual(JSON.parse(JSON.stringify(call.body)),{name:'夏日世界',template_id:null});assert.equal(e.$('world-name').value,'');assert.equal(e.calls.some(call=>call.url==='/api/start'),false);});
 await test('map packs default to first supplied template and never offer an empty-world option',async()=>{const e=environment();e.data.templates=[{id:'template-one',name:'官方地图'},{id:'template-two',name:'第二地图'}];await e.login();assert.equal(e.$('world-template-field').hidden,false);assert.equal(e.$('world-template').value,'template-one');assert.equal(e.$('world-template').children.length,2);await e.submit();assert.equal(e.calls.find(call=>call.body).body.template_id,'template-one');});
 await test('five unchanged polls preserve rows options focus selection scroll and all unchanged control properties',async()=>{
  const e=environment();e.data.templates=[{id:'first-map',name:'首个模板'},{id:'second-map',name:'第二模板'}];await e.login();
  const list=e.$('world-list'),row=list.children[1],players=row.children[3].children[0],select=e.$('world-template'),option=select.children[1],name=e.$('world-name');
  select.value='second-map';name.value='创建中的名称';name.focus();name.setSelectionRange(2,5,'backward');list.scrollTop=147;e.$('world-dialog').scrollTop=319;
  const watched=[e.$('world-create'),e.$('world-refresh'),e.$('world-state'),select,row,row.children[0],row.children.at(-1)];const writes=watched.map(node=>JSON.stringify(node.writes));
  for(let index=0;index<5;index++)await e.panel.refresh();
  assert.equal(list.children[1],row);assert.equal(row.children[3].children[0],players);assert.equal(select.children[1],option);assert.equal(select.value,'second-map');assert.equal(name.value,'创建中的名称');
  assert.equal(e.document.activeElement,name);assert.deepEqual([name.selectionStart,name.selectionEnd,name.selectionDirection],[2,5,'backward']);assert.equal(list.scrollTop,147);assert.equal(e.$('world-dialog').scrollTop,319);
  assert.deepEqual(watched.map(node=>JSON.stringify(node.writes)),writes);
 });
 await test('background reads keep actions stable while explicit refresh shows bounded loading',async()=>{
  const e=environment();await e.login();const pending=deferred();e.route=()=>pending.promise;const task=e.panel.refresh();
  assert.equal(e.$('world-create').disabled,false);assert.equal(e.$('world-refresh').disabled,false);assert.equal(e.$('world-state').hidden,true);
  pending.resolve(structuredClone(e.data));await task;
  const manual=deferred();e.route=()=>manual.promise;e.$('world-refresh').onclick();assert.equal(e.$('world-create').disabled,true);assert.match(e.$('world-state').textContent,/正在读取/);
  manual.resolve(structuredClone(e.data));await settle();assert.equal(e.$('world-create').disabled,false);
 });
 await test('temporary polling failure preserves last validated rows and form then recovers permissions',async()=>{
  const e=environment();await e.login();const row=e.$('world-list').children[1];e.$('world-name').value='不要清除';e.route=()=>{throw new Error('暂时离线');};
  await e.panel.refresh();assert.equal(e.$('world-list').children[1],row);assert.equal(e.$('world-name').value,'不要清除');assert.equal(e.$('world-create').disabled,true);
  e.route=()=>structuredClone(e.data);await e.panel.refresh();assert.equal(e.$('world-list').children[1],row);assert.equal(e.$('world-create').disabled,false);
 });
 await test('real list template current and permission changes apply while surviving IDs keep their nodes',async()=>{
  const e=environment();e.data.templates=[{id:'first-map',name:'旧名称'},{id:'remove-map',name:'将删除'}];await e.login();
  const row=e.$('world-list').children[1],option=e.$('world-template').children[0];e.data.current_id='2';e.data.worlds=[{...e.data.worlds[1],name:'更新名称'},world(3,'新增世界')];e.data.can_manage=false;
  e.data.templates=[{id:'new-map',name:'新模板'},{id:'first-map',name:'修改后的模板'}];await e.panel.refresh();
  assert.equal(e.$('world-list').children.length,2);assert.equal(e.$('world-list').children[0],row);assert.match(row.children[0].textContent,/更新名称/);assert.equal(row.children.at(-1).textContent,'当前存档');assert.match(e.text(),/新增世界/);assert.doesNotMatch(e.text(),/原世界/);assert.equal(e.$('world-create').disabled,true);
  assert.equal(e.$('world-template').children[1],option);assert.equal(option.textContent,'修改后的模板');assert.equal(e.$('world-template').children.length,2);
 });
 await test('a GET issued before a world mutation cannot overwrite the authoritative result',async()=>{
  const e=environment();await e.login();const pending=deferred(),old=structuredClone(e.data);let waiting=true;
  e.route=(url,body)=>{if(body){e.data.current_id='2';return{message:'切换成功'};}if(waiting){waiting=false;return pending.promise;}return structuredClone(e.data);};
  const background=e.panel.refresh();await e.switch();assert.equal(e.$('world-list').children[1].children.at(-1).textContent,'当前存档');pending.resolve(old);await background;
  assert.equal(e.$('world-list').children[1].children.at(-1).textContent,'当前存档');
 });
 await test('name bounds invalid templates and control characters reject before POST',async()=>{for(const name of ['x'.repeat(81),'test\nname']){const e=environment();await e.login();e.$('world-name').value=name;await e.submit();assert.equal(e.calls.length,1);assert.equal(e.$('notice-banner').hidden,false);}const e=environment();e.data.templates=[{id:'safe',name:'map'}];await e.login();e.$('world-template').value='../escape';await e.submit();assert.equal(e.calls.length,1);});
 await test('mutation busy state blocks duplicate creation switching refresh and reopening',async()=>{const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);const task=e.submit();assert.equal(e.panel.isBusy(),true);assert.equal(e.$('world-create').textContent,'正在创建…');await e.submit();await e.switch();await e.panel.refresh();e.panel.open('first');assert.equal(e.calls.length,2);pending.resolve({message:'done'});await task;assert.equal(e.panel.isBusy(),false);assert.equal(e.changes,2);assert.equal(e.$('world-create').textContent,'新建并切换');});
 await test('concurrent start shutdown or delete blocks creation even through direct form handlers',async()=>{const e=environment();await e.login();e.blocked=true;e.panel.updateControls();await e.submit();await e.switch();assert.equal(e.calls.length,1);assert.equal(e.$('world-create').disabled,true);});
 await test('backend 409 preserves cards and form then refreshes permission without replaying mutation',async()=>{const e=environment();await e.login();e.$('world-name').value='保留名称';e.route=(url,body)=>{if(body){e.data.can_manage=false;const error=new Error('服务器正在使用');error.status=409;throw error;}return structuredClone(e.data);};await e.submit();assert.equal(e.$('world-list').children.length,2);assert.equal(e.$('world-name').value,'保留名称');assert.equal(e.$('notice-text').textContent,'服务器正在使用');assert.equal(e.$('world-create').disabled,true);assert.equal(e.calls.filter(call=>call.body).length,1);});
 await test('timeout explains unknown result and never retries POST automatically',async()=>{const e=environment();await e.login();e.route=(url,body)=>{if(body){const error=new Error('timeout');error.timeout=true;throw error;}return structuredClone(e.data);};await e.submit();assert.match(e.$('notice-text').textContent,/结果暂时未知/);assert.equal(e.calls.filter(call=>call.body).length,1);});
 await test('closing clears world content and ignores late GET responses',async()=>{const e=environment(),pending=deferred();e.route=()=>pending.promise;e.panel.setAuthenticated(true,'player');e.panel.setServers(e.servers);e.panel.open('first');e.panel.close();pending.resolve(structuredClone(e.data));await settle();assert.equal(e.$('world-list').children.length,0);assert.equal(e.$('world-name').value,'');assert.equal(e.$('world-dialog').open,false);});
 await test('a response for a previously opened server cannot replace a different server dialog',async()=>{const e=environment(),pending=deferred();e.panel.setAuthenticated(true,'player');e.panel.setServers([...e.servers,{...e.servers[0],id:'second',name:'Second'}]);e.route=url=>url.includes('/first/')?pending.promise:structuredClone({...e.data,worlds:[world(1,'SECOND_WORLD')]});e.panel.open('first');e.panel.open('second');await settle();pending.resolve(structuredClone(e.data));await settle();assert.match(e.text(),/SECOND_WORLD/);assert.doesNotMatch(e.text(),/原世界/);});
 await test('logout and identity change clear dialog and suppress late mutation notices',async()=>{const e=environment();await e.login();const pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);const task=e.submit();e.panel.setAuthenticated(false,null);e.panel.setAuthenticated(true,'new-user');pending.resolve({message:'OLD_WORLD_RESULT'});await task;assert.equal(e.$('world-dialog').open,false);assert.equal(e.$('world-list').children.length,0);assert.notEqual(e.$('notice-text').textContent,'OLD_WORLD_RESULT');});
 await test('401 clears the dialog and calls the shared session-expiry handler',async()=>{const e=environment();await e.login();e.route=()=>{const error=new Error('请重新登录');error.status=401;throw error;};await e.submit();assert.equal(e.unauthorized,1);assert.equal(e.$('world-dialog').open,false);assert.equal(e.$('world-list').children.length,0);});
 await test('malformed world response stays disabled and cannot submit guessed IDs',async()=>{const e=environment();e.data.worlds[1].id='../world';await e.login();assert.equal(e.$('world-create').disabled,true);await e.submit();assert.equal(e.calls.length,1);assert.match(e.$('notice-text').textContent,/列表暂不可用/);});
 await test('server removal closes its world dialog and clears data',async()=>{const e=environment();await e.login();e.panel.setServers([]);assert.equal(e.$('world-dialog').open,false);assert.equal(e.$('world-list').children.length,0);});
 await test('independent dialog scripts load before app with bounded accessible form',async()=>{assert(html.indexOf('/worlds.js')<html.indexOf('/app.js'));assert.match(html,/id="world-dialog" aria-labelledby="world-title"/);assert.match(html,/id="world-name" maxlength="80"/);assert.match(fs.readFileSync(path.join(__dirname,'..','..','panel','worlds.css'),'utf8'),/max-height:calc\(100dvh - 32px\)/);});
 console.log(`${passed} world UI behavior tests passed; fixture data only, no real world changes`);
})().catch(error=>{console.error(error);process.exitCode=1;});

'use strict';
const assert=require('node:assert/strict');
const {environment,settle,deferred}=require('./test-world-ui.cjs');
const row=(e,index=1)=>e.$('world-list').children[index];
const tools=(e,index=1)=>row(e,index).children[5].children;
const input=(e,index=1)=>row(e,index).children[4].children[0];
const clickRename=(e,index=1)=>tools(e,index)[0].onclick();
const save=(e,index=1)=>tools(e,index)[2].onclick();
const remove=(e,index=1)=>tools(e,index)[1].onclick();
const posts=e=>e.calls.filter(call=>call.body);
async function ready(admin=false){
 const e=environment();Object.assign(e.data,{can_rename:true,can_delete:admin});
 for(const world of e.data.worlds)world.available=true;
 e.panel.setAuthenticated(true,'player',admin?'admin':'user');e.panel.setServers(e.servers);await e.open();
 return e;
}
(async()=>{
 let passed=0;const test=async(name,run)=>{await run();passed++;console.log('PASS: '+name);};
 await test('ordinary players can edit names while every delete control stays hidden and guarded',async()=>{
  const e=await ready();assert.equal(tools(e)[0].disabled,false);assert.equal(tools(e)[1].hidden,true);
  await remove(e);assert.equal(posts(e).length,0);clickRename(e);assert.equal(row(e).children[0].hidden,true);
  assert.equal(row(e).children[4].hidden,false);assert.equal(input(e).maxLength,80);
 });
 await test('online name editing is enabled independently of stopped-only world management',async()=>{
  const e=environment();Object.assign(e.data,{can_rename:true,can_manage:false,can_delete:false});
  e.servers[0]={...e.servers[0],state:'running',can_start:false,can_stop:true};await e.login();
  assert.equal(e.$('world-create').disabled,true);assert.equal(tools(e)[0].disabled,false);
  clickRename(e);input(e).value=' 在线新名字 ';await save(e);
  assert.deepEqual(JSON.parse(JSON.stringify(posts(e)[0].body)),{world_id:'2',name:'在线新名字'});
  assert.equal(posts(e)[0].url,'/api/servers/first/worlds/rename');assert.equal(posts(e)[0].timeout,120000);
 });
 await test('rename updates the displayed name while keeping the same stable world ID',async()=>{
  const e=await ready();e.route=(url,body)=>{if(body){e.data.worlds[1].name=body.name;return{message:'名称已更新'};}return structuredClone(e.data);};
  clickRename(e);input(e).value='<img onerror=never>';await save(e);
  assert.equal(posts(e).length,1);assert.match(e.text(),/存档 #2 · <img onerror=never>/);
  assert.equal(e.data.worlds[1].id,'2');assert.equal(e.$('notice-text').textContent,'名称已更新');e.expire();assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('empty oversized or control-containing names never reach the API',async()=>{
  for(const name of ['   ','x'.repeat(81),'bad\nname']){const e=await ready();clickRename(e);input(e).value=name;await save(e);assert.equal(posts(e).length,0);assert.match(e.$('notice-text').textContent,/1–80/);}
 });
 await test('same-name save and cancellation clear editing without requests',async()=>{
  const e=await ready();clickRename(e);await save(e);assert.equal(posts(e).length,0);assert.equal(row(e).children[0].hidden,false);
  clickRename(e);input(e).value='unsaved';tools(e)[3].onclick();assert.equal(row(e).children[0].hidden,false);assert.equal(posts(e).length,0);
 });
 await test('Enter saves once and Escape cancels editing without closing the modal',async()=>{
  const e=await ready();clickRename(e);input(e).value='Enter rename';let prevented=0;
  input(e).onkeydown({key:'Enter',preventDefault(){prevented++;}});await settle();assert.equal(posts(e).length,1);assert.equal(prevented,1);
  clickRename(e);input(e).onkeydown({key:'Escape',preventDefault(){},stopPropagation(){}});
  assert.equal(row(e).children[0].hidden,false);assert.equal(e.$('world-dialog').open,true);
 });
 await test('rename and delete share busy state and block duplicate or other mutations',async()=>{
  const e=await ready(true),pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);
  clickRename(e);input(e).value='pending';const task=save(e);assert.equal(e.panel.isBusy(),true);assert.equal(tools(e)[2].textContent,'保存中…');
  await save(e);await remove(e);await e.submit();assert.equal(posts(e).length,1);
  pending.resolve({message:'done'});await task;assert.equal(e.panel.isBusy(),false);
 });
 await test('administrators can delete only non-current available stopped worlds',async()=>{
  const e=await ready(true);assert.equal(tools(e,0)[1].hidden,false);assert.equal(tools(e,0)[1].disabled,true);assert.match(tools(e,0)[4].textContent,/先切换/);
  await remove(e,0);assert.equal(posts(e).length,0);assert.equal(tools(e)[1].disabled,false);
  e.panel.setServers([{...e.servers[0],state:'running',can_start:false,can_stop:true}]);await remove(e);assert.equal(posts(e).length,0);assert.equal(tools(e)[1].disabled,true);
  e.panel.setServers(e.servers);e.data.worlds[1].available=false;await e.panel.refresh();await remove(e);assert.equal(posts(e).length,0);
 });
 await test('cancelled delete does not POST and confirmation names the world and backup location',async()=>{
  const e=await ready(true);e.answer=false;await remove(e);assert.equal(posts(e).length,0);
  assert.match(e.confirmations[0],/存档 #2/);assert.match(e.confirmations[0],/新世界/);assert.match(e.confirmations[0],/D:\\MinecraftServer_Backup\\worlds/);
 });
 await test('confirmed delete sends only the stable world ID and refreshes the remaining list',async()=>{
  const e=await ready(true);e.route=(url,body)=>{if(body){e.data.worlds=e.data.worlds.filter(world=>world.id!==body.world_id);return{message:'存档已删除并保留备份。'};}return structuredClone(e.data);};
  await remove(e);assert.equal(posts(e).length,1);assert.equal(posts(e)[0].url,'/api/servers/first/worlds/delete');
  assert.deepEqual(JSON.parse(JSON.stringify(posts(e)[0].body)),{world_id:'2'});assert.equal(row(e,0).children[0].textContent,'存档 #1 · 原世界');assert.equal(e.$('world-list').children.length,1);
  assert.equal(e.$('notice-text').textContent,'存档已删除并保留备份。');e.expire();assert.equal(e.$('notice-banner').hidden,true);
 });
 await test('delete requires the fresh API permission in addition to the browser role',async()=>{
  const e=await ready(true);e.data.can_delete=false;await e.panel.refresh();await remove(e);assert.equal(posts(e).length,0);assert.equal(tools(e)[1].disabled,true);
 });
 await test('demotion closes the editor immediately and stale delete handlers remain denied',async()=>{
  const e=await ready(true);const oldDelete=tools(e)[1].onclick;clickRename(e);input(e).value='private draft';
  e.panel.setAuthenticated(true,'player','user');assert.equal(e.$('world-dialog').open,false);assert.equal(e.$('world-list').children.length,0);
  await oldDelete();assert.equal(posts(e).length,0);await e.open();assert.equal(tools(e)[1].hidden,true);
 });
 await test('late rename and delete results after demotion or logout do not restore content or banners',async()=>{
  for(const kind of ['rename','delete']){const e=await ready(true),pending=deferred();e.route=(url,body)=>body?pending.promise:structuredClone(e.data);
   let task;if(kind==='rename'){clickRename(e);input(e).value='late';task=save(e);}else task=remove(e);
   e.panel.setAuthenticated(false,null);pending.resolve({message:'LATE_PRIVATE_RESULT'});await task;
   assert.equal(e.$('world-list').children.length,0);assert.notEqual(e.$('notice-text').textContent,'LATE_PRIVATE_RESULT');assert.equal(e.panel.isBusy(),false);
  }
 });
 await test('rename failure keeps the original name and editable draft without replaying POST',async()=>{
  const e=await ready();e.route=(url,body)=>{if(body){const error=new Error('名称保存失败');error.status=503;throw error;}return structuredClone(e.data);};
  clickRename(e);input(e).value='保留草稿';await save(e);assert.equal(posts(e).length,1);
  assert.equal(input(e).value,'保留草稿');assert.equal(row(e).children[4].hidden,false);assert.match(row(e).children[0].textContent,/新世界/);assert.equal(e.$('notice-text').textContent,'名称保存失败');
 });
 await test('five polls keep a rename draft focused and selected even when another world changes',async()=>{
  const e=await ready(true);clickRename(e);const field=input(e),card=row(e),list=e.$('world-list');field.value='尚未提交的新名称';field.oninput();field.setSelectionRange(1,4,'forward');field.focus();list.scrollTop=203;
  for(let index=0;index<5;index++){e.data.worlds[0].participants=[{name:'Player'+index}];await e.panel.refresh();assert.equal(row(e),card);assert.equal(input(e),field);assert.equal(field.disabled,false);}
  assert.equal(field.value,'尚未提交的新名称');assert.equal(e.document.activeElement,field);assert.deepEqual([field.selectionStart,field.selectionEnd,field.selectionDirection],[1,4,'forward']);assert.equal(list.scrollTop,203);
  e.data.can_rename=false;await e.panel.refresh();assert.equal(tools(e)[2].disabled,true);assert.equal(field.value,'尚未提交的新名称');await save(e);assert.equal(posts(e).length,0);
 });
 await test('removing the edited world ends its editor without restoring deleted rows',async()=>{
  const e=await ready(true);clickRename(e);input(e).value='draft';input(e).focus();e.data.worlds=e.data.worlds.slice(0,1);await e.panel.refresh();
  assert.equal(e.$('world-list').children.length,1);assert.equal(e.document.activeElement,null);assert.equal(e.$('world-create').disabled,false);
 });
 await test('delete failure keeps the world and restores buttons after refreshing permissions',async()=>{
  const e=await ready(true);e.route=(url,body)=>{if(body){const error=new Error('备份暂不可用');error.status=503;throw error;}return structuredClone(e.data);};
  await remove(e);assert.equal(e.$('world-list').children.length,2);assert.equal(posts(e).length,1);assert.equal(tools(e)[1].textContent,'删除');assert.equal(e.$('notice-text').textContent,'备份暂不可用');
 });
 await test('unknown status blocks deletion while metadata rename remains available',async()=>{
  const e=await ready(true);e.panel.setStatusUnavailable();assert.equal(tools(e)[1].disabled,true);assert.equal(tools(e)[0].disabled,false);await remove(e);assert.equal(posts(e).length,0);
 });
 await test('pending recovery and another foreground operation prevent name editing and deletion',async()=>{
  const e=await ready(true);e.blocked=true;e.panel.updateControls();clickRename(e);await remove(e);assert.equal(row(e).children[4].hidden,true);assert.equal(posts(e).length,0);
  e.blocked=false;e.data.pending_recovery=true;await e.panel.refresh();assert.equal(tools(e)[0].disabled,true);assert.equal(tools(e)[1].disabled,true);
 });
 console.log(`${passed} world action UI behavior tests passed; no real worlds or server commands`);
})().catch(error=>{console.error(error);process.exitCode=1;});

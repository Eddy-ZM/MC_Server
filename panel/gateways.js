'use strict';
(function () {
  const $ = id => document.getElementById(id), dialog = $('gateway-dialog');
  if (!dialog) return;
  const idPattern = /^[a-z0-9-]{1,40}$/;
  const labels = {unprepared:'尚未准备',checking:'正在检查适配',preparing:'正在准备组件和存档副本',
    prepared:'组件已准备',enabled:'入口已启用，等待启动',starting:'存档入口正在启动',running:'入口运行中',stopping:'正在保存并关闭入口',
    blocked:'暂时无法启用此入口',failed:'入口准备未完成'};
  const names = {check:'检查适配',prepare:'准备组件和副本',enable:'启用入口',disable:'停用入口',remove:'备份并移除入口'};
  const actions = Object.keys(names);
  let authenticated=false, identity=null, role=null, selected=null, generation=0, loadVersion=0;
  let snapshot=null, loading=false, reading=false, rendered=false, readPending=false, mutation=false, action='', timer=null, statusKnown=false;
  const sectionKeys=new Map();
  const shownRuntimeFailures=new Set();
  let lastRuntimeFailure=null;
  let currentTask=null;
  let servers=new Map();
  let hooks={request:null,onBusyChange(){},onUnauthorized(){},refreshStatus(){},isBlocked(){return false;}};

  function set(id,property,value){const node=$(id);if(node[property]!==value)node[property]=value;}
  function indeterminate(){const node=$('gateway-progress');if(node.hasAttribute('value'))node.removeAttribute('value');}

  function publicText(value,fallback='',maximum=700) {
    if (typeof value!=='string') return fallback;
    const text=value.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g,'').slice(0,maximum);
    if (/(?:[a-zA-Z]:[\\/]|\\\\|(?:secret|password|api[_-]?key|token)\s*[:=])/i.test(text)) return fallback;
    return text;
  }
  function say(text,kind='error',key) {
    if (text) window.PanelNotice.show(publicText(text,'入口操作暂时无法完成。'),{kind,key});
  }
  function withAdminContact(text) {
    if(text.includes('请联系管理员'))return text;
    return text+(/[。！？.!?]$/.test(text)?'':'。')+'请联系管理员。';
  }
  function runtimeFailure(value) {
    if(!value || typeof value!=='object' || !/^[a-f0-9]{32}$/.test(value.id||'') ||
       !['lobby','proxy','backend'].includes(value.kind))return null;
    return {id:value.id,kind:value.kind,message:publicText(value.message,'').trim() ||
      (value.kind==='lobby'?'大厅启动失败，请查看服务器日志。':'存档入口启动失败，请查看服务器日志。')};
  }
  function observeRuntimeFailure(data) {
    const failure=runtimeFailure(data.failure),key=failure?'gateway-failure:'+selected+':'+failure.id:null;
    if(!rendered){if(key)shownRuntimeFailures.add(key);}
    else if(failure && failure.id!==lastRuntimeFailure && !shownRuntimeFailures.has(key)){
      shownRuntimeFailures.add(key);
      window.PanelNotice.show(withAdminContact(publicText(servers.get(selected)?.name,'服务器',160)+'：'+failure.message),
        {kind:'error',key,title:failure.kind==='lobby'?'大厅启动失败':'服务器启动失败'});
    }
    lastRuntimeFailure=failure?failure.id:null;
    return failure;
  }
  function progressLabel(progress, fallback) {
    if(!progress)return fallback;
    const stages={checking:'适配检查',scanning:'统计待处理文件',downloading:'下载组件',
      component_validation:'校验组件',components:'组件下载与校验',copying:'创建组件和存档副本',
      installing:'安装组件',configuring:'配置实例',validating:'校验副本',publishing:'发布副本',
      complete:'准备完成',finalizing:'完成登记'};
    const parts=[];
    if(Object.hasOwn(stages,progress.stage))parts.push(stages[progress.stage]);
    const percent=Number.isFinite(progress.percent)?Math.min(100,Math.max(0,progress.percent)):null;
    if(percent!==null)parts.push(String(Math.round(percent*100)/100)+'%（当前步骤）');
    if(Number.isSafeInteger(progress.completed) && Number.isSafeInteger(progress.total) &&
       progress.total>0 && progress.completed>=0 && progress.completed<=progress.total){
      const units={bytes:'字节',items:'项',files:'个文件'};
      if(Object.hasOwn(units,progress.unit))parts.push(progress.completed+' / '+progress.total+' '+units[progress.unit]);
    }
    const message=publicText(progress.message,'').trim();
    if(message)parts.push(message);
    return parts.length?parts.join(' · '):fallback;
  }
  function pending() { return Boolean(snapshot && ['checking','preparing'].includes(snapshot.status)); }
  function busy() { return mutation || Boolean(dialog.open && (pending() || currentTask)); }
  function active(version,id) { return authenticated && dialog.open && generation===version && selected===id; }
  function admin() { return authenticated && role==='admin' && snapshot && snapshot.is_admin===true; }
  function stopped() {
    const server=servers.get(selected), plan=server && server.shutdown;
    return Boolean(statusKnown && server && server.can_start && !server.can_stop &&
      ['stopped','ended'].includes(server.state) && !(plan && ['scheduled','stopping'].includes(plan.status)));
  }
  function allowed(name) {
    if (!actions.includes(name) || !admin() || !statusKnown || loading || mutation || pending() || currentTask || hooks.isBlocked()) return false;
    if (snapshot.refreshing===true && Number.isFinite(snapshot.snapshot_age_seconds) && snapshot.snapshot_age_seconds>=5) return false;
    if (name==='check') return true;
    return Boolean(stopped() && snapshot['can_'+name]===true);
  }
  function updateProgress() {
    const working=snapshot && ['checking','preparing','stopping'].includes(snapshot.status);
    const show=Boolean(authenticated && dialog.open && selected && (working || mutation || currentTask));
    set('gateway-progress-section','hidden',!show);
    if(!show){set('gateway-progress-label','textContent','');indeterminate();return;}
    const progress=working && snapshot.progress && typeof snapshot.progress==='object'?snapshot.progress:null;
    const submitting={check:'正在提交适配检查，请稍候…',prepare:'正在提交准备任务，请稍候…',
      enable:'正在启用入口，请稍候…',disable:'正在停用入口，请稍候…',remove:'正在备份并移除入口，请稍候…'};
    const waiting=currentTask && (currentTask.name==='check'?'适配检查已提交，正在等待检查结果…':'准备任务已提交，正在等待组件和副本准备结果…');
    const fallback=working?(snapshot.status==='checking'?'正在检查适配，请稍候…':snapshot.status==='stopping'?'正在保存并关闭入口，请稍候…':'正在准备组件和存档副本，请稍候…')
      :mutation?(submitting[action]||'正在处理入口操作，请稍候…'):waiting;
    set('gateway-progress-label','textContent',progressLabel(progress,fallback));
    const percent=progress && Number.isFinite(progress.percent)?Math.min(100,Math.max(0,progress.percent)):null;
    if(percent===null)indeterminate();else if(!$('gateway-progress').hasAttribute('value') || $('gateway-progress').value!==percent)$('gateway-progress').value=percent;
  }
  function updateControls() {
    set('gateway-refresh','disabled',loading || mutation);
    set('gateway-admin-actions','hidden',!admin());
    for (const name of actions) {
      set('gateway-'+name,'hidden',!admin());set('gateway-'+name,'disabled',!allowed(name));
      set('gateway-'+name,'textContent',(mutation && action===name) || (currentTask && currentTask.name===name)
        ? name==='check'?'正在检查适配…':name==='remove'?'正在备份…':mutation?'正在提交…':'正在准备…' : names[name]);
    }
    set('gateway-loading','hidden',!loading);
    updateProgress();
  }
  function clearTimer() { if (timer!==null) { window.clearTimeout(timer);timer=null; } }
  function clear() {
    const wasBusy=busy();clearTimer();generation++;loadVersion++;selected=null;snapshot=null;loading=false;reading=false;rendered=false;readPending=false;currentTask=null;sectionKeys.clear();lastRuntimeFailure=null;
    $('gateway-title').textContent='存档入口';$('gateway-status').textContent='';$('gateway-reason').textContent='';
    $('gateway-status').dataset.state='';$('gateway-reason').dataset.state='';
    $('gateway-address').textContent='';$('gateway-address-section').hidden=true;
    $('gateway-plan').replaceChildren();$('gateway-warnings').replaceChildren();$('gateway-world-list').replaceChildren();
    $('gateway-progress-section').hidden=true;$('gateway-progress-label').textContent='';$('gateway-progress').value=0;
    $('gateway-validation').hidden=true;$('gateway-worlds-empty').hidden=true;
    updateControls();if(wasBusy!==busy())hooks.onBusyChange();
  }
  function close() { if(dialog.open)dialog.close();clear(); }
  function schedule(milliseconds=3000) {
    clearTimer();if(!authenticated || !dialog.open || !selected)return;
    const version=generation,id=selected;
    timer=window.setTimeout(()=>{timer=null;if(active(version,id))void refresh();},milliseconds);
  }
  function observeCurrentTask(data) {
    if(!currentTask || !currentTask.accepted)return;
    if(['checking','preparing'].includes(data.status))return;
    const name=currentTask.name;
    if(['failed','blocked'].includes(data.status)){
      currentTask=null;
      const reason=publicText(data.reason,'').trim() || '请查看服务器日志。';
      say(withAdminContact(/^(?:准备失败|适配检查失败|适配检查未通过)[:：]/.test(reason)
        ? reason : (name==='check'?'适配检查未通过：':'准备失败：')+reason));
    }else if(name==='check'){
      currentTask=null;
      if(data.can_prepare===true || ['prepared','enabled','running'].includes(data.status)){
        say(publicText(data.reason,'') || (data.can_prepare===true?'适配检查完成，可以准备组件和存档副本。':'适配检查完成，已准备的入口副本已保留。'),'success');
      }else say(withAdminContact('适配检查完成，暂时无法准备入口。'+publicText(data.reason,'')));
    }else if(['prepared','enabled','running'].includes(data.status)){
      currentTask=null;
      say(data.runtime_verified===true?'组件和存档副本已准备。':'组件和存档副本已准备；还需实际客户端登录及选档验收。','success');
    }
  }
  function renderSection(id,items,create) {
    const key=JSON.stringify(items);
    if(sectionKeys.get(id)===key)return;
    $(id).replaceChildren(...items.map(create));sectionKeys.set(id,key);
  }
  function render(data) {
    if (!data || data.id!==selected || !Object.hasOwn(labels,data.status) || typeof data.enabled!=='boolean')
      throw new Error('入口状态暂不可用，请刷新后重试。');
    const wasBusy=busy();snapshot=data;
    const failure=observeRuntimeFailure(data);
    set('gateway-status','textContent',failure && data.status==='failed'?(failure.kind==='lobby'?'大厅启动未完成':'入口启动未完成'):labels[data.status]);
    const status=$('gateway-status'),reason=$('gateway-reason');
    if(status.dataset.state!==data.status)status.dataset.state=data.status;
    if(reason.dataset.state!==data.status)reason.dataset.state=data.status;
    set('gateway-reason','textContent',publicText(data.reason,'入口状态需由主机管理员检查。'));
    const address=typeof data.public_address==='string'?data.public_address:'';
    const addressMatch=/^(?:[A-Za-z0-9][A-Za-z0-9.-]{0,250}|\[[0-9a-fA-F:]+\]):([0-9]{1,5})$/.exec(address);
    const validAddress=addressMatch && Number(addressMatch[1])>=1 && Number(addressMatch[1])<=65535;
    set('gateway-address-section','hidden',!validAddress);set('gateway-address','textContent',validAddress?address:'');
    const plan=data.plan && typeof data.plan==='object'?data.plan:{};
    const forwarding={modern:'现代身份转发',legacy:'本机兼容身份转发',bungeeguard:'带密钥身份转发'};
    const facts=[['Minecraft',plan.minecraft],['加载器',plan.loader],['正版身份',plan.forwarding_mode?(forwarding[plan.forwarding_mode]||'等待适配验证'):null]];
    const details=[];
    for(const [title,value] of facts){const text=publicText(value,'',100);if(text)details.push(title+'：'+text);}
    for(const component of (Array.isArray(plan.components)?plan.components:[]).slice(0,30)) {
      if(!component || typeof component!=='object')continue;
      const text=publicText(component.name,'',100),version=publicText(component.version,'',80);
      if(text)details.push(text+(version?' · '+version:''));
    }
    renderSection('gateway-plan',details,text=>{const item=document.createElement('li');item.textContent=text;return item;});
    const warningTexts=[];
    for(const warning of (Array.isArray(plan.warnings)?plan.warnings:[]).slice(0,20)) {
      const text=publicText(warning,'此组件需进一步兼容性检查。',350);if(text)warningTexts.push(text);
    }
    renderSection('gateway-warnings',warningTexts,text=>{const item=document.createElement('li');item.textContent=text;return item;});
    const verified=data.runtime_verified===true;
    set('gateway-validation','hidden',!['prepared','enabled','running'].includes(data.status) || verified);
    const worlds=Array.isArray(data.worlds)?data.worlds:[];
    set('gateway-worlds-empty','hidden',worlds.length>0);
    const states={stopped:'未启动',starting:'正在启动',running:'运行中',stopping:'正在保存',failed:'启动未完成',unprepared:'等待准备'};
    const worldRows=[];
    for(const world of worlds.slice(0,256)) {
      if(!world || !Number.isInteger(world.number) || world.number<1 || String(world.id)!==String(world.number))continue;
      const count=Number.isInteger(world.players)&&world.players>=0?world.players:Array.isArray(world.players)?world.players.length:null;
      worldRows.push(['存档 #'+world.number+' · '+String(world.name||'未命名存档').slice(0,160),
        (states[world.state]||'状态待确认')+(count===null?'':' · '+count+' 人')]);
    }
    renderSection('gateway-world-list',worldRows,([name,status])=>{
      const row=document.createElement('div'),title=document.createElement('strong'),state=document.createElement('span');
      row.className='gateway-world-row';title.textContent=name;state.textContent=status;row.append(title,state);return row;
    });
    rendered=true;
    if(data.refreshing!==true)observeCurrentTask(data);
    updateControls();if(wasBusy!==busy())hooks.onBusyChange();
  }
  async function refresh() {
    if(!authenticated || !dialog.open || !selected || reading || mutation || !hooks.request)return;
    clearTimer();const version=generation,id=selected,requestVersion=++loadVersion;
    reading=true;loading=!rendered;updateControls();
    try {
      const data=await hooks.request('/api/servers/'+id+'/gateway');
      if(!active(version,id) || requestVersion!==loadVersion)return;
      readPending=data && data.pending===true;
      if(readPending)return;
      render(data);if(window.PanelNotice.forget)window.PanelNotice.forget('gateway-read:'+id);
    }catch(error){
      if(!active(version,id) || requestVersion!==loadVersion)return;
      readPending=false;
      const wasBusy=busy();snapshot=null;updateControls();if(wasBusy!==busy())hooks.onBusyChange();
      if(error.status===401){hooks.onUnauthorized();close();}else say(error.message||'入口状态读取失败，将继续检查。','error','gateway-read:'+id);
    }finally{
      if(active(version,id) && requestVersion===loadVersion){reading=false;loading=readPending && !rendered;updateControls();schedule(readPending?1000:3000);}
    }
  }
  function confirmation(name) {
    if(name==='prepare')return '准备此整合包的存档入口吗？\n\n会建立独立服务端和存档副本；入口游戏进度保存在副本中，原服和原存档保留。准备期间请保持原服关闭。';
    if(name==='enable')return '启用此整合包的固定端口入口吗？\n\n原服需完全关闭。此后“启动服务器”将启动入口，玩家正版登录后选择存档副本。';
    if(name==='disable')return '停用存档入口吗？\n\n所有入口进程需完全关闭。独立副本保留，“启动服务器”恢复启动原服。';
    if(name==='remove')return '备份并移除存档入口吗？\n\n入口副本及游戏进度会先保留完整备份；原服务端和原存档保留。';
    return '';
  }
  async function perform(name) {
    if(!allowed(name))return;
    const prompt=confirmation(name);if(prompt && !window.confirm(prompt))return;
    // A user action supersedes any silent read already in flight.
    loadVersion++;reading=false;loading=false;
    const version=generation,id=selected;mutation=true;action=name;
    if(name==='check' || name==='prepare'){
      currentTask={name,accepted:false};
      say(name==='check'?'正在检查适配，请稍候…':'正在提交准备任务，请稍候…','info');
    }
    clearTimer();hooks.onBusyChange();updateControls();
    try {
      const result=await hooks.request('/api/servers/'+id+'/gateway/'+name,{},120000);
      if(!active(version,id))return;
      if(currentTask){
        currentTask.accepted=true;
        if(name==='prepare')say('准备任务已提交，正在准备组件和存档副本…','info');
      }else say(result.message||'入口操作已提交。','success');
    }catch(error){
      if(!active(version,id))return;
      currentTask=null;
      if(error.status===401){hooks.onUnauthorized();close();}
      else say(error.timeout?'请求超时，结果暂时未知。请刷新入口状态核实，请勿重复提交。':withAdminContact(publicText(error.message,'入口操作未完成。')));
    }finally{
      mutation=false;action='';hooks.onBusyChange();
      if(active(version,id)){updateControls();await refresh();void hooks.refreshStatus();}
    }
  }
  function open(id) {
    if(!authenticated || !idPattern.test(id||'') || !servers.has(id) || busy() || hooks.isBlocked())return;
    clear();selected=id;$('gateway-title').textContent=String(servers.get(id).name||'服务器').slice(0,160)+' · 存档入口';
    dialog.showModal();void refresh();
  }
  $('gateway-close').onclick=close;$('gateway-refresh').onclick=()=>void refresh();
  for(const name of actions)$('gateway-'+name).onclick=()=>perform(name);
  dialog.onclose=clear;dialog.oncancel=clear;
  window.GatewayPanel=Object.freeze({configure(options){hooks={...hooks,...options};},open,close,refresh,isBusy:busy,updateControls,
    setAuthenticated(active,userId,userRole='user'){
      const nextRole=active&&userRole==='admin'?'admin':active?'user':null;
      if(authenticated!==Boolean(active)||identity!==userId||role!==nextRole){close();shownRuntimeFailures.clear();}
      authenticated=Boolean(active);identity=active?userId:null;role=nextRole;updateControls();
    },
    setServers(list){servers=new Map((Array.isArray(list)?list:[]).map(server=>[server.id,server]));statusKnown=true;if(selected&&!servers.has(selected))close();updateControls();},
    setStatusUnavailable(){statusKnown=false;updateControls();}
  });
  clear();
})();

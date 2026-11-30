'use strict';
(function () {
  const $=id=>document.getElementById(id),dialog=$('admin-dialog'),button=$('admin-open');
  if(!dialog || !button)return;
  let authenticated=false,identity=null,role=null,generation=0,readVersion=0,reading=false,rendered=false,loading=false,mutation=false,timer=null,snapshot=null,importPolicy=null,changing='';
  let hooks={request:null,onUnauthorized(){},refreshSession(){}};
  const authorized=()=>authenticated && role==='admin';
  const active=version=>authorized() && dialog.open && generation===version;
  function set(id,property,value){const node=$(id);if(node[property]!==value)node[property]=value;}
  function data(id,name,value){const node=$(id);if(node.dataset[name]!==value)node.dataset[name]=value;}
  function text(value,fallback='后台操作暂时无法完成。') {
    if(typeof value!=='string')return fallback;
    const clean=value.replace(/[\x00-\x1f\x7f]/g,'').trim().slice(0,500);
    return clean && !/(?:[a-zA-Z]:[\\/]|\\\\|(?:secret|password|api[_-]?key|token)\s*[:=])/i.test(clean)?clean:fallback;
  }
  function notice(value,kind='error',key){window.PanelNotice.show(text(value),{kind,key});}
  function clearTimer(){if(timer!==null){window.clearTimeout(timer);timer=null;}}
  function controls(){
    set('admin-open','hidden',!authorized());set('admin-open','disabled',mutation);
    set('admin-refresh','disabled',loading || mutation);
    set('admin-loading','hidden',!loading);
    set('admin-maintenance-toggle','disabled',!authorized() || loading || mutation || !snapshot || snapshot.is_admin!==true);
    set('admin-maintenance-toggle','textContent',mutation && changing==='maintenance'?'正在保存…':snapshot && snapshot.enabled?'关闭维护模式':'开启维护模式');
    data('admin-maintenance-toggle','enabled',String(Boolean(snapshot && snapshot.enabled)));
    set('admin-import-toggle','disabled',!authorized() || loading || mutation || !importPolicy || importPolicy.is_admin!==true);
    set('admin-import-toggle','textContent',mutation && changing==='import-policy'?'正在保存…':importPolicy && importPolicy.enabled?'关闭玩家导入':'开启玩家导入');
    data('admin-import-toggle','enabled',String(Boolean(importPolicy && importPolicy.enabled)));
  }
  function clear(){
    clearTimer();generation++;readVersion++;reading=false;rendered=false;loading=false;snapshot=null;importPolicy=null;
    $('admin-maintenance-status').textContent='尚未读取维护状态';$('admin-maintenance-status').dataset.enabled='';
    $('admin-import-status').textContent='尚未读取玩家导入状态';$('admin-import-status').dataset.enabled='';
    controls();
  }
  function close(){if(dialog.open)dialog.close();clear();}
  function schedule(){
    clearTimer();if(!authorized() || !dialog.open)return;
    const version=generation;timer=window.setTimeout(()=>{timer=null;if(active(version))void refresh();},3000);
  }
  function render(data,resource='maintenance'){
    if(!data || typeof data.enabled!=='boolean' || data.is_admin!==true)throw new Error((resource==='maintenance'?'维护':'玩家导入')+'状态无法核实，请刷新状态或重新登录。');
    if(resource==='maintenance'){
      snapshot={enabled:data.enabled,is_admin:true};
      set('admin-maintenance-status','textContent','当前状态：维护模式已'+(data.enabled?'开启':'关闭'));
      const node=$('admin-maintenance-status');if(node.dataset.enabled!==String(data.enabled))node.dataset.enabled=String(data.enabled);
    }else{
      importPolicy={enabled:data.enabled,is_admin:true};
      set('admin-import-status','textContent','当前状态：玩家导入已'+(data.enabled?'开启':'关闭'));
      const node=$('admin-import-status');if(node.dataset.enabled!==String(data.enabled))node.dataset.enabled=String(data.enabled);
    }
    controls();
  }
  async function failure(error,version,key,resource='maintenance'){
    if(!active(version))return;
    if(resource==='maintenance')snapshot=null;else importPolicy=null;
    controls();
    if(error.status===401){hooks.onUnauthorized();close();return;}
    notice(error.timeout?'请求超时，'+(resource==='maintenance'?'维护':'玩家导入')+'状态暂时未知。请刷新核实，请勿重复提交。':error.message,'error',key);
    if(error.status===403)void hooks.refreshSession();
  }
  async function refresh({foreground=false}={}){
    if(!authorized() || !dialog.open || reading || mutation || !hooks.request)return;
    clearTimer();const version=generation,requestVersion=++readVersion;
    reading=true;loading=foreground || !rendered;controls();
    try{
      await Promise.all(['maintenance','import-policy'].map(async resource=>{
        try{
          const data=await hooks.request('/api/admin/'+resource);
          if(!active(version) || requestVersion!==readVersion)return;render(data,resource);
          if(window.PanelNotice.forget)window.PanelNotice.forget('admin-'+resource+'-read');
        }catch(error){if(requestVersion===readVersion)await failure(error,version,'admin-'+resource+'-read',resource);}
      }));
    }
    finally{if(active(version) && requestVersion===readVersion){reading=false;rendered=true;loading=false;controls();schedule();}}
  }
  async function toggle(resource='maintenance'){
    const state=resource==='maintenance'?snapshot:importPolicy;
    if(!authorized() || !dialog.open || loading || mutation || !state || state.is_admin!==true || !hooks.request)return;
    const enabled=!state.enabled;
    if(resource==='maintenance' && enabled && !window.confirm('开启网站维护模式吗？\n\n普通用户将看到“日常维护，请稍后重试”，管理员仍可访问后台管理。此操作不会关闭游戏服务器。'))return;
    if(resource==='import-policy' && !enabled && !window.confirm('关闭普通玩家的整合包导入吗？\n\n管理员仍可导入，已经提交的后台任务可继续查看进度。'))return;
    // A deliberate mutation supersedes any silent read already in flight.
    // Late responses must not restore the value from before the user's change.
    readVersion++;reading=false;loading=false;
    const version=generation;mutation=true;changing=resource;clearTimer();controls();
    try{
      const data=await hooks.request('/api/admin/'+resource,{enabled});
      if(!active(version))return;render(data,resource);
      if(data.enabled!==enabled)throw new Error('状态与提交结果不一致，请刷新核实。');
      notice(text(data.message,resource==='maintenance'?(enabled?'维护模式已开启。':'维护模式已关闭。'):(enabled?'玩家导入已开启。':'玩家导入已关闭。')),'success');
      if(resource==='import-policy')void hooks.refreshSession();
    }catch(error){await failure(error,version,undefined,resource);}
    finally{mutation=false;changing='';if(active(version)){controls();await refresh();}}
  }
  function open(){
    if(!authorized() || mutation || dialog.open)return;
    clear();dialog.showModal();void refresh();
  }
  button.onclick=open;$('admin-close').onclick=close;$('admin-refresh').onclick=()=>void refresh({foreground:true});
  $('admin-maintenance-toggle').onclick=()=>toggle();$('admin-import-toggle').onclick=()=>toggle('import-policy');dialog.onclose=clear;dialog.oncancel=clear;
  window.AdminPanel=Object.freeze({configure(options){hooks={...hooks,...options};},open,close,refresh,
    setAuthenticated(value,userId,userRole){
      const nextRole=value && userRole==='admin'?'admin':value?'user':null;
      if(authenticated!==Boolean(value) || identity!==userId || role!==nextRole)close();
      authenticated=Boolean(value);identity=value?userId:null;role=nextRole;controls();
    }
  });
  clear();
})();

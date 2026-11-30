'use strict';
(function () {
  const $=id=>document.getElementById(id),dialog=$('admin-dialog'),button=$('admin-open');
  if(!dialog || !button)return;
  let authenticated=false,identity=null,role=null,generation=0,loading=false,mutation=false,timer=null,snapshot=null;
  let hooks={request:null,onUnauthorized(){},refreshSession(){}};
  const authorized=()=>authenticated && role==='admin';
  const active=version=>authorized() && dialog.open && generation===version;
  function text(value,fallback='后台操作暂时无法完成。') {
    if(typeof value!=='string')return fallback;
    const clean=value.replace(/[\x00-\x1f\x7f]/g,'').trim().slice(0,500);
    return clean && !/(?:[a-zA-Z]:[\\/]|\\\\|(?:secret|password|api[_-]?key|token)\s*[:=])/i.test(clean)?clean:fallback;
  }
  function notice(value,kind='error',key){window.PanelNotice.show(text(value),{kind,key});}
  function clearTimer(){if(timer!==null){window.clearTimeout(timer);timer=null;}}
  function controls(){
    button.hidden=!authorized();button.disabled=mutation;
    $('admin-refresh').disabled=loading || mutation;
    $('admin-loading').hidden=!loading;
    const toggle=$('admin-maintenance-toggle');
    toggle.disabled=!authorized() || loading || mutation || !snapshot || snapshot.is_admin!==true;
    toggle.textContent=mutation?'正在保存…':snapshot && snapshot.enabled?'关闭维护模式':'开启维护模式';
    toggle.dataset.enabled=String(Boolean(snapshot && snapshot.enabled));
  }
  function clear(){
    clearTimer();generation++;loading=false;snapshot=null;
    $('admin-maintenance-status').textContent='尚未读取维护状态';$('admin-maintenance-status').dataset.enabled='';
    controls();
  }
  function close(){if(dialog.open)dialog.close();clear();}
  function schedule(){
    clearTimer();if(!authorized() || !dialog.open)return;
    const version=generation;timer=window.setTimeout(()=>{timer=null;if(active(version))void refresh();},3000);
  }
  function render(data){
    if(!data || typeof data.enabled!=='boolean' || data.is_admin!==true)throw new Error('维护状态无法核实，请刷新状态或重新登录。');
    snapshot={enabled:data.enabled,is_admin:true};
    $('admin-maintenance-status').textContent='当前状态：维护模式已'+(data.enabled?'开启':'关闭');
    $('admin-maintenance-status').dataset.enabled=String(data.enabled);controls();
  }
  async function failure(error,version,key){
    if(!active(version))return;
    snapshot=null;controls();
    if(error.status===401){hooks.onUnauthorized();close();return;}
    notice(error.timeout?'请求超时，维护状态暂时未知。请刷新核实，请勿重复提交。':error.message,'error',key);
    if(error.status===403)void hooks.refreshSession();
  }
  async function refresh(){
    if(!authorized() || !dialog.open || loading || mutation || !hooks.request)return;
    clearTimer();const version=generation;loading=true;controls();
    try{
      const data=await hooks.request('/api/admin/maintenance');
      if(!active(version))return;render(data);
      if(window.PanelNotice.forget)window.PanelNotice.forget('admin-maintenance-read');
    }catch(error){await failure(error,version,'admin-maintenance-read');}
    finally{if(active(version)){loading=false;controls();schedule();}}
  }
  async function toggle(){
    if(!authorized() || !dialog.open || loading || mutation || !snapshot || snapshot.is_admin!==true || !hooks.request)return;
    const enabled=!snapshot.enabled;
    if(enabled && !window.confirm('开启网站维护模式吗？\n\n普通用户将看到“日常维护，请稍后重试”，管理员仍可访问后台管理。此操作不会关闭游戏服务器。'))return;
    const version=generation;mutation=true;clearTimer();controls();
    try{
      const data=await hooks.request('/api/admin/maintenance',{enabled});
      if(!active(version))return;render(data);
      if(data.enabled!==enabled)throw new Error('维护状态与提交结果不一致，请刷新核实。');
      notice(text(data.message,enabled?'维护模式已开启。':'维护模式已关闭。'),'success');
    }catch(error){await failure(error,version);}
    finally{mutation=false;if(active(version)){controls();await refresh();}}
  }
  function open(){
    if(!authorized() || mutation || dialog.open)return;
    clear();dialog.showModal();void refresh();
  }
  button.onclick=open;$('admin-close').onclick=close;$('admin-refresh').onclick=()=>void refresh();
  $('admin-maintenance-toggle').onclick=toggle;dialog.onclose=clear;dialog.oncancel=clear;
  window.AdminPanel=Object.freeze({configure(options){hooks={...hooks,...options};},open,close,refresh,
    setAuthenticated(value,userId,userRole){
      const nextRole=value && userRole==='admin'?'admin':value?'user':null;
      if(authenticated!==Boolean(value) || identity!==userId || role!==nextRole)close();
      authenticated=Boolean(value);identity=value?userId:null;role=nextRole;controls();
    }
  });
  clear();
})();

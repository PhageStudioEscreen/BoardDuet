"use strict";

// The service owns the entire round trip. Closing a tab never interrupts
// recovery, and reading progress can never resubmit the reboot.
const loaderSetup=(()=>{
  const dialog=$("loaderDialog"), confirm=$("loaderConfirm"), later=$("loaderLater");
  const skipKey="bd-loader-later";
  let next=null, target="", task=null, sending=false, deferred=sessionStorage.getItem(skipKey);
  const ready=()=>diagnostics.connection().kind==="ready";
  const supported=()=>!guest&&!station&&"loader" in state&&cfg.adb&&!cfg.rockusb;
  const available=()=>!!(supported()&&(ready()||state.loader?.busy));
  const recommended=()=>available()&&(state.loader?.busy||deferred!==cfg.adb&&!devices.rockusb?.length);
  function open(advance=null){
    if(dialog.open||!available())return;
    target=cfg.adb;
    next=advance;
    task=state.loader?.busy?state.loader:null;
    $("loaderDevice").textContent=$("board").textContent;
    $("loaderTarget").textContent="ADB · "+target;
    dialog.showModal();
    paint();
  }
  function paint(){
    const busy=sending||task?.busy, done=task?.phase==="done", failed=task?.phase==="error";
    const heading=$("loaderHeading"), message=$("loaderMessage"), warning=$("loaderWarning");
    const stage={checking:0,loader:0,restore:1,adb:2,done:3}[task?.phase];
    $("loaderSteps").hidden=!!failed;
    Array.from($("loaderSteps").children).forEach((row,i)=>{
      row.classList.toggle("done",i<stage);
      row.setAttribute("aria-current",i===stage?"step":"false");
    });
    message.classList.toggle("error",!!failed);
    warning.hidden=done;
    later.hidden=!!done||!!failed;
    later.disabled=sending;
    later.textContent=busy?"后台继续":"暂不绑定";
    confirm.disabled=!!busy||!!state.active||(!task&&(!ready()||target!==cfg.adb));
    if(done){
      heading.textContent="下载设备已绑定";
      message.textContent="Rockusb · "+task.rockusb+"。屏幕已恢复正常启动，ADB 已连接。";
      confirm.textContent=next?"下一步："+["连接键盘","连接编译机","设备授权","选择项目"][setupFlow.resume(diagnostics.connection())]:"完成";
    }else if(failed){
      heading.textContent="下载设备未绑定";
      message.textContent=task.message;
      warning.textContent=ready()?"屏幕仍可通过 ADB 使用。排除问题后，可在「设备设置」中重新绑定。":
        "如果屏幕停在下载模式，请先确认没有正在烧录的任务，再重新插拔键盘 USB，打开 HUB 后重新检测。";
      confirm.textContent="返回检查";
    }else if(busy){
      heading.textContent="正在绑定下载设备";
      message.textContent=task?.message||"正在提交确认…";
      warning.textContent="请保持 USB 连接。屏幕会暂时变黑，完成后工作台会自动恢复预览。";
      confirm.textContent="检测中…";
    }else{
      heading.textContent="现在重启键盘屏幕吗？";
      message.textContent="正常启动时只能看到 ADB。首次烧录前需要识别下载设备，这次只检测，不写入固件。";
      warning.textContent="请先保存屏幕上的工作，断开其他下载设备。重启会中断预览和 Shell，新增绑定会清除原有设备授权。";
      confirm.textContent="重启并绑定";
    }
  }
  function refresh(){
    $("resetConfig").hidden=!!station||!state.can_reset;
    $("ownerAccount").hidden=!!station||!state.github_login;
    $("ownerName").textContent=state.github_login?"GitHub · @"+state.github_login:"";
    $("setupLoader").hidden=!supported();
    $("setupBindLoader").disabled=!available()||!!state.active;
    $("setupBindLoader").textContent=state.loader?.busy?"查看进度":"绑定下载设备";
    $("setupLoaderHint").textContent=available()?"正常启动时看不到下载设备。绑定后才能通过 Rockusb 烧录固件。":"请先检测已绑定的 ADB 屏幕，再绑定下载设备。";
    if(!dialog.open||sending)return;
    if(task?.busy&&state.loader?.id===task.id)task=state.loader;
    paint();
  }
  function finish(advance){
    const callback=next;
    next=null;
    dialog.close();
    if(advance&&callback&&ready())callback();
    else guide.refresh();
  }
  function defer(){
    if(sending)return;
    if(!task){
      deferred=target;
      sessionStorage.setItem(skipKey,target);
    }
    finish(!task);
    if(homeView.active)homeView.advance(diagnostics.connection());
  }
  later.onclick=defer;
  dialog.oncancel=event=>{event.preventDefault();defer();};
  confirm.onclick=async event=>{
    if(sending||task?.busy||event.detail>1)return;
    if(task)return finish(task.phase==="done");
    if(!available()||cfg.adb!==target||state.active)return;
    deferred=target;
    sessionStorage.setItem(skipKey,target);
    sending=true;paint();
    try{
      task=await api("ui.bind_loader",{target,confirm:"loader:"+target});
      state.loader=task;
    }catch(err){
      task={phase:"error",message:err.code?err.message:"无法确认重启结果。请先核对屏幕状态，不要重复重启。"};
    }finally{
      sending=false;
      paint();
      await poll();
    }
  };
  $("setupBindLoader").onclick=()=>{
    if(form.adb.value!==cfg.adb||form.rockusb.value||form.board.value!==cfg.board){
      notify("当前绑定有未保存的更改，请先保存并重新检测。");return;
    }
    open();
  };
  return {open,available,recommended,refresh};
})();

(()=>{
  const dialog=$("resetDialog"), cancel=$("resetCancel"), prepare=$("resetNext"), reset=$("resetFinal");
  const title=$("resetTitle"), heading=$("resetHeading"), info=$("resetInfo"), error=$("resetError");
  let challenge="", busy=false;
  function lock(value){
    busy=value;
    cancel.disabled=prepare.disabled=reset.disabled=value;
  }
  $("resetConfig").onclick=()=>{
    if(guest||station||!state.can_reset)return;
    challenge="";
    lock(false);
    error.hidden=reset.hidden=true;
    prepare.hidden=cancel.hidden=$("resetList").hidden=false;
    title.textContent="清除全部配置 · 1 / 2";
    heading.textContent="将清除以下 BoardDuet 配置";
    info.textContent="不会删除工程、固件文件或任务记录，也不会修改键盘内容。";
    prepare.textContent="下一步：确认清除";
    dialog.showModal();
  };
  dialog.oncancel=e=>{if(busy)e.preventDefault();};
  dialog.onclose=()=>{challenge="";};
  prepare.onclick=async()=>{
    if(busy)return;
    lock(true);error.hidden=true;
    try{
      const data=await api("ui.reset.prepare");
      if(!dialog.open)return;
      challenge=data.challenge;
      prepare.hidden=$("resetList").hidden=true;
      reset.hidden=false;
      title.textContent="最后确认 · 2 / 2";
      heading.textContent="确定清除本机的全部配置吗？";
    info.textContent="此操作无法撤销。所有连接和登录会话将断开，未执行的方案将失效。工作台会自动重启，你需要重新登录并绑定设备。";
      lock(false);cancel.focus();
    }catch(err){error.hidden=false;error.textContent=err.message;lock(false);}
  };
  reset.onclick=async event=>{
    if(!challenge||busy||event.detail>1)return;
    lock(true);
    try{
      await api("ui.reset",{challenge,confirm:true});
    }catch(err){
      error.hidden=false;error.textContent=err.code?err.message:"未收到清除结果，请刷新页面核对，不要重复提交。";
      cancel.disabled=false;busy=false;
      return;
    }
    stopped=true;
    window.screenMirror?.stop();
    title.textContent="重新启动工作台";
    heading.textContent="正在清除配置…";
    info.textContent="完成后会自动打开首次使用页面。";
    reset.hidden=cancel.hidden=true;
    // Only remove BoardDuet keys. Job receipts are not preferences.
    for(const key of ["boardduet-device","boardduet-view","boardduet-preview-quality","boardduet-preview-fps",
                      "boardduet-channel","boardduet-check-updates","boardduet-last-check"])localStorage.removeItem(key);
    for(const key of Object.keys(sessionStorage)){
      if(["bd-tab-view","bd-open-programs","bd-notice-read","bd-loader-later","bd-operator","bd-app-workspace","bd-checked-route","rk-local","rk-station","rk-guest"].includes(key)||
          key.startsWith("bd-firmware-provider:")||key.startsWith("bd-checkout:"))sessionStorage.removeItem(key);
    }
    for(let attempt=0;attempt<45;attempt++){
      await new Promise(resolve=>setTimeout(resolve,800));
      try{
        const role=await (await fetch("/role",{cache:"no-store"})).json();
        if(role.instance===instanceId)continue;
        if(!role.setup)alert("清除配置未完成，请核对工作台目录的文件权限。");
        location.reload();return;
      }catch{}
    }
    heading.textContent="暂时无法连接工作台";
    info.textContent="请确认 BoardDuet 正在运行，再刷新页面核对结果。";
    busy=false;
  };
})();

"use strict";

// UI state belongs to one live project and one selected app. Neither a path
// nor an executable is supplied by the editor or by a device listing.
const appActions=(()=>{
  const edit=$("treeEdit"), build=$("treeBuild"), remove=$("treeUninstall");
  const editor=$("appInfoDialog"), form=$("appInfoForm"), version=$("appInfoVersion");
  const save=$("appInfoSave"), error=$("appInfoError"), confirmDialog=$("appActionDialog");
  const pattern=/^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})(?:-dev)?$/;
  let current=null, editing=null, busy=false, pending=null, lastReview="";
  const same=t=>!!t&&current?.key===t.key&&current.id===t.id&&current.policy===t.policy&&!guest&&!station&&!stopped&&!lost&&!changing;
  const grant=()=>state.programs?.find(g=>g.id===compilerPanel.selected?.()&&g.status==="active");
  const building=()=>["building","submitting"].includes(grant()?.workspace_task?.state);
  function sync(route,id,active){
    if(!current||active&&route?.key===current.key&&id===current.id)return;
    current=null;editing=pending=null;
    if(editor.open)editor.close();
    if(confirmDialog.open)confirmDialog.close();
  }
  function update(route,id,title,meta,device,loading){
    const g=grant(), task=g?.workspace_task, job=g?.deployment;
    const active=building(), working=active&&task.app===id;
    const access=!route.development&&!route.manual&&g&&g.id===route.grant&&grantInTime(g)&&combinedScope(g.scope);
    const locked=loading||active||busy||deviceApps.restoring||!!compilerPanel.setup?.().checking||["pending","writing"].includes(job?.state);
    current={id,title,key:route.key,policy:g?.scope,device,meta,
      params:{app:id,grant:route.grant,project:route.project,connection:route.connection,policy:g?.scope}};
    current.development=route.development;
    if(route.development)current.params={op:"info",id:route.development,connection:route.connection,app:id};
    const publish=$("treePublish");
    const profile=window.developmentGuide?.current();
    const runner=compilerPanel.setup?.().view?.runner;
    const matched=profile&&(route.development===profile.id||
      (route.grant&&route.connection===profile.connection&&runner?.id===route.project&&
       (runner.development===profile.id||profile.entry&&runner.entry===profile.entry)));
    publish.hidden=!matched||id==="menu";
    publish.disabled=locked;
    publish.onclick=()=>personalPublisher.open(profile,id,title);
    $("treePackage").hidden=!route.development||id==="menu";
    $("treePackage").disabled=locked;
    edit.disabled=locked||(!access&&!route.development);
    edit.title=access||route.development?"修改编译机上的应用清单":"请先接入项目并取得开发权限";
    build.hidden=id==="menu"||!!route.development;
    build.disabled=locked||!access||!device.build||!!device.originalError;
    build.lastElementChild.textContent=working?"正在编译安装…":"编译并安装开发版";
    $("treeOriginalRow").hidden=!device.original;
    $("treeOriginal").textContent=device.original?"v"+device.original.version:"";
    $("treeRestore").hidden=!device.original||id==="menu";
    $("treeRestore").disabled=locked;
    remove.hidden=!!device.original||!!device.originalError||!device.uninstall||id==="menu";
    remove.disabled=locked||!device.uninstall;
    if(deviceApps.restoring)return {hint:"正在恢复正式版…"};
    if(device.originalError)return {hint:"正式版备份无法核对，已停止替换。",error:true};
    if(working){
      const file=g.file?.request_id==="stage-"+task.request_id?g.file:null;
      if(file?.state==="pending")return {hint:"等待确认发送，请打开本机程序授权。"};
      return {hint:task.state==="submitting"?"正在核对安装方案…":file?"正在发送应用包…":"正在编译并签名…"};
    }
    if(task?.app===id&&task.state==="failed"&&(!job||task.started>job.started))
      return {hint:deploymentPanel.errors[task.code]||"任务未完成，请查看任务记录。",error:true};
    if(job?.plan?.app===id&&job.state==="failed")return {hint:deploymentPanel.errors[job.code]||"操作失败，请核对任务记录。",error:true};
    if(device.error)return {};
    if(device.original)return {hint:"安装正式版只更新备份，不会中断开发。"+(device.running?"恢复时会先退出当前应用。":"")};
    if(device.build&&access&&device.version&&!device.version.endsWith("-dev")){
      const text=meta.version&&meta.version!==device.version?"工程与实机版本不同。":"";
      return {hint:text+"安装开发版时自动备份正式版 v"+device.version+"。"+(device.hint||"")};
    }
    return {};
  }
  // A user can close the workspace while a build continues. Bring an ask-mode
  // file or deployment decision to the front once, never approve it here.
  function review(){
    const g=grant(), task=g?.workspace_task;
    if(!task||g.scope!=="ask"||station||guest||document.hidden||document.querySelector("dialog[open]"))return;
    const item=[g.file,g.deployment].find(r=>r?.state==="pending"&&
      [task.request_id,"stage-"+task.request_id].includes(r.request_id));
    if(item&&item.job_id!==lastReview){
      lastReview=item.job_id;
      programAccess.open();
    }
  }
  const partsOf=value=>value.replace(/-dev$/,"").split(".").map(Number);
  const development=value=>value.replace(/-dev$/,"")+"-dev";
  function compare(left,right){
    const a=partsOf(left), b=partsOf(right);
    return a[0]-b[0]||a[1]-b[1]||a[2]-b[2];
  }
  function canInstall(candidate,installed){
    if(!installed)return true;
    const order=compare(candidate,installed);
    return order>=0; // The signed workspace package always carries -dev.
  }
  function next(value,dev){
    const parts=partsOf(value);
    for(let i=2;i>=0;i--){
      if(parts[i]<999999999){
        parts[i]++;
        const result=parts.join(".")+(dev?"-dev":"");
        return result.length<=32?result:"";
      }
      parts[i]=0;
    }
    return "";
  }
  function message(text,changed=false){
    error.textContent=text;error.hidden=!text;
    $("appInfoReload").hidden=!changed;
  }
  function fill(target,info,install){
    const installed=target.device.version;
    editing={target,info,install};
    for(const input of form.querySelectorAll("[name]"))input.value=info[input.name];
    const suggestion=next(installed&&compare(installed,info.version)>=0?installed:info.version,install||info.version.endsWith("-dev"));
    $("appInfoTitle").textContent=install?"先更新版本号":"编辑应用信息";
    $("appInfoNote").textContent=install?
      "实机的基础版本高于工程。确认后才会写入建议版本并安装开发版。":
      "保存到编译机上的「"+target.title+"」工程。实机应用不会随之改变。";
    $("appVersionHint").textContent=(installed?"实机 v"+installed+" · ":"")+"开发版示例：0.1.1-dev";
    $("nextVersion").hidden=!suggestion;
    $("nextVersion").textContent="使用 "+suggestion;
    $("nextVersion").onclick=()=>{version.value=suggestion;message("");version.focus();};
    if(install&&suggestion)version.value=suggestion;
    editing.original=values();
    save.textContent=install?"保存并编译安装":"保存到工程";
    message("");
    if(!editor.open)editor.showModal();
    requestAnimationFrame(()=>{if(editor.open){version.focus();version.select();}});
  }
  function values(){
    return Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,v.trim()]));
  }
  function leave(){
    if(busy)return;
    if(editing&&Object.entries(values()).some(([k,v])=>editing.original[k]!==v)&&
       !confirm("尚未保存应用信息，确定放弃修改吗？"))return;
    editor.close();
  }
  editor.oncancel=e=>{e.preventDefault();leave();};
  $("appInfoCancel").onclick=$("appInfoClose").onclick=leave;
  form.oninput=()=>{if($("appInfoReload").hidden)message("");};
  async function run(target,work){
    if(busy||!same(target))return;
    busy=true;save.disabled=true;form.inert=true;
    appWorkspace.updateDetails();
    try{await work();}
    catch(err){
      if(!same(target))return;
      const text=deploymentPanel?.errors[err.code]||err.message||"未收到回执，请刷新后核对。";
      if(editor.open)message(text,err.code==="MANIFEST_CHANGED");
      else notify(text);
    }finally{
      busy=false;save.disabled=false;form.inert=false;
      appWorkspace.updateDetails();
    }
  }
  function prompt(target,title,text,hint,label,action,pin=""){
    pending={target,action};
    $("appActionTitle").textContent=title;
    $("appActionText").textContent=text;
    $("appActionHint").textContent=hint;
    $("appActionHint").dataset.mode=pin?"":"full";
    $("appActionPin").hidden=!pin;$("appActionPin").textContent=pin;
    $("appActionConfirm").textContent=label;
    $("appActionConfirm").className=pin?"primary":"remove";
    confirmDialog.showModal();
  }
  $("appActionConfirm").onclick=()=>{
    const item=pending;pending=null;confirmDialog.close();
    if(item&&same(item.target))run(item.target,item.action);
  };
  async function submit(target,info){
    if(!same(target))return;
    const device=deploymentPanel.workspace(target.key,target.id);
    if(!device.build||target.device.version!==device.version)throw new Error("实机状态已变化，请刷新后核对。");
    if(compilerPanel.setup().last?.sdk!=="OK"){
      if($("appPicker").open)$("appPicker").close();
      $("pgsOpen").click();
      notify("编译环境尚未就绪，请先检查开发工具。");
      return;
    }
    const review=compilerPanel.signingAccess(target.id);
    if(!review){
      if($("appPicker").open)$("appPicker").close();
      $("pgsOpen").click();
      notify("请先核对开发签名，再编译安装。");
      return;
    }
    if(review.field){
      const kind=review.field==="system"?"内置应用":"其他来源的应用";
      return prompt(target,"允许更新「"+target.title+"」？","这是"+kind+"。要安装开发版本，需要先允许当前开发账户更新此应用。",
        "只为此应用增加签名权限，不会授权其他应用。请核对开发公钥指纹。","允许并编译安装",async()=>{
          if(!await compilerPanel.allowApp(target.id,review))throw new Error("未确认开发签名，请在开发设置中核对。");
          if(same(target))await submit(target,info);
        },review.fingerprint);
    }
    const request_id=crypto.randomUUID().replaceAll("-","");
    await api("ui.app.build",{...target.params,manifest:info.revision,version:info.version,installed:device.version||"",request_id});
    if(!same(target))return;
    if($("appPicker").open)$("appPicker").close();
    notify("已开始编译「"+target.title+"」v"+development(info.version)+"，可在任务进度中查看。");
    await poll();
  }
  function open(target,install=false){
    return run(target,async()=>{
      const info=await api(target.development?"ui.development":"ui.app.info",target.params);
      if(!same(target))return;
      if(!install||!canInstall(info.version,target.device.version))fill(target,info,install);
      else await submit(target,info);
    });
  }
  $("appInfoReload").onclick=()=>{if(editing)open(editing.target,editing.install);};
  $("treePackage").onclick=()=>{
    const target=current;
    if(!target?.development)return;
    run(target,async()=>{
      const button=$("treePackage");
      button.textContent="正在编译并签名…";
      try{
        const result=await api("ui.development",{...target.params,op:"package"});
        if(same(target))notify("已打包 v"+result.version+"，未安装。开发电脑目录："+result.folder);
      }finally{button.textContent="编译并打包";}
    });
  };
  edit.onclick=()=>open(current);
  build.onclick=()=>open(current,true);
  form.onsubmit=e=>{
    e.preventDefault();
    if(!editing||busy)return;
    const {target,info,install}=editing, changes=values();
    if(!pattern.test(changes.version)||changes.version.length>32){message("请输入三段数字版本号，例如 1.2.3 或 1.2.3-dev，每段最多 9 位。");version.focus();return;}
    if(install&&!canInstall(changes.version,target.device.version)){message("请使用不低于实机的基础版本号。");return;}
    if(Object.values(changes).some(v=>!v||/[\r\n]/.test(v)))return message("各项均需填写，简介请写成一行。");
    run(target,async()=>{
      const result=await api(target.development?"ui.development":"ui.app.save",{...target.params,changes:{...changes,revision:info.revision}});
      if(!same(target))return;
      editor.close();
      await appWorkspace.refresh();
      if(install)await submit(target,result);
      else notify("已保存到工程，实机应用未更改。");
    });
  };
  $("treeRestore").onclick=()=>{
    const t=current;
    if(!same(t)||!t.device.original||$("treeRestore").disabled)return;
    deviceApps.restore({app:t.id,name:t.title,version:t.device.version,original:t.device.original});
  };
  remove.onclick=()=>{
    const t=current;
    if(!t?.device.uninstall)return;
    prompt(t,"从实机卸载「"+t.title+"」？","将删除实机上的 v"+t.device.version+" 和回滚副本。"+
      (t.device.running?"当前应用会先退出，未保存的进度可能丢失。":""),
      (t.device.system?"这是内置应用，卸载后需重新安装才能使用。":"")+"保留工程源码、用户数据和共享运行库。",
      "确认卸载",async()=>{
        if($("appPicker").open)$("appPicker").close();
        await deploymentPanel.uninstall(t.key,t.id,t.device.version);
      });
  };
  return {sync,update,review,get building(){return building();},get busy(){return busy||building();}};
})();

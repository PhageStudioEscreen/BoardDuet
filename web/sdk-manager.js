"use strict";

// The desktop updater keeps its own channel, signature checks and restart flow.
// SDK plans never invoke ui.upgrade, and a desktop update never applies a plan.
const sdkManager=(()=>{
  // The dialog is part of the workstation. Escape, close and navigation
  // all cancel; only submitting the named action grants confirmation.
  const prompt=$("devConfirm");
  function cancelConfirmation(owner){
    if(prompt.open&&prompt.dataset.owner===owner.id)prompt.close("cancel");
  }
  function confirmChange({title,message,items,action,warning="",remove=false},owner=$("development")){
    if(prompt.open||!owner.open)return false;
    prompt.dataset.owner=owner.id;
    prompt.returnValue="";
    $("devConfirmTitle").textContent=title;
    $("devConfirmMessage").textContent=message;
    $("devConfirmItems").replaceChildren(...items.flatMap(([label,value])=>[el("dt",label),el("dd",value)]));
    $("devConfirmWarning").textContent=warning;
    $("devConfirmWarning").hidden=!warning;
    $("devConfirmAccept").textContent=action;
    $("devConfirmAccept").classList.toggle("remove",remove);
    return new Promise(resolve=>{
      const cancel=()=>cancelConfirmation(owner);
      owner.addEventListener("close",cancel);
      prompt.onclose=()=>{
        owner.removeEventListener("close",cancel);
        prompt.onclose=null;
        resolve(owner.open&&prompt.returnValue==="accept");
      };
      prompt.showModal();
    });
  }
  function toolUpdates(){
    const modal=$("devUpdateDialog"), controls=$("updates"), parent=controls.parentElement, after=controls.nextSibling;
    const wasHidden=controls.hidden,wasOpen=controls.open;
    $("devUpdateBody").append(controls);
    controls.hidden=false;controls.open=true;
    $("updateChannel").value=localStorage.getItem("boardduet-channel")||"stable";
    $("autoUpdate").checked=localStorage.getItem("boardduet-check-updates")==="1";
    modal.onclose=()=>{
      parent.insertBefore(controls,after);
      controls.hidden=wasHidden;controls.open=wasOpen;
    };
    modal.showModal();
    $("checkUpdate").focus();
  }

  function review(context){
    const {scope,mode,connection,profile,folder,job,run,call,primary,secondary,done,refresh,record}=context;
    const full=scope==="full",win=full&&mode==="local"&&state.system==="win32";
    const name=full?"完整 SDK":"应用 SDK";
    const facts=$("devSdkFacts"), path=$("devDestination");
    facts.hidden=false;
    facts.replaceChildren();
    const retry=()=>review({...context,job:null,refresh:true,folder:$("devFolder").value});
    const setup=async (live,task)=>{
      const result=await devPreparation.track(task,call,live);
      if(!live())return;
      const id=result.current.version;
      $("devHint").textContent=full?"完整 SDK 源码已核验，未执行固件编译或烧录。":"应用工具链已核验，下一步检查工程。";
      devChecks.render("devSdkFacts",[[name,id,true],...(full?[["EScreen 与子模块","已核对",true]]:[])]);
      path.textContent=result.root;
      record(result.profile);
      primary("下一步",()=>done(result.profile));
      secondary("重新检查",retry);
    };
    primary("重新检查",retry);
    if(job)return run("正在恢复已开始的任务…",live=>setup(live,job));
    if(!full)secondary("返回工程检查",()=>done());
    run("正在核对开发电脑和 SDK…", async live=>{
      const row=await call("sdkPlan",{scope,mode,connection,folder:win?"":folder,id:profile?.id,refresh:!!refresh,confirm:win});
      if(!live())return;
      const current=row.current?.version, update=!!current&&!row.same;
      const from=row.source==="offline"?(row.github?.message||"未能刷新发布信息。")+"仅显示上次核验的版本。":"";
      const ready=row.compatible&&row.writable&&!row.missing.length;
      const help=()=>devChecks.help("开发电脑上的工具",[
        "请在实际存放工程的 Linux 电脑安装："+row.missing.join("、")+"。完成后点「重新检查」。",
        ...(row.missing.includes("python2")?["Repo 需要 Python 2.7，请单独安装，不要替换系统 Python。"]:[])
      ]);
      const size=row.size?(full?(row.size/1073741824).toFixed(2)+" GiB":(row.size/1048576).toFixed(1)+" MiB"):"";
      const checks=[
        ["开发电脑",row.compatible?"Linux x86-64":"系统或架构不兼容",row.compatible],
        ["目录权限",row.writable?"可写":"不可写",row.writable],
        ["必要工具",row.missing.length?"缺少 "+row.missing.join("、"):"已找到",!row.missing.length,
          "查看说明",row.missing.length?help:null],
        ["当前版本",current||"未安装",!!current]
      ];
      if(row.version)checks.push([full?"完整 SDK · "+row.projects+" 个工程":"应用 SDK",row.version,row.same?true:null]);
      devChecks.render("devSdkFacts",checks);
      path.textContent=row.root+" · 剩余 "+(row.free/1073741824).toFixed(1)+" GiB";
      const hint=full?"包含 EScreen、系统源码和固件工具。底包约 "+size+"，下载和展开建议预留 15 GiB，编译另计。":
        "仅下载应用工具链（"+size+"），不用准备系统源码。";
      $("devHint").textContent=row.warning||from+(!ready?"请补齐以上条件后重新检查。":
        row.same?"当前版本与清单一致。":hint+(update?"新版本单独准备，验证成功才切换；旧版本、工程和缓存都保留。":"不会覆盖已有目录。"));
      const resume=()=>done(row.profile);
      if(row.profile)record(row.profile);
      if(ready)secondary("检查 SDK 更新",retry);
      if(current&&row.source!=="online"&&!row.same){
        $("devHint").textContent=from+"请先检查 SDK 更新，当前 SDK 不会被缓存的版本替换。";
        primary(row.profile?"继续使用当前版本":full?"重新检查":"返回工程检查",row.profile||!full?resume:retry);
      }else if(row.profile&&(row.same||!row.token)){
        primary("下一步",resume);
      }else if(row.same&&!full){
        primary("重新检查工程",resume);
      }else if(row.token&&ready){
        if(row.profile)secondary("继续使用当前版本",resume);
        primary(row.same?"核验已有 SDK":(update?"更新":"准备")+name,async()=>{
          if(update&&!await confirmChange({
            title:"更新"+name,action:"确认更新",items:[[name,current+" → "+row.version]],
            message:"请先保存工作并停止编译。更新会保留旧目录和工程改动。",
            warning:full?"旧 SDK 中的修改不会自动合并到新版。":""
          }))return;
          primary("重新检查",retry);
          run("正在准备开发环境…",async active=>{
            const start=await call("sdkApply",{token:row.token,confirm:true});
            await setup(active,start.job);
          });
        });
      }else primary("重新检查",retry);
    });
  }
  return {toolUpdates,review,confirmChange,cancelConfirmation};
})();

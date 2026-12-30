"use strict";

// Owner-only catalog. Reading or downloading a signed package never installs it.
const officialApps=(()=>{
  const open=$("officialOpen"),dialog=$("officialDialog"),status=$("officialStatus");
  const items=$("officialItems"),go=$("officialGo"),signature=$("officialSignature");
  let generation=0, device=null, job=null;
  const errors={
    BAD_SELECTION:"请更新键盘上的包管理器后再打开官方应用。",
    PKG_UNAVAILABLE:"无法使用键盘上的包管理器，请检查连接和固件版本。",
    SOURCE_DISABLED:"键盘已关闭官方软件源，请先在键盘设置中启用。",
    NO_CATALOG:"官方应用清单暂不可用，请稍后重试。已安装的应用不受影响。",
    BAD_CATALOG:"无法核验官方清单，请检查键盘时间和系统证书。",
    CATALOG_NETWORK:"键盘无法访问官方软件源，请检查键盘联网状态后重试。",
    DOWNLOAD_FAILED:"下载未完成，请检查键盘网络和剩余空间。",
    BAD_PACKAGE:"应用包校验失败，未安装。",DEVICE_BUSY:"键盘正忙，请稍后重试。",
    PLAN_CHANGED:"应用或目录已变化，请重新获取。",STALE_REQUEST:"确认已过期，请重新获取。",
    ALREADY_INSTALLED:"此版本已经安装或备份。",NO_SPACE:"键盘剩余空间不足。",
    MISSING_RUNTIME:"无法核验配套运行库。",BAD_ORIGINAL:"无法核验现有正式版备份，未替换应用。"
  };
  function show(text,error=false){
    items.replaceChildren();go.hidden=true;go.onclick=null;
    status.classList.toggle("error",error);status.textContent=text;
    $("officialCancel").textContent="关闭";
  }
  function button(text,handler){
    go.textContent=text;go.onclick=handler;go.hidden=false;
  }
  function fail(err){
    show(errors[err.code]||"未能完成核对，请检查键盘连接并重试。",true);
    button("重新获取",load);
  }
  const current=id=>dialog.open&&id===generation&&deviceApps.ready()&&
    device?.adb===cfg.adb&&device?.board===cfg.board;
  function render(data){
    signature.hidden=false;signature.querySelector("code").textContent=data.publisher;
    show(data.items.length?"选择应用后，键盘会下载并核验应用包。确认前不会安装。":"当前清单没有可用应用。");
    for(const row of data.items){
      const saved=row.backup_only?row.backup_current:row.current;
      const same=saved===row.version;
      const entry=el("div","","officialEntry"),labels=el("div");
      labels.append(el("strong",row.name+" · v"+row.version));
      const detail=row.backup_only?"开发版 v"+row.current+" · "+(saved?"备份 v"+saved:"尚无正式版备份"):
        saved?"已装 v"+saved:"未安装";
      const direction=row.older?"较早版本 · ":row.update?"有更新 · ":"";
      const size=row.size<1048576?Math.ceil(row.size/1024)+" KB":(row.size/1048576).toFixed(2)+" MB";
      labels.append(el("small",direction+detail+" · "+size));
      const select=el("button",same?(row.backup_only?"已备份":"已安装"):row.backup_only?"核对备份":row.update?"更新":saved?"核对版本":"获取");
      select.disabled=same;
      select.onclick=()=>review(row,data.publisher);
      entry.append(labels,select);items.append(entry);
    }
  }
  async function load(){
    const id=++generation;
    signature.hidden=true;signature.open=false;
    show("正在通过键盘获取并核验官方清单…");
    try{
      const data=await api("ui.device.official",device);
      if(current(id))render(data);
    }catch(err){if(current(id))fail(err);}
  }
  async function review(row,publisher){
    const id=++generation;
    show("键盘正在下载并核验「"+row.name+"」，尚未安装…");
    try{
      const {app,version,sha256}=row;
      const plan=await api("ui.device.official.review",{...device,app,version,sha256,publisher});
      if(!current(id))return;
      const backup=plan.backup_only,previous=backup?plan.backup_current:plan.current;
      const action=backup?(previous?"更新正式版备份":"保存正式版备份"):(previous?"更换版本":"安装");
      show(action+" · "+plan.name+" · "+(previous?"v"+previous+" → ":"")+"v"+plan.version);
      const warnings={downgrade:"将使用较早版本，可能不兼容已有数据。",replace_previous:"将替换上一次回滚副本。",
        replace_release:"将替换现有的正式版备份。",exit_app:"将退出正在运行的应用，未保存的进度可能丢失。"};
      if(backup)items.append(el("p","继续运行开发版 v"+plan.current+"，不切换应用。需要时可在实机应用中恢复正式版。"));
      if(plan.install_runtime)items.append(el("p","将同时安装配套运行库。"));
      for(const risk of plan.risks)items.append(el("p",warnings[risk],"policyNote"));
      $("officialCancel").textContent="取消";
      button("确认"+action,()=>commit(id,plan));
    }catch(err){if(current(id))fail(err);}
  }
  async function commit(id,plan){
    if(job||!current(id))return;
    const pending=job={id:plan.request_id,backup:!!plan.backup_only,start:Date.now(),generation:id};
    show(pending.backup?"正在更新正式版备份…":"正在安装到键盘…");
    try{
      await api("ui.device.official.install",{...device,request_id:pending.id,accept:plan.risks});
    }catch(err){
      if(job===pending&&err.code){
        job=null;
        if(current(id))fail(err);
      }
    }finally{await poll();}
  }
  function sync(key,connected,receipts){
    if(!device)return;
    if(!connected||key!==JSON.stringify(device)){
      if(dialog.open)dialog.close();
      device=null;job=null;++generation;return;
    }
    if(!job)return;
    const result=receipts.find(r=>r.request_id===job.id);
    const finished=result&&!["writing","pending"].includes(result.state);
    if(!finished&&Date.now()-job.start<65000)return;
    const pending=job;job=null;
    const ok=finished&&result.state==="succeeded"&&result.verified===(pending.backup?"backed_up":"installed");
    const text=ok?(pending.backup?"正式版备份已更新，仍在运行开发版。":"已安装到键盘，未自动启动。"):
      finished&&result.state==="failed"?"操作失败，请刷新实机应用后核对。":"结果待核对，请查看任务记录，不要重复提交。";
    if(current(pending.generation))show(text,!ok);
    else notify(text);
  }
  open.onclick=()=>{
    if(!deviceApps.ready()||job)return;
    device={board:cfg.board,adb:cfg.adb};
    dialog.showModal();load();
  };
  dialog.onclose=()=>{if(!dialog.open){++generation;if(!job)device=null;}};
  return {sync,get busy(){return !!job||dialog.open;}};
})();

"use strict";

// Device inventory is independent of a compiler, its project and its grants.
// A selected installed app must never become the target of a Copilot request.
const deviceApps=(()=>{
  const list=$("deviceAppList"), status=$("deviceAppStatus"), count=$("deviceCount");
  const dialog=$("deviceRemoveDialog"), confirmButton=$("deviceRemoveConfirm");
  let visible=false, binding="", expanded="", stamp="", signature="", revision=0, next=0;
  let loading=false, review=null, job=null, online=false, scheduled=0;
  let inventory=null, snapshot=null;
  const available=()=>!!(state.device_apps&&cfg.adb&&!guest&&!station&&!changing&&!lost&&!stopped);
  const target=()=>({board:cfg.board,adb:cfg.adb});
  const ready=()=>available()&&$("online").classList.contains("on")&&
    diagnostics.connection().kind==="ready"&&!state.active&&!state.loader?.busy;
  const source=row=>row.source==="builtin"?"系统内置":row.source==="official"?"官方源":
    /^dev-[a-f0-9]{24}$/.test(row.source)?"开发签名":"第三方来源";
  const errors={
    ADB_OFFLINE:"实机已离线，请检查键盘连接。",TARGET_MISMATCH:"未找到已绑定的屏幕，请重新检测。",
    ADB_UNAUTHORIZED:"请先在屏幕上允许 USB 调试。",DEVICE_BUSY:"设备正忙，请稍后再试。",
    BAD_REPLY:"实机返回的信息不完整，请刷新后再试。",BAD_SELECTION:"请更新实机包管理器。",
    PLAN_CHANGED:"应用或运行状态有变化，请刷新后再核对。",STALE_REQUEST:"确认已过期，请重新核对。",
    PKG_UNAVAILABLE:"请更新屏幕上的包管理器后再试。",NOT_INSTALLED:"此应用已不在实机上。"
  };
  function explain(code,fallback){
    return errors[code]||deploymentPanel?.errors?.[code]||fallback;
  }
  function message(text="",failure=false){
    status.textContent=text;status.hidden=!text;
    status.classList.toggle("error",failure);
  }
  function controls(){
    if(!visible)return;
    $("officialOpen").disabled=!online||loading||!!job||!!review||officialApps.busy;
    $("workspaceRefresh").disabled=loading||!!job||!!review;
    for(const button of list.querySelectorAll("button.remove,button.restore"))
      button.disabled=!online||loading||!!job||!!review;
  }
  function reset(){
    ++revision;loading=false;next=0;stamp="";expanded=signature="";inventory=snapshot=null;
    clearTimeout(scheduled);scheduled=0;
    review=null;
    if(dialog.open)dialog.close();
    list.replaceChildren();count.textContent="—";
  }
  function offline(){
    online=false;reset();message("实机未连接。请检查键盘 USB 和 HUB 开关。");controls();
  }
  function render(data){
    count.textContent=String(data.items.length);
    message(data.skipped?"部分应用信息未能核对，已跳过。":!data.items.length?"实机还没有安装应用。":
      data.legacy?"当前仅显示基础信息，升级屏幕包管理器可查看更多。":"");
    const nextSignature=JSON.stringify(data.items);
    if(signature===nextSignature)return;
    signature=nextSignature;
    const fragment=document.createDocumentFragment();
    if(!data.items.some(r=>r.app===expanded))expanded="";
    for(const item of data.items){
      const row=el("details"), title=el("summary"), labels=el("div","","deviceAppLabels");
      row.dataset.app=item.app;row.open=expanded===item.app;
      const name=el("strong",item.name);name.title=item.name;
      labels.append(name,el("small","v"+item.version+" · "+source(item)));
      title.append(icon("chip"),labels,icon("chevron"));
      const info=el("div","","deviceAppInfo");
      if(item.name_en&&item.name_en!==item.name)info.append(el("strong",item.name_en));
      if(item.description)info.append(el("p",item.description));
      const facts=el("dl");
      for(const [label,value] of [["实机版本","v"+item.version],["作者",item.author||"—"],["来源",source(item)]])
        facts.append(el("dt",label),el("dd",value));
      info.append(facts);
      const compare=el("button","对比应用信息","compareApp");
      compare.prepend(icon("compare"));compare.setAttribute("aria-haspopup","dialog");
      compare.onclick=()=>appCompare.open(item.app,"device");
      info.append(compare);
      if(item.original){
        const backup=el("p","正式版备份 v"+item.original.version+" · "+source(item.original),"backup");
        const restore=el("button","恢复正式版","restore");
        restore.prepend(icon("restore"));restore.setAttribute("aria-haspopup","dialog");
        restore.onclick=()=>prepare(item,true);info.append(backup,restore);
      }else if(item.original_error){
        info.append(el("p","正式版备份无法核对，已保留现场。","error"));
      }else if(item.uninstall==="uninstall:"+item.app){
        const remove=el("button","从实机卸载","remove");
        remove.prepend(icon("trash"));remove.setAttribute("aria-haspopup","dialog");
        remove.onclick=()=>prepare(item);info.append(remove);
      }
      row.append(title,info);
      title.onclick=event=>{
        event.preventDefault();
        if(row.open){row.open=false;expanded="";return;}
        expanded=item.app;
        for(const other of list.querySelectorAll("details[open]"))if(other!==row)other.open=false;
        row.open=true;
        if(visible)row.scrollIntoView({block:"nearest"});
      };
      fragment.append(row);
    }
    list.replaceChildren(fragment);
  }
  function readInventory(){
    // A comparison may open while the rail is refreshing. Share that
    // one read instead of taking the ADB device gate a second time.
    const key=JSON.stringify(target());
    if(inventory?.key===key)return inventory.promise;
    const pending={key};
    pending.promise=api("ui.device.apps",target()).then(data=>{
      if(inventory===pending&&binding===key&&ready())snapshot={data,until:Date.now()+30000};
      return data;
    },err=>{
      if(inventory===pending)snapshot={error:true,until:Date.now()+6000};
      throw err;
    }).finally(()=>{if(inventory===pending)inventory=null;});
    inventory=pending;
    return pending.promise;
  }
  function installed(id){
    if(!ready())return {label:"未连接"};
    if(!snapshot||Date.now()>=snapshot.until){
      if(!inventory&&!document.hidden)readInventory().then(appWorkspace.updateDetails,appWorkspace.updateDetails);
      return {label:"读取中…"};
    }
    if(snapshot.error)return {label:"读取失败"};
    const row=snapshot.data.items.find(item=>item.app===id);
    // The owner may see inventory without granting a program any device action.
    return row?{label:"v"+row.version,version:row.version,original:row.original,originalError:row.original_error}:
      {label:snapshot.data.skipped?"未核实":"未安装"};
  }
  async function refresh(reuse=false){
    if(!visible||loading||review||job)return;
    if(!ready()){
      offline();
      if(available()&&!scanning&&!state.active&&!state.loader?.busy)$("detect").click();
      return;
    }
    clearTimeout(scheduled);scheduled=0;
    const rev=++revision;
    loading=true;controls();
    if(!list.children.length)message("正在读取实机应用…");
    try{
      const data=reuse&&snapshot?.data&&snapshot.until>Date.now()?snapshot.data:await readInventory();
      if(rev!==revision||binding!==JSON.stringify(target())||!ready())return;
      render(data);
      next=Date.now()+60000;
    }catch(err){
      if(rev!==revision)return;
      signature="";list.replaceChildren();count.textContent="—";
      message(explain(err.code,"无法读取实机应用，请刷新后再试。"),true);
      next=Date.now()+(err.code==="DEVICE_BUSY"?3000:60000);
    }finally{
      if(rev===revision){loading=false;controls();}
    }
  }
  function sync(show){
    const key=available()?JSON.stringify(target()):"";
    const connected=ready();
    if(key!==binding){reset();binding=key;job=null;online=false;}
    if(online&&!connected)offline();
    if(show&&!visible)next=0;
    visible=show;
    online=connected;
    const receipts=state.app_receipts||[];
    officialApps.sync(key,connected,receipts);
    const changed=receipts.find(r=>r.action!=="launch"&&r.state==="succeeded")?.request_id||"";
    if(changed!==stamp){
      stamp=changed;next=0;snapshot=null;
      if(review){review=null;dialog.close();}
    }
    if(job){
      const row=receipts.find(r=>r.request_id===job.id);
      if(row&&!["pending","writing"].includes(row.state)){
        const done=row.state==="succeeded"&&row.verified===(job.restore?"restored":"removed");
        const label=job.restore?"恢复":"卸载";
        notify(done?(job.restore?"已恢复「"+job.name+"」正式版 v"+row.version+"。":"已从实机卸载「"+job.name+"」。"):
          row.state==="unknown"?label+"结果待核对，请查看任务记录，不要重复提交。":"未能"+label+"，请刷新后核对设备状态。");
        job=null;next=0;deploymentPanel?.invalidate(true);
      }else if(Date.now()-job.started>65000){
        job=null;message("未收到操作回执，请核对任务记录，不要重复提交。",true);
      }
    }
    if(!visible)return;
    controls();
    if(!online){message(state.active||state.loader?.busy?"设备正在执行其他任务。":"实机未连接，请检查键盘 USB 和 HUB 开关。");return;}
    if(!loading&&!review&&!job&&!scheduled&&!document.hidden&&Date.now()>=next){
      // Give the initial project listing a chance to select the engineering tab.
      scheduled=setTimeout(()=>{scheduled=0;if(visible&&ready())refresh();},directory?.program_link?350:0);
    }
  }
  async function prepare(item,restore=false){
    if(!ready()||(!visible&&!restore)||loading||job||review)return;
    const pending=review={item,device:target(),restore};
    $("deviceRemoveHeading").textContent=restore?"恢复本地正式版":"从实机卸载";
    $("deviceRemoveNote").textContent=restore?"只切换实机程序，不改工程源码，不回退个人数据。":"保留工程源码、个人数据和共享运行库。";
    confirmButton.textContent=restore?"确认恢复":"确认卸载";
    confirmButton.className=restore?"primary":"remove";
    $("deviceRemoveApp").textContent=item.name+" · v"+item.version;
    $("deviceRemoveImpact").textContent="正在核对版本和运行状态…";
    confirmButton.disabled=true;controls();dialog.showModal();
    try{
      const params={...pending.device,app:item.app,version:item.version};
      const plan=restore?await api("ui.device.restore.review",{...params,original:item.original}):
        await api("ui.device.review",{...params,source:item.source,system:item.system});
      if(review!==pending||!dialog.open||!ready())return;
      pending.plan=plan;
      $("deviceRemoveApp").textContent=plan.name+" · "+(restore?"v"+item.version+" → ":"")+"v"+plan.version;
      const exit=plan.risks.includes("exit_app")?"将先退出此应用，未保存的进度可能丢失。":"";
      $("deviceRemoveImpact").textContent=restore?
        exit+"使用屏幕上备份的正式版（"+source(item.original)+"），无需下载。当前开发版将留作上一个版本。":
        (plan.risks.includes("remove_system")?"这是系统应用，卸载后需要重新安装才能使用。":"")+
        exit+"将删除实机应用和它的回滚副本。";
      confirmButton.disabled=false;
    }catch(err){
      if(review!==pending)return;
      $("deviceRemoveImpact").textContent=explain(err.code,"无法核对操作方案，请刷新后再试。");
      next=0;
    }
  }
  dialog.onclose=()=>{if(!dialog.open){review=null;controls();}};
  confirmButton.onclick=async()=>{
    if(!review?.plan||job||!ready()||(!visible&&!review.restore))return;
    const {plan,device,restore}=review;
    const pending=job={id:plan.request_id,name:plan.name,restore,started:Date.now()};
    review=null;confirmButton.disabled=true;dialog.close();controls();
    message((restore?"正在恢复":"正在卸载")+"「"+plan.name+"」…");
    try{
      await api(restore?"ui.device.restore":"ui.device.uninstall",{...device,request_id:plan.request_id,accept:plan.risks});
    }catch(err){
      if(job!==pending)return;
      if(err.code){
        job=null;next=0;notify(explain(err.code,"未执行，请刷新后再试。"));
      }else message("正在核对原请求，请勿重复提交…");
    }finally{await poll();}
  };
  async function locate(id){
    if(!visible||!ready())return;
    await refresh(true);
    if(!visible||!ready())return;
    const row=[...list.children].find(node=>node.dataset.app===id);
    if(!row)return notify("未找到对应的实机应用，请刷新列表。");
    if(!row.open)row.querySelector("summary").click();
    row.querySelector("summary").focus({preventScroll:true});
    row.scrollIntoView({block:"nearest"});
  }
  return {available,sync,offline,refresh,locate,source,ready,readInventory,installed,
    restore:item=>prepare(item,true),get restoring(){return !!job?.restore;}};
})();

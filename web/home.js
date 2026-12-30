"use strict";

// One live workstation, two layouts. Neither navigation nor a task alert
// reconnects a terminal, selects another site or grants access to a device.
const homeView=(()=>{
  const preference="boardduet-view", current="bd-tab-view";
  let active=false, previous="assist";

  function layout(home){
    active=home;
    document.body.classList.toggle("home",home);
    $("homeTab").setAttribute("aria-pressed",String(home));
    $("proTab").setAttribute("aria-pressed",String(!home));
    for(const id of ["deviceHome","overview"])$(id).hidden=!home;
    // Keep a single device action and a single authenticated message feed.
    if(home)$("homeStep").append($("assistStart"));
    else $("assist").insertBefore($("assistStart"),$("homeGoals"));
    showPanel(home?"assist":previous);
    renderSharing();
  }
  function init(){
    $("views").hidden=false;
    previous=cfg.adb?"adb":"assist";
    layout((sessionStorage.getItem(current)||localStorage.getItem(preference))!=="pro");
  }
  function navigate(home,remember=false){
    if(guest||lost||changing||stopped)return;
    const mode=home?"home":"pro";
    sessionStorage.setItem(current,mode);
    if(remember)localStorage.setItem(preference,mode);
    if(active===home)return;
    if(home){
      if($("terminalPanel").classList.contains("expanded"))$("expand").click();
      previous=tab;
      if(tab==="serial")releaseInput().catch(err=>notify(err.message));
    }
    layout(home);
    if(!home)firmwarePanel.activate();
    renderState();renderTerminal();
    window.scrollTo(0,0);
  }
  $("homeTab").onclick=()=>navigate(true,true);
  $("proTab").onclick=()=>navigate(false,true);
  function terminal(name=previous){
    navigate(false);
    $(name==="serial"?"serialTab":"adbTab").click();
    $("terminalPanel").scrollIntoView({block:"nearest"});
  }
  $("quickTerminal").onclick=()=>terminal();
  $("quickFirmware").onclick=()=>{
    navigate(false);
    $("flashTab").click();
    $("firmwareSide").scrollIntoView({block:"nearest"});
    $("inputMode").focus({preventScroll:true});
  };
  $("quickLogs").onclick=()=>{
    navigate(false);
    if($("logs").hidden)$("toggleLogs").click();
    $("timeline").scrollIntoView({block:"nearest"});
    $("query").focus({preventScroll:true});
  };
  for(const choice of $("homeGoals").querySelectorAll("[data-goal]")){
    choice.onclick=()=>diagnostics.handoff(choice.dataset.goal);
  }
  $("changeSite").onclick=$("manageShare").onclick=()=>$("remote").click();
  $("localReviews").onclick=()=>chooseStation("");

  function site(){
    const remote=directory?.devices.find(d=>d.id===station);
    if(station)return (shared?"共享设备":"服务器设备")+" · "+(remote?.name||"远程电脑");
    return "本机直连"+(directory?.host?" · "+directory.host:"");
  }
  function renderSharing(){
    const peers=directory?.clients.slice()||[];
    if(directory?.phase==="online"&&directory.saved.share){
      peers.push(directory.devices.find(d=>d.id.startsWith("server-"))?.name||directory.saved.host);
    }
    $("shareNotice").hidden=!active||!peers.length;
    if(!active||!peers.length)return;
    $("shareScope").textContent=peers.join("、")+" 可向接在 "+directory.host+" 上的设备发送命令、重启和烧录普通分区，不受 Agent 权限限制。";
  }

  // Show the same plan review, verification and recovery controls as the
  // professional view, not a second path to approve or submit a job.
  function records(){
    if($("records").open)return;
    $("recordsScope").textContent=site()+" · "+boardLabel(state.board);
    $("records").append($("jobPanel"));
    $("jobPanel").hidden=false;
    $("records").showModal();
    $("records").scrollTop=0;
  }
  $("records").onclose=()=>{
    $("jobPanel").hidden=!$("flash").hidden;
    $("firmwareSide").append($("jobPanel"));
  };
  $("allTasks").onclick=()=>firmwarePanel.showJobs();
  $("taskAction").onclick=()=>{
    if(!firmwarePanel.unresolved&&!state.active&&state.pending.length===1){
      return firmwarePanel.reviewPlan(state.pending[0],$("taskAction"));
    }
    firmwarePanel.showJobs();
  };

  function task(kind,title,hint,action=""){
    $("taskSummary").dataset.kind=kind;
    // Polling the service should not repeatedly announce an unchanged task.
    if($("taskTitle").textContent!==title)$("taskTitle").textContent=title;
    if($("taskHint").textContent!==hint)$("taskHint").textContent=hint;
    $("taskAction").hidden=!action;
    $("taskAction").textContent=action;
  }
  function renderTask(){
    const jobs=state.jobs, pending=state.pending.length;
    const recent=jobs.find(j=>j.board===state.board);
    const receipt=state.approvals?.find(r=>r.board===state.board);
    if(firmwarePanel.unresolved)return task("warn","提交结果待核实","可能已开始写入。请保持供电，按原请求号查询，不要重复提交。","核对原请求");
    if(state.active)return task("busy","正在执行更新","请保持连接和供电。"+(pending?"另有 "+pending+" 个方案待确认。":"完成后再检查启动结果。"),"查看进度");
    if(pending)return task("warn",pending+" 个方案等你确认","请核对设备、更新内容和重启计划。确认前不会写入。",pending===1?"核对方案":"查看待审方案");
    if(receipt&&(!recent||recent.state!=="unknown"&&receipt.started>recent.started)){
      const labels={pending:"等待接板人确认",rejected:"方案已拒绝",withdrawn:"方案已撤回",expired:"方案已过期",invalidated:"方案已失效"};
      return task("idle",labels[receipt.state]||"查看审批结果",receipt.state==="pending"?
        "可在接板电脑核对，也可以在任务记录中撤回。":"这份方案未执行，设备没有因此被修改。","查看详情");
    }
    if(!recent)return task("idle","暂无更新任务",station?"这里显示所选电脑的任务。需要审批时，请到接板电脑核对。":
      "收到更新方案时，可以在这里核对内容、确认或拒绝。");
    const issue=diagnostics.outcome(recent);
    if(issue)return task("warn",issue.title,issue.impact+issue.next,"查看详情");
    if(recent.state==="succeeded"){
      if(recent.verification?.ok)return task("ok","写入和启动验证已通过","还需要在屏幕上确认实际效果。");
      if(!recent.done.includes("reboot"))return task("ok","更新步骤已完成","本次任务未单独验证重启结果。可查看任务输出核对执行情况。");
      return task("busy","写入完成，启动待核验","写入成功不代表已正常启动，请核对屏幕和运行版本。","查看任务");
    }
    task("idle",diagnostics.jobLabels[recent.state]||"任务状态待核实","请到任务记录核实执行情况。","查看任务");
  }
  function offline(){
    if(!active||lost)return;
    $("stepTitle").textContent="暂时无法连接工作台";
    $("stepHint").textContent="当前设备状态无法确认。恢复连接后，请先核对任务记录，不要重复提交。";
    $("stepAction").textContent="重新检查连接";
    $("stepAction").disabled=false;
    $("stepAction").onclick=poll;
    $("scanStamp").textContent="";
    task("warn","任务状态待核实","请等待工作台恢复连接。");
  }
  function render(check){
    if(!active)return;
    if(!$("online").classList.contains("on"))return offline();
    $("siteLabel").textContent=site();
    $("changeSite").hidden=!directory?.devices.length;
    const timestamp=devices.scanned_at;
    const when=timestamp?new Date(timestamp*1000):null;
    $("scanStamp").textContent=when?"上次检测 "+(when.toDateString()===new Date().toDateString()?
      when.toLocaleTimeString("zh-CN"):when.toLocaleDateString("zh-CN")):check.kind==="start"?"未检测":$("scanTime").textContent||"检测结果";
    $("localReviews").hidden=!station||!state.home_pending;
    if(!$("localReviews").hidden)$("localReviews").textContent="本机另有 "+state.home_pending+" 项待确认 · 切回本机";
    renderTask();
  }
  return {init,render,renderSharing,offline,records,terminal,get active(){return active;}};
})();

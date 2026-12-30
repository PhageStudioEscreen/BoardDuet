"use strict";

// One live workstation, two layouts. Neither navigation nor a task alert
// reconnects a terminal, selects another site or grants access to a device.
const homeView=(()=>{
  const preference="boardduet-view", current="bd-tab-view";
  let active=false, previous="assist";

  function layout(home){
    active=home;
    if(!home){window.simulator?.close();window.screenMirror?.stop();}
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
    choice.onclick=choice.dataset.goal==="authorization"?diagnostics.copyAuthorization:()=>diagnostics.handoff(choice.dataset.goal);
  }
  $("changeSite").onclick=$("manageShare").onclick=()=>$("remote").click();
  $("localReviews").onclick=()=>chooseStation("");

  const steps=Array.from($("journey").children);
  steps.forEach((button,i)=>button.onclick=()=>setupFlow.open(i));
  function plan(check){
    const review=()=>programAccess.open();
    const jobs=()=>firmwarePanel.showJobs();
    const setup=(title,hint,label,action,stage=0)=>({title,hint,label,action,stage});
    if(state.active||firmwarePanel.unresolved||state.jobs.find(j=>j.board===state.board)?.state==="unknown"){
      return setup(state.active?"正在更新设备":"先核实上次更新","请保持供电，核对原任务的执行情况。不要重启或重复提交。","查看任务记录",jobs,3);
    }
    if(state.pending.length)return setup("有固件方案等你确认","请核对目标设备和要写入的分区，确认后才会开始烧录。","核对方案",jobs,3);
    const flow=setupFlow.home(check);
    if(!station&&state.home_programs&&!setupFlow.pending())return setup("需要你确认一项操作","先查看申请账户和操作内容。只有确认是你刚发起的请求，才允许它继续。","查看申请",review,1);
    const simulation=window.simulator?.summary();
    if(simulation)return simulation;
    if(check.kind!=="ready"){
      if(flow)return flow;
      if(["error","partial","download","candidate","multiple","mismatch"].includes(check.kind))
        return setup(check.title,check.hint,check.candidates.length?"核对设备":"查看检测结果",()=>guide.open(1));
      return setup(check.title,check.hint,check.kind==="start"?"检测屏幕":"重新检测",()=>$("detect").click());
    }
    if(station)return setup("已检测到远程屏幕","你在查看另一台电脑的设备。开发前请核对项目和接键盘的电脑。","核对开发设置",()=>$("pgsOpen").click(),1);
    const progress=application();
    if(progress)return setup(progress.title,progress.hint,progress.label,progress.action,3);
    if(flow)return flow;
    return compilerPanel.next?.()||setup("已检测到绑定的屏幕","现在可以查看实机画面。开发应用请连接开发电脑。","开发设置",()=>$("pgsOpen").click(),1);
  }
  function advance(check){
    if(!active||!$("online").classList.contains("on"))return;
    const {title,hint,label,action}=plan(check);
    const current=setupFlow.progress(check);
    const help=$("helpVia");
    help.hidden=!!state.active;
    help.textContent=current===4?"如何验收？":current?"查看连接步骤":"如何打开 USB HUB？";
    help.onclick=()=>guide.open(current===4?6:0);
    $("stepTitle").textContent=title;
    $("stepHint").textContent=hint;
    $("stepAction").textContent=scanning?"正在检测…":label;
    $("stepAction").disabled=scanning;
    $("stepAction").onclick=action;
    setupFlow.paintSteps($("journey"),current);
  }
  function application(){
    if(station)return null;
    const grant=state.programs.find(g=>g.id===compilerPanel.selected?.()&&g.status==="active"&&grantInTime(g));
    if(!grant)return null;
    const job=grant.deployment, build=grant.build, file=grant.file, work=grant.workspace_task;
    const last=state.app_receipts?.[0];
    if(last?.action==="restore"&&last.started>Math.max(job?.started||0,build?.started||0,file?.started||0,work?.started||0))return null;
    const show=(title,hint,index,failed=false,label="核对任务",action=()=>programAccess.open())=>{
      const newest=Math.max(job?.started||0,file?.started||0,build?.started||0);
      const name=job?.started===newest?job.plan.name+" "+job.plan.version:build?.started===newest?build.app:"";
      return {title,hint,index,failed,label,action,name};
    };
    if(work&&work.request_id!==job?.request_id&&work.started>Math.max(job?.started||0,build?.started||0)
       &&(file?.request_id==="stage-"+work.request_id||work.started>(file?.started||0))){
      const name=appWorkspace.displayName(work.app)+" v"+work.version;
      if(work.state==="failed")return {...show("编译安装未完成",deploymentPanel?.errors[work.code]||"请在任务记录中核对原因。",2,true),name};
      if(work.state==="submitting")return {...show("正在核对安装方案","应用包已准备好，正在核对实机版本和签名。",2),name};
      if(work.state==="building"&&file?.request_id!=="stage-"+work.request_id)
        return {...show("正在编译并签名","编译完成后将自动发送到实机。",0),name};
      if(work.state==="building"&&file?.state==="succeeded")
        return {...show("已发送到实机","正在核对应用包，随后自动提交安装。",1),name};
    }
    if(job?.state==="unknown")return show("应用操作结果待核对","请用原请求号核对，不要重复提交。",2,true);
    if(job?.state==="writing"&&job.plan.backup_only)return show("正在更新正式版备份","实机仍使用 v"+job.plan.current+"，不会切换应用。",2);
    if(job?.state==="writing")return show("正在执行应用操作","请保持键盘连接，等待设备回执。",2);
    if(build&&build.started>Math.max(job?.started||0,file?.started||0)){
      if(build.state==="failed")return show("编译没有完成","请让 Copilot 查看编译错误。没有因此修改键盘。",0,true,"准备排查说明",()=>diagnostics.handoff("failure"));
      if(build.state==="running"&&Date.now()/1000-build.started>1800)return show("编译进度已超时","请先在开发电脑核对本次输出。",0,true);
      if(build.state==="running")return show("开发电脑正在编译","这是开发电脑报告的进度。打包成功后，还需要传到键盘。",0);
      return show("应用已打包","还没有安装。让 Copilot 核对包和签名来源，再发送到键盘。",1,false,"查看开发设置",()=>$("pgsOpen").click());
    }
    if(file?.direction==="push"&&file.path.endsWith(".pgsapp")&&(!job||file.started>job.started)){
      if(file.state==="succeeded")return show("应用包已传到键盘","暂存不是安装。请核对应用名称和版本，再选择安装。",2,false,"查看应用",()=>$("pgsOpen").click());
      if(["pending","approved","uploading","writing"].includes(file.state))return show("正在发送应用包","请保持连接，传输完成前不要重复发送。",1);
      return show("请核对传输结果","请先查原任务，确认是否完整收到应用包。",1,true);
    }
    if(!job)return null;
    if(job.state==="succeeded"&&job.verified==="backed_up")return show("正式版备份已更新","实机仍使用 v"+job.plan.current+"。需要切换时，点「恢复正式版」。",3,false,"查看记录",()=>$("allTasks").click());
    if(job.state==="succeeded"&&job.verified==="restored")return show("正式版已恢复","工程源码和个人数据未回退。",3,false,"查看记录",()=>$("allTasks").click());
    if(job.state==="succeeded"&&job.verified==="removed")return show("已从实机卸载","工程源码和用户数据已保留。",3,false,"查看记录",()=>$("allTasks").click());
    if(job.state==="succeeded"&&job.verified==="running")return show("已收到启动回执","请看键盘的实际画面，试试按键和操作。应用启动不代表效果一定正确。",3,false,"反馈实际效果",()=>diagnostics.handoff("revise"));
    if(job.state==="succeeded")return show("已核对安装版本","还没有验证启动。在应用工作区点「在实机上启动」，再对照预期效果。",3,false,"查看应用",()=>$("pgsOpen").click());
    return show("应用操作未完成","查看这次的回执和处理建议。不要直接刷整机。",2,true);
  }
  function renderProgress(){
    const progress=application();
    const rows=(state.app_receipts||[]).slice(0,100), history=$("appReceipts");
    $("appHistory").hidden=!rows.length;
    const signature=JSON.stringify(rows);
    if(history.dataset.items!==signature){
      history.dataset.items=signature;
      const verb={install:"安装",backup:"更新正式版备份",rollback:"回滚",restore:"恢复正式版",launch:"启动",uninstall:"卸载"};
      const result={unknown:"结果未知，请查原请求",failed:"未完成",pending:"待确认",rejected:"已拒绝",
        expired:"已过期",invalidated:"已失效",writing:"正在操作"};
      history.replaceChildren(...rows.map(job=>{
        const card=el("p");
        const label=job.state==="succeeded"?(job.verified==="backed_up"?"已备份，未切换":job.verified==="restored"?"已核对正式版":job.verified==="removed"?"已核对卸载":job.verified==="running"?"已核对启动":"已核对版本"):result[job.state]||"待核对";
        card.append(el("strong",verb[job.action]+" · "+job.app+" "+job.version+" · "+label),
          el("small",new Date(job.started*1000).toLocaleString()+" · 请求号 "+job.request_id));
        return card;
      }));
    }
    $("appProgress").hidden=!progress;
    $("taskSummary").hidden=!!progress&&!state.active&&!state.pending.length&&!firmwarePanel.unresolved&&!state.jobs.length&&!state.approvals?.length;
    if(!progress)return;
    $("appName").textContent=[progress.name,progress.title].filter(Boolean).join(" · ");
    $("appNext").textContent=progress.hint;
    $("appReview").onclick=()=>programAccess.open();
    const stages=["编译","发送","安装","验收"].map((name,i)=>{
      const item=el("li",name);
      if(i===progress.index)item.setAttribute("aria-current","step");
      return item;
    });
    $("appStages").replaceChildren(...stages);
    $("appProgress").dataset.tone=progress.failed?"warn":"";
  }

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
    if(!recent&&state.app_receipts?.length){
      const latest=state.app_receipts[0];
      if(latest.state==="unknown")return task("warn","上次应用操作结果未知","在下方核对请求号，不要重复安装。");
      return task("idle","上次操作 · "+latest.app+" "+latest.version,"这是设备的历史记录。要确认当前运行效果，请查看实机。");
    }
    if(!recent)return task("idle","还没有设备操作",station?"这里显示所选电脑的任务。需要审批时，请到接板电脑核对。":
      "这里会显示编译、传输和安装进度。");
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
    diagnostics.refreshAuthorization();
    window.simulator?.close();
    window.screenMirror?.stop();
    if(!active||lost)return;
    $("stepTitle").textContent="暂时无法连接工作台";
    $("stepHint").textContent="当前设备状态无法确认。恢复连接后，请先核对任务记录，不要重复提交。";
    $("stepAction").textContent="重新检查连接";
    $("stepAction").disabled=false;
    $("stepAction").onclick=poll;
    $("scanStamp").textContent="";
    $("appProgress").hidden=$("appHistory").hidden=true;$("taskSummary").hidden=false;
    for(const button of steps)button.removeAttribute("aria-current");
    task("warn","任务状态待核实","请等待工作台恢复连接。");
  }
  function render(check){
    diagnostics.refreshAuthorization();
    if(!active)return;
    if(!$("online").classList.contains("on"))return offline();
    window.simulator?.update(check);
    window.screenMirror?.render(check);
    $("siteLabel").textContent=site();
    $("changeSite").hidden=!directory?.devices.length;
    const timestamp=devices.scanned_at;
    const when=timestamp?new Date(timestamp*1000):null;
    $("scanStamp").textContent=when?"上次检测 "+(when.toDateString()===new Date().toDateString()?
      when.toLocaleTimeString("zh-CN"):when.toLocaleDateString("zh-CN")):check.kind==="start"?"未检测":$("scanTime").textContent||"检测结果";
    $("localReviews").hidden=!station||!state.home_pending;
    if(!$("localReviews").hidden)$("localReviews").textContent="本机另有 "+state.home_pending+" 项待确认 · 切回本机";
    renderTask();renderProgress();
  }
  return {init,render,plan,advance,renderSharing,offline,records,terminal,get active(){return active;}};
})();

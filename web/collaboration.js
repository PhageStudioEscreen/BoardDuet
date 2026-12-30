"use strict";

// This view receives notices from the paired CLI. It never evaluates a message,
// opens a link from it, or derives hardware state or approval controls from it.
const collaboration=(()=>{
  const list=$("noticeList"), viewer=$("noticeViewer"), step=$("stepAction");
  let loaded="", fetching="", thumbnail="", fullImage="", generation=0, recent=0, preparing=false;
  const latest=()=>state.notice_head||"";
  const online=()=>state.link?.phase==="online";

  function releaseImage(url){
    if(url)URL.revokeObjectURL(url);
    return "";
  }
  function reset(){
    generation++;loaded=fetching="";recent=0;
    thumbnail=releaseImage(thumbnail);
    viewer.close();
    list.replaceChildren();
    preparing=false;
    panels();
  }

  async function loadImage(message,host,large){
    const img=el("img");
    img.alt=message.title||"Agent 提供的图片";
    const error=()=>{if(host.contains(img))host.replaceChildren(el("p","图片不可用或格式有误。","error"));};
    img.onerror=error;
    host.replaceChildren(img);
    try{
      const blob=await api("notices.image",{id:message.id});
      if(!img.isConnected||!(blob instanceof Blob))return;
      const url=URL.createObjectURL(blob);
      if(large)fullImage=url;else thumbnail=url;
      img.src=url;
    }catch{error();}
  }
  viewer.onclose=()=>{
    fullImage=releaseImage(fullImage);
    $("largeNotice").replaceChildren();
  };

  function panels(){
    const hasMessages=!!list.childElementCount;
    $("assistStart").hidden=hasMessages&&!homeView.active;
    $("agentFeed").hidden=!hasMessages||homeView.active&&preparing;
    $("homeGoals").hidden=!homeView.active||!$("agentFeed").hidden;
    $("inboxMode").hidden=!homeView.active||!hasMessages;
    $("inboxMode").textContent=preparing?"查看提示 ("+list.childElementCount+")":"准备需求";
  }
  $("inboxMode").onclick=()=>{preparing=!preparing;panels();updateBadge();};
  function showMessages(rows){
    if(homeView.active&&($("homeGoals").contains(document.activeElement)||$("handoffDialog").open))preparing=true;
    thumbnail=releaseImage(thumbnail);
    list.replaceChildren();
    for(const [index,message] of rows.entries()){
      const card=el("article","","notice");
      const meta=el("div","","row");
      const time=new Date(message.ts*1000);
      const source=message.program?"受限程序 "+message.program.slice(-8):"Agent";
      meta.append(el("strong",source+" · "+message.session),el("time",time.toLocaleString("zh-CN")));
      card.append(meta);
      if(message.title)card.append(el("h3",message.title));
      if(message.text)card.append(el("p",message.text));
      if(message.mime){
        const button=el("button","","noticeImage");
        button.setAttribute("aria-label","查看 Agent 图片");
        button.onclick=()=>{
          viewer.showModal();
          loadImage(message,$("largeNotice"),true);
        };
        card.append(button);
        if(index===0){
          card.classList.add("illustrated");
          loadImage(message,button,false);
        }
        else button.textContent="查看图片";
      }
      list.append(card);
    }
    $("agentFeed").scrollTop=0;
    panels();
    loaded=rows[0]?.id||"";
    recent=rows[0]?.ts||0;
  }

  async function refresh(head){
    const id=++generation;
    fetching=head;
    try{
      const rows=await api("notices.list");
      if(id!==generation||$("login").open||stopped)return;
      showMessages(rows);
      updateBadge();
    }catch(err){
      if(id===generation)notify(err.message);
    }finally{if(id===generation)fetching="";}
  }
  $("clearNotices").onclick=async()=>{
    if(!loaded||!confirm("清空这台工作台上的 Agent 图文提示？不会删除任务记录。"))return;
    try{
      await api("notices.clear",{through:loaded});
      reset();
      await poll();
    }catch(err){notify(err.message);await poll();}
  };

  function nextStep(){
    const check=diagnostics.connection();
    let title=check.title, hint=check.hint, label, symbol="plug", action;
    $("helpVia").hidden=check.kind==="ready"&&!homeView.active;
    $("helpVia").textContent=check.kind==="ready"?"查看连接指南":"如何打开 USB HUB？";
    const uncertain=firmwarePanel.unresolved||state.jobs.find(job=>job.board===state.board)?.state==="unknown";
    if(homeView.active&&(state.active||uncertain)){
      title=state.active?"正在更新设备":"先核实上次更新";
      hint="请保持连接和供电。核对原任务的执行情况，不要重启或重复提交。";
      label="查看任务记录";action=()=>firmwarePanel.showJobs();
      $("helpVia").hidden=true;
    }else if(["error","partial","download"].includes(check.kind)){
      label="查看检测结果";action=()=>guide.open(1);
    }else if(["candidate","multiple","mismatch"].includes(check.kind)){
      label="核对设备";action=()=>guide.open(1);
    }else if(check.kind!=="ready"){
      if(homeView.active&&check.kind==="start"&&!cfg.adb)hint="用 USB 数据线连接键盘，屏幕无需单独接线。\n在 VIA 的「通用配置」打开 USB HUB，然后检测设备。";
      if(!homeView.active&&check.kind==="start"&&(station||directory?.devices.length))hint+=" 请在左上角选择连接键盘的电脑。";
      label=check.kind==="start"?"检测设备":"重新检测";action=()=>$("detect").click();
    }else if(homeView.active){
      title="已检测到绑定的屏幕";
      hint="设备编号与绑定记录一致。可以把需求交给 AI，或查看更新任务。";
      label="重新检测";action=()=>$("detect").click();
    }else{
      symbol="message";
      const program=programAccess.activity(), needsUpdate=!program&&online()&&!state.link.client?.notify;
      title=needsUpdate?"连接成功，请检查 Agent 客户端":online()||program?"等待 Agent 的第一条提示":"在你常用的 AI 工具中继续";
      hint=needsUpdate?"先检查图文功能。如果需要更新，只替换编译机上的客户端程序，不用重新配对。":
        online()||program?"让编译服务器上的 Agent 发来进度、操作示意或界面预览。这里不会自动运行图片或文字中的指令。":
        "可以先复制当前情况给 AI。要在此接收图文提示，请连接编译服务器上的 Agent。";
      label=needsUpdate?"检查客户端":"查看给 AI 的说明";
      action=needsUpdate?()=>$("agent").click():()=>diagnostics.handoff();
    }
    if($("stepTitle").textContent!==title)$("stepIcon").replaceChildren(icon(symbol));
    $("stepTitle").textContent=title;$("stepHint").textContent=hint;
    step.textContent=scanning?"正在检测…":label;step.onclick=action;
    step.disabled=scanning||!!state.active&&!homeView.active&&check.kind!=="ready";
  }

  function updateBadge(){
    const head=latest();
    const visible=tab==="assist"&&!$("agentFeed").hidden&&!document.querySelector("dialog[open]")&&document.visibilityState==="visible";
    if(visible&&head&&head===loaded)sessionStorage.setItem("bd-notice-read",head);
    const unread=!!head&&sessionStorage.getItem("bd-notice-read")!==head;
    $("assistTab").classList.toggle("unread",unread);
    $("inboxMode").classList.toggle("unread",unread&&preparing);
    $("assistTab").setAttribute("aria-label",unread?"AI 协作，有新提示":"AI 协作");
  }
  document.addEventListener("visibilitychange",updateBadge);
  function showHealth(){
    const facts=$("healthFacts"), rows=[];
    function row(name,status,detail,good=false){
      const line=el("div"), labels=el("div","", "row");
      labels.append(el("strong",name),el("span",status,"state"+(good?" on":"")));
      line.append(labels,el("p",detail));rows.push(line);
    }
    const connected=$("online").classList.contains("on");
    row("当前工作台",connected?"在线":"暂时无法访问",(station?"远程设备 · ":"本机直连 · ")+boardLabel(state.board),connected);
    const peers=directory?.clients.length||0;
    const outgoing=directory?.phase==="online";
    const sshState=peers&&directory.phase==="idle"?"已有电脑接入":phases[directory?.phase]||"未连接";
    const endpoints=[directory?.saved.host,peers?peers+" 台电脑接入本机":""].filter(Boolean);
    row(directory?.program_link?.direct?"编译机 SSH 直连":"工作台 SSH",sshState,endpoints.join(" · ")||"尚未连接其他工作台。",outgoing||peers>0);
    const route=compilerPanel.summary();
    if(route)row("编译与设备",route.status,route.detail,route.good);
    const program=programAccess.activity(), mode=directory?.program_link?.mode;
    if(program||mode)row("本机程序授权",program||({off:"未开启",program:"已开启 · 等待授权",shared:"已有工作台共享",unsupported:"对端需升级"})[mode],
      "仅接板端批准的程序可按范围访问。工作台连接、程序回连和独立配对是不同状态。",!!program);
    const provider=firmwarePanel.currentProvider(), firmware=firmwarePanel.useSftp();
    const readable=firmware&&firmwarePanel.online()&&provider.sftp==="readable";
    row("固件来源",!firmware?"未使用 SFTP":!firmwarePanel.online()?"未连接":readable?"SFTP 已读取":
      provider.sftp==="error"?"读取失败":"SSH 已连接 · 待读取",
      firmware?provider?.saved.host||"可选择已有 SSH 或新建独立连接。":$("inputMode").selectedOptions[0].textContent,readable);
    const link=state.link;
    row("独立 Agent 配对",clientLabel(link),online()?link.saved.host+" · "+(link.client?
      "上次验证 "+new Date(link.client.checked_at*1000).toLocaleString("zh-CN"):"请在连接管理中重新检查。"):
      link?.paired?"配对已保留，尚未验证当前通道。":"尚未配对 Agent。",!!link?.client?.notify);
    row("最近的 Agent 提示",recent?"已收到":"暂无提示",recent?new Date(recent*1000).toLocaleString("zh-CN"):
      "通道可用不代表 AI 正在运行。",!!recent);
    facts.replaceChildren(...rows);
    $("healthAgent").disabled=!link;
  }
  $("health").onclick=()=>{showHealth();$("healthDialog").showModal();};
  $("healthAgent").onclick=()=>{$("healthDialog").close();$("agent").click();};
  function render(){
    const head=latest(), link=state.link;
    if(!head&&(loaded||fetching))reset();
    panels();updateBadge();
    if($("healthDialog").open)showHealth();
    if(tab!=="assist")return;
    const host=link?.saved.host, program=programAccess.activity(), available=!!directory?.program_link;
    $("agentStatus").textContent=homeView.active?"AI 协作":program||(
      online()?"Agent 通道已连接 · "+host:host?"Agent 通道 · "+phases[link.phase]:"连接编译服务器上的 Agent");
    $("agentState").hidden=!homeView.active;
    const accepting=directory?.program_link?.mode==="program";
    $("agentState").textContent=program||(online()?"本机 Agent 已连接":accepting?"受限通道已开启":host?"本机 Agent · "+phases[link.phase]:"未连接 Agent");
    $("agentState").classList.toggle("on",online()||!!program);
    const access=pairedAccess();
    $("agentDetail").textContent=station?"仅显示本机 Agent 的提示，设备操作在选中的电脑上执行。":program?
      "受限程序使用独立权限。图文提示不是系统审批。":online()?
      clientLabel(link)+" · "+access+(state.agent_parts.length?" · 自动烧录 "+state.agent_parts.join(", "):""):
      directory?.program_link?.direct?"已直连编译机。请为 SSH 登录账户申请权限，再将命令交给 VS Code 内置 Copilot。":
      accepting?"通道已开启，请为独立程序账户申请权限。批准后才可读取本机设备。":
      directory?.program_link?.mode==="unsupported"?"请升级 Linux 工作台以复用连接，或使用原独立配对。":
      available?"可在连接管理中复用已有 SSH，不需要重新配对。":
      homeView.active?"不用配对也能复制需求。连接 Agent 后可接收图文提示。":
      firmwarePanel.online()?"已有 SSH 可读取固件；只有接收 AI 图文提示才需要接入 Agent。":"在原来的 AI 工具中提需求，在这里接收图文提示。";
    $("assistConnect").disabled=!link&&!available&&!program;
    $("assistConnect").textContent=program?"程序授权":link?.client?.can_update?"查看更新":station?"本机 Agent":online()||link?.busy||available?"连接管理":"连接 Agent";
    $("approvalHint").hidden=homeView.active||!state.pending.length;
    $("approvalText").textContent="系统审批 · "+state.pending.length+" 个烧录请求待确认";
    nextStep();
    if(head&&head!==loaded&&head!==fetching)refresh(head);
  }
  $("assistConnect").onclick=()=>programAccess.activity()||!state.link?programAccess.open():$("agent").click();
  $("reviewRequests").onclick=()=>{
    if($("terminalPanel").classList.contains("expanded"))$("expand").click();
    firmwarePanel.showJobs();
    $("jobsTab").scrollIntoView({block:"nearest"});
    $("jobs").querySelector("button")?.focus();
  };

  return {render,reset};
})();

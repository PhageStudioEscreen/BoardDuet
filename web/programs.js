"use strict";

// The local manager always reviews its own keyboard. Selecting a program-only
// target must never add that target to the terminal or firmware station picker.
export default (()=>{
  const dialog=$("programDialog"), compiler=$("programCompiler"), target=$("programTarget");
  const form=$("programForm"), apply=$("programApply"), result=$("programResult");
  const toggle=$("toggleProgramChannel");
  const scopeInput=$("programScope");
  const term=form.elements.programMinutes;
  function showTerm(){
    const minutes=Number(term.value);
    $("programTermHint").textContent=minutes?
      "从申请时起 "+minutes/1440+" 天内有效，可随时撤销。":
      "批准后持续有效，直到撤销或更换设备绑定。";
  }
  $("programTerm").onchange=showTerm;
  function termLabel(item){
    const label=Array.from(term).find(input=>input.value===String(item.minutes))?.parentElement.textContent.trim();
    if(item.expires===null)return "永久";
    return (label||item.minutes+" 分钟")+" · "+new Date(item.expires*1000).toLocaleString()+" 到期";
  }
  const policies={
    full:"完全接管：批准后可直接执行板端命令、重启、收发文件、截图、部署应用及自动烧录 boot 和 rootfs。可能覆盖设备数据，只授权给可信账户。",
    ask:"每次询问：诊断、串口输出、图文提示和已接入项目的模拟预览无需确认。设备命令、重启、截图、文件、应用操作和烧录逐次确认。",
    read:"只读：仅查看设备、读取批准后的串口输出、发送图文提示。"
  };
  function showPolicy(){
    $("programPolicy").hidden=!policies[scopeInput.value];
    $("programPolicy").dataset.mode=scopeInput.value;
    $("programPolicy").textContent=policies[scopeInput.value]||"";
  }
  scopeInput.onchange=showPolicy;
  let switching=false, selection="", submitted=null;
  const fileStates={pending:"等待你确认",approved:"已允许，等待程序开始",uploading:"正在接收编译端文件",
    reading:"正在读取设备文件",downloading:"正在发往编译端",writing:"正在设备上新建文件",
    succeeded:"传输已校验",rejected:"已拒绝",expired:"已过期",cancelled:"已取消",
    invalidated:"已失效",failed:"传输失败",unknown:"写入结果未知，请核对设备，不要重试"};
  const channel=()=>directory?.program_link;
  const usable=()=>["program","shared"].includes(channel()?.mode);
  function activity(){
    const active=state.programs?.filter(item=>item.status==="active"&&grantInTime(item))||[];
    if(active.some(item=>item.scope==="full"))return "完全接管中";
    if(active.some(item=>item.scope==="ask"))return "每次询问";
    if(active.some(item=>item.notified))return "程序已发送图文";
    if(active.some(item=>item.verified))return "程序回连已验证";
    return active.length?"已批准 · 等待程序验证":"";
  }
  function renderConnectionChoice(){
    const link=channel(), host=directory?.saved.host;
    $("programAccess").hidden=!Array.isArray(state.programs)||!!station&&!link;
    $("programAccessLabel").textContent=station?"切回本机 · 程序授权":link?"本机程序授权 · 复用 SSH":"本机程序授权";
    $("reuseStation").hidden=$("independentAgent").hidden=!link;
    $("programChannel").hidden=!link;
    if(!link)return;
    const enabled=link.mode==="program", shared=link.mode==="shared", old=link.mode==="unsupported";
    const hint=link.direct?"编译账户："+link.user+"。同一账户重连会恢复有效授权和可信项目。":
      old?"对方未提供程序通道，请检查连接或选择独立配对。":
      shared?"已开启高权限工作台共享。程序仍需单独申请；程序授权不会限制已有的工作台权限。":
      enabled?"通道已开启。已记住的账户可以继续使用，新的申请仍需你批准。":
      "开启程序通道后，可恢复已批准的账户。新申请仍需确认。";
    $("reuseHost").textContent=$("programHost").textContent="已连接 · "+host;
    $("reuseHint").textContent=$("programHint").textContent=link.message||hint;
    $("reuseStation").classList.toggle("warn",old||shared||!!link.message);
    $("programChannel").classList.toggle("warn",old||shared||!!link.message);
    $("reuseProgram").hidden=old;
    $("reuseProgram").textContent=station?"切回本机并设置":usable()?"管理本机程序授权":"使用已有连接";
    $("programMode").textContent=link.direct?(link.message?"回程不可用":"SSH 直连"):old?"需要升级":shared?"高权限共享":enabled?"受限通道已开启":"受限通道未开启";
    $("programMode").className="state"+(enabled&&!link.message?" on":"");
    toggle.hidden=old||shared||link.direct;
    toggle.disabled=switching||link.busy;
    toggle.className=enabled?"danger":"primary";
    toggle.textContent=toggle.disabled?"正在切换…":enabled?"关闭受限通道":"开启受限通道";
  }
  function renderTargets(){
    const local=state.compiler?.local??(state.system==="linux"), remote=usable();
    const routes=[...(directory?.program_targets||[]),...(directory?.devices||[])];
    const key=JSON.stringify([channel()?.connection,remote,directory?.local,routes]);
    if(key===selection)return;
    // Do not silently switch a partially completed request to another computer.
    if(selection){apply.open=false;form.reset();result.hidden=true;submitted=null;}
    selection=key;
    showTerm();
    apply.hidden=!directory||(!local&&!remote);
    $("programFiles").hidden=$("programFiles").disabled=!state.file_transfers;
    if(apply.hidden)return;
    compiler.replaceChildren();
    if(remote)compiler.add(new Option("已连接 · "+directory.saved.host,"connected"));
    if(local)compiler.add(new Option("本机 · "+directory.host,"local"));
    compiler.onchange=()=>{
      const direct=compiler.value==="connected"&&channel()?.direct;
      const user=$("programUser");
      if(direct||user.readOnly)user.value=direct?channel().user:"";
      user.readOnly=!!direct;
      $("programUserTitle").textContent=direct?"SSH 登录账户":"运行程序的独立账户";
      $("programUserHint").textContent=direct?"该账户下的所有程序均可使用本次授权，包括 VS Code 内置的 Copilot。请核对账户。":
        "填 Linux 上实际运行 AI 工具的独立用户名，不填密码。不要使用工作台账户或 root。";
      const profiles=state.compiler?.profiles&&(compiler.value==="local"||channel()?.profiles);
      for(const opt of scopeInput.options){
        if(combinedScope(opt.value))opt.disabled=opt.hidden=!profiles;
      }
      if(!profiles&&combinedScope(scopeInput.value))scopeInput.value="read";
      const canCapture=state.compiler?.screen&&(compiler.value==="local"||channel()?.screen);
      $("programScreen").hidden=$("programScreen").disabled=!canCapture;
      if(!canCapture&&$("programScope").value==="screen")$("programScope").value="read";
      const canDeploy=deploymentPanel&&(compiler.value==="local"||channel()?.deploy);
      $("programDeploy").hidden=$("programDeploy").disabled=!canDeploy;
      if(!canDeploy&&$("programScope").value==="deploy")$("programScope").value="read";
      showPolicy();
      const here=new Option("本机 · "+directory.host+" · "+directory.local,"local");
      here.dataset.board=directory.local;
      target.replaceChildren(here);
      target.disabled=compiler.value==="connected";
      if(!target.disabled){
        target.replaceChildren(new Option("选择接键盘的电脑",""),here,...routes.map(t=>{
          const label=t.id.startsWith("program-")?"仅限程序":t.id.startsWith("shared-")?"共享":"服务器";
          const option=new Option(label+" · "+t.name+" · "+t.board+" · "+t.id.slice(-10),t.id);
          option.dataset.board=t.board;
          return option;
        }));
        target.value="";
      }
    };
    compiler.onchange();
  }
  function fileReview(item){
    const file=item.file, push=file.direction==="push", pending=file.state==="pending";
    const box=el("section","","programFile"+(pending?" pending":"")), head=el("div","","row");
    const account=item.user+" · "+item.source;
    const bytes=file.size||file.limit;
    const size=bytes>=1048576?(bytes/1048576).toLocaleString("zh-CN",{maximumFractionDigits:2})+" MiB · ":"";
    head.append(el("strong",push?"在键盘设备上新建文件":"从键盘设备取回文件"),
      el("span",fileStates[file.state]||file.state,"state"));
    box.append(head,el("p",push?"发送方："+account:"接收方："+account),el("code",file.path),
      el("p",(file.size?"大小：":"最多：")+size+bytes.toLocaleString("zh-CN")+" 字节 · ADB "+file.target));
    if(file.sha256)box.append(el("code","SHA-256："+file.sha256));
    if(file.purpose)box.append(el("p","程序说明（未核实）："+file.purpose));
    box.append(el("p","会话："+file.owner.split("/").pop()+" · 请求号："+file.request_id));
    if(pending){
      box.append(el("p","仅限这一次，"+new Date(file.expires*1000).toLocaleTimeString()+" 到期。"+
        (push?"不会覆盖已有文件。":"请确认文件内容可以交给该账户。")));
      const buttons=el("div","","row");
      for(const allow of [false,true]){
        const button=el("button",allow?(push?"允许新建一次":"允许取回一次"):"拒绝文件请求",allow?"primary":"danger");
        button.onclick=async()=>{
          if(station||guest||changing||item.board!==state.board)return;
          for(const b of buttons.children)b.disabled=true;
          try{
            await api(allow?"program.approve_file":"program.reject_file",
              {board:item.board,id:item.id,job:file.job_id,request_id:file.request_id});
          }catch(err){notify(err.message);}
          finally{await poll();for(const b of buttons.children)b.disabled=false;}
        };
        buttons.append(button);
      }
      box.append(buttons);
    }else if(file.state==="failed")box.append(el("p",file.error+" · "+file.code,"error"));
    return box;
  }
  function screenReview(item){
    const shot=item.screen, box=el("section","","programFile screenReview pending");
    const destination={agent:"编译端程序 / Agent，可保存文件",keyboard:"接板电脑上的申请网页",compiler:"编译端的申请网页"};
    const actions=el("div","","row");
    box.append(el("strong","允许截取键盘屏幕一次？"),
      el("p",boardLabel(item.board)+" · ADB "+shot.target+" · 编号 "+shot.id.slice(-8)),
      el("p","图片去向："+destination[shot.recipient]+(shot.project?" · "+shot.project:"")),
      el("p","原始画面将交给 "+item.source+" 的 "+item.user+" 账户处理，可能包含私人信息。"+
        (shot.recipient==="agent"?"请求号："+shot.request_id+"。":"不自动发到 AI 对话。")+
        new Date(shot.expires*1000).toLocaleTimeString()+" 前有效。"),actions);
    for(const allow of [false,true]){
      const button=el("button",allow?"允许本次截图":"拒绝截图",allow?"primary":"danger");
      button.onclick=async()=>{
        if(guest||changing||item.board!==state.home_board)return;
        for(const b of actions.children)b.disabled=true;
        try{
          await api(allow?"program.approve_screen":"program.reject_screen",{board:item.board,id:item.id,shot:shot.id});
          actions.replaceChildren(el("b",allow?"已允许一次":"已拒绝"));
          await poll();
        }catch(err){
          notify(err.message);
          for(const b of actions.children)b.disabled=false;
        }
      };
      actions.append(button);
    }
    return box;
  }
  function renderCommands(host,commands){
    const key=JSON.stringify(commands);
    if(host.dataset.key===key)return;
    host.dataset.key=key;
    host.hidden=!commands.length;
    host.replaceChildren();
    const labels={"adb.version":"查询内核版本","adb.shell":"执行 ADB 命令","adb.log":"读取设备日志",
      "adb.reboot":"重启设备","adb.push":"向设备发送文件","adb.pull":"从设备取回文件",
      "serial.open":"打开串口","serial.close":"关闭串口","serial.send":"发送串口数据","serial.exec":"执行串口命令"};
    for(const item of commands){
      const box=el("section","","programFile pending commandReview"),buttons=el("div","","row");
      const version=item.action==="adb.version"||item.action==="adb.shell"&&item.command==="uname -r";
      const hint=version?"只读取键盘的内核版本，不更改设备。":
        item.action==="adb.reboot"?"键盘屏幕将重启，当前操作会中断。":
        item.action==="adb.pull"||item.action==="adb.log"?"内容将交给上面的账户，可能包含私人信息。":
        item.action==="adb.push"?"可能覆盖设备上已有的文件。":
        item.action==="serial.open"||item.action==="serial.close"?"这会改变本机串口的连接状态。":
        "命令可能读取或改写设备数据。不清楚用途时，请先拒绝并向 AI 核实。";
      box.append(el("strong",version?"查询内核版本":labels[item.action]||item.action),
        el("p",[item.user,item.source,item.session,item.grant&&"授权 "+item.grant.slice(-8)].filter(Boolean).join(" · ")),
        el("p",boardLabel(item.board)+" · "+item.target+" · "+new Date(item.expires*1000).toLocaleTimeString()+" 前有效"),
        el("p",hint),el("code",item.command||item.detail),buttons);
      for(const yes of [false,true]){
        const button=el("button",yes?"允许这一次":"拒绝操作",yes?"primary":"danger");
        button.onclick=async()=>{
          if(guest||station||changing||item.board!==state.home_board)return;
          for(const b of buttons.children)b.disabled=true;
          try{
            await api(yes?"program.approve_command":"program.reject_command",{id:item.id,board:item.board});
          }catch(err){notify(err.message);}
          finally{await poll();}
        };
        buttons.append(button);
      }
      host.append(box);
    }
  }
  const decision=$("grantDecision"), presented=new Set();
  let reviewing=null, deciding=false, checkingResult=false;
  const scopeName=scope=>Array.from(scopeInput.options).find(opt=>opt.value===scope)?.textContent.replace("（默认）","")||"";
  function finishReview(status){
    const item=reviewing;
    reviewing=null;
    decision.close();
    item?.resolve(status);
  }
  function review(item){
    if(!item||item.status!=="pending"||!grantInTime(item)||guest||station||changing||stopped||
       item.board!==state.board||!scopeName(item.scope))return Promise.resolve("ended");
    if(reviewing)return reviewing.id===item.id?reviewing.promise:Promise.resolve("pending");
    const promise=new Promise(resolve=>{reviewing={id:item.id,resolve};});
    reviewing.promise=promise;
    presented.add(item.id);
    $("grantAccount").textContent=item.user+" @ "+item.source.split("@").pop()+" · UID "+item.uid;
    $("grantDevice").textContent=[$("board").textContent,"ADB "+(state.workspace.adb||"未绑定"),
      state.workspace.port&&"串口 "+state.workspace.port,state.workspace.rockusb&&"Rockusb "+state.workspace.rockusb].filter(Boolean).join(" · ");
    $("grantPolicy").dataset.mode=item.scope;
    $("grantPolicy").textContent=policies[item.scope]||scopeName(item.scope);
    $("grantDuration").textContent="授权时长："+termLabel(item)+(item.remembered?" · 批准后记住":" · 仅本次连接");
    $("grantReference").textContent="申请编号 "+item.id.slice(-8)+" · 只允许你认识的账户";
    $("grantAsk").hidden=item.scope!=="full";
    $("grantAllow").textContent=item.scope==="full"?"允许完全接管":"批准申请";
    $("grantError").hidden=true;
    decision.showModal();
    return promise;
  }
  async function choose(op){
    if(!reviewing||deciding||station||guest||changing||stopped)return;
    const {id}=reviewing;
    const item=state.programs.find(g=>g.id===id&&g.status==="pending"&&g.board===state.board&&grantInTime(g));
    if(!item)return finishReview("ended");
    deciding=true;
    for(const button of decision.querySelectorAll("button"))button.disabled=true;
    try{
      const reply=await api("program."+op,{id,board:item.board});
      await poll();
      if(reviewing?.id!==id)return;
      finishReview(reply.status);
      if(submitted?.id===id){apply.open=false;result.hidden=true;submitted=null;}
      if(!$("guide").open)notify(reply.status==="rejected"?"已拒绝申请，已返回结果。":"已批准 · "+scopeName(reply.scope)+"，已返回结果。");
    }catch(err){
      $("grantError").textContent=err.message;
      $("grantError").hidden=false;
    }finally{
      deciding=false;
      for(const button of decision.querySelectorAll("button"))button.disabled=false;
    }
  }
  for(const [id,op] of [["grantDeny","reject"],["grantAsk","approve_ask"],["grantAllow","approve"]]){
    $(id).onclick=event=>{if(event.detail<=1)choose(op);};
  }
  $("grantLater").onclick=()=>finishReview("pending");
  decision.oncancel=e=>{e.preventDefault();if(!deciding)finishReview("pending");};
  decision.onclose=()=>{if(!decision.open&&reviewing)finishReview("ended");};
  async function checkReply(row){
    if(checkingResult)return;
    checkingResult=true;
    try{
      const reply=await api("program.decision",{id:row.id});
      if(submitted!==row||!dialog.open||reply.status==="pending")return;
      row.status=reply.status;
      $("programHelp").textContent=reply.status==="active"?"接板人已批准 · "+scopeName(reply.scope):
        reply.status==="rejected"?"接板人已拒绝申请，未授予权限。":"申请已失效，请重新核对连接。";
      $("copyProgram").hidden=$("programArgs").hidden=reply.status!=="active";
      if(reply.status==="active")row.scope=reply.scope;
    }catch{if(submitted===row)$("programHelp").textContent="尚未收到授权结果，正在重新核对…";}
    finally{checkingResult=false;}
  }
  function render(){
    const rows=state.programs||[], count=state.home_programs||0, alert=$("programAlert");
    const commands=state.command_reviews||[];
    if(reviewing&&!deciding){
      const row=rows.find(g=>g.id===reviewing.id);
      if(!row||row.status!=="pending"||!grantInTime(row)||station||changing)finishReview(row?.status==="active"?"active":"ended");
    }
    if(!reviewing&&!station&&!guest&&!document.hidden&&!document.body.classList.contains("locked")&&!document.querySelector("dialog[open]:not(#programDialog)")&&!$("programSubmit").disabled){
      const incoming=rows.find(g=>g.status==="pending"&&!presented.has(g.id)&&grantInTime(g));
      if(incoming)review(incoming);
    }
    if(dialog.open&&submitted?.awaiting&&submitted.status==="pending")checkReply(submitted);
    renderCommands($("commandReviews"),commands);
    renderCommands($("pairedReviews"),commands.filter(item=>!item.source));
    alert.hidden=!count;
    const pendingFiles=rows.filter(item=>item.file?.state==="pending").length;
    alert.textContent=station?"本机有 "+count+" 个程序申请 · 切回本机":
      commands.length?"核对设备操作 · "+count:
      rows.some(item=>item.deployment?.state==="pending")?"核对应用方案 · "+count:
      rows.some(item=>item.screen?.state==="pending")?"核对截图申请 · "+count:
      pendingFiles===count?"核对文件申请 · "+count:"核对程序申请 · "+count;
    $("remote").classList.toggle("needsReview",!!count);
    renderConnectionChoice();
    if(!dialog.open)return;
    renderTargets();
    const saved=state.saved_programs||[];
    const route=compilerPanel.setup?.().view;
    const list=$("programRows"), key=JSON.stringify([rows,saved,route?.account?.id,route?.account?.projects?.length]);
    if(list.dataset.key===key)return;
    list.dataset.key=key;
    $("manualProgramCopy").hidden=true;
    list.replaceChildren();
    $("programRevokeHint").hidden=!rows.length;
    if(!rows.length&&!saved.length)list.append(el("p","暂无程序申请或有效授权。"));
    for(const item of [...rows,...saved]){
      const pending=item.status==="pending", offline=item.status==="saved";
      const card=el("section","",offline?"linkState savedGrant":"linkState"), actions=el("div","","row");
      card.dataset.grant=item.id;
      card.tabIndex=-1;
      const scope={...policies,version:item.used?"内核版本已查询 · 不可再次查询":"另允许查询一次内核版本（uname -r）",
        screen:"允许申请实机截图。每张单独确认，画面会交给编译账户处理；批准程序不会立即取图。",
        deploy:"仅允许读取应用选项、预检和提交方案。安装、回滚和启动均须你另行确认，不会自动信任软件源。",
        propose:"另允许上传固件并提交方案，每次写入仍需你确认",
        files:"只允许提出文件申请。每次取回或新建文件都要再确认，不开放其他目录。"}[item.scope];
      const bindings=["adb","port","rockusb","fastboot"].filter(k=>state.workspace[k])
        .map(k=>(k==="port"?"串口":k.toUpperCase())+" "+state.workspace[k]);
      const status=offline?"已记住 · 当前未接入":pending?"待确认":item.notified?"已收到程序图文":
        item.verified?"程序回连已验证":item.restored?"已恢复授权 · 请使用新入口":"已批准 · 等待程序验证";
      const policy=el("b",scope||"此版本不支持该权限，请升级工作台",combinedScope(item.scope)?"policyNote":"");
      policy.dataset.mode=item.scope;
      card.append(el("strong",item.user+"（UID "+item.uid+"） · "+item.source),
        el("p","本机设备："+boardLabel(item.board)+" · "+item.board),
        el("p",bindings.join(" / ")||"暂无设备绑定，换绑后需重新申请"),
        policy,el("p",status),el("p","授权时长："+termLabel(item)+
          (!offline&&item.remembered?(pending?" · 批准后记住":" · 已记住"):item.remembered===false?" · 仅本次连接":""),"grantTerm"));
      if(!offline)card.append(el("code","申请编号："+item.id));
      const decide=(op,label,style)=>{
        const button=el("button",label,style);
        button.onclick=async()=>{
          if(station||guest||changing||item.board!==state.board)return;
          for(const b of actions.children)b.disabled=true;
          try{
            const id=op==="revoke"&&item.approval_id?item.approval_id:item.id;
            await api("program."+op,{board:item.board,id});
            if(submitted?.id===item.id){apply.open=false;result.hidden=true;submitted=null;}
            notify(op==="revoke"?(pending?"已拒绝申请":"已撤销程序授权"):op==="approve_ask"?"已批准 · 每次询问":"已批准程序申请");
          }catch(e){notify(e.message);}
          finally{await poll();for(const b of actions.children)b.disabled=false;}
        };
        actions.append(button);
      };
      if(pending){
        const button=el("button","查看授权申请","primary");
        button.onclick=()=>review(item);
        actions.append(button);
      }else decide("revoke","撤销授权","danger");
      if(offline){card.append(actions);list.append(card);continue;}
      if(!pending&&combinedScope(item.scope)){
        const mode=item.scope==="full"?"ask":"full";
        const change=el("button",mode==="ask"?"改为每次询问":"切换为完全接管");
        change.onclick=async()=>{
          if(station||guest||changing||item.board!==state.board)return;
          if(mode==="full"&&!confirm(item.user+" · "+item.source+"\n"+policies.full))return;
          change.disabled=true;
          try{
            await api("program.mode",{board:item.board,id:item.id,from:item.scope,mode});
            notify("授权模式已更新，到期时间不变");
          }catch(err){notify(err.message);}
          finally{await poll();change.disabled=false;}
        };
        actions.append(change);
      }
      if(!pending&&item.handle){
        if(item.direct){
          const project=el("button","接入已有工程","primary");
          project.onclick=()=>{dialog.close();compilerPanel.openDirect(item);};
          actions.append(project);
        }
        const copy=el("button",copilot.setupLabel(item,route),item.direct?"":"primary");
        copy.onclick=()=>copyInstructions(item).catch(err=>notify(err.message));
        actions.append(copy);
      }
      card.append(actions);
      if(item.file)card.append(fileReview(item));
      if(item.screen?.state==="pending")card.append(screenReview(item));
      if(item.deployment&&deploymentPanel)card.append(deploymentPanel.card(item.deployment,item));
      list.append(card);
    }
  }
  function open(route, requestedScope=""){
    if(guest||changing)return;
    if(station)return chooseStation("",true);
    $("stations").close();
    $("connection").close();
    $("manualProgramCopy").hidden=true;
    selection="";submitted=null;apply.open=false;
    form.reset();result.hidden=true;showPolicy();
    dialog.showModal();
    render();
    if(channel()?.direct&&!state.programs?.some(item=>item.direct))apply.open=true;
    // Reuse an explicit choice only while the same route is still present.
    // No account, scope or approval is carried over from the inspection panel.
    if(route?.source&&route.board&&!apply.hidden){
      if(route.connected&&route.connection!==channel()?.connection)return;
      const source=route.source.id, id=route.connected?"local":route.board.id;
      if(!Array.from(compiler.options).some(option=>option.value===source))return;
      compiler.value=source;
      compiler.onchange();
      if(Array.from(target.options).some(option=>option.value===id&&option.dataset.board===route.board.board)){
        target.value=id;
        apply.open=!!requestedScope||!route.board.grants.length;
        if((requestedScope==="screen"&&!$("programScreen").disabled)||(requestedScope==="deploy"&&!$("programDeploy").disabled)){
          $("programScope").value=requestedScope;
          showPolicy();
          $("programUser").focus();
        }
      }
    }
  }
  $("programAccess").onclick=$("reuseProgram").onclick=open;
  $("programAlert").onclick=()=>{
    if(homeView.active&&setupFlow.pending())setupFlow.open(2);
    else open();
  };
  toggle.onclick=async()=>{
    const link=channel();
    if(!link||switching||guest||station)return;
    const enabled=link.mode==="off";
    if(!enabled&&!confirm("关闭受限通道？当前入口和待审方案将失效。已记住的批准会保留；要永久停止访问，请撤销授权。"))return;
    switching=true;render();
    try{
      await api("station.program",{connection:link.connection,enabled});
      await refreshStations();
      if(enabled&&channel()?.mode==="program"&&dialog.open){
        apply.open=true;
        $("programUser").focus();
      }
      if(!enabled)notify("受限通道已关闭");
    }catch(err){notify(err.message);await refreshStations();}
    finally{switching=false;await poll();render();}
  };
  form.oninput=()=>{result.hidden=true;submitted=null;};
  form.onsubmit=async e=>{
    e.preventDefault();
    if(station||guest||changing||switching||$("programSubmit").disabled)return;
    const choice=target.selectedOptions[0], user=$("programUser").value.trim(), key=selection;
    const remote=compiler.value==="connected";
    const params={board:choice.dataset.board,user,scope:scopeInput.value,minutes:Number(term.value)};
    if(remote)params.connection=channel()?.connection;else params.target=choice.value;
    $("programSubmit").disabled=true;
    result.hidden=true;
    try{
      const row=await api(remote?"program.request_connected":"program.request",params);
      if(!dialog.open||selection!==key)return;
      submitted=row;
      const localReview=remote||choice.value==="local";
      // When the reviewer is here, the approved card owns the handoff.
      // A different workstation can only show the public request parameters.
      row.awaiting=!localReview;
      $("programArgs").hidden=!localReview&&row.status==="pending";
      $("copyProgram").hidden=localReview||row.status==="pending";
      $("programHelp").textContent=row.restored?"已恢复原批准，旧入口已失效。":
        "已发往 "+choice.textContent+"。请在接板端核对申请 "+row.id+"，批准后将说明交给 "+user+" 账户的 AI 工具。";
      $("programArgs").textContent=row.direct?"可从已批准的账户接入工程或复制新入口给 VS Code 内置 Copilot。":
        "--program "+row.handle+" --board="+row.board;
      result.hidden=false;
      await poll();
      if(localReview&&dialog.open&&submitted===row){
        if(row.status==="pending")await review(state.programs.find(item=>item.id===row.id));
        const card=Array.from($("programRows").children).find(item=>item.dataset.grant===row.id);
        card?.focus({preventScroll:true});
        card?.scrollIntoView({block:"center"});
      }
    }catch(err){notify(err.message);}
    finally{$("programSubmit").disabled=false;}
  };
  async function copyInstructions(item){
    if(!item||!grantInTime(item))throw new Error("申请已过期，请重新申请");
    const message=copilot.setup(item,compilerPanel.setup?.().view);
    if(!message)throw new Error("授权或设备信息已变化，请重新核对。");
    try{
      await navigator.clipboard.writeText(message);
      $("manualProgramCopy").hidden=true;
      notify(item.direct?"已复制，请粘贴到 VS Code 内置 Copilot。":"已复制，请粘贴到编译端使用的 AI 工具");
    }catch{
      $("manualProgramCopy").hidden=false;
      $("programText").value=message;
      $("programText").focus();
      $("programText").select();
    }
  }
  action("copyProgram",()=>copyInstructions(submitted));
  action("downloadProgram",async()=>save(await api("program.client"),"rkctl-remote.py"));
  return {render,open,activity,fileStates,screenReview,policies,termLabel,review};
})();

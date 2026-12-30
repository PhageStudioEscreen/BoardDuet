"use strict";

// Keep pixels and the private request key in the initiating tab only. Poll
// while explicitly pending; never replay an ambiguous or failed capture.
function screenPanel(dialog, render, errors){
  const panel=$("screenPanel"), status=$("screenStatus"), review=$("screenReview"), image=$("screenImage");
  let running=null, url="", route=null, message="", failed=false;
  const existing=()=>route?.board?.grants.filter(g=>(combinedScope(g.scope)||g.scope==="screen")&&g.status==="active")||[];
  function cancel(job){
    if(job&&!stopped&&!$("login").open)api("pgs.screen",{...job.params,step:"cancel"}).catch(()=>{});
  }
  function clear(){
    cancel(running);
    running=null;message="";failed=false;
    if(url)URL.revokeObjectURL(url);
    url="";
    image.removeAttribute("src");
    image.hidden=$("screenSave").hidden=review.hidden=true;
    review.replaceChildren();
    delete review.dataset.shot;
    status.textContent="";
  }
  dialog.addEventListener("close",clear);
  function update(view,last,checking){
    route=view;
    const {account,runner,board}=view;
    const full=account?.scope==="full";
    const enabled=state.compiler?.screen&&(combinedScope(account?.scope)||account?.scope==="screen")&&account.status==="active";
    const reuse=existing().length;
    $("screenAccess").textContent=reuse?"选择已有截图授权":"仅申请截图";
    $("screenAccess").hidden=!state.compiler?.screen||!board||combinedScope(account?.scope)||account?.scope==="screen"||(!reuse&&!!station)||
      view.connected&&!directory.program_link?.screen;
    panel.hidden=!enabled;
    if(!enabled)return;
    $("screenStart").textContent=full?"立即截图":"申请一次截图";
    $("screenCancel").textContent=full?"停止等待":"取消申请";
    $("screenStart").disabled=checking||!runner||!last?.screen||last.code!=="OK";
    $("screenStart").hidden=!!running;
    $("screenCancel").hidden=!running;
    status.classList.toggle("error",failed);
    status.textContent=message||(!runner?"请先接入项目。":last?.code!=="OK"?"先检查设备状态，再申请截图。":
      !last.screen?"当前客户端或 PGS CLI 不支持截图，请更新后重新接入。":
      full?"完全接管中：立即读取键盘画面，交给编译账户处理，不再询问。":
        "接板人每次确认后，编译账户会处理一帧画面。只在这里预览，不自动发送给 AI。");
    const shot=account.screen;
    review.hidden=!(running?.id&&shot?.id===running.id&&shot.state==="pending");
    if(!review.hidden&&review.dataset.shot!==shot.id){
      review.replaceChildren(programAccess.screenReview(account));
      review.dataset.shot=shot.id;
      review.scrollIntoView({block:"nearest"});
    }
  }
  $("screenAccess").onclick=()=>{
    const grants=existing();
    if(!grants.length){dialog.close();programAccess.open(route,"screen");return;}
    const select=$("pgsGrant");
    if(grants.length===1){
      select.value=grants[0].id;
      select.dispatchEvent(new Event("change"));
    }else notify("请选择与本次任务对应的截图授权");
    select.focus();
  };
  $("screenCancel").onclick=()=>{clear();message="已停止等待，不会显示本次画面。";render();};
  $("screenSave").onclick=()=>{
    if(!url)return;
    const a=el("a");a.href=url;a.download="ESCREEN-"+Date.now()+".png";a.click();
  };
  $("screenStart").onclick=async()=>{
    if(running||$("screenStart").disabled)return;
    clear();
    const {source,connected,connection,board,account,runner}=route;
    const params={compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,
      project:runner.id,request_id:crypto.randomUUID().replaceAll("-","")};
    if(combinedScope(account.scope))params.policy=account.scope;
    const job=running={params};
    message="正在申请一次截图…";render();
    try{
      const reply=await api("pgs.screen",{...params,step:"request"});
      if(job!==running){cancel(job);return;}
      job.id=reply.id;
      let immediate=reply.state==="approved";
      message=immediate?"正在读取键盘画面…":
        (connected||board.id==="local"?"请在本机核对下方的截图申请":"请在接键盘的电脑上点「核对截图申请」")+" · "+job.id.slice(-8);
      render();
      while(job===running){
        if(!immediate)await new Promise(resolve=>setTimeout(resolve,1000));
        immediate=false;
        if(job!==running||!dialog.open)return;
        let result;
        try{result=await api("pgs.screen",{...params,step:"capture"});}
        catch(err){
          // The broker rejected this poll before dispatch. Do not cancel a
          // previously approved request while another check holds the worker.
          if(err.code==="CHECK_BUSY")continue;
          throw err;
        }
        if(job!==running||!dialog.open)return;
        if(result.id!==job.id||result.request_id!==params.request_id)throw new Error();
        if(result.state==="pending")continue;
        const shot=result.screenshot;
        if(result.state!=="delivered"||shot.request_id!==params.request_id)throw new Error();
        const bytes=Uint8Array.from(atob(shot.png),c=>c.charCodeAt(0));
        url=URL.createObjectURL(new Blob([bytes],{type:"image/png"}));
        image.src=url;
        await image.decode();
        if(job!==running||!dialog.open)return;
        if(image.naturalWidth!==536||image.naturalHeight!==240)throw new Error();
        image.hidden=$("screenSave").hidden=false;
        message="PGS CLI 返回 · 536 × 240 · "+new Date().toLocaleTimeString()+" 收到 · 关闭后清除";
        running=null;
        render();image.scrollIntoView({block:"nearest"});
      }
    }catch(err){
      if(job!==running)return;
      clear();failed=true;
      message=errors[err.code]||"未取得可核对的新画面，请检查连接与授权，未自动重试。";
      render();
    }
  };
  return {clear,update,get busy(){return !!running;}};
}

// This selection belongs only to the PGS panel, never to terminal input, firmware
// or the private inbox. Keep IDs in this tab's memory and drop stale results.
export default (()=>{
  const dialog=$("pgsDialog"), compiler=$("pgsCompiler"), target=$("pgsTarget");
  const grant=$("pgsGrant"), project=$("pgsProject");
  const scopes={full:"完全接管",ask:"每次询问",read:"只读",version:"单次版本",files:"逐笔文件",propose:"仅方案",screen:"逐次截图",deploy:"单应用部署"};
  const platforms={win32:"Windows",linux:"Linux",darwin:"macOS"};
  const sdkStates={
    OK:"已就绪",SDK_MISSING:"未找到 SDK",TOOLCHAIN_MISSING:"缺少交叉编译工具",
    WRONG_ARCH:"编译器架构不匹配",SYSROOT_MISMATCH:"工具链与 SDK 不匹配",
    CMAKE_INCOMPATIBLE:"CMake 版本不兼容",SUBMODULE_MISSING:"项目依赖不完整",
    HOST_TOOL_MISSING:"缺少主机工具",PROJECT_INCOMPLETE:"工程不完整",
    SDK_PROBE_FAILED:"无法检测编译环境",TIMEOUT:"检测超时",NOT_CHECKED:"未检查"
  };
  const errors={
    SCREEN_REJECTED:"接板人已拒绝，本次没有截图。",
    SCREEN_BUSY:"还有一条截图申请等待处理，请先在接板电脑核对。",
    SCREEN_EXPIRED:"截图申请已过期、取消或使用过，请重新申请。",
    FRAME_UNAVAILABLE:"未读取到显示层。请检查屏幕是否亮起，固件是否支持 Python 3 和 DRM。",
    FRAME_PERMISSION:"设备不允许读取显示帧。请核对固件支持，不要改用管理员或放开终端。",
    FRAME_MODE:"该显示模式暂不支持。仅支持 ESCREEN 1.91‘ 单层全屏。",
    FRAME_BUSY:"画面正在切换，请等画面稳定后重新申请。",
    FRAME_LAYERS:"屏幕有多个显示层，未返回不完整的画面。",
    FRAME_HASH:"显示帧校验不一致，已丢弃。",
    FRAME_SIZE:"画面数据不完整，已丢弃。",
    CLI_MISSING:"项目目录中没有 tools/escreen，请在正确的 EScreen 工程根目录重新接入。",
    CLI_INCOMPATIBLE:"PGS CLI 版本不兼容，请更新编译端 EScreen 工程。",
    CLIENT_INCOMPATIBLE:"请更新独立账户的单文件客户端，不需要重新配对。",
    CLIENT_MISSING:"编译账户缺少单文件客户端。请在本机程序授权中下载新版。",
    WORKSTATION_INCOMPATIBLE:"请更新并重启两端工作台，再重新申请。",
    NOT_BOUND:"接板端尚未绑定 ADB，请先在接键盘的电脑上检测并绑定。",
    ADB_OFFLINE:"设备离线。请检查键盘 USB 数据线及 VIA 的 USB HUB 开关。",
    ADB_UNAUTHORIZED:"请在设备端确认 USB 调试授权。",
    ADB_DETECTION_FAILED:"接板端无法检测 ADB，请检查驱动、USB 权限和设备工具。",
    DEVICE_BUSY:"设备正在执行其他操作，请稍后检查。",
    CHECK_BUSY:"另一处正在检查这个项目，请稍后再试。",
    WRONG_STATION:"项目接入的电脑与所选接板电脑不同，请重新核对程序授权。",
    WRONG_BOARD:"接板电脑上的设备已改变，请核对绑定并重新申请授权。",
    WRONG_ACCOUNT:"请让获准的独立 Linux 账户重新接入项目。",
    TARGET_MISMATCH:"无法唯一确认已绑定的设备，请在接板电脑上重新检测。",
    TARGET_CHANGED:"检查期间设备或授权已改变，请确认接板电脑和设备绑定。",
    UNVERIFIED_DEVICE:"没有收到对应的设备检测结果，请核对项目并重新接入。",
    BAD_REPLY:"项目返回的检查结果无法核对，请检查两端软件版本。",
    CLI_FAILED:"编译端检查失败，请在项目中核对 PGS CLI。",
    PROJECT_OFFLINE:"原项目已停止。重新接入后请再次选择。",
    GRANT_EXPIRED:"授权已结束。请重新申请并在接板端确认。",
    PENDING_APPROVAL:"请先在接键盘的电脑上批准程序申请。",
    DENIED:"没有相应的程序授权，请核对账户和范围。",
    STATION_OFFLINE:"原接板端已断开。不会自动换到其他电脑。",
    SOURCE_CHANGED:"编译端连接已改变，请重新选择。",
    UPGRADE_REQUIRED:"请先升级并重启两端工作台。",
    TIMEOUT:"检查超时，请检查编译端和项目进程。"
  };
  let catalog=[], current="", wanted={}, revision=0, reading=false, checking=false;
  let last=null, failure="", next=0, view=null;
  let attaching=false, autoCheck=null;
  const shots=screenPanel(dialog,render,errors);
  const link=()=>directory?.program_link;
  const sftpOnly=()=>state.firmware_sources?.some(s=>s.phase==="online"&&s.id!=="station");
  function choices(input,rows,empty,missing){
    const key=input.id;
    if(!wanted[key]&&rows.length===1)wanted[key]=rows[0].id;
    const chosen=rows.find(r=>r.id===wanted[key]);
    const placeholder=wanted[key]?missing:rows.length?"请选择":empty;
    const signature=JSON.stringify([wanted[key],placeholder,rows.map(r=>[r.id,r.label])]);
    if(input.dataset.items!==signature){
      const options=rows.map(row=>new Option(row.label,row.id));
      if(!chosen)options.unshift(new Option(placeholder,""));
      input.replaceChildren(...options);
      input.dataset.items=signature;
      input.value=chosen?.id||"";
      input.title=chosen?.label||placeholder;
    }
    input.disabled=!rows.length;
    return chosen;
  }
  function discard(){
    deploymentPanel?.clear();
    shots.clear();
    last=null;revision++;
    $("projectFolder").value="";
    $("pgsManual").hidden=true;
    $("pgsText").value="";
  }
  function change(input){
    const keys=[compiler,target,grant,project], pos=keys.indexOf(input);
    for(const item of keys.slice(pos))delete wanted[item.id];
    if(input.value)wanted[input.id]=input.value;
    discard();
    if(input===compiler){current="";next=0;}
    render();
  }
  for(const input of [compiler,target,grant,project])input.onchange=()=>change(input);
  function selection(){
    const sources=[];
    if(link())sources.push({id:"connected",label:"已连接 · "+directory.saved.host});
    if(state.compiler.local)sources.push({id:"local",label:"本机 · "+directory.host});
    const source=choices(compiler,sources,"未连接编译端","原编译端已断开");
    const connected=source?.id==="connected";
    const connection=connected?link().connection:"";
    const key=JSON.stringify([source?.id,connection,connected?link().mode:""]);
    if(current!==key){
      catalog=[];current=key;failure="";discard();next=0;
    }
    const mode=connected?link().mode:"";
    const available=!!source&&(!connected||(link().pgs&&["shared","program"].includes(mode)));
    const board=choices(target,catalog.map(t=>{
      const kind=t.id==="local"?"本机":t.id.startsWith("program-")?"受限":t.id.startsWith("shared-")?"共享":"服务器";
      const short=(connected||t.id==="local"?"本机键盘":t.name)+" · "+boardLabel(t.board);
      const label=connected||t.id==="local"?short:kind+" · "+t.id.slice(-8)+" · "+short;
      return {...t,short,label};
    }),!source?"先选择编译端":connected?"本机键盘 · 未开放":"暂无接板电脑","原接板端已失效");
    const grants=board?.grants.filter(g=>g.board===board.board&&g.target===board.id)||[];
    const account=choices(grant,grants.map(g=>{
      const short=g.user+" · "+(g.status==="pending"?"待批准":g.status==="active"?scopes[g.scope]:"需升级");
      return {...g,short,label:short+" · "+g.id.slice(-8)};
    }),
      "尚未授权","原授权已结束");
    const runner=choices(project,(account?.projects||[]).map(p=>({...p,label:p.name})),
      "项目未接入","原项目已退出");
    const id=JSON.stringify([key,board?.id,board?.board,account?.id,account?.status,account?.scope,runner?.id]);
    if(view&&id!==view.id)discard();
    return {source,connected,connection,mode,available,board,account,runner,id};
  }
  async function refresh(){
    if(reading||!view?.available||guest||stopped||lost||changing||$("login").open||!$("online").classList.contains("on"))return;
    reading=true;
    const key=current, version=revision, selected=view;
    try{
      const reply=await api("pgs.list",{compiler:selected.source.id,connection:selected.connection});
      if(key!==current||version!==revision||stopped||changing||$("login").open)return;
      catalog=reply.targets;
      failure="";
    }catch(err){
      if(key===current&&version===revision){catalog=[];last=null;failure=err.code||"OFFLINE";}
    }finally{
      reading=false;next=Date.now()+(dialog.open?1600:4500);
      render();
    }
  }
  function describe(){
    const {source,connected,mode,board,account,runner}=view;
    if(!$("online").classList.contains("on"))return ["工作台已断开","恢复连接后，请重新核对设备和授权。"];
    if(!source&&compiler.options.length>1&&!wanted[compiler.id])return ["请选择编译端","选择 EScreen 项目和 PGS CLI 所在的 Linux 电脑。"];
    if(!source)return [wanted[compiler.id]?"编译端已断开":sftpOnly()?"只有文件连接":"未连接编译端",
      sftpOnly()?"SFTP 只能读取固件。请直连 Linux 编译机，或继续使用独立硬件工具。":"请通过 SSH 直连 Linux 编译机，或连接已有工作台。只用终端或烧录时不需要编译端。"];
    if(connected&&(!link()?.pgs||mode==="unsupported"))return ["工作台版本不兼容",errors.UPGRADE_REQUIRED];
    if(connected&&mode==="off")return ["未开启受限通道","已有 SSH 连接。请在本机程序授权中开启受限通道，无需勾选高权限共享。"];
    if(failure)return ["无法读取编译端",errors[failure]||"请刷新连接，重新核对编译电脑。"];
    if(!board)return [wanted[target.id]?"接板端已断开":reading?"正在读取项目…":"请选择接板电脑","选择实际接键盘的电脑，不要只凭板卡别名判断。"];
    if(!account)return [wanted[grant.id]?"授权已失效":board.grants.length?"请选择程序授权":"尚未授权",
      connected&&link()?.direct?"请选择授权模式，批准后 SSH 账户下的程序才可访问本机键盘。":
        "为独立 Linux 账户选择授权模式。完全接管无需反复确认；每次询问会在操作前等你决定。"];
    if(account.status==="pending")return ["等待接板人批准",errors.PENDING_APPROVAL];
    if(account.status!=="active")return ["授权版本不兼容",errors.UPGRADE_REQUIRED];
    if(!runner)return [wanted[project.id]?"原项目已退出":account.projects.length?"请选择项目":"项目尚未接入",
      account.projects.length?"请核对项目名称，重新选择后再检查。":account.direct?
        "选择已有工程，或者直接复制命令给 VS Code 内置 Copilot。无需在编译机启动工作台。":
        "点击「复制接入说明给 AI」，让编译账户从可信的 EScreen 工程根目录接入项目。"];
    if(checking)return ["正在检查…","正在核对 CLI、交叉编译环境和已绑定的设备，不消耗单次版本授权。"];
    if(!last)return ["项目已接入，待检查","项目进程在线不代表键盘在线。点击「检查设备状态」进行只读检测。"];
    if(last.code!=="OK")return ["检查未通过",errors[last.code]||"无法确认所选项目、设备或授权，请核对后重新检查。"];
    if(combinedScope(account.scope))return ["设备在线 · "+scopes[account.scope],account.scope==="full"?
      "该账户可以直接控制设备。截图、文件及单应用操作无需再次确认。":"同一账户可使用截图、文件和部署。敏感操作逐次确认。"];
    if(account.scope==="deploy")return ["设备在线", "本次已匹配 ADB 绑定。安装、回滚和启动结果见下方「单应用部署」。"];
    return last.sdk==="OK"?["编译环境和设备已验证","本次已匹配实际 ADB 绑定。未执行编译、安装或写入。"]:
      ["设备在线，编译环境未就绪","可以核对设备，但编译还需要可用的 SDK、交叉工具链和项目依赖。"];
  }
  function summary(){
    if(!view)return null;
    return {status:describe()[0],good:last?.code==="OK"&&last.sdk==="OK",
      detail:[view.source?.label||"未选编译端",view.runner?.name||"未接入项目",view.board?.short||"未选接板电脑",
        view.account?.short||"未授权"].join(" / ")};
  }
  function render(){
    if(guest||stopped||changing||lost||!directory||!state.compiler||$("login").open)return;
    view=selection();
    if(last&&Date.now()-last.time>30000)last=null;
    if(view.available&&Date.now()>=next&&(dialog.open||homeView.active||$("healthDialog").open))refresh();
    const {source,connected,board,account,runner}=view;
    const [title,hint]=describe(), good=last?.code==="OK";
    const name=source?(connected?directory.saved.host.split("@").pop():"本机 Linux"):
      compiler.options.length>1?"请选择":sftpOnly()?"仅 SFTP":"未连接";
    $("pgsRoute").hidden=!homeView.active;
    $("pgsHomeCompiler").textContent=name+(runner?" · "+runner.name:"")+(last?.version?" · v"+last.version:"");
    const device=good?"ADB 在线":last?.code==="ADB_OFFLINE"?"ADB 离线":"";
    $("pgsHomeTarget").textContent=device?(connected||board.id==="local"?"本机键盘":board.name)+" · "+device:
      board?.short||(connected?"本机键盘":"待选择");
    $("pgsHomeGrant").textContent=account?.short||"未授权";
    $("pgsOpenLabel").textContent=checking?"正在检查…":!last?"配置与检查":!good?"检查未通过":
      last.sdk==="OK"?"检查通过":last.sdk==="SDK_MISSING"?"缺少 SDK":"环境待配置";
    $("pgsRoute").dataset.tone=$("pgsReport").dataset.tone=good&&last.sdk==="OK"?"ok":last?"warn":"";
    $("pgsSummary").textContent=title;
    $("pgsHint").textContent=hint;
    $("pgsTime").textContent=last?new Date(last.time).toLocaleTimeString()+" 检查":"";
    $("pgsCli").textContent=last?.version?"v"+last.version:last?.code==="CLI_MISSING"?"未找到":last?.code==="CLI_INCOMPATIBLE"?"版本不兼容":"未检查";
    $("pgsSdk").textContent=sdkStates[last?.sdk]||"未检查";
    $("pgsDevice").textContent=good?(platforms[last.system]||last.system)+" · ADB 在线":last?.code==="ADB_OFFLINE"?"离线":"未确认";
    shots.update(view,last,checking);
    deploymentPanel?.update(view,last,checking);
    $("pgsCheck").disabled=checking||shots.busy||deploymentPanel?.busy||!runner||account.status!=="active";
    $("pgsCheck").textContent=checking?"正在检查…":"检查设备状态";
    $("pgsConnect").textContent=connected?"管理 SSH 连接":"连接编译机";
    $("pgsAuthorize").hidden=!source;
    $("pgsAuthorize").textContent=station?"切回本机管理授权":board&&!board.grants.length?"申请程序授权":"管理程序授权";
    $("pgsCopy").hidden=account?.status!=="active";
    $("pgsCopy").textContent=account?.direct?"复制给 Copilot":"复制接入说明给 AI";
    $("directProject").hidden=!(account?.direct&&account.status==="active")||!!runner;
    $("attachProject").disabled=attaching||!$("projectFolder").value.trim();
    $("attachProject").textContent=attaching?"正在接入…":"接入并检查";
    if(autoCheck&&runner?.id===autoCheck&&dialog.open){
      autoCheck=null;$("pgsCheck").click();
    }
    $("pgsStation").hidden=$("pgsHealth").hidden=false;
    $("pgsStationLabel").textContent="编译与设备 · "+title;
  }
  function open(){
    $("stations").close();$("healthDialog").close();
    dialog.showModal();
    next=0;render();
  }
  function offline(){
    catalog=[];next=0;discard();
    if(lost){$("pgsStation").hidden=true;return;}
    render();
  }
  $("pgsOpen").onclick=$("pgsStation").onclick=$("pgsHealth").onclick=open;
  function openDirect(item){
    wanted={[compiler.id]:"connected",[target.id]:item.target,[grant.id]:item.id};
    current="";open();
  }
  dialog.addEventListener("close",()=>{autoCheck=null;});
  $("projectFolder").oninput=()=>{$("attachProject").disabled=attaching||!$("projectFolder").value.trim();};
  action("attachProject",async()=>{
    const {account,board,connection,source}=view, folder=$("projectFolder").value.trim(), version=revision;
    if(!account?.direct||attaching||!folder||connection!==link()?.connection)return;
    if(!confirm("将在 "+directory.saved.host+" 的 "+account.user+" 账户下运行此工程的 PGS CLI，确认信任？\n"+folder))return;
    attaching=true;render();
    try{
      const result=await api("pgs.attach",{compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,folder});
      if(version!==revision||!dialog.open)return;
      wanted[project.id]=autoCheck=result.project;
      next=0;
    }finally{attaching=false;render();}
  });
  $("pgsAuthorize").onclick=()=>{dialog.close();programAccess.open(view);};
  $("pgsConnect").onclick=()=>{dialog.close();$("remote").click();};
  action("pgsRefresh",async()=>{await refreshStations();next=0;render();});
  function instructions(g){
    if(g.direct){
      if(!/^\d{1,10}:[a-f0-9]{32}$/.test(g.handle))throw new Error("请重新核对申请编号");
      const entry="python3 -I -B /tmp/boardduet-"+g.handle.replace(":","-")+"/run.py";
      return "请在 VS Code 当前可信的 EScreen 工程根目录开发，确认远程终端使用 Linux 账户 "+g.user+"。本次 BoardDuet 临时入口已绑定 "+g.board+"。\n"+
        "先核对授权和设备：\n"+entry+" hardware doctor --json\n"+entry+" device status --json\n"+
        "device 后接 PGS CLI 设备子命令；hardware 后接 BoardDuet 硬件命令（串口、ADB、notify 等）。无需再填站点或授权参数。\n"+
        "构建沿用工程的 tools/escreen。暂存不代表安装；只看方案用 device deploy-plan，完全接管时提交部署会直接执行。\n"+
        "仅执行我指定的任务。状态以 doctor 为准，授权过期或断线就停止，不回退到原配对或本机 ADB。写入结果不明只查原请求。";
    }
    return "如需从网页检查设备，请以已获授权的独立 Linux 账户 "+g.user+" 在可信 EScreen 工程根目录运行并保持：\n"+
      "rkctl-remote web serve --program "+g.handle+" --board="+g.board+" --project EScreen\n"+
      "需要 Python 3.10+ 和客户端 web=1。不使用管理账户、不改权限。\n"+
      (combinedScope(g.scope)?"授权模式："+scopes[g.scope]+"，以 doctor 返回的实际权限为准。同一入口用于调试、文件、截图与应用部署，请用支持 profiles=1 的客户端和 PGS CLI 0.4.0 或更新版本。只执行我指定的任务。\n":"只接入项目，不自行写入。\n")+
      (g.scope==="screen"?"截图还需客户端 screen=1 和 tools/escreen 支持 device screenshot。仅保持网页入口，不自行取图，每张由接板人确认。\n":
        g.scope==="deploy"?"需要 deploy=1 和 tools/escreen device deploy-list。请只接入项目，操作由我选择并逐次确认。不要添加密钥、直接安装或自动重试。\n":"");
  }
  $("pgsCopy").onclick=async()=>{
    const g=view.account, version=revision;
    if(!g||g.status!=="active"||!/^\d{1,10}:[a-f0-9]{32}$/.test(g.handle)||!/^[-_a-zA-Z0-9]{1,64}$/.test(g.board))return;
    const text=g.direct?instructions(g):"请接入 BoardDuet 网页。先确认 rkctl-remote capabilities --json 中 web=1；若不支持，请用授权窗口下载的新版单文件脚本 python3 rkctl-remote.py 替代，不覆盖原配对。\n"+instructions(g);
    try{await navigator.clipboard.writeText(text);notify(g.direct?"已复制，请粘贴到 VS Code 内置 Copilot。":"已复制，请粘贴到编译账户使用的 AI 工具");}
    catch{
      if(revision!==version||!dialog.open)return;
      $("pgsManual").hidden=false;$("pgsText").value=text;$("pgsText").select();
    }
  };
  $("pgsCheck").onclick=async()=>{
    if(checking||!view.runner||view.account.status!=="active")return;
    const {source,connection,board,account,runner,id}=view, version=revision;
    shots.clear();checking=true;last=null;render();
    try{
      const reply=await api("pgs.check",{compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,project:runner.id});
      if(view.id===id&&revision===version)last={...reply,time:Date.now()};
    }catch(err){
      if(view.id===id&&revision===version)last={code:err.code||"OFFLINE",time:Date.now()};
    }finally{checking=false;render();}
  };
  return {render,summary,instructions,offline,openDirect};
})();

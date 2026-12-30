"use strict";
import {developerPanel} from "./developer.js";

// This selection belongs only to the PGS panel, never to terminal input, firmware
// or the private inbox. Keep IDs in this tab's memory and drop stale results.
export default (()=>{
  const dialog=$("pgsDialog"), compiler=$("pgsCompiler"), target=$("pgsTarget");
  const grant=$("pgsGrant"), project=$("pgsProject");
  const scopes=copilot.scopes;
  const platforms={win32:"Windows",linux:"Linux",darwin:"macOS"};
  const sdkStates={
    OK:"已就绪",SDK_MISSING:"未找到 SDK",TOOLCHAIN_MISSING:"缺少交叉编译工具",
    WRONG_ARCH:"编译器架构不匹配",SYSROOT_MISMATCH:"工具链与 SDK 不匹配",
    CMAKE_INCOMPATIBLE:"CMake 版本不兼容",SUBMODULE_MISSING:"项目依赖不完整",
    HOST_TOOL_MISSING:"缺少主机工具",PROJECT_INCOMPLETE:"工程不完整",
    SDK_PROBE_FAILED:"无法检测编译环境",TIMEOUT:"检测超时",NOT_CHECKED:"未检查"
  };
  const errors={
    CLI_MISSING:"项目目录中没有 tools/escreen，请在正确的 EScreen 工程根目录重新接入。",
    CLI_INCOMPATIBLE:"PGS CLI 版本不兼容，请更新编译端 EScreen 工程。",
    CLIENT_INCOMPATIBLE:"请更新编译账户使用的客户端。",
    CLIENT_MISSING:"请在「本机程序授权」下载客户端，交给编译账户运行。",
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
  let attaching=false, autoCheck=null, selectedApproval=null, verified="";
  const signing=developerPanel(render);
  // Store only the identity of a route explicitly checked by this tab.
  // A refresh must obtain a new result, not trust a cached online flag.
  const checkedKey="bd-checked-route";
  let watched=sessionStorage.getItem(checkedKey)||"";
  let checkAfter=0;
  if(watched&&reloading){
    try{
      const [key,board,,account,,,runner]=JSON.parse(watched);
      const [source,connection]=JSON.parse(key);
      if((source==="local"&&!connection)||(source==="connected"&&connection===directory?.program_link?.connection)){
        wanted={[compiler.id]:source,[target.id]:board,[grant.id]:account,[project.id]:runner};
      }
    }catch{watched="";}
  }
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
    signing.clear();
    deploymentPanel?.clear();
    last=null;verified="";checkAfter=0;revision++;
    $("projectFolder").value="";
    $("pgsManual").hidden=true;
    $("pgsText").value="";
  }
  function change(input){
    autoCheck=null;watched="";sessionStorage.removeItem(checkedKey);
    const keys=[compiler,target,grant,project], pos=keys.indexOf(input);
    if(input!==project)selectedApproval=null;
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
    // A verified approval can identify its new SSH entry. Project handles,
    // previous checks and approvals for individual actions are never reused.
    if(connected&&selectedApproval){
      const replacement=catalog.flatMap(t=>t.grants).find(g=>g.restored&&g.status==="active"&&g.approval_id===selectedApproval);
      if(replacement&&wanted[grant.id]!==replacement.id){
        wanted[target.id]=replacement.target;
        wanted[grant.id]=replacement.id;
        delete wanted[project.id];
      }
    }
    const board=choices(target,catalog.map(t=>{
      const kind=t.id==="local"?"本机":t.id.startsWith("program-")?"受限":t.id.startsWith("shared-")?"共享":"服务器";
      const short=(connected||t.id==="local"?"本机键盘":t.name)+" · "+boardLabel(t.board);
      const label=connected||t.id==="local"?short:kind+" · "+t.id.slice(-8)+" · "+short;
      return {...t,short,label};
    }),!source?"先选择编译端":connected?"本机键盘 · 未开放":"暂无接板电脑","原接板端已失效");
    const grants=board?.grants.filter(g=>g.board===board.board&&g.target===board.id)||[];
    if(!wanted[grant.id]&&!selectedApproval){
      const saved=grants.filter(g=>g.direct&&g.status==="active"&&g.projects.some(p=>p.remembered));
      if(saved.length===1)wanted[grant.id]=saved[0].id;
    }
    const account=choices(grant,grants.map(g=>{
      const short=g.user+" · "+(g.status==="pending"?"待批准":g.status==="active"?scopes[g.scope]:"需升级");
      return {...g,short,label:short+" · "+g.id.slice(-8)};
    }),
      "尚未授权","原授权已结束");
    if(account)selectedApproval=connected?account.approval_id:null;
    const remembered=account?.direct&&account.projects.find(p=>p.remembered);
    if(remembered&&!account.projects.some(p=>p.id===wanted[project.id]))wanted[project.id]=remembered.id;
    const runner=choices(project,(account?.projects||[]).map(p=>({...p,label:p.name})),
      "项目未接入","原项目已退出");
    const id=JSON.stringify([key,board?.id,board?.board,account?.id,account?.status,account?.scope,runner?.id]);
    if(view&&id!==view.id)discard();
    if(runner?.remembered&&account.direct&&account.status==="active"&&watched!==id){
      watched=id;
      checkAfter=0;
    }
    return {source,connected,connection,mode,available,board,account,runner,id};
  }
  async function refresh(){
    if(reading||attaching||!view?.available||guest||stopped||lost||changing||$("login").open||!$("online").classList.contains("on"))return;
    reading=true;
    const key=current, version=revision, selected=view;
    try{
      const reply=await api("pgs.list",{compiler:selected.source.id,connection:selected.connection});
      if(key!==current||version!==revision||stopped||changing||$("login").open)return;
      catalog=reply.targets;
      failure="";
      if(autoCheck&&!catalog.some(t=>t.grants.some(g=>g.id===autoCheck.grant&&g.projects.some(p=>p.id===autoCheck.id))))autoCheck=null;
    }catch(err){
      if(key===current&&version===revision){
        failure=err.code||"OFFLINE";
        // A single lost HTTP response is not a revocation. Keep the selection
        // but don't offer writes until we have a fresh list.
        if(["SOURCE_CHANGED","GRANT_EXPIRED","TARGET_CHANGED","DENIED"].includes(failure))catalog=[];
      }
    }finally{
      reading=false;next=version===revision?Date.now()+(dialog.open||$("guide").open?1600:4500):0;
      render();
    }
  }
  function describe(){
    const {source,connected,mode,board,account,runner}=view;
    if(!$("online").classList.contains("on"))return ["工作台已断开","恢复连接后，请重新核对设备和授权。"];
    if(!source&&compiler.options.length>1&&!wanted[compiler.id])return ["请选择编译端","选择 EScreen 项目和 PGS CLI 所在的 Linux 电脑。"];
    if(!source)return [wanted[compiler.id]?"编译端已断开":sftpOnly()?"只有文件连接":"未连接编译端",
      sftpOnly()?"当前 SFTP 连接只能读取固件。开发应用请直连 Linux 编译机。":"选择工程所在的电脑，通过 SSH 连接。"];
    if(connected&&(!link()?.pgs||mode==="unsupported"))return ["工作台版本不兼容",errors.UPGRADE_REQUIRED];
    if(connected&&mode==="off")return ["未开启受限通道","请在「本机程序授权」中开启受限通道。"];
    if(failure)return ["无法读取编译端",errors[failure]||"请刷新连接，重新核对编译电脑。"];
    if(!board)return [wanted[target.id]?"接板端已断开":reading?"正在读取项目…":"请选择接板电脑","选择实际接键盘的电脑，不要只凭板卡别名判断。"];
    if(!account)return [wanted[grant.id]?"授权已失效":board.grants.length?"请选择程序授权":"尚未授权",
      connected&&link()?.direct?"请选择授权模式，批准后 SSH 账户下的程序才可访问本机键盘。":
        "为独立 Linux 账户选择授权模式。完全接管无需反复确认；每次询问会在操作前等你决定。"];
    if(account.status==="pending")return ["等待接板人批准",errors.PENDING_APPROVAL];
    if(account.status!=="active")return ["授权版本不兼容",errors.UPGRADE_REQUIRED];
    if(!runner&&account.recovering)return ["正在恢复项目","已记住设备授权和目录，正在重新接入项目。"];
    if(!runner&&account.restore_error)return ["项目未恢复",account.restore_error==="PROJECT_CHANGED"?
      "原目录已被替换，请重新确认要信任的项目。":"无法打开原项目，请检查目录或重新选择。"];
    if(!runner)return [wanted[project.id]?"原项目已退出":account.projects.length?"请选择项目":"项目尚未接入",
      account.projects.length?"请核对项目名称，重新选择后再检查。":account.direct?
        "选择 VS Code 中打开的工程，或复制接入命令给 Copilot。":
        "点击「复制接入说明」，让编译账户从可信的 EScreen 工程根目录接入项目。"];
    if(checking&&!last)return ["正在检查…","正在检查开发工具和已绑定的设备。"];
    if(!last)return ["项目已接入，待检查","点击「检查设备状态」，确认工程可以访问键盘。"];
    if(last.code!=="OK")return ["检查未通过",errors[last.code]||"无法确认所选项目、设备或授权，请核对后重新检查。"];
    if(last.sdk!=="OK")return ["设备在线，编译环境未就绪",sdkStates[last.sdk]||"请检查 SDK、交叉工具链和项目依赖。"];
    if(combinedScope(account.scope))return ["设备在线 · "+scopes[account.scope],account.scope==="full"?
      "该账户可以直接控制设备。截图、文件及单应用操作无需再次确认。":"同一账户可使用截图、文件和部署。敏感操作逐次确认。"];
    if(account.scope==="deploy")return ["设备在线", "已匹配绑定的 ADB 设备。请在下方查看「安装、启动与回滚」。"];
    return ["编译环境和设备已验证","本次已匹配实际 ADB 绑定。未执行编译、安装或写入。"];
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

    if(view.available&&Date.now()>=next&&(dialog.open||homeView.active||$("healthDialog").open||$("guide").open))refresh();
    const {source,connected,board,account,runner}=view;
    // A new local USB observation supersedes the last successful project
    // probe immediately. Never infer the state of another station from it.
    if(!station&&(connected||board?.id==="local")&&cfg.adb&&devices.adb&&last){
      const present=diagnostics.connection().kind==="ready";
      if(!present&&last.code==="OK"){
        last={...last,code:"ADB_OFFLINE",time:Date.now(),lostUsb:true};
        verified="";
      }else if(present&&last.lostUsb){
        last=null;checkAfter=0;
      }
    }
    const [title,hint]=describe(), good=last?.code==="OK";
    const name=source?(connected?directory.saved.host.split("@").pop():"本机 Linux"):
      compiler.options.length>1?"请选择":sftpOnly()?"仅 SFTP":"未连接";
    $("pgsRoute").hidden=!homeView.active;
    $("pgsHomeCompiler").textContent=name+(runner?" · "+runner.name:"")+(last?.version?" · v"+last.version:"");
    const device=good?"ADB 在线":last?.code==="ADB_OFFLINE"?"ADB 离线":"";
    $("pgsHomeTarget").textContent=device?(connected||board.id==="local"?"本机键盘":board.name)+" · "+device:
      board?.short||(connected?"本机键盘":"待选择");
    $("pgsHomeGrant").textContent=account?.short||"未授权";
    $("pgsOpenLabel").textContent=checking?"正在检查…":!last?"开发设置":!good?"检查未通过":
      last.sdk==="OK"?"检查通过":last.sdk==="SDK_MISSING"?"缺少 SDK":"环境待配置";
    $("pgsRoute").dataset.tone=$("pgsReport").dataset.tone=good&&last.sdk==="OK"?"ok":last?"warn":"";
    $("pgsSummary").textContent=title;
    $("pgsHint").textContent=hint;
    $("pgsTime").textContent=last?new Date(last.time).toLocaleTimeString()+" 检查":"";
    $("pgsCli").textContent=last?.version?"v"+last.version:last?.code==="CLI_MISSING"?"未找到":last?.code==="CLI_INCOMPATIBLE"?"版本不兼容":"未检查";
    $("pgsSdk").textContent=sdkStates[last?.sdk]||"未检查";
    $("pgsDevice").textContent=good?(platforms[last.system]||last.system)+" · ADB 在线":last?.code==="ADB_OFFLINE"?"离线":"未确认";
    deploymentPanel?.update(view,failure?null:last,checking||signing.busy());
    $("pgsCheck").disabled=checking||signing.busy()||deploymentPanel?.busy||!runner||account.status!=="active";
    $("pgsCheck").textContent=checking?"正在检查…":"检查设备状态";
    $("pgsConnect").textContent=connected?"管理 SSH 连接":"连接编译机";
    $("pgsAuthorize").hidden=!source;
    $("pgsAuthorize").textContent=station?"切回本机管理授权":board&&!board.grants.length?"申请程序授权":"管理程序授权";
    $("pgsCopy").hidden=account?.status!=="active";
    $("pgsCopy").textContent=copilot.setupLabel(account,view);
    $("directProject").hidden=!(account?.direct&&account.status==="active")||!!runner||account.recovering;
    $("forgetProject").hidden=!account?.direct||!(runner?.remembered||account.restore_error);
    $("forgetProject").disabled=checking||attaching||signing.busy()||!!deploymentPanel?.busy;
    $("checkoutHint").textContent=account?.restore_error?hint:"只选择可信项目。下次连接同一账户和键盘时，将自动接入并重新检查。";
    if(autoCheck&&(!autoCheck.valid()||account?.id!==autoCheck.grant||failure))autoCheck=null;
    $("attachProject").disabled=attaching||!!autoCheck||!$("projectFolder").value.trim();
    $("attachProject").textContent=attaching||autoCheck?"正在接入…":"接入并检查";
    if(autoCheck&&runner?.id===autoCheck.id){
      const pending=autoCheck;
      autoCheck=null;
      if(pending.valid())checkProject();
    }
    if(watched===view.id&&runner&&account.status==="active"&&!checking&&!attaching&&!failure&&!signing.busy()&&!appActions.busy&&
       !state.active&&!state.loader?.busy&&!deploymentPanel?.busy&&!document.hidden&&
       $("online").classList.contains("on")&&(dialog.open||homeView.active||$("healthDialog").open||$("guide").open)&&
       Date.now()>=checkAfter&&(!last||Date.now()-last.time>=(good?60000:12000))){
      checkProject(true);
    }
    $("pgsStation").hidden=$("pgsHealth").hidden=false;
    $("pgsStationLabel").textContent="编译与设备 · "+title;
    $("pgsOpen").title=[...$("routeInfo").querySelectorAll("strong")].map(el=>el.textContent).join(" / ");
    if(homeView.active)homeView.advance(diagnostics.connection());
    guide.refresh();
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
  function selectGrant(item){
    if(view?.account?.id===item.id&&view.account.status===item.status&&view.connection===(item.direct?link()?.connection:""))return;
    selectedApproval=item.approval_id;
    wanted={[compiler.id]:item.direct?"connected":"local",[target.id]:item.target,[grant.id]:item.id};
    current="";next=0;discard();
  }
  function openDirect(item){
    selectGrant(item);open();
  }
  // A pre-upgrade tab may have a directory hint, never authority to run it.
  function lastFolder(account=view?.account){
    if(!account?.direct||account.status!=="active"||!account.approval_id)return "";
    return window.developmentGuide?.folder()||sessionStorage.getItem("bd-checkout:"+account.approval_id)||"";
  }
  dialog.addEventListener("close",()=>{if(autoCheck&&!autoCheck.valid())autoCheck=null;});
  $("projectFolder").oninput=()=>{$("attachProject").disabled=attaching||!$("projectFolder").value.trim();};
  async function attach(folder,valid){
    const {account,board,connection,source}=view;
    if(!account?.direct||account.status!=="active"||attaching||autoCheck||!folder||connection!==link()?.connection||!valid())return;
    // An in-flight list can otherwise expose the new runner before the
    // attach response, invalidating the very check the user just requested.
    const version=++revision;
    attaching=true;render();
    try{
      const result=await api("pgs.attach",{compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,folder});
      if(version!==revision||!valid())return;
      if(account.approval_id)sessionStorage.removeItem("bd-checkout:"+account.approval_id);
      wanted[project.id]=result.project;
      autoCheck={id:result.project,grant:account.id,valid};
      next=0;
      return true;
    }finally{attaching=false;render();}
  }
  action("attachProject",async()=>{
    const folder=$("projectFolder").value.trim();
    if(!view.account?.direct||!folder||!confirm("将在 "+directory.saved.host+" 的 "+view.account.user+" 账户下运行此工程的 PGS CLI，确认信任？\n"+folder))return;
    await attach(folder,()=>dialog.open);
  });
  action("forgetProject",async()=>{
    const {board,account,connection,runner,id}=view;
    if(!account?.direct||!confirm("忘记此项目并停止自动接入？不会删除文件，也不会撤销设备授权或开发签名。"))return;
    await api("pgs.forget",{compiler:"connected",connection,board:board.board,target:board.id,
      grant:account.id,project:runner?.remembered?runner.id:""});
    sessionStorage.removeItem("bd-checkout:"+account.approval_id);
    if(view.id!==id)return;
    watched="";sessionStorage.removeItem(checkedKey);
    delete wanted[project.id];catalog=[];discard();next=0;render();
  });
  $("pgsAuthorize").onclick=()=>{dialog.close();programAccess.open(view);};
  $("pgsConnect").onclick=()=>{dialog.close();$("remote").click();};
  action("pgsRefresh",async()=>{await refreshStations();next=0;render();});
  function setupText(){
    return copilot.setup(view?.account,view);
  }
  $("pgsCopy").onclick=async()=>{
    const g=view.account, version=revision, text=setupText();
    if(!text)return notify("授权或设备信息已变化，请重新核对。");
    try{await navigator.clipboard.writeText(text);notify(g.direct?"已复制，请粘贴到 VS Code 内置 Copilot。":"已复制，请粘贴到编译账户使用的 AI 工具");}
    catch{
      if(revision!==version||!dialog.open)return;
      $("pgsManual").hidden=false;$("pgsText").value=text;$("pgsText").select();
    }
  };
  async function checkProject(background=false){
    if(checking||!view.runner||view.account.status!=="active")return;
    const {source,connection,board,account,runner,id}=view, version=revision;
    checking=true;
    if(!background){last=null;verified="";}
    checkAfter=Date.now()+10000;
    render();
    try{
      const reply=await api("pgs.check",{compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,project:runner.id});
      if(view.id===id&&revision===version){
        last={...reply,time:Date.now()};
        verified=reply.code==="OK"&&reply.sdk==="OK"?id:"";
        watched=id;sessionStorage.setItem(checkedKey,id);
        if(reply.code==="OK")signing.inspect(view,reply,!background);
        else signing.clear();
      }
    }catch(err){
      if(view.id===id&&revision===version&&(!background||!["CHECK_BUSY","DEVICE_BUSY"].includes(err.code))){
        verified="";last={code:err.code||"OFFLINE",time:Date.now()};
      }
    }finally{checking=false;render();}
  }
  $("pgsCheck").onclick=()=>checkProject();
  // Reuse the exact route chosen in the inspection panel. Never pick the
  // first account or project when the user has several to choose from.
  function recommendation(){
    const setup=(title,hint,label="查看开发设置",action=open)=>({stage:1,title,hint,label,action});
    const [title,hint]=describe();
    const {source,board,account,runner,connected}=view;
    if(!source&&compiler.options.length===1&&!wanted[compiler.id]){
      return setup("连接开发电脑","通过 SSH 连接存放 EScreen 工程的 Linux 电脑。","连接编译机",()=>$("remote").click());
    }
    if(!source||failure||!board&&view.mode!=="off")return setup(title,hint);
    if(view.mode==="off"||!account&&!board.grants.length){
      return setup("允许开发电脑使用键盘","核对电脑和账户，再选择权限。完全接管可直接操作设备；想逐次确认，请选「每次询问」。","设置访问权限",()=>programAccess.open(view));
    }
    if(!account||account.status!=="active")return setup(title,hint);
    if(!runner&&connected&&account.direct&&!account.projects.length){
      return setup("选择你的 EScreen 工程","选择 VS Code 正在使用的工程文件夹，再检查开发工具和键盘。","选择工程",()=>{
        open();$("pickProject").focus();$("pickProject").scrollIntoView({block:"center"});
      });
    }
    if(!runner||verified!==view.id&&last?.code!=="OK")return setup(title,hint,runner&&!checking?"检查开发环境":"查看开发设置",()=>{
      open();if(runner&&!checking&&view.runner?.id===runner.id)$("pgsCheck").click();
    });
    if(verified!==view.id)return setup("开发工具还没准备好","键盘已连接。请把检查结果交给 Copilot，补齐编译环境。","查看检查结果");
    return {stage:2,title:"可以开始做应用了",hint:"把需求和连接说明粘贴给 VS Code 内置 Copilot。先看模拟效果，再按授权测试实机，最后由你验收。",
      label:"继续开发",action:()=>diagnostics.handoff("customize")};
  }
  return {render,summary,offline,openDirect,next:()=>view&&recommendation(),selected:()=>view?.account?.id,
    setup:()=>({view,last,reading,checking,attaching:attaching||!!autoCheck,verified:!!verified&&verified===view?.id,
      signing:signing.status(),signed:signing.ready(),
      error:failure&&(errors[failure]||"无法读取工程列表。"),hint:view?describe()[1]:""}),
    signingAccess:signing.access,allowApp:signing.allowApp,
    signerSummary:()=>signing.summary(view),
    async reviewSigner(){
      open();
      if(!view?.runner||view.account?.status!=="active")return;
      await checkProject();
      if(dialog.open&&!$("pgsSigning").hidden)$("pgsSigning").scrollIntoView({block:"center"});
    },
    selectGrant(item){selectGrant(item);render();},
    selectProject(id){project.value=id;change(project);},
    setupText,lastFolder,attach,checkProject,refresh};
})();

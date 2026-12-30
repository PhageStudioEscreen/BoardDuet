"use strict";

// VIA owns the USB HUB switch. Rebooting a bound screen is a separate
// confirmation, never a side effect of detection or tutorial navigation.
const guide=(()=>{
  const dialog=$("guide"), target=$("guideTarget");
  const tabs=["连接键盘","连接编译机","设备授权","选择项目"];
  let page=0, busy=false, lastScan="", scanFailed=false;
  const steps=tabs.map((name,index)=>{
    const button=el("button");
    button.append(el("b",String(index+1)),el("span",name));
    button.onclick=()=>{if(!busy&&!setupFlow.locked)setupFlow.open(index);};
    return button;
  });
  $("guideSteps").replaceChildren(...steps);

  function refresh(){
    if(!dialog.open)return;
    if(setupFlow.active){setupFlow.render();return;}
    if(page===0)$("guideNext").disabled=scanning||!!state.active||busy;
    if(page>=2){lesson(page>=5?page-2:page);return;}
    if(page!==1)return;
    const check=diagnostics.connection(), rows=devices.adb||[];
    const binding=!scanFailed&&!guest&&!cfg.adb&&check.candidates.length>0;
    const resume=setupFlow.resume(check);
    const key=JSON.stringify([devices,cfg.adb,cfg.rockusb,scanning,!!state.active,!!state.can_bind_adb,resume,state.loader?.phase]);
    if(key===lastScan)return;
    lastScan=key;
    if(state.loader?.busy){
      $("guideHeading").textContent="正在绑定下载设备";
      $("guideText").textContent=state.loader.message;
      $("guideTip").textContent="请保持 USB 连接，绑定完成前不要重启或烧录。";
      for(const id of ["guideFacts","guideBinding","guideSettings","guideDiagnose","guideBind","guideNext","guideLoader"])$(id).hidden=true;
      $("guideTry").hidden=false;
      $("guideTry").disabled=false;
      $("guideTry").className="primary";
      $("guideTry").textContent="查看进度";
      return;
    }
    $("guideHeading").textContent=scanning?"正在检测设备…":scanFailed?"本次检测未完成":check.title;
    $("guideText").textContent=scanning?"只读取连接状态，不会修改屏幕或键盘。":scanFailed?
      "请检查工作台连接，再重新检测。上次的设备列表不能用于本次确认。":check.hint;
    $("guideFacts").hidden=scanning||scanFailed;
    $("guideBinding").hidden=scanning||!binding;
    $("guideSettings").hidden=guest||scanning;
    $("guideSettings").textContent=["empty","partial","error"].includes(check.kind)?"检查工具和驱动":"设备设置";
    $("guideDiagnose").hidden=guest||scanning||scanFailed;
    $("guideTry").disabled=scanning||busy||!!state.active;
    const ready=!scanFailed&&check.kind==="ready";
    $("guideTry").textContent="重新检测";
    $("guideTry").hidden=!scanning&&(binding||ready);
    $("guideTry").className="primary";
    $("guideBind").hidden=scanning||!binding;
    $("guideNext").hidden=!ready||scanning;
    $("guideNext").disabled=scanning||busy||!!state.loader?.busy;
    $("guideNext").className="primary";
    $("guideNext").textContent=guest||station?"下一步":"下一步："+tabs[resume];
    $("guideLoader").hidden=scanning||!loaderSetup.available();
    $("guideLoader").textContent=state.loader?.busy?"查看下载设备绑定进度":"绑定下载设备";
    $("guideTip").textContent=state.active?"正在执行任务。保持连接，结束后再检测。":guest?
      "绑定只能在接板电脑或有管理权限的工作台上完成。":ready?
      cfg.rockusb?"ADB 和下载设备均已绑定。正常使用时，下载设备不会在线。":"ADB 已连接。未绑定下载设备时可以开发应用，但不能通过 Rockusb 烧录固件。":
      binding&&!station&&!cfg.rockusb?"确认编号后，会询问是否重启屏幕以识别下载设备。":"选择屏幕对应的 USB 调试编号，确认后保存绑定。";
    if(scanning)return;
    const serial=devices.serial_error?"检测失败":state.serial.open?"已连接":
      devices.serial?devices.serial.length+" 个端口":"待检测";
    const download=ready?(cfg.rockusb?"已绑定":state.loader?.busy?"绑定中":"未绑定"):check.mode;
    $("guideFacts").replaceChildren(...[["USB 调试 (ADB)",check.badge],["下载设备",download],["串口",serial]].map(([name,value])=>{
      const line=el("div");
      line.append(el("span",name),el("strong",value));
      return line;
    }));
    if(binding){
      target.replaceChildren(new Option("请选择设备编号",""));
      for(const row of rows){
        const opt=new Option(row.id+" · "+(diagnostics.statusNames[row.state]||"未就绪"),row.id);
        opt.disabled=!check.candidates.includes(row);
        target.add(opt);
      }
      if(rows.length===1)target.value=rows[0].id;
      $("guideBind").textContent=state.can_bind_adb?"确认绑定并继续":"前往设备设置";
      target.onchange();
    }
  }
  target.onchange=()=>{$("guideBind").disabled=busy||!target.value||!!state.active;};
  // Reading ahead is always safe. The action itself resolves against live
  // state again, so a walkthrough can never click through an approval.
  let lessonAction;
  function lesson(n){
    const check=diagnostics.connection(), ready=check.kind==="ready";
    const plan=guest?null:homeView.plan(check);
    let heading,text,items,tip,button,action;
    const close=()=>dialog.close();
    if(guest){
      heading="请在接键盘的电脑上继续";
      text="这里只能使用接板人开放的功能。";
      items=["确认是要操作的那块屏幕。","请让接板人使用本机首页准备开发和核对权限。"];
      tip="请联系接板人核对设备权限。";button="知道了";action=close;
    }else if(n===2){
      heading=ready?"让开发电脑找到键盘":"先确认键盘，再准备开发";
      text="开发电脑就是放着 EScreen 工程的 Linux 电脑。键盘留在日常使用的电脑上。";
      items=["Windows 或 Mac：选「直连 Linux 编译机」。工程在本机 Ubuntu 上？直接选本机。",
        "核对账户后授权。完全接管可直接操作设备；不确定时选「每次询问」。",
        "选择 VS Code 中的同一份可信工程，检查开发工具和屏幕。"];
      tip=ready?plan.title+"。"+plan.hint:"未检测到已绑定的屏幕。可以先阅读后面的步骤。";
      if(!ready){button="去确认屏幕";action=inspect;}
      else if(plan.stage===1){button=plan.label;action=()=>{close();plan.action();};}
      else{button="下一步：提需求";action=()=>show(5);}
    }else if(n===3){
      heading="用一句话描述你想要的效果";
      text="例如：做一个 25 分钟的专注时钟，按确认键开始，再按一次暂停。";
      items=["选择要修改的应用，或选择「新建应用」。用一句话描述想要的效果，也可以选一个示例。","复制说明，粘贴到 VS Code 内置 Copilot 的聊天框。",
        "先在模拟器迭代，通过后按授权安装到实机测试。收到验收提示时亲自检查效果。"];
      tip="如果连接中断或授权到期，回首页重新连接并复制新说明。";
      button="继续开发";action=()=>{close();diagnostics.handoff("customize");};
    }else{
      heading="在键盘上试一次，才算完成";
      text="查看任务进度，确认应用已安装并启动。";
      items=["已打包：文件还在开发电脑上，键盘没有改变。",
        "已安装：确认应用名称和版本。更换开发密钥或更新内置应用时，在「开发设置」核对签名与范围。",
        "已启动：对照实机画面，试一次开始、暂停和返回。效果不对就把实际情况交给 Copilot。"];
      tip="断线或结果不明时，请查原任务，不要重复安装。回滚只能恢复保留的旧版本，不保证恢复应用数据。";
      button="回首页看进度";action=()=>{close();homeViewNavigate();};
    }
    lessonAction=action;
    const list=$("guideList");
    if(list.dataset.page!==String(n)){
      list.dataset.page=String(n);list.replaceChildren(...items.map(t=>el("li",t)));
    }
    for(const [id,value] of Object.entries({guideHeading:heading,guideText:text,guideTip:tip,guideNext:button})){
      if($(id).textContent!==value)$(id).textContent=value;
    }
    $("guideNext").disabled=busy||scanning;
    $("guideTry").hidden=guest||n===4;
    $("guideTry").textContent=n===2?"先看提需求":"如何验收？";
  }
  function homeViewNavigate(){
    if(!homeView.active)$("homeTab").click();
    $("taskHeading").scrollIntoView({block:"nearest"});
  }
  function show(n){
    page=n;
    setupFlow.leave();
    const guided=n>=2&&n<=4&&setupFlow.supported()&&
      (!directory.program_link||directory.program_link.direct);
    $("guideSteps").hidden=guest||!!station||n>=5;
    setupFlow.paintSteps($("guideSteps"),Math.max(0,n-1));
    $("guideTip").hidden=false;
    $("guideNext").hidden=false;
    $("guideBind").hidden=true;
    $("guideBack").disabled=false;
    $("viaHelp").hidden=n!==0;
    $("guideCheck").hidden=n!==1;
    $("guideUsage").hidden=n<2||!!guided;
    $("guideLearn").hidden=guest||n!==0;
    $("guideSim").hidden=guest||!!station||!state.simulator||n!==0;
    $("guideError").hidden=true;
    const host=directory?.devices.find(item=>item.id===station)?.name;
    $("guideHost").textContent="检测位置："+(guest?"接板电脑":station?host||"所选站点":"本机直连");
    $("guideSite").hidden=n>1||(!station&&!guest&&!directory?.devices.length);
    $("guideSwitch").hidden=guest||!directory?.devices.length;
    $("guideBack").hidden=n===0;
    $("guideTry").hidden=n===0||(n===2&&!cfg.adb);
    $("guideNext").disabled=$("guideTry").disabled=busy;
    $("guideTry").className="link";$("guideNext").className="primary";
    const heading=$("guideHeading"), text=$("guideText"), tip=$("guideTip");
    if(n===0){
      heading.textContent="用 USB 数据线连接键盘";
      text.textContent="用 USB 数据线连接 COLORS104 键盘。打开 VIA，选择键盘，再点「通用配置」。";
      tip.textContent="打开图中的 USB HUB 开关，再回到这里检测屏幕。";
      $("guideNext").textContent="检测设备";
      $("guideNext").disabled=scanning||!!state.active;
    }else if(n===1){
      lastScan="";refresh();
    }else if(guided)setupFlow.enter(n);
    else lesson(n>=5?n-2:n);
    dialog.querySelector(".body").scrollTop=0;
  }
  function open(n=0){
    scanFailed=false;
    if(!dialog.open)dialog.showModal();
    show(n);
    if(n===1)offerLoader();
  }
  function continueSetup(){
    if(dialog.open&&page===1&&diagnostics.connection().kind==="ready")show(setupFlow.resume(diagnostics.connection())+1);
  }
  function offerLoader(){
    if(!dialog.open||$("guideExit").open||page!==1||scanFailed||!loaderSetup.available())return false;
    loaderSetup.open(continueSetup);
    return true;
  }
  $("guideLoader").onclick=offerLoader;
  function pending(value){
    busy=value;
    for(const button of [$("guideTry"),$("guideNext"),$("guideBack"),$("guideSettings"),$("guideSwitch"),target]){
      button.disabled=value;
    }
    if(!setupFlow.active)setupFlow.paintSteps($("guideSteps"),Math.max(0,page-1));
    target.onchange();
  }
  function report(text){
    $("guideError").textContent=text;$("guideError").hidden=false;
  }
  async function inspect(){
    if(scanning||busy||state.active)return;
    if(!dialog.open)dialog.showModal();
    scanFailed=false;
    pending(true);
    show(1);
    try{await detect(true);}
    catch{scanFailed=true;}
    finally{
      pending(false);
      lastScan="";refresh();
    }
    offerLoader();
  }
  $("guideBind").onclick=async()=>{
    const id=target.value;
    if(!id||busy||guest||cfg.adb)return;
    if(!state.can_bind_adb){
      dialog.close();settings("adb");form.adb.value=id;return;
    }
    pending(true);
    try{
      const result=await api("devices.bind_adb",{target:id,confirm:id});
      cfg.adb=result.adb;
      await poll();
      if(dialog.open){
        lastScan="";refresh();
        if(!offerLoader())continueSetup();
      }
      else notify("已绑定 ADB 设备，未写入屏幕。");
    }catch(err){
      if(err.code==="DEVICES_CHANGED"){
        await detect(true).catch(()=>{scanFailed=true;});
        report("设备列表发生变化，没有保存绑定。请重新核对编号。");
      }else report(err.code==="DEVICE_BUSY"?"请等待任务结束或释放串口输入权。":"未能确认绑定结果，请重新检测并核对设备设置。");
    }finally{pending(false);lastScan="";refresh();}
  };
  dialog.addEventListener("close",()=>{if(!dialog.open)setupFlow.leave();});
  $("tutorial").onclick=$("openGuide").onclick=$("helpVia").onclick=()=>open();
  $("guideSim").onclick=()=>{
    dialog.close();if(!homeView.active)$("homeTab").click();
    $("simOpen").click();
  };
  $("guideSwitch").onclick=()=>{dialog.close();$("remote").click();};
  $("guideSettings").onclick=()=>{
    dialog.close();settings("adb");
    if(!station&&["empty","partial","error"].includes(diagnostics.connection().kind)){
      $("toolDetails").open=true;
      $("toolDetails").scrollIntoView({block:"center"});
    }
  };
  $("guideDiagnose").onclick=()=>diagnostics.handoff("connect");
  $("guideLearn").onclick=()=>show(5);
  function askExit(){
    const check=diagnostics.connection(), stage=setupFlow.progress(check);
    if(page>=5||guest||station||stage===4&&!loaderSetup.available())return dialog.close();
    const missing=[];
    if(check.kind!=="ready")missing.push("屏幕尚未就绪，无法实时预览或操作实机。");
    if(!cfg.rockusb)missing.push("未绑定下载设备，无法通过 Rockusb 烧录固件。");
    if(!directory?.program_link&&!setupFlow.local())missing.push("未连接编译机，无法从这里访问编译机上的项目。");
    if(!setupFlow.authorized())missing.push("未完成设备授权，编译账户下的程序无法操作键盘屏幕。");
    if(!compilerPanel.setup?.().verified)missing.push("项目尚未通过检查，暂时不能从工作台部署应用。");
    if(compilerPanel.setup?.().signed===false)missing.push("开发签名尚未确认，新应用可能无法安装到实机。");
    const current=Math.min(stage,3);
    $("guideExitStep").textContent="第 "+(current+1)+" 步，共 4 步 · "+tabs[current];
    $("guideExitStatus").textContent=state.loader?.busy?"绑定仍会在后台继续，请保持键盘连接。":
      check.kind==="ready"?"屏幕已连接，退出后仍可在首页预览。":"当前配置尚未完成。";
    $("guideMissing").replaceChildren(...missing.map(text=>el("li",text)));
    $("guideExit").showModal();
  }
  $("guideClose").onclick=askExit;
  dialog.oncancel=event=>{event.preventDefault();askExit();};
  $("guideExitConfirm").onclick=()=>{$("guideExit").close();dialog.close();};
  $("guideBack").onclick=()=>show(page===5?0:page-1);
  $("guideNext").onclick=event=>{
    if(event.detail>1)return;
    if(setupFlow.active)return setupFlow.next();
    if(page===0)return inspect();
    if(page===1)return continueSetup();
    lesson(page>=5?page-2:page);lessonAction();
  };
  $("guideTry").onclick=()=>{
    if(page===1&&state.loader?.busy)return offerLoader();
    if(page===1)return inspect();
    if(page===2)show(5);
    else if(page===5)show(6);
  };
  function locate(x,y){
    const pane=$("viaScroll");
    pane.scrollLeft=pane.scrollWidth*x-pane.clientWidth/2;
    pane.scrollTop=pane.scrollHeight*y-pane.clientHeight/2;
  }
  $("viaMenuFocus").onclick=()=>locate(.03,.72);
  $("viaHubFocus").onclick=()=>locate(.76,.78);
  $("viaShot").onclick=$("setupVia").onclick=()=>{
    $("viaPreview").showModal();locate(.76,.78);
  };
  return {open,refresh,inspect};
})();

// One local keyboard and one Linux compiler. The wizard never changes
// hardware routes, approves on refresh, or runs a project just by selecting it.
const setupFlow=(()=>{
  const dialog=$("guide"), next=$("guideNext"), back=$("guideBack"), ssh=$("stationForm");
  const scope=$("flowScope"), term=$("flowTerm"), folder=$("flowFolder"), user=$("flowUser");
  const grant=$("flowGrantId"), runner=$("flowRunner"), manage=$("flowManage");
  const link=()=>directory?.program_link?.direct?directory.program_link:null;
  const ready=()=>diagnostics.connection().kind==="ready";
  const route=()=>compilerPanel.setup?.();
  let step=0, epoch=0, key="", selected="", connecting=false, working=false, action=null;
  let local=false, copied=false, changeFolder=false, approval="";
  const here=()=>!directory?.program_link&&state.compiler?.local&&(local||route()?.view?.account?.target==="local");
  const binding=()=>JSON.stringify([station,state.board,cfg.adb,directory?.program_link?.connection,!!here()]);
  const label=(id,value)=>{if($(id).textContent!==value)$(id).textContent=value;};

  for(const choice of $("programScope").options){
    if(["full","ask","read"].includes(choice.value))scope.add(choice.cloneNode(true));
  }
  const terms=$("programTerm").querySelector("div").cloneNode(true);
  for(const input of terms.querySelectorAll("input"))input.name="flowMinutes";
  term.append(terms);
  const permission=item=>Array.from($("programScope").options).find(o=>o.value===item.scope)?.textContent.replace("（默认）","")||item.scope;
  function accounts(){
    const peer=link(), onHost=here();
    return (state.programs||[]).filter(g=>g.board===state.board&&g.handle&&g.target&&grantInTime(g)&&
      ["active","pending"].includes(g.status)&&(onHost?g.target==="local"&&!g.direct:
        peer&&g.direct&&g.user===peer.user&&g.uid===peer.uid&&g.source===directory.saved.host));
  }
  function account(){
    const rows=accounts(), current=route()?.view?.account?.id;
    const chosen=step?selected||current:current||selected;
    return rows.find(g=>g.id===chosen)||(rows.length===1?rows[0]:null);
  }
  function progress(check){
    if(check.kind!=="ready"||state.loader?.busy)return 0;
    const data=route(), view=data?.view;
    if(!link()&&!here()){
      if(!view?.source||!view.connected&&!view.account)return 1;
      if(view.account?.status!=="active")return 2;
    }else{
      const item=account();
      if(!item||item.status!=="active")return 2;
      if(view?.account?.id!==item.id)return 3;
    }
    return view?.runner&&data.verified&&data.signed!==false?4:3;
  }
  function paintSteps(container,stage){
    Array.from(container.children).forEach((button,i)=>{
      button.setAttribute("aria-current",i===stage?"step":"false");
      button.classList.toggle("done",i<stage);
      button.disabled=i>stage||container===$("guideSteps")&&(i===stage||working);
      const mark=i<stage?"✓":String(i+1);
      const badge=button.querySelector("b");
      if(badge.textContent!==mark)badge.textContent=mark;
    });
  }
  function home(check){
    if(!supported())return null;
    if(directory.program_link&&!link())return null; // existing paired-workstation route
    if(!link()&&!here()&&route()?.view?.account)return null;
    const stage=progress(check);
    if(stage===4)return null;
    const start=(title,hint,label)=>({title,hint,label,stage,action:()=>open(stage)});
    if(!stage){
      if(state.loader?.busy)return start("正在绑定下载设备","屏幕会自动恢复正常启动。请保持键盘连接。","查看进度");
      if(check.kind==="start"&&cfg.adb)return {title:check.title,hint:check.hint,label:"检测屏幕",stage,action:guide.inspect};
      return start(check.title,check.hint,check.kind==="start"?"开始连接":check.candidates.length?"核对设备编号":"检查键盘连接");
    }
    if(stage===1&&directory?.saved?.direct&&["connecting","retrying"].includes(directory.phase))
      return start("正在重连编译机","连接恢复后会自动核对记住的授权和项目，不必重新申请。","查看连接");
    if(stage===1)return start("连接编译机","键盘已就绪，可直接查看和卸载实机应用。开发应用时再连接存放工程的 Linux 电脑。","下一步：连接编译机");
    if(stage===2){
      const who=here()?"本机开发账户":link()?.user||"编译账户";
      return start("确认设备权限","编译机已连接。请核对 "+who+" 可以在键盘上执行的操作。","下一步：设备授权");
    }
    const data=route();
    if(data?.verified&&data.signed===false)return start(data.signing.title,"首次配置时确认开发账户的公钥，新应用就不必逐个添加签名。","核对开发签名");
    if(data?.view?.account?.recovering)return start("正在恢复项目","原授权仍然有效，项目恢复后将自动重新检查。","查看进度");
    if(data?.view?.runner&&data.last)return null;
    return start("选择 EScreen 项目",here()?"账户已授权。让 VS Code 内置 Copilot 接入本机项目，再检查键盘。":
      "账户已授权。选中 VS Code 使用的项目文件夹，检查设备和开发环境。","下一步：选择项目");
  }
  function supported(){
    return !!(!guest&&!station&&directory?.supports_direct&&compilerPanel.setup&&programAccess.termLabel);
  }
  function resume(check){
    if(!supported()||directory.program_link&&!link())return 1;
    return Math.max(1,Math.min(3,progress(check)));
  }
  function open(index){
    if(!supported())return guide.open(index===0?0:2);
    const limit=progress(diagnostics.connection());
    if(state.loader?.busy)return loaderSetup.open();
    if(!index||!limit)return guide.open(devices.adb?1:0);
    if(!link()&&directory.program_link)return $("pgsOpen").click();
    if(!link()&&!here()&&route()?.view?.account&&index>1)return $("pgsOpen").click();
    guide.open(Math.min(index,limit)+1);
  }
  function leave(){
    ++epoch;
    step=0;working=connecting=false;action=null;
    if($("flowSsh").contains(ssh)){
      $("serverPassword").value="";
      checkedServer=null;
      $("endSession").before(ssh);
    }
    $("flowContent").hidden=true;
    $("flowContent").inert=false;
    $("flowInstructions").value="";
    $("flowInstructions").hidden=true;
  }
  function enter(n){
    step=n;
    if(link())local=false;
    key=binding();
    approval=account()?.approval_id||"";
    $("flowContent").hidden=false;
    for(const [i,id] of ["flowServer","flowGrant","flowProject"].entries())$(id).hidden=n!==i+2;
    if(n===2){
      fillServer();
      $("serverMode").value="direct";
      updateServerForm();
      $("flowSsh").append(ssh);
      connecting=directory.busy&&!link()&&directory.phase!=="error";
    }else if(n===3){
      selected=account()?.id||"";
      user.value="";$("flowReply").hidden=true;
      $("flowUserField").hidden=!here();
      scope.value="full";terms.querySelector('[value="0"]').checked=true;
    }else{
      copied=changeFolder=false;
      $("flowManual").open=false;
      const item=account();
      folder.value=item?compilerPanel.lastFolder(item):"";
      approval=item?.approval_id||"";
      if(item?.status==="active"){
        selected=item.id;
        compilerPanel.selectGrant(item);
      }
    }
    render();
    if(n===2&&!ssh.hidden&&!working)$("serverHost").focus({preventScroll:true});
    if(n===3&&here()&&!accounts().length)user.focus({preventScroll:true});
  }
  function show(title,text,tip,cta,fn){
    if($("guideHeading").textContent!==title)dialog.querySelector(".body").scrollTop=0;
    label("guideHeading",title);
    label("guideText",text);
    $("guideTip").hidden=!tip;
    label("guideTip",tip);
    label("guideNext",cta);
    next.disabled=!fn||working;
    action=fn;
  }
  function error(text){
    label("guideError",text);
    $("guideError").hidden=!text;
  }
  function other(text,fn){
    manage.hidden=false;
    label("flowManage",text);
    manage.onclick=()=>{leave();dialog.close();fn();};
  }
  function server(){
    const online=link(), busy=directory.busy&&!online;
    ssh.hidden=!!online||busy;
    $("flowLocal").hidden=!!online||busy||!state.compiler?.local;
    if(online){
      if(connecting&&!working){
        connecting=false;
        return run("正在读取授权…",async valid=>{
          await poll();
          if(valid()&&link()?.connection===online.connection)goToGrant();
        });
      }
      other("管理当前连接",()=>$("remote").click());
      return account()?.status==="active"?
        show("编译机已连接",directory.saved.host,"已有授权，可以继续使用。","下一步：选择项目",goToGrant):
        show("编译机已连接",directory.saved.host,"下一步核对登录账户和设备权限。","下一步：设备授权",goToGrant);
    }
    if(busy){
      other("管理连接",()=>$("remote").click());
      return show("正在连接编译机",directory.message||"正在验证 SSH 连接…","连接成功后会自动进入下一步。","正在连接…",null);
    }
    if(directory.phase==="error"&&connecting){
      connecting=false;
      error(directory.message||"连接失败，请检查地址和账户。");
    }
    const trust=!!checkedServer;
    show(trust?"确认编译机身份":"连接编译机",trust?"首次连接需要核对 SSH 指纹。使用密钥登录时，密码留空。":
      "填写存放 EScreen 项目的 Linux 电脑地址，例如 user@192.168.1.20。",
      trust?"请向管理员核对上方指纹。确认一致后再连接。":"使用 VS Code 远程开发时的 SSH 账户。默认端口可留空。",
      trust?"信任并连接":knownServer()?"连接并继续":"检查服务器",()=>{
        if(!ssh.reportValidity())return;
        return run(trust||knownServer()?"正在连接…":"正在检查…",async valid=>{
          const started=await submitStation(valid);
          if(valid())connecting=!!started;
        }).then(()=>{if(step===2&&checkedServer&&!connecting)$("serverPassword").focus();});
      });
  }
  function goToGrant(){
    guide.open(account()?.status==="active"?4:3);
  }
  function permissions(){
    const rows=accounts(), item=account();
    const choices=JSON.stringify(rows.map(g=>[g.id,g.status,g.scope]));
    if(grant.dataset.items!==choices){
      grant.dataset.items=choices;
      grant.replaceChildren(new Option("请选择授权",""),...rows.map(g=>new Option(g.user+" · "+permission(g)+" · "+(g.status==="active"?"已批准":"待确认")+" · "+g.id.slice(-6),g.id)));
    }
    grant.value=item?.id||"";
    $("flowChooseGrant").hidden=rows.length<2;
    $("flowPermissions").hidden=!!rows.length;
    $("flowReview").hidden=!item;

    const policy=item?.scope||scope.value;
    $("flowRisk").dataset.mode=policy;
    $("flowRisk").hidden=!!rows.length&&!item;
    label("flowRisk",programAccess.policies[policy]||"仅允许所选范围内的操作。");
    if(rows.length&&!item)return show("选择设备授权","此账户有多份授权，请选择本次使用的一份。","","下一步：选择项目",null);
    if(item){
      label("flowReview",permission(item)+" · "+programAccess.termLabel(item)+" · "+(item.status==="active"?"已批准":"待你批准"));
      if(item.status==="active"){
        other("管理权限",()=>programAccess.open());
        return show("此账户已有授权","可以沿用这份授权继续选择项目。","","下一步：选择项目",()=>guide.open(4));
      }
      return show("授权申请已发送","等待接板人确认账户、设备和权限。","申请编号："+item.id.slice(-8),
        "查看授权申请",()=>run("等待授权…",valid=>reviewGrant(item,valid)));
    }
    show("为编译账户授权","同一账户下的所有程序都能使用这份授权。","下一步核对申请，只有批准后才会生效。",
      "发送授权申请",()=>{
        if(here()&&!user.reportValidity())return;
        $("flowReply").hidden=true;
        return run("正在申请…",async valid=>{
          const peer=link();
          const params={board:state.board,scope:scope.value,minutes:Number(terms.querySelector(":checked").value)};
          const row=peer?await api("program.request_connected",{...params,user:peer.user,connection:peer.connection}):
            await api("program.request",{...params,user:user.value.trim(),target:"local"});
          if(!valid())return;
          selected=row.id;
          await poll();
          if(valid()&&account()?.id===row.id)await reviewGrant(account(),valid);
        });
      });
  }
  async function reviewGrant(item,valid){
    const result=item.status==="active"?"active":await programAccess.review(item);
    if(!valid()||result==="pending")return;
    if(result==="active"&&account()?.id===item.id&&account().status==="active"){
      guide.open(4);
      notify("设备授权已通过，可以接入项目。");
    }else{
      selected="";
      $("flowReply").hidden=false;
      label("flowReply",result==="rejected"?"授权已拒绝。可以调整权限后重新发送。":"申请已失效，请核对账户和连接。");
    }
  }
  function project(){
    const item=account(), data=route(), view=data?.view;
    const current=item&&item.id===selected&&item.id===view?.account?.id&&view.account.status==="active"&&view.connection===(here()?"":link().connection);
    const projects=current?view.account.projects:[];
    const chosen=current&&view.runner;
    const busy=data.checking||data.attaching;
    $("flowChange").hidden=busy||!projects.length||here();
    label("flowChange",changeFolder?"返回已接入的项目":"选择其他项目文件夹");
    $("flowPath").hidden=busy||!current||!!projects.length&&!changeFolder||here();
    $("flowChooseProject").hidden=busy||changeFolder||!projects.length||projects.length===1&&!!chosen;
    $("flowInstructions").hidden=!current||!!projects.length||!$("flowInstructions").value;
    $("flowResult").hidden=true;
    $("flowSigning").hidden=true;
    if(!item||item.status!=="active"||item.id!==selected)return show("授权已变化","请再次核对当前账户的权限。","","返回设备授权",()=>guide.open(3));
    if(!current||data.error){
      return show("读取项目",data.error||"正在同步编译机上的授权…","",data.reading?"正在同步…":"刷新授权",
        data.reading?null:()=>run("刷新中…",()=>compilerPanel.refresh()));
    }
    const ids=JSON.stringify(projects);
    if(runner.dataset.items!==ids){
      runner.dataset.items=ids;
      runner.replaceChildren(new Option("请选择项目",""),...projects.map(p=>new Option(p.name,p.id)));
    }
    runner.value=chosen?.id||"";
    if(busy)return show("检查项目和键盘","正在核对开发工具和设备连接。","","检查中…",null);
    if(view.account.recovering&&!projects.length){
      $("flowPath").hidden=true;
      return show("正在恢复项目","正在接入之前确认的目录，不需要重新授权。","","接入中…",null);
    }
    if(!projects.length||changeFolder){
      if(here())return show("在 VS Code 中接入项目","用 "+item.user+" 打开可信的 EScreen 项目，把接入说明粘贴到内置 Copilot。",
        copied?"说明已复制。接入后，这里会自动显示项目。":"项目接入后，回到这里检查设备。",
        copied?"再次复制说明":"复制接入说明",()=>run("正在复制…",async valid=>{
          const text=compilerPanel.setupText();
          if(!text)throw new Error("授权已变化，请重新核对。");
          try{await navigator.clipboard.writeText(text);if(valid())copied=true;}
          catch{if(valid())$("flowInstructions").value=text;}
        }));
      const path=folder.value.trim();
      label("flowPathLabel",path||"浏览编译机上的文件夹");
      return show("选择 EScreen 项目","找到 VS Code 打开的 EScreen 文件夹，里面通常有 apps 和 tools。",
        path?"将以 "+item.user+" 检查项目并准备开发签名。下次连接同一账户和键盘时会自动接入此目录。":
          view.account.restore_error?"无法核对原项目目录，请重新选择可信项目。":"选中项目文件夹后，再确认是否信任并检查。",
        path?"信任并检查项目":"选择项目文件夹",path?()=>run("正在接入…",async valid=>{
          if(await compilerPanel.attach(path,valid)&&valid())changeFolder=false;
        }):()=>$("flowPick").click());
    }
    if(!chosen)return show("选择项目","选择本次开发要用的 EScreen 项目。","","检查项目",null);
    const good=data.verified, result=data.last;
    if(good||result){
      $("flowResult").hidden=false;
      $("flowResult").dataset.ready=String(good);
      if(good){
        const resultBox=$("flowResult");
        const facts=[["键盘屏幕","已连接"],["设备授权",permission(item)],["EScreen 项目",chosen.name],["开发环境","检查通过"]];
        const signature=JSON.stringify(facts);
        if(resultBox.dataset.facts!==signature){
          resultBox.dataset.facts=signature;
          resultBox.replaceChildren(...facts.map(([name,value])=>{
            const row=el("div",name);row.append(el("strong",value));return row;
          }));
        }
      }else{
        delete $("flowResult").dataset.facts;
        label("flowResult",data.hint);
      }
      other("查看检查详情",()=>$("pgsOpen").click());
    }
    if(good){
      if(data.signed===false){
        $("flowResult").hidden=true;
        $("flowSigning").hidden=false;
        const sign=data.signing;
        return show(sign.title,"项目检查通过。请核对这台编译机上 "+item.user+" 的开发签名。",
          "只需确认一次。更换密钥时需重新核对。",sign.action,
          sign.run?()=>run("核对中…",sign.run):null);
      }
      paintSteps($("guideSteps"),4);
      return show("连接完成","写下你想实现的效果，再把说明粘贴到 VS Code 内置的 Copilot。","",
      "完成，继续开发",()=>{dialog.close();diagnostics.handoff("customize");});
    }
    if(result?.code==="OK"&&result.sdk!=="OK")return show("项目已连接，开发环境待配置","已找到键盘，编译工具还需要检查。",
      "可以先查看缺少哪些工具，或把诊断信息交给 Copilot。","查看检查结果",()=>{dialog.close();$("pgsOpen").click();});
    show(result?"检查未通过":"检查已接入的项目",chosen.name,"检查只读取设备和开发环境状态。",
      result?"重新检查":"检查并继续",()=>run("正在检查…",()=>compilerPanel.checkProject()));
  }
  function render(){
    if(!step||!dialog.open)return;
    paintSteps($("guideSteps"),step-1);
    manage.hidden=true;
    $("flowContext").hidden=step===2;
    $("guideTry").hidden=true;
    back.disabled=working;
    if(working)return;
    if(stopped||changing||lost||!ready()||state.active||!$("online").classList.contains("on")){
      $("flowContent").hidden=true;
      return show("需要重新确认键盘","请确认键盘保持 USB 连接，且未在执行设备任务。","","返回检测",()=>guide.open(1));
    }
    $("flowContent").hidden=false;
    if(step===2)return server();
    if(link()&&key!==binding()&&approval){
      const restored=accounts().find(g=>g.restored&&g.status==="active"&&g.approval_id===approval);
      if(restored&&route()?.view?.account?.id===restored.id&&route().view.connection===link().connection){
        selected=restored.id;
        key=binding();
        folder.value="";changeFolder=false;
      }
    }
    if((!link()&&!here())||key!==binding()){
      $("flowContent").hidden=true;
      if(approval&&["connecting","retrying"].includes(directory?.phase))
        return show("正在恢复连接","重连后将核对已有授权和项目，不用重新申请。","","正在连接…",null);
      return show("编译机连接已变化","请重新核对连接和账户。","","返回连接编译机",()=>guide.open(2));
    }
    const host=here()?(account()?.user||"本机")+" @ "+directory.host:link().user+" @ "+directory.saved.host.split("@").pop();
    label("flowContext",host+"  →  "+$("board").textContent+" · "+cfg.adb);
    if(step===3)permissions();else project();
  }
  async function run(busy,work){
    if(working||!step)return;
    const rev=epoch, phase=step, origin=binding();
    const valid=()=>dialog.open&&epoch===rev&&!stopped&&!changing&&!lost&&!guest&&!station&&
      ready()&&!state.active&&(phase===2||origin===key&&origin===binding());
    if(!valid())return render();
    working=true;error("");
    $("flowContent").inert=true;
    paintSteps($("guideSteps"),step-1);
    next.disabled=back.disabled=true;
    label("guideNext",busy);
    try{await work(valid);}
    catch(err){if(epoch===rev&&dialog.open)error(err.message||"操作未完成，请重试。");}
    finally{
      if(rev===epoch){
        working=false;
        $("flowContent").inert=false;
        render();
      }
    }
  }
  scope.onchange=render;
  grant.onchange=()=>{selected=grant.value;error("");render();};
  runner.onchange=()=>{compilerPanel.selectProject(runner.value);render();};
  folder.oninput=()=>{error("");render();};
  $("flowChange").onclick=()=>{
    changeFolder=!changeFolder;
    folder.value="";$("flowManual").open=false;
    error("");render();
  };
  $("flowLocal").onclick=()=>{if(!link()&&state.compiler?.local){local=true;goToGrant();}};
  return {home,open,supported,resume,progress,paintSteps,leave,enter,render,get active(){return !!step;},get locked(){return working;},
    local:here,authorized:()=>account()?.status==="active"||route()?.view?.account?.status==="active",
    pending:()=>state.home_programs===1&&supported()&&ready()&&account()?.status==="pending",
    next(){if(!working&&!next.disabled)action?.();}};
})();

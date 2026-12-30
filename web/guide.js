"use strict";

// The keyboard owns the HUB switch. This guide only links to VIA and scans
// the currently selected workstation; it cannot read or toggle the switch.
const guide=(()=>{
  const dialog=$("guide"), target=$("guideTarget");
  const tabs=["接键盘","认屏幕","连工程","提需求","看效果"];
  let page=0, busy=false, lastScan="", scanFailed=false;
  const steps=tabs.map((name,index)=>{
    const button=el("button",(index+1)+" "+name);
    button.onclick=()=>show(index);
    return button;
  });
  $("guideSteps").replaceChildren(...steps);

  function refresh(){
    if(!dialog.open)return;
    if(page===0)$("guideNext").disabled=scanning||!!state.active||busy;
    if(page>=2){lesson(page);return;}
    if(page!==1)return;
    const check=diagnostics.connection(), rows=devices.adb||[];
    const binding=!scanFailed&&!guest&&!cfg.adb&&check.candidates.length>0;
    const key=JSON.stringify([devices,cfg.adb,scanning,!!state.active,!!state.can_bind_adb]);
    if(key===lastScan)return;
    lastScan=key;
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
    $("guideTry").textContent=!scanFailed&&check.kind==="start"?"检测设备":"重新检测";
    $("guideTry").className=!binding&&!ready?"primary":"link";
    $("guideNext").disabled=scanning||busy;
    $("guideNext").className=ready?"primary":"link";
    $("guideNext").textContent=ready?"准备开发":"先看后续步骤";
    $("guideTip").textContent=state.active?"正在执行任务。保持连接，结束后再检测。":guest?
      "绑定只能在接板电脑或有管理权限的工作台上完成。":ready?
      "已匹配设备编号。工作台没有修改设备。":
      "选择屏幕对应的 USB 调试编号，确认后保存绑定。";
    if(scanning)return;
    const serial=devices.serial_error?"检测失败":state.serial.open?"已连接":
      devices.serial?devices.serial.length+" 个端口":"待检测";
    $("guideFacts").replaceChildren(...[["USB 调试 (ADB)",check.badge],["下载设备",check.mode],["串口",serial]].map(([name,value])=>{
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
      $("guideBind").textContent=state.can_bind_adb?"确认绑定":"前往设置";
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
    $("guideSkip").hidden=guest||n!==2||!ready;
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
      else{button="下一步：提需求";action=()=>show(3);}
    }else if(n===3){
      heading="用一句话描述你想要的效果";
      text="例如：做一个 25 分钟的专注时钟，按确认键开始，再按一次暂停。";
      items=["点击「准备需求」，写下目标，或使用示例。","复制说明，粘贴到 VS Code 内置 Copilot 的聊天框。",
        "先让它在模拟器里展示效果。满意后，再明确告诉它要安装哪个应用。"];
      tip="如果连接中断或授权到期，回首页重新连接并复制新说明。";
      button="准备需求";action=()=>{close();diagnostics.handoff("develop");};
    }else{
      heading="在键盘上试一次，才算完成";
      text="查看任务进度，确认应用已安装并启动。";
      items=["已打包：文件还在开发电脑上，键盘没有改变。",
        "已安装：确认应用名称和版本。首次信任开发签名时，需独立核对公钥指纹。",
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
    steps.forEach((button,i)=>button.setAttribute("aria-current",i===n?"step":"false"));
    $("viaHelp").hidden=n!==0;
    $("guideCheck").hidden=n!==1;
    $("guideUsage").hidden=n<2;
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
    }else lesson(n);
    dialog.scrollTop=0;
  }
  function open(n=0){
    scanFailed=false;
    if(!dialog.open)dialog.showModal();
    show(n);
  }
  function pending(value){
    busy=value;
    for(const button of [...steps,$("guideTry"),$("guideNext"),$("guideBack"),$("guideSettings"),$("guideSwitch"),target]){
      button.disabled=value;
    }
    target.onchange();
  }
  function report(text){
    $("guideError").textContent=text;$("guideError").hidden=false;
  }
  async function inspect(){
    if(scanning||busy||state.active)return;
    scanFailed=false;
    pending(true);
    show(1);
    try{await detect(true);}
    catch{scanFailed=true;}
    finally{
      pending(false);
      lastScan="";refresh();
    }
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
      if(dialog.open)show(2);
      notify("已绑定 ADB 设备，未写入屏幕。");
    }catch(err){
      if(err.code==="DEVICES_CHANGED"){
        await detect(true).catch(()=>{scanFailed=true;});
        report("设备列表发生变化，没有保存绑定。请重新核对编号。");
      }else report(err.code==="DEVICE_BUSY"?"请等待任务结束或释放串口输入权。":"未能确认绑定结果，请重新检测并核对设备设置。");
    }finally{pending(false);lastScan="";refresh();}
  };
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
  $("guideSkip").onclick=()=>{dialog.close();if(!homeView.active)$("homeTab").click();};
  $("guideBack").onclick=()=>show(page-1);
  $("guideNext").onclick=()=>{
    if(page===0)return inspect();
    if(page===1)return show(2);
    lesson(page);lessonAction();
  };
  $("guideTry").onclick=()=>{
    if(page===1)return inspect();
    if(page<4)show(page+1);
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
  return {open,refresh};
})();

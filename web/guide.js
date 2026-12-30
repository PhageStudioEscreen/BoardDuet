"use strict";

// The keyboard owns the HUB switch. This guide only links to VIA and scans
// the currently selected workstation; it cannot read or toggle the switch.
const guide=(()=>{
  const dialog=$("guide"), target=$("guideTarget");
  const tabs=["键盘连接","检测绑定","开始使用","更新确认"];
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
    $("guideNext").className=ready?"primary":"";
    $("guideNext").textContent=ready?"下一步":"跳过绑定";
    $("guideTip").textContent=state.active?"正在执行任务。保持连接，结束后再检测。":guest?
      "绑定只能在接板电脑或有管理权限的工作台上完成。":ready?
      "已匹配设备编号。工作台没有修改设备。":
      "检测不等于绑定。日常使用只需 USB 调试，串口和下载设备不必同时出现。";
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
  function show(n){
    page=n;
    steps.forEach((button,i)=>button.setAttribute("aria-current",i===n?"step":"false"));
    $("viaHelp").hidden=n!==0;
    $("guideCheck").hidden=n!==1;
    $("guideUsage").hidden=n!==2;
    $("guideDevelop").hidden=guest;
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
      text.textContent=modelName+" 已装在键盘上，无需单独接线。在连接键盘的电脑上打开 VIA 并选择键盘。";
      tip.textContent="只需打开图中的 USB HUB，不用恢复出厂或升级。开启后回到这里检测。";
      $("guideNext").textContent="检测设备";
      $("guideNext").disabled=scanning||!!state.active;
    }else if(n===1){
      lastScan="";refresh();
    }else if(n===2){
      heading.textContent="用 AI 协作，或在终端里直接输入";
      text.textContent="用你原来的 AI 工具描述想做的功能。可以手动复制需求，不需要配对，也不用在这里填写模型密钥。";
      tip.textContent=guest?"该页面是受限访问，终端输入需要接板人授权。":
        "希望在这里看到 AI 的图文提示？在「AI 协作」里连接 Agent。只收提示不需要授予控制权限。";
      $("guideTry").textContent="打开 ADB Shell";
      $("guideNext").textContent="了解更新";
    }else{
      heading.textContent="先看更新方案，再决定是否写入";
      text.textContent="请 AI 准备固件时，选择「仅提交方案」即可。在接板电脑的任务记录里核对设备、用途、影响和重启计划。看不懂或与需求不符时可以拒绝。";
      tip.textContent="普通开发不需要进入下载模式。写入完成不等于启动成功；若中断或结果未知，先按原请求号核对，不要重复烧录。";
      $("guideTry").textContent="查看任务记录";
      $("guideNext").textContent="完成";
    }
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
  $("guideSwitch").onclick=()=>{dialog.close();$("remote").click();};
  $("guideSettings").onclick=()=>{
    dialog.close();settings("adb");
    if(!station&&["empty","partial","error"].includes(diagnostics.connection().kind)){
      $("toolDetails").open=true;
      $("toolDetails").scrollIntoView({block:"center"});
    }
  };
  $("guideDiagnose").onclick=()=>diagnostics.handoff("connect");
  $("guideDevelop").onclick=()=>diagnostics.handoff("develop");
  $("guideSkip").onclick=()=>dialog.close();
  $("guideBack").onclick=()=>show(page-1);
  $("guideNext").onclick=()=>{
    if(page===0)return inspect();
    if(page===tabs.length-1)dialog.close();else show(page+1);
  };
  $("guideTry").onclick=()=>{
    if(page===1)return inspect();
    dialog.close();
    if(page===2)homeView.terminal("adb");else firmwarePanel.showJobs();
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

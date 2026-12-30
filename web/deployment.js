"use strict";

// Options and receipts come from the approved device. Do not infer installation
// status from a selected package, a submitted request or a successful SSH call.
export default (()=>{
  const panel=$("deployPanel"), picker=$("deployPick"), hint=$("deployHint"), receipt=$("deployReceipt");
  const verbs={install:"安装",rollback:"回滚",restore:"恢复正式版",launch:"启动",uninstall:"卸载"};
  const warnings={
    unofficial:"我已核对非官方来源，了解应用可在键盘上运行原生代码",
    downgrade:"确认切换到较旧版本，已有数据可能不兼容",
    replace_previous:"确认替换上一轮回滚副本；正式版备份不受影响",
    replace_release:"替换现有的正式版备份，旧备份将不再保留",
    switch_app:"允许退出当前应用，未保存的进度可能丢失",
    exit_app:"允许退出正在运行的目标应用，未保存的进度可能丢失",
    remove_app:"删除实机上的应用和回滚版本，保留用户数据",
    remove_system:"这是内置应用，卸载后需要重新安装才能使用，且回滚版本也将删除"
  };
  const errors={
    HAS_ORIGINAL:"此应用有正式版备份，请使用「恢复正式版」。",
    NO_ORIGINAL:"未找到正式版备份，请刷新实机应用。",
    BAD_ORIGINAL:"正式版备份或所需运行库无法核验，未替换应用。",
    UPGRADE_REQUIRED:"请先更新屏幕包管理器，以保护开发版和正式版备份。",
    PKG_UNAVAILABLE:"当前固件的包管理器尚不支持单应用部署，请核对固件版本。",
    UNTRUSTED_SOURCE:"设备尚未信任该签名或应用超出范围。请在「开发设置」核对签名和允许更新的应用。",
    NOT_STAGED:"暂存的应用包已失效，请重新读取列表。", BAD_PACKAGE:"应用包或签名校验失败，请核对来源和平台。",
    NO_SPACE:"键盘存储空间不足。",MISSING_RUNTIME:"缺少匹配的运行库，请准备签名清单指定的版本。",
    ALREADY_INSTALLED:"这一版已经安装或备份，无需重复操作。",VERSION_CONFLICT:"相同版本对应不同内容，请提高版本号后重新打包。",
    MENU_REQUIRED:"暂时无法自动切换，请检查屏幕是否就绪及设备端启动支持。",NO_ROLLBACK:"没有可用的上一版本。",
    APP_RUNNING:"此应用仍在运行，请先退出再试。",
    NOT_INSTALLED:"实机尚未安装此应用。",CHECK_BUSY:"工程正在检查，请稍后刷新应用列表。",
    CLI_INCOMPATIBLE:"请更新编译机上的 PGS CLI 后再试。",
    BAD_SERVICE:"应用的启动入口不匹配。",PLAN_CHANGED:"应用或设备状态已变化，请重新预检。",
    DEPLOY_BUSY:"请先处理上一个应用方案。",DEVICE_BUSY:"设备正忙，请稍后再试。",
    TOO_MANY_PACKAGES:"候选过多，请清理不再需要的暂存包。",
    MANIFEST_CHANGED:"编译期间应用信息有变化。请刷新工程后再试。",
    BAD_MANIFEST:"请检查应用清单中的名称、版本、作者及简介。",
    PACKAGE_FAILED:"编译或打包失败，请检查代码和构建环境。",
    BUILD_TIMEOUT:"编译超时，未安装。",KEY_CHANGED:"签名已变更，请在开发设置中重新核对。",
    KEY_MISSING:"请先在开发设置中核对签名。",REJECTED:"已拒绝发送应用包。",
    STALE_REQUEST:"项目或授权已改变，请刷新核对。",RESULT_UNKNOWN:"结果待核对，请查看任务记录，勿重复提交。",
    CLI_FAILED:"编译工具未完成任务，请检查开发环境和代码。"
  };
  const verb=plan=>plan.backup_only?"更新正式版备份":verbs[plan.pick.split(":")[0]];
  let route=null, epoch=0, busy=false, note="", lastJob="";
  let installed=null, launch=null, revision="";
  function clear(){
    epoch++;busy=false;note=lastJob="";
    installed=launch=null;
    picker.replaceChildren();
    receipt.replaceChildren();
    receipt.hidden=true;
  }
  function card(job,account){
    const plan=job.plan, action=verb(plan), pending=job.state==="pending";
    const box=el("section","","programFile deployCard"+(pending?" pending":""));
    const status={pending:account?"等待你确认":"等待接板人确认",rejected:"已拒绝，未执行",invalidated:"已失效",
      expired:"已过期",writing:"执行中，请保持连接",failed:"执行失败",unknown:"结果待核对",
      succeeded:job.verified==="backed_up"?"已更新正式版备份，未切换应用":job.verified==="restored"?"已核对恢复的正式版":job.verified==="removed"?"已从实机卸载":job.verified==="running"?"已核对运行进程和显示设备":"已核对安装版本，未启动"};
    const before=plan.backup_only?plan.backup_current:/^(install|rollback|restore):/.test(plan.pick)?plan.current:"";
    box.append(el("strong",action+" · "+plan.name+" ("+plan.app+")　"+(before?"v"+before+" → ":"")+"v"+plan.version),
      el("b",status[job.state]||"请核对结果"));
    if(plan.backup_only)box.append(el("p","实机继续使用 v"+plan.current+"。需要切换时，请在工作区点「恢复正式版」。"));
    if(account)box.append(el("p","接板端："+boardLabel(account.board)+" · ADB "+job.target),
      el("p","申请方："+account.user+" · "+account.source+" · "+(job.project||"程序 / Agent")));
    if(plan.original)box.append(el("p","保留正式版备份 v"+plan.original.version+" · "+deviceApps.source(plan.original)));
    box.append(el("p","来源："+plan.source+(pending&&plan.required?" · 预留 "+(plan.required/1048576).toFixed(1)+" MiB":"")+
      (plan.install_runtime?" · 包含配套运行库":"")));
    const details=el("details");
    details.append(el("summary","版本、来源与校验信息"),el("code","运行库："+plan.core),
      el("code",(plan.pick.startsWith("install:")?"包":"应用目录")+" SHA-256："+plan.sha256));
    if(plan.publisher)details.append(el("code","公钥指纹："+plan.publisher));
    details.append(el("code","方案："+plan.token));
    box.append(details,el("code","请求号："+job.request_id));
    if(job.state==="failed")box.append(el("p",errors[job.code]||"操作未通过，请核对设备状态。","error"));
    if(job.state==="unknown")box.append(el("p","可能已经执行。请按原请求号核对，不要再次提交。","error"));
    if(!account||!pending)return box;
    box.append(el("p","只执行本次"+action+"，不刷整机。"+new Date(job.expires*1000).toLocaleTimeString()+" 到期。"));
    const buttons=el("div","","row"), deny=el("button","拒绝方案","danger"), allow=el("button","确认"+action,"primary");
    const checks=plan.risks.map(key=>{
      const label=el("label","","check"), input=el("input");
      input.type="checkbox";input.value=key;
      input.onchange=()=>{allow.disabled=checks.some(c=>!c.checked);};
      const warning=plan.backup_only&&key==="downgrade"?"使用更早的正式版作为备份":warnings[key];
      label.append(input,document.createTextNode(warning));box.append(label);
      return input;
    });
    allow.disabled=checks.length>0;
    async function decide(yes){
      if(guest||changing||account.board!==state.home_board)return;
      for(const field of [allow,deny,...checks])field.disabled=true;
      const params={board:account.board,id:account.id,job:job.job_id,request_id:job.request_id,
        token:plan.token,accept:yes?checks.filter(c=>c.checked).map(c=>c.value):[]};
      try{
        await api(yes?"program.approve_deploy":"program.reject_deploy",params);
        buttons.replaceChildren(el("b",yes?"已确认，正在核对结果":"已拒绝"));
      }catch(err){
        buttons.replaceChildren(el("p",err.code?err.message:"未收到回执，请按原请求号核对，不要重复提交。","error"));
      }finally{await poll();}
    }
    deny.onclick=()=>decide(false);allow.onclick=()=>decide(true);
    buttons.append(deny,allow);box.append(buttons);
    return box;
  }
  function existing(){
    return route?.board?.grants.filter(g=>(combinedScope(g.scope)||g.scope==="deploy")&&g.status==="active")||[];
  }
  $("deployAccess").onclick=()=>{
    const rows=existing();
    if(!rows.length){$("pgsDialog").close();programAccess.open(route,"deploy");return;}
    const select=$("pgsGrant");
    if(rows.length===1){select.value=rows[0].id;select.dispatchEvent(new Event("change"));}
    else notify("请选择对应的部署授权");
    select.focus();
  };
  function update(view,last,checking){
    route=view;
    const change=state.app_receipts?.find(r=>r.state==="succeeded"&&r.action!=="launch");
    const stamp=JSON.stringify([view.id,cfg.adb,change?.request_id]);
    if(stamp!==revision||last?.code!=="OK")installed=null;
    revision=stamp;
    const {account,board,runner}=view, access=$("deployAccess");
    access.hidden=!board||account?.scope==="deploy"||combinedScope(account?.scope)||(!existing().length&&!!station)||view.connected&&!directory.program_link?.deploy;
    access.textContent=existing().length?"选择已有部署授权":"仅申请部署";
    panel.hidden=(!combinedScope(account?.scope)&&account?.scope!=="deploy")||account.status!=="active";
    if(panel.hidden)return;
    $("deploySubmit").textContent=account.scope==="full"?"预检并立即执行":"预检并提交方案";
    // A grant can host multiple projects and independent Agent requests.
    // Only the originating instance may show its receipt here, even after a
    // restart under the same display name. All jobs remain in local review.
    const latest=account.deployment;
    const job=runner&&latest?.project_id===runner.id?latest:null;
    const locked=["pending","writing"].includes(latest?.state)||appActions.building;
    const ok=runner&&last?.code==="OK"&&last.deploy;
    $("deployList").disabled=busy||checking||!ok||locked;
    picker.disabled=$("deployList").disabled||!picker.options.length;
    $("deploySubmit").disabled=picker.disabled||!picker.value;
    const key=job?job.job_id+":"+job.state:"";
    if(lastJob!==key){
      lastJob=key;
      const local=view.connected||board.id==="local";
      receipt.replaceChildren(...(job?[card(job,local?account:null)]:[]));
      receipt.hidden=!job;
      if(job){
        if(locked||job.state==="succeeded")picker.replaceChildren();
        note="";
        if($("pgsDialog").open)receipt.scrollIntoView({block:"nearest"});
      }
    }
    picker.parentElement.hidden=!picker.options.length||locked;
    const next=job?.verified==="installed"?"点「读取应用」选择启动，或在应用工作区点「在实机上启动」。":
      "读取已暂存的签名包和已安装的应用。预检不会修改设备。";
    hint.textContent=busy?"正在核对接板端…":locked?
      (!job?"此授权下有另一项应用操作，请在接板端的本机程序授权中核对。":
        job.state==="writing"?"正在执行，请保持连接。":"请在接键盘的电脑上核对方案。"):
      !runner?"请先接入项目。":!last||last.code!=="OK"?"请先检查设备状态。":
      !ok?"请更新 PGS CLI 和单文件客户端。":note||next;
  }
  // The device list may also include staged packages and rollback copies.
  // Only an exact launch:<id> entry represents the currently installed version.
  function workspace(key,id){
    const setup=compilerPanel.setup?.();
    if(!key||key!==route?.id||key!==setup?.view?.id||!route.runner||station||guest||stopped||lost||changing)
      return {label:"未接入",hint:"接入工程并授权后可在实机启动。"};
    if(!$("online").classList.contains("on")||diagnostics.connection().kind!=="ready")
      return {label:"未连接",hint:"请连接键盘并开启 USB HUB。"};
    const current=window.screenMirror?.foreground;
    if(id==="menu")return {label:"系统桌面",hint:"桌面负责切换应用，无需单独启动。"};
    const grant=state.programs?.find(g=>g.id===route.account?.id);
    if(!grant||grant.status!=="active"||route.account.status!=="active"||!grantInTime(grant)||
       grant.scope!==route.account.scope||!(combinedScope(grant.scope)||grant.scope==="deploy"))
      return {label:"未授权",readOnly:true,hint:"可查看实机信息，当前权限不支持启动应用。"};
    if(state.active||state.loader?.busy)return {label:"设备忙"};
    const job=grant.deployment;
    if(installed&&Date.now()-installed.time>30000)installed=null;
    const pending=job?.state==="pending", writing=job?.state==="writing";
    const item=installed?.apps?.get(id);
    const running=current?.id===id;
    const label=item?.version?"v"+item.version:running?"运行中":"—";
    if(pending||writing)return {label,hint:pending?"等待确认，请查看应用方案。":
      job.plan?.risks?.includes("switch_app")?"正在切换实机应用…":job.plan?.pick.startsWith("uninstall:")?"正在卸载…":"正在执行应用操作…"};
    if(appActions.building)return {label,running};
    if(busy||setup.checking)return {label:item?label:"读取中…",running,hint:launch?.sending?"正在提交请求…":""};
    if(!setup.last)return {label:"检查中…",probe:"check"};
    if(setup.last.code!=="OK"||!setup.last.deploy)
      return {label:"不可用",hint:setup.last.code==="OK"?errors.CLI_INCOMPATIBLE:"请在开发设置中检查设备状态。"};
    if(!installed)return {label:"读取中…",probe:"list"};
    if(installed.error)return {label:"读取失败",hint:installed.error,error:true};
    if(!item)return installed.skipped?{label:"未核实",hint:"部分应用无法核验，请刷新后再试。"}:
      {label:"未安装",build:true,hint:job?.plan?.pick==="uninstall:"+id&&job.verified==="removed"?"已卸载，工程和用户数据已保留。":"可编译并安装到实机。"};
    const result={label,version:item.version,pick:running?null:item.pick,running,build:true,
      uninstall:item.uninstall,system:item.system,original:item.original,originalError:item.original_error};
    if(running)result.hint="替换当前应用或卸载时会先退出。";
    else if(current&&current.id!=="menu"){
      result.hint="启动时会自动退出"+(current.name?"「"+current.name+"」":"当前应用")+"，未保存的进度可能丢失。";
    }
    if(launch?.id!==id)return result;
    if(job?.request_id===launch.request){
      if(job.state==="unknown")return {label,hint:"操作结果待核对，请查看任务记录。",error:true};
      if(job.state==="succeeded"&&job.verified==="running"&&!current)return {...result,hint:"已在实机启动。"};
      if(job.state==="failed")return {...result,hint:errors[job.code]||"操作失败，请查看任务记录。",error:true};
      if(job.state==="rejected")return {...result,hint:"已拒绝本次操作。"};
    }
    if(launch.error)
      return {...(launch.unknown?{label}:result),hint:launch.error,error:true};
    return result;
  }
  function invalidate(force=false){
    if(force||installed&&Date.now()-installed.time>30000)installed=null;
  }
  async function inspect(key,id){
    const {probe}=workspace(key,id);
    if(probe==="check"){
      await compilerPanel.checkProject();
      appWorkspace.updateDetails();
    }else if(probe==="list")await send("list",true);
  }
  function launchInstalled(key,id){
    if(workspace(key,id).pick==="launch:"+id)send("submit",true,id);
  }
  function uninstall(key,id,version){
    const device=workspace(key,id);
    if(device.uninstall!=="uninstall:"+id||version!==device.version)return notify("实机状态已变化，请刷新后再试。");
    return send("submit",true,id,version);
  }
  async function send(step,fromTree=false,id="",removeVersion=""){
    if(busy||!route?.runner)return;
    const {source,connection,board,account,runner}=route, version=epoch;
    const params={compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,
      project:runner.id,step,request_id:crypto.randomUUID().replaceAll("-","")};
    if(combinedScope(account.scope))params.policy=account.scope;
    if(step==="submit"){
      params.pick=fromTree?(removeVersion?"uninstall:":"launch:")+id:picker.value;
      if(removeVersion)params.installed=removeVersion;
      else if(!fromTree&&picker.selectedOptions[0]?.dataset.active)
        params.installed=picker.selectedOptions[0].dataset.active;
      if(fromTree)launch={id,request:params.request_id,sending:true};
    }else if(!fromTree)picker.replaceChildren();
    const stamp=revision;
    busy=true;note="";compilerPanel.render();
    if(fromTree)appWorkspace.updateDetails();
    try{
      const data=(await api("pgs.deploy",params)).deployment;
      if(version!==epoch)return;
      if(step==="list"){
        if(stamp!==revision)return;
        installed={time:Date.now(),skipped:data.installed_complete===true?0:data.skipped,
          apps:new Map(data.items.filter(row=>row.pick==="launch:"+row.app).map(row=>[row.app,row]))};
        if(fromTree)return;
        picker.replaceChildren(new Option("选择要执行的操作",""),...data.items.map(row=>{
          const install=row.pick.startsWith("install:"),active=installed.apps.get(row.app)?.version;
          const backup=install&&active?.endsWith("-dev")&&!row.version.endsWith("-dev");
          const option=new Option((backup?"更新正式版备份":verb(row))+" · "+row.name+" v"+row.version+" · "+row.app+" · "+row.source+
            (install?" · "+row.pick.slice(-8):""),row.pick);
          if(install&&active)option.dataset.active=active;
          return option;
        }));
        note=(data.items.length?(account.scope==="full"?"完全接管：预检通过后立即执行所选操作，包括降级或覆盖旧备份。":"预检后由接板人核对，每次只执行一项。"):"没有候选。先让 AI 暂存已签名的应用包。")+
          (data.skipped?" 已跳过 "+data.skipped+" 个无法核验的候选。":"");
      }else{
        note="已提交，请核对请求号 "+params.request_id+"。";
        picker.replaceChildren();
        await poll();
        if(fromTree&&version===epoch&&route.id===appWorkspace.key&&appWorkspace.selected===id){
          if(data.state==="pending"&&!document.querySelector("dialog[open]"))programAccess.open();
          if(!removeVersion&&["writing","succeeded"].includes(data.state))window.simulator.live();
        }
      }
    }catch(err){
      if(version===epoch)note=errors[err.code]||(step==="submit"?"未确认提交结果，请核对请求号 "+params.request_id+"，不要重复提交。":"无法读取候选，请核对设备和授权。");
      if(fromTree&&version===epoch){
        if(step==="list")installed={time:Date.now(),error:errors[err.code]||"请刷新应用列表或核对设备连接。"};
        else{
          launch.error=note;launch.unknown=!errors[err.code];
          if(appWorkspace.selected===id&&["MENU_REQUIRED","APP_RUNNING"].includes(err.code))window.simulator.live();
          if(["NOT_INSTALLED","PLAN_CHANGED"].includes(err.code))installed=null;
          notify(note);
        }
      }
    }finally{
      if(version===epoch){
        if(launch)launch.sending=false;
        busy=false;compilerPanel.render();appWorkspace.updateDetails();
      }
    }
  }
  $("deployList").onclick=()=>send("list");
  $("deploySubmit").onclick=()=>send("submit");
  picker.onchange=()=>compilerPanel.render();
  $("pgsDialog").addEventListener("close",clear);
  return {clear,update,card,workspace,inspect,launchInstalled,uninstall,invalidate,errors,get busy(){return busy;}};
})();

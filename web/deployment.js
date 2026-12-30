"use strict";

// Options and receipts come from the approved device. Do not infer installation
// status from a selected package, a submitted request or a successful SSH call.
export default (()=>{
  const panel=$("deployPanel"), picker=$("deployPick"), hint=$("deployHint"), receipt=$("deployReceipt");
  const verbs={install:"安装",rollback:"回滚",launch:"启动"};
  const warnings={
    unofficial:"我已核对非官方来源，了解应用可在键盘上运行原生代码",
    downgrade:"确认切换到较旧版本，已有数据可能不兼容",
    replace_previous:"确认替换原回滚备份，只保留当前版本"
  };
  const errors={
    PKG_UNAVAILABLE:"当前固件的包管理器尚不支持单应用部署，请核对固件版本。",
    UNTRUSTED_SOURCE:"设备尚未信任该来源。请在键盘上独立核对来源指纹。",
    NOT_STAGED:"暂存的应用包已失效，请重新读取列表。", BAD_PACKAGE:"应用包或签名校验失败，请核对来源和平台。",
    NO_SPACE:"键盘存储空间不足。",MISSING_RUNTIME:"缺少匹配的运行库，请准备签名清单指定的版本。",
    ALREADY_INSTALLED:"这一版已经安装，不需要重复操作。",VERSION_CONFLICT:"相同版本对应不同内容，请提高版本号后重新打包。",
    MENU_REQUIRED:"请先返回键盘桌面，并确认桌面支持授权启动。",NO_ROLLBACK:"没有可用的上一版本。",
    APP_RUNNING:"该应用已经在运行，请先从键盘返回桌面。",
    BAD_SERVICE:"应用的启动入口不匹配。",PLAN_CHANGED:"应用或设备状态已变化，请重新预检。",
    DEPLOY_BUSY:"请先处理上一个应用方案。",DEVICE_BUSY:"设备正忙，请稍后再试。",
    TOO_MANY_PACKAGES:"候选过多，请清理不再需要的暂存包。"
  };
  const verb=plan=>verbs[plan.pick.split(":")[0]];
  let route=null, epoch=0, busy=false, note="", lastJob="";
  function clear(){
    epoch++;busy=false;note=lastJob="";
    picker.replaceChildren();
    receipt.replaceChildren();
    receipt.hidden=true;
  }
  function card(job,account){
    const plan=job.plan, action=verb(plan), pending=job.state==="pending";
    const box=el("section","","programFile deployCard"+(pending?" pending":""));
    const status={pending:account?"等待你确认":"等待接板人确认",rejected:"已拒绝，未执行",invalidated:"已失效",
      expired:"已过期",writing:"执行中，请保持连接",failed:"执行失败",unknown:"结果待核对",
      succeeded:job.verified==="running"?"已核对运行进程和显示设备":"已核对安装版本，未启动"};
    box.append(el("strong",action+" · "+plan.name+" ("+plan.app+")　"+(plan.current&&action!=="启动"?"v"+plan.current+" → ":"")+"v"+plan.version),
      el("b",status[job.state]||"请核对结果"));
    if(account)box.append(el("p","接板端："+boardLabel(account.board)+" · ADB "+job.target),
      el("p","申请方："+account.user+" · "+account.source+" · "+(job.project||"程序 / Agent")));
    box.append(el("p","来源："+plan.source+(pending&&plan.required?" · 预留 "+(plan.required/1048576).toFixed(1)+" MiB":"")+
      (plan.install_runtime?" · 包含配套运行库":"")));
    const details=el("details");
    details.append(el("summary","版本、来源与校验信息"),el("code","运行库："+plan.core),
      el("code",(action==="安装"?"包":"应用目录")+" SHA-256："+plan.sha256));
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
      label.append(input,document.createTextNode(warnings[key]));box.append(label);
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
    const locked=["pending","writing"].includes(latest?.state);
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
    const next=job?.verified==="installed"?"要启动应用，请先回到键盘桌面，再点「读取应用」选择启动。":
      "读取已暂存的签名包和已安装的应用。预检不会修改设备。";
    hint.textContent=busy?"正在核对接板端…":locked?
      (!job?"此授权下有另一项应用操作，请在接板端的本机程序授权中核对。":
        job.state==="writing"?"正在执行，请保持连接。":"请在接键盘的电脑上核对方案。"):
      !runner?"请先接入项目。":!last||last.code!=="OK"?"请先检查设备状态。":
      !ok?"请更新 PGS CLI 和单文件客户端。":note||next;
  }
  async function send(step){
    if(busy||!route?.runner)return;
    const {source,connection,board,account,runner}=route, version=epoch;
    const params={compiler:source.id,connection,board:board.board,target:board.id,grant:account.id,
      project:runner.id,step,request_id:crypto.randomUUID().replaceAll("-","")};
    if(combinedScope(account.scope))params.policy=account.scope;
    if(step==="submit")params.pick=picker.value;
    else picker.replaceChildren();
    busy=true;note="";compilerPanel.render();
    try{
      const data=(await api("pgs.deploy",params)).deployment;
      if(version!==epoch)return;
      if(step==="list"){
        picker.replaceChildren(new Option("选择要执行的操作",""),...data.items.map(row=>
          new Option(verb(row)+" · "+row.name+" v"+row.version+" · "+row.app+" · "+row.source+
            (row.pick.startsWith("install:")?" · "+row.pick.slice(-8):""),row.pick)));
        note=(data.items.length?(account.scope==="full"?"完全接管：预检通过后立即执行所选操作，包括降级或覆盖旧备份。":"预检后由接板人核对，每次只执行一项。"):"没有候选。先让 AI 暂存已签名的应用包。")+
          (data.skipped?" 已跳过 "+data.skipped+" 个无法核验的候选。":"");
      }else{
        note="已提交，请核对请求号 "+params.request_id+"。";
        picker.replaceChildren();
        await poll();
      }
    }catch(err){
      if(version===epoch)note=errors[err.code]||(step==="submit"?"未确认提交结果，请核对请求号 "+params.request_id+"，不要重复提交。":"无法读取候选，请核对设备和授权。");
    }finally{
      if(version===epoch){busy=false;compilerPanel.render();}
    }
  }
  $("deployList").onclick=()=>send("list");
  $("deploySubmit").onclick=()=>send("submit");
  picker.onchange=()=>compilerPanel.render();
  $("pgsDialog").addEventListener("close",clear);
  return {clear,update,card,get busy(){return busy;}};
})();

"use strict";

// Keep the selected source, layout, preview and jobs scoped to this panel.
const firmwarePanel=(()=>{
  let mode="rockusb", working=false, activePlan=null, lastJobs="";
  let scanId=0, layoutHash="", parameterPath="", images={}, overrides={};

  function configure(){
    const input=$("inputMode");
    if(guest)input.replaceChildren(new Option("选择镜像文件","files"));
    else if(station){
      input.add(new Option("选择镜像文件","files"));
      input.querySelector('[value="folder"]').textContent="服务器目录";
      $("sourceLabel").textContent="Linux 服务器固件目录";
      $("localFolder").firstChild.textContent="服务器目录";
      if(shared||cfg.source)input.value="folder";
    }
  }
  let initialized=false;
  function activate(){
    if(initialized)return;
    initialized=true;
    if(devices.rockusb?.some(d=>d.id&&d.id===cfg.rockusb))mode="rockusb";
    else if(devices.fastboot?.some(d=>d.id===cfg.fastboot)||!state.tools?.rockusb&&state.tools?.fastboot)mode="fastboot";
    applyInputMode();
  }
  function start(){
    if(!homeView.active)activate();
    try{
      const saved=JSON.parse(sessionStorage.getItem(submissionKey())||"[]");
      unconfirmed=saved.filter(row=>typeof row?.plan==="string"&&typeof row.request_id==="string");
    }catch{unconfirmed=[];}
    if(unconfirmed.length){renderUnconfirmed();if(!homeView.active)showJobs();}
  }
  let settingsKey="";
  function renderSettings(){
    window.backupCenterUI?.refresh();
    const panel=$("upgradeSettings");
    panel.hidden=guest||!!station||!state.firmware_settings;
    const op=$("upgradeOp").value,kind=$("upgradeKind").value;
    const online=!!cfg.adb&&!devices.adb_error&&devices.adb?.filter(d=>d.id===cfg.adb).length===1&&
      devices.adb.some(d=>d.id===cfg.adb&&d.state==="device");
    const key=JSON.stringify([cfg.board,cfg.adb,online,panel.hidden,op,kind]);
    if(key!==settingsKey){
      settingsKey=key;
      $("upgradeAck").checked=false;
      $("upgradeNotice").textContent=op==="backup"?
        "我已退出键盘上的相关设置，同意替换这项配置的上次备份。":
        kind==="sources"?"我确认继续信任备份中的软件源与开发者公钥，并恢复原授权范围。":
          "我同意恢复已保存的 Wi-Fi 网络和密码，不覆盖新配置。";
      $("upgradeApply").textContent=op==="backup"?"备份到键盘":"恢复到键盘";
      $("upgradeResult").className="";
      $("upgradeResult").textContent=online?"":"请先连接并绑定键盘，等待 ADB 在线。";
    }
    const busy=working||!!state.active||!!state.loader?.busy;
    for(const id of ["upgradeOp","upgradeKind","upgradeAck"])$(id).disabled=busy||!online;
    $("upgradeApply").disabled=busy||panel.hidden||!online||!$("upgradeAck").checked;
  }
  for(const id of ["upgradeOp","upgradeKind","upgradeAck"])$(id).onchange=renderSettings;
  action("upgradeApply",async()=>{
    renderSettings();
    if($("upgradeApply").disabled)return;
    const op=$("upgradeOp").value,kind=$("upgradeKind").value,key=settingsKey;
    const result=$("upgradeResult");
    working=true;$("upgradeAck").checked=false;render();
    result.className="";result.textContent="正在核对键盘和配置…";
    try{
      const reply=await api("ui.firmware.settings",{op,kind,adb:cfg.adb,confirm:op+":"+kind});
      if(key!==settingsKey)return;
      const messages={saved:"已核对机内备份。只升级系统，不要勾选用户数据或分区表。",
        restored:"已恢复并核对，请在完成所有恢复后重启键盘。",same:"当前配置与备份相同，无需恢复。"};
      result.textContent=messages[reply.status]||"无法核实结果，请先检查键盘。";
    }catch(e){
      if(key===settingsKey){result.className="error";result.textContent=e.message;}
    }finally{working=false;}
  });
  function render(){
    renderSettings();
    if(!guest)renderSftpDialog();
    if($("inputMode").value==="files")fileHint();
    if(useSftp())renderFirmwarePeer();
    $("parts").inert=working;
    $("reboot").disabled=working;
    $("abort").disabled=guest||shared||working;
    const selection=selected();
    $("changeSource").disabled=working||(useSftp()&&!firmwareOnline());
    for(const id of ["inputMode","remoteFolder","rockusb","fastboot"])$(id).disabled=working;
    $("plan").disabled=working||!!state.active||($("inputMode").value!=="files"?
      !layoutHash||!selection.length||selection.some(key=>!images[key]?.path&&!overrides[key]):!filesReady());
    $("source").textContent=cfg.source||"未设置固件目录";$("source").title=cfg.source||"";
    const jobsKey=JSON.stringify([state.jobs,state.pending,state.approvals]);
    if(lastJobs!==jobsKey){lastJobs=jobsKey;renderJobs();}
    if(!deciding&&activePlan?.requested_id&&!state.pending.some(p=>p.plan_id===activePlan.plan_id)){
      activePlan=null;$("preview").close();notify("方案已处理或失效，请查看任务记录");
    }
  }
  function reloadFolder(changed){
    if(changed){
      parameterPath="";
      $("parameterEdit").hidden=true;
      $("parameterFile").setAttribute("aria-expanded","false");
    }
    if(homeView.active){clearScan();initialized=false;}
    else setMode(mode,true);
  }
  function selectRemoteFolder(path){
    setRemoteFolder(path);
    scanPartitions(false);
  }

  let firmwarePeer="", firmwareVersion="", readingFolder=false;
  function useSftp(){return $("inputMode").value==="sftp";}
  let selectedProvider="";
  const providerNames={station:"工作台",agent:"Agent",ssh:"独立 SSH"};
  function sources(){
    return state.firmware_sources||(!station&&state.link?[{...state.link,id:"agent"}]:[]);
  }
  function currentProvider(){return sources().find(row=>row.id===selectedProvider);}
  function firmwareOnline(){return currentProvider()?.phase==="online";}
  function firmwareSource(){
    const saved=currentProvider()?.saved||{};
    return {provider:selectedProvider,folder:$("remoteFolder").value,server:[saved.host,saved.port,saved.fingerprint]};
  }
  function chooseProvider(id){
    selectedProvider=id;
    sessionStorage.setItem("bd-firmware-provider:"+station,id);
    firmwarePeer="";
    scanPartitions(false);
  }
  function updateProviderList(){
    const rows=sources().filter(row=>row.saved.host);
    const select=$("firmwareServer");
    const previous=sessionStorage.getItem("bd-firmware-provider:"+station);
    if(!currentProvider()?.saved.host||(!previous&&currentProvider()?.phase==="idle"&&!layoutHash&&!readingFolder)){
      const preferred=rows.find(row=>row.id===previous&&row.phase==="online")||
        rows.find(row=>row.phase==="online")||rows.find(row=>row.id===previous)||rows[0];
      selectedProvider=preferred?.id||"";
    }
    const labels=rows.map(({id,saved,phase})=>[id,providerNames[id]+" · "+saved.host+
      (saved.port?":"+saved.port:"")+(phase==="online"?"":"（未连接）")]);
    if(!labels.length)labels.push(["","选择编译服务器"]);
    labels.push(["new","＋ 连接其他 SSH 服务器…"]);
    const key=JSON.stringify(labels);
    if(select.dataset.key!==key){
      select.replaceChildren(...labels.map(([id,label])=>new Option(label,id)));
      select.dataset.key=key;
    }
    select.value=selectedProvider;
    select.title=select.selectedOptions[0]?.textContent||"";
    select.disabled=working;
  }
  $("firmwareServer").onchange=()=>{
    const id=$("firmwareServer").value;
    if(id==="new"){
      $("firmwareServer").value=selectedProvider;
      openSftpDialog(true);
    }else chooseProvider(id);
  };
  function setRemoteFolder(path){
    const input=$("remoteFolder");
    input.value=input.title=path;
    requestAnimationFrame(()=>{if(document.activeElement!==input)input.scrollLeft=input.scrollWidth;});
  }
  function clearScan(){
    $("planProblem").hidden=true;
    ++scanId;readingFolder=false;layoutHash=firmwareVersion="";images={};
    $("parts").replaceChildren();$("overrides").replaceChildren();$("overrides").hidden=true;
    $("selected").textContent="已选 0 项";$("parameterFile").textContent="parameter.txt";
    $("parameterFile").title=useSftp()?"使用编译服务器目录中的分区表":"指定分区表路径";
    $("scanStatus").hidden=false;$("scanStatus").className="";
  }
  function renderFirmwarePeer(){
    updateProviderList();
    const link=currentProvider(), online=firmwareOnline();
    const peer=JSON.stringify([selectedProvider,...firmwareSource().server]);
    if(firmwarePeer!==peer){
      firmwarePeer=peer;
      setRemoteFolder(link?.saved.firmware_dir||"");
      clearScan();
    }
    $("firmwareHost").textContent=online?"已连接":link?phases[link.phase]:"服务器";
    $("firmwareHost").classList.toggle("on",online);
    $("firmwareConnect").disabled=working;
    $("firmwareConnect").textContent=selectedProvider==="ssh"?"管理":link&&!online?"连接":"新建 SSH";
    $("scan").disabled=working||readingFolder||!online||!firmwareSource().folder;
    if(!online){
      if(layoutHash||readingFolder)clearScan();
      $("scanStatus").textContent=link?"所选服务器未连接，请重新连接或选择其他服务器。":"可复用已连接的工作台或 Agent，也可新建只读 SSH 连接。";
      $("scanStatus").hidden=false;
    }else if(!layoutHash&&!readingFolder&&!$("scanStatus").className){
      $("scanStatus").textContent=firmwareSource().folder?"点击扫描，预览时仅下载所选镜像。":"点击「浏览」选择编译服务器上的固件目录。";
    }
  }
  $("firmwareConnect").onclick=()=>openSftpDialog(false);
  $("remoteFolder").oninput=e=>{e.target.title=e.target.value;clearScan();renderState();};
  $("remoteFolder").onkeydown=e=>{if(e.key==="Enter")$("scan").click();};
  function selected(){return Array.from($("parts").querySelectorAll("input:checked"),i=>i.value);}
  function updateSelection(){
    const keys=selected();
    $("selected").textContent="已选 "+keys.length+" 项";
    const box=$("overrides");box.replaceChildren();
    if(useSftp()){box.hidden=true;renderState();return;}
    for(const key of keys){
      if(key==="parameter")continue;
      const label=el("label",key),input=el("input");
      input.placeholder=images[key].name||"缺少镜像，请指定完整路径";
      input.value=overrides[key]||"";
      input.classList.toggle("missing",!images[key].path&&!input.value);
      input.oninput=()=>{
        overrides[key]=input.value.trim();
        input.classList.toggle("missing",!images[key].path&&!overrides[key]);renderState();
      };
      label.append(input);box.append(label);
    }
    box.hidden=!box.childElementCount;
    renderState();
  }
  function setMode(name,force=false){
    if(!force && mode===name && scanId)return;
    mode=name;
    overrides={};
    $("rockusb").classList.toggle("selected",mode==="rockusb");
    $("fastboot").classList.toggle("selected",mode==="fastboot");
    $("reboot").checked=mode==="rockusb"?cfg.reset:cfg.reboot;
    $("abort").checked=guest||shared||cfg.abort;
    $("parameterPath").value=parameterPath;
    if($("inputMode").value==="files"){clearScan();renderFiles();}
    else scanPartitions(false);
  }
  async function scanPartitions(preserve=true){
    const remote=useSftp(), oldHash=layoutHash, oldKeys=new Set(selected());
    clearScan();
    const status=$("scanStatus");
    status.textContent="";
    renderState();
    if(remote){
      if(!firmwareOnline()||!firmwareSource().folder)return;
    }else if(!cfg.source){
      status.textContent="点击「浏览」选择固件目录并读取分区。";
      $("scan").disabled=false;
      return;
    }
    const id=scanId;
    readingFolder=true;status.textContent="正在读取分区表…";
    $("scan").disabled=true;
    try{
      const response=remote?await api("firmware.scan",{mode,...firmwareSource()}):
        await api("flash.scan",{mode,parameter_path:parameterPath});
      const result=remote?response.layout:response;
      if(id!==scanId)return;
      if(!result.parameter?.sha256)throw new Error("当前服务尚未加载分区解析器，请在设备空闲时重启服务。");
      images=result;layoutHash=result.parameter.sha256;
      firmwareVersion=remote?response.version:"";
      $("parameterFile").textContent=result.parameter.name;
      $("parameterFile").title=result.parameter.path+(remote?"":" · 点击更换分区表");
      const missing=[],unsupported=[];
      for(const [part,item] of Object.entries(images)){
        const label=el("label","",part==="userdata"?"risk":"");
        const box=el("input");box.type="checkbox";box.value=part;
        box.disabled=!item.supported||(remote&&!item.path);
        box.checked=!box.disabled&&(preserve&&oldHash===layoutHash?oldKeys.has(part):item.checked);
        box.onchange=updateSelection;
        if(!item.supported){
          label.title=part==="parameter"?"Fastboot 只读取分区表，不写入 parameter":"当前模式不支持写入 "+part;
          if(part!=="parameter")unsupported.push(part);
        }else if(!item.path){
          missing.push(part);label.classList.add("missing");label.title=remote?"服务器缺少镜像":"缺少镜像，勾选后可指定本机路径";
        }else label.title=item.path+" · "+item.size+" B";
        label.append(box,el("span",part));$("parts").append(label);
      }
      const notes=[];
      if(missing.length)notes.push("缺少镜像："+missing.join("、"));
      if(unsupported.length)notes.push("当前模式只读："+unsupported.join("、"));
      if(remote)notes.push("预览时仅下载所选镜像，快照仅供本次烧录。");
      status.textContent=notes.join("；");status.hidden=!notes.length;
      updateSelection();
    }catch(err){
      if(id!==scanId)return;
      status.className="error";status.textContent=err.message;
    }finally{
      if(id===scanId){readingFolder=false;$("scan").disabled=false;renderState();}
    }
  }
  $("rockusb").onclick=()=>setMode("rockusb");$("fastboot").onclick=()=>setMode("fastboot");
  $("scan").onclick=()=>{
    if(!$("parameterEdit").hidden)parameterPath=$("parameterPath").value.trim();
    scanPartitions();
  };
  $("parameterFile").onclick=()=>{
    const edit=$("parameterEdit");
    edit.hidden=!edit.hidden;
    $("parameterFile").setAttribute("aria-expanded",String(!edit.hidden));
    if(!edit.hidden)$("parameterPath").focus();
  };
  $("readParameter").onclick=()=>{
    parameterPath=$("parameterPath").value.trim();
    scanPartitions();
  };
  $("parameterPath").onkeydown=e=>{if(e.key==="Enter")$("readParameter").click();};
  function discardPreview(){
    if(activePlan?.sftp&&!activePlan.requested_id)api("flash.discard",{plan:activePlan.plan_id}).catch(()=>{});
    activePlan=null;
  }
  $("preview").onclose=discardPreview;
  const effects={boot:"启动内核",rootfs:"系统及预装程序",userdata:"用户数据（原有内容会被覆盖）",
    uboot:"启动程序",loader:"底层加载程序",parameter:"分区表",trust:"安全启动组件",oem:"厂商文件",
    recovery:"恢复系统",misc:"启动控制信息",erase:"擦除整机存储，所有数据都会丢失",update:"整包升级，可能覆盖系统和用户数据"};
  let requestOnly=false, deciding=false;
  function showPlan(plan){
    activePlan=plan;
    requestOnly=!!((station||guest)&&plan.risks.length||guest&&
      (state.agent_propose||plan.parts.some(k=>!state.agent_parts.includes(k))));
    $("previewTitle").textContent=plan.requested_id?"核对远程更新方案":requestOnly?"提交方案给接板人":"确认烧录计划";
    const area=$("summary");
    area.replaceChildren(el("h3",boardLabel(plan.board)+" · "+plan.mode+" · "+plan.target));
    if(plan.profile)area.append(el("p","预期机型："+plan.profile+"，请核对实物。"));
    if(station)area.prepend(el("strong","接板端："+$("station").selectedOptions[0].textContent));
    if(plan.remote||plan.purpose){
      const note=el("div","","proposalNote");
      note.append(el("b","提交者说明（未经核实）"),el("p",plan.purpose||"未填写用途"));
      area.append(note);
    }
    const system=el("div","","planFacts");
    const special=plan.parts.some(k=>k==="erase"||k==="update");
    system.append(el("b","工作台核对结果"),
      el("p","预览时已匹配绑定设备，执行前会再次检查目标和文件摘要。"),
      el("p","将修改："+plan.parts.map(k=>(effects[k]||"分区")+" ("+k+")").join(" → ")),
      el("p",(special?"由厂商工具决定是否重启":plan.reboot?"完成后重启设备":"不主动重启设备")+" · "+(plan.abort?"失败即停止":"失败继续")),
      el("p","不会自动备份或回滚。恢复可能需要重新烧录，请先备份重要数据。"),
      el("p","请在 "+new Date(plan.expires*1000).toLocaleString()+" 前确认，逾期需重新预览。"));
    if(plan.parts.some(k=>["erase","userdata","update","parameter"].includes(k))){
      system.append(el("strong","这项操作可能清空用户数据，键盘上的配置备份也可能丢失。请先另行备份。","error"));
    }else if(plan.parts.includes("rootfs")){
      system.append(el("strong","本次未选择用户分区。系统分区中的 Wi-Fi、软件源、开发者信任、后装应用和回滚副本仍会被替换。","error"));
    }
    area.append(system);
    if(plan.sftp)area.append(el("p","一次性快照"+(plan.sftp.host?" · "+plan.sftp.host+":"+plan.sftp.folder:"")+
      (plan.requested_id?" · 审批结束或执行后删除。":" · 未提交直接返回将删除。")));
    if(plan.build)area.append(el("p","构建："+plan.build));
    if(plan.requested_id)area.append(el("p",plan.operator+" · 请求号："+plan.requested_id));
    if(plan.risks.length)area.append(el("strong","危险操作："+plan.risks.join(", ")+"，可能导致无法启动或数据丢失！","error"));
    const hashes=el("details");
    hashes.append(el("summary","查看文件摘要（SHA-256）"));
    for(const [part,img] of Object.entries(plan.images)){
      area.append(el("b",part+" · "+img.name+" · "+img.size+" B"+(img.capacity?" / "+img.capacity/1048576+" MiB":"")));
      hashes.append(el("p",part),el("code",img.artifact_id));
    }
    area.append(hashes,el("p",requestOnly?"提交不会直接写入，接板人确认后才会执行。":"确认后将写入真实设备。取消只在步骤之间生效。"));
    $("reject").hidden=!plan.requested_id||guest||!!station;
    $("run").textContent=requestOnly?"提交接板端审批":"确认并开始烧录";
    $("run").className=requestOnly?"primary":"danger";
    $("preview").showModal();
    $("preview").scrollTop=0;
  }
  action("plan",async()=>{
    working=true;
    $("planProblem").hidden=true;
    try{
      renderState();
      if($("inputMode").value==="files")return await planFiles();
      if(useSftp()){
        const id=scanId;
        $("progress").hidden=false;
        $("progress").textContent=station?"正在读取固件并向所选接板端传输一次性快照…":"正在通过 SFTP 下载所选镜像并校验快照…";
        const plan=await api("firmware.plan",{mode,...firmwareSource(),version:firmwareVersion,
          parts:selected(),reboot:$("reboot").checked,abort:$("abort").checked});
        if(id!==scanId){await api("flash.discard",{plan:plan.plan_id});return;}
        showPlan(plan);return;
      }
      if(shared){$("progress").hidden=false;$("progress").textContent="正在校验并传输服务器镜像…";}
      const files=Object.fromEntries(selected().filter(k=>overrides[k]).map(k=>[k,overrides[k]]));
      showPlan(await api("flash.plan",{mode,parts:selected(),overrides:files,reboot:$("reboot").checked,
        abort:$("abort").checked,parameter_path:parameterPath,parameter_sha256:layoutHash}));
    }catch(err){
      if(useSftp()&&["SOURCE_CHANGED","IMAGE_CHANGED","NO_PARAMETER","WRONG_LAYOUT"].includes(err.code)){
        clearScan();$("scanStatus").className="error";$("scanStatus").textContent="固件已变化，请重新扫描。";
      }
      const box=$("planProblem");
      const detail=el("details");detail.append(el("summary","查看错误详情"),el("p",err.message));
      box.replaceChildren(diagnostics.problemCard(diagnostics.previewFailure(err.code),null),detail);
      box.hidden=false;
      box.scrollIntoView({block:"nearest"});
    }finally{working=false;$("progress").hidden=true;}
  });
  function decision(id,fn){
    action(id,async()=>{
      if(deciding)return;
      deciding=true;
      $("reject").disabled=$("run").disabled=true;
      try{await fn();}
      finally{deciding=false;$("reject").disabled=$("run").disabled=false;}
    });
  }
  decision("run",async()=>{
    const plan=activePlan.plan_id;
    const params={plan,request_id:activePlan.requested_id||"web-"+plan};
    if(requestOnly&&!state.approvals)throw new Error("接板电脑不支持提交审批，请检查工作台版本。");
    // A dropped reply is not proof of failure. Persist only the lookup keys,
    // never the confirmation or an instruction to retry a write.
    rememberSubmission(params);
    let result;
    try{
      result=requestOnly?await api("flash.request",params):await api("flash.run",{...params,confirm:plan});
    }catch(err){
      if(!err.code||["STATION_OFFLINE","CONNECTION_ERROR","TIMEOUT","BAD_REQUEST"].includes(err.code)){
        activePlan=null;$("preview").close();renderUnconfirmed();showJobs();return;
      }
      if(err.code!=="APPROVAL_REQUIRED"){
        forgetSubmission(params);
        if(err.code==="STALE_PLAN")$("preview").close();
        throw err;
      }
      result={kind:"approval",state:"pending"};
    }
    forgetSubmission(params);
    activePlan=null;$("preview").close();
    notify(result.kind==="approval"?receiptLabels[result.state]+"，请查看任务记录":"已提交 "+result.job_id);
    showJobs();await poll();
  });
  decision("reject",async()=>{
    const {plan_id:plan,requested_id:request_id}=activePlan;
    await api("flash.reject",{plan,request_id});
    activePlan=null;$("preview").close();
    notify("已拒绝方案，未写入设备");await poll();
  });
  function switchView(jobs){
    $("flash").hidden=jobs;$("jobPanel").hidden=!jobs;
    $("jobsTab").classList.toggle("active",jobs);$("flashTab").classList.toggle("active",!jobs);
  }
  $("jobsTab").onclick=()=>switchView(true);$("flashTab").onclick=()=>switchView(false);
  let lookup=null, unconfirmed=[];
  const submissionKey=()=>"bd-unconfirmed:"+session+":"+station+":"+cfg.board;
  function rememberSubmission(params){
    if(!unconfirmed.some(row=>row.plan===params.plan))unconfirmed.push(params);
    sessionStorage.setItem(submissionKey(),JSON.stringify(unconfirmed));
  }
  function forgetSubmission(params){
    unconfirmed=unconfirmed.filter(row=>row.plan!==params.plan);
    if(unconfirmed.length)sessionStorage.setItem(submissionKey(),JSON.stringify(unconfirmed));
    else sessionStorage.removeItem(submissionKey());
    renderUnconfirmed();
  }
  function renderUnconfirmed(){
    $("submitIssue").hidden=!unconfirmed.length;
    if(!unconfirmed.length)return;
    const problem={title:"未收到提交结果",impact:"接板电脑可能已收到请求，暂时无法确认是否写入。",
      next:"请保持供电，用原请求号核对。查不到记录也不要重复提交。"};
    $("submitHelp").replaceChildren(diagnostics.problemCard(problem,null));
    $("submitId").textContent="原请求号："+unconfirmed[0].request_id+(unconfirmed.length>1?"（共 "+unconfirmed.length+" 条待核实）":"");
  }
  $("dismissSubmission").onclick=()=>forgetSubmission(unconfirmed[0]);
  action("checkSubmission",async()=>{
    const saved=unconfirmed[0];
    try{
      const result=await api("job.find",{request_id:saved.request_id});
      if(result.plan_id!==saved.plan)throw new Error("请求号对应其他方案，请在接板电脑核对。");
      lookup=result;$("findId").value=saved.request_id;
      forgetSubmission(saved);await poll();renderJobs();
    }catch(err){
      if(err.code!=="NO_JOB")throw err;
      notify("暂未查到记录，请在接板电脑核实，不要重复提交。");
    }
  });
  function showJobs(){
    lookup=null;$("findId").value="";
    if(homeView.active)homeView.records();else switchView(true);
    renderJobs();
  }
  $("findForm").onsubmit=async e=>{
    e.preventDefault();
    const value=$("findId").value.trim();
    try{
      lookup=null;
      if(value){
        try{lookup=await api("job.get",{job:value});}
        catch(err){
          if(err.code!=="NO_JOB")throw err;
          lookup=await api("job.find",{request_id:value});
        }
      }
      renderJobs();
    }catch(err){notify(err.message);renderJobs();}
  };
  $("findId").oninput=()=>{if(!$("findId").value){lookup=null;renderJobs();}};
  const receiptLabels={pending:"等待接板人确认",rejected:"已拒绝",withdrawn:"已撤回",expired:"已过期",invalidated:"已失效"};
  function receiptCard(receipt){
    const card=el("div","","job receipt");
    card.append(el("strong",boardLabel(receipt.board)+" · "+receipt.parts.join(", ")+" · "+receiptLabels[receipt.state]),
      el("p","请求号："+receipt.request_id),el("p",receipt.state==="pending"?
        "尚未写入 · 有效至 "+new Date(receipt.expires*1000).toLocaleString():"未执行 · "+new Date(receipt.started*1000).toLocaleString()));
    if(receipt.state==="pending"&&receipt.owner===owner){
      const withdraw=el("button","撤回方案");
      withdraw.onclick=async()=>{
        withdraw.disabled=true;
        try{
          await api("flash.withdraw",{request_id:receipt.request_id,plan:receipt.plan_id});
          notify("已撤回方案，未写入设备");
        }catch(err){notify(err.message);}
        finally{withdraw.disabled=false;await poll();}
      };
      card.append(withdraw);
    }
    return card;
  }
  async function reviewPlan(plan,button){
    // A withdrawal or another review can land between two UI polls. Never
    // substitute a newer request, even if it targets the very same partition.
    button.disabled=true;
    try{
      const current=await api("job.find",{request_id:plan.requested_id});
      if(current.state!=="pending"||current.plan_id!==plan.plan_id){
        await poll();notify("方案已处理或失效，请查看任务记录");return;
      }
      if(!activePlan&&button.isConnected&&button.getClientRects().length&&!$("login").open)showPlan(plan);
    }catch(err){notify(err.message);}
    finally{button.disabled=false;}
  }
  function renderJobs(){
    const receipts=state.approvals||[];
    const pending=state.pending.length||receipts.filter(r=>r.state==="pending").length;
    $("count").textContent=pending?pending+" 待确认":Math.min(100,state.jobs.length+receipts.length);
    $("count").classList.toggle("pending",!!pending);
    const list=$("jobs");list.replaceChildren();
    for(const p of state.pending){
      if(lookup&&lookup.request_id!==p.requested_id)continue;
      const btn=el("button","核对远程方案 · "+p.parts.join(", "),"reviewPlan");
      btn.append(el("small","请求号："+p.requested_id));
      btn.onclick=()=>reviewPlan(p,btn);list.append(btn);
    }
    const recent=[...state.jobs,...receipts].sort((a,b)=>b.started-a.started);
    const jobs=lookup?[recent.find(j=>j.request_id===lookup.request_id)||lookup]:recent.slice(0,100);
    for(const job of jobs){
      // A private file receipt is searchable after revocation or restart,
      // but must never be rendered as a runnable flash plan.
      if(job.kind==="deployment"){
        list.append(deploymentPanel?.card(job,null)||el("p","应用任务 · "+job.state));
        continue;
      }
      if(job.kind==="transfer"){
        const card=el("div","","job receipt");
        const direction=job.direction==="push"?"设备新建文件":"从设备取回文件";
        card.append(el("strong",direction+" · "+(programAccess.fileStates?.[job.state]||job.state)),
          el("p",boardLabel(job.board)+" · ADB "+job.target+" · "+job.user+"（UID "+job.uid+"）"),
          el("code",job.path),el("p","请求号："+job.request_id),el("p","任务号："+job.job_id));
        if(job.sha256)card.append(el("code",job.size+" 字节 · SHA-256："+job.sha256));
        if(job.error)card.append(el("p",job.error,"error"));
        if(job.state==="pending")card.append(el("p","请在本机程序授权中核对文件，不在这里批准。"));
        list.append(card);
        continue;
      }
      if(job.kind==="approval"){
        if(!state.pending.some(p=>p.requested_id===job.request_id))list.append(receiptCard(job));
        continue;
      }
      const card=el("div","","job");
      const title=el("strong",boardLabel(job.board)+" · "+job.parts.join(", ")+" · "+(diagnostics.jobLabels[job.state]||"状态未知"));
      const details=el("p",new Date(job.started*1000).toLocaleString()+" · "+job.owner);
      card.append(title,details,el("code",job.job_id),el("p","请求号："+job.request_id));
      const issue=diagnostics.outcome(job);
      if(issue){
        card.append(diagnostics.problemCard(issue,job));
        const text=job.verification?.error||job.error;
        if(text){
          const more=el("details");more.append(el("summary","查看错误详情"),el("p",text));card.append(more);
        }
      }else card.append(el("p",job.current||job.done.join(" → ")));
      const log=el("button","查看任务输出"),out=el("p");
      log.onclick=async()=>{
        try{
          const r=await api("events",{job:job.job_id});
          out.textContent=r.events.map(e=>e.text).join("\n")||"暂无记录";
        }catch(e){notify(e.message);}
      };
      card.append(log,out);
      if(job===state.jobs[0]&&job.state==="succeeded"&&job.done.includes("reboot")){
        const verify=el("button","验证启动");
        verify.onclick=()=>openVerify(job);card.append(verify);
      }
      if(job.job_id===state.active&&(!(guest||station)||job.owner===owner)){
        const btn=el("button","当前步骤后取消","danger");
        btn.onclick=async()=>{try{await api("job.cancel",{job:job.job_id});notify("已请求安全停止");}catch(e){notify(e.message);}};
        card.append(btn);
      }
      if(job.verification?.ok)card.append(el("p","启动验证通过"));
      list.append(card);
    }
    if(!list.childNodes.length)list.append(el("p","暂无烧录任务。预览计划不会写入设备。"));
  }

  const partsByMode={
    fastboot:["boot","rootfs","uboot","oem","userdata"],
    rockusb:["boot","rootfs","uboot","oem","userdata","loader","parameter","trust","recovery","misc","update","erase"]
  };
  function fileEntries(){
    return Array.from($("fileRows").children,row=>{
      const input=row.querySelector("input");
      return {part:row.querySelector("select").value,file:input.files?.[0]};
    });
  }
  function filesReady(){
    if(guest&&!state.agent_ask&&!state.agent_propose&&!state.control&&!state.agent_parts?.length)return false;
    const entries=fileEntries();
    return entries.length&&entries.every(e=>e.file);
  }
  function addImage(){
    const used=fileEntries().map(e=>e.part);
    const row=el("div","","row"),select=el("select"),input=el("input"),remove=el("button","移除","link");
    for(const k of partsByMode[mode])select.add(new Option(({erase:"擦除 · Loader",update:"整包升级"})[k]||k,k));
    select.value=partsByMode[mode].find(k=>!used.includes(k))||"boot";
    select.setAttribute("aria-label","镜像分区");
    input.type="file";
    input.setAttribute("aria-label","选择镜像");
    input.onchange=()=>{
      const name=input.files[0]?.name.toLowerCase();
      const match=partsByMode[mode].find(k=>k!=="erase"&&name===k+".img"||k==="loader"&&name==="miniloaderall.bin"||
        k==="parameter"&&name==="parameter.txt");
      if(match&&select.value!==match){
        select.value=match;notify("已按文件名匹配 "+match+"，请核对目标分区");
      }
      renderState();
    };
    remove.onclick=()=>{row.remove();renderState();};
    row.append(select,input,remove);$("fileRows").append(row);renderState();
  }
  function renderFiles(){
    $("fileRows").replaceChildren();addImage();
  }
  function fileHint(){
    $("fileHint").textContent=guest&&state.agent_ask?"每次询问：提交后由接板人逐次确认。":
      guest&&state.agent_propose?"仅提交方案：上传后由接板人确认，不会自动写入。":
      guest&&!state.control&&!state.agent_parts?.length?"请在接板电脑的 Agent 权限中选择授权模式并保存。":
      "按分区选择文件。整包或擦除须单独执行。";
  }
  $("addImage").onclick=addImage;
  function applyInputMode(){
    const files=$("inputMode").value==="files", remote=useSftp();
    $("folderPanel").hidden=files;$("filePanel").hidden=!files;
    $("localFolder").hidden=$("source").hidden=remote;
    $("firmwarePeer").hidden=$("remoteFolder").hidden=!remote;
    $("parameterEdit").hidden=true;
    $("parameterFile").disabled=remote;
    $("parameterFile").setAttribute("aria-expanded","false");
    setMode(mode,true);
  }
  $("inputMode").onchange=applyInputMode;

  // A new firmware host only needs SFTP. It never joins a station or installs the Agent.
  let sftpChecked=null, sftpPending=null;
  function sftpEndpoint(){
    return {host:$("sftpHost").value.trim(),port:Number($("sftpPort").value)};
  }
  function knownSftp(){
    const {host,port}=sftpEndpoint();
    return sources().filter(s=>s.saved.host===host&&s.saved.port===port)
      .sort((a,b)=>Number(b.phase==="online")-Number(a.phase==="online"))[0];
  }
  function resetSftpTrust(){
    sftpChecked=null;
    $("sftpPassword").value="";
    $("sftpTrust").hidden=true;
    const known=knownSftp(), active=known?.phase==="online";
    $("sftpLogin").hidden=!known||active;
    $("startSftp").textContent=active?"使用已有连接":known?"连接":"检查服务器";
  }
  function openSftpDialog(fresh){
    const saved=(!fresh&&!firmwareOnline()?currentProvider():sources().find(s=>s.id==="ssh"))?.saved;
    $("sftpHost").value=fresh?"":saved?.host||"";
    $("sftpPort").value=fresh?"":saved?.port||"";
    resetSftpTrust();
    $("sftpDialog").showModal();
    renderSftpDialog();
  }
  function renderSftpDialog(){
    if(!$("sftpDialog").open)return;
    const ssh=sources().find(s=>s.id==="ssh");
    if(!ssh){
      $("sftpForm").hidden=$("sftpActions").hidden=true;
      $("sftpState").hidden=false;
      $("sftpStatus").textContent="请更新并重启当前工作台以使用独立 SSH。";
      return;
    }
    const active=ssh.phase==="online";
    if(active&&sftpPending&&sftpPending.host===ssh.saved.host&&sftpPending.port===ssh.saved.port){
      sftpPending=null;
      $("sftpDialog").close();
      chooseProvider("ssh");
      return;
    }
    $("sftpForm").hidden=ssh.busy;
    $("sftpActions").hidden=!ssh.busy;
    $("useSftpServer").hidden=!active;
    $("stopSftp").textContent=active?"断开此 SSH":"取消连接";
    $("forgetSftp").hidden=!ssh.saved.host;
    $("sftpState").hidden=ssh.phase==="idle"&&!ssh.saved.host;
    $("sftpPeer").textContent=ssh.busy&&!active?"独立 SSH":ssh.saved.host||"独立 SSH";
    $("sftpStatus").classList.toggle("error",ssh.phase==="error");
    $("sftpStatus").textContent=active?"已连接。要更换这条独立连接，请先断开；工作台和 Agent 不受影响。":ssh.message;
  }
  $("sftpHost").oninput=$("sftpPort").oninput=resetSftpTrust;
  $("sftpDialog").onclose=()=>{sftpPending=null;sftpChecked=null;$("sftpPassword").value="";};
  $("sftpForm").onsubmit=async e=>{
    e.preventDefault();
    const button=$("startSftp"), params=sftpEndpoint(), known=knownSftp();
    if(button.disabled)return;
    button.disabled=true;
    try{
      if(known?.phase==="online"){
        $("sftpDialog").close();chooseProvider(known.id);return;
      }
      if(!known&&!sftpChecked){
        const checked=await api("sftp.probe",params);
        if(!$("sftpDialog").open||JSON.stringify(params)!==JSON.stringify(sftpEndpoint()))return;
        sftpChecked=checked;
        $("sftpKey").textContent=checked.fingerprint;
        $("sftpTrust").hidden=$("sftpLogin").hidden=false;
        button.textContent="信任并连接";$("sftpPassword").focus();return;
      }
      const password=$("sftpPassword").value;
      $("sftpPassword").value="";
      const reuse=known&&known.id!=="ssh"?known.id:undefined;
      await api("sftp.connect",{...params,password,key:sftpChecked?.key,reuse,fingerprint:known?.saved.fingerprint});
      sftpPending=params;
      await poll();
    }catch(err){notify(err.message);}
    finally{button.disabled=false;}
  };
  $("useSftpServer").onclick=()=>{$("sftpDialog").close();chooseProvider("ssh");};
  action("stopSftp",async()=>{sftpPending=null;await api("sftp.disconnect");await poll();});
  action("forgetSftp",async()=>{
    await api("sftp.forget");$("sftpHost").value=$("sftpPort").value="";
    await poll();resetSftpTrust();
  });

  async function planFiles(){
    const entries=fileEntries(), parts=entries.map(e=>e.part);
    if(new Set(parts).size!==parts.length)throw new Error("分区不能重复");
    if(parts.length>1&&parts.some(k=>["update","erase"].includes(k)))throw new Error("整包和擦除必须单独执行");
    const params={mode,parts,purpose:$("purpose").value.trim(),reboot:$("reboot").checked,abort:$("abort").checked,images:{},names:{}};
    const progress=$("progress");progress.hidden=false;
    for(const {part,file} of entries){
      params.names[part]=file.name;
      params.images[part]=await upload(file,progress);
    }
    progress.textContent="校验目标与镜像…";
    showPlan(await api("flash.plan",params));
  }
  let verifyJob;
  function openVerify(job){
    verifyJob=job.job_id;$("bootText").value=cfg.boot_text;$("kernel").value="";
    $("verify").showModal();
  }
  $("verifyForm").onsubmit=async e=>{
    e.preventDefault();$("verifyRun").disabled=true;
    try{
      await api("job.verify",{job:verifyJob,text:$("bootText").value,version:$("kernel").value.trim(),timeout:90});
      $("verify").close();notify("启动验证通过");
    }catch(err){notify(err.message);}finally{$("verifyRun").disabled=false;await poll();}
  };

  return {
    configure,start,activate,render,setMode,discardPreview,reloadFolder,selectRemoteFolder,
    useSftp,online:firmwareOnline,source:firmwareSource,currentProvider,
    showJobs,reviewPlan,
    get unresolved(){return unconfirmed.length;},
    get busy(){return working;}
  };
})();

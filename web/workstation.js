"use strict";

// Pairing and approval stay on the computer holding the USB devices.
let checkedHost=null, editing=false;
const phases={idle:"未连接",connecting:"连接中",online:"已连接",retrying:"重连中",error:"连接失败"};
let setupRequired=false, workspaceStarted=false;
const loginForm=$("loginForm"), passcode=$("passcode"), confirmation=$("confirmPassword");

function loginFeedback(message="",field=null){
  $("loginError").hidden=!message;
  $("loginError").textContent=message;
  passcode.removeAttribute("aria-invalid");
  confirmation.removeAttribute("aria-invalid");
  if(field){
    field.setAttribute("aria-invalid","true");
    field.focus();
    field.select();
  }
}
function loginBusy(busy){
  passcode.readOnly=confirmation.readOnly=$("loginSubmit").disabled=busy;
  $("loginSubmit").textContent=busy?(setupRequired?"设置中…":"登录中…"):
    (guest?"进入工作台":setupRequired?"确认":"登录");
}
function login(message=""){
  sessionStorage.removeItem(guest?"rk-guest":"rk-local");
  code="";
  cancelInput();
  document.body.classList.add("locked");
  $("toast").hidden=true;
  loginForm.reset();
  if(!guest){
    $("loginIntro").hidden=true;
    $("loginTitle").textContent=setupRequired?"设置工作台密码":"登录 BoardDuet";
    passcode.setAttribute("aria-label",setupRequired?"新密码":"工作台密码");
    passcode.autocomplete=setupRequired?"new-password":"current-password";
    passcode.enterKeyHint=setupRequired?"next":"done";
    passcode.placeholder=setupRequired?"设置密码（至少 8 个字符）":"输入工作台密码";
    confirmation.hidden=!setupRequired;
    confirmation.required=setupRequired;
  }
  loginBusy(false);
  loginFeedback(message);
  if(!$("login").open){
    for(const dialog of document.querySelectorAll("dialog[open]"))dialog.close();
    $("login").showModal();
  }
  passcode.focus();
}
function checkPasscode(){
  const value=guest?passcode.value.trim():passcode.value;
  if(!value)loginFeedback(guest?"请输入访问码":"请输入密码",passcode);
  else if(!value.trim())loginFeedback("密码不能全为空格",passcode);
  else if(setupRequired&&Array.from(value).length<8)loginFeedback("密码至少需要 8 个字符",passcode);
  else return true;
  return false;
}
async function unlock(password){
  const credentials={v:1,password,setup:setupRequired};
  if(setupRequired)credentials.confirm=confirmation.value;
  const response=await fetch("/unlock",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify(credentials)});
  const result=await response.json();
  if(!result.ok)throw Object.assign(new Error(result.error||"登录失败"),{code:result.code});
  return result.result;
}
$("login").oncancel=e=>e.preventDefault();
loginForm.oninput=()=>loginFeedback();
passcode.onkeydown=e=>{
  if(!setupRequired||e.key!=="Enter"||e.isComposing||passcode.readOnly)return;
  e.preventDefault();
  if(checkPasscode()){
    confirmation.focus();
    confirmation.select();
  }
};
loginForm.onsubmit=async e=>{
  e.preventDefault();
  if($("loginSubmit").disabled||!checkPasscode())return;
  if(setupRequired&&passcode.value!==confirmation.value){
    return loginFeedback(confirmation.value?"两次输入的密码不一致":"请再次输入密码",confirmation);
  }
  loginFeedback();
  loginBusy(true);
  try{
    if(guest){
      code=passcode.value.trim();
      await api("doctor");
    }else code=await unlock(passcode.value);
    sessionStorage.setItem(guest?"rk-guest":"rk-local",code);
  }catch(err){
    code="";
    if(err.code==="ALREADY_SET"||err.code==="SETUP_REQUIRED"){
      setupRequired=err.code==="SETUP_REQUIRED";
      return login(err.message);
    }
    loginBusy(false);
    if(err.code==="BAD_PASSWORD"||err.code==="UNAUTHORIZED"){
      if(!setupRequired)passcode.value="";
      return loginFeedback(err.message,passcode);
    }
    loginFeedback(err.code?err.message:"无法连接工作台，请检查网络后重试");
    return;
  }
  loginForm.reset();
  setupRequired=false;
  // A running terminal and its timers belong to the old session.
  if(workspaceStarted)return location.reload();
  $("login").close();
  await startWorkspace().catch(startupError);
};
$("logout").onclick=async()=>{
  $("logout").disabled=true;
  try{
    if(!guest)await api("ui.logout");
  }finally{
    sessionStorage.removeItem(guest?"rk-guest":"rk-local");
    sessionStorage.removeItem("rk-station");
    location.reload();
  }
};
function startupError(err){
  if($("login").open)return;
  if(lost){
    document.body.classList.remove("locked");
    return;
  }
  clearTimeout(timer);
  $("toast").textContent=err.code?err.message:"无法连接工作台，请检查连接后刷新页面";
  $("toast").hidden=false;
}
let updateCatalog=null,instanceId="",installing=false;
async function boot(){
  const role=await (await fetch("/role")).json();
  guest=role.remote;instanceId=role.instance;
  $("appVersion").textContent="v"+role.version;
  setupRequired=role.private&&role.setup===true;
  code=sessionStorage.getItem(guest?"rk-guest":"rk-local")||"";
  if(setupRequired||!code)return login();
  await startWorkspace();
}
async function startWorkspace(){
  workspaceStarted=true;
  if(!guest){
    $("logout").hidden=false;
    $("logout").textContent="退出登录";
    station=sessionStorage.getItem("rk-station")||"";
    shared=station.startsWith("shared-");
    await refreshStations();
  }
  if(!lost&&!$("login").open)await init();
  if($("login").open)return;
  document.body.classList.remove("locked");
  if(document.activeElement===document.body)focusTerminal();
  if(!guest&&!station){
    $("updates").hidden=false;
    $("updateChannel").value=localStorage.getItem("boardduet-channel")==="preview"?"preview":"stable";
    $("autoUpdate").checked=localStorage.getItem("boardduet-check-updates")==="1";
    checkDaily();
    setInterval(checkDaily,3600000);
  }
}

function checkDaily(){
  if(stopped||!code||guest||station||$("login").open||!$("autoUpdate").checked)return;
  const last=Number(localStorage.getItem("boardduet-last-check"));
  if(!last||Date.now()-last>=86400000)checkUpdate(true);
}
$("autoUpdate").onchange=()=>{
  localStorage.setItem("boardduet-check-updates",$("autoUpdate").checked?"1":"0");
  checkDaily();
};
$("checkUpdate").onclick=()=>checkUpdate(false);
function displayUpdate(automatic=false){
  const preview=$("updateChannel").value==="preview", notice=$("previewNotice");
  const next=updateCatalog?.preview, item=preview?next:updateCatalog;
  const status=$("updateStatus"), links=$("updateLinks"), apply=$("applyUpdate");
  const warning="预览版可能不稳定，请勿用于生产设备。";
  notice.hidden=!preview&&!next?.newer;
  notice.textContent=preview?warning:"另有预览版 v"+next?.latest+"，切换通道后才能安装。"+warning;
  links.replaceChildren();
  links.hidden=apply.hidden=$("releaseNotes").hidden=true;
  if(!updateCatalog)return;
  $("newVersion").textContent=item?.newer?" → v"+item.latest:"";
  $("settings").classList.toggle("hasUpdate",!!(updateCatalog.newer||next?.newer));
  const label=preview?"预览版":"正式版";
  status.hidden=false;
  if(!item?.newer){
    status.textContent=item?.latest?"当前不低于最新"+label+" v"+item.latest:"暂无可用"+label;
  }else{
    const ready=item.downloads.some(file=>file.name===updateCatalog.installer);
    status.textContent=ready?"升级会断开连接并重启工作台，保留配置和密码。"+
        (updateCatalog.installer.endsWith(".deb")?"安装及回滚需要系统授权。":""):
      item.downloads.length?"当前环境请下载后手动安装。":"当前平台的安装包尚未就绪，请稍后再检查。";
    $("releaseNotes").hidden=!item.notes;
    $("releaseNotes").querySelector("p").textContent=item.notes||"";
    for(const file of item.downloads){
      const link=el("a","下载 "+file.name);
      link.href=file.url;link.target="_blank";link.rel="noreferrer";
      links.append(link);
    }
    links.hidden=!item.downloads.length;
    apply.hidden=!ready;
    apply.disabled=!!state.active||installing;
    apply.textContent=state.active?"烧录中，暂不可升级":"立即升级至"+label+" v"+item.latest;
  }
  if(automatic){
    if(updateCatalog.newer)notify("BoardDuet 正式版 v"+updateCatalog.latest+" 已发布。"+
        (next?.newer?"另有预览版 v"+next.latest+"，可能不稳定。":"可在设备设置中查看。"));
    else if(next?.newer)notify("发现预览版 v"+next.latest+"。"+warning);
  }
}
$("updateChannel").onchange=()=>{
  localStorage.setItem("boardduet-channel",$("updateChannel").value);
  displayUpdate();
};
async function checkUpdate(automatic){
  const button=$("checkUpdate"), status=$("updateStatus");
  if(button.disabled||guest||station||installing)return;
  button.disabled=true;
  updateCatalog=null;
  displayUpdate();
  status.hidden=false;
  status.textContent="正在检查 GitHub 发布版本…";
  try{
    const result=await api("ui.update");
    if(stopped||$("login").open)return;
    updateCatalog=result;
    localStorage.setItem("boardduet-last-check",String(Date.now()));
    displayUpdate(automatic);
  }catch(err){
    status.textContent=err.message;
  }finally{
    button.disabled=false;
  }
}
$("applyUpdate").onclick=async()=>{
  if(!updateCatalog||installing||station||guest)return;
  const channel=$("updateChannel").value, preview=channel==="preview";
  const item=preview?updateCatalog.preview:updateCatalog, status=$("updateStatus");
  if(!item?.newer||!confirm((preview?"警告：预览版可能不稳定，请勿用于生产设备。\n":"")+
      "确认安装"+(preview?"预览版":"正式版")+" v"+item.latest+"？工作台将重启，需重新登录。"))return;
  installing=true;
  $("checkUpdate").disabled=$("updateChannel").disabled=$("applyUpdate").disabled=$("stop").disabled=true;
  status.textContent="正在下载并校验安装包，请勿关闭工作台…";
  try{
    await api("ui.upgrade",{channel,version:item.latest,accept_preview:preview});
  }catch(err){
    status.textContent=err.message;
    installing=false;
    $("checkUpdate").disabled=$("updateChannel").disabled=$("applyUpdate").disabled=$("stop").disabled=false;
    return;
  }
  stopped=true;
  sessionStorage.removeItem("rk-local");
  status.textContent="正在安装并重启，请留意接板电脑上的系统授权提示…";
  for(let i=0;i<180;i++){
    await new Promise(resolve=>setTimeout(resolve,1000));
    try{
      const role=await (await fetch("/role",{cache:"no-store"})).json();
      if(role.instance===instanceId)continue;
      if(role.version!==item.latest)alert("升级未完成，已恢复运行 v"+role.version+"。请检查安装权限。");
      location.reload();
      return;
    }catch{}
  }
  status.textContent="尚未重新连接，请检查接板端服务和状态目录中的 update-result.json。";
};
function showTools(){
  const names={adb:"ADB",fastboot:"Fastboot",rockusb:"Rockchip"};
  $("toolList").replaceChildren(...Object.entries(names).map(([k,name])=>{
    const row=el("div","","row");
    row.append(el("span",name,"state"+(state.tools[k]?" on":"")),
      el("code",state.tools[k]?state.tool_paths[k]:"未找到可执行文件","muted"));
    return row;
  }));
  const support=$("usbSupport"),files=state.usb_support||[];
  support.replaceChildren();
  const hint={
    win32:"如 Windows 未识别 Rockchip 设备，请解压 DriverAssitant，运行 DriverInstall.exe。Google USB 驱动仅用于硬件 ID 匹配的设备。",
    darwin:"macOS 无需额外 ADB 驱动。请使用 USB 数据线，解锁 Mac 并允许配件连接。内置 Rockchip 2.44 支持 Intel 和 Apple 芯片。",
    linux:"Linux 无需额外 ADB 驱动。DEB 已包含 USB 规则，安装后请重新插拔。其他安装方式如权限不足，可下载规则放入 /etc/udev/rules.d/ 并重载。无桌面时请检查 plugdev 组。"
  }[state.system];
  support.hidden=!hint&&!files.length;
  if(hint)support.append(el("p",hint));
  for(const name of files){
    const button=el("button","下载 "+name);
    button.type="button";
    button.onclick=async()=>{
      button.disabled=true;
      try{save(await api("ui.usb",{name}),name);}
      catch(err){notify(err.message);}
      finally{button.disabled=false;}
    };
    support.append(button);
  }
}
function renderConnection(){
  const link=state.link;
  if(!link||guest)return;
  const online=link.phase==="online", known=!!link.saved.host;
  $("agent").textContent="高级 · 编译服务器 Agent 接入"+(online?"（已连接）":"");
  if(!$("connection").open)return;
  $("peer").textContent=link.busy&&!online?"编译服务器":link.saved.host||"编译服务器";
  $("linkPhase").textContent=phases[link.phase];
  $("linkPhase").className="state"+(online?" on":"");
  $("linkMessage").textContent=online?"已启用保活和断线重连。关闭网页不会断开连接。":link.message;
  $("linkMessage").hidden=link.message===phases[link.phase];
  $("linkMessage").classList.toggle("error",link.phase==="error");
  $("guestInfo").hidden=!online;
  $("guestUrl").textContent=online?"http://127.0.0.1:"+link.saved.web+"/":"";
  if(!online)hideCode();
  $("linkForm").hidden=link.busy;
  $("grants").hidden=!link.paired;
  $("revoke").parentElement.hidden=!link.paired&&!link.busy;
  $("disconnect").hidden=!link.busy;
  $("revoke").hidden=!link.paired;
  $("grantTitle").textContent="Agent 权限 · "+(state.control?"可交互":state.agent_parts.length?"可下载":"只读")+
    (state.agent_parts.length?" · 自动烧录 "+state.agent_parts.join(", "):"");
  if(link.busy)return;
  const reuse=known&&!editing;
  $("host").disabled=reuse;
  $("editLink").hidden=!known;
  $("editLink").textContent=reuse?"重新配对":"返回已有配对";
  $("portSettings").hidden=reuse;
  $("existingLabel").hidden=!link.paired;
  $("passwordLabel").hidden=!reuse&&!checkedHost;
  $("fingerprintBox").hidden=!checkedHost;
  $("startLink").textContent=reuse?"连接":!checkedHost?"检查服务器":$("existing").checked?"信任并连接":"信任并配对";
  $("pairHint").textContent=reuse?"配对已保存。断线会自动重连，关闭网页不影响连接。":
    $("existing").checked?"沿用已安装的客户端与配对文件，先断开旧的命令行隧道。":
    "将在可信服务器的当前账户安装客户端及凭据。新配对从只读开始。";
}
function fillLink(){
  const s=state.link.saved;
  $("host").value=s.host||"";$("sshPort").value=s.port||"";
  $("webPort").value=s.web||18765;$("rpcPort").value=s.rpc||18766;
  $("auto").checked=!!s.auto;
  $("existing").checked=state.link.paired&&!s.host;
  $("replace").checked=false;$("replace").disabled=$("existing").checked;
  $("portSettings").open=$("existing").checked;
  checkedHost=null;$("password").value="";
  renderConnection();
}
function fillAccess(){
  $("control").checked=state.control;$("allowed").value=state.agent_parts.join(",");
  $("expires").textContent=cfg.expires*1000>Date.now()?"授权到期："+new Date(cfg.expires*1000).toLocaleString():"无有效写入授权";
}
function hideCode(){
  $("codeBox").hidden=true;$("guestCode").textContent="";$("showCode").textContent="查看访问码";
}
$("connection").onclose=()=>{hideCode();$("password").value="";};
action("agent",async()=>{
  $("stations").close();
  await poll();
  cfg=await api("config.get");
  editing=false;$("connection").showModal();fillLink();fillAccess();
});
$("editLink").onclick=()=>{editing=!editing;fillLink();};
for(const id of ["host","sshPort","webPort","rpcPort","existing","replace"]){
  $(id).oninput=()=>{
    checkedHost=null;
    $("replace").disabled=$("existing").checked;
    if($("existing").checked)$("replace").checked=false;
    renderConnection();
  };
}
$("linkForm").onsubmit=async e=>{
  e.preventDefault();
  const button=$("startLink");
  if(button.disabled)return;
  button.disabled=true;
  const reuse=state.link.saved.host&&!editing;
  const params={host:$("host").value.trim(),port:$("sshPort").value,web:$("webPort").value,
    rpc:$("rpcPort").value,existing:$("existing").checked,replace:$("replace").checked,auto:$("auto").checked};
  try{
    if(!reuse&&!checkedHost){
      const data=await api("link.probe",params);
      if(params.host!==$("host").value.trim()||params.port!==$("sshPort").value)return;
      checkedHost=data;
      $("fingerprint").textContent=data.fingerprint;
      renderConnection();$("password").focus();
      return;
    }
    if(!reuse&&params.replace&&!confirm("替换此账户的远程客户端和配对凭据？旧配对将失效。"))return;
    params.password=$("password").value;$("password").value="";
    params.key=checkedHost?.key;
    state.link=await api(reuse?"link.connect":"link.pair",params);
    renderConnection();
  }catch(err){notify(err.message);}
  finally{button.disabled=false;}
};
action("disconnect",async()=>{
  state.link=await api("link.disconnect");editing=false;fillLink();
  notify("连接已断开，已关闭下次启动自动连接");
});
action("revoke",async()=>{
  if(!confirm("撤销本机配对并断开连接？已提交的烧录不会中止，服务器上的旧凭据将失效。"))return;
  state.link=await api("link.revoke");editing=false;fillLink();
  await poll();cfg=await api("config.get");fillAccess();
});
action("showCode",async()=>{
  if(!$("codeBox").hidden)return hideCode();
  $("guestCode").textContent=(await api("link.code")).code;
  $("codeBox").hidden=false;$("showCode").textContent="隐藏访问码";
});
for(const [id,target] of [["copyCode","guestCode"],["copyUrl","guestUrl"]]){
  action(id,async()=>{await navigator.clipboard.writeText($(target).textContent);notify("已复制");});
}
async function saveAccess(readOnly){
  const parts=readOnly?[]:$("allowed").value.split(/[,，\s]+/).filter(Boolean);
  if(parts.some(k=>!["boot","rootfs"].includes(k)))throw new Error("仅 boot、rootfs 可自动授权");
  const control=!readOnly&&$("control").checked;
  cfg=await api("config.set",{agent_control:control,agent_parts:parts,
    minutes:control||parts.length?Number($("minutes").value):0});
  await poll();fillAccess();notify("远端权限已更新");
}
$("grantForm").onsubmit=e=>{e.preventDefault();saveAccess(false).catch(err=>notify(err.message));};
action("readonly",()=>saveAccess(true));
action("stop",async()=>{
  if(!confirm("退出 BoardDuet 服务并断开远程连接？仅关闭网页不影响后台运行。"))return;
  await releaseInput();
  await api("service.stop");
  stopped=true;
  terminalObserver?.disconnect();vt?.dispose();
  document.body.replaceChildren(el("h2","服务已退出 · 重新双击启动器即可使用","stopped"));
});

// Firmware and ADB share the same bounded, ordered upload API.
async function upload(file,status){
  if(!file)throw new Error("请先选择文件");
  const {upload}=await api("artifact.browser",{size:file.size});
  try{
    for(let offset=0;offset<file.size;){
      const bytes=new Uint8Array(await file.slice(offset,offset+512*1024).arrayBuffer());
      let raw="";
      for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192));
      const next=await api("artifact.chunk",{upload,offset,data:btoa(raw)});
      offset=next.offset;
      status.textContent=file.name+" · "+Math.floor(offset/file.size*100)+"%";
    }
    status.textContent="正在校验 "+file.name;
    return (await api("artifact.finish",{upload})).artifact_id;
  }catch(err){
    await api("artifact.abort",{upload}).catch(()=>{});
    throw err;
  }
}
async function downloadFile(info,name,status){
  const chunks=[];
  for(let offset=0;offset<info.size;){
    const r=await api("artifact.read",{artifact_id:info.artifact_id,offset});
    const data=Uint8Array.from(atob(r.data),c=>c.charCodeAt(0));
    if(!data.length||offset+data.length>info.size)throw new Error("下载中断");
    chunks.push(data);offset+=data.length;
    status.textContent="下载中 · "+Math.floor(offset/info.size*100)+"%";
  }
  const a=el("a");a.href=URL.createObjectURL(new Blob(chunks));a.download=name;
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
}
const partsByMode={
  fastboot:["boot","rootfs","uboot","oem","userdata"],
  rockusb:["boot","rootfs","uboot","oem","userdata","loader","parameter","trust","recovery","misc","update","erase"]
};
function fileEntries(){
  return Array.from($("fileRows").children,row=>{
    const input=row.querySelector("input");
    return {part:row.querySelector("select").value,file:input.files?.[0],digest:input.value.trim()};
  });
}
function filesReady(){
  if(guest&&$("inputMode").value==="files"&&!state.control&&!state.agent_parts?.length)return false;
  const entries=fileEntries();
  if($("inputMode").value==="cache")return entries.length&&entries.every(e=>/^[a-f0-9]{64}$/.test(e.digest));
  return entries.length&&($("inputMode").value==="build"?!!$("build").value.trim():entries.every(e=>e.file));
}
function addImage(){
  const used=fileEntries().map(e=>e.part);
  const row=el("div","","row"),select=el("select"),input=el("input"),remove=el("button","移除","link");
  for(const k of partsByMode[mode])select.add(new Option(({erase:"擦除 · Loader",update:"整包升级"})[k]||k,k));
  select.value=partsByMode[mode].find(k=>!used.includes(k))||"boot";
  select.setAttribute("aria-label","镜像分区");
  const cache=$("inputMode").value==="cache";
  input.type=cache?"text":"file";input.hidden=$("inputMode").value==="build";
  if(cache){input.placeholder="SHA-256";input.oninput=renderState;}
  input.setAttribute("aria-label","选择镜像");
  input.onchange=()=>{
    if(cache)return;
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
  const build=$("inputMode").value==="build";
  $("buildLabel").hidden=!build;
  $("fileRows").replaceChildren();addImage();
}
function fileHint(){
  $("fileHint").textContent=$("inputMode").value==="cache"?"使用本机已有的镜像摘要（64 位小写 SHA-256）。":$("inputMode").value==="build"?(station?"从 Linux 服务器固件目录读取构建清单。":"从接板电脑配置的固件目录读取指定版本的 manifest.json。"):
    guest&&!state.control&&!state.agent_parts?.length?"上传需要接板电脑授权。可改用已发布的构建清单。":
    "按分区选择文件。整包或擦除须单独执行。";
}
$("addImage").onclick=addImage;
$("build").oninput=renderState;
$("inputMode").onchange=()=>{
  const folder=$("inputMode").value==="folder";
  $("folderPanel").hidden=!folder;$("filePanel").hidden=folder;
  if(folder)scanPartitions();else renderFiles();
};
async function planFiles(){
  const entries=fileEntries(), parts=entries.map(e=>e.part);
  if(new Set(parts).size!==parts.length)throw new Error("分区不能重复");
  if(parts.length>1&&parts.some(k=>["update","erase"].includes(k)))throw new Error("整包和擦除必须单独执行");
  const params={mode,parts,reboot:$("reboot").checked,abort:$("abort").checked,images:{},names:{}};
  const progress=$("progress");progress.hidden=false;
  if($("inputMode").value==="build")params.build=$("build").value.trim();
  else if($("inputMode").value==="cache")params.images=Object.fromEntries(entries.map(e=>[e.part,e.digest]));
  else for(const {part,file} of entries){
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

const operations={
  adb:{upload:"仅上传到镜像缓存",wait:"等待设备",connect:"网络连接",disconnect:"断开网络",push:"推送文件",pull:"取回文件",log:"读取日志",reboot:"重启设备"},
  serial:{claim:"获取输入权",release:"释放输入权",hex:"发送十六进制",exec:"执行并读取返回码",expect:"等待文本",raw:"保存最近原始数据"}
};
let toolTab,after;
function operationFields(){
  const op=$("operation").value;
  $("pathLabel").hidden=!["push","pull"].includes(op);
  $("uploadLabel").hidden=!["push","upload"].includes(op);
  $("targetLabel").hidden=op!=="reboot";
  $("valueLabel").hidden=!["hex","exec","expect"].includes(op);
  $("valueTitle").textContent={hex:"十六进制字节，如 03",exec:"板端 Shell 命令",expect:"等待出现的文本"}[op]||"";
  $("timeoutLabel").hidden=["claim","release","hex","raw","upload"].includes(op);
  $("utilityHint").textContent=({reboot:"请确认板卡支持所选模式。",exec:"需要设备已登录 POSIX Shell。",
    expect:after===undefined?"只匹配点击执行后的新输出。":"从上次发送的位置开始匹配。",
    log:"读取最近 200 行，需要设备提供 logcat。",push:"推送可能覆盖目标文件。",
    raw:"仅保存最近最多 2000 条串口事件。",connect:"使用设备设置中绑定的 host:port。"})[op]||"";
  $("applyOp").textContent=operations[toolTab][op];
}
action("tools",()=>{
  toolTab=tab;after=undefined;
  $("utilityTitle").textContent=tab==="adb"?"ADB 工具":"串口工具";
  $("operation").replaceChildren(...Object.entries(operations[tab])
    .filter(([k])=>!guest||state.control||["wait","raw","expect"].includes(k)||k==="upload"&&state.agent_parts.length).map(([k,v])=>new Option(v,k)));
  $("utilityOutput").textContent="";$("value").value="";
  operationFields();$("utilities").showModal();
});
$("operation").onchange=()=>{$("value").value="";operationFields();};
$("utilityForm").onsubmit=async e=>{
  e.preventDefault();
  const op=$("operation").value, out=$("utilityOutput"), value=$("value").value;
  const params={timeout:Number($("timeout").value)||30};
  let name=toolTab+"."+op;
  if(["reboot","push"].includes(op)&&!confirm("确认对 "+state.board+" 执行"+operations.adb[op]+"？"))return;
  $("applyOp").disabled=$("operation").disabled=true;
  out.textContent="正在执行…";
  try{
    if(op==="upload"){
      out.textContent="SHA-256: "+await upload($("uploadFile").files[0],out);
      return;
    }
    if(op==="push"||op==="pull"){
      params.path=$("devicePath").value.trim();
      if(!params.path.startsWith("/")||params.path.endsWith("/"))throw new Error("请填写板端文件的绝对路径");
      if(op==="push")params.artifact_id=await upload($("uploadFile").files[0],out);
    }
    if(op==="reboot")params.target=$("rebootTarget").value;
    if(op==="hex"){name="serial.send";params.hex=value;}
    if(op==="exec")params.args=["sh","-c",value];
    if(op==="expect")Object.assign(params,{after,text:value});
    if(op==="raw"){name="serial.tail";params.raw=true;}
    const result=await api(name,params);
    if(op==="hex")after=result.cursor;
    if(op==="pull")await downloadFile(result,params.path.split("/").pop(),out);
    if(op==="raw"){
      const bytes=result.events.map(e=>Uint8Array.from(atob(e.raw),c=>c.charCodeAt(0)));
      const a=el("a");a.href=URL.createObjectURL(new Blob(bytes));a.download="serial.bin";
      a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
    }
    out.textContent=op==="raw"?"已导出":(result.text||JSON.stringify(result,null,2))+
      (op==="exec"?"\n退出码："+result.exit_code:"")+(result.truncated?"\n早期输出已截断":"");
  }catch(err){out.textContent=err.message;}
  finally{$("applyOp").disabled=$("operation").disabled=false;await poll();}
};

// Selection is per browser tab. Reloading resets the terminal, uploads, jobs,
// firmware selection and preview together. An old request always retains its target.
let directory, lost=false, changing=false, pendingSwitch=false, checkedServer=null;
let directoryTimer=0, listRevision=0;
function showOffline(){
  if(!station||lost||changing||$("login").open)return;
  lost=true;
  cancelInput();
  for(const dialog of document.querySelectorAll("dialog[open]"))if(dialog.id!=="stations")dialog.close();
  document.querySelector("main").hidden=true;
  $("unavailable").hidden=false;
  $("settings").disabled=true;
  $("lostMessage").textContent="连接恢复前已暂停操作，不会改用本机设备。";
  $("online").textContent="远程离线";$("online").className="status";
}
async function chooseStation(id){
  $("station").value=station;
  if(changing)return;
  if(station===id){$("stations").close();return;}
  if(working||$("applyOp").disabled){notify("请等待当前文件传输或设备操作完成");return;}
  changing=true;
  if(!lost&&state.serial){
    try{await releaseInput();}catch{cancelInput();}
  }
  sessionStorage.setItem("rk-station",id);
  location.reload();
}
function renderStations(){
  const d=directory, connected=d.phase==="online", selected=d.devices.find(s=>s.id===station);
  const rows=[{id:"",name:"本机直连",board:d.local},...d.devices];
  if(station&&!selected)rows.push({id:station,name:"远程设备",board:"已离线"});
  const select=$("station");
  const key=JSON.stringify(rows);
  if(select.dataset.list!==key){
    select.replaceChildren(...rows.map(s=>new Option(s.name+" · "+s.board,s.id)));
    select.add(new Option("＋ 连接服务器…","add"));
    select.dataset.list=key;
    select.value=station;
    select.hidden=false;
  }
  $("linkLabel").textContent=d.busy?phases[d.phase]:d.devices.length?"连接管理":"远程连接";
  $("remote").classList.toggle("linked",connected||!!d.devices.length);
  $("agent").hidden=!!station;
  if(station&&!selected)showOffline();
  if(lost&&selected&&!changing){
    // A server may still list an unplugged share until its heartbeat expires.
    api("workspace.info").then(()=>{if(!changing)location.reload();}).catch(()=>{});
  }
  if(!$("stations").open)return;
  if($("stationRows").dataset.list!==key){
    $("stationRows").dataset.list=key;
    $("stationRows").replaceChildren(...rows.map(s=>{
      const row=el("button","",station===s.id?"chosen":"");
      row.append(el("strong",s.name+" · "+s.board),el("span",s.id===station?"当前设备":"切换"));
      row.onclick=()=>chooseStation(s.id);
      return row;
    }));
  }
  $("stationState").hidden=d.phase==="idle";
  $("stationName").textContent=connected?d.saved.host:$("serverHost").value||"Linux 工作台";
  $("stationPhase").textContent=phases[d.phase];
  $("stationPhase").className="state"+(connected?" on":"");
  $("stationMessage").textContent=connected?"自动保活中。关闭网页不会断开连接。":d.message;
  $("stationMessage").classList.toggle("error",d.phase==="error");
  $("stationForm").hidden=d.busy;
  $("endSession").hidden=!d.busy;
  $("leaveServer").textContent=connected?"断开连接":"取消连接";
  $("shareState").textContent=connected?(d.saved.share?"已共享本机设备":"本机设备未共享"):"";
  $("connectedClients").hidden=!d.clients.length;
  $("connectedClients").textContent="已连接到本机："+d.clients.join("、");
  $("forgetServer").hidden=!d.saved.host;
}
async function refreshStations(){
  if(stopped||guest||changing||$("login").open)return;
  clearTimeout(directoryTimer);
  const rev=++listRevision;
  try{
    const result=await api("station.list");
    if(rev!==listRevision||stopped||changing)return;
    directory=result;
    renderStations();
    if(pendingSwitch&&result.phase==="online"){
      pendingSwitch=false;
      const incoming=result.devices.find(d=>d.id.startsWith("server-"));
      if(incoming&&!result.saved.share)await chooseStation(incoming.id);
      else $("stations").close();
    }else if(result.phase==="error")pendingSwitch=false;
  }catch(err){
    if(station)showOffline();
    if(!directory)notify(err.message);
  }finally{
    if(!stopped&&!changing&&rev===listRevision)
      directoryTimer=setTimeout(refreshStations,$("stations").open?600:2200);
  }
}
function knownServer(){
  const cfg=directory.saved;
  return cfg.host===$("serverHost").value.trim()&&cfg.port===Number($("serverPort").value);
}
function updateServerForm(){
  checkedServer=null;
  $("serverPassword").value="";
  $("serverTrust").hidden=true;
  $("serverLogin").hidden=!knownServer();
  $("joinServer").textContent=knownServer()?"连接":"检查服务器";
  $("shareHint").hidden=!$("shareDevice").checked;
}
function fillServer(){
  const cfg=directory.saved;
  $("serverHost").value=cfg.host||"";
  $("serverPort").value=cfg.port||"";
  $("serverAuto").checked=!!cfg.auto;
  $("shareDevice").checked=!!cfg.share;
  updateServerForm();
}
$("station").onchange=()=>{
  const id=$("station").value;
  $("station").value=station;
  if(id==="add")$("remote").click();else chooseStation(id);
};
$("serverHost").oninput=$("serverPort").oninput=updateServerForm;
$("shareDevice").onchange=()=>{$("shareHint").hidden=!$("shareDevice").checked;};
$("stations").onclose=()=>{$("serverPassword").value="";};
$("backLocal").onclick=()=>chooseStation("");
$("reconnect").onclick=()=>$("remote").click();
action("remote",async()=>{
  await refreshStations();
  if(!directory)throw new Error("本机服务未连接");
  fillServer();
  $("stations").showModal();renderStations();
  if(!directory.busy)$("serverHost").focus();
});
$("stationForm").onsubmit=async e=>{
  e.preventDefault();
  const btn=$("joinServer");
  if(btn.disabled)return;
  btn.disabled=true;
  const params={host:$("serverHost").value.trim(),port:$("serverPort").value,
    auto:$("serverAuto").checked,share:$("shareDevice").checked};
  try{
    if(!checkedServer&&!knownServer()){
      const reply=await api("station.probe",params);
      if(params.host!==$("serverHost").value.trim()||params.port!==$("serverPort").value)return;
      checkedServer=reply;
      $("serverKey").textContent=reply.fingerprint;
      $("serverTrust").hidden=$("serverLogin").hidden=false;
      btn.textContent="信任并连接";$("serverPassword").focus();
      return;
    }
    params.key=checkedServer?.key;
    params.password=$("serverPassword").value;
    $("serverPassword").value="";
    await api("station.connect",params);
    pendingSwitch=true;
    await refreshStations();
  }catch(err){notify(err.message);}
  finally{btn.disabled=false;}
};
action("leaveServer",async()=>{
  pendingSwitch=false;
  if(station.startsWith("server-")&&state.serial&&!lost)await releaseInput().catch(cancelInput);
  await api("station.disconnect");
  if(station.startsWith("server-")){showOffline();return chooseStation("");}
  await refreshStations();fillServer();
});
action("forgetServer",async()=>{
  await api("station.forget");await refreshStations();fillServer();
});
boot().catch(startupError);

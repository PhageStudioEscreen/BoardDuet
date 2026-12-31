"use strict";

// Pairing and approval stay on the computer holding the USB devices.
let checkedHost=null, editing=false;
const phases={idle:"未连接",connecting:"连接中",online:"已连接",retrying:"重连中",error:"连接失败"};
let updateCatalog=null,instanceId="",installing=false;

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
    status.textContent=ready?"仅重启并更新工作台，保留登录配置、开发环境和工程。"+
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
    return result;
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
      "确认安装"+(preview?"预览版":"正式版")+" v"+item.latest+"？工作台将重启，未记住此设备时需重新登录。"))return;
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
// Tutorial navigation never runs a board command or changes a binding.
$("toggleLogs").onclick=()=>{
  const collapsed=$("timeline").classList.toggle("collapsed");
  $("logs").hidden=collapsed;
  const toggle=$("toggleLogs");
  toggle.setAttribute("aria-expanded",String(!collapsed));
  toggle.title=collapsed?"展开时间线":"收起时间线";
  toggle.setAttribute("aria-label",toggle.title);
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
    darwin:"用 USB 数据线连接键盘，在 VIA 中开启 USB HUB。解锁 Mac，允许配件连接。",
    linux:"请重新插拔键盘。若权限不足，检查 plugdev 组和 /etc/udev/rules.d/ 下的 USB 规则。"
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
let maintainingClient=false;
function clientLabel(link){
  const c=link?.client;
  if(link?.phase!=="online")return "未连接";
  if(link.client_busy||maintainingClient)return "正在校验客户端…";
  if(!c)return "客户端未验证";
  if(!c.notify)return "当前客户端不支持发送图文";
  return c.current?"客户端已验证 · 支持图文":"支持图文 · 客户端与工作台版本不同";
}
function renderConnection(){
  const link=state.link;
  if(!link||guest)return;
  const online=link.phase==="online", known=!!link.saved.host;
  $("agent").textContent=(directory?.program_link?.direct?"独立 Agent 配对":
    station?"本机 Agent 接入":"编译服务器 Agent 接入")+(online?"（已连接）":"");
  if(!$("connection").open)return;
  $("peer").textContent=link.busy&&!online?"编译服务器":link.saved.host||"编译服务器";
  $("linkPhase").textContent=phases[link.phase];
  $("linkPhase").className="state"+(online?" on":"");
  $("linkMessage").textContent=online?"已启用保活和断线重连。关闭网页不会断开连接。":link.message;
  $("linkMessage").hidden=link.message===phases[link.phase];
  $("linkMessage").classList.toggle("error",link.phase==="error");
  $("guestInfo").hidden=!online;
  $("agentClient").hidden=!online;
  if(online){
    const c=link.client;
    $("clientState").textContent=clientLabel(link);
    $("clientDetail").textContent=!("client" in link)?"请先更新并重启工作台服务，再检查客户端。":
      !c?"检查编译电脑上的客户端连接。":
      c.current?"连接验证通过 · "+new Date(c.checked_at*1000).toLocaleString("zh-CN"):
      c.can_update?"可以换成此工作台附带的客户端。只替换程序，保留配对和设备授权。":
      "此客户端不是当前账户的独立常规文件，请由服务器管理员核对安装方式。";
    $("checkClient").disabled=$("updateClient").disabled=!("client" in link)||maintainingClient||link.client_busy;
    $("updateClient").hidden=!c?.can_update;
  }
  $("guestUrl").textContent=online?"http://127.0.0.1:"+link.saved.web+"/":"";
  if(!online)hideCode();
  $("linkForm").hidden=link.busy;
  $("localAgentHint").hidden=!station;
  $("grants").hidden=!!station||!link.paired;
  $("revoke").parentElement.hidden=!link.paired&&!link.busy;
  $("disconnect").hidden=!link.busy;
  $("revoke").hidden=!link.paired;
  $("grantTitle").textContent="Agent 权限 · 当前"+pairedAccess()+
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
    "将在可信服务器的当前账户安装客户端及凭据。配对后默认只读，请在下方设置权限。";
}
function fillLink(){
  const s=state.link.saved;
  $("host").value=s.host||"";$("sshPort").value=s.port||"";
  $("webPort").value=s.web||$("webPort").defaultValue;
  $("rpcPort").value=s.rpc||$("rpcPort").defaultValue;
  $("auto").checked=!!s.auto;
  $("existing").checked=state.link.paired&&!s.host;
  $("replace").checked=false;$("replace").disabled=$("existing").checked;
  $("portSettings").open=$("existing").checked;
  checkedHost=null;$("password").value="";
  renderConnection();
}
const autoParts=Array.from($("allowed").querySelectorAll("input"));
function syncGrantOptions(){
  for(const input of [$("control"),...autoParts]){
    input.disabled=$("propose").checked;
    if(input.disabled)input.checked=false;
  }
}
$("propose").onchange=syncGrantOptions;
function syncAgentMode(){
  const mode=$("agentMode").value;
  $("agentCustom").hidden=mode!=="custom";
  $("agentTerm").hidden=$("minutes").disabled=mode==="read";
  $("agentPolicy").hidden=mode==="custom";
  $("agentPolicy").dataset.mode=mode;
  $("agentPolicy").textContent={
    full:"保存后，独立 Agent 可直接操作串口和 ADB、读写文件、重启设备，自动烧录 boot 和 rootfs。请只授权可信账户。",
    ask:"设备命令、文件收发和烧录逐次确认。设备状态和串口日志仍可读取，不开放连续输入终端。",
    read:"只查看设备和串口输出、发送提示，不允许写入。"
  }[mode]||"";
}
$("agentMode").onchange=syncAgentMode;
function fillAccess(){
  const supported=!!state.compiler?.profiles;
  $("agentModeLabel").hidden=!supported;
  $("agentMode").value=!supported?"custom":state.agent_ask?"ask":state.agent_propose||
    (state.control||state.agent_parts.length)&&pairedAccess()!=="完全接管"?"custom":"full";
  syncAgentMode();
  $("propose").checked=!!state.agent_propose;
  $("control").checked=state.control;
  for(const input of autoParts)input.checked=state.agent_parts.includes(input.value);
  syncGrantOptions();
  const permanent=cfg.expires===null&&cfg.agent_minutes===0;
  $("minutes").value=String(cfg.agent_minutes??(cfg.expires?1440:0));
  $("expires").textContent=permanent?"永久授权，可随时恢复只读":cfg.expires*1000>Date.now()?
    "授权到期："+new Date(cfg.expires*1000).toLocaleString():"当前只读";
}
function hideCode(){
  $("codeBox").hidden=true;$("guestCode").textContent="";$("showCode").textContent="查看访问码";
}
$("connection").onclose=()=>{hideCode();$("password").value="";};
async function maintainClient(update){
  const link=state.link, client=link?.client;
  if(maintainingClient||link?.phase!=="online"||link.client_busy)return;
  if(update&&(!client?.can_update||!confirm("仅更新 "+link.saved.host+" 上的 Agent 客户端？\n"+
    "验证通过后将替换 rkctl-remote，覆盖本地修改。设备绑定和权限保持不变。")))return;
  maintainingClient=true;
  renderConnection();
  try{
    state.link=await api(update?"link.client_update":"link.client_check",update?{confirm:client.check_id}:{});
    notify(update?"客户端已更新并验证。":"客户端连接已验证。");
  }catch(err){notify(err.message);}
  finally{maintainingClient=false;await poll();renderConnection();}
}
$("checkClient").onclick=()=>maintainClient(false);
$("updateClient").onclick=()=>maintainClient(true);
action("agent",async()=>{
  $("stations").close();
  await poll();
  if(!state.link)throw new Error("当前工作台未提供 Agent 连接");
  if(!station)cfg=await api("config.get");
  editing=false;$("connection").showModal();fillLink();
  if(!station)fillAccess();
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
  await poll();
  if(!station){cfg=await api("config.get");fillAccess();}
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
  const mode=readOnly?"read":$("agentMode").value;
  if(state.compiler?.profiles&&mode!=="custom"){
    cfg=await api("config.set",{agent_mode:mode,minutes:mode==="read"?0:Number($("minutes").value)});
    await poll();fillAccess();
    $("agentMode").value=mode;syncAgentMode();
    notify("独立 Agent 当前权限："+pairedAccess());
    return;
  }
  const propose=!readOnly&&$("propose").checked;
  const parts=readOnly||propose?[]:autoParts.filter(input=>input.checked).map(input=>input.value);
  const control=!readOnly&&!propose&&$("control").checked;
  cfg=await api("config.set",{agent_propose:propose,agent_control:control,agent_parts:parts,
    minutes:propose||control||parts.length?Number($("minutes").value):0});
  await poll();fillAccess();notify("远端权限已更新");
}
$("grantForm").onsubmit=e=>{e.preventDefault();saveAccess(false).catch(err=>notify(err.message));};
action("readonly",()=>saveAccess(true));
action("stop",async()=>{
  if(!confirm("退出 BoardDuet 服务并断开远程连接？仅关闭网页不影响后台运行。"))return;
  await releaseInput();
  await api("service.stop");
  stopped=true;
  terminalObserver?.disconnect();vt?.dispose();adbVT?.dispose();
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
const operations={
  adb:{kernel:"读取内核版本",upload:"仅上传到镜像缓存",wait:"等待设备",connect:"网络连接",disconnect:"断开网络",push:"推送文件",pull:"取回文件",log:"读取日志",reboot:"重启设备"},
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
    .filter(([k])=>!guest||state.control||["wait","raw","expect"].includes(k)||
      (state.agent_ask&&["kernel","push","pull","log","reboot","hex","exec"].includes(k))||
      k==="upload"&&(state.agent_ask||state.agent_propose||state.agent_parts.length)).map(([k,v])=>new Option(v,k)));
  $("utilityOutput").textContent="";$("value").value="";
  operationFields();$("utilities").showModal();
});
$("operation").onchange=()=>{$("value").value="";operationFields();};
$("utilityForm").onsubmit=async e=>{
  e.preventDefault();
  const op=$("operation").value, out=$("utilityOutput"), value=$("value").value;
  const params={timeout:Number($("timeout").value)||30};
  let name=toolTab+"."+op;
  if(["reboot","push"].includes(op)&&!confirm("确认对 "+boardLabel(state.board)+" 执行"+operations.adb[op]+"？"))return;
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
    if(op==="kernel"){name="adb.shell";params.args=["uname","-r"];}
    if(op==="reboot")params.target=$("rebootTarget").value;
    if(op==="hex"){name="serial.send";params.hex=value;delete params.timeout;}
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
  renderIdentity(false);
  compilerPanel.offline?.();
  cancelInput();
  for(const dialog of document.querySelectorAll("dialog[open]"))if(dialog.id!=="stations")dialog.close();
  document.querySelector("main").hidden=true;
  $("unavailable").hidden=false;
  $("settings").disabled=true;
  $("views").hidden=true;
  $("lostMessage").textContent="连接恢复前已暂停操作，不会改用本机设备。";
  $("online").textContent="远程离线";$("online").className="status";
}
async function chooseStation(id,openPrograms=false){
  $("station").value=station;
  if(changing)return;
  if(station===id){$("stations").close();return;}
  if(firmwarePanel.busy||$("applyOp").disabled){notify("请等待当前文件传输或设备操作完成");return;}
  changing=true;
  if(!lost&&state.serial){
    await disconnectAdb();
    try{await releaseInput();}catch{cancelInput();}
  }
  sessionStorage.setItem("rk-station",id);
  if(!id&&openPrograms)sessionStorage.setItem("bd-open-programs","1");
  location.reload();
}
function renderStations(){
  const d=directory, connected=d.phase==="online", selected=d.devices.find(s=>s.id===station);
  const rows=[{id:"",name:"本机直连",board:d.local},...d.devices];
  if(station&&!selected)rows.push({id:station,name:"远程设备",board:"已离线"});
  const select=$("station");
  const key=JSON.stringify(rows);
  if(select.dataset.list!==key){
    select.replaceChildren(...rows.map(s=>new Option(s.name+" · "+boardLabel(s.board),s.id)));
    select.add(new Option("＋ 连接服务器…","add"));
    select.dataset.list=key;
    select.value=station;
    select.hidden=false;
  }
  $("linkLabel").textContent=d.busy?phases[d.phase]:d.devices.length?"连接管理":"远程连接";
  $("remote").classList.toggle("linked",connected||!!d.devices.length);
  $("agent").hidden=guest;
  if(state.serial&&!guest)programAccess.render();
  if(state.serial&&!guest)compilerPanel.render();
  homeView.renderSharing();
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
      const name=el("div");
      const source=!s.id?"本机 · "+d.host:s.id.startsWith("shared-")?"对方共享给本机的设备":"远程服务器上的设备";
      name.append(el("strong",s.name+" · "+boardLabel(s.board)),el("p",source));
      row.append(name,el("span",s.id===station?"当前设备":"切换"));
      row.onclick=()=>chooseStation(s.id);
      return row;
    }));
  }
  $("stationState").hidden=d.phase==="idle";
  $("stationName").textContent=connected?d.saved.host:$("serverHost").value||"Linux 工作台";
  $("stationPhase").textContent=phases[d.phase];
  $("stationPhase").className="state"+(connected?" on":"");
  $("stationMessage").textContent=connected?(d.program_link?.direct?
    "直连编译机 · "+d.program_link.user+"。键盘仍在本机，只有获准的程序可访问。":
    "自动保活中。关闭网页不会断开连接。"):d.message;
  $("stationMessage").classList.toggle("error",d.phase==="error");
  $("stationForm").hidden=d.busy;
  $("endSession").hidden=!d.busy;
  $("leaveServer").textContent=connected?"断开连接":"取消连接";
  $("shareState").textContent=connected?(d.saved.share?"已共享本机设备":
    d.program_link?.mode==="program"?"仅受限程序 · 工作台未共享":"本机设备未共享"):"";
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
    window.developmentGuide?.changed();
    if(pendingSwitch&&result.phase==="online"){
      pendingSwitch=false;
      const incoming=result.devices.find(d=>d.id.startsWith("server-"));
      if(result.program_link?.direct){
        if($("stations").open&&!window.simulator?.resume()){
          if(homeView.active&&setupFlow.supported()&&diagnostics.connection().kind==="ready"){
            $("stations").close();
            await poll();
            if(!changing&&!stopped&&!$("login").open&&directory.program_link?.connection===result.program_link.connection)setupFlow.open(3);
          }else programAccess.open();
        }
      }else if(incoming&&!result.saved.share)await chooseStation(incoming.id);
      else $("stations").close();
    }else if(result.phase==="error")pendingSwitch=false;
  }catch(err){
    if(station)showOffline();
    if(!directory)notify(err.message);
  }finally{
    if(!stopped&&!changing&&rev===listRevision)
      directoryTimer=setTimeout(refreshStations,$("stations").open||$("guide").open&&directory?.busy&&directory.phase!=="online"?600:2200);
  }
}
function knownServer(){
  const cfg=directory.saved;
  return cfg.host===$("serverHost").value.trim()&&cfg.port===Number($("serverPort").value);
}
function updateServerForm(){
  const direct=$("serverMode").value==="direct";
  $("shareOption").hidden=direct;
  if(direct)$("shareDevice").checked=false;
  $("serverHint").textContent=direct?
    "填写 VS Code 工程所在电脑的 SSH 登录账户和地址。":
    "使用对方工作台的 SSH 账户登录，选择要操作的设备。";
  checkedServer=null;
  $("serverPassword").value="";
  $("serverTrust").hidden=true;
  $("serverLogin").hidden=!knownServer();
  $("joinServer").textContent=knownServer()?"连接":"检查服务器";
  $("shareHint").hidden=!$("shareDevice").checked;
}
function fillServer(){
  const cfg=directory.saved;
  $("serverModeField").hidden=!directory.supports_direct;
  $("serverMode").value=directory.supports_direct&&(!cfg.host||cfg.direct)?"direct":"station";
  $("serverHost").value=cfg.host||"";
  $("serverPort").value=cfg.port||"";
  $("serverAuto").checked=!!cfg.auto;
  $("shareDevice").checked=!!cfg.share;
  updateServerForm();
}
$("serverMode").onchange=updateServerForm;
$("station").onchange=()=>{
  const id=$("station").value;
  $("station").value=station;
  if(id==="add")$("remote").click();else chooseStation(id);
};
$("serverHost").oninput=$("serverPort").oninput=()=>{
  // Never carry reverse access to another host, account or port.
  $("shareDevice").checked=false;
  updateServerForm();
  if($("guide").open)guide.refresh();
};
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
async function submitStation(stillInGuide=null){
  const btn=$("joinServer");
  if(btn.disabled)return;
  btn.disabled=true;
  const params={host:$("serverHost").value.trim(),port:$("serverPort").value,
    auto:$("serverAuto").checked,share:$("shareDevice").checked,direct:$("serverMode").value==="direct"};
  try{
    if(stillInGuide&&(!params.direct||params.share))throw new Error("请重新核对连接方式。");
    if(!checkedServer&&!knownServer()){
      const reply=await api("station.probe",params);
      if((stillInGuide&&!stillInGuide())||params.host!==$("serverHost").value.trim()||params.port!==$("serverPort").value||
          params.direct!==($("serverMode").value==="direct"))return;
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
    pendingSwitch=!stillInGuide;
    await refreshStations();
    return true;
  }finally{btn.disabled=false;}
}
$("stationForm").onsubmit=async e=>{
  e.preventDefault();
  if($("flowSsh").contains(e.currentTarget))return $("guideNext").click();
  try{await submitStation();}catch(err){notify(err.message);}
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

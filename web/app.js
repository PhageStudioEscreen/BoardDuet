"use strict";
const $ = id => document.getElementById(id);
function showLatency(node,sample){
  const reasons={dns:"DNS 解析失败",timeout:"连接超时",certificate:"证书校验失败",tls:"加密连接失败",
    closed:"连接已关闭",offline:"无法连接",limit:"请求受限",denied:"访问被拒绝",http:"响应异常"};
  const {status,ms}=sample||{};
  const ok=status==="ok"&&Number.isFinite(ms)&&ms>0;
  node.dataset.speed=!ok?"error":ms<250?"fast":ms<400?"good":"slow";
  node.textContent=ok?ms+" ms":reasons[status]||"未能检测";
  return ok;
}
// Share the same five choices between account, Agent and browser approvals.
for(const input of document.querySelectorAll('#programTerm input')){
  const label=input.parentElement.textContent.trim();
  for(const [id,initial] of [["minutes","0"],["rememberMinutes","10080"]]){
    const selected=input.value===initial;
    $(id).add(new Option(label,input.value,selected,selected));
  }
}
// Protocol aliases are never replaced in commands or permission records.
const boardLabel=alias=>alias==="escreen-191"?"键盘屏幕":alias;
function connectedModel(){
  const id=devices.identity;
  if(!cfg.adb||id?.adb!==cfg.adb||typeof id.model!=="string"||devices.adb_error)return "";
  const matches=(devices.adb||[]).filter(row=>row.id===cfg.adb);
  return matches.length===1&&matches[0].state==="device"?id.model:"";
}
function renderIdentity(online){
  const raw=online?connectedModel():"";
  const match=/^(?:PhageStudio )?EScreen (\d+\.\d+)$/i.exec(raw);
  const model=match?"ESCREEN "+match[1]+"‘":raw;
  const alias=state.board==="escreen-191"?"":state.board;
  const ready=online&&diagnostics.connection().kind==="ready";
  const fallback=ready?"已连接设备":"未连接设备";
  const name=model||(online&&(!devices.adb||ready||!cfg.adb)&&alias)||fallback;
  if($("board").textContent!==name){
    if(match)$("board").replaceChildren(name.slice(0,-1),el("span","‘","modelMark"));
    else $("board").textContent=name;
  }
  $("board").title=[raw,"设备别名："+state.board].filter(Boolean).join(" · ");
  $("modelName").textContent=raw||fallback;
  $("modelDetails").textContent=raw?"设备上报":"";
  $("modelDetails").hidden=!raw;
  document.title="BoardDuet · "+name;
}
const combinedScope=scope=>scope==="full"||scope==="ask";
const grantInTime=g=>g.expires===null&&g.minutes===0||Number.isFinite(g.expires)&&g.expires*1000>Date.now();
const pairedAccess=()=>state.agent_ask?"每次询问":state.agent_propose?"仅提交方案":
  state.control&&["boot","rootfs"].every(part=>state.agent_parts?.includes(part))?"完全接管":state.control?"可交互":state.agent_parts?.length?"可暂存":"只读";
const paths = {
 minimize:"M4 9h5V4M20 9h-5V4M4 15h5v5M20 15h-5v5",
 shield:"M12 2 4 5v6c0 5 4 9 8 11 4-2 8-6 8-11V5zM12 7v5m0 4v.1",
 spark:"m10 3 2.4 6.6L19 12l-6.6 2.4L10 21l-2.4-6.6L1 12l6.6-2.4zM19 2v6m-3-3h6",
 edit:"m14 5 5 5M4 20l5-1L21 7a2 2 0 0 0 0-3l-1-1a2 2 0 0 0-3 0L5 15z",
 compare:"M4 4h16v16H4zM12 4v16M7 9h2m6 0h2M7 13h2m6 0h2",
 trash:"M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
 restore:"M3 11a9 9 0 1 1 2 7M3 4v7h7M12 7v5l3 2",
 search:"M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0zm-2 6 5 5",
 message:"M21 14a4 4 0 0 1-4 4H9l-6 4V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3zM7 9h10M7 13h6",
 copy:"M8 8h12v13H8zM4 16H3V3h12v1",
 book:"M12 6v15C9 18 5 18 2 19V4c4-1 7-1 10 2 3-3 6-3 10-2v15c-3-1-7-1-10 2",
 logout:"M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5",
 chevron:"m6 9 6 6 6-6",
 camera:"M3 7h4l2-3h6l2 3h4v13H3zM16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
 monitor:"M3 4h18v13H3zM8 21h8m-4-4v4",
 arrow:"M4 12h16m-6-6 6 6-6 6",
 check:"m5 12 4 4 10-10",
 link:"M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71",
 settings:"M4 6h7m4 0h5M4 18h3m4 0h9M4 12h12m4 0h0M11 4v4m5 2v4M7 16v4",
 plug:"M9 2v6m6-6v6M5 8h14M7 8v4a5 5 0 0 0 10 0V8m-5 9v5",
 refresh:"M20 11a8 8 0 0 0-14-5L3 9m0-6v6h6m-5 4a8 8 0 0 0 14 5l3-3m0 6v-6h-6",
 terminal:"m5 7 5 5-5 5m7 0h7",
 box:"M4 5h16v14H4zM4 9h16m-12 4 2 2-2 2m5 0h3",
 download:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
 flash:"M13 2 4 14h7l-1 8 10-13h-8z",
 list:"M9 5h11M9 12h11M9 19h11M4 5h.1M4 12h.1M4 19h.1",
 clear:"m4 13 9-9 7 7-9 9H8l-4-4zm4-4 7 7m-4 4h10",
 folder:"M3 6V4h7l2 3h9v12H3V6zm0 4h18",
 home:"M3 10l9-7 9 7v11h-7v-7h-4v7H3z",
 up:"M12 20V4m-7 7 7-7 7 7",
 pause:"M8 5v14m8-14v14", play:"M7 4v16l13-8z",
 expand:"M9 4H4v5M15 4h5v5M4 15v5h5m6 0h5v-5",
 collapse:"M4 9h5V4m6 0v5h5M4 15h5v5m6 0v-5h5",
 send:"M21 3 3 10l8 3 3 8 7-18zM11 13 21 3",
 clock:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2",
 chip:"M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
 x:"m6 6 12 12M6 18 18 6"
};
function icon(key) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  const p = document.createElementNS(svg.namespaceURI,"path");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("fill","none");
  svg.setAttribute("stroke","currentColor");
  svg.setAttribute("stroke-width","1.8");
  svg.setAttribute("stroke-linecap","round");
  svg.setAttribute("stroke-linejoin","round");
  p.setAttribute("d",paths[key]); svg.append(p); return svg;
}
document.querySelectorAll("[data-i]").forEach(e=>e.prepend(icon(e.dataset.i)));
document.querySelectorAll("[data-close]").forEach(e=>e.onclick=()=>e.closest("dialog").close());
const el = (tag, text="", css="") => {
  const item = document.createElement(tag);
  item.textContent = text; item.className = css; return item;
};
// Reuse the requesting tab's identifier on refresh, never on a newly opened tab.
const reloading=performance.getEntriesByType("navigation")[0]?.type==="reload";
const session = (reloading&&sessionStorage.getItem("bd-operator"))||"web-"+crypto.randomUUID().slice(0,12);
sessionStorage.setItem("bd-operator",session);
let station="", shared=false, guest=false, code="", owner="本机/"+session, stopped=false;
let cfg={}, state={}, devices={}, tab="adb", paused=false;
// Source checkouts can serve new HTML while the running service still
// has an older static-file allowlist. Keep ordinary connections usable.
let programAccess={render(){},activity(){return "";},open(){notify($("legacyPrograms").textContent);}};
let compilerPanel={render(){},summary(){return "";}};
let deploymentPanel=null;
let events=[], cursor=null, timer, scanning=false;
let vt, fit, terminalObserver, streamReady=false, logTimer=0, renderPending=false, writing=false, generation=0;
let pendingInput="", sending=false, lastKey=0, dropped=false, wasOpen=false;

// Chunked queues: neither a paused tab nor a slow renderer can grow indefinitely.
// All limits are in JS UTF-16 code units, plus a separate cap on object count.
class RecentText {
  constructor(limit, maxBlocks) {
    this.limit=limit; this.maxBlocks=maxBlocks; this.clear();
  }
  clear(){ this.blocks=[]; this.length=0; }
  push(text){
    if(!text)return false;
    let overflow=text.length>this.limit;
    if(overflow)text=text.slice(-this.limit);
    this.blocks.push(text);this.length+=text.length;
    while(this.length>this.limit||this.blocks.length>this.maxBlocks){
      this.length-=this.blocks.shift().length;overflow=true;
    }
    return overflow;
  }
  read(){return this.blocks.join("");}
  take(){
    const blocks=[];
    let size=0;
    while(this.blocks.length && size<16384){
      const text=this.blocks.shift();blocks.push(text);size+=text.length;
    }
    this.length-=size;
    return blocks.join("");
  }
}
const historyText=new RecentText(512*1024,2048);
const displayQueue=new RecentText(128*1024,512);
const plainText=new RecentText(64*1024,512);
const form = $("configForm").elements;
function notify(msg) {
  if(stopped||$("login").open)return;
  const toast = document.activeElement?.closest("dialog[open]")||document.querySelector("dialog[open]")||document.body;
  toast.append($("toast")); $("toast").hidden=false; $("toast").textContent=msg;
  clearTimeout(timer);timer=setTimeout(()=>{if(!stopped)$("toast").hidden=true;},5000);
}
async function api(action, params={}) {
  const headers={"Content-Type":"application/json","X-RK-UI":"1"};
  const sentCode=code;
  if(sentCode)headers.Authorization="Bearer "+sentCode;
  // Device selection must never forward SSH credentials or private inbox requests.
  const local=/^(station|link|sftp|notices|program|pgs)\./.test(action);
  const response=await fetch("/v1",{method:"POST",headers,keepalive:action==="adb.console.close"||action==="flash.discard"||
      action==="ui.development"&&params.op==="progress",
    body:JSON.stringify({v:1,station:local?"":station,action,params:{board:local?state.home_board||directory?.local||cfg.board:cfg.board,...params},session})});
  if(action==="notices.image"&&["image/png","image/jpeg"].includes(response.headers.get("Content-Type")))return response.blob();
  if((action==="ui.usb"||action==="program.client")&&response.headers.get("Content-Type")==="application/octet-stream")return response.blob();
  const data=await response.json();
  if(!data.ok){
    if(data.code==="STATION_OFFLINE"&&station&&!action.startsWith("pgs."))showOffline();
    const unauthorized=data.code==="UNAUTHORIZED";
    const message=unauthorized?(guest?"访问码无效，请重新输入":"登录已过期，请重新登录"):data.error+" · "+data.code;
    if(unauthorized&&sentCode===code)webSession.expired(message);
    throw Object.assign(new Error(message),{code:data.code});
  }
  return data.result;
}
function action(id, fn) {
  $(id).onclick=async e=>{
    e.preventDefault(); $(id).disabled=true;
    try { await fn(); } catch(err) { notify(err.message); }
    finally { if(!stopped){$(id).disabled=false;renderState();} }
  };
}
function save(text,name) {
  const blob=text instanceof Blob?text:new Blob([text],{type:"text/plain;charset=utf-8"});
  const a=el("a");a.href=URL.createObjectURL(blob);
  a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
function card(key,label,sub,status,up,field) {
  const b=el("button","","channel"), symbol=el("span","","sym"), info=el("span","","info");
  symbol.append(icon(key)); info.append(el("strong",label),el("span",sub,"sub"));
  b.append(symbol,info,el("span",status,"state"+(up?" on":"")));
  b.title=sub;b.onclick=()=>settings(field);return b;
}
function renderState() {
  if(stopped||!state.serial) return;
  const s=state.serial, isSerial=tab==="serial", mine=s.owner===owner;
  renderIdentity($("online").classList.contains("on")&&!lost);
  renderConnection();
  if(!guest)programAccess.render();
  if(!guest)compilerPanel.render();
  if(!guest)developerIdentity.refresh();
  if(!guest)appWorkspace.sync();
  firmwarePanel.render();
  if(!guest)loaderSetup.refresh();
  guide.refresh();
  if(!guest)collaboration.render();
  $("tools").textContent=isSerial?"串口工具":"ADB 工具";
  const serving=directory?.clients.length||directory?.phase==="online"&&directory.saved.share;
  const remoteName=directory?.devices?.find(item=>item.id===station)?.name;
  $("access").textContent=station?(remoteName||(shared?"共享设备":"服务器设备")):serving?"设备共享中":
    guest?pairedAccess():pairedAccess()==="只读"?"本机直连":"Agent "+pairedAccess();
  $("access").classList.toggle("open",!!station||!!serving||state.agent_ask||state.agent_propose||state.control||!!state.agent_parts.length);
  const check=diagnostics.connection();
  if(!guest)homeView.render(check);
  const fb=devices.fastboot?.find(d=>d.id===cfg.fastboot);
  const rk=devices.rockusb?.find(d=>d.id&&d.id===cfg.rockusb);
  const adbOnline=!!adbSession?.token||check.kind==="ready";
  const downloadBound=!!(rk||fb)&&check.mode!=="多台下载设备";
  const savedLoader=adbOnline&&cfg.rockusb&&!devices.rockusb?.length&&!devices.fastboot?.length&&!devices.rockusb_error;
  const cards=[
    card("box","ADB",cfg.adb||"未绑定",adbOnline?"在线":check.badge,adbOnline,"adb"),
    card("plug","串口",cfg.port?cfg.port+" · "+cfg.baud+" bps":"仅高级调试需要",s.open?"已连接":"未连接",s.open,"port"),
    card("chip","下载设备",savedLoader?"未进入下载模式 · "+cfg.rockusb:rk?.id||fb?.id||(devices.rockusb?.length||devices.fastboot?.length?"未绑定":"Rockusb / Fastboot"),
      savedLoader?"已绑定":check.mode,downloadBound,devices.fastboot?.length&&!devices.rockusb?.length?"fastboot":"rockusb")
  ];
  const fingerprint=cards.map(c=>c.textContent).join("-");
  if($("channels").dataset.key!==fingerprint){$("channels").replaceChildren(...cards);$("channels").dataset.key=fingerprint;}
  $("details").textContent=paused?"显示已暂停 · 仍在采集":isSerial?
    (s.open?s.port+" · "+cfg.baud+" · "+cfg.bits+cfg.parity+cfg.stop+" / "+cfg.newline:"未连接 · "+cfg.bits+cfg.parity+cfg.stop+" / "+cfg.newline):
    (adbSession?.token?"已连接":adbSession?"连接中…":cfg.adb?"等待连接":"未绑定设备");
  $("details").classList.toggle("live",isSerial?s.open:!!adbSession?.token);
  if(wasOpen!==s.open){
    cancelInput();wasOpen=s.open;
    if(s.open){vt?.reset();historyText.clear();plainText.clear();displayQueue.clear();dropped=false;}
  }
  $("lease").hidden=!isSerial||!s.open||!s.owner||((guest||station)&&!mine);
  $("lease").textContent=mine?"释放输入权":"接管输入权";
  $("lease").disabled=!!state.active;
  $("connect").textContent=isSerial?(s.open?"断开串口":"连接串口"):adbSession?"断开 Shell":cfg.adb?"连接 Shell":"绑定 ADB";
  $("connect").hidden=!isSerial&&!cfg.adb&&!guest;
  $("connect").disabled=!!state.active||(guest&&!state.control)||(!isSerial&&
    (adbSession?!adbSession.token:paused||!adbVT));
  $("interrupt").hidden=isSerial?!s.open:!adbSession?.token;
  $("interrupt").disabled=!(isSerial?canType():canTypeAdb());
  $("inputHint").textContent=state.active?"烧录中 · 仅查看":paused?"继续显示后可输入":
    guest&&state.agent_ask?"每次询问 · 请使用工具提交操作":guest&&!state.control?"只读 · 请在接板电脑授权":!isSerial?
    (adbSession?.token?"直接输入 · 回车执行":cfg.adb?"点击终端或直接键入":""):
    !s.open?"":!streamReady?"正在连接实时通道…":s.owner&&!mine?"其他会话输入中":mine?"本窗口输入中":"点击终端直接输入";
  if(adbVT)adbVT.options.disableStdin=!canTypeAdb();
  $("dropped").hidden=!(isSerial?dropped:adbDropped);
  $("terminal").classList.toggle("interactive",isSerial&&canType());
  if(vt)vt.options.disableStdin=!canType();
  $("emptyTitle").textContent=isSerial?"连接串口终端":cfg.adb?"进入 ADB Shell":"绑定 ADB 设备";
  $("emptyText").textContent=guest&&state.agent_ask?"请从下方工具提交单次操作，由接板人确认。":
    guest&&!state.control?"当前只读，请在接板电脑上连接设备或授权":isSerial?
    "选择串口和波特率，连接后直接输入":cfg.adb?"点击终端或直接键入，连接后按回车执行命令":"用 USB 连接键盘，在 VIA 的「通用配置」打开 USB HUB，然后检测。";
  $("bind").hidden=guest||(isSerial?s.open:!!cfg.adb);
  $("bind").querySelector("span").textContent=isSerial?"配置串口":"绑定 ADB";
  $("openGuide").hidden=guest||(!isSerial&&!!cfg.adb);
  if(!installing&&!$("applyUpdate").hidden&&$("applyUpdate").disabled!==!!state.active)displayUpdate();
  updateScreen();
}
let nextPresence=0;
async function poll() {
  if(stopped||lost||changing||$("login").open)return;
  try {
    state=await api("doctor");devices=state.devices;
    if(stopped)return;
    if(!guest&&(cfg.board!==state.board||cfg.adb!==state.workspace.adb)&&!$("setup").open){
      location.reload();
      return;
    }
    if(guest)cfg=state.workspace;
    if(!guest&&!station&&state.loader?.phase==="done"&&state.loader.adb===cfg.adb&&
      state.loader.rockusb===state.workspace.rockusb&&cfg.rockusb!==state.workspace.rockusb){
      cfg.rockusb=state.workspace.rockusb;
      deviceOptions();
    }
    // The live preview already checks the bound board at each connection.
    // Other views refresh ADB alone, without scanning firmware or serial ports.
    // The panel can belong to a detached window, outside this document.
    const checkPresence=!homeView.active||station||!devices.adb||!window.screenMirror?.receiving;
    if(checkPresence&&!guest&&cfg.adb&&!scanning&&!state.active&&!state.loader?.busy&&!document.hidden&&performance.now()>=nextPresence){
      nextPresence=performance.now()+6000;
      try{devices=await api("devices.list",{adb_only:true});}
      catch(err){if(err.code!=="DEVICE_BUSY")throw err;}
      if(stopped||changing||lost)return;
    }
    if(station)owner=state.operator;
    $("online").className="status on";$("online").textContent=guest||station?"远端在线":"本机在线";
    renderState();
    if(!guest)appActions.review();
  } catch(e) {
    if(stopped)return;
    if(station&&e.code==="STATION_OFFLINE")showOffline();
    $("online").className="status";$("online").textContent="服务已断开";renderIdentity(false);
    if(!guest){deviceApps.offline();compilerPanel.offline?.();homeView.offline();}
    if(!(e instanceof TypeError)||e.message!=="Failed to fetch")console.warn(e.message);
  }
}
function deviceOptions() {
  for(const name of ["port","fastboot","rockusb"]) {
    const select=form[name], current=select.value||cfg[name];
    select.replaceChildren(new Option("未绑定",""));
    for(const d of devices[name==="port"?"serial":name]||[]) {
      const id=d.id||d.port;
      if(id) select.add(new Option(id+(d.label?" · "+d.label:""),id));
    }
    if(current && !Array.from(select.options).some(o=>o.value===current)) select.add(new Option(current+" · 已保存",current));
    select.value=current;
  }
  $("adbList").replaceChildren(...(devices.adb||[]).map(d=>new Option(diagnostics.statusNames[d.state]||"未就绪",d.id)));
  const check=diagnostics.connection();
  $("setupHint").hidden=["ready","candidate"].includes(check.kind);
  $("setupHintText").textContent=check.hint;
  $("setupVia").hidden=!["start","empty","partial"].includes(check.kind);
}
function usbNotFound() {
  return ["adb","fastboot","rockusb"].every(k=>devices[k]?.length===0);
}
async function detect(quiet=false) {
  if(scanning)return;
  scanning=true;$("detect").classList.add("scanning");$("scanTime").textContent="正在检测…";
  renderState();
  try {
    devices=await api("devices.list");deviceOptions();
    $("scanTime").textContent="上次检测 "+new Date().toLocaleTimeString("zh-CN");
    $("detect").title=$("scanTime").textContent;
    if(!quiet&&(!homeView.active||$("setup").open)){
      const check=diagnostics.connection();
      if(check.kind==="empty")notify("未发现 ADB、Fastboot 或 Rockusb 设备。请用 USB 连接键盘，在 VIA 打开 USB HUB。");
      else if(!["candidate","ready"].includes(check.kind))notify(check.title+"。"+check.hint);
      else if(devices.rockusb_error||devices.fastboot_error||devices.serial_error)notify("部分设备检测失败，请查看设备工具和权限。");
    }
    if(!guest&&!station&&$("setup").open&&usbNotFound())$("toolDetails").open=true;
    if(!homeView.active){
      if(devices.rockusb.some(d=>d.id&&d.id===cfg.rockusb))firmwarePanel.setMode("rockusb");
      else if(devices.fastboot.some(d=>d.id===cfg.fastboot))firmwarePanel.setMode("fastboot");
    }
    await poll();
  } catch(err){
    $("scanTime").textContent="检测未完成";
    throw err;
  } finally {scanning=false;$("detect").classList.remove("scanning");renderState();}
}
function settings(field) {
  if(guest){notify("请在接板电脑上修改设备绑定");return;}
  if(!station){
    showTools();
    $("toolDetails").open=usbNotFound()||Object.values(state.tools).some(ok=>!ok);
  }
  for(const name of ["port","fastboot","rockusb"]) form[name].replaceChildren();
  deviceOptions();
  for(const input of Array.from(form)) {
    const key=input.name;
    if(key && key in cfg){
      if(input.type==="checkbox") input.checked=cfg[key];else input.value=cfg[key];
    }
  }
  $("setup").showModal();loaderSetup.refresh();
  if(field)form[field].focus();
  else{
    $("setup").querySelector(".title [data-close]").focus();
    $("setup").querySelector(".body").scrollTop=0;
  }
  api("serial.ports").then(ports=>{
    if($("setup").open){devices.serial=ports;deviceOptions();}
  }).catch(e=>notify(e.message));
}
$("configForm").onsubmit=async e=>{
  e.preventDefault();
  const data=Object.fromEntries(new FormData(e.target));
  for(const k of ["baud","bits","stop"])data[k]=Number(data[k]);
  try {
    const source=cfg.source, previous=cfg.adb;
    cfg=await api("config.set",data);$("setup").close();
    if(previous!==cfg.adb){nextPresence=0;disconnectAdb();adbHistory.clear();adbQueue.clear();adbDropped=false;adbVT?.reset();}
    if(source!==cfg.source)firmwarePanel.reloadFolder(true);
    await poll();notify("设备设置已保存");focusTerminal();
  }catch(err){notify(err.message);}
};
action("settings",()=>settings());
action("bind",async()=>{
  const field=tab==="serial"?"port":"adb";
  settings(field);
  if(field==="adb"&&!devices.adb)await detect();
});
action("detect",detect);action("rescan",detect);
action("editSource",()=>settings("source"));
function canType(){
  const s=state.serial;
  return !!((!guest||state.control)&&s?.open && tab==="serial" && !paused && streamReady && !state.active &&
    (!s.owner || s.owner===owner));
}
function updateScreen(){
  const serial=tab==="serial";
  const show=serial&&(state.serial?.open||historyText.length);
  $("empty").hidden=serial?!!show:!!(adbSession||adbHistory.length);
  $("serialTerminal").hidden=!show||!vt;
  $("adbTerminal").hidden=serial||!adbVT||!cfg.adb&&!adbHistory.length;
  $("terminal").hidden=!serial||!!vt;
  $("dimensions").hidden=serial?!show:!adbSession;
}
function focusTerminal(){
  if(tab==="assist"||document.querySelector("dialog[open]"))return;
  resizeTerminal();
  if(tab==="adb"){if(canTypeAdb())adbVT.focus();return;}
  if(state.serial?.open){
    if(vt)vt.focus();
    else $("terminal").focus({preventScroll:true});
  }
}
function resizeTerminal(){
  const serial=tab==="serial",term=serial?vt:adbVT;
  if(stopped||!term||!$(serial?"serialTerminal":"adbTerminal").clientWidth)return;
  const fontSize=innerWidth<620?13:14;
  if(term.options.fontSize!==fontSize)term.options.fontSize=fontSize;
  (serial?fit:adbFit).fit();
  $("dimensions").textContent=term.cols+" × "+term.rows;
}
async function loadTerminal(){
  // Offline assets: @xterm/xterm 6.0.0 + @xterm/addon-fit 0.11.0.
  const link=el("link");link.rel="stylesheet";link.href="/vendor/xterm.css";
  const styles=new Promise((resolve,reject)=>{link.onload=resolve;link.onerror=reject;});
  document.head.append(link);
  const [{Terminal},{FitAddon}]=await Promise.all([
    import("/vendor/xterm.mjs"),import("/vendor/addon-fit.mjs"),styles
  ]);
  const options={
    cursorBlink:true,reflowCursorLine:true,scrollback:2000,disableStdin:true,logLevel:"off",
    fontFamily:'"Cascadia Mono", Consolas, monospace',fontSize:14,lineHeight:1.2,
    theme:{background:"#101d29",foreground:"#dcf7ee",cursor:"#65e5c4",cursorAccent:"#12212c",
      selectionBackground:"#36546b",green:"#62dcb3",red:"#ff8787",blue:"#84baff"}
  };
  terminalObserver=new ResizeObserver(resizeTerminal);
  function createTerminal(host,label,send){
    const term=new Terminal(options),addon=new FitAddon();
    term.loadAddon(addon);
    host.hidden=false;term.open(host);
    term.textarea.setAttribute("aria-label",label);
    terminalObserver.observe(host);
    term.attachCustomKeyEventHandler(e=>{
      if(e.metaKey||e.ctrlKey&&e.key.toLowerCase()==="v")return false;
      if(e.ctrlKey&&e.shiftKey&&e.key.toLowerCase()==="c"){
        if(e.type==="keydown"&&term.hasSelection())navigator.clipboard.writeText(term.getSelection()).catch(()=>notify("无法复制选区"));
        return false;
      }
      return true;
    });
    let inputEvent;
    for(const name of ["keydown","keypress","input","compositionend","paste"]){
      host.addEventListener(name,event=>{inputEvent=event;},true);
    }
    term.onData(text=>{
      if(document.activeElement!==term.textarea)return;
      // Output parsing (DA/DSR replies) must never claim or type into a shell.
      if(text.startsWith("\x1b")&&!inputEvent?.eventPhase)return;
      send(text);
    });
    return [term,addon];
  }
  [vt,fit]=createTerminal($("serialTerminal"),"串口终端，按键直接发送",typeSerial);
  [adbVT,adbFit]=createTerminal($("adbTerminal"),"ADB Shell，直接输入，回车执行",typeAdb);
  updateScreen();resizeTerminal();
}
function markDrop(){
  dropped=true;if(tab==="serial")$("dropped").hidden=false;
}
function appendSerial(text){
  if(!text)return;
  if(historyText.push(text))markDrop();
  if(displayQueue.push(text))markDrop();
  scheduleDisplay();
}
function scheduleDisplay(){
  if(stopped||paused||tab!=="serial"||renderPending||writing||!displayQueue.length)return;
  renderPending=true;
  requestAnimationFrame(()=>{
    renderPending=false;
    if(stopped||paused||tab!=="serial"||writing||!displayQueue.length)return;
    updateScreen();
    if(vt){
      writing=true;
      vt.write(displayQueue.take(),()=>{writing=false;scheduleDisplay();});
    }else{
      // Compatibility with a still-running pre-upgrade backend (no vendor routes).
      // A refresh enables direct typing without stopping its open COM port.
      const t=$("terminal"), bottom=t.scrollHeight-t.scrollTop-t.clientHeight<35;
      while(displayQueue.length)if(plainText.push(displayQueue.take()))markDrop();
      t.textContent=plainText.read();if(bottom)t.scrollTop=t.scrollHeight;
    }
  });
}
function renderTerminal(){
  updateScreen();
  if(tab==="assist")return;
  if(tab==="serial"){
    if(!vt)$("terminal").textContent=plainText.read();
    scheduleDisplay();return;
  }
  displayAdb();
}
function renderLogs(){
  if(stopped)return;
  clearTimeout(logTimer);logTimer=0;
  const q=$("query").value.toLowerCase(), filter=$("filter").value;
  const list=$("logs"), rows=[];
  for(let i=events.length-1;i>=0 && rows.length<150;i--){
    const e=events[i];
    if((filter&&e.kind!==filter)||!e.text.toLowerCase().includes(q))continue;
    if(!e.row){
      e.row=el("div","","event"+(e.kind==="error"?" error":""));
      e.row.append(el("time",new Date(e.ts*1000).toTimeString().slice(0,8)+"."+String(Math.floor(e.ts*1000)%1000).padStart(3,"0")),
        el("b",e.kind.toUpperCase()),el("span",e.text.trimEnd()));
    }
    rows.push(e.row);
  }
  if(rows.length===list.childElementCount&&rows.every((row,i)=>row===list.children[i]))return;
  list.replaceChildren(...rows);
}
function stream(){
  if(stopped||lost||changing)return;
  if($("login").open){setTimeout(stream,1500);return;}
  const ws=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/stream");
  ws.onopen=()=>{
    ws.send(JSON.stringify({after:cursor,ack:true,code,station}));
    streamReady=true;renderState();
  };
  ws.onclose=()=>{
    streamReady=false;cancelInput();renderState();setTimeout(stream,1500);
  };
  ws.onmessage=m=>{
    if(stopped){ws.close();return;}
    const r=JSON.parse(m.data);
    if(r.gap)markDrop();
    cursor=r.cursor;
    let timelineChanged=false;
    for(const {seq,ts,kind,text,job} of r.events){
      if(kind==="serial"){appendSerial(text);continue;}
      // Also ignore command metadata from older services during a live upgrade.
      if(kind==="input"||kind==="adb"&&/adb\.(shell|log|wait)$/.test(text)||
         kind==="system"&&/(获得|释放)串口输入权$/.test(text))continue;
      events.push({seq,ts,kind,job,text:text.length>768?text.slice(0,768)+"…":text});
      timelineChanged=true;
    }
    if(timelineChanged){
      if(events.length>500)events.splice(0,events.length-500);
      if(!logTimer)logTimer=setTimeout(renderLogs,250);
    }
    if(ws.readyState===WebSocket.OPEN)ws.send(String(cursor));
  };
}
$("query").oninput=$("filter").onchange=renderLogs;
function showPanel(name){
  tab=name;
  for(const key of ["assist","adb","serial"]){
    $(key+"Tab").classList.toggle("active",tab===key);
    $(key+"Tab").setAttribute("aria-pressed",String(tab===key));
  }
  $("assist").hidden=tab!=="assist";
  $("terminalPanel").classList.toggle("assisting",tab==="assist");
  $("terminalPanel").classList.toggle("hasAssist",!guest);
  $("expand").title=($("terminalPanel").classList.contains("expanded")?"还原":"展开")+(tab==="assist"?"协作区":"终端");
}
$("assistTab").onclick=$("serialTab").onclick=$("adbTab").onclick=async e=>{
  showPanel(e.currentTarget.id.slice(0,-3));
  renderState();renderTerminal();focusTerminal();
  if(tab!=="serial"){
    try{await releaseInput();}catch(err){notify(err.message);}
  }
};
action("pause",()=>{
  paused=!paused;$("pause").replaceChildren(icon(paused?"play":"pause"));$("pause").title=paused?"继续显示":"暂停显示";
  if(paused){cancelInput();if(adbSession)adbSession.pending="";}
  renderTerminal();if(!paused)focusTerminal();
});
action("expand",()=>{
  const expanded=$("terminalPanel").classList.toggle("expanded");
  $("expand").replaceChildren(icon(expanded?"collapse":"expand"));
  $("expand").title=(expanded?"还原":"展开")+(tab==="assist"?"协作区":"终端");
  $("expand").setAttribute("aria-pressed",String(expanded));
  focusTerminal();
});
action("clear",()=>{
  if(tab==="serial"){
    historyText.clear();plainText.clear();displayQueue.clear();dropped=false;
    vt?.clear();focusTerminal();
  }else{adbHistory.clear();adbQueue.clear();adbDropped=false;adbVT?.clear();focusTerminal();}
  renderTerminal();
});
action("download",()=>save(tab==="serial"?historyText.read():adbHistory.read(),tab+".log"));
action("export",()=>{
  const safe=events.map(({kind,ts,seq,text,job})=>({kind,ts,seq,job,text:
    text.replace(/\/(?:Users|Volumes|home)\/[^\s]+/g,"[路径]").replace(/(?:[a-z]:\\|\\\\)[^\s]+/ig,"[路径]").replace(/(password|token|secret)\s*[:=]\s*\S+/ig,"$1=***")}));
  save(JSON.stringify(safe,null,2),"rk-diagnostic.json");
});
// The remote PTY owns echo, history, completion, signals and working directory.
// Never replay pending keystrokes into a new shell after disconnect.
let adbVT,adbFit,adbSession=null,adbRendering=false,adbDropped=false;
const adbHistory=new RecentText(512*1024,2048),adbQueue=new RecentText(128*1024,512);
function canTypeAdb(){
  return !!(adbVT&&tab==="adb"&&cfg.adb&&!state.active&&!paused&&!stopped&&!lost&&!changing&&
    (!guest||state.control)&&!$("login").open);
}
function displayAdb(){
  if(!adbVT||adbRendering||paused||tab!=="adb"||!adbQueue.length)return;
  adbRendering=true;
  adbVT.write(adbQueue.take(),()=>{adbRendering=false;displayAdb();});
}
function appendAdb(text){
  if(!text)return;
  const truncated=adbHistory.push(text);
  if(adbQueue.push(text)||truncated){
    adbDropped=true;
    if(tab==="adb")$("dropped").hidden=false;
  }
  updateScreen();displayAdb();
}
async function disconnectAdb(message=""){
  const current=adbSession;
  if(!current)return;
  adbSession=null;
  if(message)appendAdb("\r\n\x1b[0;33m"+message+"\x1b[0m\r\n");
  renderState();
  if(current.token){
    try{await api("adb.console.close",{token:current.token});}catch{}
  }
}
async function readAdb(current){
  try{
    while(adbSession===current&&!stopped){
      const packet=await api("adb.console.read",{token:current.token});
      if(adbSession!==current)return;
      appendAdb(packet.text);
      if(packet.closed){await disconnectAdb("会话已结束 · 点击连接 Shell 可重新连接");return;}
    }
  }catch(err){
    if(adbSession===current)disconnectAdb("连接已断开，未重发输入 · "+err.message);
  }
}
async function connectAdb(){
  if(!canTypeAdb()||adbSession)return;
  const current=adbSession={target:cfg.adb,pending:"",token:null,sending:false};
  renderState();focusTerminal();
  try{
    const {token}=await api("adb.console.open",{target:current.target});
    if(adbSession!==current){
      api("adb.console.close",{token}).catch(()=>{});return;
    }
    current.token=token;
    renderState();readAdb(current);flushAdb(current);
  }catch(err){
    if(adbSession===current){adbSession=null;renderState();notify(err.message);}
  }
}
function typeAdb(text){
  if(!canTypeAdb()||!text)return;
  if(!adbSession){
    if(adbHistory.length){notify("连接已结束，请先重新连接 Shell");return;}
    connectAdb();
  }
  if(new TextEncoder().encode(adbSession.pending+text).length>65536){
    notify("一次输入最多 64 KiB，本次输入未发送");return;
  }
  adbSession.pending+=text;
  flushAdb(adbSession);
}
async function flushAdb(current){
  if(!current.token||current.sending)return;
  current.sending=true;
  try{
    while(current===adbSession&&current.pending&&canTypeAdb()){
      const text=current.pending;
      current.pending="";
      await api("adb.console.write",{token:current.token,text});
    }
  }catch(err){
    if(current===adbSession)disconnectAdb("输入已停止，未重发 · "+err.message);
  }finally{current.sending=false;current.pending="";}
}
$("adbTerminal").addEventListener("click",()=>{
  if(!adbSession&&!adbHistory.length)connectAdb();
});
window.addEventListener("pagehide",()=>{
  firmwarePanel.discardPreview();
  if(adbSession?.token)api("adb.console.close",{token:adbSession.token}).catch(()=>{});
});

function cancelInput(){
  generation++; pendingInput="";lastKey=0;
}
async function releaseInput(){
  const held=state.serial.owner===owner||sending;
  cancelInput();
  if(held){
    state.serial=await api("serial.release");
    renderState();
  }
}
function typeSerial(text){
  if(!canType()||!text)return;
  const eol={CR:"\r",LF:"\n",CRLF:"\r\n"}[cfg.newline]||"\r";
  const data=text.replace(/\r\n?/g,eol);
  // Do not truncate pasted instructions or enqueue an unlimited number of POSTs.
  if(data.length>65536||new TextEncoder().encode(pendingInput+data).length>65536){
    notify("输入超过 64 KiB，本次输入未发送");return;
  }
  pendingInput+=data;
  flushInput();
}
async function flushInput(){
  if(sending||!pendingInput)return;
  sending=true;
  const token=generation;
  try{
    while(token===generation&&pendingInput&&canType()){
      const held=guest||!!station;
      if(held && (state.serial.owner!==owner || Date.now()-lastKey>25000)){
        state.serial=await api("serial.claim");
        if(token!==generation||!canType())break;
      }
      const text=pendingInput;pendingInput="";
      await api("serial.send",{text,no_eol:true,interactive:true,held});
      if(token!==generation)break;
      lastKey=Date.now();
      if(state.serial.owner!==owner){state.serial.owner=owner;renderState();}
    }
  }catch(err){
    cancelInput();notify(err.message);await poll();
  }finally{
    sending=false;
    if(!canType())pendingInput="";
    else if(pendingInput)flushInput();
  }
}
action("connect",async()=>{
  if(tab==="adb"){
    if(!cfg.adb)return settings("adb");
    if(adbSession)return disconnectAdb();
    return connectAdb();
  }
  if(!cfg.port)return settings("port");
  cancelInput();
  state.serial=await api(state.serial.open?"serial.close":"serial.open");
  renderState();if(state.serial.open)focusTerminal();
});
action("lease",async()=>{
  if(state.serial.owner===owner){await releaseInput();return;}
  state.serial=await api("serial.takeover");renderState();focusTerminal();
});
action("interrupt",()=>{(tab==="adb"?typeAdb:typeSerial)("\x03");focusTerminal();});
// The serial terminal still accepts basic input if xterm cannot load.
$("terminal").onkeydown=e=>{
  if(vt||!canType()||e.metaKey||e.isComposing)return;
  if(e.ctrlKey&&(e.key.toLowerCase()==="v"||e.shiftKey))return;
  const special={Enter:"\r",Escape:"\x1b",Backspace:"\x7f",Tab:"\t",ArrowUp:"\x1b[A",ArrowDown:"\x1b[B",ArrowRight:"\x1b[C",ArrowLeft:"\x1b[D",Home:"\x1b[H",End:"\x1b[F",Delete:"\x1b[3~"};
  let text=special[e.key]||(e.key.length===1?e.key:"");
  if(!text)return;
  if(e.ctrlKey&&e.key.length===1)text=String.fromCharCode(e.key.toUpperCase().charCodeAt(0)&31);
  e.preventDefault();typeSerial((e.altKey?"\x1b":"")+text);
};
$("terminal").onpaste=e=>{
  if(vt||!canType())return;
  e.preventDefault();typeSerial(e.clipboardData.getData("text/plain").replace(/\r?\n/g,"\r"));
};
async function init(){
  cfg=await api(guest?"workspace.info":"config.get");
  if(!guest){
    $("assistTab").hidden=false;
    homeView.init();
  }
  firmwarePanel.configure();
  if(station){
    owner="远程/"+session;
    $("stop").hidden=$("toolDetails").hidden=true;
    form.platform_tools.disabled=form.rockchip_tools.disabled=true;
  }
  if(guest){
    owner="Agent/"+session;
    $("subtitle").hidden=false;
    $("subtitle").textContent="远端工作台";
    $("settings").hidden=$("remote").hidden=true;
    $("logout").hidden=false;
  }
  await poll();
  if($("login").open)return;
  if(!guest){
    if(Array.isArray(state.programs)){
      try{programAccess=(await import("/programs.js")).default;}
      catch{$("legacyPrograms").hidden=false;}
    }
    if(state.compiler?.deploy){
      try{deploymentPanel=(await import("/deployment.js")).default;}
      catch{notify("部署面板未加载，请刷新。其他工具仍可使用。");}
    }
    if(state.compiler){
      try{compilerPanel=(await import("/pgs.js")).default;}
      catch{notify("编译端检查面板未加载，请刷新。其他工具仍可使用。");}
    }
    if(directory&&!("program_link" in directory))$("legacyPrograms").hidden=false;
  }
  firmwarePanel.start();
  try{await loadTerminal();}catch(err){notify("终端组件未加载，请刷新页面。串口仍可使用基础按键模式。");vt=null;}
  stream();renderState();
  async function refresh(){
    await poll();
    if(!stopped)setTimeout(refresh,$("connection").open?700:2000);
  }
  setTimeout(refresh,1500);
}

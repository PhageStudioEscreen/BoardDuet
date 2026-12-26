"use strict";
const $ = id => document.getElementById(id);
const paths = {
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
const session = "web-" + crypto.randomUUID().slice(0,12);
let station="", shared=false, guest=false, code="", owner="本机/"+session, stopped=false, working=false;
let cfg={}, state={}, devices={}, tab="serial", mode="rockusb", paused=false, activePlan=null;
let events=[], adbText="", cursor=null, images={}, timer, lastJobs="", scanning=false, overrides={};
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
let scanId=0, layoutHash="", parameterPath="";
const form = $("configForm").elements;
function notify(msg) {
  if(stopped||$("login").open)return;
  const toast = document.querySelector("dialog[open]") || document.body;
  toast.append($("toast")); $("toast").hidden=false; $("toast").textContent=msg;
  clearTimeout(timer);timer=setTimeout(()=>{if(!stopped)$("toast").hidden=true;},5000);
}
async function api(action, params={}) {
  const headers={"Content-Type":"application/json","X-RK-UI":"1"};
  if(code)headers.Authorization="Bearer "+code;
  const response=await fetch("/v1",{method:"POST",headers,
    body:JSON.stringify({v:1,station:action.startsWith("station.")?"":station,action,params:{board:cfg.board,...params},session})});
  if(action==="ui.usb"&&response.headers.get("Content-Type")==="application/octet-stream")return response.blob();
  const data=await response.json();
  if(!data.ok){
    if(data.code==="STATION_OFFLINE"&&station)showOffline();
    const unauthorized=data.code==="UNAUTHORIZED";
    const message=unauthorized?(guest?"访问码无效，请重新输入":"登录已过期，请输入工作台密码"):data.error+" · "+data.code;
    if(unauthorized&&!stopped&&!$("login").open)login(message);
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
  $("board").textContent=state.board;
  renderConnection();
  if($("inputMode").value!=="folder")fileHint();
  $("tools").textContent=isSerial?"串口工具":"ADB 工具";
  const serving=directory?.clients.length||directory?.phase==="online"&&directory.saved.share;
  $("access").textContent=station?(shared?"共享设备":"服务器设备"):serving?"设备共享中":
    guest?(state.control?"可交互":state.agent_parts.length?"可下载":"只读"):
    state.control?"Agent 可交互":state.agent_parts.length?"Agent 可下载":"本机直连";
  $("access").classList.toggle("open",!!station||!!serving||state.control||!!state.agent_parts.length);
  const adb=devices.adb?.find(d=>d.id===cfg.adb);
  const fb=devices.fastboot?.find(d=>d.id===cfg.fastboot);
  const rk=devices.rockusb?.find(d=>d.id&&d.id===cfg.rockusb);
  const pending=(list)=>list===undefined?"待检测":list.length?"待绑定":"未检测到";
  const names=[...(devices.fastboot||[]),...(devices.rockusb||[])];
  const cards=[
    card("plug","串口", (cfg.port||"未选择端口")+" · "+cfg.baud+" bps",s.open?"已连接":"未连接",s.open,"port"),
    card("box","ADB",cfg.adb||"Android Debug Bridge",adb?.state==="device"?"在线":adb?.state||pending(devices.adb),adb?.state==="device","adb"),
    card("chip","下载设备",rk?.id||fb?.id||"Rockusb / Fastboot",rk?"Rockusb":fb?"Fastboot":pending(devices.fastboot?names:undefined),!!(fb||rk),fb&&!rk?"fastboot":"rockusb")
  ];
  const fingerprint=cards.map(c=>c.textContent).join("-");
  if($("channels").dataset.key!==fingerprint){$("channels").replaceChildren(...cards);$("channels").dataset.key=fingerprint;}
  $("details").textContent=paused?"显示已暂停 · 仍在采集":isSerial?
    (s.open?s.port+" · "+cfg.baud+" · "+cfg.bits+cfg.parity+cfg.stop+" / "+cfg.newline:"未连接 · "+cfg.bits+cfg.parity+cfg.stop+" / "+cfg.newline):
    "ADB · "+(cfg.adb||"未绑定")+" · 设备端 Shell";
  if(wasOpen!==s.open){
    cancelInput();wasOpen=s.open;
    if(s.open){vt?.reset();historyText.clear();plainText.clear();displayQueue.clear();dropped=false;}
  }
  $("lease").hidden=!isSerial||!s.open||!s.owner||((guest||station)&&!mine);
  $("lease").textContent=mine?"释放输入权":"接管输入权";
  $("lease").disabled=!!state.active;
  $("connect").textContent=isSerial?(s.open?"断开串口":"连接串口"):"读取内核版本";
  $("connect").disabled=!!state.active||(guest&&!state.control);
  $("interrupt").hidden=!isSerial||!s.open;
  $("interrupt").disabled=!canType();
  $("sendForm").hidden=isSerial;
  $("send").disabled=!!state.active||!cfg.adb||(guest&&!state.control);
  $("serialStatus").hidden=!isSerial||!s.open;
  $("inputHint").textContent=state.active?"烧录中 · 仅查看":paused?"继续显示后可输入":!streamReady?"正在连接实时通道…":
    guest&&!state.control?"只读 · 请在接板电脑授权":s.owner&&!mine?s.owner+(station||guest?" 正在输入 · 请等待释放":" 正在输入 · 接管后可操作"):mine?"本窗口输入中 · 按键直达设备":"点击终端直接输入";
  $("dropped").hidden=!dropped;
  $("terminal").classList.toggle("interactive",isSerial&&canType());
  if(vt)vt.options.disableStdin=!canType();
  const selection=selected();
  $("plan").disabled=working||!!state.active||($("inputMode").value==="folder"?
    !layoutHash||!selection.length||selection.some(key=>!images[key]?.path&&!overrides[key]):!filesReady());
  $("emptyTitle").textContent=isSerial?"等待串口连接":"ADB Shell";
  $("emptyText").textContent=guest&&!state.control?"当前只读，请在接板电脑上连接设备或授权":isSerial?"选择端口与波特率，连接后直接输入":
    (cfg.adb?"在下方输入设备命令，或点击上方读取内核版本":"先在设备设置中绑定 ADB 序列号");
  $("bind").hidden=guest||(isSerial?s.open:!!cfg.adb);
  $("bind").lastChild.textContent=isSerial?"配置串口":"绑定 ADB";
  if(!installing&&!$("applyUpdate").hidden&&$("applyUpdate").disabled!==!!state.active)displayUpdate();
  updateScreen();
  $("source").textContent=cfg.source||"未设置固件目录";$("source").title=cfg.source||"";
  const jobsKey=JSON.stringify([state.jobs,state.pending]);
  if(lastJobs!==jobsKey){lastJobs=jobsKey;renderJobs();}
}
async function poll() {
  if(stopped||lost||changing||$("login").open)return;
  try {
    state=await api("doctor");devices=state.devices;
    if(stopped)return;
    if(!guest&&cfg.board!==state.board&&!$("setup").open){
      location.reload();
      return;
    }
    if(guest)cfg=state.workspace;
    if(station)owner=state.operator;
    $("online").className="status on";$("online").textContent=guest||station?"远端在线":"本机在线";
    renderState();
  } catch(e) {
    if(stopped)return;
    if(station&&e.code==="STATION_OFFLINE")showOffline();
    $("online").className="status";$("online").textContent="服务已断开";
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
  $("adbList").replaceChildren(...(devices.adb||[]).map(d=>new Option(d.state,d.id)));
}
function usbNotFound() {
  return ["adb","fastboot","rockusb"].every(k=>devices[k]?.length===0);
}
async function detect() {
  if(scanning)return;
  scanning=true;$("scanTime").textContent="正在检测…";
  try {
    devices=await api("devices.list");deviceOptions();
    $("scanTime").textContent="上次检测 "+new Date().toLocaleTimeString("zh-CN");
    const errors=Object.keys(devices).filter(k=>k.endsWith("_error")).map(k=>devices[k]);
    if(errors.length){
      const missing=Object.keys(state.tools).filter(k=>!state.tools[k]);
      notify(missing.length?"未找到 "+missing.join("、")+"。请在接板电脑的设备设置中检查工具路径。":errors.join(" / "));
    }else if(devices.adb.some(d=>d.state==="unauthorized")){
      notify("ADB 尚未授权，请在设备上允许 USB 调试后重新检测。");
    }else if(usbNotFound()){
      notify("未发现 ADB、Fastboot 或 Rockusb 设备，请检查数据线、USB 端口和板卡模式。"+
        (guest||station?"":"接板说明见「设备设置 → 设备工具与路径」。"));
    }
    if(!guest&&!station&&$("setup").open&&usbNotFound())$("toolDetails").open=true;
    if(devices.rockusb.some(d=>d.id&&d.id===cfg.rockusb))setMode("rockusb");
    else if(devices.fastboot.some(d=>d.id===cfg.fastboot))setMode("fastboot");
    await poll();
  } finally {scanning=false;}
}
function settings(field="board") {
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
  $("setup").showModal();form[field].focus();
  api("serial.ports").then(ports=>{
    if($("setup").open){devices.serial=ports;deviceOptions();}
  }).catch(e=>notify(e.message));
}
$("configForm").onsubmit=async e=>{
  e.preventDefault();
  const data=Object.fromEntries(new FormData(e.target));
  for(const k of ["baud","bits","stop"])data[k]=Number(data[k]);
  try {
    const source=cfg.source;
    cfg=await api("config.set",data);$("setup").close();
    if(source!==cfg.source){parameterPath="";setMode(mode,true);}
    await poll();notify("设备设置已保存");
  }catch(err){notify(err.message);}
};
action("settings",()=>settings());
action("bind",()=>settings(tab==="serial"?"port":"adb"));
action("detect",detect);action("rescan",detect);
action("changeSource",()=>settings("source"));
function canType(){
  const s=state.serial;
  return !!((!guest||state.control)&&s?.open && tab==="serial" && !paused && streamReady && !state.active &&
    (!s.owner || s.owner===owner));
}
function updateScreen(){
  const serial=tab==="serial";
  const show=serial&&(state.serial?.open||historyText.length);
  $("empty").hidden=serial?!!show:!!adbText;
  $("serialTerminal").hidden=!show||!vt;
  $("terminal").hidden=serial&&!!vt;
}
function focusTerminal(){
  if(tab!=="serial"||!state.serial?.open||document.querySelector("dialog[open]"))return;
  if(vt){resizeTerminal();vt.focus();}
  else $("terminal").focus({preventScroll:true});
}
function resizeTerminal(){
  if(stopped||!vt||!$("serialTerminal").clientWidth)return;
  fit.fit();
  $("dimensions").textContent=vt.cols+" × "+vt.rows;
}
async function loadTerminal(){
  if(!state.web_terminal)return;
  // Offline assets: @xterm/xterm 6.0.0 + @xterm/addon-fit 0.11.0.
  const link=el("link");link.rel="stylesheet";link.href="/vendor/xterm.css";
  const styles=new Promise((resolve,reject)=>{link.onload=resolve;link.onerror=reject;});
  document.head.append(link);
  const [{Terminal},{FitAddon}]=await Promise.all([
    import("/vendor/xterm.mjs"),import("/vendor/addon-fit.mjs"),styles
  ]);
  vt=new Terminal({
    cursorBlink:true,scrollback:2000,disableStdin:true,logLevel:"off",
    fontFamily:'"Cascadia Mono", Consolas, monospace',fontSize:14,lineHeight:1.2,
    theme:{background:"#12212c",foreground:"#dcf7ee",cursor:"#65e5c4",cursorAccent:"#12212c",
      selectionBackground:"#36546b",green:"#62dcb3",red:"#ff8787",blue:"#84baff"}
  });
  fit=new FitAddon();vt.loadAddon(fit);
  const host=$("serialTerminal");
  host.hidden=false;vt.open(host);
  vt.textarea.setAttribute("aria-label","串口终端，按键直接发送");
  terminalObserver=new ResizeObserver(resizeTerminal);
  terminalObserver.observe(host);
  // Native paste lets xterm handle bracketed paste and IME. Ctrl+C sends ETX.
  vt.attachCustomKeyEventHandler(e=>{
    if(e.metaKey||e.ctrlKey&&e.key.toLowerCase()==="v")return false;
    if(e.ctrlKey&&e.shiftKey&&e.key.toLowerCase()==="c"){
      if(e.type==="keydown"&&vt.hasSelection())navigator.clipboard.writeText(vt.getSelection()).catch(()=>notify("无法复制选区"));
      return false;
    }
    return true;
  });
  // Parsing recorded terminal queries must never claim a lease or emit bytes.
  // Input comes from the focused keyboard, IME or clipboard, not the output parser.
  let inputEvent;
  for(const name of ["keydown","keypress","input","compositionend","paste"]){
    host.addEventListener(name,event=>{inputEvent=event;},true);
  }
  vt.onData(text=>{
    if(document.activeElement!==vt.textarea)return;
    // xterm can emit DA/DSR responses while rendering. IME text may arrive
    // asynchronously; only automatic escape sequences need to be excluded.
    if(text.startsWith("\x1b") && !inputEvent?.eventPhase)return;
    typeSerial(text);
  });
  resizeTerminal();
}
function markDrop(){
  dropped=true;$("dropped").hidden=false;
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
  if(tab==="serial"){
    if(!vt)$("terminal").textContent=plainText.read();
    scheduleDisplay();return;
  }
  if(!paused){
    const t=$("terminal");t.textContent=adbText;t.scrollTop=t.scrollHeight;
  }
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
  const ack=!!state.web_terminal;
  ws.onopen=()=>{
    ws.send(JSON.stringify({after:cursor,ack,code,station}));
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
    if(ack && ws.readyState===WebSocket.OPEN)ws.send(String(cursor));
  };
}
$("query").oninput=$("filter").onchange=renderLogs;
$("serialTab").onclick=$("adbTab").onclick=async e=>{
  tab=e.currentTarget.id==="serialTab"?"serial":"adb";
  $("serialTab").classList.toggle("active",tab==="serial");$("adbTab").classList.toggle("active",tab==="adb");
  renderState();renderTerminal();
  if(tab==="serial")focusTerminal();
  else{
    $("command").focus();
    try{await releaseInput();}catch(err){notify(err.message);}
  }
};
action("pause",()=>{
  paused=!paused;$("pause").replaceChildren(icon(paused?"play":"pause"));$("pause").title=paused?"继续显示":"暂停显示";
  if(paused)cancelInput();
  renderTerminal();if(!paused)focusTerminal();
});
action("expand",()=>{
  const expanded=$("terminalPanel").classList.toggle("expanded");
  $("expand").replaceChildren(icon(expanded?"collapse":"expand"));
  $("expand").title=expanded?"还原布局":"展开终端";
  $("expand").setAttribute("aria-pressed",String(expanded));
  if(tab==="serial")focusTerminal();else $("command").focus();
});
action("clear",()=>{
  if(tab==="serial"){
    historyText.clear();plainText.clear();displayQueue.clear();dropped=false;
    vt?.clear();focusTerminal();
  }else adbText="";
  renderTerminal();
});
action("download",()=>save(tab==="serial"?historyText.read():adbText,tab+".log"));
action("export",()=>{
  const safe=events.map(({kind,ts,seq,text,job})=>({kind,ts,seq,job,text:
    text.replace(/\/(?:Users|Volumes|home)\/[^\s]+/g,"[路径]").replace(/(?:[a-z]:\\|\\\\)[^\s]+/ig,"[路径]").replace(/(password|token|secret)\s*[:=]\s*\S+/ig,"$1=***")}));
  save(JSON.stringify(safe,null,2),"rk-diagnostic.json");
});
async function shell(cmd) {
  adbText+="\n$ "+cmd+"\n";
  try {adbText+=(await api("adb.shell",{args:["sh","-c",cmd]})).text;}
  catch(e){adbText+=e.message+"\n";}
  adbText=adbText.slice(-512*1024);
  renderTerminal();
}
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
      if((guest||!!station||!state.web_terminal) && (state.serial.owner!==owner || Date.now()-lastKey>25000)){
        state.serial=await api("serial.claim");
        if(token!==generation||!canType())break;
      }
      const text=pendingInput;pendingInput="";
      await api("serial.send",{text,no_eol:true,interactive:true,held:guest||!!station||!state.web_terminal});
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
  if(tab==="adb")return cfg.adb?shell("uname -r"):settings("adb");
  if(!cfg.port)return settings("port");
  cancelInput();
  state.serial=await api(state.serial.open?"serial.close":"serial.open");
  renderState();if(state.serial.open)focusTerminal();
});
action("lease",async()=>{
  if(state.serial.owner===owner){await releaseInput();return;}
  state.serial=await api("serial.takeover");renderState();focusTerminal();
});
action("interrupt",()=>{typeSerial("\x03");focusTerminal();});
// Basic direct input remains available until a running legacy backend restarts.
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
$("sendForm").onsubmit=async e=>{
  e.preventDefault();
  if(tab!=="adb"||!$("command").value||$("send").disabled)return;
  const text=$("command").value;$("command").value="";
  await shell(text);
};

function selected(){return Array.from($("parts").querySelectorAll("input:checked"),i=>i.value);}
function updateSelection(){
  const keys=selected();
  $("selected").textContent="已选 "+keys.length+" 项";
  const box=$("overrides");box.replaceChildren();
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
  overrides={...(mode==="rockusb"?cfg.paths:cfg.fb_paths)};
  $("rockusb").classList.toggle("selected",mode==="rockusb");
  $("fastboot").classList.toggle("selected",mode==="fastboot");
  $("reboot").checked=mode==="rockusb"?cfg.reset:cfg.reboot;
  $("abort").checked=guest||shared||cfg.abort;
  $("parameterPath").value=parameterPath;
  if($("inputMode").value==="folder")scanPartitions(false);else renderFiles();
}
async function scanPartitions(preserve=true){
  const id=++scanId, oldHash=layoutHash, oldKeys=new Set(selected());
  layoutHash="";images={};
  $("parts").replaceChildren();updateSelection();
  $("parameterFile").textContent="parameter.txt";
  $("parameterFile").title="指定分区表路径";
  const status=$("scanStatus");
  status.hidden=false;status.className="";status.textContent="正在读取分区表…";
  if(!cfg.source){
    status.textContent="设置固件目录以读取分区，或直接选择镜像文件。";
    $("scan").disabled=false;
    return;
  }
  $("scan").disabled=true;
  try{
    const result=await api("flash.scan",{mode,parameter_path:parameterPath});
    if(id!==scanId)return;
    if(!result.parameter?.sha256)throw new Error("当前服务尚未加载分区解析器，请在设备空闲时重启服务。");
    images=result;layoutHash=result.parameter.sha256;
    $("parameterFile").textContent=result.parameter.name;
    $("parameterFile").title=result.parameter.path+" · 点击更换分区表";
    const missing=[],unsupported=[];
    for(const [part,item] of Object.entries(images)){
      const label=el("label","",part==="userdata"?"risk":"");
      const box=el("input");box.type="checkbox";box.value=part;
      box.disabled=!item.supported;
      box.checked=item.supported&&(preserve&&oldHash===layoutHash?oldKeys.has(part):item.checked);
      box.onchange=updateSelection;
      if(!item.supported){
        label.title=part==="parameter"?"Fastboot 只读取分区表，不写入 parameter":"当前模式不支持写入 "+part;
        if(part!=="parameter")unsupported.push(part);
      }else if(!item.path){
        missing.push(part);label.classList.add("missing");label.title="缺少镜像，勾选后可指定本机路径";
      }else label.title=item.path+" · "+item.size+" B";
      label.append(box,el("span",part));$("parts").append(label);
    }
    const notes=[];
    if(missing.length)notes.push("缺少镜像："+missing.join("、"));
    if(unsupported.length)notes.push("当前模式只读："+unsupported.join("、"));
    status.textContent=notes.join("；");status.hidden=!notes.length;
    updateSelection();
  }catch(err){
    if(id!==scanId)return;
    status.className="error";status.textContent=err.message;
  }finally{
    if(id===scanId)$("scan").disabled=false;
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
function showPlan(plan){
  activePlan=plan;
  const area=$("summary");
  area.replaceChildren(el("h3",plan.board+" · "+plan.mode+" · "+plan.target),
      el("p",(plan.remote?"远端提交 · ":"本机提交 · ")+(plan.abort?"失败即停止":"失败继续")),
      el("p","执行顺序："+plan.parts.concat(plan.reboot?["reboot"]:[]).join(" → ")));
  if(plan.profile)area.prepend(el("strong",plan.profile));
  if(station)area.prepend(el("strong","接板端："+$("station").selectedOptions[0].textContent));
  if(plan.build)area.append(el("p","构建："+plan.build));
  if(plan.requested_id)area.append(el("p","请求号："+plan.requested_id));
  if(plan.risks.length)area.append(el("strong","危险操作："+plan.risks.join(", ")+"，可能导致无法启动或数据丢失！","error"));
  for(const [part,img] of Object.entries(plan.images)){
    const line=el("div");
    line.append(el("b",part+" · "+img.name+" · "+img.size+" B"+(img.capacity?" / "+img.capacity/1048576+" MiB":"")),el("br"),el("code",img.artifact_id));
    area.append(line);
  }
  area.append(el("p","开始后将写入真实设备，请核对连接与镜像。取消只在步骤之间生效。"));
  $("run").textContent=((station||guest)&&plan.risks.length||guest&&plan.parts.some(k=>!state.agent_parts.includes(k)))?"提交接板端审批":"确认并开始烧录";
  $("preview").showModal();
}
action("plan",async()=>{
  working=true;
  try{
    if($("inputMode").value!=="folder")return await planFiles();
    if(shared){$("progress").hidden=false;$("progress").textContent="正在校验并传输服务器镜像…";}
    const files=Object.fromEntries(selected().filter(k=>overrides[k]).map(k=>[k,overrides[k]]));
    showPlan(await api("flash.plan",{mode,parts:selected(),overrides:files,reboot:$("reboot").checked,
      abort:$("abort").checked,parameter_path:parameterPath,parameter_sha256:layoutHash}));
  }finally{working=false;$("progress").hidden=true;}
});
action("run",async()=>{
  const plan=activePlan.plan_id;
  try{
    const job=await api("flash.run",{plan,confirm:plan,request_id:activePlan.requested_id||"web-"+plan});
    $("preview").close();notify("已提交 "+job.job_id);
  }catch(err){
    if(err.code!=="APPROVAL_REQUIRED")throw err;
    $("preview").close();notify("已提交审批，请在接板电脑的任务记录中确认");
  }
  lookup=null;$("findId").value="";switchView(true);await poll();
});
function switchView(jobs){
  $("flash").hidden=jobs;$("jobPanel").hidden=!jobs;
  $("jobsTab").classList.toggle("active",jobs);$("flashTab").classList.toggle("active",!jobs);
}
$("jobsTab").onclick=()=>switchView(true);$("flashTab").onclick=()=>switchView(false);
let lookup=null;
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
function renderJobs(){
  $("count").textContent=state.jobs.length+state.pending.length;
  const list=$("jobs");list.replaceChildren();
  for(const p of state.pending){
    const btn=el("button","核对远程计划 · "+p.parts.join(", "));btn.onclick=()=>showPlan(p);list.append(btn);
  }
  const jobs=lookup?[state.jobs.find(j=>j.job_id===lookup.job_id)||lookup]:state.jobs;
  for(const job of jobs){
    const card=el("div","","job");
    const title=el("strong",job.board+" · "+job.parts.join(", ")+" · "+job.state);
    const details=el("p",new Date(job.started*1000).toLocaleString()+" · "+job.owner);
    card.append(title,details,el("code",job.job_id),el("p","请求号："+job.request_id),el("p",job.error||job.current||job.done.join(" → ")));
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
    if(job.verification?.ok!==undefined)card.append(el("p",job.verification.ok?"启动验证通过":job.verification.error));
    list.append(card);
  }
  if(!list.childNodes.length)list.append(el("p","暂无烧录任务。预览计划不会写入设备。"));
}
async function init(){
  cfg=await api(guest?"workspace.info":"config.get");
  if(guest){
    $("inputMode").options[0].remove();
    $("abort").disabled=true;
  }
  if(station){
    owner="远程/"+session;
    $("agent").hidden=$("stop").hidden=$("toolDetails").hidden=true;
    form.platform_tools.disabled=form.rockchip_tools.disabled=true;
    $("sourceLabel").firstChild.textContent="Linux 服务器固件目录";
    $("inputMode").options[0].textContent="服务器目录";
    if(shared)$("abort").disabled=true;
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
  $("folderPanel").hidden=guest;$("filePanel").hidden=!guest;
  parameterPath=cfg.paths?.parameter||"";
  if(!state.tools?.rockusb&&state.tools?.fastboot)mode="fastboot";
  setMode(mode);
  try{await loadTerminal();}catch(err){notify("终端组件未加载，使用基础按键模式");vt=null;}
  stream();renderState();
  async function refresh(){
    await poll();
    if(!stopped)setTimeout(refresh,$("connection").open?700:2000);
  }
  setTimeout(refresh,1500);
}

"use strict";

// This page has no workbench authentication, program, terminal or project client.
const $=id=>document.getElementById(id);
const guest=false,station="",state={firmware_settings:true},cfg={board:"usb",adb:""};
let stopped=false,session="",instance="",device=null,busy=false,update=null,poll=0,epoch=0;
function el(tag,text="",cls=""){
  const n=document.createElement(tag);n.textContent=text;n.className=cls;return n;
}
function notify(text,cls=""){
  const n=$("feedback");n.textContent=text;n.className=cls;n.hidden=!text;
}
async function request(op,params={}){
  const res=await fetch("/simple",{method:"POST",credentials:"omit",
    headers:{"Content-Type":"application/json","X-RK-UI":"1","X-BoardDuet-Instance":instance},
    body:JSON.stringify({op,params,session})});
  const r=await res.json();
  if(!r.ok){
    if(["NO_DEVICE","TARGET_CHANGED","USB_REQUIRED","ADB_OFFLINE"].includes(r.code))showDevice(null);
    throw Object.assign(new Error(r.error||"请在接板电脑上刷新页面。"),{code:r.code});
  }
  return r.result;
}
function api(action,{adb,...p}){
  if(action!=="ui.backups"||!device||adb!==cfg.adb)throw Error("请重新连接键盘。");
  return request("history",{request:p});
}
function enable(){
  $("refresh").disabled=$("syncClock").disabled=busy;
  $("panes").inert=busy;
  for(const b of document.querySelectorAll("#panes button,#panes select"))b.disabled=!device;
  $("upgradeStorage").hidden=!device?.ota||device.layout!=="compact";
  if(!device)return;
  $("backupSettings").disabled=!device.backups;
  for(const b of document.querySelectorAll("#apps button,#apps select"))b.disabled=!device.apps;
  $("check").disabled=$("localFirmware").disabled=!!update&&["checking","downloading","verifying","rebooting"].includes(update.phase);
  $("archivePrevious").disabled=$("releaseSpace").disabled=$("check").disabled;
}
async function task(text,fn){
  if(busy)return;
  busy=true;enable();notify(text,"busy");
  const id=++epoch;
  const timer=setInterval(async()=>{
    try{
      const r=await request("progress");
      if(r.message&&busy&&id===epoch&&!$("review").open)notify(r.message,"busy");
    }catch{}
  },1500);
  try{
    const done=await fn();
    notify(done||"");
  }catch(err){
    notify(err.code?err.message:"连接中断，结果未确认。请重新检测键盘，不要重复提交。",err.code==="CANCELLED"?"":"bad");
  }finally{clearInterval(timer);busy=false;enable();}
}
function button(label,fn,css=""){
  const n=el("button",label,css);n.type="button";n.onclick=fn;return n;
}
function item(title,sub,...actions){
  const n=el("div","","item"),words=el("div"),buttons=el("div","","controls");
  words.append(el("strong",title),el("p",sub));buttons.append(...actions);n.append(words,buttons);return n;
}
function modal(id){
  const dialog=$(id);
  return new Promise(resolve=>{
    dialog.returnValue="cancel";
    dialog.onclose=()=>resolve(dialog.returnValue==="yes");
    dialog.showModal();
  });
}
function showDevice(d){
  device=d;cfg.adb=d?"usb":"";
  clearTimeout(poll);update=null;
  $("connected").className=d?"stateLine up":"stateLine";
  $("connected").textContent=d?"USB 已连接":"未连接";
  $("deviceName").textContent=d?"EScreen 1.91":"连接你的键盘";
  $("deviceDesc").textContent=d?("当前系统 · "+(d.version||"未标记版本")+(d.layout==="legacy"?"　旧版系统":"")):
     "使用 USB 数据线连接，在 VIA 中开启 USB HUB。";
  const net=d?.network||{};
  $("deviceNotice").hidden=!net.clock_missing&&net.route!==false;
  $("syncClock").hidden=!net.clock_missing;
  $("noticeTitle").textContent=net.route===false?"键盘未检测到上网连接":"键盘正在等待校时";
  const alerts=[];
  if(net.hub_unstable)alerts.push("键盘内部 USB 集线器反复断开，请检查供电、数据线或更换 USB 接口。");
  if(net.route===false)alerts.push("请连接 Wi-Fi 或开启 USB 网络共享。电脑联网时仍可查询和安装官方应用。");
  if(net.clock_missing)alerts.push("键盘时间尚未同步，可能影响安全连接和定时备份。");
  $("noticeText").textContent=alerts.join("");
  $("route").classList.toggle("danger",d?.layout==="legacy");
  $("route").textContent=!d?"连接键盘后，将根据当前系统选择升级方式。":d.layout==="legacy"?
    "首次升级将通过 USB 重新分区，清空键盘上的所有用户数据。请先在「备份与恢复」中导出配置，并将存档和文件另存到电脑。":
    "键盘可独立联网检查并下载。没有可用网络时，也可以选择电脑上的签名升级包。";
  $("appRows").replaceChildren();$("records").hidden=true;
  $("source").replaceChildren(new Option("已安装应用",""),new Option("官方软件源","official"));
  $("backupFileHint").textContent=d&&!d.backups?"保存或恢复本机系统偏好，不包含 Wi-Fi、授权和应用。":"将机内备份保存到电脑，或将文件导入原键盘的历史记录。导入不会直接覆盖配置。";
  $("appHint").textContent=d&&!d.apps?"键盘没有应用管理服务，请先升级系统。":"查看已安装的应用，或选择软件源查询可用更新。";
  $("backupHint").textContent=d&&!d.backups?"可在下方导出旧系统的显示、声音、时区和代理偏好。升级后支持机内备份。":
    "设置自动备份、创建手动备份，或从历史记录中按项恢复。";
  renderUpdate(null);enable();
  window.backupCenterUI?.refresh();
}
function current(){return document.querySelector("#sections [aria-current]").dataset.pane;}
async function readUpdate(){
  try{return await request("status");}
  catch(e){
    // A previous OTA failure must not turn a successful USB connection or
    // clock adjustment into an error. Keep it on the firmware card.
    if(e.code==="UPDATE_FAILED")return {phase:"error",message:e.message};
    if(e.code==="BLOCKED_FIRMWARE")return {phase:"blocked",message:e.message};
    throw e;
  }
}
async function detect(){
  showDevice(null);
  const data=await request("detect");
  showDevice(data);
  if(current()==="apps"&&data.apps)await loadApps(true);
  if(current()==="system"&&data.ota)renderUpdate(await readUpdate());
}
function size(n){return n<1048576?Math.ceil(n/1024)+" KiB":(n/1048576).toFixed(1)+" MiB";}
function renderUpdate(r){
  clearTimeout(poll);update=r;
  const phase=r?.phase||"idle";
  let title="检查官方系统版本",note="只检查版本，不会自动安装。",action="检查更新";
  $("meter").hidden=true;
  if(phase==="error"){title="上次更新检查未完成";note=r.message;action="重新检查";}
  if(phase==="blocked"){title="此固件有已知问题，已停止安装";note=r.message;action="重新检查";}
  if(phase==="current"){title="已是最新版本";note="当前系统已与官方更新目录核对。";}
  if(phase==="withdrawn"){title="当前没有可用更新";note="请稍后重新检查。";}
  if(phase==="available"||phase==="verified"){
    title=(phase==="verified"?"已下载并校验 · ":"发现新版本 · ")+r.version+"　"+size(r.total);
    note=r.notes;
    if(r.missing_mib>0){
      note="键盘可用 "+r.free_mib+" MiB，需要 "+r.required_mib+" MiB。还差 "+r.missing_mib+" MiB，请先释放升级空间。";
      action="重新检查";
    }else if(phase==="available")action="下载更新";
    else if(r.installable)action="安装更新";
    else note+="　请先核对配套恢复环境，尚未安装。";
  }
  if(["checking","downloading","verifying"].includes(phase)){
    title=phase==="checking"?"核对发布信息":phase==="downloading"?"正在下载更新":"正在校验更新";
    note=r.retry_after?"网络中断，稍后自动重试下载。请保持供电。":"请保持键盘供电。";
    if(r.total){
      $("meter").hidden=false;$("meter").value=100*r.done/r.total;
      note=size(r.done)+" / "+size(r.total)+(r.speed?" · "+size(r.speed)+"/s · 约 "+Math.ceil((r.total-r.done)/r.speed)+" 秒":"");
    }
    poll=setTimeout(pollUpdate,2300);
  }
  if(phase==="rebooting"){title="键盘正在重启";note="请保持供电。看到桌面后重新检测，核对实际系统版本。";}
  $("releaseTitle").textContent=title;$("releaseText").textContent=note;$("check").textContent=action;
  enable();
}
async function pollUpdate(){
  if(!device||current()!=="system")return;
  if(busy||$("backupCenter").open){poll=setTimeout(pollUpdate,2300);return;}
  try{renderUpdate(await readUpdate());}
  catch(e){renderUpdate(null);notify(e.message,"bad");}
}
const risks={unofficial:"来自非官方发布者，应用可在键盘上运行原生代码。",downgrade:"这是降级，旧版本可能不支持当前数据。",replace_previous:"将替换上一次普通回滚记录。",
  replace_release:"会更新原有正式版备份。",exit_app:"将关闭正在运行的应用。",remove_app:"卸载程序，保留个人数据。",remove_system:"这是预装应用，卸载后相关功能将无法使用。"};
async function confirmPlan(plan){
  const d=plan.details,k=plan.kind;
  if(k==="upgrade"&&d.wipe_userdata!==true){
    await request("cancel",{review:plan.review});
    throw Error("请更新 BoardDuet 后重新检查首次升级包。");
  }
  const titles={syncClock:"使用电脑时间校准键盘",remove:"卸载应用",restoreApp:"恢复正式版",subscribe:"添加软件源",localApp:"安装本地应用",install:"安装应用",import:"导入配置备份",
    restart:"重新启动键盘",upgrade:"清空数据并升级",systemRestore:"恢复系统备份",installFirmware:"备份并安装系统更新"};
  titles.archivePrevious="保存上版系统";titles.releaseSpace="释放升级空间";
  const verb=d.backup_only?(d.backup_current?"更新正式版备份":"保存正式版备份"):titles[k];
  const body=$("reviewBody");body.replaceChildren();$("reviewTitle").textContent=verb;
  if(k==="syncClock"){
    body.append(el("strong","电脑当前时间："+d.time),el("p","请先核对电脑时间。只校准键盘时钟，不更改时区或网络设置。自动备份和系统安装仍需网络校时。"));
  }else if(k==="subscribe"){
    body.append(el("strong",d.project),el("p","来源 "+d.id+" · "+d.count+" 个版本。请从发布者处独立核对完整公钥指纹。"),el("code",d.fingerprint));
  }else if(k==="import"){
    body.append(el("strong",d.name||"配置备份"),el("p",d.direct?"将备份并覆盖当前系统偏好，需要重启生效。":d.count+" 项 · 将加入原键盘的备份历史。导入后请再选择要恢复的项目。"));
  }else if(k==="archivePrevious"||k==="releaseSpace"){
    body.append(el("strong","上版系统 "+d.source));
    if(k==="archivePrevious")body.append(el("p","将加密保存到本机并回读验证，不会删除键盘上的副本。系统备份不含用户分区，恢复时需要同一把键盘和原电脑的备份密钥。"));
    else body.append(el("p","预计释放 "+d.reclaim_mib+" MiB。将删除上版系统的回退副本及固件下载缓存，不会删除应用、存档或配置备份。"),
      el("strong",d.archivable?"清理后无法再从键盘取回上版系统。如需保留，请取消并先保存到电脑。":"上次清理中断，将继续清理未完成的部分。","danger"));
  }else if(k==="restart")body.append(el("p","未保存的操作会丢失。若有待恢复项目，将在启动时核对并恢复。"));
  else if(["upgrade","systemRestore","installFirmware"].includes(k)){
    body.append(el("strong","EScreen 1.91 · "+(d.version||"未标记版本")));
    if(k==="upgrade")body.append(el("strong","将清空键盘上的设置、存档、个人文件、机内备份及后装应用，无法撤销。","danger"));
    if(d.notes)body.append(el("p",d.notes));
    body.append(el("p",k==="upgrade"?"将先另存旧系统备份，再通过 USB 重新分区。系统备份不含用户分区，也不能在新布局直接恢复。若尚未导出配置或另存重要文件，请先取消。":
      k==="systemRestore"?"将进入 Loader 覆盖启动和系统分区，包括应用、网络与信任配置。不会回退用户分区或存档。":
      "将先备份，再重启到恢复环境安装。请保持供电，切勿拔线。"));
    body.append(el("p","中断写入可能导致键盘无法启动。","danger"));
  }else{
    body.append(el("strong",d.name||d.app),el("p",(d.current?d.current+" → ":"")+d.version+" · "+d.source));
    if(d.backup_only)body.append(el("p","保留当前开发版，仅保存正式版。"));
    if(d.install_runtime)body.append(el("p","需要同时安装配套运行库。"));
    for(const r of d.risks||[])body.append(el("p",risks[r]||r));
    if(d.publisher&&d.source!=="official")body.append(el("code",d.publisher));
  }
  const ok=$("approve");
  ok.textContent=verb;ok.classList.toggle("danger",["remove","systemRestore","upgrade","releaseSpace"].includes(k));ok.disabled=false;
  if(k==="subscribe"||["upgrade","systemRestore","installFirmware","releaseSpace"].includes(k)||d.risks?.includes("unofficial")){
    const label=el("label","","check"),box=el("input");box.type="checkbox";
    label.append(box,el("span",k==="subscribe"?"我已核对上述完整指纹":k==="upgrade"?"我确认清空键盘上的全部用户数据":"我了解并接受本次操作的影响"));body.append(label);
    ok.disabled=true;box.onchange=()=>ok.disabled=!box.checked;
  }
  const accepted=await modal("review");
  const action=k==="upgrade"?"confirmUsbErase":"confirm";
  let r;
  try{
    r=await request(accepted?action:"cancel",{review:plan.review});
  }catch(e){
    if(accepted&&["upgrade","systemRestore"].includes(k)&&(e.code==="RESULT_UNKNOWN"||!e.code)){
      showDevice(null);
      $("connected").textContent="等待重新检测";
      $("deviceDesc").textContent="未能确认键盘是否已启动。请保持供电，看到桌面后点击「重新检测」。";
      throw Object.assign(new Error("未能核对系统版本，请勿重复刷写。若键盘显示错误，请记下屏幕提示。"),{code:"RESULT_UNKNOWN"});
    }
    throw e;
  }
  if(!accepted)return "";
  if(r.verified==="archived")return "上版系统已加密保存并回读验证，键盘上的副本仍在。";
  if(k==="releaseSpace"&&r.cleaned===true){renderUpdate(r);return "已释放升级空间，当前可用 "+r.free_mib+" MiB。请重新检查更新。";}
  if(r.verified==="clock"){await detect();return "已核对键盘时间。系统仍会在联网后自动校时。";}
  if(r.phase==="rebooting"||r.verified==="restarting"){
    renderUpdate({phase:"rebooting"});return "已请求重启，完成后请重新检测并核对结果。";
  }
  if(r.verified==="booted"){await detect();return "键盘已重新连接，系统版本 "+(r.version||"未标记")+"。";}
  const message={installed:"应用安装完成",backed_up:"正式版备份已保存",removed:"应用已卸载",restored:"正式版已恢复",subscribed:"软件源已添加",
    preferences:"配置已写入，请重启键盘后核对",imported:"已导入，请在机内备份中选择恢复项目",existing:"该备份已在键盘上，可直接查看"}[r.verified];
  if(!message)throw Error("未确认");
  if(current()==="apps"){
    try{await loadApps(true,k==="subscribe"?d.id:"");}catch{return message+"。请手动刷新列表。";}
  }
  return message+"。";
}
async function review(op,p){return confirmPlan(await request(op,p));}
async function loadApps(refresh=false,select){
  const picker=$("source"),rows=$("appRows");rows.replaceChildren();
  if(refresh){
    const old=select??picker.value;
    let sources;
    try{sources=await request("sources");}
    catch(e){if(!device)throw e;sources=[{id:"official",enabled:true}];}
    picker.replaceChildren(new Option("已安装应用",""));
    for(const src of sources){
      const opt=new Option(src.id==="official"?"官方软件源":src.name,src.id);
      opt.disabled=!src.enabled;picker.add(opt);
    }
    if(Array.from(picker.options).some(o=>o.value===old&&!o.disabled))picker.value=old;
  }
  const source=picker.value;
  const data=await request(source?"catalog":"apps",source?{source}:{});
  $("appHint").textContent=source?(data.via==="pc"?"电脑获取 · 键盘验签通过 · ":"已校验软件源 · ")+data.items.length+" 个版本":
    "已安装 "+data.items.length+" 个应用"+(data.skipped?" · 有 "+data.skipped+" 项未能读取":"");
  if(!data.items.length)rows.append(el("p",source?"这个软件源暂无可安装的应用。":"键盘上没有可显示的应用。"));
  for(const a of data.items){
    const title=a.name+"　"+a.version;
    const info=[a.source==="official"?"官方":a.source==="builtin"?"预装":a.source,a.app];
    const actions=[];
    if(source){
      if(a.current)info.push("已安装 "+a.current);
      const op=a.same?"已安装":a.backup_only?"备份正式版":a.older?"切换到旧版":a.current?(a.update===false?"切换来源":"更新"):"安装";
      if(!a.same)actions.push(button(op,()=>task("正在核对安装方案…",()=>review("install",{app:a.app,version:a.version,source,sha256:a.sha256,publisher:data.publisher})),"primary"));
      else info.push("已是此版本");
    }else{
      const args={app:a.app,version:a.version,source:a.source};
      if(a.restore)actions.push(button("恢复正式版",()=>task("正在核对备份…",()=>review("restoreApp",args))));
      if(a.uninstall)actions.push(button("卸载",()=>task("正在核对应用…",()=>review("remove",args)),"danger"));
      if(a.original_error)info.push("正式版备份异常");
    }
    rows.append(item(title,info.join(" · "),...actions));
  }
}
async function exportsList(before=""){
  if(!device.backups){await request("export",{id:"preferences"});return "旧系统偏好已加密保存。";}
  const r=await request("history",{request:{op:"list",before}});
  const records=$("records");records.hidden=false;records.replaceChildren(el("strong","选择要导出的备份"));
  if(!r.rows.length)records.append(el("p","请先创建一份机内备份。"));
  for(const a of r.rows)if(a.kind!=="damaged")records.append(item(a.name||"机内备份",new Date(a.created*1000).toLocaleString("zh-CN"),
    button("保存到电脑",()=>task("请在电脑上选择保存位置…",async()=>{await request("export",{id:a.id});return "已加密导出配置备份。";}))));
  if(r.more)records.append(button("更早的记录",()=>task("正在读取…",()=>exportsList(r.rows.at(-1).id))));
}
$("sections").onclick=e=>{
  const btn=e.target.closest("[data-pane]");if(!btn||busy)return;
  $("sections").querySelector("[aria-current]").removeAttribute("aria-current");btn.setAttribute("aria-current","page");
  for(const p of $("panes").children)p.hidden=p.id!==btn.dataset.pane;
  notify("");clearTimeout(poll);
  if(!device)return;
  if(current()==="apps"&&device.apps)task("正在查询键盘应用…",()=>loadApps(true));
  if(current()==="system"&&device.ota)pollUpdate();
};
$("syncClock").onclick=()=>task("正在核对时间…",()=>review("syncClock",{}));
$("refresh").onclick=()=>task("正在检测…",detect);
$("check").onclick=()=>task("正在核对版本…",async()=>{
  if(update?.missing_mib>0){renderUpdate(await request("check"));return;}
  if(update?.phase==="verified"&&update.installable)return review("installFirmware",{token:update.token,version:update.version});
  const r=update?.phase==="available"?await request("download",{token:update.token}):await request("check");
  if(r.review)return confirmPlan(r);
  renderUpdate(r);
});
for(const op of ["archivePrevious","releaseSpace"])
  $(op).onclick=()=>task("正在核对上次升级和保护备份…",()=>review(op,{}));
$("source").onchange=()=>task("正在查询软件源…",()=>loadApps());
$("loadApps").onclick=()=>task("正在刷新应用…",()=>loadApps(true));
$("addSource").onclick=async()=>{
  if(await modal("subscribe"))await task("正在核对发布者签名…",()=>review("subscribe",{project:$("project").value.trim()}));
};
for(const op of ["localApp","localFirmware","systemRestore","import","restart"])
  $(op).onclick=()=>task(op==="restart"?"请确认重启…":"请在本机文件选择器中选择文件…",()=>review(op,{}));
$("systemBackup").onclick=()=>task("请选择新文件用于保存系统备份…",async()=>{
  await request("systemBackup");return "系统备份已加密保存并回读验证。";
});
$("export").onclick=()=>task("正在读取备份列表…",()=>exportsList());
document.querySelectorAll("[data-close]").forEach(b=>b.onclick=()=>b.closest("dialog").close());
let probing=false;
setInterval(async()=>{
  if(!session||busy||probing||document.hidden||document.querySelector("dialog[open]")||otaInProgress())return;
  probing=true;
  try{
    const {online}=await request("presence");
    if(busy||document.querySelector("dialog[open]"))return;
    if(online&&!device)await task("正在识别键盘…",detect);
    if(!online&&device){showDevice(null);notify("键盘已断开。重新连接后会自动检测。");}
  }catch(e){if(e.code==="EXPIRED"){session="";showDevice(null);notify(e.message,"bad");}}
  finally{probing=false;}
},6000);
function otaInProgress(){return ["downloading","checking","verifying"].includes(update?.phase);}
window.addEventListener("pagehide",e=>{if(!e.persisted&&session&&!busy)request("close").catch(()=>{});});
window.addEventListener("pageshow",e=>{if(e.persisted)location.reload();});
window.addEventListener("DOMContentLoaded",()=>task("正在连接本机服务…",async()=>{
  const role=await (await fetch("/role")).json();
  if(!role.local)throw Error();
  instance=role.instance;
  session=(await request("open")).session;
  await detect();
}));

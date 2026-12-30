"use strict";

// NoVNC receives a connected, authenticated binary channel, never a URL with
// credentials. This dialog owns no ADB target, input lease or program grant.
window.simulator=(()=>{
  const dialog=$("simDialog"), host=$("simHost"), folder=$("simFolder"), app=$("simApp");
  const start=$("simStart"), stateLine=$("simState"), view=$("simView");
  let socket=null, rfb=null, locationKey="", scope="", pending=false;
  const errors={
    SIM_BUSY:"另一窗口正在模拟，先关闭那里的模拟器再试。",
    SIM_CACHE:"开发电脑的模拟缓存不可用，请检查当前账户的缓存目录。",
    SIM_APP:"工程中的应用已变化，请重新选择文件夹。",
    SIM_DEPS:"开发电脑缺少模拟工具。请让 Copilot 检查工程的 sim/install-sim-deps.sh 和 Xvfb、x11vnc。",
    SIM_BUILD:"没有编译成功。请让 Copilot 在同一工程用 make sim 检查所选应用和模拟器依赖。",
    SIM_DISPLAY:"应用窗口未能打开。请检查字体、资源和 Xvfb，或试试其他应用。",
    NOT_PROJECT:"没找到 EScreen 应用。请选择包含 apps、sim 和 tools 的工程根目录。",
    SIM_TIMEOUT:"等待超时，请在开发电脑检查编译是否完成。",
    STATION_OFFLINE:"开发电脑已断开。请重新连接后选择工程。",
    UNAUTHORIZED:"登录已失效，请重新登录。"
  };
  const connection=()=>directory?.program_link?.direct?directory.program_link.connection:"";
  function status(text,error=false){
    stateLine.textContent=text;stateLine.classList.toggle("error",error);
  }
  function controls(busy){
    start.disabled=busy||!app.value;
    start.hidden=busy;
    $("simStop").hidden=!busy;
    $("simSave").hidden=!rfb;
    $("simSetup").hidden=busy;
    $("simPick").disabled=!!socket;
    host.disabled=!!socket;
  }
  function stop(text="",error=false){
    const ws=socket, client=rfb;
    socket=rfb=null;
    client?.disconnect();
    ws?.close();
    $("simCanvas").replaceChildren();
    view.hidden=true;
    controls(false);
    status(text,error);
  }
  function attach(ws,RFB){
    view.hidden=false;
    const client=rfb=new RFB($("simCanvas"),ws,{shared:false});
    client.scaleViewport=true;
    client.addEventListener("connect",()=>{
      if(rfb!==client)return;
      status("模拟中 · "+app.selectedOptions[0].textContent+"。点击画面后可用方向键、回车和 Esc。");
      controls(true);client.focus();
    });
    client.addEventListener("disconnect",()=>{
      if(rfb===client)stop("模拟已结束。修改代码后可重新启动，键盘未被修改。");
    });
    ws.send(new Uint8Array([49]));
  }
  async function connect(run){
    if(socket||!folder.value||!dialog.open)return;
    const tag=host.value;
    if(tag&&tag!==connection())return reset();
    const ws=socket=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/sim");
    ws.binaryType="arraybuffer";
    controls(run);
    status(run?"正在准备模拟环境…":"正在查找工程里的应用…");
    let listed=false;
    ws.onopen=()=>{
      if(socket!==ws)return ws.close();
      ws.send(JSON.stringify({code,connection:tag,folder:folder.value,app:run?app.value:""}));
    };
    ws.onmessage=async event=>{
      if(socket!==ws)return;
      try{
        const row=JSON.parse(event.data);
        if(row.code)return stop(errors[row.code]||"启动失败，请重新核对工程目录和开发电脑。",true);
        if(row.apps&&!run){
          const entries=Object.entries(row.apps);
          app.replaceChildren(...entries.map(([id,name])=>new Option(name+" · "+id,id)));
          if(row.apps.focus)app.value="focus";
          $("simApps").hidden=false;listed=true;
          status("找到 "+entries.length+" 个应用。选好后点击「启动模拟」。");
        }else if(row.phase==="building")status("正在编译 "+app.selectedOptions[0].textContent+"，首次编译可能需要几分钟…");
        else if(row.phase==="starting")status("编译完成，正在打开 536 × 240 模拟屏幕…");
        else if(row.phase==="ready"&&run){
          const {default:RFB}=await import("/vendor/novnc.mjs");
          if(socket===ws)attach(ws,RFB);
        }
      }catch{if(socket===ws)stop("模拟连接未能建立，请检查服务版本并重试。",true);}
    };
    ws.onclose=()=>{
      if(socket!==ws)return;
      if(listed){socket=null;controls(false);}
      else stop("模拟连接已断开，请检查开发电脑和工程后重试。",true);
    };
  }
  function reset(){
    stop();
    app.replaceChildren();$("simApps").hidden=true;
    folder.value="";
    $("simChoose").hidden=!host.options.length;
    $("simConnect").hidden=!!connection();
    host.parentElement.hidden=!host.options.length;
    start.disabled=true;
    status(host.options.length?"请选择要预览的 EScreen 工程。":"请连接存放 EScreen 工程的开发电脑。");
  }
  function update(check){
    $("simOpen").hidden=!state.simulator||!!station||guest;
    $("simOpen").lastChild.textContent=check.kind==="ready"?"打开模拟器":"没有键盘？先用模拟器";
    if(dialog.open&&(scope!==connection()||!state.simulator||station||stopped||lost||changing||$("login").open))dialog.close();
  }
  $("simOpen").onclick=()=>{
    if(!state.simulator||station||guest)return;
    window.screenMirror.stop();
    scope=connection();
    const key=scope||"local";
    if(key!==locationKey){
      locationKey=key;host.replaceChildren();
      if(scope)host.add(new Option("编译机 · "+directory.saved.host,scope));
      if(state.system==="linux")host.add(new Option("当前 Linux 电脑",""));
      reset();
    }
    dialog.showModal();
    if(host.options.length&&!folder.value)status("请选择要预览的 EScreen 工程。");
    if(!host.options.length)status("请连接存放 EScreen 工程的开发电脑。");
    if(host.value&&!folder.value&&$("projectFolder").value){
      folder.value=$("projectFolder").value;connect(false);
    }
  };
  host.onchange=reset;
  $("simConnect").onclick=()=>{pending=true;dialog.close();$("remote").click();};
  $("stations").addEventListener("close",()=>{pending=false;});
  function resume(){
    if(!pending||!connection()||!state.simulator||station||guest)return false;
    pending=false;
    $("stations").close();
    $("simOpen").click();
    return true;
  }
  folder.oninput=()=>{app.replaceChildren();$("simApps").hidden=true;connect(false);};
  start.onclick=()=>connect(true);
  $("simStop").onclick=()=>stop("正在结束本次模拟。可重新选择应用。");
  $("simSave").onclick=()=>{
    if(!rfb)return;
    const link=el("a");link.href=rfb.toDataURL("image/png");link.download="模拟-"+app.value+"-"+Date.now()+".png";link.click();
  };
  for(const key of $("simKeys").children)key.onclick=()=>{rfb?.sendKey(Number(key.dataset.key));rfb?.focus();};
  dialog.addEventListener("cancel",event=>{if(rfb)event.preventDefault();});
  dialog.onclose=()=>{stop();window.screenMirror.render(diagnostics.connection());};
  window.addEventListener("pagehide",()=>stop());
  return {update,resume};
})();

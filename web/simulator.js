"use strict";

// The two views share one frame. A project selection travels as opaque IDs;
// the program can choose an app but never supply another host or folder.
window.simulator=(()=>{
  const panel=$("simPanel"), host=$("simHost"), folder=$("simFolder"), app=$("simApp");
  const start=$("simStart"), stateLine=$("simState"), view=$("simView");
  let socket=null, rfb=null, locationKey="", scope="", pending=false, active=false, liveVisible=false;
  let selected=null, request=null, seen="", deployment="", audio=false;
  let retry=0, manual=null;
  const errors={
    SIM_CLIENT:"请更新开发账户的 BoardDuet 客户端，再从同一工程接入。",
    PROJECT_OFFLINE:"项目已退出，请在开发设置中重新接入。",
    GRANT_EXPIRED:"项目授权已失效，请重新确认。",
    CHECK_BUSY:"正在检查项目，请稍后再试。",
    SIM_BUSY:"另一窗口正在模拟，先关闭那里的模拟器再试。",
    SIM_CACHE:"开发电脑的模拟缓存不可用，请检查当前账户的缓存目录。",
    SIM_APP:"项目中没有这个应用，请核对应用 ID 和构建文件。",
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
    if(active&&homeView.active)homeView.advance(diagnostics.connection());
  }
  function layout(visible=liveVisible){
    liveVisible=visible;
    const docked=active||liveVisible;
    $("deviceHome").classList.toggle("mirroring",docked);
    $("keyboardArt").hidden=docked;
    $("previewDock").hidden=!docked;
    $("previewBar").hidden=!state.simulator||guest||!!station;
    $("simOpen").hidden=docked||!state.simulator||!!station||guest;
    $("sourceLive").checked=!active;
    $("sourceSim").checked=active;
    panel.hidden=!active;
  }
  function route(){
    const selected=compilerPanel.setup?.().view;
    const managed=window.developmentGuide?.route(selected);
    if(managed!==undefined)return managed;
    if(!selected?.runner||selected.account?.status!=="active")return null;
    if(selected.connected?(!selected.account.direct||selected.connection!==connection()):selected.board?.id!=="local")return null;
    return {connection:selected.connection,grant:selected.account.id,project:selected.runner.id,
      name:selected.runner.name,key:selected.id,selectionKey:selected.runner.entry||selected.id};
  }
  function report(state){
    if(!request)return;
    api("ui.preview",{id:request.id,grant:request.grant,state}).catch(()=>{});
  }
  function controls(busy){
    start.disabled=busy||!app.value;
    start.hidden=busy;
    $("simStop").hidden=!busy;
    $("simSave").hidden=!rfb;
    $("simName").textContent=busy?(app.selectedOptions[0]?.textContent||"正在启动"):"模拟屏幕";
    $("simSetup").hidden=busy;
    $("simPick").disabled=!!socket;
    host.disabled=!!socket;
  }
  function stop(text="",error=false){
    clearTimeout(retry);retry=0;
    previewAudio.clear();
    if(request){report(error?"failed":"stopped");request=null;}
    const ws=socket, client=rfb;
    socket=rfb=null;
    client?.disconnect();
    ws?.close();
    $("simCanvas").replaceChildren();
    view.hidden=true;
    controls(false);
    status(text,error);
  }
  function attach(ws,RFB,fromTree){
    view.hidden=false;
    const client=rfb=new RFB($("simCanvas"),ws,{shared:false});
    client.scaleViewport=true;
    client.addEventListener("connect",()=>{
      if(rfb!==client)return;
      if(!fromTree)appWorkspace.useSim(app.value);
      status(audio?"模拟中 · 点击画面后可用方向键、回车和 Esc。":"模拟中 · 编译机缺少音频组件，请检查 PulseAudio 和 parec。",!audio);
      report("running");
      controls(true);
      if(!request)client.focus();
    });
    client.addEventListener("disconnect",()=>{
      if(rfb===client)live();
    });
    ws.send(new Uint8Array([49]));
  }
  async function connect(run,attempt=0,treeApp=""){
    if(socket||!active||(!selected&&!folder.value))return;
    const tag=selected?.connection??host.value;
    if(tag&&tag!==connection())return live();
    const ws=socket=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/sim");
    ws.binaryType="arraybuffer";
    controls(run);
    status(run?"正在准备模拟环境…":"正在查找工程里的应用…");
    let listed=false;
    ws.onopen=()=>{
      if(socket!==ws)return ws.close();
      const binding=selected?.development?{development:selected.development}:selected?{grant:selected.grant,project:selected.project}:{folder:folder.value};
      ws.send(JSON.stringify({code,connection:tag,...binding,app:run?(treeApp||app.value):""}));
    };
    ws.addEventListener("message",event=>{
      if(socket!==ws||typeof event.data!=="string"||!event.data.startsWith('{"pcm":'))return;
      event.stopImmediatePropagation();
      if(rfb)previewAudio.pcm(JSON.parse(event.data).pcm);
    },true);
    ws.onmessage=async event=>{
      if(socket!==ws)return;
      try{
        const row=JSON.parse(event.data);
        if(row.code==="SIM_BUSY"&&attempt<10){
          socket=null;ws.close();
          status("正在等待上一次模拟退出…");
          retry=setTimeout(()=>{retry=0;connect(run,attempt+1,treeApp);},350);
          return;
        }
        if(row.code)return stop(errors[row.code]||"启动失败，请重新核对工程目录和开发电脑。",true);
        if(row.apps&&!run){
          const entries=Object.entries(row.apps);
          if(!selected){
            const key=manual?.folder===folder.value?manual.key:"manual:"+crypto.randomUUID();
            manual={key,name:"模拟工程",folder:folder.value,host:host.value,
              manual:{apps:row.apps,metadata:row.metadata,runnable:row.runnable}};
            appWorkspace.sync();
          }
          app.replaceChildren(...entries.map(([id,name],i)=>new Option(appWorkspace.title(id,name,i),id)));
          const desired=appWorkspace.selected;
          if(desired&&Object.hasOwn(row.apps,desired))app.value=desired;
          else if(desired&&!request){
            app.prepend(new Option("当前应用尚未就绪，请选择其他应用",""));
            app.value="";
          }
          const requested=treeApp||request?.app;
          if(requested){
            if(!Object.hasOwn(row.apps,requested))return stop(errors.SIM_APP,true);
            app.value=requested;
          }
          $("simApps").hidden=false;listed=true;
          status("找到 "+entries.length+" 个应用。选好后点击「启动模拟」。");
        }else if(row.phase==="building")status("正在编译 "+app.selectedOptions[0].textContent+"，首次编译可能需要几分钟…");
        else if(row.phase==="starting")status("编译完成，正在打开 536 × 240 模拟屏幕…");
        else if(row.phase==="ready"&&run){
          audio=row.audio===true;
          previewAudio.available(audio);
          const {default:RFB}=await import("/vendor/novnc.mjs");
          if(socket===ws)attach(ws,RFB,!!treeApp);
        }
      }catch{if(socket===ws)stop("模拟连接未能建立，请检查服务版本并重试。",true);}
    };
    ws.onclose=()=>{
      if(socket!==ws)return;
      if(listed){
        socket=null;controls(false);
        if(request||treeApp)connect(true,0,treeApp);
      }
      else stop("模拟连接已断开，请检查开发电脑和工程后重试。",true);
    };
  }
  function reset(){
    manual=null;
    stop();
    app.replaceChildren();$("simApps").hidden=true;
    folder.value="";
    $("simChoose").hidden=!host.options.length&&!selected;
    $("simConnect").hidden=!!connection()||!!selected;
    host.parentElement.hidden=!!selected||host.options.length<2;
    $("simFolderRow").hidden=!!selected;
    start.disabled=true;
    $("simIntro").textContent=selected?"当前项目 · "+selected.name+"（"+(selected.connection?directory.saved.host:"本机 Linux")+"）":
      "在开发电脑上预览应用，确认效果后再安装到键盘。";
    status(host.options.length?"选择可信的 EScreen 工程，启动时会编译并运行其中的代码。":"请连接存放 EScreen 工程的开发电脑。");
  }
  function update(check){
    const valid=state.simulator&&!guest&&!station&&!stopped&&!lost&&!changing&&!$("login").open;
    const current=route();
    if(active&&(!valid||scope!==connection()||selected?.key!==current?.key)){
      close();
      if(valid&&current)open();
    }
    layout();
    if(!valid||!current||current.development)return;
    const grant=state.programs?.find(g=>g.id===current.grant&&g.status==="active"&&grantInTime(g));
    if(!grant)return;
    const job=grant.deployment;
    const installing=job&&["writing","succeeded"].includes(job.state);
    if(installing&&job.job_id!==deployment){
      deployment=job.job_id;
      if(active&&(!job.project_id||job.project_id===current.project))live();
    }
    const event=grant.preview;
    if(!event||event.project!==current.project||event.id===seen||event.state!=="queued"||!combinedScope(grant.scope))return;
    if(document.hidden&&event.mode==="simulator"){
      if(active&&grant.scope==="full")close();
      return;
    }
    seen=event.id;
    if(event.mode==="simulator"){
      if(installing&&(job.state==="writing"||job.started>=event.ts))return;
      open({...event,grant:grant.id});
    }else{
      live();
      if(event.mode==="ready")previewAudio.ready(grant,event);
      else api("ui.preview",{id:event.id,grant:grant.id,state:"live"}).catch(()=>{});
    }
  }
  function close(){
    if(active)stop();
    active=false;selected=null;
    previewAudio.reset();
    layout();
  }
  function live(){
    close();
    if(homeView.active){
      homeView.advance(diagnostics.connection());
      window.screenMirror.render(diagnostics.connection());
    }
  }
  function open(event=null,treeApp=""){
    if(!state.simulator||station||guest||!homeView.active)return;
    if(active)stop();
    active=true;
    previewAudio.reset();
    window.screenMirror.stop();
    scope=connection();
    selected=route();
    const key=selected?.key||scope||"local";
    if(key!==locationKey){
      locationKey=key;host.replaceChildren();
      if(scope)host.add(new Option("编译机 · "+directory.saved.host,scope));
      if(state.system==="linux")host.add(new Option("当前 Linux 电脑",""));
      reset();
    }
    layout();
    request=event;
    if(event)report("starting");
    if(!selected&&host.value&&host.value===scope&&!folder.value)folder.value=compilerPanel.lastFolder?.()||"";
    if(selected||folder.value){
      if(!selected)$("simIntro").textContent="已沿用上次选择的目录。请确认是可信工程后再启动。";
      app.replaceChildren();$("simApps").hidden=true;
      connect(false,0,treeApp);
    }else if(!host.options.length)status("请连接存放 EScreen 工程的开发电脑。");
    else status("请选择要预览的 EScreen 工程。");
  }
  $("simOpen").onclick=()=>open();
  $("sourceLive").onchange=live;
  $("sourceSim").onchange=()=>open();
  host.onchange=reset;
  $("simConnect").onclick=()=>{pending=true;live();$("remote").click();};
  $("stations").addEventListener("close",()=>{pending=false;});
  function resume(){
    if(!pending||!connection()||!state.simulator||station||guest)return false;
    pending=false;
    $("stations").close();
    open();
    return true;
  }
  folder.oninput=()=>{clearTimeout(retry);retry=0;app.replaceChildren();$("simApps").hidden=true;connect(false);};
  app.onchange=()=>{
    start.disabled=!app.value;
    if(app.value)appWorkspace.useSim(app.value);
  };
  function selectApp(id){
    if(!active||socket||request||$("simSetup").hidden)return;
    if([...app.options].some(option=>option.value===id)){
      app.value=id;start.disabled=false;
    }
  }
  start.onclick=()=>{if(app.value)connect(true);};
  $("simStop").onclick=live;
  $("simSave").onclick=()=>{
    if(!rfb)return;
    const link=el("a");link.href=rfb.toDataURL("image/png");link.download="模拟-"+app.value+"-"+Date.now()+".png";link.click();
  };
  for(const key of $("simKeys").children)key.onclick=()=>{rfb?.sendKey(Number(key.dataset.key));rfb?.focus();};
  window.addEventListener("pagehide",close);
  document.addEventListener("keydown",event=>{
    if(active&&!rfb&&event.key==="Escape"&&!document.querySelector("dialog[open]")){
      event.preventDefault();live();
    }
  });
  function summary(){
    if(!active)return null;
    const title=request?"Copilot 正在模拟"+(app.selectedOptions[0]?" · "+app.selectedOptions[0].textContent:""):rfb?"正在预览应用":"模拟器";
    return {title,hint:stateLine.classList.contains("error")?stateLine.textContent:
      "这里显示开发电脑上的运行效果，不会修改键盘。告诉 Copilot 哪些地方还需要调整。",
      label:"提出修改意见",action:async()=>{
        if(rfb)await appWorkspace.useSim(app.value);
        diagnostics.handoff("revise");
      }};
  }
  function workspaceRoute(){
    return route()||(!selected&&scope===connection()&&manual?.folder===folder.value&&manual.host===host.value?manual:null);
  }
  function launch(key,id){
    if(workspaceRoute()?.key!==key||stopped||lost||changing||appWorkspace.selected!==id)return;
    open(null,id);
    if(active)$("previewDock").scrollIntoView({block:"nearest"});
  }
  return {update,resume,layout,close,summary,workspaceRoute,selectApp,launch,live,get active(){return active;}};
})();

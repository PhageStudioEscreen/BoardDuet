"use strict";

// This script loads last, after the workstation and its panels are registered.
const webSession=(()=>{
  const deviceKey="boardduet-device", remember=$("rememberDevice");
  const rememberMinutes=$("rememberMinutes");
  remember.onchange=()=>{$("rememberTerm").hidden=guest||!remember.checked;};
  let setupRequired=false, workspaceStarted=false, device="", localOnly=false;
  const tabKey=()=>guest?"rk-guest":"rk-local";
  function storedDevice(){
    try{return localStorage.getItem(deviceKey)||"";}catch{return "";}
  }
  function forgetDevice(){
    if(device&&storedDevice()===device)localStorage.removeItem(deviceKey);
    device="";
  }
  const loginForm=$("loginForm"), passcode=$("guestLogin").content.querySelector("input");
  const rememberChoice=()=>remember.checked?{remember:true,rememberMinutes:Number(rememberMinutes.value)}:{};

  function loginFeedback(message="",field=null){
    $("loginError").hidden=!message;
    $("loginError").textContent=message;
    passcode.removeAttribute("aria-invalid");
    if(field){
      field.setAttribute("aria-invalid","true");
      field.focus();
      field.select();
    }
  }
  function loginBusy(busy){
    passcode.readOnly=remember.disabled=rememberMinutes.disabled=$("loginSubmit").disabled=busy;
    $("loginSubmit").textContent=localOnly?"已绑定，刷新页面":
      guest?(busy?"登录中…":"进入工作台"):(busy?"等待 GitHub 授权…":"使用 GitHub 登录");
  }
  const mode=$("modeEntry");
  mode.oncancel=e=>e.preventDefault();
  $("advancedEntry").onclick=()=>{mode.close();login("",true);};
  $("backToModes").onclick=()=>{$("login").close();login();};
  function login(message="",advanced=false){
    window.screenMirror?.stop();
    collaboration.reset();
    sessionStorage.removeItem(tabKey());
    code="";
    cancelInput();
    document.body.classList.add("locked");
    $("toast").hidden=true;
    if(localManager&&!message&&!advanced){
      for(const d of document.querySelectorAll("dialog[open]"))if(d!==mode)d.close();
      if(!mode.open)mode.showModal();
      $("simpleEntry").focus();
      return;
    }
    if(mode.open)mode.close();
    $("backToModes").hidden=!localManager;
    loginForm.reset();
    $("rememberLabel").hidden=guest||localOnly;
    remember.onchange();
    if(!guest){
      $("loginTitle").textContent="登录 BoardDuet";
      $("loginHint").textContent=localOnly?"请先在接板电脑上打开本机工作台，完成首次 GitHub 绑定。":
        setupRequired?"首次登录会将这台工作台绑定到你的 GitHub 账号。新应用默认使用你的用户名作为作者。":
        "请使用这台工作台已绑定的 GitHub 账号。";
    }
    $("githubHelp").hidden=guest||localOnly;
    if(!guest&&!localOnly)checkNetwork();
    loginBusy(false);
    loginFeedback(message);
    if(!$("login").open){
      for(const dialog of document.querySelectorAll("dialog[open]"))dialog.close();
      $("login").showModal();
    }
    (guest?passcode:$("loginSubmit")).focus();
  }
  async function authenticate(params,signal){
    const headers={"Content-Type":"application/json","X-RK-UI":"1"};
    if((params.resume||params.logout)&&code)headers.Authorization="Bearer "+code;
    const response=await fetch("/unlock",{method:"POST",headers,signal,body:JSON.stringify({v:1,...params})});
    const result=await response.json();
    if(!result.ok)throw Object.assign(new Error(result.error||"登录失败"),{code:result.code});
    if(params.remember&&typeof result.result==="string"){
      // The selector is origin-local. Only the browser holds the HttpOnly verifier.
      device=response.headers.get("X-RK-Device")||"";
      if(device){
        try{localStorage.setItem(deviceKey,device);}catch{device="";}
      }
    }
    return result.result;
  }
  async function checkNetwork(){
    const retry=$("networkRetry"), advice=$("networkAdvice");
    if(retry.disabled)return;
    const started=performance.now();
    retry.disabled=true;advice.hidden=true;
    const targets={github:$("githubLatency"),docker:$("dockerLatency")};
    for(const node of Object.values(targets)){
      delete node.dataset.speed;
      node.textContent="检测中…";
    }
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),5500);
    try{
      const results=await authenticate({github:"network"},controller.signal);
      for(const [key,node] of Object.entries(targets)){
        if(!showLatency(node,results[key])){
          advice.textContent="请检查工作台电脑的网络或代理设置。仍可尝试登录。";
          advice.hidden=false;
        }
      }
    }catch{
      for(const node of Object.values(targets)){
        node.dataset.speed="error";
        node.textContent=controller.signal.aborted?"检测超时":"未能检测";
      }
      advice.textContent="请检查工作台连接，仍可尝试登录。";advice.hidden=false;
    }finally{
      clearTimeout(timer);
      // Do not offer an immediate retry that would only replay the cached measurement.
      setTimeout(()=>{retry.disabled=false;},Math.max(0,2000-(performance.now()-started)));
    }
  }
  $("networkRetry").onclick=checkNetwork;
  function expired(message){
    if(stopped||$("login").open)return;
    if(device){
      // Rebuild the tab with a fresh session; never replay a hardware command.
      sessionStorage.removeItem(tabKey());
      stopped=true;
      location.reload();
      return;
    }
    login(message);
  }
  window.addEventListener("storage",event=>{
    if(device&&event.key===deviceKey&&event.oldValue===device&&!event.newValue){
      device="";
      login("已在其他标签页退出登录。");
    }
  });
  $("login").oncancel=e=>e.preventDefault();
  loginForm.oninput=()=>loginFeedback();
  loginForm.onsubmit=async e=>{
    e.preventDefault();
    if($("loginSubmit").disabled)return;
    if(localOnly)return location.reload();
    if(!guest)return beginGithub(rememberChoice());
    code=passcode.value.trim();
    if(!code)return loginFeedback("请输入访问码",passcode);
    loginFeedback();
    loginBusy(true);
    try{
      await api("doctor");
      sessionStorage.setItem(tabKey(),code);
    }catch(err){
      code="";
      loginBusy(false);
      if(err.code==="UNAUTHORIZED")passcode.value="";
      return loginFeedback(err.code?err.message:"无法连接工作台，请检查网络后重试",passcode);
    }
    await signedIn();
  };
  async function signedIn(){
    const notSaved=!guest&&remember.checked&&!device;
    loginForm.reset();
    setupRequired=false;
    // A running terminal and its timers belong to the old session.
    if(workspaceStarted)return location.reload();
    $("login").close();
    await startWorkspace().catch(startupError);
    if(notSaved)notify("已登录，但未能记住此设备。请检查浏览器存储设置和工作台目录权限。");
  }

  const flow=$("githubFlow"), status=$("githubStatus"), githubCode=$("githubCode");
  let attempt=0, pollTimer=0, localManager=false;
  function beginGithub(choice){
    const id=++attempt;
    loginFeedback();loginBusy(true);
    $("githubSteps").hidden=$("githubRetry").hidden=true;
    $("githubRetry").onclick=()=>beginGithub(choice);
    if(!flow.open)flow.showModal();
    status.textContent="正在获取登录码…";
    let retrying=false;
    async function step(challenge){
      try{
        const reply=await authenticate(challenge?
          {github:"poll",challenge,...choice}:
          {github:"start"});
        if(!flow.open||id!==attempt)return;
        if(typeof reply==="string"){
          code=reply;
          sessionStorage.setItem(tabKey(),code);
          flow.close();
          await signedIn();
          return;
        }
        if(!challenge){
          githubCode.textContent=reply.user_code;
          $("githubSteps").hidden=false;
          status.textContent="等待 GitHub 授权…";
        }
        if(reply.retry)status.textContent="暂时无法连接 GitHub，正在自动重试，请保留此页。";
        else if(retrying)status.textContent="等待 GitHub 授权…";
        retrying=!!reply.retry;
        pollTimer=setTimeout(()=>step(challenge||reply.challenge),reply.wait*1000);
      }catch(err){
        if(!flow.open||id!==attempt)return;
        status.textContent=err.code?err.message:"无法连接工作台，请重试。";
        $("githubSteps").hidden=true;
        $("githubRetry").hidden=false;
      }
    }
    step();
  }
  async function copyLoginCode(){
    const id=attempt;
    try{
      await navigator.clipboard.writeText(githubCode.textContent);
      if(id===attempt)status.textContent="登录码已复制，请在 GitHub 页面粘贴。";
    }catch{
      if(id===attempt)status.textContent="未能复制，请手动选择上面的登录码。";
    }
  }
  $("githubCopy").onclick=copyLoginCode;
  $("githubAuthorize").onclick=copyLoginCode;
  flow.onclose=()=>{
    if(flow.open)return;
    ++attempt;
    clearTimeout(pollTimer);
    githubCode.textContent="";
    loginBusy(false);
  };
  $("logout").onclick=async()=>{
    $("logout").disabled=true;
    stopped=true;
    try{
      await disconnectAdb();
      if(!guest){
        device=storedDevice()||device;
        await authenticate({logout:true,device});
      }
    }finally{
      forgetDevice();
      sessionStorage.removeItem(tabKey());
      sessionStorage.removeItem("rk-station");
      sessionStorage.removeItem("bd-open-programs");
      sessionStorage.removeItem("bd-operator");
      sessionStorage.removeItem("bd-app-workspace");
      sessionStorage.removeItem("bd-checked-route");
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
  async function boot(){
    const role=await (await fetch("/role")).json();
    guest=role.remote;instanceId=role.instance;
    localManager=role.private&&role.local;
    $("basicSwitch").hidden=!localManager;
    if(guest)$("loginIntro").after(passcode);
    localOnly=!guest&&role.setup&&role.local===false;
    $("appVersion").textContent="v"+role.version;
    setupRequired=role.private&&role.setup===true;
    code=sessionStorage.getItem(tabKey())||"";
    if(!guest){
      device=storedDevice();
      if(setupRequired){forgetDevice();return login("",location.hash==="#advanced");}
      if(device){
        try{
          code=await authenticate({resume:true,device});
          sessionStorage.setItem(tabKey(),code);
        }catch(err){
          if(err.code!=="UNAUTHORIZED")throw err;
          forgetDevice();
          return login("免登录已过期或已撤销，请重新登录。");
        }
      }
    }
    if(!code)return login("",location.hash==="#advanced");
    await startWorkspace();
  }
  async function startWorkspace(){
    workspaceStarted=true;
    if(!guest){
      $("logout").hidden=false;
      $("logout").title="退出登录";
      station=sessionStorage.getItem("rk-station")||"";
      shared=station.startsWith("shared-");
      await refreshStations();
    }
    if(!lost&&!$("login").open)await init();
    if($("login").open)return;
    // Resolve first-use setup before revealing or focusing the workbench.
    if(localManager&&!station)await developmentGuide.init();
    if(stopped||$("login").open)return;
    document.body.classList.remove("locked");
    if(localManager&&!station)renderState();
    if(document.activeElement===document.body)focusTerminal();
    if(!guest&&!station){
      if(sessionStorage.getItem("bd-open-programs")){
        sessionStorage.removeItem("bd-open-programs");
        programAccess.open();
      }
      $("updates").hidden=false;
      $("updateChannel").value=localStorage.getItem("boardduet-channel")==="preview"?"preview":"stable";
      $("autoUpdate").checked=localStorage.getItem("boardduet-check-updates")==="1";
      checkDaily();
      setInterval(checkDaily,3600000);
    }
  }
  boot().catch(startupError);
  return {expired};
})();

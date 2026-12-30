"use strict";

// This script loads last, after the workstation and its panels are registered.
const webSession=(()=>{
  const deviceKey="boardduet-device", remember=$("rememberDevice");
  const rememberMinutes=$("rememberMinutes");
  remember.onchange=()=>{$("rememberTerm").hidden=guest||!remember.checked;};
  let setupRequired=false, workspaceStarted=false, device="";
  const tabKey=()=>guest?"rk-guest":"rk-local";
  function storedDevice(){
    try{return localStorage.getItem(deviceKey)||"";}catch{return "";}
  }
  function forgetDevice(){
    if(device&&storedDevice()===device)localStorage.removeItem(deviceKey);
    device="";
  }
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
    passcode.readOnly=confirmation.readOnly=remember.disabled=rememberMinutes.disabled=$("loginSubmit").disabled=busy;
    $("loginSubmit").textContent=busy?(setupRequired?"设置中…":"登录中…"):
      (guest?"进入工作台":setupRequired?"确认":"登录");
  }
  function login(message=""){
    window.screenMirror?.stop();
    collaboration.reset();
    sessionStorage.removeItem(tabKey());
    code="";
    cancelInput();
    document.body.classList.add("locked");
    $("toast").hidden=true;
    loginForm.reset();
    $("rememberLabel").hidden=guest;
    remember.onchange();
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
  async function authenticate(params){
    const headers={"Content-Type":"application/json","X-RK-UI":"1"};
    if((params.resume||params.logout)&&code)headers.Authorization="Bearer "+code;
    const response=await fetch("/unlock",{method:"POST",headers,body:JSON.stringify({v:1,...params})});
    const result=await response.json();
    if(!result.ok)throw Object.assign(new Error(result.error||"登录失败"),{code:result.code});
    if(params.remember){
      // The selector is origin-local. Only the browser holds the HttpOnly verifier.
      device=response.headers.get("X-RK-Device")||"";
      if(device){
        try{localStorage.setItem(deviceKey,device);}catch{device="";}
      }
    }
    return result.result;
  }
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
      }else{
        code=await authenticate({password:passcode.value,setup:setupRequired,
          confirm:setupRequired?confirmation.value:undefined,remember:remember.checked,
          rememberMinutes:remember.checked?Number(rememberMinutes.value):undefined});
      }
      sessionStorage.setItem(tabKey(),code);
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
    const notSaved=!guest&&remember.checked&&!device;
    loginForm.reset();
    setupRequired=false;
    // A running terminal and its timers belong to the old session.
    if(workspaceStarted)return location.reload();
    $("login").close();
    await startWorkspace().catch(startupError);
    if(notSaved)notify("已登录，但未能记住此设备。请检查浏览器存储设置和工作台目录权限。");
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
    $("appVersion").textContent="v"+role.version;
    setupRequired=role.private&&role.setup===true;
    code=sessionStorage.getItem(tabKey())||"";
    if(!guest){
      device=storedDevice();
      if(setupRequired){forgetDevice();return login();}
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
    if(!code)return login();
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
    document.body.classList.remove("locked");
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

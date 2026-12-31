"use strict";

// File paths, backup data and private keys stay in the local service.
const developerIdentity=(()=>{
  const dialog=$("identityDialog"), body=dialog.querySelector(".body"), message=$("identityMessage");
  let generation=0, account=null, device=null, restore=null, busy=false, binding="";
  let applicant=null;
  const currentCompiler=()=>{
    const project=window.developmentGuide?.current();
    return project?.mode==="remote"?{id:project.id,connection:project.connection}:null;
  };
  function application(data,compiler=null){
    applicant=data?{...data,compiler}:null;
    $("identityApplication").hidden=!data;
    $("identityDraft").hidden=true;
    $("identitySubmit").removeAttribute("href");
    $("identityPublicKey").textContent="";
    $("identityGenerate").hidden=false;
    $("identityApplicant").textContent=data&&compiler?data.fingerprint:"";
    $("identityApplicant").hidden=!compiler;
    $("identityDisclosure").textContent=data?(compiler?"Linux 编译账户":"本机开发签名")+" · @"+data.login+" · ID "+data.github_id:"";
  }
  $("identityCompilerProof").onclick=()=>task("正在核对 Linux 开发签名…",async live=>{
    const compiler=currentCompiler();
    if(!compiler)return;
    const data=await api("ui.identity",{op:"compilerInfo",...compiler});
    if(!live()||JSON.stringify(compiler)!==JSON.stringify(currentCompiler()))return;
    $("identityLocal").hidden=$("identityKeyboard").hidden=true;
    $("identityManageLocal").hidden=state.system==="darwin";
    account=null;application(data,compiler);feedback("");
    $("identityApplication").scrollIntoView({block:"nearest"});
  });
  $("identityGenerate").onclick=()=>task("正在生成公钥持有证明…",async live=>{
    const selected=applicant;
    if(!selected)return;
    const {compiler,fingerprint}=selected;
    const data=await api("ui.identity",{op:compiler?"compilerApply":"application",...compiler,fingerprint,confirm:true});
    if(!live()||selected!==applicant)return;
    if(data.login!==selected.login||data.github_id!==selected.github_id||data.fingerprint!==fingerprint||
       compiler&&JSON.stringify(compiler)!==JSON.stringify(currentCompiler())){
      application(null);throw new Error("账号或开发环境已变化，请重新核对签名。");
    }
    const params=new URLSearchParams({title:"开发者认证申请 · @"+data.login,
      body:"EScreen 开发者认证申请\n\n~~~json\n"+JSON.stringify(data,null,2)+"\n~~~"});
    $("identityPublicKey").textContent=data.public_key;
    $("identitySubmit").href="https://github.com/PhageStudioEscreen/escreen/issues/new?"+params;
    $("identityDraft").hidden=false;$("identityGenerate").hidden=true;feedback("");
    $("identityDraft").scrollIntoView({block:"nearest"});
  });
  $("identityCopy").onclick=async()=>{
    const value=$("identityPublicKey").textContent;
    if(!value)return;
    try{
      await navigator.clipboard.writeText("-----BEGIN PUBLIC KEY-----\n"+value+"\n-----END PUBLIC KEY-----\n");
      feedback("已复制 PEM 格式的公钥，不包含私钥。");
    }catch{feedback("复制失败，请手动选择上方公钥。",true);}
  };
  const remote=()=>{
    const project=window.developmentGuide?.current();
    return project?project.mode==="remote":!!compilerPanel.setup?.().view?.connected;
  };
  const allowed=()=>!guest&&!station&&!stopped&&!changing&&!lost&&state.identity&&state.github_login;
  const apiCall=(op,params={})=>api("ui.identity",{op,fingerprint:account?.fingerprint||"",...params});
  function feedback(text,failed=false){
    message.classList.toggle("error",failed);
    message.textContent=text;
  }
  function clearTrust(){
    device=null;
    $("identityTrust").hidden=true;
    $("identityCheck").disabled=!cfg.adb;
    $("identityTrustState").textContent=cfg.adb?"连接键盘后检查当前设备。检查不会添加信任。":
      "请先在设备设置中绑定键盘的 ADB。无需绑定下载设备。";
    binding=JSON.stringify([state.board,cfg.adb]);
  }
  function refresh(){
    $("contributionIdentity").hidden=$("identitySettings").hidden=$("identityOpen").hidden=!allowed();
    if(!dialog.open)return;
    if(!allowed()||account&&account.login!==state.github_login)return dialog.close();
    $("identityCompilerProof").hidden=!currentCompiler();
    if(applicant?.compiler&&JSON.stringify(applicant.compiler)!==JSON.stringify(currentCompiler()))application(null);
    const digest=$("identityRemoteDigest"), summary=compilerPanel.signerSummary?.();
    digest.hidden=!summary;
    digest.textContent=summary?summary.user+" · "+(summary.trusted?"上次核对已信任":"需要核对")+
      (summary.associated?" · 已关联 @"+state.github_login:"")+"\n"+summary.fingerprint:"";
    if(binding!==JSON.stringify([state.board,cfg.adb]))clearTrust();
  }
  async function task(text,work){
    if(busy)return;
    const id=generation;
    busy=body.inert=true;feedback(text);
    const live=()=>id===generation&&dialog.open&&allowed();
    try{await work(live);}
    catch(err){if(live()){clearTrust();feedback(err.message,true);}}
    finally{if(id===generation){busy=body.inert=false;}}
  }
  function show(data){
    account=data;restore=null;
    application(data.linked?data:null);
    const digest=data.fingerprint||data.previous;
    $("identityOwner").textContent="GitHub · @"+data.login+" · ID "+data.github_id;
    $("identityLocal").hidden=false;
    $("identityReview").hidden=true;
    $("identityState").textContent=(data.native?"本机 Linux 签名":"本机 Docker 签名")+" · "+
      (data.linked?"已关联当前账号":data.fingerprint?"已有签名，尚未关联":data.previous?"原私钥缺失，请恢复备份":"尚未创建");
    $("identityDigest").hidden=!digest;
    $("identityDigest").querySelector("code").textContent=digest;
    $("identityCreate").hidden=data.linked||!!data.previous;
    $("identityCreate").textContent=data.fingerprint?"关联已有签名":"创建开发签名";
    $("identityBackup").hidden=!data.linked;
    $("identityRestore").hidden=!!data.fingerprint&&!data.linked;
    $("identityKeyboard").hidden=!data.linked;
    clearTrust();feedback("");
  }
  function open(event){
    if(!allowed())return;
    generation++;account=device=restore=null;busy=body.inert=false;
    application(null);
    $("identityLocal").hidden=$("identityKeyboard").hidden=true;
    $("identityOwner").textContent="GitHub · @"+state.github_login;
    $("identityRemote").hidden=event.currentTarget===$("identitySetup")||!(remote()||state.system==="darwin");
    $("identityManageLocal").hidden=state.system==="darwin";
    dialog.showModal();refresh();
    if(state.system==="darwin")return feedback("请在 Linux 开发账户中管理和备份签名。");
    if($("identityRemote").hidden)loadLocal();
  }
  function loadLocal(){
    task("正在核对本机签名…",async live=>{
      const data=await apiCall("status");
      if(live()){show(data);$("identityManageLocal").hidden=true;}
    });
  }
  $("identityManageLocal").onclick=loadLocal;
  $("prIdentity").onclick=$("contributionIdentity").onclick=open;
  $("identitySetup").onclick=$("identityOpen").onclick=$("identitySettings").onclick=open;
  $("identityCompiler").onclick=()=>{
    dialog.close();$("setup").close();compilerPanel.reviewSigner?.();
  };
  $("identityCreate").onclick=()=>{
    const existing=!!account.fingerprint;
    if(!confirm((existing?"确认此公钥指纹属于你，并将现有签名关联到":"创建新的开发签名并关联到")+
      " GitHub @"+account.login+"？私钥只保存在本机，不会自动添加键盘信任。"))return;
    task("正在保存开发者身份…",async live=>{
      const result=await apiCall(existing?"link":"create",{confirm:true});
      if(live()){show(result);feedback("已关联开发签名。请备份私钥，再核对键盘信任。");}
    });
  };
  $("identityBackup").onclick=()=>{
    if(!confirm("备份包含未加密的私钥。请保存到只有你能访问的安全位置，不要放入工程或共享目录。继续？"))return;
    task("请在本机弹出的窗口选择保存位置…",async live=>{
      const result=await apiCall("backup",{confirm:true});
      if(live())feedback(result.saved?"已保存私钥备份，请妥善保管。":"已取消备份。");
    });
  };
  $("identityRestore").onclick=()=>task("请在本机选择 .bdidentity 备份文件…",async live=>{
    show(account);feedback("请在本机选择 .bdidentity 备份文件…");
    const result=await apiCall("preview",{confirm:true});
    if(!live())return;
    if(result.cancelled)return feedback("已取消恢复。");
    restore=result;
    application(null);
    $("identityKeyboard").hidden=true;
    $("identityReview").hidden=false;
    $("identityReview").querySelector("code").textContent=result.digest;
    $("identityReview").scrollIntoView({block:"nearest"});
    feedback(result.digest===account.fingerprint?"备份与当前签名相同。":"只核对了备份，还没有更改本机密钥。");
  });
  $("identityCancel").onclick=()=>show(account);
  $("identityApply").onclick=()=>task("正在恢复并核对签名…",async live=>{
    const data=await apiCall("restore",{confirm:true,review:restore.review});
    if(live()){show(data);feedback("已恢复签名。请重新核对键盘信任。");}
  });
  function check(trust){
    const adb=cfg.adb;
    if(!adb||!account?.linked)return;
    if(trust&&(!device?.review||!confirm("确认让键盘 "+adb+" 信任以下开发公钥？\n"+account.fingerprint+
        "\n允许安装新应用和更新同一来源的应用。不授予覆盖其他来源或内置应用的权限。")))return;
    task("正在核对键盘…",async live=>{
      const reply=await apiCall(trust?"trust":"check",{adb,...(trust?{review:device.review,confirm:true}:{})});
      if(!live()||cfg.adb!==adb)return;
      device=reply;
      $("identityTrustState").textContent=adb+" · "+({
        trusted:"已信任此签名，可安装新应用和更新同一来源的应用。",
        missing:"尚未信任。请核对上方公钥指纹，并确认此键盘属于你。",
        limited:"仅限部分应用。确认后允许该签名安装新应用。",
        legacy:"当前签名仅限指定应用，无法自动扩大信任。",
        disabled:"此来源已在键盘上停用，未更改。"
      }[reply.state]||"未能确认，请重新检查。");
      $("identityTrust").hidden=!reply.review||!["missing","limited"].includes(reply.state);
      feedback(trust?"键盘已确认开发公钥。":"");
    });
  }
  $("identityCheck").onclick=()=>check(false);
  $("identityTrust").onclick=()=>check(true);
  dialog.onclose=()=>{generation++;account=device=restore=null;application(null);busy=body.inert=false;feedback("");};
  return {refresh};
})();

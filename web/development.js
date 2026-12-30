"use strict";

// A development selection never supplies device routing fields. Only a matching
// attached checkout may hand the workspace back to the hardware workflow.
window.developmentGuide=(()=>{
  const dialog=$("development"), steps=[...$("devSteps").children], next=$("devNext"), other=$("devOther");
  const local=() => mode==="local", windows=()=>state.system==="win32", mac=()=>state.system==="darwin";
  const name=m=>m==="remote"?"双机开发":m==="local"?"单机开发":"";
  const host=()=>directory?.program_link?.direct?directory.program_link:null;
  const call=(op,params={})=>api("ui.development",{op,...params});
  let part="",assets={},storedFolder=null,scope="app";
  const full=()=>scope==="full";
  let data={},active=null,mode="",step=1,epoch=0,connection="",pending=false,ready=false;
  let checked=null,password=false,opening=false,env=null,candidate=null,timer=0,progress=Promise.resolve();
  const profile=()=>data[data.active];
  const sameHost=p=>p?.mode==="local"||!!host()&&p?.host===directory.saved.host&&p.user===host().user&&
    p.uid===host().uid&&p.fingerprint===directory.saved.fingerprint&&p.port===(directory.saved.port||22);
  const valid=id=>dialog.open&&epoch===id&&!stopped&&!station&&!$("login").open;
  function error(err){
    $("devError").hidden=false;
    $("devError").textContent=err.message?.replace(/ · [A-Z_0-9]+$/,"")||"未能连接工作台，请检查后重试。";
    if(err.code)details(err.message);
    if(err.code==="EDITOR_MISSING"){
      $("devManual").hidden=false;$("devManual").open=true;
    }
  }
  function record(paused=false){
    const item={mode,scope,step,paused,resume:!paused&&step<5};
    if(winLocal()){
      item.part=step===4&&!full()?"verify":part;
      if(step===3&&storedFolder?.folder)Object.assign(item,{folder:storedFolder.folder,create:storedFolder.create});
    }
    if(step===3&&mode==="remote"&&!$("devSSH").hidden){
      Object.assign(item,{address:$("devAddress").value.trim(),user:$("devUser").value.trim(),port:$("devPort").value});
    }
    if((step===4||winLocal()&&step===3)&&!$("devProject").hidden){
      Object.assign(item,{folder:$("devFolder").value,create:$("devCreate").checked,connection});
    }
    data.progress=item;label();
    progress=progress.then(()=>call("progress",item)).catch(err=>{if(dialog.open)error(err);else notify(err.message);});
    return progress;
  }
  function label(){
    const p=profile(), draft=data.progress;
    const detail=draft?.mode&&draft.step<5?"继续设置 · "+name(draft.mode):
      data.scope==="full"?"完整 SDK":p?name(p.mode)+" · "+(p.host||"本机")+(active?"":" · 重新检查"):"";
    $("devSettings").textContent="开发环境"+(detail?" · "+detail:"");
    $("devSettings").title=$("devSettings").textContent;
  }
  function route(selected){
    if(!ready||!profile())return undefined;
    if(!active||!sameHost(active)||active.mode==="remote"&&active.connection!==host()?.connection)return null;
    if(selected?.runner&&selected.connection===active.connection&&(selected.runner.development===active.id||
        active.entry&&selected.runner.entry===active.entry))return undefined;
    return {development:active.id,connection:active.connection,key:"development:"+active.id+":"+active.connection,
      name:active.checkout.root};
  }
  function activate(p,tag){
    data[p.mode]=p;data.active=p.mode;
    active={...p,connection:tag};
    label();appWorkspace.sync();
  }
  async function restore(){
    const p=profile();
    if(!p||!sameHost(p)||opening)return;
    const tag=p.mode==="remote"?host().connection:"";
    opening=true;
    try{
      const result=await call("select",{mode:p.mode,id:p.id,connection:tag,restore:true,resume:true,folder:p.checkout.volume||p.checkout.root});
      if(profile()?.id===p.id&&sameHost(p)&&(!tag||tag===host()?.connection))activate(result.profile,tag);
    }catch(err){notify(err.message);}
    finally{opening=false;}
  }
  let lastTag="",resumeDraft=false;
  function changed(){
    if(!ready||station)return;
    const tag=host()?.connection||"";
    if(lastTag===tag)return;
    lastTag=tag;
    if(profile()?.mode==="remote"){
      active=null;label();appWorkspace.sync();
      if(tag)restore();
    }
    if(dialog.open&&mode==="remote"&&connection&&connection!==tag){
      connection="";ssh();error(new Error("开发机连接已变化，请重新连接后继续。"));
    }
  }
  function page(n,title,hint,section){
    ++epoch;step=n;pending=false;clearTimeout(timer);timer=0;
    steps[1].textContent=winLocal()?"检查虚拟化":"检查工具";
    const preparing=winLocal()&&n===3;
    steps[2].textContent=winLocal()?"准备开发环境":"准备环境";
    dialog.dataset.full=String(full());
    $("devChoices").hidden=section!=="devModes";
    $("devSdkUpdate").hidden=true;
    $("devProject").append($("devDestination"),$("devSdkFacts"));
    $("devSdkFacts").hidden=true;
    $("devFullReady").hidden=true;
    $("devToolUpdates").hidden=n!==1;
    steps[3].textContent=full()?"完整 SDK":winLocal()?"验证工程":"准备工程";
    devPreparation.progress(preparing?part:"",full());
    $("devShareHint").hidden=n!==5;
    $("identitySetup").hidden=!local()||section!=="devResult"||n<4;
    $("devFolderRow").hidden=winLocal();
    $("devVolumeRow").hidden=true;
    $("devStorage").hidden=true;
    $("devHelp").hidden=true;
    $("devBadge").textContent=name(mode);
    $("devSwitch").hidden=n===1;
    $("devAdvanced").hidden=n===5;
    $("devFirmware").hidden=!windows()||mode==="remote";
    $("devAdvanced").open=false;
    $("devHeading").textContent=title;$("devHint").textContent=hint;
    for(const id of ["devModes","devAssets","devTools","devSSH","devHost","devProject","devResult"])$(id).hidden=id!==section;
    steps.forEach((li,i)=>li.setAttribute("aria-current",i+1===n?"step":"false"));
    $("devBack").hidden=n===1;
    $("devSwitch").disabled=$("devBack").disabled=false;
    $("devSSH").inert=$("devProject").inert=false;
    $("devStatus").textContent="";$("devError").hidden=$("devDetails").hidden=true;
    next.hidden=other.hidden=true;next.disabled=other.disabled=false;
    dialog.querySelector(".body").scrollTop=0;
    if(section&&section!=="devProject")record();
    if(section==="devProject"&&data.sources){
      const links=data.sources;
      details(["EScreen · "+links.branch+" · "+links.repository,
        ...Object.entries(links.submodules).map(([name,url])=>name+" · "+url)].join("\n"));
    }
  }
  function button(node,title,fn){
    node.hidden=false;node.textContent=title;node.disabled=!fn;node.onclick=fn;
  }
  const primary=(title,fn)=>button(next,title,fn);
  const secondary=(title,fn)=>button(other,title,fn);
  const external=url=>()=>window.open(url,"_blank","noopener,noreferrer");
  function details(text){
    $("devDetails").hidden=false;$("devDetails").open=false;$("devDetails").querySelector("pre").textContent=text;
  }
  async function run(message,fn){
    if(pending)return;
    pending=true;const id=epoch;
    $("devStatus").textContent=message;$("devError").hidden=true;
    next.disabled=other.disabled=true;
    $("devSSH").inert=$("devProject").inert=true;
    if(!$("devSdkFacts").hidden||!$("devSdkUpdate").hidden)$("devSwitch").disabled=$("devBack").disabled=true;
    try{await fn(()=>valid(id));}
    catch(err){if(valid(id))error(err);}
    finally{
      if(valid(id)&&!timer){
        pending=false;next.disabled=!next.onclick;other.disabled=false;
        $("devSSH").inert=$("devProject").inert=false;
        $("devSwitch").disabled=$("devBack").disabled=false;
        $("devStatus").textContent="";
      }
    }
  }
  function choose(){
    mode="";connection="";$("devPassword").value="";
    const pc=windows()?"Windows":mac()?"Mac":"Linux";
    $("devLocal").hidden=mac();
    page(1,"你想开发什么？",full()?"完整 SDK 用于开发系统、驱动和应用，首次准备需要下载较多源码。":
      "如果只想制作键盘应用，选择仅应用开发即可。键盘始终连接这台 "+pc+" 电脑。","devModes");
    $("devAppsOnly").setAttribute("aria-pressed",String(!full()));
    $("devFull").setAttribute("aria-pressed",String(full()));
    const saved=full()?data.full?.[data.fullMode]||data.full?.local||data.full?.remote:profile();
    const manage=$("devSdkManage");
    manage.hidden=!saved;
    if(saved){
      manage.textContent=(full()?"完整 SDK · "+saved.current.version:"应用 SDK")+" · 打开或检查更新 ›";
      manage.onclick=()=>{
        mode=saved.mode;
        if(!local()&&(!host()||!sameHost(saved)))return firstCheck(mode);
        connection=local()?"":host().connection;
        if(full())return sdkPage(saved.parent,true);
        if(winLocal())return assetPage("sdk",null,true);
        nativeSdk(saved,true);
      };
    }
    $("devLocalText").textContent=windows()?"只需要这台 Windows 电脑，工程保存在本机 Docker 数据盘中，下载前可以更换存储位置。":"只需要这台 "+pc+" 电脑，工程保存在本机，不需要另外准备 Linux 电脑或虚拟机。";
    $("devRemoteText").textContent="需要另一台 Linux 电脑，或者已经开启 SSH 的 Linux 虚拟机。工程保存在 Linux 上，"+pc+" 负责编辑和连接键盘。";
    if(full()){
      $("devLocalText").textContent=windows()?"在本机 Docker 数据盘建立 Ubuntu 工作区，保留源码和增量编译结果。":
        "在本机 Linux 目录准备完整系统源码、应用工程和编译缓存。";
      $("devRemoteText").textContent="在另一台 x86-64 Linux 电脑或虚拟机上准备完整 SDK，本机负责编辑和连接键盘。";
    }
    $("devLocal").dataset.current=saved?.mode==="local";$("devRemote").dataset.current=saved?.mode==="remote";
  }
  const winLocal=()=>local()&&windows();
  const facts=devChecks.render;
  function nextStep(allowed,go){
    primary("下一步",allowed?go:null);
    next.disabled=!allowed;
  }
  function firstCheck(m){
    mode=m;connection="";
    if(winLocal())virtualization();else tools();
  }
  function virtualization(){
    page(2,"检查虚拟化","先检查这台电脑是否需要调整系统设置。","devHost");
    $("devKey").hidden=$("devKeyHint").hidden=true;
    $("devHostList").replaceChildren();
    secondary("重新检测",virtualization);nextStep(false);
    run("正在检查 Windows 和虚拟化…",async live=>{
      const result=await call("environment",{mode,connection:""});
      if(!live())return;
      env=result;
      const ok=developmentWindows.virtualization(result,{call,run,details});
      nextStep(ok,()=>tools());
    });
  }
  function tools(manual=""){
    const win=winLocal();part="tools";
    page(win?3:2,win?"准备开发环境 · 必备工具":"检查开发工具","点击对应项目安装或查看说明，完成后重新检测。","devTools");
    $("devToolList").replaceChildren();
    $("devManual").hidden=!manual;
    $("devOverview").textContent=win?"用 VS Code 的 Dev Containers 扩展打开开发环境中的工程。环境自带 Git，Windows 不用另装 Git 或 SSH。":
      local()?"接下来会检查本机 Linux 工具。选择工程后优先复用已有 SDK。":
      "接下来使用 SSH 连接 Linux 开发机，在 Linux 上选择或创建工程。本机无需安装 Docker。";
    const refresh=()=>tools();
    secondary("重新检测",refresh);nextStep(false);
    run("正在检查这台电脑上的工具…",async live=>{
      const result=await call("tools",{mode,editor:manual});
      if(!live())return;
      const found=!!result.editor;
      const rows=[["VS Code",found?"已安装":"未找到",found,found?"查看位置":"下载 VS Code",
        found?()=>devChecks.help("VS Code 安装位置",[result.editor]):external("https://code.visualstudio.com/download")]];
      let ok=found;
      if(!local()){
        const sshHelp=external(windows()?
          "https://learn.microsoft.com/zh-cn/windows-server/administration/openssh/openssh_install_firstuse":
          "https://code.visualstudio.com/docs/remote/ssh");
        rows.push(["SSH 客户端",result.ssh?"已安装":"未找到",result.ssh,result.ssh?"查看说明":"设置 SSH 客户端",sshHelp],
          ["Remote - SSH",result.extension?"已安装":"未找到",result.extension, result.extension?"扩展主页":"安装扩展",
            external("https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-ssh")]);
        ok=ok&&result.ssh&&result.extension;
      }else if(win){
        const docker=developmentWindows.docker(result.docker,{external,call,run,refresh});
        assets=result.assets||{};
        const extension=!!result.containers;
        rows.push(["Dev Containers",extension?"已安装":"用于打开容器中的工程",extension,
          extension?"扩展主页":"安装扩展",external("https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers")],...docker.rows);
        ok=ok&&extension&&docker.ready;
        env=result.docker;
      }
      facts("devToolList",rows);
      $("devManual").hidden=found;
      $("devHint").textContent=ok?"工具已满足要求。点击「下一步」继续。":"点击未满足的项目进行设置。回到这里会自动复检，不会自动安装。";
      nextStep(ok,()=>win?assetPage("image",assets):environment());
      if(!found||!local()&&!result.extension){
        call("editorNetwork",{extension:found}).then(status=>{
          if(!live()||status==="ok")return;
          $("devStatus").textContent="未能确认这台电脑可访问"+(found?"扩展商店":"VS Code 下载页")+"。请检查网络或代理设置，仍可尝试打开。";
          details("HTTPS · "+status);
        }).catch(()=>{});
      }
    });
  }
  function assetPage(stage,info,force=false){
    part=stage;
    page(3,stage==="image"?"准备开发镜像":"准备应用 SDK","正在核对开发环境…","devAssets");
    $("devAssetList").replaceChildren();
    const refresh=result=>{
      if(result&&stage==="sdk"&&result.sdk)data.checked_id=null;
      assetPage(stage,result,!result);
    };
    const show=result=>{
      assets=result;
      $("devStorage").hidden=stage!=="image";
      if(stage==="image")developmentWindows.storage(env,{call,run});
      devPreparation.asset(stage,result,{call,run,primary,secondary,nextStep,refresh,
        advance:()=>full()?sdkPage():stage==="image"?assetPage("sdk",assets):project(false,storedFolder)});
    };
    const needsQuery=a=>!a.job&&(force||(!a[stage]&&
      (stage==="image"?a.imageSource==="missing":!a.catalogId&&a.sdkSource==="manifest")));
    if(info&&!needsQuery(info))return show(info);
    $("devBuildInstead").hidden=true;
    secondary("重新查询",()=>refresh());nextStep(false);
    run("正在核对本机缓存…",async live=>{
      if(!info){
        const result=await call("tools",{mode});
        if(!live())return;
        if(!result.editor||!result.containers||!result.assets)return tools();
        env=result.docker;info=result.assets;
      }
      if(needsQuery(info)){
        $("devStatus").textContent="正在查询官方开发资源…";
        $("devHint").textContent="只查询可用版本，不会安装软件或覆盖已有工程。";
        const result=await call("catalog",{refresh:force});
        if(!live())return;
        data.sources=result.sources;
        info=result.assets;
      }
      show(info);
    });
  }
  $("devEditor").onchange=e=>tools(e.target.value.trim());
  $("devEditor").oninput=e=>{if(!e.isTrusted)tools(e.target.value.trim());};
  function ssh(draft=null){
    if(draft){
      $("devAddress").value=draft.address||"";
      $("devUser").value=draft.user||"";
      $("devPort").value=draft.port||22;
    }
    page(3,"连接 Linux 开发机","先检查服务器并核对身份。键盘仍接在这台电脑。","devSSH");
    $("devUTM").hidden=!mac();
    const saved=directory.saved;
    $("devSaved").hidden=!saved.direct;
    if(saved.direct){
      $("devSaved").textContent="使用已保存的主机 · "+saved.host;
      $("devSaved").onclick=()=>{
        const parts=saved.host.split("@");
        $("devAddress").value=parts.pop();$("devUser").value=parts[0]||"";
        $("devPort").value=saved.port||22;resetSSH();record();
        if($("devUser").value)probe();
      };
    }
    resetSSH();
    if(directory.busy){
      if(["connecting","retrying"].includes(directory.phase))waitConnection();
      else{
        $("devHint").textContent="已有工作台连接。请先在远程连接中核对当前主机，不会自动断开。";
        primary("管理连接",()=>$("remote").click());
      }
    }
  }
  function resetSSH(){
    checked=null;password=false;
    $("devPassword").value="";
    $("devPasswordRow").hidden=$("devFingerprint").hidden=true;
    primary("检查服务器",probe);
  }
  for(const id of ["devAddress","devUser","devPort"])$(id).oninput=()=>{if(!pending){resetSSH();record();}};
  function probe(){
    const user=$("devUser").value.trim(),address=$("devAddress").value.trim(),port=Number($("devPort").value);
    if(!user||!address||!Number.isInteger(port)||port<1||port>65535)return error(new Error("请填写 Linux 地址、用户名和有效端口。"));
    const params={host:user+"@"+address,port,direct:true,auto:true};
    run("正在检查服务器…",async live=>{
      const key=await api("station.probe",params);
      if(!live()||user!==$("devUser").value.trim()||address!==$("devAddress").value.trim()||port!==Number($("devPort").value))return;
      const known=directory.saved;
      const saved=known.host?.split("@").pop()===address&&(known.port||22)===port;
      if(saved&&known.fingerprint!==key.fingerprint)throw new Error("服务器指纹已改变。已停止连接，请向管理员核实身份。");
      checked={...params,key:key.key};
      $("devFingerprint").hidden=false;$("devFingerprint").textContent=key.fingerprint;
      $("devHint").textContent="请向管理员核对 SSH 主机指纹。确认后优先使用这台电脑已有的密钥。";
      primary(saved?"连接服务器":"信任并连接",connect);
      if(saved&&known.host===params.host){pending=false;return connect();}
    });
  }
  function connect(){
    if(!checked)return;
    const value=$("devPassword").value;$("devPassword").value="";
    run("正在登录…",async live=>{
      await api("station.connect",{...checked,password:value});
      if(live())waitConnection();
    });
  }
  function waitConnection(){
    const id=epoch;
    pending=true;next.disabled=true;$("devSSH").inert=true;
    $("devStatus").textContent="正在核对登录账户…";
    async function pollHost(){
      await refreshStations();
      if(!valid(id))return;
      if(host())return environment();
      if(directory.busy&&directory.phase!=="error"){timer=setTimeout(pollHost,650);return;}
      timer=0;pending=false;next.disabled=false;$("devSSH").inert=false;$("devStatus").textContent="";
      if(checked&&directory.message.includes("登录失败")){
        password=true;$("devPasswordRow").hidden=false;
        $("devHint").textContent="密钥登录未通过。可以输入本次密码，不会保存。若服务器禁用密码，请让管理员配置公钥。";
        primary("使用密码连接",connect);$("devPassword").focus();
      }else resetSSH();
      error(new Error(directory.message||"请检查服务器是否开启 SSH。"));
    }
    timer=setTimeout(pollHost,400);
  }
  function environment(){
    if(!local()&&!host())return ssh();
    connection=local()?"":host().connection;
    page(3,local()?"检查本机 Linux 环境":"检查 Linux 开发机",local()?"只检查当前环境，不修改系统设置。":directory.saved.host,"devHost");
    $("devHostList").replaceChildren();$("devKey").hidden=$("devKeyHint").hidden=true;
    secondary("重新检测",environment);nextStep(false);
    run("正在检查系统和可用空间…",async live=>{
      const result=await call("environment",{mode,connection});
      if(!live())return;
      env=result;
      const ok=devChecks.linux(result,full());
      if(!ok)error(new Error("请在开发电脑上补齐缺少的条件，再重新检测。"));
      nextStep(ok,()=>full()?sdkPage():project());
      if(!local()&&password){
        $("devKey").hidden=$("devKeyHint").hidden=false;
        $("devKeyHint").textContent="可选：为 BoardDuet 创建专用密钥，只追加公钥，另开连接验证。VS Code 会独立验证身份。";
        $("devKey").onclick=()=>run("正在设置免密连接…",async valid=>{
          const key=await call("key",{connection});
          if(valid()){
            password=false;$("devKey").hidden=true;
            $("devKeyHint").textContent="已通过独立免密连接验证 · "+key.fingerprint;
          }
        });
      }
    });
  }
  function destination(){
    const create=$("devCreate").checked,dir=$("devFolder").value;
    if(winLocal()){
      $("devVolumeRow").hidden=create;
      $("devDestination").textContent=create?
        "工程和版本历史保存在独立的 Docker 卷里，不创建 Windows 源码目录。删除或重建开发容器不会删除工程。请勿清理工程卷，重置 Docker 前请先备份。":
        dir?"只打开选中的工程，不重建或覆盖源码。":"请选择这台电脑 Docker 数据盘中的已有工程。";
      primary(create?"创建并准备工程":"信任并检查工程",create||dir?()=>select(false):null);
      record();
      return;
    }
    $("devDestination").textContent=create?"通过 Git HTTPS 克隆 EScreen 和子模块，保留版本历史。公开仓库无需登录。保存在 "+dir+(windows()&&local()?"\\":"/")+"escreen。不会覆盖已有目录。":
      "请选择包含 apps 和 tools 的工程根目录。仅信任来源可靠的工程，检查时会运行它的开发工具。";
    primary(create?"创建并准备工程":"信任并检查工程",()=>select(false));
    next.disabled=!dir;record();
  }
  $("devFolder").oninput=()=>full()?sdkPage($("devFolder").value):destination();
  $("devVolume").onchange=()=>{$("devFolder").value=$("devVolume").value;destination();};
  function volumes(selected=""){
    $("devFolder").value="";
    $("devVolume").replaceChildren();
    destination();
    run("正在查找已有工程…",async live=>{
      const {volumes}=await call("volumes");
      if(!live())return;
      const list=$("devVolume");
      list.add(new Option(volumes.length?"请选择工程":"未找到已有工程",""));
      for(const id of volumes)list.add(new Option("EScreen · "+id.slice(-8),id));
      if(volumes.includes(selected))list.value=selected;
      list.onchange();
      if(!volumes.length)$("devDestination").textContent="当前数据盘没有可用工程。可以选择自动创建，或先核对 Docker 数据盘位置。";
    });
  }
  $("devExisting").onchange=$("devCreate").onchange=()=>{
    if(winLocal()&&$("devExisting").checked)return volumes(data.local?.checkout.volume);
    $("devFolder").value=!winLocal()&&$("devCreate").checked?env.home:"";
    destination();
  };
  function resumeSdk(asset,id){
    const job=data.sdkTask;
    if(job?.asset!==asset||!sameHost(job.context?.endpoint)||job.context.endpoint.mode!==mode||
        (id&&job.context.profileId!==id))return null;
    data.sdkTask=null;
    return job;
  }
  function sdkPage(folder="",refresh=false){
    if(!local()&&!host())return ssh();
    connection=local()?"":host().connection;
    const saved=data.full?.[mode];
    const prior=saved&&sameHost(saved)?saved:null;
    folder=winLocal()?"":folder||prior?.parent||env?.home||"";
    part="full";
    page(4,"准备完整 SDK","正在检查当前环境和可用版本…","devProject");
    $("devFolder").dataset.connection=connection;
    $("devFolder").value=folder;
    $("devDestination").textContent="";
    record();
    const job=resumeSdk("full");
    sdkManager.review({scope,mode,connection,folder,refresh,job,profile:prior,call,run,primary,secondary,
      record:p=>{data.full={...data.full,[mode]:p};data.fullMode=mode;data.scope="full";data.onboarding="configured";},
      done:fullReady});
  }
  function fullReady(p){
    page(5,"开始完整 SDK 开发",p.root,"devResult");
    $("identitySetup").hidden=$("devShareHint").hidden=$("devResult").querySelector("a").hidden=true;
    $("devCopilot").hidden=false;
    $("devFullReady").hidden=false;
    $("devFullReady").textContent="在 VS Code 终端进入 sdk，首次运行 ./build.sh lunch 选择板型，再运行 ./build.sh。系统首次编译耗时较长，后续继续使用同一目录。";
    facts("devFacts",[["完整源码",p.current.version,true],["固件编译","在开发机按需执行",null],["烧录键盘","不会自动执行",null]]);
    secondary("进入工作台",enter);
    primary("打开 VS Code",()=>run("正在打开完整 SDK…",async live=>{
      await call("sdkOpen",{scope,mode,connection,id:p.id,confirm:true});
      if(live())enter();
    }));
  }
  function nativeSdk(p,refresh=false){
    page(4,"应用 SDK 管理","只管理工作台创建的工具链，不替换手动安装的 SDK。","devResult");
    $("devCopilot").hidden=$("identitySetup").hidden=$("devResult").querySelector("a").hidden=true;
    $("devFacts").replaceChildren();
    $("devResult").prepend($("devSdkFacts"),$("devDestination"));
    $("devDestination").textContent="";
    sdkManager.review({scope,mode,connection,profile:p,refresh,job:resumeSdk("nativeSdk",p.id),call,run,primary,secondary,
      record:()=>{data.checked_id=null;},done:()=>{candidate=p;verify(true,false,true);}});
  }
  function project(change=false,selection=null){
    part="source";
    page(winLocal()?3:4,"准备 EScreen 工程",winLocal()?"工程保存在 Docker 数据盘中，Windows 上无需另选文件夹。":local()?"保存在这台电脑。工程包含多个应用，不是新建单个应用。":
      "保存在 Linux · "+directory.saved.host+"，不会在本机再复制一份。","devProject");
    const draft=data.candidate;storedFolder=null;
    if(!change&&draft?.mode===mode&&sameHost(draft)&&(!profile()||profile().mode!==mode||resumeDraft)){
      candidate=draft;
      return verify(true,false,true);
    }
    const saved=data[mode];
    $("devFolder").dataset.connection=connection;
    if(winLocal()){
      $("devFolder").value="";
      if(!change&&saved?.checkout.volume&&(!selection||selection.folder===saved.checkout.volume)){
        $("devExisting").checked=true;
        $("devFolder").value=saved.checkout.volume;
        secondary("更换工程",()=>project(true));
        return select(true);
      }
      if(selection?.create===false){$("devExisting").checked=true;return volumes(selection.folder);}
      $("devCreate").checked=true;
      return destination();
    }
    if(selection&&Object.hasOwn(selection,"folder")&&(local()||sameHost(selection.endpoint)||
        !!connection&&selection.connection===connection)&&!draft){
      $("devFolder").value=selection.folder;
      $(selection.create?"devCreate":"devExisting").checked=true;
      destination();
      return;
    }
    $("devFolder").value=env.home;
    $("devCreate").checked=true;
    if(!change&&saved&&sameHost(saved)){
      $("devExisting").checked=true;$("devFolder").value=saved.checkout.root;destination();
      secondary("更换工程",()=>project(true));select(true);
    }else destination();
  }
  function select(restore){
    const create=$("devCreate").checked,folder=$("devFolder").value,tag=connection;
    run(create?"正在从 GitHub 获取 EScreen 工程…":"正在核对工程目录和权限…",async live=>{
      const result=await call("select",{mode,connection:tag,restore,trust:!restore,create,folder,stage:true,id:data[mode]?.id});
      if(!live())return;
      candidate=result.profile;
      if(candidate.id!==profile()?.id)data.candidate=candidate;
      verify(result.modules,create,false,result);
    });
  }
  function verify(modules,created=false,resume=false,info={}){
    const p=candidate,params={id:p.id,connection};
    page(winLocal()&&part==="source"?3:4,"检查工程",p.checkout.root,"devResult");
    $("devCopilot").hidden=true; $("devResult").querySelector("a").hidden=true;
    if(resume){
      primary("重新核对",()=>verify(true,false,true));
      secondary("更换工程",()=>project(true));
      return run("正在核对上次选择的工程…",async live=>{
        const result=await call("inspect",params);
        if(live())verify(result.modules,false,false,result);
      });
    }
    function sources(result,failed=false){
      const rows=[["工程目录","已核对",true,"更换工程",()=>project(true)]];
      if(info.revision)rows.push(["EScreen",info.revision.slice(0,10),true,"查看版本",
        ()=>devChecks.help("工程版本",[data.sources?.repository||"EScreen",info.revision])]);
      for(const [path,name] of [["lvgl","LVGL"],["modules/cherryrb","CherryRB"]]){
        const missing=result.missing?.includes(path)??!modules;
        rows.push([name,missing?(failed?"未完成":"等待获取"):"已找到",missing?(failed?false:null):true,
          missing?"补齐子模块":"查看来源",missing?()=>next.click():
            ()=>devChecks.help(name,[data.sources?.submodules[path]||path,"按主仓库记录的版本检出，不自动更新到最新分支。"])]);
      }
      facts("devFacts",rows);
    }
    sources(info);
    secondary("更换工程",()=>project(true));
    if(!modules){
      const init=()=>run("正在获取工程锁定的子模块，不会改动已有源码…",async live=>{
        try{
          const result=await call("modules",params);
          if(!live())return;
          if(!result.modules)throw new Error("已有子模块目录不完整。请检查原目录，未覆盖文件。");
          verify(true,false,false,{...info,...result});
        }catch(err){
          if(live()){
            const current=await call("inspect",params).catch(()=>info);
            if(live()){
              sources(current,true);
              next.textContent="重试未完成项";
            }
          }
          throw err;
        }
      });
      primary("补齐子模块",init);
      if(created)init();
      return;
    }
    const accept=check=>run("正在切换工程…",async live=>{
      await call("activate",params);
      if(!live())return;
      activate(p,connection);data.candidate=null;
      if(data.checked_id!==p.id)return trial(check);
      nextStep(true,()=>finish(check));
      facts("devFacts",[["工程与子模块","已核对",true],["开发工具链","检查通过",true],
        ["模拟与打包","此前已验证",true,"重新验证",()=>trial(check)]]);
    });
    if(winLocal()&&part==="source"){
      $("devHeading").textContent="工程文件已就绪，下一步验证开发环境";
      nextStep(true,()=>{part="verify";verify(true);});
      return;
    }
    primary("重新检查",()=>verify(true));
    run("正在通过 PGS CLI 检查编译环境…",async live=>{
      const check=await call("doctor",params);
      if(!live())return;
      pending=false;
      if(check.sdk)return accept(check);
      facts("devFacts",[["工程目录","已核对",true],["子模块","已找到",true],
        ["编译环境","未通过检查",false,"查看说明",()=>devChecks.help("检查 SDK",["请核对开发机上的同级 SDK、工具链和目录权限。"],"Docker Engine 安装说明",external("https://docs.docker.com/engine/install/ubuntu/"))]]);
      const docker={missing:"没有安装 Docker Engine。",context:"Docker 未指向这台开发机。",denied:"当前账户无权访问 Docker。",
        offline:"Docker 引擎没有启动。",ok:"已找到 Linux 引擎，仍需要开发镜像和 SDK。",wrong:"容器架构不匹配。",unknown:"未能核对 Docker 引擎。"};
      $("devHint").textContent="未找到可用的应用工具链。可以在工程旁准备应用 SDK，已有手动安装的 SDK 不会被替换。";
      details([check.reason||"未能确认 SDK",docker[check.docker]].filter(Boolean).join("\n"));
      primary("准备应用 SDK",()=>nativeSdk(p));
      secondary("重新检查",()=>verify(true));
    });
  }
  function trial(check){
    const p=profile(),tag=connection;
    page(4,"验证开发环境","运行模板、核对模拟画面，再通过 PGS CLI 试编译和签名打包。首次使用会在开发账户中准备开发密钥，不会安装到键盘。","devResult");
    $("devCopilot").hidden=true;$("devResult").querySelector("a").hidden=true;
    const show=()=>facts("devFacts",[["工程与子模块","已找到",true],["开发工具链","检查通过",true],
      ["模拟器",check.preview?"已收到 536 × 240 首帧":check.previewFailed?"未通过":"等待验证",check.preview?true:check.previewFailed?false:null,
        "验证",check.preview?null:()=>next.click()],
      ["模板与签名包",check.built?"已通过":check.buildFailed?"未通过":"等待验证",check.built?true:check.buildFailed?false:null,
        "验证",check.built?null:()=>next.click()]]);
    show();
    secondary("更换工程",()=>project(true));
    primary("验证模拟与打包",()=>run("正在准备模拟器…",async live=>{
      const issues=[];
      if(!check.preview){
        try{
          await trialPreview(p.id,tag,live,text=>{if(live())$("devStatus").textContent=text;});
          if(!live())return;
          check.preview=true;show();
        }catch(err){check.previewFailed=true;issues.push(err.message);}
      }
      if(!live())return;
      if(!check.built){
        $("devStatus").textContent="正在试编译模板并验证签名包…";
        try{
          const result=await call("package",{id:p.id,connection:tag,app:"template"});
          if(!live())return;
          check.built=result;show();
        }catch(err){check.buildFailed=true;issues.push(err.message);}
      }
      if(!live())return;
      show();
      if(issues.length){next.textContent="重试未通过的检查";throw new Error(issues.join(" "));}
      next.textContent="保存配置";
      await call("onboarding",{id:p.id,connection:tag});
      if(!live())return;
      data.onboarding="configured";data.checked_id=p.id;
      nextStep(true,()=>finish(check));
    }));
  }
  function finish(check){
    data.scope="app";
    const p=profile(), path=p.checkout.root;
    page(5,"开始开发",(p.checkout.volume?"Docker 工程 "+p.checkout.volume.slice(-8):p.host||"本机")+" · "+path,"devResult");
    $("devCopilot").hidden=false;$("devResult").querySelector("a").hidden=false;
    const hardware=route(compilerPanel.setup?.().view)===undefined&&compilerPanel.setup?.();
    facts("devFacts",[["模拟器",check.preview?"已收到 536 × 240 首帧":"此前已验证",true,"重新验证",()=>trial(check)],
      ["编译与打包",check.built?"模板已编译并签名":"此前已验证",true,"重新验证",()=>trial(check)],
      ["安装到键盘",hardware?.verified&&hardware.signed===true?"已核对设备和签名，安装前仍需预检":"未核对，不影响开发",hardware?.verified&&hardware.signed===true?true:null,
        "查看说明",()=>devChecks.help("安装到键盘",["进入工作台后连接键盘并核对设备权限、开发签名。"])]]);
    if(check.built)details("模板 v"+check.built.version+" · "+check.built.folder);
    secondary("进入工作台",()=>enter());
    primary("打开 VS Code",()=>run("正在启动 VS Code…",async live=>{
      try{await call("open",{id:p.id,connection});}
      catch(err){
        if(p.checkout.volume)throw new Error(err.message+" 请在 VS Code 中检查 Dev Containers 扩展后重试，工程目录为 "+path+"。");
        throw new Error(err.message+" 请在 VS Code "+(p.host?"使用 Remote - SSH 连接 "+p.host+"（端口 "+p.port+"），":"")+"手动打开 "+path);}
      if(live())primary("选择应用",()=>{enter();appWorkspace.browse();});
    }));
  }
  function resumeProject(draft){
    if(!local()&&!host()){
      if(!["connecting","retrying"].includes(directory.phase))return ssh();
      page(4,"等待开发机重新连接","连接恢复后会核对原来的开发账户和工程。","");
      const id=epoch;
      primary("检查连接",()=>ssh());
      const wait=()=>{
        if(!valid(id))return;
        if(host()||!["connecting","retrying"].includes(directory.phase))return resumeProject(draft);
        timer=setTimeout(wait,600);
      };
      timer=setTimeout(wait,600);
      return;
    }
    connection=local()?"":host().connection;
    part=draft.part==="verify"?"verify":"source";
    page(winLocal()&&part==="source"?3:4,"恢复工程","正在核对上次选择的开发电脑…","devProject");
    $("devFolder").value=draft.folder||"";
    $(draft.create?"devCreate":"devExisting").checked=true;
    $("devFolder").dataset.connection=connection;
    primary("重新检测",()=>resumeProject(draft));
    run("正在读取开发目录…",async live=>{
      const result=await call("environment",{mode,connection});
      if(!live())return;
      env=result;
      if(winLocal()&&part==="verify"&&(data.candidate||profile())){
        candidate=data.candidate||profile();
        return verify(true,false,true);
      }
      project(false,draft);
    });
  }
  function open(){
    if(!dialog.open)dialog.showModal();
    const draft=data.progress;
    resumeDraft=draft?.step===4;
    scope=(draft?.scope||(draft?.mode&&draft.step<5?"app":data.scope))==="full"?"full":"app";
    mode=draft?.mode||"";
    if(!full()&&mode&&draft.step===4&&data.sdkTask?.asset==="nativeSdk"){
      const p=[data.candidate,profile()].find(v=>v&&v.id===data.sdkTask.context?.profileId);
      if(p&&sameHost(p)&&p.mode===mode){
        connection=local()?"":host().connection;
        return nativeSdk(p);
      }
    }
    if(full()&&mode&&draft.step===4){
      if(!local()&&(!host()||!sameHost(draft.endpoint)))return ssh();
      return sdkPage(draft.folder);
    }
    if(!mode||draft.step===1||draft.step===5)return choose();
    if(winLocal()){
      storedFolder=draft.folder?draft:null;
      if(draft.step===4&&draft.part==="verify"){part="verify";return resumeProject(draft);}
      if(draft.step===4)return tools();
      if(draft.step===3){
        if(["image","sdk"].includes(draft.part))return assetPage(draft.part);
        if(draft.part==="source")return resumeProject(draft);
        return tools();
      }
    }
    if(draft.step===4)return resumeProject(draft);
    if(draft.step===3){
      if(winLocal())return tools();
      if(!local()&&!host())return ssh(draft);
      return environment();
    }
    firstCheck(mode);
  }
  let releaseWorkspace=null;
  function enter(){
    dialog.close();
    releaseWorkspace?.();
    releaseWorkspace=null;
  }
  $("devSettings").onclick=async()=>{
    try{data=await call("status");}
    catch(err){notify(err.message);return;}
    open();
  };
  $("devAppsOnly").onclick=()=>{scope="app";choose();};
  $("devFull").onclick=()=>{scope="full";choose();};
  $("devToolUpdates").onclick=sdkManager.toolUpdates;
  $("devAdvanced").ontoggle=()=>{
    if($("devAdvanced").open)$("devAdvanced").scrollIntoView({block:"nearest"});
  };
  $("devFirmwareOpen").onclick=async()=>{
    const button=$("devFirmwareOpen"),hint=$("devFirmwareHint");
    if(button.disabled||pending)return;
    button.disabled=true;
    hint.textContent="正在打开工作区。首次使用可能需要下载 Ubuntu 开发镜像，请稍候…";
    try{
      const result=await call("firmwareWorkspace",{confirm:true});
      hint.textContent="Ubuntu 已就绪，已请求打开"+(result.editor?" VS Code":"终端")+"。在 ~/rk3506 下使用同级的 sdk 和 escreen 目录。再次打开会回到同一工作区。";
    }catch(err){hint.textContent=err.message;}
    finally{button.disabled=false;}
  };
  $("devManualSetup").onclick=()=>{
    $("devExitError").hidden=true;
    $("devExitReason").textContent="当前第 "+step+"/5 步 · "+steps[step-1].textContent+"。"+
      (pending?"已开始的任务可能仍在运行。":"")+
      "退出后不再自动打开向导。你仍可管理键盘，但模拟、编译和安装需要相应环境。可从首页「开发环境」继续。";
    $("devExit").showModal();
  };
  $("devPause").onclick=async()=>{
    const prompt=$("devExit"), button=$("devPause");
    if(button.disabled)return;
    const cancel=prompt.querySelector("[data-close]");
    button.disabled=cancel.disabled=true;
    try{
      await record(true);
      await call("onboarding",{manual:true});
      if(!prompt.open||!dialog.open)return;
      data.onboarding="manual";
      prompt.close();enter();
    }catch(err){
      $("devExitError").hidden=false;
      $("devExitError").textContent="未能保存手动配置选择，请检查工作台连接后重试。";
    }finally{button.disabled=cancel.disabled=false;}
  };
  $("devExit").oncancel=e=>{if($("devPause").disabled)e.preventDefault();};
  dialog.oncancel=e=>e.preventDefault();
  dialog.onclose=()=>{++epoch;clearTimeout(timer);$("devPassword").value="";checked=null;};
  $("devLocal").onclick=()=>firstCheck("local");$("devRemote").onclick=()=>firstCheck("remote");
  $("devSwitch").onclick=choose;
  $("devBack").onclick=()=>{
    if(step===2)return choose();
    if(step===3&&winLocal()){
      if(part==="source")return assetPage("sdk",assets.sdk?assets:null);
      if(part==="sdk")return assetPage("image",assets);
      if(part==="image")return tools();
    }
    if(step===3)return firstCheck(mode);
    if(full()&&step===4)return winLocal()?assetPage("image"):environment();
    if(full()&&step===5)return sdkPage(data.full?.[mode]?.parent);
    if(step===4)return winLocal()?project():environment();
    project(false);
  };
  window.addEventListener("focus",()=>{
    if(!dialog.open||pending||$("folderPicker").open||$("devExit").open||$("devAdvanced").open)return;
    if(step===3&&winLocal()&&part==="image")assetPage("image");
    else if(step===2)firstCheck(mode);
    else if(step===3&&local()&&(!winLocal()||part==="tools"))winLocal()?tools():environment();
  });
  async function init(){
    $("contributeOpen").hidden=false;
    $("devSettings").hidden=false;$("devManage").hidden=mac();
    $("devManage").onclick=()=>{$("pgsDialog").close();dialog.showModal();choose();};
    try{
      data=await call("status");
    }catch(err){
      if(stopped||$("login").open)return;
      if(!dialog.open)dialog.showModal();
      page(1,"未能读取开发设置","请检查工作台连接后重试。","");
      primary("重新检测",()=>location.reload());
      error(err);
      return new Promise(resolve=>{releaseWorkspace=resolve;});
    }
    ready=true;scope=data.scope==="full"?"full":"app";lastTag=host()?.connection||"";
    label();
    // Only resume an interrupted setup. Offline devices and saved manual
    // choices alone never reopen the wizard.
    if(data.onboarding&&!data.progress?.resume){
      if(profile())restore();
      return;
    }
    if(stopped||$("login").open)return;
    open();
    return new Promise(resolve=>{releaseWorkspace=resolve;});
  }
  return {init,changed,route,current:()=>active&&sameHost(active)?active:null,
    folder:()=>active?.mode==="remote"&&sameHost(active)?active.checkout.root:""};
})();

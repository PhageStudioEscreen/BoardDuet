"use strict";

(()=>{
  const panel=$("repoPanel"), select=$("repoScope"), files=$("repoFiles"), versions=$("repoVersions");
  const systems=$("repoSystems"), tools=$("repoTools"), status=$("repoStatus"), badge=$("repoBadge");
  const call=(op,params={})=>api("ui.development",{op,...params});
  const short=id=>id?.slice(0,12)||"未确认";
  let epoch=0, choices=[], selected=null, repo=null, comparePins=false;
  const live=id=>panel.open&&epoch===id;
  const error=err=>err.message?.replace(/ · [A-Z_0-9]+$/,"")||"未能连接工作台，请重新检查。";
  const localWindows=()=>state.system==="win32"&&selected?.profile.mode!=="remote";
  const target=()=>{
    const {profile,scope}=selected;
    return {id:profile.id,scope,mode:profile.mode,
      connection:profile.mode==="remote"?directory?.program_link?.connection||"":""};
  };
  function lock(value){
    $("repoRefresh").disabled=$("repoCheck").disabled=select.disabled=$("repoSetup").disabled=value;
  }
  function stateBadge(text,kind=""){
    badge.textContent=text;badge.dataset.tone=kind;
  }
  function row(container,name,info,label,action){
    const entry=el("div","","resource"), content=el("div");
    content.append(el("strong",name),el("p",info));entry.append(content);
    if(action){
      if(typeof action==="string"){
        const link=el("a",label);link.href=action;link.target="_blank";link.rel="noreferrer";entry.append(link);
      }else{
        const button=el("button",label,"link");button.onclick=action;entry.append(button);
      }
    }
    container.append(entry);
    return entry;
  }
  function problem(message){
    stateBadge("未能核对","warn");
    $("repoSummary").textContent=message;
  }
  function codeLabel(code){
    if(code==="??")return "新增";
    if(code.includes("U")||["AA","DD"].includes(code))return "冲突";
    return (code.includes("D")?"删除":code.includes("A")?"新增":"修改")+
      (code.startsWith(".")?"":code.endsWith(".")?" · 已暂存":" · 部分暂存");
  }
  function showRepo(r,checked){
    repo=r;
    if(r.problem)return problem(({REPO_CHANGED:"读取期间提交已变化，请刷新状态。",NOT_GIT:"这里不是 Git 工程，请在开发环境中核对工程目录。",
      GIT_MISSING:"开发电脑没有 Git，请先在保存工程的电脑上安装 Git。"})[r.problem]||"读取仓库失败，请在 VS Code 检查目录和权限。");
    const changed=r.count>0;
    stateBadge(r.conflicts?r.conflicts+" 个冲突":changed?r.count+" 项改动":"没有未提交改动",changed?"warn":"ok");
    const parts=[r.branch||"未在分支上",r.head?short(r.head):"尚无提交"];
    if(r.staged)parts.push("已暂存 "+r.staged+" 项");
    if(r.untracked)parts.push("未跟踪 "+r.untracked+" 项");
    if(r.ahead||r.behind)parts.push("上次同步记录：本地多 "+r.ahead+" 个提交，远端多 "+r.behind+" 个");
    $("repoSummary").textContent=parts.join(" · ");
    if(changed){
      files.hidden=false;
      files.querySelector("summary").textContent="查看改动文件"+(r.count>r.files.length?"（仅前 "+r.files.length+" 项）":"");
      const list=files.querySelector("ul");
      for(const item of r.files){
        const li=el("li");li.append(el("span",codeLabel(item.code)),el("code",item.path));list.append(li);
      }
    }
    const modules=$("repoModules");
    for(const item of r.modules){
      const ok=item.current===item.pinned&&!item.dirty;
      const label=item.name+" · "+(!item.current?"未检出":item.dirty?"有本地改动":ok?"与工程一致":"版本不同");
      const tag=el("span",label);
      tag.title="工程指定 "+short(item.pinned)+"，当前 "+short(item.current);
      tag.dataset.tone=ok?"ok":"warn";modules.append(tag);
    }
    modules.hidden=!modules.childElementCount;
    const official=$("repoOfficial");
    official.hidden=!checked;
    if(checked){
      const comparison=r.officialOnly==null?"版本不同，请让 Copilot 获取历史后比较":
        r.officialOnly&&r.localOnly?"本地和官方各有新提交":
        r.officialOnly?"官方有 "+r.officialOnly+" 个新提交":r.localOnly?"已包含官方版本，另有 "+r.localOnly+" 个本地提交":"已提交版本与官方一致";
      official.textContent=r.official?"官方 "+r.base+" · "+short(r.official)+" · "+comparison:(r.github?.message||"未能查询官方分支。")+"仍可查看本地改动。";
      if(r.differing===0)official.textContent+="，已提交的文件内容一致。";
      if(r.differing){
        const difference=$("repoDifference"),list=difference.querySelector("ul");
        difference.hidden=false;
        difference.querySelector("summary").textContent="已提交版本与官方相差 "+r.differing+" 个文件"+
          (r.differing>r.comparison.length?"（仅前 "+r.comparison.length+" 项）":"");
        for(const path of r.comparison){
          const li=el("li");li.append(el("code",path));list.append(li);
        }
      }
    }
  }
  function manage(){
    panel.close();
    developmentGuide.manageSdk(selected.profile,selected.scope);
  }
  function resources(v,tool,checked){
    versions.replaceChildren();
    const full=selected?.scope==="full", win=localWindows(), docker=v.docker;
    const known=v.source==="online", spec=full?v.full:v.sdk;
    if(selected){
      const installed=win&&!full?docker?.sdk:full&&repo?.sdk?selected.profile.releaseVersions?.full||repo.sdk.version:repo?.sdk?.version;
      const external=(!full&&(docker?.custom||repo?.sdk?.external));
      const digest=win&&!full?docker?.digest:repo?.sdk?.key?.split("-")[1];
      const changed=known&&installed&&spec&&digest!==spec.digest;
      let info=external?"手动管理，不自动替换":installed?"当前 "+installed:"未确认受管版本";
      if(known&&spec&&!external)info+=changed?" → 官方 "+spec.version:installed?" · 与清单一致":" · 官方 "+spec.version;
      const item=row(versions,full?"完整 SDK":"应用 SDK",info,
        changed&&!docker?.withSdk?"核对更新":"管理",external?null:manage);
      if(changed&&!external)item.classList.add("available");
    }
    if(win){
      const info=v.dockerError||(!docker?.installed?"未检测到已安装的镜像":
        "Ubuntu 22.04 · "+docker.image+(docker.changed?" → 官方 "+docker.latest:known?" · 与清单一致":"")+
        (docker.withSdk?" · 同时更新应用 SDK 至 "+v.sdk.version:"")+(docker.note?" · "+docker.note:""));
      const item=row(versions,"开发镜像",info,"核对更新",docker?.imagePlan?()=>imageUpdate(docker,v.sdk):null);
      if(docker?.changed)item.classList.add("available");
      if(full&&docker?.installed)row(versions,"Ubuntu 固件工作区","打开已配置的开发环境，不同步或覆盖工程。","打开",async()=>{
        try{
          const reply=await call("firmwareWorkspace",{confirm:true});
          status.textContent="已请求打开"+(reply.editor?" VS Code。":" Ubuntu 终端。");
        }catch(err){status.textContent=error(err);}
      });
    }
    const preview=$("updateChannel").value==="preview", channel=preview?tool?.preview:tool;
    const label=$("appVersion").textContent+(checked?(channel?.newer?" → "+channel.latest:
      !tool?" · 未能检查":channel?.latest?" · 无需更新":" · 未找到可用版本"):"");
    const desktop=row(versions,"BoardDuet · "+(preview?"预览版":"正式版"),label,channel?.newer?"查看更新":"管理",sdkManager.toolUpdates);
    if(channel?.newer)desktop.classList.add("available");
    const note=$("repoNote");
    note.textContent=!checked?"检查更新只查询官方版本，不改动代码或安装软件。":
      !known?(v.github?.message||"未能获取开发清单。")+"保留现有环境，不将缓存当作最新版本。":
      v.github?.message||"开发资源按官方清单核对。更新工作台不会替换 SDK 或升级键盘。";
  }
  function clear(){
    repo=null;status.textContent="";stateBadge("");
    $("repoActions").hidden=$("repoOfficial").hidden=$("contributeOpen").hidden=true;
    $("repoLocation").textContent=$("repoSummary").textContent=$("repoNote").textContent="";
    $("repoModules").hidden=true;$("repoModules").replaceChildren();
    const difference=$("repoDifference");
    difference.querySelector("ul").replaceChildren();
    files.open=tools.open=systems.open=difference.open=false;
    files.hidden=systems.hidden=difference.hidden=true;
    files.querySelector("ul").replaceChildren();systems.querySelector("ul").replaceChildren();
    tools.querySelector("div").replaceChildren();versions.replaceChildren();
  }
  async function load(check=false,choice=""){
    const id=++epoch;
    selected=null;comparePins=false;clear();lock(true);
    status.textContent=check?"正在检查官方版本…":"正在读取开发环境…";
    try{
      const data=await call("status");
      if(!live(id))return;
      choices=[];
      const app=data[data.active];
      if(app)choices.push({profile:app,scope:"app"});
      for(const profile of Object.values(data.full||{}))choices.push({profile,scope:"full"});
      selected=choices.find(c=>c.profile.id===choice)||choices.find(c=>c.scope===data.scope&&c.profile.mode===data.fullMode)||choices[0];
      select.replaceChildren(...choices.map(c=>new Option((c.scope==="full"?"完整 SDK":"仅应用")+" · "+
        (c.profile.mode==="local"?"本机":c.profile.host),c.profile.id)));
      select.hidden=!selected;
      if(selected){
        const {profile:p,scope}=selected;
        select.value=p.id;
        $("repoLocation").textContent=scope==="full"?p.root+"/escreen":p.checkout.root;
        $("repoSummary").textContent="正在核对工作区…";
        systems.hidden=scope!=="full";
        $("repoActions").hidden=false;
        $("contributeOpen").hidden=scope!=="app"||p.id!==developmentGuide.current()?.id;
      }else{
        $("repoSummary").textContent="还没有开发工程。请先在「开发环境」中选择或创建工程。";
      }
      if(data.sdkTask?.asset==="imageUpdate")return await followImage(data.sdkTask,id);
      const mode=selected?.profile.mode||(state.system==="darwin"?"remote":"local");
      const current=selected?call("repository",{...target(),refresh:check}).then(r=>{
        if(live(id))showRepo(r,check);
      }).catch(err=>{if(live(id))problem(error(err));}):null;
      const [v,tool]=await Promise.all([call("versions",{mode,refresh:check}).catch(err=>({dockerError:error(err)})),
                                        check?checkUpdate(false):null,current]);
      if(!live(id))return;
      comparePins=v.source==="online"&&selected?.scope==="full"&&!!v.full;
      systems.open=false;
      resources(v,tool,check);status.textContent="";
    }catch(err){if(live(id))status.textContent=error(err);}
    finally{if(live(id))lock(false);}
  }
  async function followImage(job,id){
    await devPreparation.track(job,call,()=>live(id),status);
    if(!live(id))return;
    await load(false,selected?.profile.id);
    if(live(id+1))status.textContent="已切换开发镜像，请重新打开工程。旧镜像和工程数据已保留。";
  }
  async function imageUpdate(docker,sdk){
    const items=[["开发镜像",docker.image+" → "+docker.latest]];
    if(docker.withSdk)items.push(["配套应用 SDK",sdk.version]);
    if(!await sdkManager.confirmChange({
      title:"更新开发镜像",action:"确认更新",items,
      message:"请先保存工作并关闭编辑器，停止固件工作区容器。新环境通过校验才会切换，旧镜像和工程卷会保留。"
    },panel))return;
    const id=++epoch;
    versions.replaceChildren();lock(true);status.textContent="正在核对镜像版本…";
    try{
      const task=await call("imageUpdate",{updateId:docker.imagePlan,confirm:true});
      if(live(id))await followImage(task.job,id);
    }catch(err){if(live(id))status.textContent=error(err)+" 请刷新状态后再试。";}
    finally{if(live(id))lock(false);}
  }
  systems.ontoggle=async()=>{
    if(!systems.open||!selected||selected.scope!=="full")return;
    const id=epoch, hint=systems.querySelector("p"), list=systems.querySelector("ul");
    hint.textContent="正在按 SDK 清单核对系统仓库…";list.replaceChildren();
    try{
      const r=await call("repository",{...target(),inventory:true,refresh:comparePins});
      if(!live(id)||!systems.open)return;
      if(!r.projects)throw new Error("无法读取系统仓库，请检查 Git 和 SDK 目录。");
      for(const change of r.changes||[]){
        const li=el("li"),tag=el("span",!change.old?"新增":!change.new?"移除":"更新");
        tag.dataset.tone="warn";
        li.append(tag,el("code",change.path),el("code",[change.old,change.new].filter(Boolean).map(v=>v.slice(0,8)).join(" → ")));
        list.append(li);
      }
      let different=0;
      for(const item of r.projects){
        const same=item.current===item.pinned&&!item.dirty;
        if(!same)different++;
        const li=el("li"), label=el("span",!item.current?"未核对":item.dirty?"有改动":same?"一致":"版本不同");
        label.dataset.tone=same?"ok":"warn";
        li.append(label,el("code",item.path),el("code",item.current?.slice(0,8)||"—"));
        li.title="清单指定 "+short(item.pinned);list.append(li);
      }
      hint.textContent=r.projects.length+" 个仓库 · "+(different?different+" 项需核对":"均与当前清单一致")+"。"+
        (r.comparisonUnavailable?"无法核对新清单。":r.changes?"目标版本 "+r.target+" 将变更 "+r.changes.length+" 项。":"")+
        "随完整 SDK 更新，不单独拉取。";
    }catch(err){if(live(id))hint.textContent=error(err);}
  };
  tools.ontoggle=async()=>{
    if(!tools.open)return;
    const id=epoch,body=tools.querySelector("div"),mode=selected?.profile.mode||(state.system==="darwin"?"remote":"local");
    body.textContent="正在检查本机工具…";
    const r=await call("tools",{mode}).catch(()=>null);
    if(!live(id)||!tools.open)return;
    body.replaceChildren();
    const found=flag=>!r?"未能检测":flag?"已检测到":"未检测到";
    row(body,"VS Code",found(r?.editor),"官网下载 ↗","https://code.visualstudio.com/download");
    if(localWindows())row(body,"Docker Desktop",r?.docker?.desktopVersion||found(r?.docker?.desktop),
      "官网下载 ↗","https://www.docker.com/products/docker-desktop/");
    if(localWindows()||mode==="remote")row(body,localWindows()?"Dev Containers":"Remote - SSH",
      found(localWindows()?r?.containers:r?.extension),"扩展主页 ↗",
      "https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote."+(localWindows()?"remote-containers":"remote-ssh"));
    body.append(el("p","这里只检查安装情况，版本更新请在对应软件中完成。"));
  };
  for(const button of $("repoActions").querySelectorAll("button")){
    button.onclick=()=>repoAssist.open(button.dataset.repoPrompt,{full:selected?.scope==="full",head:repo?.head,
      app:selected?.scope==="app"&&developmentGuide.current()?.id===selected.profile.id?appWorkspace.selected:""});
  }
  $("repoOpen").onclick=()=>{panel.showModal();load();};
  $("repoRefresh").onclick=()=>load(false,select.value);
  $("repoCheck").onclick=()=>load(true,select.value);
  select.onchange=()=>load(false,select.value);
  $("repoSetup").onclick=()=>{panel.close();$("devSettings").click();};
  panel.onclose=()=>{epoch++;};
})();

"use strict";

// Choose dependencies in human order. Execution starts only at the review page:
// Windows needs the selected image's Git before it can create a checkout.
const releasePicker=(()=>{
  const labels={project:"EScreen 工程",sdk:"应用 SDK",full:"完整 SDK",image:"开发镜像",compatibility:"版本兼容性"};
  const box=$("devAssetList");
  const date=value=>new Date(value).toLocaleString("zh-CN",{hour12:false});
  function button(title,action,style="link"){
    const b=el("button",title,style);b.type="button";b.onclick=action;return b;
  }
  const validMirror=value=>/^(?:https:\/\/github\.com\/|ghcr\.io\/)?[A-Za-z0-9-]+\/[A-Za-z0-9][A-Za-z0-9_.-]*\/?$/.test(value)&&!value.includes("..");
  const newest=(a,b)=>Date.parse(b.date)-Date.parse(a.date)||b.version.localeCompare(a.version,"en",{numeric:true});

  // Each recommendation must belong to a single published combination with
  // ALL preceding selections. Equal version strings alone are not evidence.
  function recommend({items,kinds,pairs},{picks,fixed}){
    const best={}, latest={};
    const available=new Map(kinds.map(k=>[k,new Set(items[k].filter(r=>!r.withdrawn).map(r=>r.id))]));
    let matches=pairs.filter(pair=>kinds.every(k=>available.get(k).has(pair[k])));
    for(const [index,k] of kinds.entries()){
      const releases=items[k].filter(r=>available.get(k).has(r.id)).sort(newest);
      latest[k]=releases[0]?.id;
      const compatible=new Set(matches.map(pair=>pair[k]));
      best[k]=k==="project"?latest[k]:releases.find(r=>compatible.has(r.id))?.id;
      if(picks[k]&&!available.get(k).has(picks[k])){
        for(const dependent of kinds.slice(index))fixed.delete(dependent);
      }
      if(!fixed.has(k)){
        if(best[k])picks[k]=best[k];
        else delete picks[k];
      }
      matches=matches.filter(pair=>pair[k]===picks[k]);
    }
    return {best,latest};
  }

  function show(ctx){
    const {stage,plan,call,run,primary,secondary,record,go,finish,route,job}=ctx;
    const {picks,mirrors}=plan;
    const retry=()=>go(stage,true);
    const review=stage==="compatibility";
    $("devHeading").textContent=review?"检查版本兼容性":"选择 "+labels[stage]+" 版本";
    $("devHint").textContent="正在核对 GitHub 发布记录和已安装版本…";
    box.replaceChildren();
    primary("重新查询",retry);
    async function follow(start,live){
      if(!live())return;
      if(start.asset!=="releaseRemove"){
        box.replaceChildren();
        $("devHeading").textContent="安装开发环境";
        $("devHint").textContent="正在下载并安装所选版本，已缓存的内容会直接复用。";
        $("devOther").hidden=true;
        primary("正在安装…",null);
        const tab=$("devPhases").querySelector('[aria-current="step"]');
        if(tab)tab.textContent="安装";
        $("development").querySelector(".body").scrollTop=0;
      }
      let result;
      try{
        const observe=start.asset==="releaseApply"?devPreparation.githubCheck(call,live,route):null;
        result=await devPreparation.track(start,call,live,$("devStatus"),observe);
      }catch(err){
        if(live()&&start.asset!=="releaseRemove"){
          $("devHint").textContent=$("devGitNetwork").hidden?"未确认安装完成，请重新检查已安装的版本。":
            (err.component||"工程")+" 下载未完成。网络恢复后点「重新检查」，已完成的部分会复用。";
          primary("重新检查",retry);
        }
        throw err;
      }
      if(!live())return;
      plan.list=null;
      if(start.asset==="releaseRemove"){
        go(stage);
        notify(result.kept?"已卸载，保留原有文件，重新安装时会复用。":"已卸载此版本。");
        return;
      }
      $("devHeading").textContent="开发环境已就绪";
      $("devHint").textContent="所选版本已安装并核验。"+(result.compatible?"":"该组合没有官方兼容记录，请继续验证。");
      box.replaceChildren();
      devChecks.render("devAssetList",[[labels.project,"已核对",true],["SDK","已核验",true],
        ...(route.windows?[["开发镜像","已核验",true]]:[])]);
      primary("下一步",()=>finish(result.profile));
      secondary("查看已安装版本",()=>go("project"));
    }
    if(job)return run("正在恢复安装进度…",live=>follow(job,live));
    function render(list){
      const {items,kinds,pairs,stamp}=list;
      const row=(kind,id=picks[kind])=>items[kind].find(r=>r.id===id);
      const format=(k,id)=>row(k,id)?.version||"未选择";
      const fits=(pair,selection)=>Object.entries(selection).every(([k,v])=>pair[k]===v);
      const index=kinds.indexOf(stage);
      const {best,latest}=recommend(list,plan);
      const missing=kinds.find((k,i)=>!picks[k]&&(review||i<index));
      if(missing)return go(missing);
      const note=list.source==="offline"?(list.github?.message||"未能刷新发布信息。")+"当前使用上次核验的发布记录。":
        list.github?.message||"";
      box.replaceChildren();
      if(review){
        const match=pairs.some(pair=>fits(pair,picks));
        const all=kinds.flatMap(kind=>items[kind].filter(r=>r.installed||picks[kind]===r.id).map(r=>({kind,...r})));
        const compatible=all.filter(r=>pairs.some(pair=>pair[r.kind]===r.id&&kinds.every(k=>all.some(o=>o.kind===k&&o.id===pair[k]))));
        const extra=all.filter(r=>!compatible.includes(r));
        const warnings=!match||extra.length>0;
        $("devHint").textContent=note+(match?"所选版本符合官方兼容清单。":"所选组合没有官方兼容记录，可能无法编译或模拟，仍可继续。");
        const summary=el("div","","releaseSummary");
        box.append(summary);
        for(const k of kinds){
          const entry=el("div","","releaseLine");
          entry.append(el("strong",labels[k]),el("span",format(k)+" · "+(row(k).installed?"已安装":"待安装")),
            button("更换",()=>go(k)));
          summary.append(entry);
          if(mirrors[k])summary.append(el("small","镜像源："+mirrors[k]));
        }
        if(!route.windows)summary.append(el("small",row("project").installed?"复用已安装工程的原目录":"安装位置："+plan.parent));
        const reviewText=extra.length?"下列版本没有配套组合："+extra.map(r=>labels[r.kind]+" "+r.version).join("、")+"。可继续，不会移除它们。":
          "已检查本次选择和版本列表中的已安装项，共 "+all.length+" 项。";
        box.append(el("p",reviewText,warnings?"releaseWarning":"releaseOk"));
        if(list.external?.length)box.append(el("p","Docker 中另有"+list.external.join("、")+"。不参与本次版本匹配，原有文件会保留。","releaseContext"));
        const installing=kinds.some(k=>!row(k).installed);
        if(route.windows)box.append(el("p","确认后先准备官方镜像，再用其中的工具安装工程与 SDK。已安装版本直接复用。"));
        primary(installing?"安装所选版本":"使用所选版本",async()=>{
          if((route.windows||warnings)&&!await sdkManager.confirmChange({
            title:installing?"安装开发环境":"切换开发环境",
            action:installing?"确认安装":"确认切换",
            message:"请先保存文件并停止编译。原工程和已安装的其他版本都会保留。",
            items:kinds.map(k=>[labels[k],format(k)+(row(k).installed?" · 复用":" · 安装")]),
            warning:!match?"所选版本尚未确认兼容，可能无法编译或模拟。":extra.length?reviewText:""
          }))return;
          $("devOther").hidden=true;
          primary("重新检查",retry);
          run("正在准备安装…",async live=>{
            const start=await call("releaseApply",{...route.params,stamp,picks,mirrors,parent:plan.parent,confirm:true,acceptWarning:warnings});
            await follow(start.job,live);
          });
        });
        secondary("重新检查",retry);record();return;
      }
      const preceding=kinds.slice(0,index);
      $("devHint").textContent=note+({project:"默认选中最新发布的工程，可直接点「下一步」或选择历史版本。确认安装后才开始下载。",
        sdk:"只安装应用编译工具，不下载完整系统源码。",full:"包含完整系统源码。下载和展开建议至少预留 15 GiB，编译另计。",
        image:"使用官方 Ubuntu 22.04 开发镜像，不预装 SDK 或工程。"}[stage]);
      const selected=Object.fromEntries(preceding.map(k=>[k,picks[k]]));
      if(preceding.length)box.append(el("p","已选："+preceding.map(k=>labels[k]+" "+format(k)).join(" · "),"releaseContext"));
      if(preceding.length&&!best[stage]){
        box.append(el("p","没有与当前选择匹配的官方版本，请手动选择，或返回调整前面的版本。","releaseWarning"));
      }
      const entries=[...items[stage]].sort((a,b)=>Number(b.id===best[stage])-Number(a.id===best[stage])||newest(a,b));
      const history=el("details","","releaseHistory");
      history.append(el("summary","想使用旧版本？点击这里查询历史版本"));
      history.ontoggle=()=>{if(history.open&&entries.length===1&&!ctx.refresh)go(stage,true,true);};
      const choose=r=>{
        picks[stage]=r.id;
        plan.fixed.add(stage);
        for(const dependent of kinds.slice(index+1))plan.fixed.delete(dependent);
        render(list);
      };
      const remove=async r=>{
        const preserve=r.keepFiles||stage==="project"||stage==="full";
        if(!await sdkManager.confirmChange({
          title:"卸载"+labels[stage],action:"确认卸载",remove:true,items:[[labels[stage],r.version]],
          message:preserve?"将从安装列表移除，保留源码、编译结果或已有的外部镜像。":"只移除工作台管理的资源，不删除用户工程。"
        }))return;
        run("正在卸载…",async live=>{
          const start=await call("releaseRemove",{...route.params,kind:stage,key:r.id,confirm:true,stamp});
          if(picks[stage]===r.id){
            delete picks[stage];
            plan.fixed.add(stage); // Never queue a just-removed component for reinstallation.
          }
          await follow(start.job,live);
        });
      };
      for(const r of entries){
        const picked=r.id===picks[stage],recommended=stage!=="project"&&r.id===best[stage];
        const isLatest=r.id===latest[stage];
        const card=el("div","","versionCard");
        card.dataset.picked=String(picked);
        card.dataset.recommended=String(recommended);
        const info=el("div","","versionInfo");
        const header=el("strong",labels[stage]+" "+r.version);
        const tags=[recommended?"推荐":"",r.withdrawn?"已撤回":isLatest?"最新发布":"",
          r.missing?"本机未找到":r.partial?"待补齐":"",
          r.active?"使用中":r.installed?"已安装":picked?"待安装":""].filter(Boolean);
        if(tags.length)header.append(el("small",tags.join(" · ")));
        info.append(header,el("span","发布时间："+date(r.date)));
        const options=pairs.filter(p=>p[stage]===r.id);
        if(preceding.length){
          const ok=options.some(p=>fits(p,selected));
          const matches=[...new Set(options.map(p=>preceding.map(k=>labels[k]+" "+format(k,p[k])).join(" + ")))];
          info.append(el("span",(matches.length?"兼容："+matches.join("；"):"无兼容记录")+(ok?"":" · 与当前选择未确认兼容"),ok?"releaseGood":"releaseRisk"));
        }
        const controls=el("div","","versionControls");
        if(!r.withdrawn){
          const b=button(picked?"已选择":r.installed?"选择":"安装",()=>choose(r),"versionSelect");
          b.disabled=picked;controls.append(b);
        }
        if(r.installed){
          const b=button("卸载",()=>remove(r),"link removeRelease");
          b.disabled=!!r.active;
          if(r.active)b.title="正在使用，请先切换到另一版本";
          controls.append(b);
        }
        card.append(info,controls);
        (isLatest||recommended||picked||r.installed?box:history).append(card);
      }
      if(!history.querySelector(".versionCard"))history.append(el("p","没有其他可用的历史版本。"));
      history.open=!!ctx.history;
      box.append(history);
      const custom=el("details","","releaseMirror"), input=el("input");
      input.placeholder=stage==="image"?"ghcr.io/组织/镜像名":"https://github.com/组织/仓库";
      input.setAttribute("aria-label","GitHub 镜像源");input.value=mirrors[stage]||"";
      custom.open=!!input.value;
      custom.append(el("summary","自定义 GitHub 镜像源"),el("p","留空使用官方源。镜像须提供相同"+(stage==="image"?"镜像摘要":stage==="sdk"?"发布标签、文件名和摘要":"Git 提交")+"，不填写密码或令牌。"),input);
      box.append(custom);
      function advance(){
        const value=input.value.trim();
        const ok=!value||validMirror(value)&&(stage==="image"||!value.startsWith("ghcr.io/"));
        input.setCustomValidity(ok?"":"请输入 GitHub 仓库地址，不含密码、参数或分支。");
        if(value)mirrors[stage]=value;else delete mirrors[stage];
        const pathOk=route.windows||row("project")?.installed||plan.parent&&!/\p{Script=Han}/u.test(plan.parent);
        if(!pathOk)$("devHint").textContent="请选择工程存放位置，完整路径不能包含中文。";
        primary("下一步",ok&&pathOk&&picks[stage]?()=>go(kinds[index+1]||"compatibility"):null);
      }
      input.oninput=()=>{advance();if(input.reportValidity())record();};
      if(stage==="project"&&!route.windows){
        const field=$("devReleaseFolder");
        field.value=plan.parent||"";field.dataset.connection=route.params.connection;
        $("devReleaseLocation").hidden=!!row("project")?.installed;
        field.oninput=()=>{plan.parent=field.value;render(list);};
      }
      box.append(button("重新查询",retry));
      advance();record();
    }
    if(plan.list&&!ctx.refresh)return render(plan.list);
    run("正在查询 GitHub 发布版本…",async live=>{
      const list=await call("releaseList",{...route.params,refresh:ctx.refresh});
      if(live()){plan.list=list;render(list);}
    });
  }
  return {show,validMirror};
})();

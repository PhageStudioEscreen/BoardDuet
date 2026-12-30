"use strict";

// Substeps belong to Windows local development only. Never run installs from a probe.
const devPreparation=(()=>{
  const stages=["tools","image","sdk","source"];
  function progress(part,full=false){
    $("devPhases").children[2].hidden=full;
    $("devPhases").children[3].hidden=full;
    $("devPhases").hidden=!part;
    [...$("devPhases").children].forEach((item,i)=>{
      item.setAttribute("aria-current",stages[i]===part?"step":"false");
      item.classList.toggle("done",i<stages.indexOf(part));
    });
  }
  async function track(job,call,live){
    const phases={project:"核对或获取 EScreen 工程",modules:"核对子模块",fetchSdk:"获取锁定版本的 SDK",syncSdk:"准备底包、同步源码和链接",verifySdk:"校验 SDK 并切换版本",catalog:"查询官方开发资源",recipe:"获取并校验镜像配方",checking:"核对缓存",pull:"拉取开发镜像",build:"在本机制作开发镜像",testImage:"验证镜像工具",
      download:"下载应用 SDK",verify:"校验 SDK 内容",import:"导入 SDK 并检查编译器"};
    while(live()){
      if(job.phase==="done")return job.result;
      if(job.phase==="failed")throw Object.assign(new Error(job.error),{code:job.code});
      const bytes=job.phase==="download"&&job.total?
        " · "+(job.downloaded/1048576).toFixed(1)+" / "+(job.total/1048576).toFixed(1)+" MiB":"";
      $("devStatus").textContent=(phases[job.phase]||"准备中")+bytes+" · 已用 "+(job.seconds||0)+" 秒";
      await new Promise(resolve=>setTimeout(resolve,1000));
      if(live())job=await call("assetProgress",{id:job.id});
    }
  }
  function asset(part,assets,{call,run,primary,secondary,nextStep,refresh,advance}){
    const image=part==="image", ready=!!assets[part], pull=assets.imageSource==="pull";
    const version=pull&&assets.imageRef?.match(/:(\d+\.\d+\.\d+)@sha256:/)?.[1];
    const size=assets.size?(assets.size/1048576).toFixed(1)+" MiB":"";
    const resume=!image&&assets.sdkSource==="download"&&assets.sdkPartial>0;
    const name=image?"Ubuntu 22.04 开发镜像":"RK3506 应用 SDK"+(assets.sdkVersion?" "+assets.sdkVersion:"");
    const source=image?(assets.imageSource==="missing"?"未能取得官方镜像信息，请检查网络后重新查询。":pull?"优先复用本机已有版本。首次从 GitHub 下载，无需单独登录镜像仓库。镜像只包含开发工具，不含 SDK 或工程。":
      "使用 Docker Hub 的 Ubuntu 22.04 基础镜像，在这台电脑制作开发镜像。首次制作需要下载编译和模拟工具，不会上传你的工程。"):
      assets.offline?"已找到 "+size+" 离线包，校验后导入独立的 Linux 卷。":
      assets.sdkSource==="size"?"离线包大小与校验清单不符。请更换匹配的离线包后重新检测。":
      assets.sdkSource==="missing"?"请放入与清单匹配的 SDK 离线包后重新检测。":
      resume?"已下载 "+(assets.sdkPartial/1048576).toFixed(1)+" / "+size+"，点击继续下载。完成后会校验文件和编译工具。":
      size?"只下载应用开发所需的工具包（"+size+"），不用下载完整固件源码。中断后可以继续下载。":
      "未能读取 SDK 校验清单。请重新查询，或核对本机的离线清单。";
    const origin=image?(pull?(version?"固定版本 "+version:"固定版本镜像"):"本机制作"):assets.offline?"离线包":"HTTPS 下载";
    $("devHint").textContent=ready?"本机已准备好"+(image?"开发镜像":"应用 SDK")+"，无需重复下载。点击下一步继续。":source;
    if(assets.catalogSource==="offline")$("devHint").textContent="未能更新，继续使用上次核验的清单。"+$("devHint").textContent;
    else if(assets.updateAvailable)$("devHint").textContent="官方资源已有变化，当前环境继续使用原版本。"+$("devHint").textContent;
    const update=$("devSdkUpdate");
    update.hidden=image||!ready||!assets.updateId;
    if(!image&&ready&&assets.updateNote)$("devHint").textContent=assets.updateNote+" "+$("devHint").textContent;
    if(!update.hidden){
      update.textContent="更新应用 SDK 至 "+assets.newVersion;
      update.onclick=()=>run("正在准备新版本…",async live=>{
        if(!confirm("下载并校验应用 SDK "+assets.newVersion+"（"+(assets.newSize/1048576).toFixed(1)+" MiB）？\n原工程和旧 SDK 卷将保留。请先保存工作并关闭开发容器中的 VS Code 窗口。"))return;
        const {job}=await call("sdkUpdate",{confirm:true,updateId:assets.updateId});
        const result=await track(job,call,live);
        if(live())refresh(result);
      });
    }
    const label=image?(pull?"获取开发镜像":"在本机制作镜像"):assets.offline?"导入 SDK":resume?"继续下载 SDK":"下载并校验 SDK";
    function prepare(local=false,job=null){
      return run("正在核对准备任务…",async live=>{
        const state=job?{job}:await call("prepareAsset",{asset:part,confirm:true,local,catalogId:assets.catalogId});
        const result=state.job?await track(state.job,call,live):state;
        if(live())refresh(result);
      });
    }
    const canPrepare=image?assets.imageSource!=="missing":!!assets.size&&assets.image&&!["missing","size","manifest"].includes(assets.sdkSource);
    const explain=()=>devChecks.help(name,ready?
      [image?"已验证镜像的系统版本与开发工具。":"SDK 已导入专用卷，编译时只读使用。",image&&assets.imageId?"镜像 ID："+assets.imageId:""].filter(Boolean):
      [source],image&&pull?"改为在本机制作":null,image&&pull?()=>prepare(true):null);
    devChecks.render("devAssetList",[[name,ready?(image?"已准备 · "+origin:"已准备"):canPrepare?origin:"缺少来源",ready?true:canPrepare?null:false,
      ready?"查看说明":canPrepare?label:"查看原因",ready||!canPrepare?explain:()=>prepare()]]);
    secondary(ready&&!image?"检查 SDK 更新":"重新查询",()=>refresh());
    if(!ready&&canPrepare)primary(label,()=>prepare());
    else nextStep(ready,advance);
    const alternative=$("devBuildInstead");
    alternative.hidden=ready||!(image?pull:!canPrepare);
    alternative.textContent=image?"改为在本机制作镜像":"改用 Linux 开发机";
    alternative.onclick=image?()=>prepare(true):()=>$("devSwitch").click();
    if(assets.job?.asset===part)setTimeout(()=>{
      if($("development").open&&!$("devAssets").hidden&&$("devPhases").querySelector('[aria-current="step"]')===
          $("devPhases").children[stages.indexOf(part)])prepare(false,assets.job);
    },0);
  }
  return {progress,asset,track};
})();

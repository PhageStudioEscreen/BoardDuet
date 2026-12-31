"use strict";

const devPreparation=(()=>{
  const labels={tools:"必备工具",project:"工程版本",sdk:"应用 SDK",full:"完整 SDK",image:"开发镜像",compatibility:"兼容检查"};
  function progress(part,full=false,windows=true){
    const stages=["tools","project",full?"full":"sdk",...(windows?["image"]:[]),"compatibility"];
    const list=$("devPhases");
    list.hidden=!stages.includes(part);
    if(list.hidden)return;
    list.replaceChildren(...stages.map((key,i)=>{
      const item=el("li",labels[key]);
      item.setAttribute("aria-current",key===part?"step":"false");
      item.classList.toggle("done",i<stages.indexOf(part));
      return item;
    }));
  }
  function size(n){
    return n>=1073741824?(n/1073741824).toFixed(2)+" GiB":n>=1048576?(n/1048576).toFixed(1)+" MiB":Math.round(n/1024)+" KiB";
  }
  const phases={
    checking:"核对安装记录",catalog:"查询官方开发资源",checkImage:"核对本机镜像",pull:"下载开发镜像",
    extract:"解压镜像层",extractLayers:"展开镜像",testImage:"验证镜像工具",
    checkSdk:"核对应用 SDK",download:"下载应用 SDK",verify:"校验 SDK 文件",import:"解压并安装 SDK",
    testSdk:"检查编译器和运行库",fetchSdk:"获取锁定版本的 SDK",syncSdk:"同步系统源码和链接",verifySdk:"验证并启用 SDK",
    project:"核对或获取 EScreen 工程",modules:"核对工程子模块",
    gitConnect:"正在连接 GitHub ·",gitReceive:"下载",gitResolve:"整理变更",gitCheckout:"写入文件"
  };
  const units={gitReceive:"个对象",gitResolve:"个差异",gitCheckout:"个文件",extractLayers:"层"};
  const names={escreen:"EScreen",lvgl:"LVGL",cherryrb:"CherryRB"};
  function assetFor(phase){
    if(["checkImage","pull","extract","extractLayers","testImage"].includes(phase))return "image";
    if(["project","modules","gitConnect","gitReceive","gitResolve","gitCheckout"].includes(phase))return "project";
    if(["checkSdk","download","verify","import","testSdk","fetchSdk","syncSdk","verifySdk"].includes(phase))return "sdk";
    return "";
  }
  function metrics(job){
    const unit=units[job.phase], n=job.downloaded||0, total=job.total;
    const received=job.received?"已接收 "+size(job.received):"";
    if(job.idleSeconds>=10)return [received,job.idleSeconds+" 秒没有新进度，等待响应"].filter(Boolean).join(" · ");
    if(job.phase==="gitConnect")return "正在请求工程数据…";
    const quantity=value=>unit?Math.round(value)+" "+unit:size(value);
    const speed=job.byteRate?size(job.byteRate):job.speed?unit?Number(job.speed.toFixed(1))+" "+unit:size(job.speed):"";
    const eta=job.remaining;
    const time=eta>=60?Math.floor(eta/60)+" 分 "+eta%60+" 秒":Math.max(1,eta)+" 秒";
    return [(total?quantity(n)+" / "+quantity(total):n?"已处理 "+quantity(n):""),received,
      speed?"速度 "+speed+"/s":"速度 —",
      Number.isFinite(eta)&&speed?"预计剩余 "+time:total&&n<total?"剩余时间估算中":"剩余时间 —"
    ].filter(Boolean).join(" · ");
  }
  function meter(job,title,active,done){
    const row=el("span","","installMeter");
    row.dataset.state=done?"done":active?"active":"waiting";
    const line=el("span","","installLine"), bar=el("progress");
    const known=active&&job.total>0;
    const percent=known?Math.min(100,Math.floor(job.downloaded/job.total*100)):0;
    const step=[phases[job.phase]||"准备中",names[job.source]].filter(Boolean).join(" ");
    line.append(el("strong",title),el("span",done?"已完成":!active?"等待中":step+(known?" · "+percent+"%":"")));
    bar.setAttribute("aria-label",title+"进度");
    if(done||!active||known){
      bar.max=known?job.total:1;
      bar.value=done?1:known?job.downloaded:0;
    }
    row.append(line,bar);
    if(active&&!done)row.append(el("small",metrics(job)));
    return row;
  }
  function render(job,status){
    const context=job.context||{},current=assetFor(job.phase);
    const parts=context.components||[current||"task"];
    const cards=parts.map(k=>meter(job,k==="project"?"EScreen 工程":labels[k==="sdk"&&context.scope==="full"?"full":k]||"环境准备",
      k===current||k==="task",job.completed?.includes(k)));
    const caption=job.phase==="checking"?"核对安装记录 · ":"";
    status.replaceChildren(...cards,el("span",caption+"已用 "+(job.seconds||0)+" 秒 · 剩余时间按当前阶段估算","installTime"));
  }
  // Run beside progress polling. A probe must never hold up or replay an install.
  function githubCheck(call,live,route){
    const panel=$("devGitNetwork"),retry=$("devGitRetry"),results=$("devGitResults");
    const environment=route.windows?"开发容器":route.params.mode==="remote"?"Linux 开发机":"";
    let key="",trigger="",serial=0;
    function reset(){
      ++serial;
      results.replaceChildren();
      retry.disabled=false;retry.textContent="检测网络";
    }
    async function check(id){
      if(!live()||retry.disabled)return;
      const turn=++serial,started=performance.now();
      retry.disabled=true;retry.textContent="检测中…";results.replaceChildren();
      let samples;
      try{samples=await call("assetNetwork",{id});}catch{samples={};}
      if(!live()||turn!==serial)return;
      function item(label,sample){
        const row=el("span",label),value=el("strong");
        row.append(value);results.append(row);
        return showLatency(value,sample);
      }
      const host=item("本机",samples.host);
      const target=environment?item(environment,samples.environment):host;
      let advice="";
      if(!samples.host||samples.environment?.status==="unavailable")advice="未能完成检测，请检查工作台和开发环境后重测。";
      else if(!host&&!target)advice="请检查网络或更换代理节点，然后重新检测。";
      else if(!target)advice=route.windows?"本机可达，请检查 Docker Desktop 的网络或代理。":"请检查 Linux 开发机的网络或代理。";
      else if(!host)advice="开发环境可达，请检查本机网络或代理。";
      else if(trigger)advice="GitHub 当前可达，延迟不代表下载速度或稳定性。";
      if(advice)results.append(el("small",advice));
      retry.textContent="重新检测网络";
      setTimeout(()=>{if(live()&&turn===serial)retry.disabled=false;},Math.max(0,2000-(performance.now()-started)));
    }
    return job=>{
      const failed=job.phase==="failed"&&job.gitStarted&&/^(REPO_(NETWORK|TIMEOUT|CERT|ACCESS)|CLONE_FAILED|LVGL_FAILED|CHERRY_FAILED|MODULE_FAILED)$/.test(job.code);
      const active=job.phase==="gitConnect"||job.phase==="gitReceive";
      panel.hidden=!active&&!failed;
      const next=job.id+":"+job.source;
      const reason=failed?"failed":job.idleSeconds>=10?"waiting":"";
      if(key!==next||panel.hidden||trigger&&!reason){
        reset();key=next;trigger="";
      }
      if(panel.hidden)return;
      retry.onclick=()=>check(job.id);
      if(reason&&reason!==trigger){
        trigger=reason;
        if(!retry.disabled)check(job.id);
      }
    };
  }
  async function track(job,call,live,status=$("devStatus"),observe=null){
    while(live()){
      observe?.(job);
      if(job.phase==="done")return job.result;
      if(job.phase==="failed")throw Object.assign(new Error(job.error),{code:job.code,component:names[job.source]});
      render(job,status);
      await new Promise(resolve=>setTimeout(resolve,500));
      if(live())job=await call("assetProgress",{id:job.id});
    }
  }
  return {progress,track,size,githubCheck};
})();

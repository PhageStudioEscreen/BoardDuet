"use strict";

// Only fixed descriptions and counts may enter a handoff. Tool output, identifiers,
// paths, notices, firmware names and free-form errors stay on the workstation.
const diagnostics=(()=>{
  const statusNames={unauthorized:"待授权",offline:"离线",recovery:"恢复模式",sideload:"侧载模式",device:"可连接"};
  const jobLabels={queued:"已排队",running:"正在执行",cancelling:"正在取消",cancelled:"已取消",
    failed:"执行失败",succeeded:"写入完成",unknown:"结果未知，请先核验设备"};
  const identify="请核对设备编号，确认它属于键盘上的屏幕。不确定时先不要绑定。";
  const hubHint="用 USB 数据线连接键盘，在 VIA 的「通用配置」打开 USB HUB。屏幕无需单独接线。";

  function toolIssue(mode){
    if(!devices[mode+"_error"]&&!devices[mode+"_code"])return "";
    switch(devices[mode+"_code"]){
      case "USB_PERMISSION":return "无 USB 权限";
      case "TOOL_UNAVAILABLE":return "工具不可用";
      case "TIMEOUT":return "检测超时";
      default:return "检测失败";
    }
  }
  function platformHelp(){
    if(state.system==="win32")return "在连接键盘的 Windows 电脑上查看设备管理器，检查是否缺少匹配的 USB 驱动。";
    if(state.system==="darwin")return "解锁连接键盘的 Mac，确认已允许配件连接。";
    return "在连接键盘的电脑上检查 USB 权限和设备规则。";
  }
  function download(){
    const rk=devices.rockusb||[], fb=devices.fastboot||[];
    if(rk.length+fb.length>1)return "多台下载设备";
    if(fb.length)return "Fastboot";
    if(rk.length)return rk[0].mode==="loader"?"Loader":rk[0].mode==="maskrom"?"Maskrom":"Rockusb（模式未知）";
    return toolIssue("rockusb")||toolIssue("fastboot")||(devices.rockusb?"未检测到":"待检测");
  }
  function connection(){
    const rows=devices.adb||[], bound=cfg.adb, mode=download();
    const matches=rows.filter(r=>r.id===bound), issue=toolIssue("adb");
    const counts=new Map();
    for(const row of rows)counts.set(row.id,(counts.get(row.id)||0)+1);
    const candidates=rows.filter(r=>r.state==="device"&&r.id&&counts.get(r.id)===1);
    const result=(kind,badge,title,hint)=>({kind,badge,title,hint,mode,candidates});
    if(issue){
      const advice=issue==="工具不可用"?"在接板电脑打开「设备设置 → 设备工具与路径」，检查 ADB 工具。":
        issue==="无 USB 权限"?"检查接板电脑的 Linux USB 规则和用户权限，重新插拔键盘后再检测。":
        "确认设备工具可用后重新检测。检测失败不代表没有接入设备。";
      return result("error",issue,"USB 调试检测未完成",advice);
    }
    if(!devices.adb)return bound?
      result("start","待检测","检查已绑定的屏幕","已保存 ADB 编号。检测可以确认这台电脑是否还能看到屏幕，不会写入设备。"):
      result("start","待检测","先连接键盘",hubHint);
    if(matches.length===1&&matches[0].state==="device"){
      return result("ready","在线","已检测到绑定的设备",rows.length>1?
        "同时检测到其他设备。工作台只使用已保存的 ADB 编号。":"设备已连接，可以预览屏幕或打开调试工具。");
    }
    if(matches.length>1||rows.length>1&&!matches.length){
      return result("multiple","多台设备","检测到 "+rows.length+" 台 ADB 设备",bound?
        "没有唯一匹配已绑定的编号。请核实连接，工作台不会自动换绑。":candidates.length?
        "请选择屏幕对应的编号。"+identify:"没有可唯一识别的在线设备。请检查授权，或仅保留目标设备后重新检测。");
    }
    if(rows.length&&bound&&!matches.length){
      return result("mismatch","未匹配","当前设备与绑定记录不同","请确认键盘接在哪台电脑。工作台不会自动更换绑定；确需更换时，请在设备设置中核对。");
    }
    const row=matches[0]||rows[0];
    if(row){
      if(row.state==="unauthorized")return result("unauthorized","待授权","屏幕尚未允许 USB 调试",
        "请在屏幕上允许 USB 调试，然后重新检测。");
      if(row.state==="offline")return result("offline","离线","已发现设备，但还没准备好",
        "等屏幕启动完成后重新检测。若仍离线，请检查键盘数据线和屏幕的 USB 调试设置。");
      if(row.state!=="device")return result("special",statusNames[row.state]||"未就绪","设备不在正常调试状态",
        "当前不能连接普通 ADB 终端。请核对屏幕状态，不要重复重启或写入。");
      return result("candidate","待绑定","发现一台可连接的设备",identify+"检测不会自动保存。");
    }
    if(devices.rockusb?.length||devices.fastboot?.length){
      const advice=mode==="Maskrom"?"设备处于底层恢复模式，不是正常启动状态。请保留现场，先确认恢复方案，不要直接烧录。":
        mode==="多台下载设备"?"无法判断哪一台是目标。请先核对实物与接板电脑，不要直接烧录。":
        "下载模式下通常看不到 ADB。请核对当前任务和设备状态，不要重复重启或写入。";
      return result("download","未检测到","检测到"+(mode==="多台下载设备"?mode:"下载设备 · "+mode),advice);
    }
    if(toolIssue("rockusb")||toolIssue("fastboot")){
      return result("partial","未检测到","未发现 ADB，下载设备检测不完整",hubHint+" "+platformHelp());
    }
    return result("empty","未检测到","还没有检测到屏幕",
      hubHint+" 若已打开，检查屏幕上的 USB 调试设置。"+platformHelp());
  }

  function cause(code){
    switch(code){
      case "NOT_BOUND":return ["还没有绑定目标设备","确认键盘连接在哪台电脑，检测并核对相应模式的编号。"];
      case "NO_DEVICE":return ["没有发现目标设备","先核对键盘 USB HUB 和设备当前模式，再重新检测。"];
      case "USB_PERMISSION":return ["电脑没有 USB 访问权限",platformHelp()];
      case "TARGET_AMBIGUOUS":return ["无法确认唯一的下载设备","核对连接，只保留目标下载设备，再检测编号。"];
      case "TARGET_MISMATCH":case "WRONG_BOARD":return ["检测结果与绑定不一致","核对接板电脑、设备编号和当前模式，不要直接换绑。"];
      case "TOOL_UNAVAILABLE":return ["设备工具不可用","在接板电脑检查「设备设置 → 设备工具与路径」。"];
      case "TOOL_FAILED":return ["设备工具报告失败","查看任务输出，核实最后执行到了哪一步。"];
      case "WRONG_LAYOUT":case "MISSING_PARTITION":case "BAD_PARTS":case "BAD_PARAMETER":
        return ["分区信息不符合要求","核对机型、固件来源和分区表，不要混用其他机型的固件。"];
      case "IMAGE_TOO_LARGE":return ["镜像超过分区容量","请编译方核对镜像大小与目标机型，不能强行写入。"];
      case "MISSING_IMAGE":case "MISSING_ARTIFACT":return ["缺少所选镜像","核对文件是否完整，以及编译是否结束。"];
      case "SOURCE_CHANGED":case "LAYOUT_CHANGED":case "IMAGE_CHANGED":
        return ["固件内容或分区表已变化","等编译结束后重新扫描，并与可信的构建摘要比对。"];
      case "NO_SPACE":return ["暂存空间不足","检查接板电脑的可用磁盘空间。"];
      case "DEVICE_BUSY":return ["设备正在使用中","先查看任务记录和串口输入权，等待当前操作结束。"];
      case "DENIED":return ["当前权限不足","请接板人核对授权。只准备固件不需要开放终端。"];
      case "VERSION_MISMATCH":return ["运行版本与预期不符","核对目标设备和预期版本，记录实际版本。"];
      default:return ["","先核实设备状态和任务记录。"];
    }
  }
  function previewFailure(code){
    const [title,next]=cause(code);
    return {title:title||"无法完成预览",impact:"本次预览没有写入设备。",next};
  }
  function outcome(job){
    if(!job)return null;
    const done=job.done||[], verification=job.verification;
    if(job.state==="unknown")return {title:"服务中断，执行结果未知",impact:"无法确认设备是否已被修改。",
      next:"保持供电，按原请求号查记录，核验设备和最后一步。不要重启或重复烧录。"};
    if(job.state==="succeeded"&&verification?.ok===false){
      const [title,next]=cause(verification.code);
      return {title:title||"启动验证没有通过",impact:"写入已完成，但还不能确认设备按预期启动。",
        next:(title?next:"查看串口启动日志和 ADB 连接，确认启动标志和版本。")+" 不要因此重复烧录。"};
    }
    if(!["failed","cancelled"].includes(job.state))return null;
    const [title,next]=cause(job.code);
    const untouched=job.attempted?.length===0&&!done.length&&!job.failed?.length;
    const written=done.filter(step=>step!=="reboot").length;
    const impact=untouched?"本次任务未开始写入。":written&&written===job.parts.length?
      "写入步骤已完成，但未确认后续重启结果。":written?"已有 "+written+" 项完成，设备可能只写入了一部分。":
      "无法排除部分写入，设备状态待核实。";
    return {title:job.state==="cancelled"?"任务已停止":title||"更新未完成",impact,
      next:untouched?next:"保持供电，先核对任务输出和设备状态。不要重复烧录。"};
  }

  const goals={
    connect:"请帮我检查键盘和屏幕的连接。先确认 USB 数据线连接键盘、VIA → 通用配置 → USB HUB 已开启，再区分驱动、授权和设备模式。屏幕无需单独接线。",
    develop:"我想实现：【在这里写希望看到的效果】。请先复述目标，尽量在模拟器验证，给出预览和验收方法。需要更新设备时只准备方案，等我确认。",
    failure:"请解释失败发生在哪一步、设备是否可能被改动，以及接下来能安全检查什么。证据不足时请明确说明。",
    boot:"请帮我分别核对写入、启动、运行版本与功能是否符合预期。不要把写入完成当作启动成功。",
    revise:"目前看到的效果：【填写】。我希望改成：【填写】。请基于原来的修改继续，先展示变化和验证结果，不要直接安装。"
  };
  function selectedGrant(){
    if(station||!directory?.program_link?.direct)return null;
    const grants=state.programs.filter(g=>g.direct&&g.board===state.board&&g.status==="active"&&grantInTime(g));
    const selected=compilerPanel.selected?.();
    return grants.find(g=>g.id===selected)||(!selected&&grants.length===1?grants[0]:null);
  }
  function summary(job,problem){
    const check=connection(), online=state.link?.phase==="online", v=job?.verification;
    const direct=!station&&directory?.program_link?.direct;
    const grant=selectedGrant();
    const lines=[
      "我正在用 BoardDuet，请用简单中文说明，一次给我一个能做的步骤。",
      "设备型号："+(connectedModel()==="PhageStudio EScreen 1.91"?state.profile.model:"待核对")+"。",
      "USB 调试："+check.badge+"；串口："+(state.serial.open?"已连接":"未连接")+"；下载设备："+check.mode+"。",
      station?"当前操作远程站点的设备。本机 Agent 通道不代表已获远端设备权限。":
        direct?"使用 BoardDuet 直连编译机，设备操作由接键盘的电脑授权。":
        "本机 Agent 通道："+(online?"SSH 已连接":"未连接")+"；Agent 权限："+pairedAccess()+"；自动烧录："+(state.agent_parts.join("、")||"未授权")+"。",
    ];
    if(job!==null)lines.push("烧录任务："+(job?jobLabels[job.state]||"状态未知":"无记录")+"；启动验证："+(v?.ok===true?"通过":v?.ok===false?"未通过":"未验证")+"。");
    if(problem)lines.push(problem.title+"。"+problem.impact+problem.next);
    if(direct)lines.push(grant&&compilerPanel.instructions?compilerPanel.instructions(grant):
      "请先核对程序授权，只使用我复制的入口和指定设备。");
    else if(!station&&programAccess.activity())lines.push("已批准受限程序。请使用此次申请的 --program 和 --board 参数执行 doctor --json，核对授权后可用 notify 发送进度或预览图。请保持当前连接。");
    else if(!station&&online&&state.link.client?.notify)lines.push("若在已配对的编译机上，先用 rkctl-remote doctor --json 只读核对，核实板卡别名后可用 notify 发送进度或预览图。");
    lines.push("不要索要或输出凭据，不要自动配对、重启、执行写入或重试烧录。");
    return lines.join("\n");
  }
  function handoff(topic,job=state.jobs.find(j=>j.board===state.board),problem=outcome(job)){
    if(guest)return;
    const goal=$("handoffGoal"), input=$("handoffText"), drafts=new Map();
    const request=$("requestText"), details=$("handoffDetails"), copy=$("copyHandoff"), status=$("copyStatus");
    const facts=summary(job,problem), grant=selectedGrant();
    let current=topic||(problem?"failure":connection().kind!=="ready"?"connect":"develop");
    goal.value=current;
    $("handoffScope").textContent=grant?
      "将附上本次授权的临时命令和设备状态。只发到你信任的工程，断线后需重新复制。":
      "只附上诊断摘要，不会自动连接、授权，也不包含密码或原始日志。";
    function compose(){
      const text=request.value.trim();
      const intro=current==="develop"&&text?"我想实现："+text+"。请先做模拟预览并说明怎么验收，不要直接安装。":
        current==="revise"&&text?"请继续修改："+text+"。请先展示变化和验证结果，不要直接安装。":goals[current];
      input.value=intro+"\n\n"+facts;
      status.textContent="";
      copy.disabled=["develop","revise"].includes(current)&&!text;
    }
    function fill(){
      const draft=drafts.get(current), edit=["develop","revise"].includes(current);
      $("requestLabel").hidden=!edit;
      $("useExample").hidden=current!=="develop";
      request.placeholder=current==="revise"?"现在是什么样？你希望改成什么样？":"例如：做一个 25 分钟的专注时钟，按确认键开始或暂停。";
      request.value=draft?.request||"";
      request.disabled=$("useExample").disabled=!!draft?.custom;
      compose();
      if(draft?.custom){input.value=draft.custom;copy.disabled=false;}
      details.open=!!draft?.custom||!edit;
    }
    goal.onchange=()=>{
      drafts.set(current,{request:request.value,custom:request.disabled?input.value:null});
      current=goal.value;fill();
    };
    request.oninput=compose;
    $("useExample").onclick=()=>{
      request.value="用工程的 focus 示例做一个 25 分钟的专注时钟，按确认键开始、暂停，用左右键调节时长";
      compose();request.focus();
    };
    input.oninput=()=>{
      request.disabled=$("useExample").disabled=true;
      status.textContent="已切换到手动编辑，复制时以完整说明为准。";
      copy.disabled=!input.value.trim();
    };
    copy.onclick=async()=>{
      const now=selectedGrant();
      if(grant&&(now?.id!==grant.id||now.scope!==grant.scope||!$("online").classList.contains("on"))){
        status.textContent="本次连接或权限已变化。请关闭后重新准备说明。";return;
      }
      try{
        await navigator.clipboard.writeText(input.value);
        status.textContent="已复制。下一步：在 VS Code 的 Copilot 聊天框粘贴并发送。";
      }catch{
        details.open=true;input.select();
        status.textContent="已选中文字，请手动复制。";
      }
    };
    $("handoffDialog").onclose=()=>{
      request.value=input.value="";goal.onchange=input.oninput=request.oninput=copy.onclick=$("useExample").onclick=null;
    };
    fill();
    $("handoffDialog").showModal();
    if(!$("requestLabel").hidden)request.focus();
  }
  $("handoff").onclick=()=>handoff();
  function problemCard(problem,job){
    const box=el("div","","problemCard");
    box.append(el("strong",problem.title),el("p",problem.impact),el("p",problem.next));
    if(!guest){
      const copy=el("button","复制给 AI","link");
      copy.prepend(icon("copy"));
      copy.onclick=()=>handoff("failure",job,problem);
      box.append(copy);
    }
    return box;
  }
  return {connection,handoff,jobLabels,statusNames,outcome,previewFailure,problemCard};
})();

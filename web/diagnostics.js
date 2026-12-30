"use strict";

// Shared by the home page, account cards and project panel. Only approved
// routing fields are interpolated into commands, never form text or tool output.
const copilot=(()=>{
  const scopes={full:"完全接管",ask:"每次询问",read:"只读",version:"单次版本",files:"逐笔文件",propose:"仅方案",screen:"逐次截图",deploy:"单应用部署"};
  function needsAttach(g,view){
    return !!g&&!g.direct&&!g.projects?.length&&
      !(view?.account?.id===g.id&&(view?.runner||view?.account?.projects?.length));
  }
  const setupLabel=(g,view)=>needsAttach(g,view)?"复制接入说明":"复制检查说明";
  function context(g,view){
    if(!g||g.status!=="active"||!Object.hasOwn(scopes,g.scope)||
       !/^\d{1,10}:[a-f0-9]{32}$/.test(g.handle)||!/^[-_a-zA-Z0-9]{1,64}$/.test(g.board)||
       !/^(local|(?:program|shared|server)-[a-f0-9]{64})$/.test(g.target)||
       (g.expires!==null&&!grantInTime(g)))return null;
    const selected=view?.account&&view.account.id===g.id;
    const project=selected&&view.runner?.id;
    const stable=g.direct&&selected&&view.runner?.remembered&&/^[a-f0-9]{32}$/.test(view.runner.entry);
    const args=" --program "+g.handle+" --board="+g.board;
    const entry='python3 -I -B "$BD_DIR"/run.py';
    const hardware=g.direct?entry+" hardware":"rkctl-remote"+args+" --session=pgs";
    const checks=[
      "在可信的 EScreen 根目录核对连接（"+g.user+" · "+g.board+" · "+scopes[g.scope]+"）：",
      stable?'BD_DIR="$HOME/.cache/boardduet/'+view.runner.entry+'"':
        g.direct?"BD_DIR=/tmp/boardduet-"+g.handle.replace(":","-"):"rkctl-remote capabilities --json",
      hardware+" doctor --json",
      g.direct?entry+" device status --json":"tools/escreen device status --station="+g.target+args+" --session=pgs --json"
    ];
    const preview=combinedScope(g.scope)&&(g.direct||g.target==="local")&&/^[a-f0-9]{24}$/.test(project)?project:"";
    return {checks:checks.join("\n"),preview:stable&&preview?"current":preview,hardware,entry,args,direct:g.direct,scope:g.scope};
  }
  const safety="仅用本次入口，不输出凭据。断线或授权失效时停止设备操作。";
  function setup(g,view){
    const ctx=context(g,view);
    if(!ctx)return "";
    const attach=needsAttach(g,view);
    const purpose=attach?"接入当前 EScreen 项目":"核对当前 EScreen 连接";
    const lines=["【任务】"+purpose+"，不要修改代码或设备。",ctx.checks];
    if(attach)lines.push("确认 Python ≥ 3.10 且客户端支持 web=1。仅在项目尚未接入时运行并保持：\nrkctl-remote web serve"+ctx.args+" --project EScreen");
    lines.push("用简短中文说明连接是否正常，失败时给出下一步。"+safety);
    return lines.join("\n\n");
  }
  function development(ctx,uncertain,app){
    if(!app)return "请先选择一个应用。";
    const appId=app.create?"APP_ID":app.id;
    const root="apps/"+appId, docs=root+"/docs/", device=ctx&&combinedScope(ctx.scope)&&!uncertain;
    const preview=device&&ctx.preview;
    const lines=[
      (app.create?
        "【新建应用】"+(app.name?"名称参考："+JSON.stringify(app.name)+"。":"")+
        "根据需求生成简短的中英文应用名称和一个不重名的英文目录名（小写字母开头，可含数字和下划线，最多 64 位）。用该目录名替换下文所有 APP_ID，不要直接使用占位符。核对 apps 下没有重名后，参照 docs/new-app.md 从 apps/template 创建，更新应用标识和双语名称。"+
        (state.github_login?"在 base/info.json 中将 author 设为 "+state.github_login+"。":""):
        "【继续开发】修改 "+root+"/，先读其说明和代码，保留已有改动与作者。目录不存在时先核对工程，不另建同名应用。")+
        "默认只改目标应用。仅在任务明确涉及 pgs_core 时修改必要的公共代码。",
      "【开发计划】先分析需求，补齐交互、异常和验收标准。三份文档只放在 "+docs+"：GOAL.md 写目标与验收，TODO.md 写分步计划，DONE.md 记录结果与证据。先写计划再执行，复用并持续更新已有记录，不在其他目录创建副本。",
      "【开发版本】新建应用或开始修改已有应用时，先读取 "+root+"/base/info.json，在当前应用 version 后追加一次 -dev，例如 0.1.1 → 0.1.1-dev。已带后缀就保留，不重复追加、不自动递增或去掉后缀。只读查看、运行和排查不改版本。"+
      "仅在实际修改 pgs_core 源码时，给 cmake/pgs-runtime.cmake 中的 PGS_CORE_VERSION 同样追加一次 -dev，并同步目标应用的 dependencies.pgs_core.version；只改应用时保持原核心依赖。不得覆盖已发布的运行库。实机已有非开发版时直接安装开发包，由包管理器备份正式版，不要先卸载。只有用户要求恢复时才使用恢复正式版操作。",
      "【执行方式】"+(device&&ctx.scope==="full"?
        "本次已完全授权，开发优先。可以直接退出屏幕上的游戏或前台应用、停止或重启占用的模拟器，继续构建、安装和测试。常规操作自行决定，不要逐步请求同意。仅在关键开发决策需要取舍时提问。":
        device?"按现有「每次询问」权限提交敏感操作，避免在聊天中重复确认。其余开发事项自行推进。":
        "在现有权限内自行推进开发和模拟，仅在需要关键开发决策时提问。"),
      "【开发流程】用简短中文报告阶段结果。\n1. 模拟：实现需求，展示画面，按验收标准测试界面、按键、触控和音效，修复后回归。未通过不安装。\n"+
      (device?"2. 实机：切回实时画面，只打包、暂存、预检和安装 "+appId+"。若修改了核心，先核对匹配的运行库与授权。核对版本、启动及实际交互，修复后复测。\n"+
        "3. 验收：实机通过后发送操作步骤、预期效果和已知限制，"+(preview?"提示音只发一次，":"")+"等我验收。":
        "2. 实机与验收：本次先完成能做的模拟测试，不安装、不发验收提示音。说明还缺什么，实机结果标为未验证。"),
      "【如需图标】以 apps/icon.png 为只读母版。保留外框、圆角、留白及透明边缘，中央叠加原创透明图形。参照同级应用调整视觉大小，输出 "+root+"/base/icon.png（96×96 RGBA PNG），文件名全部小写。"
    ];
    if(!ctx)return lines.concat("未附设备入口，请在聊天中报告进展。").join("\n\n");
    lines.push("【操作范围】"+safety+(device?"用当前开发账户的默认签名打包，已信任的签名无需逐应用确认。不要另建密钥、修改官方公钥或自行扩大信任；签名异常回到「开发设置」核对。不刷机；结果不明只查原请求。":""));
    const commands=[ctx.checks];
    if(preview){
      commands.push("PROJECT="+preview,"确认 doctor 支持 preview.set。按阶段将以下子命令接在 "+ctx.hardware+" 后：",
        '模拟：preview simulator '+appId+' --project "$PROJECT" --json',
        '实机：preview live --project "$PROJECT" --json',
        "进度：notify --text '实际进展或验收步骤' --json",
        '验收：preview ready --project "$PROJECT" --json',
        "queued 只表示排队。用 doctor 的 program.preview 核对显示状态，不能代替测试。");
    }else commands.push("进度："+ctx.hardware+" notify --text '实际进展' --json");
    if(device){
      commands.push("打包："+(ctx.direct?ctx.entry+" build":"tools/escreen dev-package")+" "+appId+" --out NEW_DIRECTORY",
        "部署：用上面的 device 入口执行 stage、deploy-list、deploy-plan、deploy；每次写入使用新请求号，按原号查 deploy-receipt。仅在回执为 installed 时单独提交 launch:"+appId+" 并核对 running。backup_only 只更新正式版备份，核对 backed_up 后不要启动、恢复或再次安装。switch_app 表示设备会自动退出原应用并切换，不要另发按键或结束进程。");
    }
    lines.push("【本次连接与命令】\n"+commands.join("\n"));
    return lines.join("\n\n");
  }
  return {context,setup,setupLabel,development,scopes,safety};
})();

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
    develop:"我想新建一个屏幕应用：【描述用途】。",
    failure:"请解释失败发生在哪一步、设备是否可能被改动，以及接下来能安全检查什么。证据不足时请明确说明。",
    boot:"请帮我分别核对写入、启动、运行版本与功能是否符合预期。不要把写入完成当作启动成功。",
    revise:"我希望把这个应用改成：【描述期望效果】。"
  };
  function selectedGrant(){
    const route=compilerPanel.setup?.().view;
    if(station||window.developmentGuide?.route(route)!==undefined)return null;
    const id=compilerPanel.selected?.();
    const direct=route?.source?route.connected&&directory?.program_link?.direct:directory?.program_link?.direct;
    const grants=state.programs.filter(g=>g.board===state.board&&g.status==="active"&&grantInTime(g)&&
      (direct?g.direct:g.target==="local"));
    return grants.find(g=>g.id===id)||(!id&&grants.length===1?grants[0]:null);
  }
  const noEntry="当前没有可用的授权入口，请在「开发设置」核对开发电脑、工程和程序授权。";
  function authorizationText(){
    if(guest||station||lost||changing||stopped||$("login").open||!$("online").classList.contains("on"))return "";
    // Match the selected compiler's public handle to the keyboard owner's
    // live grant. Never pick another account just because it is the only one.
    const {view,error}=compilerPanel.setup?.()||{}, account=view?.account;
    if(error||account?.status!=="active"||window.developmentGuide?.route(view)!==undefined)return "";
    if(view.connected&&view.connection!==directory?.program_link?.connection)return "";
    const grant=state.programs?.find(g=>g.id===account.id&&g.handle===account.handle&&g.board===state.board&&
      g.board===account.board&&g.target===account.target&&g.scope===account.scope&&grantInTime(g));
    const ctx=copilot.context(grant,view);
    if(!ctx)return "";
    return ["【BoardDuet 授权入口】请用这个入口继续原任务，先核对连接和权限，不要重新申请或扩大授权。",
      ctx.checks,ctx.preview?"PROJECT="+ctx.preview:"",copilot.safety].filter(Boolean).join("\n");
  }
  function refreshAuthorization(){
    if(!$("handoffDialog").open||$("handoffGoal").value!=="authorization")return;
    const input=$("handoffText");
    if(input.value&&input.value!==authorizationText()){
      input.value="";
      $("copyHandoff").disabled=true;
      $("copyHandoff").classList.remove("copied");
      $("copyHandoff").querySelector("span").textContent="复制给 Copilot";
      $("handoffScope").textContent="连接或授权已变化，请关闭后重新复制。";
      $("copyStatus").textContent="";
    }
  }
  async function copyAuthorization(){
    const text=authorizationText();
    if(!text){
      if(!station&&!guest&&!lost&&!changing&&!stopped&&$("online").classList.contains("on"))$("pgsOpen").click();
      return notify(noEntry);
    }
    try{
      await navigator.clipboard.writeText(text);
      notify(text===authorizationText()?"已复制授权入口，请粘贴到同一工程的 Copilot 对话。":"授权已变化，请勿使用刚复制的入口。");
    }catch{
      if(text!==authorizationText())return notify(noEntry);
      handoff("authorization");
      $("handoffText").focus();$("handoffText").select();
      $("copyStatus").textContent="已选中授权入口，请按 Ctrl+C 或 ⌘C 手动复制。";
    }
  }
  function diagnosis(topic,ctx,job,problem){
    const check=connection();
    const facts=["设备："+(connectedModel()==="PhageStudio EScreen 1.91"?state.profile.model:"型号待核对")+"；ADB："+check.badge+
      "；串口："+(state.serial.open?"已连接":"未连接")+"；下载模式："+check.mode+"。"];
    if(topic!=="connect"&&job){
      const verified=job.verification?.ok;
      facts.push("烧录："+(jobLabels[job.state]||"状态未知")+"；启动验证："+(verified===true?"通过":verified===false?"未通过":"未验证")+"。");
    }
    if(problem&&(topic!=="connect"||job?.state==="unknown"))facts.push(problem.title+"。"+problem.impact+problem.next);
    if(station)facts.push("当前在查看远程站点，请勿操作本机设备。");
    else if(!ctx&&state.link?.phase==="online"&&state.link.client?.notify)
      facts.push("仅在已配对的编译机上使用 rkctl-remote doctor --json 核对状态。");
    return ["【只读排查】"+goals[topic],"【当前情况】\n"+facts.join("\n"),ctx?"【连接检查】\n"+ctx.checks:"",
      "用简短中文给出结论和下一步。不要写入、重启或重新配对。"+(ctx?copilot.safety:"不要索要密码或原始日志。")].filter(Boolean).join("\n\n");
  }
  function handoff(topic,job=state.jobs.find(j=>j.board===state.board),problem=outcome(job)){
    if(guest)return;
    const goal=$("handoffGoal"), input=$("handoffText"), dialog=$("handoffDialog");
    const request=$("requestText"), details=$("handoffDetails"), copy=$("copyHandoff"), status=$("copyStatus");
    const grant=selectedGrant(), view=compilerPanel.setup?.().view, project=view?.id;
    const ctx=copilot.context(grant,view);
    const uncertain=job?.state==="unknown";
    let copying=false;
    function feedback(message="",kind=""){
      status.textContent=message;
      status.classList.toggle("error",kind==="error");
      copy.classList.toggle("copied",kind==="success");
      copy.querySelector("span").textContent=kind==="success"?"✓ 已复制到剪贴板":kind==="busy"?"正在复制…":"复制给 Copilot";
    }
    const examples={
      develop:[
        ["专注时钟","做一个专注时钟，默认专注 25 分钟，确认键开始或暂停，到点轻声提醒。"],
        ["喝水提醒","每隔 45 分钟提醒我喝水，按确认键记录一次，显示今天喝了几杯。"],
        ["桌面时钟","大字显示时间和日期，左右键切换浅色和深色，记住我的选择。"]
      ],
      revise:[
        ["换个外观","保留现有功能，改成深色背景和亮色重点，放大主要信息，保证小屏上看得清。"],
        ["优化按键","支持左右键切换选项，按确认键执行，返回键回上一级。选中项需要清晰高亮。"],
        ["记住偏好","增加应用内设置，保存上一次的选择，退出后再打开也能恢复。"]
      ]
    };
    let current=topic||(problem?"failure":connection().kind!=="ready"?"connect":"customize");
    if(current==="customize")current=view?.runner||appWorkspace.selected?"revise":"develop";
    let stale=false, copied="", custom=false;
    const edit=()=>current==="develop"||current==="revise";
    const dirty=()=>dialog.open&&input.value!==copied&&
      (custom||edit()&&(request.value.trim()||$("appNameInput").value.trim()));
    function beforeLeave(event){
      if(dirty()){event.preventDefault();event.returnValue="";}
    }
    function leave(action){
      if(!dirty())return action();
      $("discardConfirm").onclick=()=>{
        $("discardRequest").close();
        action();
      };
      $("discardRequest").showModal();
    }
    for(const button of dialog.querySelectorAll("[data-leave]"))button.onclick=()=>leave(()=>dialog.close());
    dialog.oncancel=e=>{e.preventDefault();leave(()=>dialog.close());};
    window.addEventListener("beforeunload",beforeLeave);
    function compose(){
      const text=request.value.trim(), target=appWorkspace.read();
      if(current==="authorization"){
        input.value=authorizationText();
        $("handoffScope").textContent=input.value?"只复制当前入口和连接检查命令，不会新增授权。":noEntry;
        feedback();
        copy.disabled=stale||!input.value;
        return;
      }
      if(edit()){
        const goalText=text?(current==="revise"?"请继续修改：":"我想实现：")+text:goals[current];
        const warning=uncertain?"上次写入结果未知。不要重启或重复烧录，先按原请求号核实。":"";
        input.value=["【需求】"+goalText,warning,copilot.development(ctx,uncertain,target)].filter(Boolean).join("\n\n");
      }else input.value=diagnosis(current,ctx,job,problem);
      $("handoffScope").textContent=(edit()?(ctx&&combinedScope(ctx.scope)&&!uncertain?
        ctx.scope==="full"?"完全接管 · 开发优先，可中断当前游戏或模拟。仅关键决策会询问你。":"每次询问 · 涉及设备操作时按授权确认。":
        "本次只开发和模拟，不安装到键盘。"):"只读排查，不改动代码或设备。")+
        (ctx?" 临时入口仅发给可信工程。":"");
      feedback();
      copy.disabled=stale||edit()&&(!target||!text);
    }
    function fill(){
      goal.value=current;
      copied="";custom=false;
      input.readOnly=current==="authorization";
      $("handoffTitle").lastChild.textContent=input.readOnly?"授权入口":edit()?(current==="develop"?"新建应用":"继续开发"):"排查设备问题";
      $("handoffGuide").textContent=input.readOnly?"将入口粘贴到同一工程的 Copilot 对话，继续原任务。":
        edit()?"复制说明，粘贴到同一工程的 VS Code 内置 Copilot 并发送。":"将只读检查说明粘贴给 Copilot。";
      details.querySelector("summary").textContent=input.readOnly?"查看授权入口":"查看或编辑完整说明";
      $("requestLabel").hidden=$("appExamples").hidden=!edit();
      $("requestHeading").textContent=current==="revise"?"这个应用想怎么改？":"新应用要做什么？";
      request.placeholder=current==="revise"?"例如：把剩余时间放大，按下旋钮暂停，再按一次继续。":"例如：提醒我定时休息。大字显示倒计时，结束时响一声。";
      request.value="";request.disabled=$("pickApp").disabled=false;
      $("appNameInput").disabled=false;
      if(edit())for(const [index,button] of Array.from($("appExamples").querySelectorAll("button")).entries()){
        const [label,text]=examples[current][index];
        button.textContent=label;
        button.disabled=request.disabled;
        button.onclick=()=>{
          const prior=request.value.trim();
          const previous=examples[current].find(row=>row[1]===prior);
          request.value=prior&&!previous?prior+"\n"+text:text;
          compose();request.focus();
        };
      }
      compose();
      details.open=!edit();
    }
    goal.onchange=()=>{
      const next=goal.value;
      goal.value=current;
      if(next!==current)leave(()=>{current=next;appWorkspace.setMode(current);fill();});
    };
    request.oninput=compose;
    input.oninput=()=>{
      custom=true;
      $("pickApp").disabled=true;
      $("appNameInput").disabled=request.disabled=true;
      for(const button of $("appExamples").querySelectorAll("button"))button.disabled=true;
      feedback("已切换到手动编辑，复制时以完整说明为准。");
      copy.disabled=stale||!input.value.trim()||edit()&&!appWorkspace.read();
    };
    copy.onclick=async()=>{
      if(copying)return;
      if(current==="authorization"){
        refreshAuthorization();
        if(copy.disabled)return;
      }
      const now=selectedGrant(), text=input.value;
      if(stale||grant&&(now?.id!==grant.id||now.scope!==grant.scope||project!==compilerPanel.setup?.().view?.id||!$("online").classList.contains("on"))){
        feedback("连接、项目或权限已变化。请关闭后重新准备说明。","error");return;
      }
      if(edit()&&!appWorkspace.read())return feedback("请先选择应用。","error");
      copying=true;feedback("","busy");
      const currentText=()=>dialog.open&&input.value===text&&input.oninput===editor;
      const editor=input.oninput;
      try{
        await navigator.clipboard.writeText(text);
        if(currentText()){
          copied=text;
          feedback("到 VS Code 的 Copilot 聊天框粘贴并发送。","success");
        }
      }catch{
        if(!currentText())return;
        details.open=true;input.focus();input.select();
        feedback("未能写入剪贴板，已选中全文。请按 Ctrl+C 或 ⌘C 手动复制。","error");
      }finally{copying=false;}
    };
    input.oncopy=event=>{
      if(current==="authorization"){
        refreshAuthorization();
        if(copy.disabled)return event.preventDefault();
      }
      if(input.selectionStart===0&&input.selectionEnd===input.value.length)copied=input.value;
    };
    dialog.onclose=()=>{
      if(dialog.open)return;
      window.removeEventListener("beforeunload",beforeLeave);
      appWorkspace.end(current==="develop"&&!!copied&&!stale);
      request.value=input.value="";goal.onchange=input.oncopy=input.oninput=request.oninput=copy.onclick=null;
      for(const button of $("appExamples").querySelectorAll("button"))button.onclick=null;
    };
    appWorkspace.begin(current,event=>{
      if(event==="stale"){
        stale=true;copy.disabled=true;
        feedback("工程已切换，请关闭后重新准备需求。","error");return;
      }
      if(stale||!edit())return;
      if(event==="select"&&custom)fill();
      else if(!custom)compose();
    });
    fill();
    $("handoffDialog").showModal();
    if(edit()&&appWorkspace.read())request.focus();
    else if(edit())goal.focus();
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
  return {connection,handoff,copyAuthorization,refreshAuthorization,jobLabels,statusNames,outcome,previewFailure,problemCard};
})();

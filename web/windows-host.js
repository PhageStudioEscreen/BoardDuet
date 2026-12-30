"use strict";

const developmentWindows=(()=>{
  const {render,help}=devChecks;
  const size=n=>Number.isFinite(n)?(n/1073741824).toFixed(1)+" GB":"未能确认";
  function virtualization(r,{call,run,details}){
    const running=r.capability===true||r.hypervisor===true;
    const enabled=running||r.firmware;
    const x64=["amd64","x86_64"].includes(r.cpu.toLowerCase());
    const compatible=r.compatible===true;
    const settings=section=>()=>run("正在打开 Windows 设置…",async live=>{
      try{await call("windowsSettings",{section});}
      catch{if(live())throw new Error("未能打开系统设置，请按上面的步骤从开始菜单手动打开。");}
    });
    const bios=()=>{
      const intel="Intel：启用 Intel Virtualization Technology（也叫 Intel VT-x 或 Intel (VMX) Virtualization Technology）。";
      const amd="AMD：启用 SVM Mode（也叫 SVM 或 AMD-V）。";
      help("如何开启硬件虚拟化",[
        running?"监控程序已在运行，无需修改 BIOS。":"先保存工作。在 Windows「恢复」中选择「高级启动 → 立即重新启动」，然后选择「疑难解答 → 高级选项 → UEFI 固件设置 → 重启」。",
        "在 BIOS 的 Advanced（高级）、CPU Configuration（处理器配置）或 Security（安全）中，按处理器品牌查找以下选项：",
        ...(r.vendor==="AMD"?[amd,intel]:[intel,amd]),
        "将对应选项设为 Enabled（启用），保存并退出。回到 Windows 后重新打开 BoardDuet 检测。菜单名称因电脑型号而异。"
      ],"打开 Windows 恢复设置",running?null:settings("recovery"));
    };
    const feature=title=>()=>help(title,[
      "在「启用或关闭 Windows 功能」中勾选「Windows 虚拟机监控程序平台」和「虚拟机平台」，点击确定。如系统提示，请保存工作并重启电脑。",
      "可能需要管理员确认。已有可运行的 Linux 引擎无需切换后端。"
    ],"打开 Windows 功能",settings("features"));
    const info=(title,line)=>()=>help(title,[line]);
    const rows=[
      ["Windows",(r.build>=22000?"Windows 11":"Windows")+" · "+r.build,r.build>=19045,"查看要求",info("Windows 版本","请使用符合 Docker Desktop 要求的 Windows x64 系统，建议 Windows 11。")],
      ["处理器",[r.vendor,x64?"x64":r.cpu,r.cores?r.cores+" 核":""].filter(Boolean).join(" · "),x64,"查看要求",info("处理器","单机开发需要 Intel 或 AMD 的 x86-64 处理器。")],
      ["硬件虚拟化",running?"监控程序正在运行":enabled===true?"已开启":enabled===false?"未开启":"未能确认",enabled,"BIOS 指南",bios]
    ];
    for(const [label,key] of [["Windows 虚拟机监控程序平台","whp"],["虚拟机平台","vmp"]]){
      const ok=r[key]===1?true:r[key]===2?false:null;
      rows.push([label,ok?"已启用":ok===false?"未启用":"未能确认",ok,"Windows 功能",feature(label)]);
    }
    rows.push(["主机内存",size(r.ram)+" · 建议 16 GB",r.ram==null?null:r.ram>=16*1073741824,"查看建议",
      info("内存建议","主机建议 16 GB 或以上，低于建议值仍可继续。Docker VMM 需为 Linux 虚拟机至少分配 4 GB。")],
      ["主目录可用空间",size(r.free),r.free==null?null:r.free>0,"查看位置",
        info("主目录",r.home+"。此处只检查主目录是否还有可用空间，不代表镜像盘和工程盘空间充足。")]);
    if(r.reboot)rows.push(["系统重启","Windows 有待完成的更改",false,"查看说明",
      info("完成系统更改","保存工作并重启 Windows，再打开 BoardDuet 复检。不会自动重启。")]);
    render("devHostList",rows);
    details("WHvGetCapability: "+(r.capability??"未知")+" · CPU 固件标志: "+(r.firmware??"未知"));
    const ready=x64&&r.build>=19045&&r.free!==0&&(compatible||enabled===true&&r.whp===1&&r.vmp===1&&!r.reboot);
    $("devHint").textContent=compatible?"现有 Linux 引擎可用，保留当前后端。无需为推荐配置更改系统。":
      ready?"虚拟化条件已满足。点击「下一步」检查 VS Code 和 Docker Desktop。":
      r.reboot?"Windows 有更改等待重启。请保存工作后重启，重新打开会回到此页。":
      "点击未满足的项目查看开启方法。需要重启时请先保存工作，重新打开后会继续检查。";
    return ready;
  }
  function docker(r,{external,call,run,refresh}){
    const online=r.engine==="ok";
    const installed=!!r.desktop;
    const running=!!r.running||online;
    const guide=external("https://docs.docker.com/desktop/setup/install/windows-install/");
    const download=external("https://www.docker.com/products/docker-desktop/");
    const show=()=>help("Docker Desktop",["新装建议使用 4.101 或更新的稳定版本，优先 Docker VMM，选择 Linux 容器。已有可用后端无需切换。"],"查看官方说明",guide);
    const start=()=>run("正在启动 Docker Desktop…",async live=>{
      await call("startDocker");
      if(!live())return;
      $("devHint").textContent="等待 Docker Desktop 启动，稍后会重新检测。";
      setTimeout(()=>{if(live())refresh();},3000);
    });
    const engine={ok:"Linux · "+r.version,wrong:"需要 x64 Linux 容器",missing:"未找到命令行工具",
      denied:"当前账户无访问权限",context:"未选择本机引擎",offline:"尚未就绪",unknown:"未能确认"};
    const rows=[["Docker Desktop",installed?r.desktopVersion||"已安装":"未找到",installed,
      installed?"查看说明":"下载 Docker Desktop",installed?show:download]];
    if(installed){
      rows.push(["Docker Desktop 运行状态",running?"已启动":r.running===false?"未启动":"未能确认",
        running?true:r.running===false?false:null,!running&&r.canStart?"启动":"查看说明",!running&&r.canStart?start:show]);
      rows.push(["Linux 容器引擎",engine[r.engine]||"未能确认",online?true:r.engine==="unknown"?null:false,"查看说明",
        ()=>help("Linux 容器引擎",["在 Docker Desktop 中检查引擎启动状态、Linux 容器模式和访问权限，再点「重新检测」。引擎响应不代表已经验证镜像和编译。"],"查看官方说明",guide)]);
    }
    if(installed){
      const disk=r.storage;
      rows.push(["Docker 数据盘",disk?.drive?disk.drive+" · 可用 "+size(disk.free):"请在设置中核对",
        disk?.drive?disk.free>0:null,"更改位置",()=>diskHelp(r,{call,run})]);
    }
    return {rows,ready:installed&&online};
  }
  function storage(r,{call,run}){
    const disk=r?.storage;
    $("devDisk").textContent=disk?.drive?"Docker 数据盘 · "+disk.drive+"  可用 "+size(disk.free):
      "Docker 数据盘 · 请在 Docker Desktop 核对位置";
    $("devDiskHelp").onclick=()=>diskHelp(r,{call,run});
  }
  function diskHelp(r,{call,run}){
    const disk=r?.storage;
    help("下载前选择数据盘",[
      ...(disk?.folder?["当前目录："+disk.folder]:[]),
      disk?.backend==="docker-vmm"?"打开 Docker Desktop → Settings → VM resources → Disk image location。":
        "打开 Docker Desktop → Settings，在 VM resources 或 Resources → Advanced 中找到 Disk image location。",
      "选择其他盘上的空文件夹，应用更改，等待 Docker 恢复运行后点「重新检测」。这会影响此电脑上的所有 Docker 环境，不会只移动一个镜像。",
      "请先保存工作并备份重要工程。不要覆盖已有数据盘。BoardDuet 不会自动移动或删除数据。"
    ],r?.canStart?"打开 Docker Desktop":null,r?.canStart?()=>run("正在打开 Docker Desktop…",async()=>{await call("startDocker");}):null);
  }
  return {virtualization,docker,storage};
})();

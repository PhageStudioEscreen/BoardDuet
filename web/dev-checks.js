"use strict";

// All rows get an explicit state. A measurement or a pending trial is not a pass.
const devChecks=(()=>{
  function render(id,rows){
    $(id).replaceChildren(...rows.map(([name,value,ok,action,handler])=>{
      const row=el(handler?"button":"div","","fact");
      const state=ok===true?"pass":ok===false?"fail":"unknown";
      row.dataset.check=state;
      const badge=el("span",ok===true?"✓":ok===false?"×":"–","checkMark");
      badge.setAttribute("role","img");
      badge.setAttribute("aria-label",ok===true?"已满足":ok===false?"未满足":"未确认");
      row.append(badge,el("strong",name),el("span",value,"checkValue"));
      if(handler){
        row.type="button";
        row.append(el("span",action+" ›","checkAction"));
        row.onclick=handler;
      }
      return row;
    }));
  }
  function help(title,lines,action,handler){
    const box=$("devHelp");
    box.replaceChildren(el("strong",title),...lines.map(line=>el("p",line)));
    if(handler){
      const button=el("button",action,"link");
      button.onclick=handler;box.append(button);
    }
    box.hidden=false;box.scrollIntoView({block:"nearest"});
  }
  function linux(r,full=false){
    const arch=r.system==="linux"&&["x86_64","amd64"].includes(r.cpu.toLowerCase());
    const python=r.python[0]>3||r.python[0]===3&&r.python[1]>=10;
    const show=(title,hint)=>()=>help(title,[hint]);
    const rows=[
      ["系统与处理器",r.system+" · "+r.cpu,arch,"查看要求",show("开发电脑","当前工具链需要 x86-64 Linux，建议使用 Ubuntu 22.04。")],
      ["主目录剩余空间",(r.free/1073741824).toFixed(1)+" GB",r.free>0,"查看位置",show("主目录",r.home+"。工程和编译缓存需要可用空间。")],
      ["账户权限",r.writable?"主目录可写":"主目录不可写",r.writable,"查看说明",show("账户权限","请使用有权在自己主目录写入文件的普通账户。")],
      ["Python",r.python.join("."),python,"查看要求",show("Python","请在开发电脑上安装 Python 3.10 或更新版本。")]
    ];
    for(const [tool,title] of [["openssl","OpenSSL"],["make","Make"]]){
      const found=!r.missing.includes(tool);
      rows.push([title,found?"已找到":"未找到",found,"查看说明",show(title,"Ubuntu 可通过软件包 "+tool+" 安装此工具。完成后点击「重新检测」。")]);
    }
    if(full){
      for(const tool of ["git","curl","tar","gzip","python2"]){
        const found=Array.isArray(r.fullMissing)&&!r.fullMissing.includes(tool);
        rows.push([tool==="python2"?"Repo 所需 Python 2.7":tool,found?"已找到":"未找到",found,"查看说明",
          show("完整 SDK",tool==="python2"?"底包的 Repo 需要 Python 2.7，请单独安装，不要更换系统默认 Python。":"请在实际开发电脑安装 "+tool+"，再重新检测。")]);
      }
    }
    render("devHostList",rows);
    return rows.every(row=>row[2]);
  }
  return {render,help,linux};
})();

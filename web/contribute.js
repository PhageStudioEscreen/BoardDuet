"use strict";

// Optional GitHub publishing. Never start a login, push, fork or PR on page load.
(()=>{
  const panel=$("contribute"), next=$("contributionNext"), refresh=$("contributionRefresh");
  const heading=$("contributionHeading"), hint=$("contributionHint"), issue=$("contributionError");
  const steps=["准备提交工具","登录 GitHub","创建我的 Fork","准备本地提交","推送到我的分支","提交合并请求"];
  let busy=false, context=null, download="";
  async function install(tool){
    const label=tool==="git"?"Git for Windows":"GitHub CLI";
    const id=tool==="git"?"Git.Git":"GitHub.cli";
    if(!confirm("同意通过 Windows 软件包管理器安装 "+label+"（"+id+"），并接受软件及安装源的许可条款？\n"+
      "Windows 可能要求管理员确认。取消后不会安装。"))return false;
    await api("ui.development",{op:"installTool",tool,confirm:true});
    return true;
  }
  function show(index,title,message,button,fn){
    heading.textContent=title;hint.textContent=message;
    $("contributionSteps").replaceChildren(...steps.map((name,i)=>{
      const row=el("span",(i<index?"✓ ":i+1+" · ")+name);
      row.dataset.phase=i<index?"done":i===index?"current":"later";
      return row;
    }));
    next.hidden=!button;next.textContent=button;next.onclick=fn;
  }
  async function task(message,work){
    if(busy)return;
    busy=next.disabled=refresh.disabled=true;issue.hidden=true;
    hint.textContent=message;
    try{await work();}
    catch(err){
      issue.textContent=err.message;issue.hidden=false;
      hint.textContent="请先重新检查状态，不要重复提交。";next.hidden=true;
      if(["WINGET_MISSING","INSTALL_FAILED","INSTALL_UNKNOWN"].includes(err.code)){
        next.hidden=false;next.textContent="从官网下载 ↗";
        next.onclick=()=>window.open(download,"_blank","noopener,noreferrer");
      }
    }finally{busy=next.disabled=refresh.disabled=false;}
  }
  const request=(params={})=>api("ui.development",{op:"contribution",...context,...params});
  async function inspect(){
    $("prForm").hidden=$("contributionFiles").hidden=true;
    const profile=developmentGuide.current();
    if(!profile){
      show(-1,"先连接开发工程","从首页「开发环境」选择或恢复 EScreen 工程，之后回到这里继续。","打开开发环境",()=>{
        panel.close();$("devSettings").click();
      });
      return;
    }
    context={id:profile.id,connection:profile.connection};
    const volume=!!profile.checkout.volume;
    const localWindows=state.system==="win32"&&!profile.connection&&!volume;
    const {stage,...plan}=await request();
    const {login,fork,branch,head,files,count,commits}=plan;
    const account=login?"GitHub 账号："+login+"。":"";
    function submit(action,prompt,extra={}){
      if(!confirm(prompt))return;
      task("正在提交，请勿重复操作…",async()=>{
        const result=await request({action,confirm:true,expected:plan,...extra});
        if(result.stage==="creating"){
          show(2,"正在创建 Fork","请稍后重新检查。未更改当前工程或远程地址。","重新检查",read);
        }else if(result.stage==="done")done(result.number);
        else await inspect();
      });
    }
    function done(number){
      if(!Number.isSafeInteger(number)||number<=0)throw new Error("未能确认 PR 编号。");
      const url="https://github.com/PhageStudioEscreen/escreen/pull/"+number;
      show(6,"已找到合并请求 #"+number,"请在 GitHub 查看审核进度。提交 PR 不代表已合并。","查看 PR ↗",()=>window.open(url,"_blank","noopener,noreferrer"));
    }
    if(files){
      $("contributionFiles").hidden=false;
      $("contributionFiles").querySelector("pre").textContent=commits+" 个提交 · "+count+" 个文件 · "+head+"\n"+files.join("\n")+
        (count>files.length?"\n仅列出前 40 项，请在 VS Code 中核对全部改动。":"");
    }
    switch(stage){
      case "git":
      case "install":{
        const git=stage==="git", label=git?"Git":"GitHub CLI";
        if(volume)return show(0,"在开发容器中安装 "+label,
          "请打开当前工程，在 VS Code 的容器终端按官方说明安装到 ~/.local/bin，然后重新检查。Windows 无需安装。不贡献代码可以跳过。",
          "查看安装方法 ↗",()=>window.open(git?"https://git-scm.com/install/linux":"https://github.com/cli/cli/releases","_blank","noopener,noreferrer"));
        download=git?"https://git-scm.com/install/"+(localWindows?"windows":"linux"):"https://cli.github.com/";
        return show(0,"安装 "+label,(git?"请在保存工程的电脑上安装 Git，用于检查和提交改动。":"GitHub CLI 用于创建个人仓库和提交合并请求。")+"不安装也能继续开发。",
          localWindows?"安装 "+label:"查看安装方法 ↗",()=>localWindows?
            task("正在检查安装结果…",async()=>{if(await install(git?"git":"gh"))await inspect();else hint.textContent="已取消安装。";}):
            window.open(download,"_blank","noopener,noreferrer"));
      }
      case "login":
        return show(1,"在开发电脑上登录 GitHub","与工作台和 Copilot 分别登录。"+(localWindows?
          "按终端提示完成浏览器授权后，返回这里重新检查。":"在 VS Code 的开发机终端执行 gh auth login --hostname github.com --git-protocol https --web，完成后重新检查。"),
          localWindows?"打开 GitHub 登录":"复制登录命令",()=>task("准备登录…",async()=>{
            if(localWindows)await api("ui.development",{op:"ghLogin",...context,confirm:true});
            else await navigator.clipboard.writeText("gh auth login --hostname github.com --git-protocol https --web");
            hint.textContent=localWindows?"请按终端提示登录，完成后重新检查。":"已复制，请粘贴到开发机终端，登录后重新检查。";
          }));
      case "fork":
        return show(2,"创建个人仓库",account+"在你的账号下创建 "+fork+"，不会覆盖本地代码或改写原仓库地址。","创建 Fork",
          ()=>submit("fork","确认将官方 EScreen 仓库 Fork 到 "+fork+"？"));
      case "commit":
      case "edit":
        return show(3,"在 VS Code 中准备提交",account+(stage==="commit"?"工程还有未提交的文件。":"还没有可贡献的新提交。")+
          "在源代码管理里检查差异，只提交本次应用的改动，不要提交密钥或构建产物。完成后重新检查。","打开 VS Code",
          ()=>task("正在打开工程…",async()=>{await api("ui.development",{op:"open",...context});hint.textContent="请在 VS Code 完成提交，再重新检查。";}));
      case "push":
        return show(4,"推送到个人分支",account+"将 "+commits+" 个提交、"+count+" 个文件推送到 "+fork+" 的 "+branch+"。内容将公开，请先核对提交范围。","推送到我的 Fork",
          ()=>submit("push","确认公开推送 "+head.slice(0,12)+" 到 "+fork+":"+branch+"？不会强制覆盖已有分支。"));
      case "pr":
        $("prForm").hidden=false;
        return show(5,"提交合并请求",fork+":"+branch+" → "+plan.upstream+":"+plan.base+"。请说明改动和验证情况。","创建 PR",()=>{
          const title=$("prTitle").value.trim(),body=$("prBody").value.trim();
          if(!title||!body){issue.textContent="请填写 PR 标题和说明。";issue.hidden=false;return;}
          submit("pr","确认向 "+plan.upstream+" 公开提交合并请求？\n"+title,{title,body});
        });
      case "done":return done(plan.number);
      default:throw new Error("无法核对当前贡献步骤，请重新检查。");
    }
  }
  function read(){return task("正在检查工程、GitHub 账号和个人仓库…",inspect);}
  refresh.onclick=read;
  $("contributeOpen").onclick=()=>{
    $("repoPanel").close();
    if(!busy){
      next.hidden=true;heading.textContent="检查贡献条件";
      $("contributionSteps").replaceChildren();
      $("prTitle").value=$("prBody").value="";
    }
    panel.showModal();read();
  };
})();

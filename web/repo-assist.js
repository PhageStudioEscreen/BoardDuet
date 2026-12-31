"use strict";

// Git is controlled in the editor, never by a copy action. Do not interpolate
// remote URLs, paths, branch names, commit subjects, diagnostics or device grants.
const repoAssist=(()=>{
  const panel=$("repoPrompt"), field=$("repoPromptText"), feedback=$("repoCopyHint");
  const prompts={
    commit:["提交改动","只创建本地提交，不上传代码。",
      "请检查本次开发所涉及的已暂存、未暂存和新增文件，查看实际差异，按功能分组，完成必要的测试后创建本地 Git 提交。",
      "只暂存本次任务的文件或代码块。保留其他人的改动和已有暂存内容；同一文件混有其他任务且无法区分时，先向我核对。遵循仓库提交风格，不改写已有提交。",
      "不要推送、创建 PR 或发布。完成后列出提交号、每次提交的内容、测试结果和未提交项。"],
    pr:["发起 PR","PR 可能公开代码。请先核对范围，确认后再由 Copilot 推送并创建或更新 PR。",
      "请帮我把本次开发的提交贡献到 PhageStudioEscreen/escreen。核对官方默认分支、现有提交差异、测试结果、当前 GitHub 账号、个人 Fork 和同一分支已有的 PR。",
      "如缺少 GitHub CLI 或尚未登录，请引导我在工程所在的开发环境中完成配置，不索取令牌。没有本次提交时先说明缺什么，不自动提交工作区里的其他文件。",
      "先用中文列出目标仓库及分支、拟公开的提交和文件、测试结果、标题和说明。如我已明确授权该公开范围请直接执行，否则等我确认公开范围。按需创建个人 Fork，推送到个人功能分支，并创建 PR 或更新已有 PR。不要改写原远端、强推、重复开 PR、合并或发版。返回 PR 链接和检查状态。"],
    sync:["同步官方代码","先比较差异，再保留自己的改动同步。不会直接替你执行更新。",
      "请核对 PhageStudioEscreen/escreen 的官方默认分支，获取并比较官方更新，说明影响、我自己的提交和本地改动。先给出保留工作进度的方案，等我确认后再同步。",
      "干净且能快进时优先快进；有分叉、未提交改动或冲突时先明确如何保留我的工作，不自行覆盖或丢弃。按主工程记录的提交核对 LVGL 和 CherryRB，不追踪子模块最新分支，不覆盖子模块改动。",
      "更新后做相关验证并报告前后提交号、未解决项和恢复办法。不推送、不创建 PR。"]
  };
  function open(kind,context={}){
    $("prIdentity").hidden=kind!=="pr"||$("identityOpen").hidden;
    const [title,note,...task]=prompts[kind];
    const app=context.app;
    const head=context.head;
    $("repoPromptTitle").textContent="交给 Copilot · "+title;
    $("repoPromptHint").textContent=note+"复制后粘贴到同一工程的 VS Code 对话。";
    field.value=[
      "【"+title+"】请在当前 VS Code 打开的 EScreen 工程内操作。"+(context.full?"完整 SDK 工作区中只处理 escreen 子目录。":""),
      "先阅读工程的 AGENTS.md 与相关开发说明，核对当前仓库、分支和实际状态。"+
        (typeof head==="string"&&/^[a-f0-9]{40}$/.test(head)?"工作台上次看到的提交是 "+head.slice(0,12)+"，如有变化请重新核对范围。":"")+
        (kind!=="sync"&&typeof app==="string"&&/^[a-zA-Z0-9_-]{1,64}$/.test(app)?"本次关注 apps/"+app+"/ 及其直接相关的改动。":""),
      ...task,
      "不重置或清理工作区，不提交密钥、凭据、个人配置或编译产物。不修改 SDK 和其他仓库，不操作键盘、不刷机。"
    ].join("\n\n");
    feedback.textContent="";panel.showModal();
  }
  for(const button of $("repoShortcuts").querySelectorAll("button")){
    button.onclick=()=>open(button.dataset.repoPrompt,{app:appWorkspace.selected});
  }
  field.oninput=()=>feedback.textContent="";
  $("repoCopy").onclick=async()=>{
    const text=field.value;
    if(!text.trim())return;
    try{
      await navigator.clipboard.writeText(text);
      if(panel.open&&text===field.value)feedback.textContent="已复制。请在 VS Code 内置 Copilot 中粘贴并发送。";
    }catch{
      field.focus();field.select();feedback.textContent="已选中提示词，请按 Ctrl+C 或 ⌘C 复制。";
    }
  };
  return {open};
})();

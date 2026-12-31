"use strict";

// Only the confirmation button changes a setting. Each visit lists one directory
// on the source machine, which may be different from the browser's machine.
{
  const picker=$("folderPicker"), trail=$("folderTrail"), list=$("folderList");
  const filter=$("folderFilter"), hidden=$("folderHidden"), drive=$("folderDrive");
  const info=$("folderInfo"), choose=$("chooseFolder"), up=$("folderUp");
  let current=null, field=null, server=null, provider="", revision=0, projectConnection="";
  new ResizeObserver(()=>{trail.scrollLeft=trail.scrollWidth;}).observe(trail);

  function showFolders(){
    if(!current)return;
    const query=filter.value.toLowerCase();
    const names=current.folders.filter(name=>(hidden.checked||!name.startsWith("."))&&
      name.toLowerCase().includes(query));
    list.replaceChildren();
    list.scrollTop=0;
    const prefix=current.path.endsWith(current.separator)?current.path:current.path+current.separator;
    // Keep large build trees searchable without creating thousands of SVGs at once.
    let offset=0;
    function appendBatch(){
      const batch=names.slice(offset,offset+150);
      for(const name of batch){
        const row=el("button");
        row.title=name;
        row.append(icon("folder"),el("span",name),icon("chevron"));
        row.onclick=()=>visit(prefix+name);
        list.append(row);
      }
      offset+=batch.length;
      if(offset<names.length){
        const more=el("button","显示更多文件夹","link");
        more.onclick=()=>{more.remove();appendBatch();};
        list.append(more);
      }
    }
    appendBatch();
    if(!names.length)list.append(el("p",query?"没有匹配的文件夹":"当前目录没有可见的子文件夹"));
    const found=current.parameter&&(!field||field.name==="source");
    info.className=found?"found":"";
    info.textContent=found?"发现分区表 · "+current.parameter:names.length+" 个文件夹";
    if(field===$("flowFolder")){
      const looksLikeProject=["apps","tools"].every(dir=>current.folders.includes(dir));
      info.className=looksLikeProject?"found":"";
      info.textContent=looksLikeProject?"这里有 apps 和 tools。若与 VS Code 打开的是同一目录，点「选择此目录」。":
        "逐层打开文件夹，找到同时包含 apps 和 tools 的 EScreen 项目目录。";
    }
  }

  function showLocation(){
    trail.replaceChildren();
    trail.title=current.path;
    for(const part of current.trail){
      const button=el("button",part.name==="/"?"根目录":part.name,"link");
      button.title=part.path;
      button.onclick=()=>visit(part.path);
      if(trail.childElementCount)trail.append(icon("chevron"));
      trail.append(button);
    }
    trail.lastElementChild.setAttribute("aria-current","location");
    trail.scrollLeft=trail.scrollWidth;
    drive.hidden=!current.drives?.length;
    if(!drive.hidden){
      drive.replaceChildren(...current.drives.map(name=>new Option(name,name)));
      drive.value=current.trail[0].path;
    }
    up.disabled=current.trail.length<2;
  }

  async function visit(folder){
    const id=++revision;
    choose.disabled=up.disabled=filter.disabled=hidden.disabled=true;
    list.setAttribute("aria-busy","true");
    list.replaceChildren(el("p","正在读取目录…"));
    info.textContent="";info.className="";
    try{
      const result=server?await api("firmware.browse",{provider,server,folder}):await api("flash.browse",{folder});
      if(id!==revision||!picker.open)return;
      current=result;
      filter.value="";
      showLocation();
      showFolders();
      choose.disabled=filter.disabled=hidden.disabled=false;
    }catch(err){
      if(id!==revision||!picker.open)return;
      list.replaceChildren(el("p",err.message,"error"));
      info.textContent=folder;
      if(current){
        showLocation();
        const back=el("button","返回上一目录","link");
        back.onclick=()=>visit(current.path);
        list.append(back);
      }
    }finally{
      if(id===revision)list.removeAttribute("aria-busy");
    }
  }

  function openPicker(input=null){
    field=input;
    const sim=field===$("simFolder");
    const dev=field===$("devFolder")||field===$("devReleaseFolder");
    const project=dev&&!!field.dataset.connection||field===$("projectFolder")||field===$("flowFolder")||sim&&!!$("simHost").value;
    projectConnection=project?directory.program_link.connection:"";
    const saved=directory?.saved;
    server=project?[saved.host,saved.port,saved.fingerprint]:
      !field&&firmwarePanel.useSftp()?firmwarePanel.source().server:null;
    provider=project?"station":server?firmwarePanel.source().provider:"";
    current=null;
    filter.value="";hidden.checked=false;drive.hidden=true;
    trail.replaceChildren();trail.title="";
    $("folderTitle").textContent=project||sim?"选择 EScreen 工程":field&&field.name!=="source"?"选择工具目录":"选择固件目录";
    if(dev)$("folderTitle").textContent=field===$("devReleaseFolder")?"选择工程存放位置":"选择完整 SDK 存放位置";
    if(field===$("devEditor"))$("folderTitle").textContent="选择 VS Code 安装目录";
    $("folderOrigin").title=$("folderOrigin").textContent=server?"编译服务器 · "+server[0]:station?"Linux 服务器":"本机目录";
    choose.textContent=field?"选择此目录":"选择并扫描";
    picker.showModal();
    visit(field?field.value:server?firmwarePanel.source().folder:cfg.source||"");
  }

  $("devPick").onclick=$("devReleasePick").onclick=event=>{
    const field=$(event.currentTarget.id==="devPick"?"devFolder":"devReleaseFolder");
    if(field.dataset.connection&&field.dataset.connection!==directory?.program_link?.connection)return notify("请先重新连接开发机。");
    openPicker(field);
  };
  $("devEditorPick").onclick=()=>openPicker($("devEditor"));
  $("folderHome").onclick=()=>visit("");
  up.onclick=()=>visit(current.trail.at(-2).path);
  drive.onchange=()=>visit(drive.value);
  filter.oninput=hidden.onchange=showFolders;
  $("changeSource").onclick=()=>openPicker();
  $("simPick").onclick=()=>openPicker($("simFolder"));
  $("pickProject").onclick=()=>{
    if(directory?.program_link?.direct)openPicker($("projectFolder"));
  };
  $("flowPick").onclick=()=>{
    if(directory?.program_link?.direct)openPicker($("flowFolder"));
  };
  for(const button of document.querySelectorAll("[data-folder]")){
    button.onclick=()=>openPicker(form[button.dataset.folder]);
  }
  picker.onclose=()=>{if(!picker.open){++revision;current=null;}};
  picker.oncancel=e=>{if(picker.inert)e.preventDefault();};
  choose.onclick=async()=>{
    const path=current.path;
    if(field){
      if(projectConnection&&projectConnection!==directory?.program_link?.connection){
        picker.close();notify("编译机已重新连接，请重新选择工程。");return;
      }
      field.value=path;
      if(field===$("flowFolder"))$("flowManual").open=false;
      if(projectConnection||field===$("simFolder")||field===$("devEditor")||field===$("devFolder")||field===$("devReleaseFolder"))field.dispatchEvent(new Event("input"));
      picker.close();
      return;
    }
    if(server){
      if(!firmwarePanel.online()||provider!==firmwarePanel.source().provider||JSON.stringify(server)!==JSON.stringify(firmwarePanel.source().server)){
        picker.close();
        notify("编译服务器连接已改变，请重新选择目录。");
        return;
      }
      picker.close();
      firmwarePanel.selectRemoteFolder(path);
      return;
    }
    picker.inert=true;
    try{
      const changed=path!==cfg.source;
      if(changed)cfg=await api("config.set",{source:path});
      picker.close();
      firmwarePanel.reloadFolder(changed);
    }catch(err){
      info.className="error";info.textContent=err.message;
    }finally{picker.inert=false;}
  };
}

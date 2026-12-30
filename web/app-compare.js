"use strict";

// Look up each side by the same immutable app ID. Viewing a comparison must
// never select an editing target, submit a deployment, or need write access.
const appCompare=(()=>{
  const dialog=$("appCompare"), note=$("compareNote"), table=$("compareTable");
  const rows=$("compareRows"), jump=$("compareJump"), refresh=$("compareRefresh");
  const fields=[
    ["version","应用版本"],["core","pgs_core"],["author","作者"],
    ["name","中文名称"],["name_en","英文名称"],["description","中文简介"],["description_en","英文简介"]
  ];
  let route=null, target=null, serial=0;
  function sync(next,selected){
    route=next&&!next.manual&&deviceApps.available()?next:null;
    $("deviceApps").classList.toggle("canCompare",!!route);
    $("treeCompare").hidden=!route||!selected||selected==="menu";
    if(!dialog.open)return;
    if(!route||target?.key!==route.key||target.adb!==cfg.adb||target.board!==cfg.board){
      dialog.close();return;
    }
    if(deviceApps.ready()!==target.online)read();
  }
  function showCell(row,field,value){
    const isVersion=field==="version"||field==="core";
    const cell=el("td",!value?"—":isVersion?"v"+value:value);
    if(isVersion&&value?.endsWith("-dev"))cell.append(el("small","开发版"));
    row.append(cell);
  }
  async function read(){
    const item=target;
    if(!item||route?.key!==item.key)return;
    const check=++serial;
    const valid=()=>dialog.open&&target===item&&check===serial&&route?.key===item.key&&
      cfg.adb===item.adb&&cfg.board===item.board&&!guest&&!station&&!changing&&!lost&&!stopped;
    item.online=deviceApps.ready();
    jump.hidden=table.hidden=refresh.disabled=true;
    rows.replaceChildren();
    note.textContent="正在核对工程和实机上的应用…";
    const {connection,grant,project,development}=route;
    let left,right,projectIssue="",deviceIssue="";
    try{
      const result=await api("ui.apps",{connection,grant,project,development,detail:item.id});
      if(!valid())return;
      left=result.info;
      if(!result.present)projectIssue=result.reserved?"工程目录不可用":"当前工程中没有此应用";
      else if(!left)projectIssue="应用清单未完成或无法读取";
    }catch{projectIssue="工程信息读取失败，请刷新或检查编译机连接";}
    if(!valid())return;
    if(!deviceApps.ready())deviceIssue="实机暂不可用";
    else{
      try{
        const result=await deviceApps.readInventory();
        right=result.items.find(row=>row.app===item.id);
        if(!right)deviceIssue=result.skipped?"部分实机应用未能核对":"实机尚未安装此应用";
        else if(result.legacy)deviceIssue="当前屏幕仅支持基础信息";
      }catch(err){
        deviceIssue=err.code==="DEVICE_BUSY"?"实机正忙，请稍后刷新":"实机信息读取失败，请检查设备连接";
      }
    }
    if(!valid())return;
    if(!deviceApps.ready()){right=null;deviceIssue="实机暂不可用";}
    let differences=0;
    for(const [field,label] of fields){
      const a=left?.[field], b=right?.[field];
      if(!a&&!b)continue;
      const row=el("tr"), heading=el("th",label);
      heading.scope="row";row.append(heading);
      if(left&&right&&a!==b){row.className="different";differences++;}
      showCell(row,field,a);showCell(row,field,b);rows.append(row);
    }
    table.hidden=!rows.children.length;
    const issue=[projectIssue,deviceIssue].filter(Boolean).join("；");
    const status=issue||(differences?"有 "+differences+" 项信息不同":"可对照的信息一致，不代表程序内容相同");
    note.textContent=[left?.name||right?.name||"应用",status,right?"实机来源："+deviceApps.source(right):"",
      right?.original?"正式版备份 v"+right.original.version+"（"+deviceApps.source(right.original)+"）":""].filter(Boolean).join(" · ");
    refresh.disabled=false;
    jump.hidden=item.from==="project"?!right:!left;
    jump.textContent=item.from==="project"?"查看实机应用":"定位到工程";
  }
  function open(id,from){
    if(!route||!id||id==="menu"||dialog.open)return;
    target={key:route.key,board:cfg.board,adb:cfg.adb,id,from};
    dialog.showModal();read();
  }
  refresh.onclick=read;
  jump.onclick=()=>{
    if(!target||target.key!==route?.key||jump.hidden)return;
    const {key,id,from}=target;
    dialog.close();
    appWorkspace.locate(key,id,from==="project"?"device":"project");
  };
  dialog.onclose=()=>{if(!dialog.open){++serial;target=null;}};
  return {sync,open};
})();

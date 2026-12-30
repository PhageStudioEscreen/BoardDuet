"use strict";

// One live project, one existing app. A request for a new app has no
// identity until Copilot has created a real folder in the checkout.
const appWorkspace=(()=>{
  const rail=$("appRail"), picker=$("appPicker"), root=$("treeRoot"), nodes=$("appNodes");
  const details=$("treeDetails"), simulate=$("treeSim"), launch=$("treeDevice"), feedback=$("treeFeedback");
  const rows=()=>Array.from(nodes.querySelectorAll(":scope > [data-id]"));
  const name=$("appNameInput"), keyName="bd-app-workspace";
  const desktop=matchMedia("(min-width:1150px)");
  let route=null, apps=new Map(), selected="", generation=0, loading=false, failure="";
  let mode="", listener=null, showHome=false;
  let expanded=false, metadata={}, runnable=new Set();
  let preferDevice=false, physical=false, deviceAvailable=false;
  const title=(id,name,i)=>name&&name!==id?name:"未命名应用 "+(i+1);

  function read(){
    if(mode==="develop")return {create:true,name:name.value.trim()};
    if(mode==="revise"&&selected&&apps.has(selected))return {create:false,id:selected,name:apps.get(selected)};
    return null;
  }
  function paint(){
    const active=apps.has(selected), title=active?apps.get(selected):"选择应用";
    appActions.sync(route,selected,active);
    showHome=homeView.active;
    const choosing=picker.open&&$("handoffDialog").open;
    deviceAvailable=deviceApps.available();
    physical=deviceAvailable&&!choosing&&(!route||preferDevice);
    // CSS swaps the rail and picker trigger in the same layout pass as
    // the preview. A delayed media-query event must not resize a click.
    const offered=!!(route||deviceAvailable)&&showHome&&!station;
    rail.hidden=!offered&&!picker.open;
    $("workspaceSwitch").hidden=!offered;
    $("workspaceHeading").textContent=physical&&!route?"实机应用":"应用工作区";
    $("appPickerHeading").textContent=physical?"实机应用":"选择一个应用";
    $("appSources").hidden=choosing||!deviceAvailable||!route;
    $("projectSource").setAttribute("aria-pressed",String(!physical));
    $("deviceSource").setAttribute("aria-pressed",String(physical));
    $("deviceApps").hidden=!physical;
    $("appTree").hidden=physical;
    $("workspaceSummary").textContent=physical?"实机应用":active?"当前应用 · "+title:"应用工作区";
    $("homeGoals").querySelector("h2").textContent=active?"当前应用 · "+title:"开发你的屏幕应用";
    $("homeGoals").querySelector("p").textContent=active?"点「继续开发」，告诉 Copilot 这个应用要怎么改。":
      route?"从应用树中选一个应用，或直接新建应用。":"写下新应用的想法，或接入工程后继续开发已有应用。";
    $("switchLabel").textContent=physical?"查看应用 ›":active?"切换应用 ›":"选择应用 ›";
    $("treeContinue").disabled=!active||loading;
    $("treeContinue").hidden=$("treeNew").hidden=choosing||physical;
    $("workspaceRefresh").hidden=!physical&&(!route||!!route.manual);
    $("workspaceRefresh").disabled=!physical&&loading;
    $("appCount").textContent=String(apps.size);
    $("treeStatus").textContent=loading?"正在读取应用…":failure||(!route?"先接入 EScreen 工程，或在模拟器中选择工程。":
      !apps.size?"未发现应用，可以先新建一个。":"");
    $("treeStatus").hidden=physical||!$("treeStatus").textContent;
    details.hidden=true;
    for(const node of rows()){
      const chosen=node.dataset.id===selected, open=chosen&&expanded&&!choosing;
      node.setAttribute("aria-selected",String(chosen));
      node.setAttribute("aria-expanded",String(open));
      node.tabIndex=chosen?0:-1;
      if(open){
        node.setAttribute("aria-controls",details.id);
        if(node.nextElementSibling!==details)node.after(details);
        details.hidden=false;
      }else node.removeAttribute("aria-controls");
    }
    $("workspaceTarget").hidden=$("workspaceStatus").hidden=!["develop","revise"].includes(mode);
    $("workspaceExisting").hidden=mode!=="revise";
    $("workspaceNew").hidden=mode!=="develop";
    $("pickApp").firstElementChild.textContent=title;
    $("workspaceStatus").textContent=mode==="develop"?"只写需求就可以。Copilot 会生成中英文名称，并检查新应用是否重名。":
      loading?"正在读取应用…":failure||(!route?"请先接入工程，或在模拟器中选择工程。":active?
      "本次只修改选中的应用。":"请选择要继续开发的应用。");
    updateDetails();
  }
  function updateDetails(){
    const visible=!rail.hidden&&(desktop.matches||picker.open);
    appCompare.sync(route,selected);
    deviceApps.sync(physical&&visible&&showHome);
    if(physical||!visible)return;
    if(!expanded||details.hidden||rail.hidden||nodes.hidden||!route||!apps.has(selected))return;
    const meta=metadata[selected]||{};
    const device=route.development?{label:"未核对",hint:"开发与模拟不需要键盘。安装前请核对设备权限、工程和开发签名。"}:route.manual?{label:"未接入",hint:"当前仅模拟。接入开发项目后可在实机启动。"}:
      deploymentPanel?.workspace(route.key,selected)||{label:"不可用"};
    if(device.readOnly&&deviceAvailable&&!loading)Object.assign(device,deviceApps.installed(selected));
    const differs=!!(device.version&&meta.version&&device.version!==meta.version);
    $("treeVersion").textContent=meta.version?"v"+meta.version:"—";
    $("treeAuthor").textContent=meta.author||"—";
    $("treeInstalled").textContent=device.label;
    $("treeInstalled").dataset.different=String(differs);
    simulate.disabled=loading||!runnable.has(selected);
    launch.disabled=loading||!device.pick;
    launch.lastElementChild.textContent=device.running?"已在实机运行":"在实机上启动";
    const action=appActions.update(route,selected,apps.get(selected),meta,device,loading);
    const hint=loading?"":action.hint||device.hint||(differs?"工程与实机版本不同。":
      !runnable.has(selected)?"模拟入口尚未就绪。":"");
    if(feedback.textContent!==hint)feedback.textContent=hint;
    feedback.hidden=!hint;
    feedback.classList.toggle("error",!!(action.error||device.error));
    if(!loading&&device.probe&&!document.hidden)deploymentPanel.inspect(route.key,selected);
  }
  function reveal(){
    const row=nodes.querySelector('[aria-selected="true"]');
    if(!row||rail.hidden||nodes.hidden)return;
    const box=$("appTree"), bottom=details.hidden?row:details;
    const start=row.getBoundingClientRect().top, end=bottom.getBoundingClientRect().bottom;
    const bounds=box.getBoundingClientRect();
    if(start<bounds.top||end-start>box.clientHeight)box.scrollTop+=start-bounds.top;
    else if(end>bounds.bottom)box.scrollTop+=end-bounds.bottom;
  }
  function select(id,open=false){
    if(!apps.has(id))return;
    const changed=selected!==id;
    if(open)deploymentPanel?.invalidate();
    if(changed||open)expanded=open;
    selected=id;
    if(route&&!route.manual)sessionStorage.setItem(keyName,JSON.stringify({key:route.selectionKey||route.key,id}));
    paint();
    if(open)reveal();
    if(changed){
      window.simulator?.selectApp(id);
      listener?.("select");
    }
  }
  function expand(open){
    root.setAttribute("aria-expanded",String(open));
    nodes.hidden=!open;
    if(open)updateDetails();
  }
  function draw(){
    nodes.replaceChildren();
    for(const [id,title] of apps){
      const row=el("button");
      row.type="button";row.setAttribute("role","treeitem");row.dataset.id=id;
      row.append(icon("folder"),el("span",title),icon("chevron"));
      row.title=title;
      row.onclick=()=>{
        if(picker.open&&$("handoffDialog").open){
          select(id);
          picker.close();
        }else if(selected===id&&expanded){
          expanded=false;paint();
        }else select(id,true);
      };
      row.ondblclick=()=>{if(!$("handoffDialog").open)continueDevelopment();};
      nodes.append(row);
    }
    nodes.append(details);
    paint();
    if(expanded)reveal();
  }
  async function refresh(){
    if(!route||loading)return;
    const rev=++generation,{connection,grant,project,development}=route;
    loading=true;failure="";paint();
    try{
      const data=route.manual||await api("ui.apps",{connection,grant,project,development});
      if(rev!==generation)return;
      apps=new Map(Object.entries(data.apps).map(([id,name],i)=>[id,title(id,name,i)]));
      metadata=data.metadata||{};
      runnable=new Set(data.runnable||apps.keys());
      if(!apps.has(selected)){selected="";expanded=false;}
    }catch(err){
      if(rev!==generation)return;
      failure=err.code==="CHECK_BUSY"?"工程正在检查，请稍后刷新。":"应用列表读取失败，请刷新或核对项目连接。";
      apps.clear();
    }finally{
      if(rev===generation){
        loading=false;draw();listener?.("loaded");
      }
    }
  }
  function sync(){
    const next=!guest&&!station&&state.simulator?window.simulator?.workspaceRoute():null;
    if(next?.key!==route?.key){
      ++generation;route=next;apps.clear();selected="";failure="";loading=false;
      expanded=false;metadata={};runnable.clear();
      if(picker.open&&(!physical||!deviceApps.available()))picker.close();
      listener?.("stale");
      if(route&&!route.manual){
        try{
          const saved=JSON.parse(sessionStorage.getItem(keyName));
          if(saved?.key===(route.selectionKey||route.key)&&!saved.create&&typeof saved.id==="string")selected=saved.id;
        }catch{}
      }
      draw();expand(true);
      if(route)refresh();
    }else if(next?.manual&&next!==route){
      route=next;refresh();
    }else if(showHome!==homeView.active||deviceAvailable!==deviceApps.available())paint();
    else updateDetails();
  }
  function browse(){
    if(picker.open)return;
    picker.append(rail);picker.showModal();expand(true);paint();
    if(physical){$("workspaceRefresh").focus();return;}
    (nodes.querySelector('[aria-selected=true]')||root).focus();
    if(expanded)reveal();
    if(!apps.size)refresh();
  }
  picker.onclose=()=>{if(!picker.open){$("deviceHome").before(rail);paint();}};
  $("treeRootRow").onclick=()=>expand(nodes.hidden);
  root.onkeydown=e=>{
    if(details.contains(e.target))return;
    if(e.target===root&&["Enter"," "].includes(e.key)){
      e.preventDefault();expand(nodes.hidden);return;
    }
    if(!["ArrowUp","ArrowDown","ArrowRight","ArrowLeft","Home","End"].includes(e.key))return;
    e.preventDefault();
    if(e.key==="ArrowLeft"){
      if(e.target!==root&&e.target.dataset.id===selected&&expanded){expanded=false;paint();return;}
      if(e.target===root)expand(false);
      root.focus();return;
    }
    if(e.key==="ArrowRight"){
      if(e.target===root){expand(true);rows()[0]?.focus();}
      else if(!$("handoffDialog").open)select(e.target.dataset.id,true);
      return;
    }
    const items=nodes.hidden?[root]:[root,...rows()];
    const i=e.key==="Home"?0:e.key==="End"?items.length-1:items.indexOf(e.target)+(e.key==="ArrowUp"?-1:1);
    items[Math.max(0,Math.min(items.length-1,i))].focus();
  };
  $("workspaceRefresh").onclick=()=>{
    if(physical)return deviceApps.refresh();
    deploymentPanel?.invalidate(true);refresh();
  };
  $("deviceSource").onclick=()=>{preferDevice=true;paint();};
  $("projectSource").onclick=()=>{preferDevice=false;paint();if(expanded)reveal();};
  $("treeCompare").onclick=()=>appCompare.open(selected,"project");
  $("deviceApps").addEventListener("click",()=>{preferDevice=true;});
  $("workspaceSwitch").onclick=()=>{if(physical)preferDevice=true;browse();};
  $("pickApp").onclick=browse;
  $("treeNew").onclick=()=>{if(picker.open)picker.close();diagnostics.handoff("develop");};
  function continueDevelopment(){
    if(picker.open)picker.close();
    diagnostics.handoff("revise");
  }
  $("treeContinue").onclick=continueDevelopment;
  simulate.onclick=()=>{
    if(!route||loading||!runnable.has(selected))return;
    if(picker.open)picker.close();
    window.simulator.launch(route.key,selected);
  };
  launch.onclick=()=>{
    if(!route||loading||route.manual||launch.disabled)return;
    if(picker.open)picker.close();
    deploymentPanel?.launchInstalled(route.key,selected);
  };
  desktop.addEventListener("change",paint);
  const resize=new ResizeObserver(()=>{if(expanded&&!details.hidden)reveal();});
  resize.observe($("appTree"));
  resize.observe(details);
  name.oninput=()=>listener?.("input");
  function setMode(goal){
    mode=goal;name.value="";paint();
  }
  function begin(goal,callback){
    sync();listener=callback;setMode(goal);
  }
  function end(created){
    listener=null;mode="";name.value="";
    if(created){
      selected="";expanded=false;
      sessionStorage.removeItem(keyName);
      paint();
    }
  }
  async function useSim(app){
    if(listener)return;
    sync();
    const key=route?.key;
    if(!apps.has(app))await refresh();
    if(!listener&&key===route?.key)select(app);
  }
  async function locate(key,id,source){
    if(!route||route.key!==key||listener)return;
    if(source==="project"){
      await refresh();
      if(route?.key!==key||!apps.has(id))return notify("工程已变化，请刷新应用列表。");
      preferDevice=false;expand(true);select(id,true);
      nodes.querySelector('[aria-selected="true"]')?.focus({preventScroll:true});
    }else{
      preferDevice=true;paint();
      await deviceApps.locate(id);
    }
  }
  return {begin,end,read,setMode,sync,useSim,browse,paint,title,updateDetails,refresh,locate,
    displayName:id=>apps.get(id)||"所选应用",
    get key(){return route?.key;},
    get selected(){return apps.has(selected)?selected:"";}};
})();

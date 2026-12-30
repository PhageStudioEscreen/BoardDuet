"use strict";

// One review shared by the setup guide and development settings. Never accept
// a key from form input; the host re-reads it on the original authenticated route.
export function developerPanel(render){
  let current=null, request=0;
  const hosts=[$("pgsSigning"),$("flowSigning")];
  const trusted=()=>current?.data?.state==="trusted"&&!current.data.changed;
  const ready=()=>!current||trusted();
  function clear(){
    current=null;++request;
    for(const host of hosts){host.hidden=true;host.replaceChildren();}
  }
  function status(){
    if(!current)return null;
    const {busy,error,data}=current;
    if(busy)return {title:"正在核对开发签名",action:"核对中…",run:null};
    if(error)return {title:"开发签名还没就绪",action:"重新核对",run:()=>load()};
    if(data.state==="disabled"||data.state==="legacy")return {
      title:data.state==="disabled"?"开发签名已停用":"此签名仅限旧应用",action:"重新核对",run:()=>load()};
    return {title:data.changed?"开发账户的公钥已变化":trusted()?"已信任开发签名":"确认开发签名",
      action:data.changed?"核对并信任新签名":trusted()?"添加所选应用":"信任开发签名",run:approve};
  }
  function choices(card,field,title){
    const {data,picked}=current, values=data[field];
    if(!values.length)return;
    const system=field==="system";
    const block=el("details");
    block.open=!system&&!trusted();
    const summary=el("summary");
    const items=el("div","","developerApps");
    function update(){
      summary.textContent=title+" · 已选 "+picked[field].size+" / "+values.length;
    }
    for(const id of values){
      const label=el("label"), input=el("input");
      input.type="checkbox";input.value=id;input.checked=picked[field].has(id);
      input.onchange=()=>{
        if(input.checked)picked[field].add(id);else picked[field].delete(id);
        update();
        for(const other of hosts)if(!other.contains(card))paint(other);
        const save=card.querySelector(".primary");
        if(save&&trusted())save.disabled=!picked.apps.size&&!picked.system.size;
      };
      label.append(input,el("span",id));items.append(label);
    }
    update();block.append(summary,items);card.append(block);
  }
  function paint(host){
    host.replaceChildren();host.hidden=!current;
    if(!current)return;
    const {data,busy,error,picked}=current, guide=host===hosts[1], info=status();
    const card=el("section","","linkState developerCard"+(data?.changed||error?" warn":""));
    host.append(card);
    if(!guide)card.append(el("strong",info.title));
    if(busy)card.append(el("span","正在核对编译账户和键盘屏幕，请稍候…"));
    else if(error)card.append(el("span",error));
    else{
      if(data.changed)card.append(el("span","原公钥指纹"),el("code",data.previous));
      card.append(el("span",current.user+" · 开发公钥 SHA-256"),el("code",data.fingerprint));
      if(data.state==="disabled")card.append(el("span","此来源已在设备端停用。请先核对来源，不会自动启用。"));
      else if(data.state==="legacy")card.append(el("span","旧版单应用签名不会自动扩大权限，请使用账户开发密钥。"));
      else{
        card.append(el("span",trusted()?"可安装此账户的新应用并更新同一来源的应用。":
          "允许此账户在这块屏幕上安装新应用并更新自己的应用。私钥只留在编译机，系统桌面不在授权范围内。"));
        if(data.granted.length)card.append(el("span","已单独授权："+data.granted.join("、")));
        choices(card,"apps","允许更新其他来源的已装应用");
        choices(card,"system","按需允许更新内置应用");
      }
    }
    if(!guide&&!busy){
      const row=el("div","","row");
      if(info.run===approve&&(!trusted()||data.apps.length||data.system.length)){
        const btn=el("button",info.action,"primary");
        btn.disabled=trusted()&&!picked.apps.size&&!picked.system.size;
        btn.onclick=approve;row.append(btn);
      }
      if(trusted()&&state.github_login){
        if(data.associated)row.append(el("span","已关联 @"+state.github_login));
        else{
          const link=el("button","关联 GitHub 账号","link");
          link.onclick=()=>{
            if(confirm("将已核对的编译公钥指纹关联到 @"+state.github_login+"？\n"+data.fingerprint+
              "\n只在本机记录关联，不导出私钥或更改键盘信任。"))load(null,data.fingerprint);
          };
          row.append(link);
        }
      }
      const retry=el("button","重新核对","link");
      retry.onclick=()=>load();row.append(retry);card.append(row);
    }
  }
  async function approve(){
    if(!current||current.busy||!current.data)return;
    const {data,picked}=current;
    if(data.changed&&!confirm("开发签名与上次不同。请确认这是你更换的密钥。继续会添加新信任，不会删除旧签名。"))return;
    await load({fingerprint:data.fingerprint,revision:data.revision,previous:data.previous,
      apps:[...picked.apps],system:[...picked.system]});
  }
  async function load(confirm,associate){
    const state=current, token=++request;
    state.busy=true;state.error="";
    hosts.forEach(paint);render();
    try{
      const data=await api("pgs.signing",{...state.route,...(confirm?{confirm}:{}),...(associate?{associate}:{})});
      if(token!==request)return;
      state.data=data;state.checked=Date.now();
      state.picked={apps:new Set(),system:new Set()};
      if(confirm)notify("开发签名已保存到键盘屏幕。");
      if(associate)notify("已在本机关联编译公钥与 GitHub 账号。");
    }catch(err){
      if(token!==request)return;
      state.data=null;state.error=err.message||"无法读取签名，请重新核对。";
    }finally{
      if(token===request){
        state.busy=false;hosts.forEach(paint);render();
      }
    }
  }
  function inspect(view,last,manual){
    const {source,connection,board,account,runner,id}=view;
    if(!last?.deploy||station||guest||!(account.direct&&runner.remembered||
       source.id==="local"&&board.id==="local"))return clear();
    if(!last.signing){
      clear();
      hosts[0].hidden=false;
      hosts[0].append(el("p","当前项目尚不支持开发签名核对。请更新编译机上的 EScreen 工具，再检查设备。","policyNote"));
      return;
    }
    if(current?.busy||current?.id===id&&!manual&&!current.error&&
       (!trusted()||$("pgsDialog").open||Date.now()-current.checked<600000))return;
    current={id,user:account.user,route:{compiler:source.id,connection,board:board.board,target:board.id,
      grant:account.id,project:runner.id}};
    load();
  }
  function access(app){
    if(!trusted()||current.busy)return null;
    const {data}=current;
    const field=data.system.includes(app)?"system":data.apps.includes(app)?"apps":"";
    return {field,fingerprint:data.fingerprint,revision:data.revision};
  }
  async function allowApp(app,review){
    const item=access(app);
    if(!item?.field||JSON.stringify(item)!==JSON.stringify(review))return false;
    const {fingerprint,revision,previous}=current.data;
    await load({fingerprint,revision,previous,apps:[],system:[],[item.field]:[app]});
    return trusted()&&current.data.fingerprint===fingerprint&&current.data.granted.includes(app);
  }
  function summary(view){
    if(!view?.connected||!current?.data||current.busy||current.id!==view.id)return null;
    return {user:current.user,fingerprint:current.data.fingerprint,trusted:trusted(),associated:current.data.associated};
  }
  return {clear,inspect,ready,status,access,allowApp,summary,busy:()=>!!current?.busy};
}

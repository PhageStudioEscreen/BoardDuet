"use strict";

// The keyboard owns the history and schedule. The browser never receives file data.
window.backupCenterUI=(()=>{
  const panel=$("backupCenter"),body=$("backupContent"),buttons=$("backupButtons"),message=$("backupMessage");
  const names={system:"显示、声音与电池",clock:"时区与时间格式",proxy:"网络代理",wifi:"Wi-Fi（含密码）",
    sources:"软件源与开发者信任","app.menu":"桌面布局","app.keyboard":"键盘主题选择","app.nes":"NES 游戏选择",
    "app.pomodoro":"番茄钟","app.quota":"额度表偏好","app.flappybird":"飞鸟","app.sushi":"寿司","app.helloworld":"HelloWorld",saves:"NES 游戏存档"};
  const label=key=>names[key]||(key?.startsWith("save:")?"NES · "+key.slice(5):"配置");
  const kinds={manual:"手动",auto:"自动",undo:"恢复前",damaged:"无法校验"};
  const when=seconds=>seconds?new Date(seconds*1000).toLocaleString("zh-CN",{hour12:false}):"尚无记录";
  const size=n=>n<1024?n+" B":n<1048576?Math.ceil(n/1024)+" KiB":(n/1048576).toFixed(1)+" MiB";
  const rowName=r=>r.name||kinds[r.kind]+"备份";
  const two=n=>String(n).padStart(2,"0");
  const time=m=>two(Math.floor(m/60))+":"+two(m%60);
  let binding="",epoch=0,busy=false,policy=null,groups=[],queued=false;
  function allowed(){return !guest&&!station&&state.firmware_settings&&!stopped;}
  function device(){return JSON.stringify([cfg.board,cfg.adb]);}
  function refresh(){
    $("backupSettings").hidden=!allowed();
    if($("backupFlash"))$("backupFlash").hidden=!allowed();
    if(panel.open&&(!allowed()||device()!==binding)){panel.close();notify("设备已变化，请重新打开备份与恢复。");}
  }
  function note(text,error=false){message.className=error?"error":"";message.textContent=text;}
  function page(title){
    $("backupTitle").textContent=title;
    body.replaceChildren();buttons.replaceChildren();note("");panel.scrollTop=0;
  }
  function btn(title,fn,css=""){
    const b=el("button",title,css);b.type="button";b.onclick=fn;return b;
  }
  function line(title,sub,...actions){
    const item=el("div","","resourceLine"),info=el("div");
    info.append(el("strong",title),el("p",sub));item.append(info,...actions);return item;
  }
  function check(text,value,selected){
    const box=el("label","","check"),input=el("input");input.type="checkbox";input.checked=selected;input.value=value;
    box.append(input,el("span",text));return box;
  }
  function back(){buttons.append(btn("返回列表",()=>list()));}
  async function perform(op,params,stage,success){
    if(busy||!panel.open||!allowed()||device()!==binding)return;
    if(!cfg.adb){note("请先绑定键盘并确认 ADB 在线。",true);return;}
    const seq=++epoch;
    busy=body.inert=buttons.inert=$("backupRefresh").disabled=true;
    note(stage);
    let reply;
    try{reply=await api("ui.backups",{adb:cfg.adb,op,...params});}
    catch(err){if(seq===epoch&&panel.open)note(err.message,true);return;}
    finally{if(seq===epoch)busy=body.inert=buttons.inert=$("backupRefresh").disabled=false;}
    if(seq===epoch&&panel.open&&allowed()&&binding===device())success(reply);
  }
  function list(text="",before=""){
    perform("list",{before},"正在读取键盘备份…",data=>{
      page("备份与恢复");note(text);policy=data.schedule;groups=data.groups;
      const r=data.restore;
      queued=["queued","applying"].includes(r.status);
      if(queued){
        const job=line("待恢复 · "+label(r.key),"请退出应用后重启键盘。启动时会先核对配置是否变化。");
        if(r.status==="queued")job.append(btn("取消恢复",()=>perform("cancel",{id:r.id},"正在取消…",()=>list("已取消恢复。"))));
        body.append(job);
      }else if(r.status==="failed")body.append(el("p","恢复未确认："+r.error,"error"));
      else if(r.status==="restored")body.append(el("p","最近已恢复："+label(r.key)));
      const config=el("div","","backupPlan"),summary=policy.enabled?
        "每周"+policy.days.map(d=>"一二三四五六日"[d]).join("、")+" · "+time(policy.minute)+" 起 · 保留 "+policy.keep+" 份":"关闭";
      config.append(line("自动备份 · "+summary,"键盘可用空间 "+size(data.free),btn("设置",editPolicy)));
      if(policy.enabled){
        const result={saved:"已保存",unchanged:"无变化",failed:"失败",cleanup_pending:"已保存，清理未完成"};
        const upcoming=policy.next==="due"?"已到期，等待校时、外接供电和息屏":policy.next==="clock"?"请检查键盘时间":policy.next+" "+time(policy.minute);
        config.append(el("p","下次计划："+upcoming),el("p","上次成功："+when(policy.lastSuccess)));
        if(policy.attempt)config.append(el("p","最近尝试："+when(policy.attempt)+" · "+(result[policy.result]||"待核对")));
      }
      body.append(config,el("strong","备份历史"));
      if(data.invalid.length)body.append(el("p","无法读取："+data.invalid.map(label).join("、"),"error"));
      if(!data.rows.length)body.append(el("p","没有备份记录，点击「立即备份」创建第一份。","empty"));
      for(const row of data.rows){
        if(row.kind==="damaged"){body.append(el("p","有一份备份无法核对，已保留原文件。","error"));continue;}
        const sub=[kinds[row.kind],when(row.created),size(row.bytes),row.firmware&&"固件 "+row.firmware].filter(Boolean).join(" · ");
        body.append(line(rowName(row)+(row.protected?" · 已锁定":""),sub,btn("查看",()=>details(row))));
      }
      if(before)buttons.append(btn("最新记录",()=>list()));
      if(data.more)buttons.append(btn("更早记录",()=>list("",data.rows.at(-1).id)));
      buttons.append(btn("立即备份",create,"primary"));
    });
  }
  function create(){
    page("创建手动备份");back();
    if(!groups.length){note("键盘暂无可备份配置。");return;}
    const name=el("input");name.maxLength=48;name.placeholder="备份名称（可选）";name.setAttribute("aria-label","备份名称");
    const grid=el("div","","backupGrid");
    for(const k of groups)grid.append(check(label(k),k,!["wifi","sources"].includes(k)));
    body.append(name,el("strong","选择已有配置和存档"),grid,
      el("p","只保存所选数据，不含应用程序、登录凭据和媒体。Wi-Fi 密码仅在勾选后保存到键盘私有目录。手动备份不自动清理。"));
    buttons.append(btn("确认备份",()=>{
      const selected=Array.from(grid.querySelectorAll(":checked"),i=>i.value);
      if(!selected.length){note("请至少选择一项。",true);return;}
      perform("create",{name:name.value.trim(),groups:selected},"正在压缩并核对备份…",
        r=>list("已在键盘保存并校验 · "+size(r.bytes)));
    },"primary"));
  }
  function editPolicy(){
    page("自动备份");back();
    const enable=check("启用自动备份","enable",policy.enabled),fields=el("div","","stack");
    const week=el("div","","week"),grid=el("div","","grid"),start=el("input"),keep=el("input");
    [..."一二三四五六日"].forEach((day,i)=>week.append(check(day,i,policy.days.includes(i))));
    start.type="time";start.value=time(policy.minute);keep.type="number";keep.min="1";keep.max="30";keep.value=policy.keep;
    for(const [title,input] of [["开始时间（键盘当地时间）",start],["保留份数（1–30）",keep]]){
      const field=el("label",title);field.append(input);grid.append(field);
    }
    fields.append(el("strong","每周执行日"),week,grid,el("p","接通外部电源、校时完成且息屏后执行，错过多次只补一次。备份系统偏好、代理、应用配置和 NES 存档，不含 Wi-Fi 或软件源授权。"));
    const enabled=enable.firstChild;fields.hidden=!enabled.checked;enabled.onchange=()=>fields.hidden=!enabled.checked;
    body.append(enable,fields,el("p","关闭不删除历史。新备份成功后才会清理超出份数的自动备份；手动、恢复前和锁定的备份不参与清理。"));
    buttons.append(btn("保存计划",()=>{
      const days=Array.from(week.querySelectorAll(":checked"),i=>Number(i.value));
      const [h,m]=start.value.split(":").map(Number);
      if(enabled.checked&&(!days.length||!start.value||!keep.value||!keep.checkValidity())){
        note("请选择执行日、开始时间和 1–30 之间的整数份数。",true);return;
      }
      perform("configure",{enabled:enabled.checked,token:policy.token,keep:enabled.checked?Number(keep.value):policy.keep,
        days:enabled.checked?days:policy.days,minute:enabled.checked?60*h+m:policy.minute},"正在保存…",()=>list("自动备份设置已保存。"));
    },"primary"));
  }
  function details(row){
    const id=row.id;
    perform("verify",{id},"正在回读和核验内容…",data=>{
      page(rowName(row));back();
      body.append(el("p",when(row.created)+" · "+size(row.bytes)+" · 已通过校验"));
      data.items.forEach((item,index)=>{
        const review=btn("恢复此项",()=>preview(id,index,item.key));review.disabled=queued;
        body.append(line(label(item.key),size(item.size),review));
      });
      buttons.append(btn(row.protected?"取消锁定":"始终保留",()=>perform("protect",{id,value:!row.protected},"正在保存…",()=>list("保留状态已更新。"))));
      if(!row.protected&&!queued)buttons.append(btn("删除",()=>{
        page("删除备份？");back();
        body.append(el("p",rowName(row)+" · "+when(row.created)+"。只删除这份机内备份，无法撤销，不影响当前设置。"));
        buttons.append(btn("确认删除",()=>perform("delete",{id,confirm:id},"正在删除…",()=>list("备份已删除。")),"danger"));
      },"danger"));
    });
  }
  function preview(id,index,key){
    perform("preview",{id,index},"正在核对当前配置…",plan=>{
      if(plan.key!==key){note("内容已变化，请刷新。",true);return;}
      if(plan.same){note("当前内容与备份相同，无需恢复。");return;}
      page("恢复 · "+label(key));back();
      body.append(el("p","只恢复这一项。下次开机时核对并写入，其他项目不受影响，原备份仍保留。","policyNote"));
      if(plan.replace)body.append(el("p","当前内容会先保存为「恢复前的配置」。如果重启前内容发生变化，本次恢复将停止。"));
      if(key==="sources"){
        body.append(el("strong","请核对以下来源的公钥指纹及原授权。"));
        for(const t of plan.trust){
          const scope=t.apps.length?t.apps.join("、"):"不限应用";
          body.append(el("p",t.id+(t.enabled?"（启用）":"（停用）")),el("code",t.fingerprint),
            el("p","授权："+scope+(t.allow_new?"；允许新增应用":"")+(t.systems.length?"；系统应用："+t.systems.join("、"):"")));
        }
      }
      const ack=check(key==="sources"?"我确认恢复原软件源与开发者信任范围":"我同意下次开机恢复这一项","confirm",false);
      const submit=btn("安排恢复",()=>perform("queue",{id,index,token:plan.token,confirm:key},"正在保存恢复计划…",
        ()=>list("已安排恢复，尚未写入目标配置。请手动重启键盘。")),"primary");
      submit.disabled=true;ack.firstChild.onchange=()=>submit.disabled=!ack.firstChild.checked;
      body.append(ack);buttons.append(submit);
    });
  }
  function open(){
    if(!allowed()||panel.open)return;
    binding=device();page("备份与恢复");panel.showModal();list();
  }
  $("backupSettings").onclick=open;
  if($("backupFlash"))$("backupFlash").onclick=open;
  $("backupRefresh").onclick=()=>list();
  panel.onclose=()=>{++epoch;busy=body.inert=buttons.inert=$("backupRefresh").disabled=false;body.replaceChildren();};
  return {refresh};
})();

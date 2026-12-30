"use strict";

// Local, authenticated device view. Never share frames with a project or Agent.
window.screenMirror=(()=>{
  const panel=$("mirror"), canvas=$("mirrorFrame"), dialog=$("mirrorDialog");
  const pause=$("mirrorPause"), expand=$("mirrorExpand");
  const message=$("mirrorMessage"), status=$("mirrorStatus");
  // Keep these references when the panel is adopted by the pop-out document.
  const more=panel.querySelector("#mirrorPop");
  const appName=$("mirrorApp"), version=$("mirrorVersion"), author=$("mirrorAuthor");
  const save=panel.querySelector("#mirrorSave"), hints=panel.querySelector("#mirrorHelp");
  const settings=$("mirrorSettings"), options=$("mirrorOptions");
  const qualityHint=$("qualityHint"), fpsHint=$("fpsHint");
  const qualityKey="boardduet-preview-quality", fpsKey="boardduet-preview-fps";
  const JPEG=256;
  const qualities={
    95:"细节最清晰，适合看小字。仍使用 JPEG 压缩。",
    85:"保留更多细节，适合检查图标和界面。",
    65:"节省带宽，适合日常预览。"
  };
  const rates={
    0:"根据画面变化和处理耗时，在 15 至 45 帧之间调节。",
    30:"日常推荐，为键盘上的应用留出更多性能。",
    45:"动作更连贯，会占用更多设备性能。",
    60:"优先高帧率，可能影响应用运行。实际帧率取决于设备负载。"
  };
  function saved(key,choices,fallback){
    try{
      const v=localStorage.getItem(key);
      if(Object.hasOwn(choices,v))return Number(v);
    }catch{}
    return fallback;
  }
  let quality=saved(qualityKey,qualities,65), fps=saved(fpsKey,rates,30);
  function showSettings(){
    options.querySelector('input[name="previewQuality"][value="'+quality+'"]').checked=true;
    options.querySelector('input[name="previewFps"][value="'+fps+'"]').checked=true;
    qualityHint.textContent=qualities[quality];
    fpsHint.textContent=rates[fps];
    fpsHint.classList.toggle("warn",fps>30);
  }
  function setOptions(q,hz){
    if(!Object.hasOwn(qualities,q)||!Object.hasOwn(rates,hz))return;
    quality=q;fps=hz;
    showSettings();
    try{localStorage.setItem(qualityKey,String(q));localStorage.setItem(fpsKey,String(hz));}catch{}
  }
  options.onchange=()=>{
    setOptions(Number(options.querySelector('[name="previewQuality"]:checked').value),
               Number(options.querySelector('[name="previewFps"]:checked').value));
  };
  $("mirrorDefaults").onclick=()=>setOptions(65,30);
  settings.onclick=()=>{controls(false);options.showModal();};
  showSettings();
  const ctx=canvas.getContext("2d",{alpha:false}), image=ctx.createImageData(536,240);
  const pixels=image.data, keys=["ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Enter","Escape","Backspace"];
  let socket=null, paused=false, controlling=false, flags=0, painted=false, retry=0;
  let lastFrame=0, queue=[], frozenBinding=null, foreground=null;
  let gesture=null, child=null, waiting=0, clearFrame=0;
  const errors={
    PREVIEW_BUSY:"另一窗口正在预览", FRAME_MODE:"屏幕型号或格式不匹配",
    FRAME_LAYERS:"当前画面有多个图层", FRAME_BUSY:"画面切换中",
    FRAME_PERMISSION:"设备未开放显示帧读取权限", FRAME_HASH:"传输校验失败",
    FRAME_UNAVAILABLE:"未读到画面，请检查 USB 与设备固件", DEVICE_BUSY:"设备正在执行任务",
    TOOL_UNAVAILABLE:"未找到 ADB 工具", ADB_UNAUTHORIZED:"请先确认 USB 调试授权"
  };
  function allowed(){
    return !document.body.classList.contains("locked")&&homeView.active&&!window.simulator?.active&&state.mirror&&
      cfg.adb&&!guest&&!station&&!stopped&&!changing&&!lost&&code&&
      !state.active&&!$("login").open&&$("online").classList.contains("on");
  }
  function eligible(){return allowed()&&!(child||window).document.hidden;}
  function visible(show){
    panel.hidden=!show;
    window.simulator?.layout(show);
  }
  function button(el,id,label){
    el.replaceChildren(icon(id));
    el.title=label;el.setAttribute("aria-label",label);
  }
  function showApp(app){
    foreground=app?.id?app:null;
    appName.title=appName.textContent=app?.name||"实机屏幕";
    version.hidden=!app?.version;
    version.textContent=app?.version?"v"+app.version:"";
    author.hidden=!app?.author;
    author.title=author.textContent=app?.author?"作者："+app.author:"";
  }
  function help(){
    panel.classList.toggle("precise",!!(flags&16));
    hints.textContent=paused?"已暂停":!painted?"":controlling?"点击外部退出":
      flags&17?"点击画面操作":"仅供预览";
    hints.title=paused?"已保留暂停时的画面":!painted?"":[
      flags&16?"左键点按、拖动或长按":"",
      flags&1?"方向键、Enter 和 Esc":""
    ].filter(Boolean).join(" · ");
  }
  function controls(on){
    const cancel=!!(flags&16)&&(gesture||queue.some(Array.isArray));
    controlling=on;
    if(!on){
      if(gesture&&canvas.hasPointerCapture(gesture.id))canvas.releasePointerCapture(gesture.id);
      gesture=null;
      queue=cancel?[["Cancel",0,0]]:[];
    }
    panel.classList.toggle("controlling",on);
    if(on)canvas.focus({preventScroll:true});
    help();
  }
  function reset(text,hold=false){
    clearTimeout(clearFrame);waiting=0;
    panel.classList.remove("waiting");
    if(!hold)ctx.clearRect(0,0,536,240);
    pixels.fill(0);
    painted=false;flags=0;
    save.disabled=true;
    showApp(null);
    controls(false);
    message.textContent=text;
    message.hidden=false;
    status.textContent=paused?"已暂停":"连接中";
    panel.classList.remove("receiving");
  }
  function waitForScreen(mode){
    if(waiting===mode)return;
    const task=mode===128;
    reset(task?"设备正在处理任务，预览将自动恢复":"正在切换画面…",painted);
    waiting=mode;
    panel.classList.add("waiting");
    status.textContent=task?"已暂停":"切换中";
    hints.textContent="等待画面";
    // Keep the last image briefly under a visible label. Never pass it off
    // as a fresh frame, leave it on screen indefinitely, or accept input.
    clearFrame=setTimeout(()=>{
      ctx.clearRect(0,0,536,240);
      if(!task)message.textContent="正在等待屏幕恢复，无需重新连接";
    },2000);
  }
  function disconnect(text){
    const ws=socket;
    socket=null;
    if(ws)ws.close();
    reset(text);
  }
  function restore(){
    controls(false);
    $("previewDock").append(panel);
    button(expand,"expand","放大预览");
  }
  function stop(){
    clearTimeout(retry);retry=0;
    if(options.open)options.close();
    settings.hidden=true;
    if(paused){
      paused=false;frozenBinding=null;
      panel.classList.remove("paused");
      button(pause,"pause","暂停预览");
    }
    if(socket||painted||waiting)disconnect("");
    if(child)returnHome();
    if(dialog.open){dialog.close();restore();}
    visible(false);$("mirrorNotice").hidden=true;
  }
  async function draw(data,ws){
    if(data.byteLength<8)throw new Error("header");
    const header=new DataView(data), stride=header.getUint16(4,true), mode=header.getUint16(6,true);
    if((mode===64||mode===128)&&stride===0&&data.byteLength===8){
      waitForScreen(mode);
      return header.getUint32(0,true);
    }
    const step=mode&4?2:4, same=!!(mode&32);
    if(mode&JPEG){
      if(![95,85,65].includes(stride)||(same?!painted||data.byteLength!==8:data.byteLength<=8))throw new Error("jpeg");
      if(!same){
        const frame=await createImageBitmap(new Blob([new Uint8Array(data,8)],{type:"image/jpeg"}));
        try{
          if(socket!==ws||!eligible()||ws.readyState!==WebSocket.OPEN)return;
          if(frame.width!==536||frame.height!==240)throw new Error("size");
          ctx.drawImage(frame,0,0);
        }finally{frame.close();}
      }
    }else{
      if(stride<240*step||stride>1280||stride%step||(same?!painted||data.byteLength!==8:data.byteLength!==8+536*stride))throw new Error("stride");
      if(!same)paint(data,stride,step);
    }
    const legacy=!(mode&JPEG);
    if(legacy&&options.open)options.close();
    if(settings.hidden!==legacy)settings.hidden=legacy;
    if(!painted||flags!==(mode&19)){
      clearTimeout(clearFrame);waiting=0;
      panel.classList.remove("waiting");
      flags=mode&19;painted=true;
      controls(false);
      save.disabled=false;
      message.hidden=true;
      panel.classList.add("receiving");
    }
    const label=mode&8?"背光已关":mode&JPEG?"实时画面":"兼容预览";
    if(status.textContent!==label)status.textContent=label;
    return header.getUint32(0,true);
  }
  function paint(data,stride,step){
    // LVGL rotation 270: logical (x,y) corresponds to (239-y,x) on the panel.
    const src=new Uint8Array(data,8);
    let dst=0;
    for(let y=239;y>=0;--y){
      let off=y*step;
      for(let x=0;x<536;++x,off+=stride){
        if(step===4){
          pixels[dst++]=src[off+2];pixels[dst++]=src[off+1];pixels[dst++]=src[off];
        }else{
          const p=src[off]|src[off+1]<<8;
          pixels[dst++]=(p>>11)*255/31;pixels[dst++]=((p>>5)&63)*255/63;pixels[dst++]=(p&31)*255/31;
        }
        pixels[dst++]=255;
      }
    }
    ctx.putImageData(image,0,0);
  }
  function connect(){
    if(!eligible()||socket||retry||paused)return;
    const ws=socket=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/mirror");
    const target=cfg.adb, board=cfg.board;
    ws.binding=JSON.stringify([board,target]);
    ws.binaryType="arraybuffer";
    let fail="", sentFps=null;
    ws.onopen=()=>{
      if(socket===ws&&eligible())ws.send(JSON.stringify({board,target,code}));
      else ws.close();
    };
    ws.onmessage=async e=>{
      if(socket!==ws)return;
      if(!eligible()||board!==cfg.board||target!==cfg.adb){stop();return;}
      if(typeof e.data==="string"){
        const info=JSON.parse(e.data);
        if(info.app){showApp(info.app);return;}
        fail=info.code;
        ws.close();return;
      }
      let seq;
      try{seq=await draw(e.data,ws);}catch{fail="FRAME_HASH";ws.close();return;}
      if(socket!==ws||seq===undefined||ws.readyState!==WebSocket.OPEN)return;
      if(!eligible()||board!==cfg.board||target!==cfg.adb){stop();return;}
      if(panel.hidden)visible(true);
      $("mirrorNotice").hidden=true;
      const now=performance.now();
      if(controlling&&(canvas.ownerDocument.activeElement!==canvas||now-lastFrame>650))controls(false);
      lastFrame=now;
      const key=queue.shift()||(gesture?["Hold",...gesture.position]:"-");
      const reply=Array.isArray(key)?[seq,...key]:[seq,key,0,0];
      const header=new DataView(e.data);
      if(!(header.getUint16(6,true)&JPEG))sentFps=null;
      else if(sentFps!==fps||header.getUint16(4,true)!==quality){
        reply.push(quality,fps);
        sentFps=fps;
      }
      ws.send(JSON.stringify(reply));
    };
    ws.onclose=()=>{
      if(socket!==ws)return;
      socket=null;
      const text=errors[fail]||"连接已中断";
      reset(text+"，正在重试…");
      if(!eligible()){stop();return;}
      if(!dialog.open&&["TARGET_MISMATCH","ADB_OFFLINE","ADB_UNAUTHORIZED","TOOL_UNAVAILABLE"].includes(fail)){
        visible(false);
      }
      if(panel.hidden){
        $("mirrorNotice").textContent=text+"，正在重试…";
        $("mirrorNotice").hidden=false;
      }
      const delay=fail==="FRAME_BUSY"||fail==="DEVICE_BUSY"?400:fail==="FRAME_UNAVAILABLE"?900:3000;
      retry=setTimeout(()=>{retry=0;connect();},delay);
    };
  }
  function render(check){
    if(!allowed()){stop();return;}
    if(state.loader?.busy){
      clearTimeout(retry);retry=0;
      if(!paused){
        if(socket)disconnect("");
        waitForScreen(128);
      }
      return;
    }
    const binding=socket?.binding||frozenBinding;
    if(binding&&binding!==JSON.stringify([cfg.board,cfg.adb]))stop();
    if((child||window).document.hidden){
      // Release the stream, not the user's expanded or detached window.
      clearTimeout(retry);retry=0;
      if(!paused&&(socket||painted||waiting))disconnect("窗口已隐藏，返回后自动恢复预览");
      return;
    }
    if(paused||check.kind==="ready")visible(true);
    connect();
  }
  pause.onclick=()=>{
    paused=!paused;
    button(pause,paused?"play":"pause",paused?"继续预览":"暂停预览");
    clearTimeout(retry);retry=0;
    panel.classList.toggle("paused",paused);
    if(paused){
      frozenBinding=socket?.binding||JSON.stringify([cfg.board,cfg.adb]);
      const ws=socket;
      socket=null;
      ws?.close();
      if(!painted){reset("预览已暂停");return;}
      // Keep only the last completed canvas, never a decoder still in flight.
      controls(false);
      flags=0;queue=[];
      panel.classList.remove("receiving","precise");
      status.textContent="已暂停";
      help();
    }else{
      frozenBinding=null;
      reset("正在获取画面…",painted);
      connect();
    }
  };
  function returnHome(){
    const popup=child;
    if(!popup)return;
    if(options.open)options.close();
    $("mirrorReturn").hidden=true;
    child=null;controls(false);
    $("previewDock").append(panel);expand.hidden=false;
    button(more,"monitor","独立窗口");
    $("mirrorNotice").hidden=true;
    if(!popup.closed)popup.close();
  }
  $("mirrorReturn").onclick=returnHome;
  more.onclick=()=>{
    if(child)return returnHome();
    if(dialog.open){dialog.close();restore();}
    const popup=window.open("","_blank","popup,width=780,height=480");
    if(!popup)return notify("请允许本机工作台打开独立窗口。");
    child=popup;controls(false);
    const doc=popup.document;
    doc.title="BoardDuet · 实机屏幕";
    for(const css of document.querySelectorAll('link[rel="stylesheet"]'))doc.head.append(css.cloneNode());
    doc.body.className="screenOnly";
    doc.body.append(panel);expand.hidden=true;
    button(more,"minimize","放回首页");
    popup.addEventListener("blur",()=>controls(false));
    popup.addEventListener("pagehide",()=>{if(popup===child)returnHome();});
    popup.document.addEventListener("visibilitychange",()=>{
      if(popup!==child)return;
      render(diagnostics.connection());
    });
    $("mirrorReturn").hidden=false;
  };
  expand.onclick=()=>{
    if(dialog.open){dialog.close();return;}
    controls(false);
    dialog.append(panel);dialog.showModal();
    button(expand,"minimize","还原预览");
  };
  dialog.onclose=()=>{if(!child)restore();};
  save.onclick=()=>{
    if(!painted)return;
    const a=canvas.ownerDocument.createElement("a");a.href=canvas.toDataURL("image/png");a.download="ESCREEN-"+Date.now()+".png";a.click();
  };
  function active(){return controlling&&!paused&&canvas.ownerDocument.activeElement===canvas&&painted&&performance.now()-lastFrame<650&&eligible();}
  function press(key){
    if(active()&&(flags&1)&&!gesture&&queue.length<4)queue.push(key);
  }
  canvas.onkeydown=e=>{
    if(!active()||e.ctrlKey||e.altKey||e.metaKey||!keys.includes(e.key))return;
    e.preventDefault();e.stopPropagation();
    if(!e.repeat||e.key.startsWith("Arrow"))press(e.key);
  };
  function position(e){
    const rect=canvas.getBoundingClientRect();
    return [Math.max(0,Math.min(535,Math.floor((e.clientX-rect.left)*536/rect.width))),
      Math.max(0,Math.min(239,Math.floor((e.clientY-rect.top)*240/rect.height)))];
  }
  const glass=canvas.parentElement;
  glass.onpointerdown=e=>{
    // Rounded clipping can hit the glass instead of the canvas near a
    // corner, depending on the fractional layout of the workspace column.
    if(e.target!==canvas){
      const r=canvas.getBoundingClientRect();
      if(e.target!==glass||e.clientX<r.left||e.clientX>=r.right||e.clientY<r.top||e.clientY>=r.bottom)return;
    }
    if(e.button!==0||!e.isPrimary||gesture||paused||!painted||!(flags&17)||
       performance.now()-lastFrame>=650||!eligible())return;
    e.preventDefault();
    if(!controlling)controls(true);
    if(!active()||!(flags&16)||queue.length>2)return;
    canvas.setPointerCapture(e.pointerId);
    gesture={id:e.pointerId,position:position(e)};
    queue.push(["Down",...gesture.position]);
  };
  canvas.onpointermove=e=>{
    if(gesture?.id!==e.pointerId||!active()||!(e.buttons&1))return;
    gesture.position=position(e);
    if(queue.at(-1)?.[0]==="Move")queue.pop();
    queue.push(["Move",...gesture.position]);
  };
  canvas.onpointerup=e=>{
    if(gesture?.id!==e.pointerId)return;
    if(e.button!==0||!active())return controls(false);
    queue.push(["Up",...position(e)]);gesture=null;
  };
  canvas.onpointercancel=canvas.onlostpointercapture=e=>{
    if(gesture?.id===e.pointerId)controls(false);
  };
  canvas.oncontextmenu=e=>e.preventDefault();
  canvas.onblur=()=>controls(false);
  window.addEventListener("blur",()=>controls(false));
  window.addEventListener("pagehide",stop);
  document.addEventListener("visibilitychange",()=>{if(!child)render(diagnostics.connection());});
  return {render,stop,get receiving(){return !paused&&panel.classList.contains("receiving");},
    get foreground(){return this.receiving&&painted?foreground:null;}};
})();

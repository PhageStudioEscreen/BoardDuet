"use strict";

// Simulation audio is output only. Never request a microphone or change the
// system sound card. Start the context on a browser gesture before AI playback.
const previewAudio=(()=>{
  const toggle=$("previewSound"), feedback=$("previewFeedback"), chime=$("screenChime");
  let context=null, muted=false, next=0, sources=new Set(), supported=null, current="";
  const running=()=>context?.state==="running";
  function label(){
    toggle.textContent=muted?"已静音":supported===false?"模拟无声":running()?"声音开启":"开启声音";
    toggle.setAttribute("aria-pressed",String(!muted&&running()));
    toggle.title=supported===false?"编译机缺少模拟音频组件":"模拟器声音和验收提示音";
  }
  function enable(event){
    if(guest||station||muted||event?.target===toggle||running())return;
    try{
      if(!context){
        context=new AudioContext();
        context.onstatechange=label;
      }
      context.resume().then(label).catch(label);
    }catch{label();}
  }
  for(const key of ["pointerdown","keydown"])document.addEventListener(key,enable,true);
  function clear(){
    for(const source of sources)source.stop();
    sources.clear();next=0;supported=null;
    label();
  }
  toggle.onclick=()=>{
    muted=!muted&&running();
    if(muted){
      const available=supported;
      clear();supported=available;
    }else enable();
    label();
  };
  function pcm(encoded){
    if(muted||!running()||!supported||encoded.length>11000)return;
    const data=atob(encoded);
    if(!data.length||data.length%2)return;
    const now=context.currentTime;
    if(next>now+.28)return;
    const buffer=context.createBuffer(1,data.length/2,24000), out=buffer.getChannelData(0);
    for(let i=0;i<out.length;i++){
      const word=data.charCodeAt(i*2)|data.charCodeAt(i*2+1)<<8;
      out[i]=(word<<16>>16)/32768;
    }
    const source=context.createBufferSource();
    source.buffer=buffer;
    source.connect(context.destination);
    sources.add(source);
    source.onended=()=>sources.delete(source);
    next=next<now?now+.045:next;
    source.start(next);
    next+=buffer.duration;
  }
  function alertTone(){
    if(!running())return false;
    const t=context.currentTime, node=context.createOscillator(), gain=context.createGain();
    node.frequency.value=880;
    gain.gain.setValueAtTime(0,t);
    gain.gain.linearRampToValueAtTime(.16,t+.012);
    gain.gain.exponentialRampToValueAtTime(.0001,t+.27);
    node.connect(gain).connect(context.destination);
    node.start(t);node.stop(t+.28);
    return true;
  }
  function notice(text){
    feedback.hidden=!text;
    feedback.textContent=text;
  }
  async function ready(grant,event){
    current=event.id;
    const report=(state,confirm=false)=>api("ui.preview",{id:event.id,grant:grant.id,state,confirm});
    const message="Copilot 邀请你检查实机效果";
    notice(message);
    chime.hidden=true;
    try{
      if(muted){await report("muted");return;}
      if(alertTone()){await report("notified");return;}
      async function play(confirmed){
        chime.hidden=true;
        try{
          await report("chime",confirmed);
          if(current===event.id)notice(message+" · 已通过屏幕提示");
        }catch{
          if(current===event.id)notice(message+" · 提示音未能播放");
        }
      }
      if(grant.scope==="full")await play(false);
      else{
        notice(message+" · 浏览器未开启声音");
        chime.hidden=false;
        chime.onclick=()=>play(true);
      }
    }catch{if(current===event.id)notice("验收提示状态未送达，请核对连接。");}
  }
  function reset(){current="";notice("");chime.hidden=true;chime.onclick=null;clear();}
  label();
  return {pcm,ready,clear,reset,available(value){supported=value;label();}};
})();

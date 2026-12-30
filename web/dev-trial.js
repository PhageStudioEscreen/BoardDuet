"use strict";

// Prove the actual noVNC path, not just a dependency list or an RFB handshake.
// A trial has no keyboard context, inputs, audio playback or deployment actions.
async function trialPreview(development,connection,live,report){
  const {default:RFB}=await import("/vendor/novnc.mjs");
  if(!live())return;
  const preview=$("devTrial");
  const ws=new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/sim");
  ws.binaryType="arraybuffer";
  let client,interval;
  const end=Date.now()+660000;
  const fail=message=>new Error("未能验证模拟画面："+message);
  try{
    await new Promise((resolve,reject)=>{
      interval=setInterval(()=>{
        if(!live())return resolve();
        if(Date.now()>end)return reject(fail("启动超时。"));
        if(!client)return;
        const canvas=preview.querySelector("canvas");
        if(canvas?.width!==536||canvas.height!==240)return;
        const frame=client.getImageData().data;
        // Blank canvas contents must not count as the first rendered frame.
        if(frame.some((value,index)=>index%4!==3&&value!==frame[index%4]))resolve();
      },150);
      ws.onopen=()=>ws.send(JSON.stringify({code,development,connection,app:"template"}));
      ws.onclose=()=>reject(fail("开发电脑断开连接。"));
      ws.addEventListener("message",event=>{
        if(typeof event.data!=="string")return;
        event.stopImmediatePropagation();
        const row=JSON.parse(event.data);
        if(row.code)return reject(fail(row.code==="SIM_BUSY"?"已有模拟在运行，请关闭后重试。":
          "请检查开发电脑上的模板、模拟工具和构建环境。 · "+row.code));
        if(row.phase==="building")report("正在编译模板模拟器…");
        if(row.phase==="starting")report("正在启动虚拟屏幕…");
        if(row.phase==="ready"){
          report("正在核对模拟器首帧…");
          preview.hidden=false;
          client=new RFB(preview,ws,{shared:false});
          client.viewOnly=true;client.scaleViewport=true;
          client.addEventListener("disconnect",()=>reject(fail("没有收到有效画面。")));
          ws.send(new Uint8Array([49]));
        }
      },true);
    });
  }finally{
    clearInterval(interval);client?.disconnect();ws.close();preview.replaceChildren();preview.hidden=true;
  }
}

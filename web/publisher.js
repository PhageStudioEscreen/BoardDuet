"use strict";

// Preparing a signed bundle is not permission to create a repository or upload it.
const personalPublisher=(()=>{
  const panel=$("publishDialog"), choices=$("publishChoices"), next=$("publishNext");
  const message=$("publishMessage"),facts=$("publishFacts"),error=$("publishError"),more=$("publishMore");
  let generation=0, busy=false;
  const mode=()=>choices.querySelector(":checked").value;
  function button(text,fn){
    next.hidden=!text;next.textContent=text;next.onclick=fn;next.disabled=false;
  }
  function fact(label,value){
    facts.hidden=false;
    facts.append(el("dt",label),el("dd",value));
  }
  function note(){
    message.textContent=mode()==="github"?
      "先核对 GitHub 账号、编译并签名。确认公开之前不会创建仓库或上传。":
      "使用个人开发者身份签名。只分享应用、运行库和公钥，不包含源码、私钥或个人配置。";
    next.textContent=mode()==="github"?"准备发布":"导出安装包";
  }
  choices.onchange=note;
  panel.onclose=()=>{if(!panel.open)++generation;};
  function copy(text){
    button("复制分享信息",async()=>{
      try{await navigator.clipboard.writeText(text);notify("分享信息已复制。");}
      catch{error.hidden=false;error.textContent="复制失败，请手动复制上方信息。";}
    });
  }
  async function open(profile,app,name){
    if(!profile||panel.open||busy)return;
    const id=++generation;
    const base={id:profile.id,connection:profile.connection,app};
    const here=()=>panel.open&&id===generation;
    const selected=()=>developmentGuide.current()?.id===profile.id&&appWorkspace.selected===app;
    const title=$("publishApp");
    title.textContent=name;
    $("publishClose").textContent="取消";
    choices.hidden=error.hidden=more.hidden=facts.hidden=next.hidden=true;
    more.open=false;facts.replaceChildren();more.querySelector("pre").textContent="";
    choices.querySelector('[value="github"]').checked=true;
    message.textContent="正在读取工程版本…";panel.showModal();
    function fail(e,upload=false){
      if(!here())return;
      const uncertain=upload&&(e.code==="PUBLISH_UNKNOWN"||!e.code);
      message.textContent=uncertain?"请先核对 GitHub 仓库、标签及草稿，不要重复提交。":
        upload?"本次确认已结束。请关闭后重新核对。":"没有上传文件。解决问题后请重新准备。";
      error.textContent=e.message;error.hidden=false;
      $("publishClose").textContent="关闭";
      button("",null);
      if(["GH_LOGIN","GH_MISSING","WRONG_ACCOUNT"].includes(e.code)){
        const host=profile.checkout.volume?"VS Code 开发容器":profile.mode==="remote"?"远程开发电脑":"本机终端";
        fact("登录位置",host);
        fact("登录命令","gh auth login --hostname github.com --web");
        if(e.code==="GH_MISSING")button("查看安装指南 ↗",()=>window.open("https://cli.github.com/","_blank","noopener,noreferrer"));
      }
    }
    async function publish(row){
      if(!here()||busy)return;
      if(!selected())return fail(new Error("已切换工程或应用，请重新选择。"));
      busy=true;next.disabled=true;
      message.textContent="正在上传到草稿，逐个核对文件后再公开…";
      try{
        const posted=await api("ui.publish",{op:"publish",confirm:true,id:base.id,connection:base.connection,ticket:row.ticket});
        if(!here())return;
        message.textContent="已发布。将仓库地址和公钥指纹发给用户，在键盘「设置 → 应用 → 软件源」中添加。";
        $("publishClose").textContent="完成";
        copy("https://github.com/"+posted.repo+"\n版本："+posted.tag+"\n公钥指纹 SHA-256："+row.fingerprint);
      }catch(e){fail(e,true);}
      finally{busy=false;}
    }
    async function prepare(version){
      if(!here()||busy)return;
      if(!selected())return fail(new Error("已切换工程或应用，请重新选择。"));
      const online=mode()==="github";
      busy=true;choices.hidden=true;next.disabled=true;
      message.textContent=online?"正在核对发布目标、编译和签名，尚未上传…":"正在编译并签名…";
      try{
        const row=await api("ui.publish",{...base,op:"prepare",version,online,confirm:true});
        if(!here())return;
        if(online){
          fact("公开仓库",row.repo+(row.create?"（将新建）":""));
          fact("版本标签",row.tag);
        }
        fact(profile.connection?"远程目录":"导出目录",row.folder);
        fact("公钥指纹",row.fingerprint);
        more.querySelector("pre").textContent=Object.entries(row.files).map(([file,hash])=>file+"\n"+hash).join("\n\n");
        more.hidden=false;
        if(online){
          message.textContent="请核对应用、版本、个人仓库与签名。确认后将公开安装包和软件源，不上传工程源码。";
          button("确认公开发布",()=>publish(row));
        }else{
          message.textContent="已导出。请将安装包、配套运行库及公钥一起交付，并通过独立渠道核对指纹。";
          $("publishClose").textContent="完成";
          copy(row.folder+"\n公钥指纹 SHA-256："+row.fingerprint);
        }
      }catch(e){fail(e);}
      finally{busy=false;}
    }
    try{
      const info=await api("ui.development",{...base,op:"info"});
      if(!here())return;
      title.textContent=name+" · v"+info.version;
      if(info.version.endsWith("-dev")){
        message.textContent="当前是开发版。完成测试后，在应用信息中设置新的正式版本号，例如 1.0.0，再准备发布。";
        $("publishClose").textContent="关闭";return;
      }
      choices.hidden=false;button("准备发布",()=>prepare(info.version));note();
    }catch(e){fail(e);}
  }
  return {open};
})();

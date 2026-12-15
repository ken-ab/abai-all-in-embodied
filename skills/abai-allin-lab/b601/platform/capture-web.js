"use strict";
const el=id=>document.getElementById(id);
const labels={n:"N 开始",r:"R 补判",e:"E 退出",1:"1 成功",0:"0 失败",x:"X 无效",
  h:"H 接管 / 交回",g:"G 夹爪",s:"S 确认完成",q:"Q 保存 / 结束",esc:"Esc 急停（立即失能）",enter:"Enter 确认",
  space:"空格 张开夹爪",a:"A 合拢夹爪"};
const phases={offline:"未启动",starting:"正在启动",waiting:"等待终端",batch:"等待输入",review:"结果标注",restore:"恢复起点",
  episode:"正在采集",prompt:"等待输入",returning:"回位中",busy:"请稍候",ended:"已结束"};
const roles=["overhead","wrist"];
// A phone (touch screen): Esc needs a long press, and the terminal input is not focused (no keyboard pop-up).
const touch=matchMedia("(pointer:coarse)").matches;
const onThisPC=["127.0.0.1","localhost"].includes(location.hostname);
// crypto.randomUUID exists only on https or localhost; a phone opens http://<PC address>.
const requestId=()=>crypto.randomUUID?crypto.randomUUID():Date.now().toString(36)+"-"+Math.random().toString(36).slice(2,12);
let state=null, sending=false, lastText="", lastKeys="", lastToken=null, retryAfter={}, streamStarted={},timer,polling=false;
function displayTerminal(t) {
  const box=el("consoleLog"),screen=el("terminalScreen"),input=el("command");
  // For a line prompt the editable cursor shares the same terminal surface.
  const lines=[...t.lines];
  while(lines.length&&!lines[lines.length-1].trim())lines.pop();
  if(lines.length&&lines[lines.length-1].trim()===">")lines.pop();
  const text=lines.join("\n")||"尚未打开采集终端。";
  if(lastToken!==null&&lastToken!==t.token)input.value="";
  lastToken=t.token;
  if(text!==lastText){
    const follow=screen.scrollHeight-screen.clientHeight-screen.scrollTop<36||!lastText;
    box.textContent=text;lastText=text;if(follow)screen.scrollTop=screen.scrollHeight;
  }
  el("phase").textContent=(phases[t.mode]||t.mode)+(t.program?" · "+({teach:"拖动示教",follow:"主从遥操作",rollout:"模型推理"}[t.program]||t.program):"");
  el("launcher").hidden=t.mode!=="offline";
  const signature=t.keys.join("|");
  if(signature!==lastKeys){
    lastKeys=signature;el("keys").replaceChildren();
    for(const k of ["n","r","e","1","0","x","h","g","s","a","space","q","enter","esc"].filter(k=>t.keys.includes(k))){
      const b=document.createElement("button");b.type="button";b.dataset.key=k;b.textContent=labels[k];
      if(k==="esc"&&touch)holdToSend(b);else b.onclick=()=>send(k);
      el("keys").append(b);
    }
  }
  input.readOnly=sending||!t.keys.length;
  input.placeholder=t.keys.length?liveKeys(t)?"按当前功能键即可":"输入后按 Enter":"等待终端";
  for(const b of el("keys").children)b.disabled=sending;
}
function liveKeys(t){return t?.mode==="episode"||t?.mode==="restore"||t?.mode==="returning";}
// On a touch screen Esc (the follower goes limp) fires only after a 0.6 s press, so a stray tap cannot drop the arm.
function holdToSend(b){
  b.textContent="长按 Esc 急停";let t=null;
  const down=e=>{e.preventDefault();if(b.disabled)return;b.style.opacity=.6;t=setTimeout(()=>{t=null;b.style.opacity="";send("esc");},600);};
  const up=()=>{if(t){clearTimeout(t);t=null;b.style.opacity="";el("reply").textContent="Esc 要按住 0.6 秒";}};
  b.addEventListener("pointerdown",down);b.addEventListener("pointerup",up);b.addEventListener("pointerleave",up);
  b.addEventListener("contextmenu",e=>e.preventDefault());
}
function stream(role) {
  const img=el(role);
  if(!streamStarted[role]&&Date.now()>=(retryAfter[role]||0)){
    streamStarted[role]=true;img.src="/stream/"+role+"?t="+Date.now();
  }
}
for(const role of roles){
  el(role).onerror=()=>{streamStarted[role]=false;retryAfter[role]=Date.now()+1000;};
}
// Overhead camera position check against the saved reference (b601_view_alignment.py).
const referenceImage=new Image();
let snoozeUntil=0;
function box(g,[x0,y0,x1,y1],color,dash,label){
  g.strokeStyle=color;g.lineWidth=3;g.setLineDash(dash);g.strokeRect(x0,y0,x1-x0,y1-y0);g.setLineDash([]);
  if(label){g.fillStyle=color;g.font="bold 22px sans-serif";g.fillText(label,x0+5,y0+24);}
}
function drawReference(d){
  const then=el("referenceThen").getContext("2d");then.clearRect(0,0,640,480);
  if(referenceImage.complete&&referenceImage.naturalWidth)then.drawImage(referenceImage,0,0,640,480);
  (d.landmarks||[]).forEach((m,i)=>box(then,m.box,"#50f1d2",[],String(i+1)));
  const now=el("referenceNow").getContext("2d");now.clearRect(0,0,640,480);
  if(!state?.cameras.overhead.available||!el("overhead").naturalWidth)return;
  now.drawImage(el("overhead"),0,0,640,480);
  (d.landmarks||[]).forEach((m,i)=>{
    box(now,m.box,"#50f1d2",[10,6],String(i+1));
    if(!m.found)return;
    box(now,m.now,"#ffb13b",[],"");
    const c=b=>[(b[0]+b[2])/2,(b[1]+b[3])/2],[ax,ay]=c(m.box),[bx,by]=c(m.now);
    if(Math.hypot(bx-ax,by-ay)>2){now.strokeStyle="#ffb13b";now.lineWidth=3;now.beginPath();now.moveTo(ax,ay);now.lineTo(bx,by);now.stroke();}
  });
}
function draw(d,visible) {
  const read=el("alignment"),alert=el("driftAlert");
  read.className="alignment-line"+(d.warning?" warn":d.status==="aligned"?" good":"");
  if(state&&!state.hasReference)read.textContent="尚未设置机位参考";
  else if(!visible||!d.status||d.status==="unknown")read.textContent="机位待确认";
  else if(d.status==="aligned")read.textContent="机位正常";
  else if(d.status==="shifted")read.textContent=d.warning?"机位偏了":"复核中…";
  else if(d.status==="lost")read.textContent=d.warning?"认不出参考标志":"标志被挡住";
  else read.textContent="机位待确认";
  if(d.status==="aligned")snoozeUntil=0;
  const show=visible&&d.warning&&Date.now()>=snoozeUntil;
  if(show){
    el("driftTitle").textContent=d.status==="lost"?"俯视相机认不出参考标志":"俯视相机机位偏了";
    el("driftText").textContent=(d.message||"")+(d.status==="lost"
      ?"。如果手臂没有挡着，请检查相机和垫子有没有被碰过。"
      :"。可能是相机或垫子被碰过。打开机位对照，把相机调回原位（橙框回到青框）再继续采集。");
  }
  alert.hidden=!show;
  if(el("reference").open){
    drawReference(d);
    const text=el("referenceText");
    text.className=d.status==="aligned"?"":"warn";
    text.textContent=d.status==="aligned"?"机位正常："+(d.message||"和参考位置一致")
      :(d.message||"机位待确认")+"。调相机支架，让橙色框回到青色虚框上；两框重合、上方提示消失即可。";
  }
}
el("driftOpen").onclick=()=>el("showReference").onclick();
el("driftSnooze").onclick=()=>{snoozeUntil=Date.now()+120000;el("driftAlert").hidden=true;};
// Overhead picture brightness against the reference recordings (b601_camera_brightness.py).
let lightSnoozeUntil=0;
function drawLight(d,visible){
  const read=el("light"),alert=el("lightAlert");
  d=d||{};
  if(!visible||!d.valid){
    read.textContent=d.calibrating?"亮度校准中":"";read.className="alignment-line";
    alert.hidden=true;return;
  }
  const warn=Math.abs(d.off)>10;
  read.className="alignment-line"+(warn?" warn":" good");
  read.textContent=warn?(d.off<0?"偏暗 ":"偏亮 ")+Math.abs(d.off)+"%":"亮度正常 "+(d.off>0?"+":"")+d.off+"%";
  if(!warn)lightSnoozeUntil=0;
  const show=d.warning&&Date.now()>=lightSnoozeUntil;
  if(show){
    el("lightTitle").textContent=d.off<0?"画面变暗了":"画面变亮了";
    el("lightText").textContent=d.message+"（±10% 以内算正常）。下一条按 Enter 开始前会自动重新调曝光和增益；"
      +"一直补不回来就检查灯光有没有变、镜头有没有被挡。";
  }
  alert.hidden=!show;
}
el("lightSnooze").onclick=()=>{lightSnoozeUntil=Date.now()+120000;el("lightAlert").hidden=true;};
async function poll(){
  clearTimeout(timer);
  if(document.hidden||polling)return;
  polling=true;
  try{
    const res=await fetch("/api/capture/status",{cache:"no-store"});
    if(!res.ok)throw Error("网页服务未连接");
    state=await res.json();if(document.hidden)return;displayTerminal(state.terminal);showExtraPrograms(state.extraPrograms);
    for(const role of roles){
      const current=state.cameras[role];stream(role);
      const fresh=current.available;
      el(role+"Status").textContent=fresh?current.source+" · 实时":"等待新帧";
      el(role+"Status").classList.toggle("online",fresh);el(role+"Mask").hidden=fresh;
      el(role+"Mask").textContent=state.cameraError||"等待相机新画面";
    }
    el("showReference").hidden=!state.hasReference;
    if(state.hasReference && !referenceImage.src)referenceImage.src="/capture/reference.jpg?t="+Date.now();
    // Model inference with the overhead picture gone: b601_rollout.py holds the arm still and waits.
    el("cameraAlert").hidden=!(state.terminal.prompt||"").startsWith("俯视相机没有画面：");
    draw(state.drift,state.cameras.overhead.available);
    drawLight(state.light,state.cameras.overhead.available);
  }catch(error){
    state=null;displayTerminal({mode:"waiting",keys:[],lines:["与本机网页服务的连接已断开"]});
    for(const role of roles){el(role+"Mask").hidden=false;el(role+"Mask").textContent="实时画面已断开";}
    el("cameraAlert").hidden=true;draw({},false);drawLight({},false);
  }finally{polling=false;if(!document.hidden)timer=setTimeout(poll,650);}
}
async function action(path,data){
  const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-B601-Token":state.token},body:JSON.stringify(data)});
  const j=await r.json();if(!r.ok)throw Error(j.error||"输入失败");
  return j.result;
}
async function send(key){
  if(!state||sending)return;
  if(!state.terminal.keys.includes(key)){el("reply").textContent="当前提示未接受此键";return;}
  sending=true;displayTerminal(state.terminal);
  try{
    await action("/api/capture/input",{key,session:state.terminal.token,requestId:requestId()});
    el("reply").textContent="已送入采集终端 · "+labels[key];el("command").value="";
  }catch(error){el("reply").textContent=error.message;}
  finally{sending=false;if(state)displayTerminal(state.terminal);}
}
function focusTerminal(){
  if(touch)return;
  el("command").focus({preventScroll:true});
}
// 「手机」: open this page to the phone (same port on this PC's network address) and show a QR code.
el("phone").hidden=!onThisPC;
el("phone").onclick=async()=>{
  const body=el("phoneBody"),dialog=el("phoneDialog");
  body.replaceChildren(Object.assign(document.createElement("p"),{className:"more",
    textContent:"正在打开……第一次用时 Windows 可能弹窗问「是否允许更改」，点「是」。"}));
  if(!dialog.open)dialog.showModal();
  if(!state){body.firstChild.textContent="和本机网页服务的连接断了，稍后再试。";return;}
  try{
    const r=await action("/api/phone",{});
    const img=Object.assign(document.createElement("img"),{src:"/phone-qr.png?t="+Date.now(),alt:"二维码"});
    const parts=[img,Object.assign(document.createElement("div"),{className:"url",textContent:r.urls[0]})];
    if(r.urls.length>1)parts.push(Object.assign(document.createElement("p"),{className:"more",
      textContent:"扫了打不开，在手机浏览器里试："+r.urls.slice(1).join("、")}));
    if(r.note)parts.push(Object.assign(document.createElement("p"),{className:"note",textContent:r.note}));
    body.replaceChildren(...parts);
  }catch(e){body.replaceChildren(Object.assign(document.createElement("p"),{className:"note",textContent:e.message}));}
};
el("terminalScreen").addEventListener("click",e=>{
  if(e.target!==el("command")&&!window.getSelection()?.toString()){
    focusTerminal();el("terminalScreen").scrollTop=el("terminalScreen").scrollHeight;
  }
});
el("keys").addEventListener("click",focusTerminal);
el("reference").addEventListener("close",focusTerminal);
el("showReference").onclick=()=>{
  if(!el("reference").open)el("reference").showModal();
  if(!state)return;
  el("showReference").hidden=!state.hasReference;
  if(state.hasReference && !referenceImage.src)referenceImage.src="/capture/reference.jpg?t="+Date.now();
  draw(state.drift,state.cameras.overhead.available);
};
referenceImage.onload=()=>{if(state&&el("reference").open)drawReference(state.drift);};
el("commandForm").onsubmit=e=>{e.preventDefault();send(el("command").value.trim().toLowerCase()||"enter");};
el("command").onkeydown=e=>{
  if(e.isComposing||e.ctrlKey||e.metaKey||e.altKey)return;
  if(e.repeat&&e.key==="Enter"){e.preventDefault();return;}
  const key=e.key==="Escape"?"esc":e.key==="Enter"?"enter":e.key===" "?"space":e.key.toLowerCase();
  if(state&&liveKeys(state.terminal)&&state.terminal.keys.includes(key)){
    e.preventDefault();if(!e.repeat)send(key);
  }
};
// Remember the last chosen recorder (拖动示教 / 主从遥操作) in this browser.
function restoreProgram(){
  try{const saved=localStorage.getItem("b601.program");
    if(saved&&[...el("program").options].some(o=>o.value===saved))el("program").value=saved;}catch(e){}
}
restoreProgram();
// This PC's own programs (rig\local.yaml extra_programs), one group each, added once from the first status.
let extrasShown=false;
function showExtraPrograms(list){
  if(extrasShown||!Array.isArray(list))return;
  extrasShown=true;const groups={};
  for(const p of list){
    if(!groups[p.group]){groups[p.group]=document.createElement("optgroup");groups[p.group].label=p.group;el("program").append(groups[p.group]);}
    groups[p.group].append(new Option(p.group+"："+p.label,p.value));
  }
  if(list.length)restoreProgram();
}
el("program").onchange=()=>{try{localStorage.setItem("b601.program",el("program").value);}catch(e){}};
el("start").onclick=async()=>{if(!state)return;el("start").disabled=true;
  const program=el("program").value;
  try{localStorage.setItem("b601.program",program);}catch(e){}
  try{await action("/api/capture/start",{program});el("reply").textContent="正在启动"+el("program").selectedOptions[0].textContent;focusTerminal();}
  catch(e){el("reply").textContent=e.message;}finally{el("start").disabled=false;}};
function closeStreams(){
  clearTimeout(timer);roles.forEach(r=>el(r).removeAttribute("src"));streamStarted={};
}
document.addEventListener("visibilitychange",()=>document.hidden?closeStreams():poll());
window.addEventListener("pagehide",closeStreams);
window.addEventListener("pageshow",e=>{if(e.persisted)poll();});
focusTerminal();poll();

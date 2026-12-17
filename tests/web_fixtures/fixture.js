"use strict";
/* Dev-only fixture player for web/index.html — loaded only when the page URL has ?fixture=<name>.
   It replays tests/web_fixtures/<name>.json through the page's real message handlers (H.*), answers
   GET /rec/{id} from the file's "recs", and emulates a handful of server replies so the screen can be
   clicked through without a server. Production pages never load this file.

   URL options:  fixture=s0|diff|s1n|s1f|s2   view=setup   tab=a|b|c|d   sel=0..3   dial=-1|0|1   pair=near|far
                 live=1  (stream the result recording at 10 Hz, phase armed)
                 cycle=1 (with live: motor start -> capture -> analysing -> result, like the real flow)
                 dev=file:<example id> | dev=none  (start with a file input / no input instead of the microphone)
                 lang=en
   Emulated commands (enough to click through; anything else shows a toast):
     pause · resume · start · dial · source · replay · cancel
     setup apply / import / meta / record  and  preset  — with the server's busy flag, so the waiting
     indicators can be seen (FX.slow = milliseconds a setup job takes, default 900).
   Works over http (any static server rooted at the repo) and over file:// with Chrome's
   --allow-file-access-from-files (XHR, not fetch). No audio is served: listen buttons report a
   playback failure here — check sound against a real server. */
const FX={data:null, recs:{}, timer:null, seq:0, t0:Date.now(), live:null, base:"", busy:null, slow:900, cyc:false, now:false, sent:[]};
(function(){
  const s=document.currentScript&&document.currentScript.src;
  FX.base=s?s.slice(0,s.lastIndexOf("/")+1):"../tests/web_fixtures/";
})();
function fxGet(url){
  return new Promise((res,rej)=>{
    const x=new XMLHttpRequest();
    x.open("GET",url); x.overrideMimeType("application/json");
    x.onload=()=>{ if(x.status===200||(x.status===0&&x.responseText)){ try{ res(JSON.parse(x.responseText)); }catch(e){ rej(e); } }
                   else rej(new Error("fixture http "+x.status)); };
    x.onerror=()=>rej(new Error("fixture request failed: "+url));
    x.send();
  });
}
FX.rec=function(id){
  const d=FX.recs[id];
  return d?Promise.resolve(JSON.parse(JSON.stringify(d))):Promise.reject(new Error("no fixture rec "+id));
};
/* device object like the server's source.info() */
FX.devOf=function(spec){
  if(spec==="none") return {kind:"none",name:"no input selected",sr:48000,channels:0,index:-1};
  const i=spec.indexOf(":"), kind=i<0?"example":(spec.slice(0,i)==="file"?"example":spec.slice(0,i)), id=i<0?spec:spec.slice(i+1);
  const ex=((S.hello&&S.hello.sources&&S.hello.sources.examples)||(FX.examples||[])).find(x=>x&&String(x.id)===id);
  return {kind:"file",name:id,src:kind,id,label:(ex&&ex.label)||id,url:null,sr:48000,channels:1,ended:false,pos_s:0,dur_s:13};
};
FX.start=function(name){
  fxGet(FX.base+encodeURIComponent(name)+".json").then(data=>{
    FX.data=data; FX.recs=data.recs||{};
    const msgs=JSON.parse(JSON.stringify(data.messages||[]));
    const live=QS.get("live")==="1", dv=QS.get("dev");
    for(const m of msgs){
      if(m.type==="hello"){
        FX.examples=(m.sources&&m.sources.examples)||[];
        if(live){ m.phase="armed"; m.paused=false; }
        if(dv) m.device=FX.devOf(dv);
      }
      dispatch(m);
    }
    if(live){ S.paused=false; S.phase="armed"; renderAll(); }
    if(QS.get("dial")!=null) dispatch({type:"dial",pos:+QS.get("dial"),rings:S.dial.rings});
    if(QS.get("sel")!=null){ S.sel=+QS.get("sel")||0; renderAll(); markStatic(); }
    if(QS.get("pair")) { S.pair=QS.get("pair"); renderAll(); }
    if(QS.get("tab")){ const b=document.querySelector(`#specSeg [data-v="${QS.get("tab")}"]`); if(b) b.click(); }
    if(QS.get("view")==="setup") setView("setup");
    if(live) FX.stream(QS.get("cycle")==="1");
    else FX.status();
    console.info("[fixture] loaded",name,msgs.length,"messages");
  }).catch(e=>{ console.error("[fixture]",e); toast("fixture: "+e.message); });
};
/* status-only stream message (what the server sends while paused) */
FX.st=function(extra){
  const d=S.device||{};
  return Object.assign({paused:S.paused, rev:S.rev, phase:S.phase, purpose:S.purpose||"inspect", cap:null, busy:FX.busy,
    setup_rev:S.setupRev, session_rev:S.sessionRev, counts:S.counts||{setup:0,inspect:0,total:0},
    noise_db:S.setup&&S.setup.noise&&S.setup.noise.done?S.setup.noise.level_db:null, over_noise_db:null,
    dial:S.dial.pos, session_s:Math.floor((Date.now()-FX.t0)/1000)+600,
    src_pos:d.kind==="file"?(FX.live?+(FX.live.i/100).toFixed(2):0):null, src_dur:d.kind==="file"?13:null, src_ended:false,
    slicer_alive:true, src_alive:true, starved_s:0, qdepth:0, resyncs:0}, extra||{});
};
FX.status=function(){ clearInterval(FX.timer); FX.live=null;
  FX.timer=setInterval(()=>dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()}),1000);
  dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()}); };
/* live: replay a recording's display bundle as 10-frame chunks every 100 ms (the click stream format).
   cycle = run the capture flow; FX.now = start the capture at once from the first frame (the server's 'start'). */
FX.stream=function(cycle){
  clearInterval(FX.timer);
  const id=(FX.data.live&&FX.data.live.source)||null;
  const res=(FX.data.messages||[]).find(m=>m.type==="result");
  const disp=(res&&res.disp)||(id&&FX.recs[id]&&FX.recs[id].disp);
  if(!disp){ console.warn("[fixture] no display bundle to stream"); return; }
  const rows=disp.rows, cols=disp.cols, raw=atob(disp.spec);
  const L0={i:0, abs:FX.live?FX.live.abs:0, phase:"armed", cap:null, wait:0, t0col:FX.now?0:(disp.t0_col|0), sec:0};
  const hop=Math.round((disp.hop_s||0.01)*48000);
  FX.now=false;
  FX.live=L0;
  FX.timer=setInterval(()=>{
    if(S.paused){ dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()}); return; }
    const n=10, env=[], b=new Uint8Array(rows*n);
    for(let c=0;c<n;c++){ const k=(L0.i+c)%cols; env.push(disp.env[Math.min(k,disp.env.length-1)]);
      for(let r=0;r<rows;r++) b[r*n+c]=raw.charCodeAt(r*cols+k); }
    let bin=""; for(let q=0;q<b.length;q++) bin+=String.fromCharCode(b[q]);
    const a0=L0.abs, pur=S.purpose&&S.purpose!=="inspect"?S.purpose:"inspect";
    /* capture flow */
    if(cycle&&pur==="inspect"){
      if(L0.phase==="armed"&&L0.i<=L0.t0col&&L0.i+n>L0.t0col){ L0.phase="capturing";
        const t0=a0+(L0.t0col-L0.i)*hop, pre=+Math.min((S.hello&&S.hello.rec&&S.hello.rec.pre_s)||1,(L0.t0col*hop)/48000).toFixed(3);   /* 실제 pre-roll (서버처럼) */
        L0.cap={rec_id:"R0099",t0_abs:t0,t_s:0,dur_s:12,pre_s:pre};
        dispatch({type:"capture",event:"start",rec_id:"R0099",purpose:"inspect",t0_abs:t0,trigger:L0.t0col?"auto":"button",dur_s:12,pre_s:pre}); }
      if(L0.phase==="capturing"){ L0.cap.t_s=Math.max(0,(a0+n*hop-L0.cap.t0_abs)/48000);
        if(L0.cap.t_s>=12){ L0.phase="analysing"; L0.wait=10; dispatch({type:"capture",event:"done",rec_id:"R0099",purpose:"inspect",t0_abs:L0.cap.t0_abs,trigger:"auto",dur_s:12}); } }
      else if(L0.phase==="analysing"&&--L0.wait<=0){
        L0.phase="result";
        const r=JSON.parse(JSON.stringify(res)); r.rev=S.rev+1;
        dispatch(r); L0.i=0; L0.cap=null; L0.phase="armed";
        return;
      }
    }
    L0.i=(L0.i+n)%cols; L0.abs+=n*hop;
    const st=FX.st({phase:L0.phase==="result"?"armed":L0.phase, cap:L0.phase==="capturing"?Object.assign({},L0.cap):null,
                    over_noise_db:S.setup&&S.setup.noise&&S.setup.noise.done?18+Math.random()*4:null});
    dispatch({type:"stream",seq:++FX.seq,env,spec:{b64:btoa(bin),rows,cols:n},a0,g:hop,status:st});
    if(++L0.sec%10===0) FX.axes();
  },100);
};
FX.axes=function(){
  const res=S.result||(FX.data.messages||[]).find(m=>m.type==="result");
  const ax=res&&res.axes; if(!ax) return;
  const v=[], z=[], ok=[];
  for(const a of ax){ const sp=a.spread||Math.abs(a.value||1)*0.05||0.1, x=(a.value||0)+(Math.random()-0.5)*1.2*sp;
    v.push(+x.toFixed(3)); ok.push(true); z.push(a.center!=null&&a.spread?+((x-a.center)/a.spread).toFixed(2):null); }
  dispatch({type:"axes",t_abs:FX.live?FX.live.abs:0,values:v,valid:ok,z});
};
/* a setup job the server would run on its engine thread: busy snapshot now, the finished snapshot FX.slow ms later */
FX.job=function(kind,finish){
  const snap=()=>{ const m=JSON.parse(JSON.stringify(S.setup||{})); m.type="setup"; return m; };
  if(FX.busy){ setTimeout(()=>{ dispatch({type:"error",code:"busy",msg:"setup is busy ("+FX.busy+")"}); dispatch(Object.assign(snap(),{busy:FX.busy})); },30); return; }
  FX.busy=kind;
  setTimeout(()=>dispatch(Object.assign(snap(),{busy:kind})),30);
  setTimeout(()=>{ FX.busy=null; const m=snap(); m.busy=null; if(finish) finish(m); dispatch(m); },FX.slow);
};
/* emulated replies — enough to click through; everything else is logged */
FX.onSend=function(o){
  console.info("[fixture] send",JSON.stringify(o));
  FX.sent.push(o);
  if(o.cmd==="pause"){ dispatch({type:"paused",rev:S.rev+1}); setTimeout(()=>{ S.phase=S.result?"result":"standby"; dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st({paused:true,phase:S.phase})}); },60); }
  else if(o.cmd==="resume"){ dispatch({type:"resume",rev:S.rev+1}); if(!FX.live) FX.stream(FX.cyc||QS.get("cycle")==="1"); }
  else if(o.cmd==="start"){     /* manual start: resume if paused, then capture from this sample */
    if(S.paused||!FX.live){ dispatch({type:"resume",rev:S.rev+1}); FX.now=true; FX.stream(true); }
    else if(FX.live&&FX.live.phase==="armed"){ FX.live.t0col=FX.live.i; } }
  else if(o.cmd==="cancel"){ if(FX.live){ FX.live.phase="armed"; FX.live.cap=null; } S.purpose="inspect";
    dispatch({type:"capture",event:"cancel",rec_id:"R0099",purpose:"inspect",t0_abs:null,trigger:"button",dur_s:12}); }
  else if(o.cmd==="dial") setTimeout(()=>dispatch({type:"dial",pos:o.pos,rings:S.dial.rings}),40);
  else if(o.cmd==="source"||o.cmd==="replay"){
    /* the server answers an input switch with paused + device(standby); a different input also drops the shown result */
    const dev=o.cmd==="source"?FX.devOf(o.kind+":"+o.id):Object.assign({},S.device,{pos_s:0,ended:false});
    setTimeout(()=>{ clearInterval(FX.timer); FX.live=null; FX.cyc=true;
      dispatch({type:"paused",rev:S.rev+1});
      dispatch({type:"device",device:dev,inputs:S.inputs,standby:true});
      if(o.cmd==="source") dispatch({type:"result_clear"});
      FX.status(); },50); }
  else if(o.cmd==="setup"&&o.action==="apply"&&S.setup) FX.job("apply",m=>{ m.dirty=false; m.applied_rev=(m.applied_rev||0)+1; });
  else if(o.cmd==="setup"&&o.action==="import"&&S.setup) FX.job("import",m=>{
    const list=o.role==="fault"?(m.faults=m.faults||[]):o.role==="normal"?(m.normals=m.normals||[]):null;
    m.setup_rev=(m.setup_rev||0)+1; m.dirty=true;
    if(list){ const id="R9"+String(100+list.length), label=(o.role==="fault"?"F":"N")+(list.length+1);
      list.push({id,label,check:{ok:true,flags:[]},s:null,memo:"",stored:false}); if(Array.isArray(m.order)) m.order.push(o.role); }
    else m.noise=Object.assign({},m.noise||{},{done:true,id:"R9000",level_db:-58,ok:true}); });
  else if(o.cmd==="preset") FX.job("preset",null);
  else if(o.cmd==="setup"&&o.action==="record"){ dispatch({type:"resume",rev:S.rev+1}); if(!FX.live) FX.stream(false); }
  else if(o.cmd==="setup"&&o.action==="meta"&&S.setup){ const m=JSON.parse(JSON.stringify(S.setup)); m.type="setup"; m.setup_rev=(m.setup_rev||0)+1;
    for(const f of m.faults||[]) if(f.id===o.id){ if(o.memo!==undefined) f.memo=o.memo; m.dirty=true; }
    setTimeout(()=>dispatch(m),40); }
  else toast("fixture: '"+o.cmd+(o.action?" "+o.action:"")+"' is not emulated");
};

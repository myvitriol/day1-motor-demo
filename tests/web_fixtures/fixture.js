"use strict";
/* Dev-only fixture player for web/index.html — loaded only when the page URL has ?fixture=<name>.
   It replays tests/web_fixtures/<name>.json through the page's real message handlers (H.*), answers
   GET /rec/{id} from the file's "recs", and emulates a handful of server replies so the screen can be
   clicked through without a server. Production pages never load this file.

   URL options:  fixture=s0|diff|s1n|s1f|s2   view=setup   tab=a|b|c|d   sel=0..3   dial=-1|0|1   pair=near|far
                 live=1  (stream the result recording at 10 Hz, phase armed)
                 cycle=1 (with live: motor start -> capture -> analysing -> result, like the real flow)
                 lang=en
   Works over http (any static server rooted at the repo) and over file:// with Chrome's
   --allow-file-access-from-files (XHR, not fetch). */
const FX={data:null, recs:{}, timer:null, seq:0, t0:Date.now(), live:null, base:""};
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
FX.start=function(name){
  fxGet(FX.base+encodeURIComponent(name)+".json").then(data=>{
    FX.data=data; FX.recs=data.recs||{};
    const msgs=JSON.parse(JSON.stringify(data.messages||[]));
    const live=QS.get("live")==="1";
    for(const m of msgs){
      if(live&&m.type==="hello"){ m.phase="armed"; m.paused=false; }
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
  return Object.assign({paused:S.paused, rev:S.rev, phase:S.phase, purpose:S.purpose||"inspect", cap:null,
    setup_rev:S.setupRev, session_rev:S.sessionRev, counts:S.counts||{setup:0,inspect:0,total:0},
    noise_db:S.setup&&S.setup.noise&&S.setup.noise.done?S.setup.noise.level_db:null, over_noise_db:null,
    dial:S.dial.pos, session_s:Math.floor((Date.now()-FX.t0)/1000)+600, src_pos:null, src_dur:null, src_ended:false,
    slicer_alive:true, src_alive:true, starved_s:0, qdepth:0, resyncs:0}, extra||{});
};
FX.status=function(){ clearInterval(FX.timer); FX.timer=setInterval(()=>dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()}),1000);
  dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()}); };
/* live: replay a recording's display bundle as 10-frame chunks every 100 ms (the click stream format) */
FX.stream=function(cycle){
  clearInterval(FX.timer);
  const id=(FX.data.live&&FX.data.live.source)||null;
  const res=(FX.data.messages||[]).find(m=>m.type==="result");
  const disp=(res&&res.disp)||(id&&FX.recs[id]&&FX.recs[id].disp);
  if(!disp){ console.warn("[fixture] no display bundle to stream"); return; }
  const rows=disp.rows, cols=disp.cols, raw=atob(disp.spec);
  const L0={i:0, abs:0, phase:"armed", cap:null, wait:0, t0col:disp.t0_col|0, sec:0};
  const hop=Math.round((disp.hop_s||0.01)*48000);
  FX.live=L0;
  FX.timer=setInterval(()=>{
    if(S.paused){ dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()}); return; }
    const n=10, env=[], b=new Uint8Array(rows*n);
    for(let c=0;c<n;c++){ const k=(L0.i+c)%cols; env.push(disp.env[Math.min(k,disp.env.length-1)]);
      for(let r=0;r<rows;r++) b[r*n+c]=raw.charCodeAt(r*cols+k); }
    let bin=""; for(let q=0;q<b.length;q++) bin+=String.fromCharCode(b[q]);
    const a0=L0.abs;
    /* capture flow */
    if(cycle){
      if(L0.phase==="armed"&&L0.i<=L0.t0col&&L0.i+n>L0.t0col){ L0.phase="capturing";
        const t0=a0+(L0.t0col-L0.i)*hop, pre=+Math.min((S.hello&&S.hello.rec&&S.hello.rec.pre_s)||1,t0/48000).toFixed(3);   /* 실제 pre-roll (서버처럼) */
        L0.cap={rec_id:"R0099",t0_abs:t0,t_s:0,dur_s:12,pre_s:pre};
        dispatch({type:"capture",event:"start",rec_id:"R0099",purpose:"inspect",t0_abs:t0,trigger:"auto",dur_s:12,pre_s:pre}); }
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
  const ax=S.result&&S.result.axes; if(!ax) return;
  const v=[], z=[], ok=[];
  for(const a of ax){ const sp=a.spread||Math.abs(a.value||1)*0.05||0.1, x=(a.value||0)+(Math.random()-0.5)*1.2*sp;
    v.push(+x.toFixed(3)); ok.push(true); z.push(a.center!=null&&a.spread?+((x-a.center)/a.spread).toFixed(2):null); }
  dispatch({type:"axes",t_abs:FX.live?FX.live.abs:0,values:v,valid:ok,z});
};
/* emulated replies — enough to click through; everything else is logged */
FX.onSend=function(o){
  console.info("[fixture] send",JSON.stringify(o));
  if(o.cmd==="pause"){ dispatch({type:"paused",rev:S.rev+1}); setTimeout(()=>{ S.phase=S.result?"result":"standby"; dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st({paused:true,phase:S.phase})}); },60); }
  else if(o.cmd==="resume"){ dispatch({type:"resume",rev:S.rev+1}); if(!FX.live) FX.stream(QS.get("cycle")==="1"); }
  else if(o.cmd==="dial") setTimeout(()=>dispatch({type:"dial",pos:o.pos,rings:S.dial.rings}),40);
  else if(o.cmd==="setup"&&o.action==="apply"&&S.setup){ const m=JSON.parse(JSON.stringify(S.setup)); m.type="setup"; m.dirty=false; m.applied_rev=(m.applied_rev||0)+1; setTimeout(()=>dispatch(m),40); }
  else if(o.cmd==="setup"&&o.action==="meta"&&S.setup){ const m=JSON.parse(JSON.stringify(S.setup)); m.type="setup"; m.setup_rev=(m.setup_rev||0)+1;
    for(const f of m.faults||[]) if(f.id===o.id){ if(o.stored!==undefined) f.stored=o.stored; if(o.memo!==undefined) f.memo=o.memo; m.dirty=true; }
    setTimeout(()=>dispatch(m),40); }
  else toast("fixture: '"+o.cmd+(o.action?" "+o.action:"")+"' is not emulated");
};

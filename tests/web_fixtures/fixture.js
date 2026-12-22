"use strict";
/* Dev-only fixture player for web/index.html — loaded only when the page URL has ?fixture=<name>.
   It replays tests/web_fixtures/<name>.json (written by make_fixtures.py: real engine outputs in the v2 messages) through
   the page's own message handlers (H.*), answers GET /rec/{id} from the file's "recs", and emulates the server's take flow
   (listening → finishing → result) so the screen can be clicked through without a server. Production pages never load it.

   URL options:  fixture=<name>  view=setup|log  tab=a|b|c|d  sel=0..3  dial=-1|0|1  lang=en
                 pick=<label>    with view=log: open this recording (M02 …) instead of the newest
                 noresult=1      the reference is applied but nothing has been inspected yet
                 live=1          start listening at once (the fixture's take streams at 10 Hz)
                 at=<s>          with live: jump to this many seconds into the take (its windows arrive at once)
                 hold=1          with live: stop the clock at <at> (for layout measurements)
                 speed=<n>       with live: run the clock n times faster
                 purpose=noise|normal|fault   with live: a setup recording instead of an inspection
                 again=1         with live: a new reference was just applied, what was heard so far is being measured again
                 stop=1          with live: stop at <at> and show what the engine had said until then
                 dev=file:<example id> | dev=none   start with a file input / no input instead of the microphone
                 pending=1       a new reference was just applied: the old result is gone, the re-measured one is not here yet
                 lad=short|samples|state|hold|error   the server sent no sensitivity steps, for this reason
                 near=null|list  the result names no nearest reference, in that shape (null or an empty list)
                 input=off|floor quiet=<s>   with live: from this second of the take the input goes quiet — off: digital silence, the
                                 server sends no 1 s values and keeps the last level; floor: only the input's own noise, the 1 s values
                                 are empty and the level is far under the room noise
   Emulated commands: resume · pause · cancel · dial · source · replay (both with or without "start") · setup (record · apply · import ·
   meta · delete · reset) · preset, with the server's busy flag (FX.slow = milliseconds a setup job takes). FX.sent keeps every command the
   page sent. Like the server: a start without the current source number is refused, pause and cancel of a take that is not running change
   nothing, and a new reference applied during a take clears what was measured and sends its windows again with the new applied_rev.
   Works over http (any static server rooted at the repo). No audio is served: listen buttons report a playback failure here —
   check sound against a real server. */
const FX={data:null, recs:{}, timer:null, seq:0, t0:Date.now(), live:null, base:"", busy:null, slow:900, sent:[], abs:480000, nid:90,
          ex:[], speed:1, srcRev:1};
(function(){
  const s=document.currentScript&&document.currentScript.src;
  FX.base=s?s.slice(0,s.lastIndexOf("/")+1):"../tests/web_fixtures/";
})();
const fxCopy=o=>JSON.parse(JSON.stringify(o));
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
  return d?Promise.resolve(fxCopy(d)):Promise.reject(new Error("no fixture rec "+id));
};
/* device object like the server's source.info() */
FX.devOf=function(spec){
  if(spec==="none") return {kind:"none",name:"no input selected",sr:48000,channels:0,index:-1};
  const i=spec.indexOf(":"), kind=i<0||spec.slice(0,i)==="file"?"example":spec.slice(0,i), id=i<0?spec:spec.slice(i+1);
  const ex=FX.ex.find(x=>x&&String(x.id)===id);
  return {kind:"file",name:id,src:kind,id,label:(ex&&ex.label)||id,url:null,sr:48000,channels:1,ended:false,pos_s:0,dur_s:(ex&&ex.dur_s)||30};
};
/* the input and its number (+1 at every change). A start command carries the number its page saw; when that is missing or another tab has
   changed the input since, the server starts nothing and answers with the error and the current input */
/* commands are answered one after the other, as on the server: a cancel sent right after "pick a file" is handled after that switch */
FX.later=(fn,ms)=>{ const now=Date.now(), at=Math.max(now+ms,(FX.due||0)+1); FX.due=at; setTimeout(fn,at-now); };
FX.srcState=d=>{ const dev=Object.assign({},d,{rev:FX.srcRev}); return {device:dev,source:dev,source_rev:FX.srcRev}; };
FX.refused=o=>{ if(o.source_rev===FX.srcRev) return false;
  FX.later(()=>{ const run=!!(FX.live&&!FX.live.done), r=run?null:S.result;
    dispatch({type:"error",code:"source_changed",msg:"the input was changed - no take started"});
    dispatch(Object.assign({type:"device",inputs:S.inputs},run||r?{}:{standby:true},FX.srcState(FX.other||S.device))); dispatch({type:run?"resume":"paused",rev:S.rev});
    if(r&&!r.pending) dispatch(fxCopy(r)); },30);
  return true; };
/* pause · cancel name the take their page shows. Another take (or none) is running: nothing changes, the page gets the current state */
FX.notMine=o=>{ const L0=FX.live; if(o.take_id==null||(L0&&!L0.done&&L0.id===o.take_id)) return false;
  setTimeout(()=>{ dispatch({type:L0&&!L0.done?"resume":"paused",rev:S.rev}); if(!L0&&S.result&&!S.result.pending) dispatch(Object.assign({},S.result,{rev:S.rev})); },30);
  return true; };
/* one window of the running take, as the server sends it: which take, how many so far, measured against which reference */
FX.win=function(k){ const L0=FX.live, w=fxCopy(FX.data.live.windows[k]); return Object.assign(w,{take_id:L0.id,purpose:L0.pur,n_win:k+1,applied_rev:S.appliedRev}); };
FX.msg=type=>(FX.data.messages||[]).find(m=>m.type===type)||null;
/* the file's result / variants for the take that was inspected last. Every inspection gets its own take id, as on the server; the first one
   keeps the id of the file */
FX.cur=null; FX.runs=0;
/* the display bundle of a take that was stopped early: its first t seconds */
FX.crop=(d,t)=>{ if(!d||!(d.dur_s>t)) return d; const k=Math.max(1,Math.round(d.cols*t/d.dur_s)), raw=atob(d.spec); let s=""; for(let r=0;r<d.rows;r++) s+=raw.substr(r*d.cols,k);
  return Object.assign(d,{spec:btoa(s),cols:k,env:d.env.slice(0,k),dur_s:+t.toFixed(2)}); };
FX.mine=type=>{ const m=FX.msg(type), lv=FX.data.live; return m&&lv&&FX.cur&&FX.cur!==lv.take_id?JSON.parse(JSON.stringify(m).split(lv.take_id).join(FX.cur)):m?fxCopy(m):null; };
FX.start=function(name){
  fxGet(FX.base+encodeURIComponent(name)+".json").then(data=>{
    FX.data=data; FX.recs=data.recs||{}; FX.speed=Math.max(0.25,+QS.get("speed")||1);
    const live=QS.get("live")==="1", dv=QS.get("dev"), none=QS.get("noresult")==="1"||live;
    FX.runs=none?0:1;        /* the file's own take is on the screen already: the next one gets another id */
    for(const m of fxCopy(data.messages||[])){
      if(none&&(m.type==="result"||m.type==="variants")) continue;
      if(m.type==="variants"&&QS.get("lad")) Object.assign(m,{ladder:[],reason:QS.get("lad")});
      if(m.type==="result"&&QS.get("near")) m.nearest=QS.get("near")==="list"?[]:null;
      if(m.type==="hello"){ FX.ex=(m.sources&&m.sources.examples)||[]; if(dv) m.device=FX.devOf(dv); Object.assign(m,FX.srcState(m.device)); }
      dispatch(m);
    }
    if(QS.get("dial")!=null) dispatch({type:"dial",pos:+QS.get("dial"),margins:S.dial.margins});
    if(QS.get("sel")!=null){ S.sel=+QS.get("sel")||0; renderAll(); markStatic(); }
    if(QS.get("tab")){ const b=document.querySelector(`#specSeg [data-v="${QS.get("tab")}"]`); if(b) b.click(); }
    if(QS.get("view")==="setup") setView("setup");
    if(QS.get("view")==="log"){ setView("log"); const x=QS.get("pick")&&LOG.rows.find(r=>r.label===QS.get("pick")); if(x){ logPick(x.id); renderLog(); } }
    if(QS.get("pending")==="1") dispatch({type:"result_clear",reason:"reference"});
    if(live) FX.run({purpose:QS.get("purpose")||"inspect", at:+QS.get("at")||0, hold:QS.get("hold")==="1", input:QS.get("input"), quiet:+QS.get("quiet")||0});
    else FX.idle();
    if(live&&QS.get("again")==="1") dispatch({type:"result_clear",reason:"reference"});
    if(live&&QS.get("stop")==="1") FX.finish();
    FX.ready=true;
    console.info("[fixture] loaded",name,(data.messages||[]).length,"messages");
  }).catch(e=>{ console.error("[fixture]",e); toast("fixture: "+e.message); });
};
/* status block of a stream message */
FX.st=function(extra){
  const d=S.device||{}, L0=FX.live, ap=S.setup&&S.setup.applied, t=L0?+L0.t.toFixed(2):null;
  return Object.assign({paused:S.paused, rev:S.rev, phase:S.phase, purpose:S.purpose||"inspect", take:null, busy:FX.busy,
    setup_rev:S.setupRev, applied_rev:S.appliedRev, session_rev:S.sessionRev, counts:S.counts||{setup:0,inspect:0,total:0},
    noise_db:ap&&ap.noise?ap.noise.level_db:null, over_noise_db:null, dial:S.dial.pos, session_s:Math.floor((Date.now()-FX.t0)/1000)+600,
    src_pos:d.kind==="file"?(L0?t:0):null, src_dur:d.kind==="file"?d.dur_s:null, src_ended:!!(d.kind==="file"&&d.ended),
    slicer_alive:true, src_alive:true, starved_s:0, qdepth:0, resyncs:0}, extra||{});
};
/* status-only stream messages (what the server sends while nothing is recorded) */
FX.idle=function(){
  clearInterval(FX.timer); FX.live=null;
  const tick=()=>dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st()});
  FX.timer=setInterval(tick,1000); tick();
};
/* One take through the real order of messages: take start → stream (10 Hz) + axes (1 Hz) + window (every hop after the first
   10 s) → take done → finishing → result. The sound, the windows and the 1 s values are the fixture take's own. */
FX.run=function(o){
  o=o||{}; clearInterval(FX.timer);
  const lv=FX.data.live, pur=o.purpose||"inspect", tk=S.hello.takes, res=FX.msg("result");
  if(!lv){ console.warn("[fixture] this file has no take to stream"); return; }
  const first=!(S.setup&&(S.setup.normals||[]).length);
  const goal=S.device&&S.device.kind==="file"?S.device.dur_s:pur==="noise"?tk.noise_s:pur==="normal"?(first?tk.ref_s:tk.normal_s):pur==="fault"?tk.sample_s:tk.inspect_s;
  const label=pur==="inspect"?res.rec.label:pur==="noise"?"noise":pur==="normal"?"N"+((S.setup.normals||[]).length+1):"F"+((S.setup.faults||[]).length+1);
  const id=pur==="inspect"?(FX.cur=FX.runs++?"R7"+String(100+FX.runs):lv.take_id):"R90"+(++FX.nid), G=480, raw=atob(lv.disp.spec), rows=lv.disp.rows, cols=lv.disp.cols;
  const qk=o.input==="off"||o.input==="floor"?o.input:null, qa=+o.quiet||0, quiet=s=>!!qk&&s>=qa;
  const over=()=>{ const ap=S.setup&&S.setup.applied; if(!(ap&&ap.noise)) return null;
    return !quiet(L0.t)?20.4+0.6*Math.sin(L0.i/90):qk==="floor"?-58.3:20.4+0.6*Math.sin(qa*100/90); };
  /* the ladder of the shown result is not computed yet: the server skips it and says so (final for now); it computes it again only if this
     new take is thrown away and that result is shown again (FX.drop) */
  if(FX.var&&FX.var.timer){ clearTimeout(FX.var.timer); FX.var.timer=null; const s=FX.var.msg;
    dispatch({type:"variants",take_id:s.take_id,applied_rev:s.applied_rev,band:s.band,windows:null,r0:null,r0_ring_in:null,ladder:[],reason:"skipped"}); }
  const L0=FX.live={t:0, i:0, n:0, sec:0, t0:FX.abs, id, pur, label, goal, done:false, hold:!!o.hold, at:o.at||0, ax:null, hb:0};
  dispatch({type:"take",event:"start",take_id:id,purpose:pur,target_s:goal,dur_s:null,trigger:S.device&&S.device.kind==="file"?"file":"button",label});
  const feed=n=>{
    const env=[], b=new Uint8Array(rows*n);
    for(let c=0;c<n;c++){ const k=(L0.i+c)%cols, q=quiet((L0.i+c)*G/48000);
      env.push(!q?lv.disp.env[Math.min(k,lv.disp.env.length-1)]:qk==="floor"&&(L0.i+c)%3?[-0.0001,0.0001]:[0,0]);
      for(let r=0;r<rows;r++) b[r*n+c]=q?0:raw.charCodeAt(r*cols+k); }
    let bin=""; for(let q=0;q<b.length;q++) bin+=String.fromCharCode(b[q]);
    const a0=FX.abs; L0.i+=n; FX.abs+=n*G; L0.t=L0.i*G/48000;
    dispatch({type:"stream",seq:++FX.seq,env,spec:{b64:btoa(bin),rows,cols:n},a0,g:G,
      status:FX.st({paused:false,phase:"listening",purpose:pur,take:FX.tk(),over_noise_db:over()})});
  };
  const due=()=>{
    if(pur!=="noise") while(lv.windows.length>L0.n&&10+2.5*L0.n<=L0.t+1e-6)dispatch(FX.win(L0.n++));
    const s=Math.floor(L0.t); if(s>L0.sec&&lv.axes.length){ L0.sec=s;
      L0.ax=!quiet(s)?Object.assign(fxCopy(lv.axes[(s-1)%lv.axes.length]),{t_abs:FX.abs})
           :qk==="floor"?{type:"axes",t_abs:FX.abs,values:[null,null,null,null,null],valid:[false,false,false,false,false],z:[null,null,null,null,null]}:null;
      if(L0.ax) dispatch(fxCopy(L0.ax)); }
  };
  if(L0.at>0){ while(L0.t<L0.at-1e-6){ feed(Math.min(100,Math.round((L0.at-L0.t)*100))); due(); } }
  FX.timer=setInterval(()=>{
    if(L0.hold){ dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st({paused:false,phase:"listening",purpose:pur,take:FX.tk(),over_noise_db:over()})});
      if(++L0.hb%10===0&&L0.ax){ L0.ax.t_abs+=48000; dispatch(fxCopy(L0.ax)); }       /* the take clock stands still for the picture; the 1 s values keep coming, each a new second (as from a server) */
      return; }
    feed(Math.max(1,Math.round(10*FX.speed))); due();
    if(L0.t>=goal) FX.finish();
  },100);
};
FX.tk=()=>{ const L0=FX.live; return L0?{id:L0.id,purpose:L0.pur,label:L0.label,t_s:+Math.min(L0.t,L0.goal).toFixed(2),target_s:L0.goal,n_win:L0.n}:null; };
/* the take ended (target, end of the file, or stopped after 10 s): finishing, then the result — or the setup row it became */
FX.finish=function(){
  const L0=FX.live; if(!L0||L0.done) return; L0.done=true; clearInterval(FX.timer);
  const tk=FX.tk();
  if(S.device&&S.device.kind==="file"&&L0.t>=S.device.dur_s) S.device.ended=true;
  dispatch({type:"take",event:"done",take_id:L0.id,purpose:L0.pur,target_s:L0.goal,dur_s:+L0.t.toFixed(2),trigger:"button"});
  dispatch({type:"stream",seq:++FX.seq,env:null,spec:null,status:FX.st({phase:"finishing",take:tk})});
  setTimeout(()=>{
    if(FX.live!==L0) return;        /* another input was picked while it was finishing */
    FX.live=null;
    if(L0.pur==="inspect"){
      const r=FX.mine("result"), n=L0.n, v=FX.mine("variants"), full=n>=r.windows.length; Object.assign(r,{rev:S.rev+1,applied_rev:S.appliedRev});
      if(!full){        /* stopped early: what the engine had said after the last window that was heard */
        const w=FX.data.live.windows[n-1].take; r.windows=r.windows.slice(0,n); Object.assign(r.rec,{n_win:n,n_valid:w.n_valid,n_block:Math.floor(L0.t/10),n_block_valid:w.n_block_valid,dur_s:+L0.t.toFixed(1)});
        const few=(w.n_valid|0)<(S.hello.engine&&S.hello.engine.take_min_valid||2);
        if(few){        /* fewer usable windows than the engine needs for a take: the final verdict is held ('few'), whatever the running one said */
          const fl=(w.hold&&w.hold!=="few"&&w.hold!=="no_ref"?[w.hold]:[]).concat(["few"]);
          Object.assign(r.verdict,{kind:"hold",hold:fl[0],r:null,T:null,thr:null,G_emb:null,G_band:null,r_emb:null,r_band:null,fixed:{emb:null,band:null},A:null,
            top:null,top_axis:null,n_in:null,n_out:null,ring_in:{"-1":null,"0":null,"1":null},margin:null,far_ref:null,far_ratio:null,provisional:true,unit_based:false});
          r.rec.check={ok:false,flags:fl,n_win:n,n_valid:w.n_valid|0,counts:{}};
          if(r.map&&r.map.self) Object.assign(r.map.self,{r:null,deg:null,dir:false,trail:[]});
        }else for(const k of ["kind","hold","r","T","G_emb","G_band","r_emb","r_band","fixed","ring_in","n_in","n_out","provisional"]) if(w[k]!==undefined) r.verdict[k]=w[k];
        for(const a of r.axes) a.dist=a.dist.slice(0,n); if(!few&&r.map.self&&r.map.self.trail){ r.map.self.trail=r.map.self.trail.slice(0,n); r.map.self.r=w.r; } r.diff=null; r.box=null;
        FX.crop(r.disp,L0.t); for(const q of v&&v.ladder||[]) FX.crop(q.disp,L0.t); }
      dispatch(r);
      if(v){ const vm=Object.assign(v,{applied_rev:r.applied_rev},r.rec.n_block_valid<2?{ladder:[],windows:null,r0:null,r0_ring_in:null,reason:"short"}:{});
        FX.var={msg:vm,timer:setTimeout(()=>{ FX.var=null; if(S.result&&S.result.rec.id===vm.take_id) dispatch(fxCopy(vm)); },FX.slow)}; }
    }else{ S.paused=true; S.phase=S.result?"result":"standby"; FX.addRow(L0.pur,L0.id,L0.label,+L0.t.toFixed(1),L0.n); }
    FX.idle();
  },Math.max(250,FX.slow/FX.speed));
};
FX.drop=function(why){          /* the running take is thrown away: cancel · stopped before 10 s · another input */
  const L0=FX.live; clearInterval(FX.timer); FX.live=null;
  if(L0&&!L0.done) dispatch({type:"take",event:why,take_id:L0.id,purpose:L0.pur,target_s:L0.goal,dur_s:+L0.t.toFixed(2),trigger:"button"});
  /* the skipped ladder's result is the shown result again: computed now and sent a moment later */
  const sk=FX.var; if(L0&&!L0.done&&sk&&!sk.timer&&why!=="source") sk.timer=setTimeout(()=>{ FX.var=null; if(!FX.live&&S.result&&S.result.rec.id===sk.msg.take_id) dispatch(fxCopy(sk.msg)); },FX.slow);
};
FX.stop=function(why){ if(!FX.live) return; FX.drop(why); FX.idle(); };
const fxSetup=()=>{ const m=fxCopy(S.setup||{}); m.type="setup"; return m; };
/* a recording that went into the draft: a new row, and what the server would unlock */
FX.addRow=function(role,id,label,dur,nWin,motor){
  const m=fxSetup(); m.setup_rev=(m.setup_rev||0)+1; m.dirty=true; m.busy=null;
  if(role==="noise") m.noise=Object.assign({},m.noise||{},{done:true,id,level_db:-38,ok:true});
  else{ const row={id,label,motor:motor||null,dur_s:dur,n_win:nWin,n_valid:nWin,n_block:Math.floor(dur/10),n_block_valid:Math.floor(dur/10),check:{ok:true,flags:[]},applied:false,used:null,reason:null,r:null};
    if(role==="normal") (m.normals=m.normals||[]).push(Object.assign(row,{dup_of:null})); else (m.faults=m.faults||[]).push(Object.assign(row,{memo:""}));
    (m.order=m.order||[]).push(role); }
  FX.unlock(m); dispatch(m);
};
FX.unlock=function(m){
  const ns=m.normals||[], keys=new Set(ns.map(x=>x.motor||x.id)), nb=ns.reduce((s,x)=>s+(x.n_block||0),0), nf=(m.faults||[]).length;
  const st=keys.size>=5?"range":keys.size===1&&nb>=6?"base":keys.size?"diff":nf?"faults":"s0";
  m.draft={state:st,scene:st==="base"?"S":st==="range"?"M":null,n_motor:keys.size,n_block:nb,n_fault:nf};
  m.unlocked={observe:true,base:st==="base",diff:st==="diff",range:st==="range",samples:nf>0,sensitivity:(st==="base"||st==="range")&&!nf};
};
/* a setup job the server would run on its engine thread: busy snapshot now, the finished snapshot FX.slow ms later */
FX.job=function(kind,finish){
  if(FX.busy){ setTimeout(()=>{ dispatch({type:"error",code:"busy",msg:"setup is busy ("+FX.busy+")"}); dispatch(Object.assign(fxSetup(),{busy:FX.busy})); },30); return; }
  FX.busy=kind;
  setTimeout(()=>dispatch(Object.assign(fxSetup(),{busy:kind})),30);
  setTimeout(()=>{ FX.busy=null; const m=fxSetup(); m.busy=null; if(finish) finish(m); dispatch(m); },FX.slow);
};
/* emulated replies — enough to click through */
FX.onSend=function(o){
  FX.sent.push(o); console.info("[fixture] send",JSON.stringify(o));
  const c=o.cmd, a=o.action;
  if(c==="resume"){ if(FX.refused(o)) return; FX.later(()=>{ if(FX.live){ dispatch({type:"resume",rev:S.rev}); return; } dispatch({type:"resume",rev:S.rev+1}); FX.run({purpose:"inspect"}); },30); }
  else if((c==="pause"||c==="cancel")&&FX.notMine(o)) return;
  else if(c==="pause") FX.later(()=>{ const L0=FX.live; dispatch({type:"paused",rev:S.rev+1}); if(L0&&!L0.done){ if(L0.t>=10) FX.finish(); else FX.stop("short"); } },20);
  else if(c==="cancel") FX.later(()=>FX.stop("cancel"),20);
  else if(c==="dial") setTimeout(()=>dispatch({type:"dial",pos:o.pos,margins:S.dial.margins}),40);
  else if(c==="source"||c==="replay"){
    if(c==="replay"&&FX.refused(o)) return;      /* replay names the input its page saw: another tab changed it -> nothing is replayed */
    /* an input switch throws the running take away; a different input also drops the shown result. With "start" the new take begins in the
       same step: take cancel (if any) -> device -> resume -> take start. Without it the input waits: paused -> device(standby) */
    const dev=c==="source"?FX.devOf(o.kind+":"+o.id):Object.assign({},S.device,{pos_s:0,ended:false});
    FX.later(()=>{ FX.drop("cancel"); if(!o.start) dispatch({type:"paused",rev:S.rev+1});
      if(c==="source") dispatch({type:"result_clear",reason:"source"});
      FX.srcRev++; dispatch(Object.assign({type:"device",inputs:S.inputs},FX.srcState(dev),o.start?{}:{standby:true}));
      if(o.start){ dispatch({type:"resume",rev:S.rev+1}); FX.run({purpose:"inspect"}); } else FX.idle(); },50); }
  else if(c==="device"){ const x=(S.inputs||[]).find(i=>i.index===o.index)||S.inputs[0];
    FX.later(()=>{ dispatch({type:"paused",rev:S.rev+1}); dispatch({type:"result_clear",reason:"source"}); FX.srcRev++;
      dispatch(Object.assign({type:"device",inputs:S.inputs,standby:true},FX.srcState({kind:"mic",name:x.name,sr:48000,channels:x.channels,index:x.index}))); },50); }
  else if(c==="preset") FX.job("preset",null);
  else if(c==="setup"&&a==="apply") FX.job("apply",m=>{ m.dirty=false; m.applied_rev=(m.applied_rev||0)+1;
    /* what was measured against the old reference is cleared first, then the new setup is announced, then the same take follows: its windows
       so far while it is still running, or the shown take measured again a moment later */
    const L0=FX.live, was=S.result&&S.result.rec?S.result.rec.id:null, rv=m.applied_rev; if(!was&&!L0) return;
    dispatch({type:"result_clear",reason:"reference"});
    if(L0) setTimeout(()=>{ for(let k=0;k<L0.n&&FX.live===L0&&L0.pur!=="noise";k++) dispatch(FX.win(k)); },Math.max(20,FX.slow/3));
    else setTimeout(()=>{ const r=FX.mine("result"); if(r&&r.rec.id===was&&!FX.live) dispatch(Object.assign(r,{rev:S.rev,applied_rev:rv})); },FX.slow+20); });
  else if(c==="setup"&&a==="import") FX.job("import",m=>{ const ex=FX.ex.find(x=>x.id===o.id)||{dur_s:30};
    setTimeout(()=>FX.addRow(o.role,"R91"+(++FX.nid),o.role==="normal"?"N"+((m.normals||[]).length+1):"F"+((m.faults||[]).length+1),ex.dur_s,Math.max(0,Math.floor((ex.dur_s-10)/2.5)+1),ex.motor),20); });
  else if(c==="setup"&&a==="record"){ if(!FX.refused(o)) FX.later(()=>{ dispatch({type:"resume",rev:S.rev+1}); FX.run({purpose:o.role}); },30); }
  else if(c==="setup"&&(a==="meta"||a==="delete"||a==="reset")){ const m=fxSetup(); m.setup_rev=(m.setup_rev||0)+1; m.dirty=true;
    if(a==="meta") for(const f of m.faults||[]){ if(f.id===o.id) f.memo=o.memo; }
    if(a==="delete"){ m.normals=(m.normals||[]).filter(x=>x.id!==o.id); m.faults=(m.faults||[]).filter(x=>x.id!==o.id); m.order=m.normals.map(()=>"normal").concat(m.faults.map(()=>"fault")); }
    if(a==="reset"){ m.normals=[]; m.faults=[]; m.order=[]; m.noise={done:false}; }
    FX.unlock(m); setTimeout(()=>dispatch(m),40); }
  else toast("fixture: '"+c+(a?" "+a:"")+"' is not emulated");
};

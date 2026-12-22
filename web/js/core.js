"use strict";
/* core — 공유 상태 · WebSocket · 캔버스 등록 · 헤더 · 화면 전환 · 렌더 루프.
   Python 이 오디오 · 엔진 · 모든 상태의 주인이다. 이 페이지는 받은 것을 그리고 들려줄 뿐이다
   (click 데모와 같은 원칙). 판정 · 잠금 여부는 서버가 정하고, 페이지는 문장을 코드와 숫자로 조립한다.

   흐름(정속 모터): 정지 → 듣는 중(누르는 순간부터 녹음이다) → 정리 → 결과. 녹음은 10초 단위로 잘려 2.5초마다 하나씩
   들어오고(window 메시지), 첫 10초 뒤부터 판정이 떠서 쌓일수록 굳는다. */
const $ = id => document.getElementById(id);
const QS = new URLSearchParams(location.search);

/* viridis — click 과 같은 LUT (마지막 값 중복: VIR[i+1] 이 늘 있게) */
const VIR=[[68,1,84],[71,13,96],[72,24,106],[72,35,116],[70,47,124],[66,58,130],[62,68,134],
[57,79,138],[52,89,140],[47,98,141],[43,107,142],[39,116,143],[36,124,143],[33,133,144],
[30,141,144],[28,150,144],[26,158,143],[26,166,141],[29,174,138],[36,182,133],[46,189,127],
[59,196,119],[74,202,110],[91,208,99],[110,213,87],[130,218,73],[151,222,58],[173,225,43],
[195,227,30],[216,228,24],[236,228,30],[253,231,37],[253,231,37]];
function virRGB(v,o,a){const x=Math.max(0,Math.min(.9999,v))*31,i=x|0,f=x-i,p=VIR[i],q=VIR[i+1]||p;
  a[o]=p[0]+(q[0]-p[0])*f; a[o+1]=p[1]+(q[1]-p[1])*f; a[o+2]=p[2]+(q[2]-p[2])*f; a[o+3]=255;}
/* 0..255 → RGBA 표 (열을 칠할 때 매번 보간하지 않게) */
const VLUT=(()=>{const t=new Uint8ClampedArray(256*4);for(let i=0;i<256;i++)virRGB(i/255,i*4,t);return t;})();

/* 상태 — 진실은 서버. 클릭은 낙관적으로 바꾸고 이벤트로 확정, 2초 넘게 어긋나면 status 로 치유한다. */
const S={
  build:null, hello:null, conn:false, fixture:QS.get("fixture")||null,
  rev:0, setupRev:-1, appliedRev:-1, sessionRev:null, lastToggle:0,
  phase:"standby", purpose:"inspect", paused:true, st:null,
  take:null,                        /* 지금 듣는 녹음 {id, purpose, label, t_s, target_s, n_win} — status 가 10 Hz 로 갱신. id 가 null = 방금 누른
                                       시작이라 서버의 답(take start)을 기다린다 */
  wins:[], again:false,             /* 그 녹음에서 지금까지 들어온 10초 단위(window 메시지) · 새 기준이 적용돼 그 단위들을 다시 기다리는 중인가 */
  dial:{pos:0, margins:{"-1":1.5,"0":1.25,"1":1.0}, example:true},
  setup:null, session:null, counts:null,
  result:null, variants:null,
  view:"demo", tab:"a", sel:0, pair:"near", cmp:null, cmpReq:0,
  device:null, inputs:[], sources:{examples:[],library:[]}, curSrc:null,
  noiseDb:null, overNoiseDb:null,
  live:null, liveHist:[[],[],[],[],[]],     /* 지금 소리 1초의 5축 값과 이번 녹음에서 지나온 값들 */
  xf:null, wasLive:null, staticDirty:true, rgain:null, swFailAt:0,
  busy:null, wait:null, start:null,
};
const AXES=["wobble","tone","loud","sharp","perc"];
/* 지도의 5축 눈금 각도(svg 도, + = 아래). 서버가 hello.map_axis_deg 를 주면 그것을 쓴다(값의 주인은 app/config.py). */
const MAP_AXIS_DEG_DEFAULT={wobble:-126, perc:-54, sharp:18, loud:90, tone:162};

/* 판정 점수 r = 기준에서 가장 벗어난 단위(한 대 기준: 겹치지 않는 10초 · 여러 대 기준: 모터)와의 거리 비. 기준이 아주 고르면 그 단위
   대신 미리 정한 가장 작은 폭과의 비다(trend.js fixedWidth). 세 자리의 여유(margin)보다 크면 밖이다. 값의 주인은 서버(hello.dial · dial 메시지). */
const marginOf=pos=>{ const m=S.dial&&S.dial.margins, v=m?(m[String(pos)]!=null?m[String(pos)]:m[pos]):null; return v==null?null:+v; };
const marginMax=()=>Math.max(1,...[-1,0,1].map(p=>marginOf(p)||0));
/* 녹음 길이 · 10초 단위의 짜임 — 숫자의 주인은 서버(hello.takes · hello.ana). 없을 때만 아래 값. */
const TK=()=>Object.assign({ref_s:60,normal_s:30,inspect_s:30,sample_s:30,noise_s:10,min_s:10,max_s:120},(S.hello&&S.hello.takes)||{});
const ANA=()=>Object.assign({win_s:10,hop_s:2.5},(S.hello&&S.hello.ana)||{});
const blockEvery=()=>Math.max(1,Math.round(ANA().win_s/ANA().hop_s));      /* 겹치지 않는 단위 = 0, 4, 8, … 번째 */
const embOn=()=>{ const h=S.hello||{}; return h.embedding!=null?!!h.embedding:!(h.engine&&h.engine.embedding===false); };

/* 적용본(엔진이 실제로 쓰고 있는 기준). 초안을 고쳐도 적용하기 전까지는 그대로다. */
const appl=()=>(S.setup&&S.setup.applied)||null;
const apN=k=>{ const a=appl(); return a&&fin(a[k])?a[k]|0:0; };
const nMotor=()=>apN("n_motor"), nBlock=()=>apN("n_block"), nWinRef=()=>apN("n_win");
function appliedLists(){
  const a=appl()||{}, ok=l=>(Array.isArray(l)?l:[]).filter(x=>x&&x.used!==false);
  return {normals:ok(a.normals), samples:ok(a.faults)};
}
const nSample=()=>appliedLists().samples.length;
const appliedState=()=>{ const a=appl(); return (a&&a.state)||(S.setup&&S.setup.state)||"s0"; };
/* 데모 화면의 상태 = 듣는 동안에는 적용된 기준, 결과를 볼 때는 그 결과가 잰 기준의 상태 */
function demoState(){ return !liveView()&&S.result&&S.result.state?S.result.state:appliedState(); }
const isRefState=st=>st==="base"||st==="range";        /* 판정이 있는 상태 */
const isLivePhase=()=>S.phase==="listening"||S.phase==="finishing";
/* 실시간 화면 = 듣는 중이거나 막 끝나 정리하는 중(멈춘 자리의 그림을 그대로 둔 채 결과를 기다린다) */
function liveView(){ return S.phase==="finishing"||(S.phase==="listening"&&!S.paused); }
const takeNow=()=>S.take||(S.st&&S.st.take)||null;
/* 이 쓰임의 녹음을 중간에 끝내도 쓸모 있는 길이(초). 검사는 10초 하나면 잠정 판정이 난다. 셋업에 넣는 정상 · 견본은 쓸 수 있는 10초 단위가
   둘은 있어야 한다(엔진 take_min_valid — 2.5초 간격이라 12.5초): 더 짧게 저장하면 '체크 실패' 로 남아 기준에 들지 않는다. */
function keepMin(pur){
  const t=TK(), a=ANA(), n=((S.hello||{}).engine||{}).take_min_valid;
  return pur==="normal"||pur==="fault"?Math.max(t.min_s,a.win_s+(Math.max(1,fin(n)?+n:2)-1)*a.hop_s):t.min_s;
}
/* 지금 멈추면 남는가. 10초는 사람이 보는 숫자(소수 한 자리)로 가른다 — 9.96초는 화면에 10.0 이고, 서버도 그만큼은 마저 받아 10초를 채운다 */
const keepable=tk=>{ if(!tk||!fin(tk.t_s)) return false; const m=keepMin(tk.purpose||S.purpose); return (m>TK().min_s?+tk.t_s:+nf(tk.t_s,1))>=m; };
/* 첫 10초 단위가 찰 때까지 남은 초(0 = 이미 들어왔다) */
function firstIn(){ const tk=takeNow(); if(S.wins.length||(tk&&tk.n_win>0)) return 0; return Math.max(0,Math.ceil(ANA().win_s-(tk&&fin(tk.t_s)?+tk.t_s:0))); }
/* 이 쓰임의 녹음이 끝나는 길이(초). 파일은 통째로(상한 max_s), 첫 기준 모터는 60초 — 서버와 같은 규칙, 메시지가 오기 전 화면용 */
function targetOf(pur){
  const t=TK(), d=S.device;
  if(d&&d.kind==="file"&&fin(d.dur_s)) return Math.min(+d.dur_s,t.max_s);
  return pur==="noise"?t.noise_s:pur==="normal"?((S.setup&&(S.setup.normals||[]).length)?t.normal_s:t.ref_s):pur==="fault"?t.sample_s:t.inspect_s;
}

/* 지금 보이는 입력의 번호 — 서버가 입력을 바꿀 때마다 새로 준다. 듣기 시작(resume)에 늘 같이 보낸다: 그사이 다른 창이 입력을 바꿨으면
   서버가 시작하지 않고 알린다(source_changed + 지금 입력). */
function srcRevOf(m){ for(const v of [m.source_rev,m.device&&m.device.rev]) if(fin(v)) return +v; return null; }
const sendResume=()=>send({cmd:"resume",source_rev:S.srcRev});
/* 멈춤 · 취소는 이 화면이 보고 있는 녹음의 번호를 같이 보낸다 — 그사이 다른 녹음이 시작됐으면 서버가 그것을 건드리지 않는다.
   번호 없이는 보내지 않는다: 서버는 번호 없는 취소를 '지금 녹음' 으로 받아, 그 사이 다른 창이 시작한 녹음을 버렸다.
   아직 번호를 받지 못한 시작은 cancelEarly 가 그 시작의 답에 묶어 거둔다 */
const sendTake=cmd=>S.take&&S.take.id!=null?send({cmd,take_id:S.take.id}):false;
/* 서버 rev 보다 낡은 상태 메시지는 버린다 — in-flight 역전 차단 (click) */
function acceptRev(m){ if(m.rev===undefined) return true; if(m.rev<S.rev) return false; S.rev=m.rev; return true; }
/* 지금 적용된 기준보다 앞선 기준으로 잰 것(단위 · 결과) — 늦게 도착해도 쓰지 않는다 */
const oldRef=m=>fin(m.applied_rev)&&+m.applied_rev<S.appliedRev;

/* ── 캔버스 등록 (click 그대로: ResizeObserver · DPR 상한 2 · CSS px 좌표) ── */
const CV={};
function reg(id,draw){
  const c=$(id), g=c.getContext("2d",{alpha:true});
  const o={c,g,w:0,h:0,draw};
  CV[id]=o;
  new ResizeObserver(()=>{fit(o);o.draw&&o.draw();}).observe(c.parentElement);
  fit(o);
  return o;
}
function fit(o){
  const r=o.c.getBoundingClientRect(), d=Math.min(devicePixelRatio||1,2);
  if(r.width<2||r.height<2) return;     /* 숨은 화면은 0 크기 — 보일 때 ResizeObserver 가 다시 맞춘다 */
  o.w=r.width; o.h=r.height;
  o.c.width=Math.round(r.width*d); o.c.height=Math.round(r.height*d);
  o.g.setTransform(d,0,0,d,0,0);
}
let CW=null, CS=null;    /* 파형 · 스펙트로그램 캔버스 (한 글자 전역은 쓰지 않는다 — click 의 그림자 사고) */

/* ── WebSocket ──────────────────────────────────────────────── */
let ws=null;
const H={};       /* 메시지 핸들러 — 각 파일이 채운다 */
function connect(){
  const proto=location.protocol==="https:"?"wss":"ws";
  try{ ws=new WebSocket(`${proto}://${location.host}/ws`); }
  catch(e){ console.error("[ws] open failed", e); setTimeout(connect,1500); return; }
  ws.onopen=()=>{ S.conn=true; S.ready=false; paintHeader(); };       /* 이어졌어도 hello 전에는 서버의 지금 상태를 모른다(S.ready) */
  ws.onmessage=e=>{let m;try{m=JSON.parse(e.data);}catch(err){console.error("[ws] bad message",err);return;}dispatch(m);};
  ws.onclose=()=>{ lostConn(); setTimeout(connect,1500); };
  ws.onerror=()=>{};
}
/* 연결이 끊기면 이 창의 소리를 모두 멈춘다: 끊긴 동안에는 다른 창이 마이크로 듣기 시작해도 알 수 없어, 여기서 나는 소리가 그 녹음에 섞인다.
   누른 시작도 그만둔다 — 다시 이으면 hello 가 서버의 지금 상태를 준다 */
function lostConn(){ S.conn=false; S.ready=false; S.start=null; stopResultAudio(); stopMonitor(); paintHeader(); }
/* 서버와 이어져 있고 이 연결의 hello 를 받았다 — 그 전에는 다른 창이 마이크로 듣는 중인지 모른다: 소리를 내지도 명령을 보내지도 않는다 */
const online=()=>S.fixture||(S.conn&&!!S.ready);
/* 핸들러 하나가 예외를 내도 그 메시지만 버린다 (click 에서 stream 핸들러가 5틱마다 죽어 지도가 빈 사고) */
function dispatch(m){
  const h=m&&H[m.type]; if(!h) return;
  if(m.type!=="hello"&&fin(m.ev)&&(S.evMax==null||+m.ev>S.evMax)) S.evMax=+m.ev;      /* 서버가 낸 메시지 번호 — 한 실행 안에서 늘기만 한다(H.hello) */
  try{ h(m); }catch(e){ console.error("[page] handler failed:", m.type, e); }
}
function send(o){
  if(S.fixture){ if(typeof FX!=="undefined"&&FX.onSend) FX.onSend(o); return true; }
  if(ws&&ws.readyState===1&&S.ready){ ws.send(JSON.stringify(o)); return true; }
  toast(L(S.conn?"connecting":"notConn")); return false;
}

/* ── 작은 도우미 ────────────────────────────────────────────── */
const ESC={"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"};
const esc=v=>String(v==null?"":v).replace(/[&<>"']/g,c=>ESC[c]);
let toastH=null;
function toast(s){const t=$("toast");t.textContent=s;t.style.display="block";
  clearTimeout(toastH);toastH=setTimeout(()=>t.style.display="none",3500);}
function tap(el){ if(!el) return; el.classList.remove("tap"); void el.offsetWidth; el.classList.add("tap"); }
/* 바뀐 것만 쓴다. 머리(paintHeader)는 stream 10 Hz 마다 불리는데, 그때마다 버튼의 innerHTML 을 새로 쓰면 누르는 사이(약 0.1 s)에
   버튼 안 아이콘 · 글자 요소가 새것으로 바뀌어 click 이 사라졌다 — 셋업 버튼의 상태 글자나 가운데 버튼의 아이콘을 누르면 반응이
   없던 까닭이다(실측: 0.15 s 누름 8번 중 0번 반응, 버튼 여백을 누르면 8번). 같은 값이면 DOM 을 건드리지 않는다(깜빡임도 없다). */
const PAINTED=new WeakMap();
function setHtml(el,html){
  if(!el||PAINTED.get(el)===html) return false;
  PAINTED.set(el,html);
  /* 키보드로 고른 단추가 다시 만들어져도 초점을 잃지 않게 — 같은 일을 하는 새 단추로 옮긴다 */
  const f=document.activeElement, k=f&&f!==el&&f.dataset&&f.dataset.act&&el.contains(f)?f.dataset:null;
  el.innerHTML=html;
  if(k){ const q=[...el.querySelectorAll("[data-act]")].find(x=>["act","v","id","role","t","kind"].every(a=>(x.dataset[a]||"")===(k[a]||""))); if(q&&!q.disabled) q.focus({preventScroll:true}); }
  return true;
}
function setText(el,tx){ if(!el) return false; tx=String(tx==null?"":tx); if(el.textContent===tx) return false; el.textContent=tx; return true; }
function setCls(el,cls){ if(el&&el.className!==cls) el.className=cls; }
function setAttr(el,k,v){ if(!el) return; if(v==null||v===""){ if(el.hasAttribute(k)) el.removeAttribute(k); } else if(el.getAttribute(k)!==String(v)) el.setAttribute(k,v); }
function setHidden(el,h){ if(el&&el.hidden!==!!h) el.hidden=!!h; }
const fin=v=>v!=null&&v!==""&&isFinite(v);
const med=a=>{ const s=(a||[]).filter(fin).map(Number).sort((x,y)=>x-y), n=s.length; return n?(n%2?s[n>>1]:(s[n/2-1]+s[n/2])/2):null; };
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
function nf(v,d){ if(!fin(v)) return "–"; const s=(+v).toFixed(d); return +s===0?(0).toFixed(d):s; }
function sg(v,d){ if(!fin(v)) return "–"; const s=nf(v,d); return (+s>0?"+":"")+s; }
/* 초: 정수면 정수로(10초), 아니면 한 자리(12.5초) */
const ns=v=>fin(v)?nf(v,Math.abs(v-Math.round(v))<0.05?0:1):"–";
const kfmt=x=>{const k=x/1000; return (Math.abs(k-Math.round(k))<0.05?Math.round(k):k.toFixed(1))+"";};
function fmtHz(f){ if(!fin(f)) return "–"; return f>=1000?kfmt(f)+" kHz":Math.round(f)+" Hz"; }
function fmtBand(lo,hi){
  if(!fin(lo)||!fin(hi)) return "";
  if(lo>=1000) return `${kfmt(lo)}–${kfmt(hi)} kHz`;
  if(hi>=1000) return `${Math.round(lo)} Hz–${kfmt(hi)} kHz`;
  return `${Math.round(lo)}–${Math.round(hi)} Hz`;
}
/* 받침 판정: 한글은 글자로, 숫자는 한국어 읽기로(영 일 삼 육 칠 팔 = 받침), 영문 끝 글자는 대략(엘 엠 엔 알) */
function hasBatchim(w){
  const s=String(w==null?"":w).trim(); if(!s) return false;
  const ch=s[s.length-1], c=ch.charCodeAt(0);
  if(c>=0xAC00&&c<=0xD7A3) return (c-0xAC00)%28!==0;
  if(ch>="0"&&ch<="9") return "013678".indexOf(ch)>=0;
  if(/[a-z]/i.test(ch)) return "lmnr".indexOf(ch.toLowerCase())>=0;
  return false;
}
const josa=(w,a,b)=>hasBatchim(w)?a:b;
const baseName=p=>String(p||"").split(/[\\/]/).pop();

/* 녹음 이름 — 서버는 id(R0007)와 이름(M07)을 준다. 화면에는 이름만 쓴다(경로 · 파일명은 쓰지 않는다). */
function labelOf(id){
  if(id==null) return null;
  const sp=S.setup, ap=appl();
  for(const a of [sp&&sp.normals, sp&&sp.faults, ap&&ap.normals, ap&&ap.faults]) if(Array.isArray(a)) for(const x of a) if(x&&x.id===id) return x.label||id;
  const r=S.result;
  if(r){ if(r.rec&&r.rec.id===id) return r.rec.label||id;
    const mp=r.map; if(mp&&mp.points) for(const p of mp.points) if(p.id===id) return p.label||id;
    if(mp&&mp.self&&mp.self.id===id) return mp.self.label||id; }
  const ss=S.session; if(ss&&ss.recs) for(const x of ss.recs) if(x&&x.id===id) return x.label||id;
  return id;
}

/* GET /rec/{id} — 다른 녹음의 표시 묶음(스펙트로그램 탭 '닮은 정상' · '닮은 견본'). 늦게 온 응답은 버린다(click 의 clipReq).
   5축 값은 적용본마다 다시 잰다(크기 = 기준 대비) — 셋업을 적용해도 session_rev 는 그대로라 applied_rev 도 열쇠에 넣는다.
   서버가 다시 뜨면 같은 id · session_rev · applied_rev 가 다른 녹음을 가리킬 수 있다 — hello 마다 비우고(REC_GEN),
   그 전에 떠난 요청의 응답은 캐시에도 화면에도 쓰지 않는다. */
const REC_CACHE=new Map();
let REC_GEN=0;
function fetchRec(id){
  const key=id+"@"+S.sessionRev+"@"+S.appliedRev, gen=REC_GEN;
  if(REC_CACHE.has(key)) return Promise.resolve(REC_CACHE.get(key));
  const p=S.fixture&&typeof FX!=="undefined" ? FX.rec(id)
    : fetch("rec/"+encodeURIComponent(id),{cache:"no-store"}).then(r=>{if(!r.ok) throw new Error("http "+r.status);return r.json();});
  return p.then(d=>{ if(gen!==REC_GEN) throw new Error("stale /rec response (server changed)");
    if(REC_CACHE.size>24) REC_CACHE.clear(); REC_CACHE.set(key,d); return d; });
}
function dropRecCache(){ REC_GEN++; REC_CACHE.clear(); }

/* ── 버튼 한 곳에서 받기 — data-act 를 단 요소를 누르면 ACT[이름] ── */
const ACT={};
document.addEventListener("click",e=>{
  const m=$("srcMenu");
  if(m&&!m.hidden&&!e.target.closest("#srcMenu,#devBtn")) m.hidden=true;
  const el=e.target.closest("[data-act]"); if(!el||el.disabled) return;
  /* 지금은 안 되는 단추(aria-disabled): 조용히 무시하지 않고 까닭을 알린다 */
  if(el.getAttribute("aria-disabled")==="true"){ if(el.dataset.why) toast(el.dataset.why); return; }
  const f=ACT[el.dataset.act]; if(!f) return;
  try{ f(el,e); }catch(err){ console.error("[page] action failed:", el.dataset.act, err); }
});
/* 막힌 단추의 까닭은 누르는 순간에도 알린다 — 셋업 작업이 도는 동안에는 화면이 자주 다시 그려져, 누르고 떼는 사이에 그 단추가
   새 요소로 바뀌면 click 이 오지 않는다(그러면 아무 일도 없어 보인다). click 쪽 알림은 키보드로 누를 때를 위해 그대로 둔다. */
document.addEventListener("pointerdown",e=>{
  const el=e.target&&e.target.closest?e.target.closest('[data-act][aria-disabled="true"]'):null;
  if(el&&el.dataset.why) toast(el.dataset.why);
});
document.addEventListener("keydown",e=>{ if(e.key==="Escape"){ const m=$("srcMenu"); if(m&&!m.hidden){ m.hidden=true; $("devBtn").focus(); } } });

/* ── 화면 전환: 한 문서 · 세 화면(데모 · 셋업 · 기록). 숨은 캔버스는 0 크기라 보일 때 다시 맞추고 그린다. ── */
function setView(v){
  if(v!=="demo"&&v!=="setup"&&v!=="log") return;
  S.view=v; document.body.dataset.view=v;
  $("srcMenu").hidden=true;
  scrollTo(0,0);
  requestAnimationFrame(()=>{ for(const k in CV){ fit(CV[k]); } markStatic(); });
  renderAll();
}
ACT.openSetup=()=>{
  /* 셋업 화면에서는 검사를 멈춰 둔다 — 10초를 넘겼으면 여기까지로 결과를 내고, 아니면 버린다(서버가 알린다) */
  if(liveView()&&S.phase==="listening"&&S.purpose==="inspect") stopTake();
  setView("setup");
};
/* 기록 화면도 셋업 화면처럼 검사를 멈춰 두고 연다 — 10초를 넘긴 녹음은 결과가 나와 목록 맨 위에 선다 */
ACT.openLog=()=>{
  const cut=liveView()&&S.phase==="listening"&&S.purpose==="inspect";
  if(cut) stopTake();
  stopResultAudio();
  if(typeof logOpen==="function") logOpen(cut);
  setView("log");
};
ACT.closeSetup=()=>{ if(S.view==="log") stopResultAudio(); setView("demo"); };      /* '데모 화면' 단추 — 셋업 · 기록 화면이 함께 쓴다 */

/* ── 헤더 ───────────────────────────────────────────────────── */
const ICON={
  /* 네모 = 멈춤(듣는 중에 가운데 버튼과 듣기 단추가 보이는 것), 동그라미 = 마이크로 듣기, 세모 = 파일 재생 */
  stop:'<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="2.5"/></svg>',
  stopSm:'<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5.5" y="5.5" width="13" height="13" rx="2.5"/></svg>',
  spin:'<svg class="spin" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  spinSm:'<svg class="spin" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  mic:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/></svg>',
  file:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/></svg>',
  play:'<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4.5v15l12-7.5z"/></svg>',
  rec:'<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="7" fill="currentColor"/></svg>',
  set:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2.2"/><circle cx="8" cy="17" r="2.2"/></svg>',
  try:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12h3l2-6 4 12 2-6h5"/></svg>',
  lock:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>',
  check:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  plus:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
  again:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.6-5.9"/><path d="M20 3.5V8h-4.5"/></svg>',
  arrow:'<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
  back:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>',
  warn:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4l9 16H3z"/><path d="M12 10v4.5M12 17.4v.1"/></svg>',
  info:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.6v.1"/></svg>',
  list:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6.5h11M9 12h11M9 17.5h11"/><path d="M4.2 6.5h.1M4.2 12h.1M4.2 17.5h.1" stroke-width="3"/></svg>',
};
/* 듣기 단추의 아이콘 한 쌍: 멈춰 있으면 ▶, 소리가 나는 동안(.playing)은 ■ — CSS(.pico)가 하나만 보인다 */
const PICO='<span class="pico">'+ICON.play+ICON.stopSm+'</span>';
const fileDev=()=>!!(S.device&&S.device.kind==="file");
const micOn=()=>!!(S.device&&S.device.kind==="mic");
/* 셋업 작업이 도는 중인가 — 서버가 알리는 busy("apply" · "import" · "preset": setup 메시지와 10 Hz status 에 실린다), 또는 방금 이 탭이
   보낸 요청(S.wait — 서버의 첫 답이 오기 전에도 눌렀다는 것이 보이게). 답이 끝내 없으면 8초 뒤에 내린다. */
const BUSY_KEY={apply:"busy_apply",preset:"busy_preset",import:"busy_import"};
function busyKind(){
  if(S.busy) return S.busy;
  const w=S.wait; return w&&Date.now()-w.t<8000?w.kind:null;
}
const busyTx=k=>k?L(BUSY_KEY[k]||"busy_x"):"";
function setWait(kind){
  S.wait={kind,t:Date.now()};
  setTimeout(()=>{ if(S.wait&&Date.now()-S.wait.t>=8000){ S.wait=null; renderAll(); } },8100);
}
/* 듣는 동안의 '어디까지 왔나' 한 토막: 첫 10초 전에는 남은 초, 그 뒤로는 들어온 10초 단위의 수 */
function progressTx(n,s){
  const pur=S.purpose||"inspect";
  if(pur==="noise") return "";
  if(!n) return L(pur==="inspect"&&isRefState(appliedState())?"pgFirstV":"pgFirst")(s);
  return L("pgWins")(n);
}
/* 가운데 상태 pill — 상태 하나에 painter 하나 (click 의 badge()). 글은 키워드만: '30초 듣기' · '듣는 중 16 / 30초' · '다시 듣기'.
   세 모습이 한눈에 갈린다: 듣기 시작(옅은 분홍 · 동그라미 또는 세모) · 듣는 중(꽉 찬 빨강 · 깜빡이는 네모 = 누르면 멈춤 · 지난 초는 큰 숫자) ·
   결과(옅은 분홍 · '다시 듣기'). 정리하는 몇 초는 청록에 도는 고리. 누르면 무슨 일이 생기는지는 올리면 뜬다(tip). */
function pillInfo(){
  const ph=S.phase, pur=S.purpose||"inspect", r=S.result, file=fileDev(), tk=takeNow(), lv=liveView();
  if(!online()||!S.hello){ const lost=S.hello&&!S.conn; return {tone:"still",icon:"spin",text:lost?L("lost"):L("connecting"),tip:lost?L("lostTip"):""}; }
  if(S.view==="setup"&&!(lv&&pur!=="inspect")) return {tone:"still",icon:"set",text:L("pSetup"),tip:L("pSetupTip")};
  if(S.view==="log") return lv?{tone:"run",icon:"spin",text:L("pFinish"),tip:L("pTipFinish")}:{tone:"still",icon:"list",text:L("pLog"),tip:L("pLogTip")};
  if(lv&&ph==="finishing") return {tone:"run",icon:"spin",text:L("pFinish"),tip:L("pTipFinish")};
  if(lv){
    const t=tk&&fin(tk.t_s)?+tk.t_s:0, d=tk&&fin(tk.target_s)?+tk.target_s:targetOf(pur), keep=keepable(tk), lab=(tk&&tk.label)||"";
    const prog=progressTx(Math.max(S.wins.length,tk&&tk.n_win|0),firstIn());
    /* 지난 초(큰 숫자)는 목표 길이의 자릿수만큼 폭을 미리 잡아 둔다(--pw) — 숫자가 바뀌고 자릿수가 늘어도 pill 과 [취소] 가 움직이지 않는다 */
    return {tone:"rec",icon:"stop",
            html:`<span>${esc(L("pListen")(pur)+(lab&&pur!=="inspect"?" "+lab:""))}</span><b class="pn" style="--pw:${nf(d,0).length}">${esc(String(Math.floor(+nf(t,1))))}</b><span>${esc(L("pOf")(nf(d,0)))}</span>`,
            tip:(keep?L(pur==="inspect"?"pTipKeep":"pTipKeepS")(Math.floor(+nf(t,1))):L("pTipDrop")(ns(keepMin(pur))))+(prog?" · "+prog:"")};
  }
  if(S.device&&S.device.kind==="none") return {tone:"still",icon:"info",text:L("pNoSrc"),tip:L("pNoSrcTip")};
  if(isRefState(demoState())&&S.sel>0){ const v=curVariant(); if(v) return {tone:"try",icon:"try",text:L("pTry")(sg(v.db,0)+" dB"),tip:L("pTipTry")}; }
  const icon=file?"play":"rec", tip=file?L("pTipFile"):L("pTipMic");
  if(r&&r.rec) return {tone:"pause",icon,text:L("pDone"),tip};
  return {tone:"pause",icon,text:L("pStart")(nf(targetOf("inspect"),0)),tip};
}
const isHeld=r=>!!(r&&r.verdict&&r.verdict.kind==="hold");
/* 서버가 감도 시연(섞은 소리)을 계산해 보내는 결과인가 — 서버 조건과 같게: 기준이 있고 견본이 없는 상태의 검사 녹음(role test) ·
   보류 아님. 셋업 녹음 결과에 줄을 띄우면 '계산하는 중…' 이 끝나지 않는다. */
const variantsExpected=r=>!!(r&&r.rec&&isRefState(r.state)&&(r.rec.role==="test"||r.rec.role==null)&&!isHeld(r)&&!nSample());
/* 지금 결과의 감도 시연 사다리. null = 아직 없음(계산 중) · [] = 받았지만 비었다.
   같은 녹음 · 같은 적용본(applied_rev)으로 잰 것만 쓴다 — 새 기준으로 다시 잰 결과에 옛 사다리를 얹지 않는다.
   보류 결과에는 감도 시연이 없다: 섞은 소리도 모두 보류라 '밖' 으로 그려지면 거짓말이 된다. */
function curLadder(){
  const r=S.result, v=S.variants;
  if(!r||!r.rec||isHeld(r)||!v||v.take_id!==r.rec.id) return null;
  if(v.applied_rev!=null&&r.applied_rev!=null&&v.applied_rev!==r.applied_rev) return null;
  return Array.isArray(v.ladder)?v.ladder:[];
}
function curVariant(){ if(liveView()) return null; const lad=curLadder(); return lad&&S.sel>=1?(lad[S.sel-1]||null):null; }
function paintPill(){
  const pi=pillInfo(), b=$("pill");
  setCls(b,"pill"+(pi.tone==="pause"?"":" "+pi.tone));
  setHtml($("pillIco"),ICON[pi.icon]||"");
  setHtml($("pillTx"),pi.html||esc(pi.text)); setAttr($("pillTx"),"data-w",pi.wide||null);
  setAttr(b,"title",pi.tip||"");
  const bc=$("bCancel");
  setText(bc,L("cancel")); setAttr(bc,"title",L("cancelTip"));
  setHidden(bc,!(liveView()&&S.phase==="listening"));
}
/* 듣기 시작 — 누르는 이 순간부터 녹음이다(서버가 resume 을 받으면 바로 담는다). 화면을 먼저 '듣는 중' 으로 바꾸고 서버 말을 따른다.
   흐름 버퍼를 비운다 — 이전 모터 소리가 이음매 없이 붙어 보이지 않게. */
function beginListening(pur){
  liveReset(); S.sel=0; S.wins=[]; S.again=false;
  S.take={id:null,purpose:pur||"inspect",label:"",t_s:0,target_s:targetOf(pur||"inspect"),n_win:0};
  S.paused=false; S.phase="listening"; S.purpose=pur||"inspect"; S.lastToggle=Date.now();
}
/* 멈추기 — 서버는 10초(min_s)를 넘긴 녹음이면 여기까지로 결과를 내고(정리 → 결과), 모자라면 버린다(take short → 알림).
   셋업에 넣을 정상 · 견본이 아직 쓸모 있는 길이가 아니면(keepMin) 버린다 — 10초만 넘겼다고 남기면 기준에 들지 않는 녹음이 목록에 쌓인다 */
function stopTake(){
  if(asked()){ cancelEarly(); return; }       /* 시작의 답이 오기 전의 멈춤 — 담긴 것이 없다: 그 시작을 거둔다 */
  const keep=keepable(takeNow()), drop=!keep&&(S.purpose==="normal"||S.purpose==="fault");
  S.start=null; S.lastToggle=Date.now(); S.paused=true;
  S.phase=keep?"finishing":S.result?"result":"standby";
  sendTake(drop?"cancel":"pause"); stopMonitor();
}
/* 이 창이 누른 시작의 답(take start)을 아직 기다리는 중인가 — 파일은 S.start, 마이크 · 셋업 녹음은 번호 없는 S.take */
const asked=()=>starting()||(liveView()&&S.phase==="listening"&&!!S.take&&S.take.id==null);
/* 누른 시작을 거둔다(답이 오기 전에 취소 · 서버가 시작하지 못함 · 답이 없음): 켜 둔 소리를 끄고 누르기 전 화면으로 */
function undoStart(){
  S.start=null; stopMonitor(); S.take=null; S.wins=[]; S.paused=true; S.lastToggle=0;
  if(isLivePhase()) S.phase=S.result?"result":"standby";
  renderAll(); markStatic();
}
/* 시작의 답(take start)이 오기 전에 누른 취소. 화면은 지금 되돌리고, 이 창의 요청이 연 녹음이 시작을 알리면 그 번호로 취소한다(live.js H.take).
   파일은 q 가 그 녹음을 가려 준다(마지막 요청의 device 답 뒤의 take start). 마이크 · 셋업 녹음은 그 사이 오는 같은 목적의 take start 다 —
   다른 창이 거의 같은 순간(왕복 시간 안)에 같은 목적의 녹음을 시작했으면 그것과 가리지 못한다(서버가 요청 번호를 돌려주지 않는다).
   답이 START_WAIT 안에 오지 않거나 서버가 시작하지 못했다고 알리면(H.error) 거둘 것이 없다. */
function cancelEarly(){
  const file=starting()&&!S.start.mic, q=file?S.start.q:[], pur=(S.take&&S.take.purpose)||S.purpose;
  undoStart();
  S.start={q,until:Date.now()+START_WAIT,cancel:true,mic:!file,pur};
  S.lastToggle=Date.now();
}
ACT.pill=()=>{
  const pi=pillInfo();
  if(pi.tone==="still"||S.phase==="finishing") return;
  if(pi.tone==="try"){ setSel(0); return; }
  if(liveView()) stopTake();
  else if(fileDev()) startFile(devSrc(S.device)||S.curSrc,{cmd:"replay",source_rev:S.srcRev});     /* 파일은 늘 처음부터. source_rev = 누른 때 본 입력 — 그사이 다른 창이 바꿨으면 서버가 다시 듣지 않는다 */
  else{ stopResultAudio(); S.start=null; beginListening("inspect"); sendResume(); }
  renderAll(); markStatic();
};
ACT.cancel=()=>{ if(asked()) cancelEarly(); else sendTake("cancel"); };

/* 셋업 버튼의 상태 한 토막('정상 6대' · '기준 없음'). 판정이 언제 열리는지 같은 풀이는 올리면 뜬다(tip) */
function setupBtnInfo(){
  const sp=S.setup, ap=appl(), st=appliedState(), n=nMotor(), f=nSample();
  let tx, tip="", amber=true;
  if(st==="base"){ tx=L("sbBase")(nBlock()*ANA().win_s,f); amber=false; }
  else if(st==="range"){ tx=L("sbRange")(n,f); amber=false; }
  else if(st==="diff"){ tx=n===1?L("sbOne")(nBlock()*ANA().win_s,f):L("sbFew")(n,f); tip=n===1?L("sbTipOne")(nf(TK().ref_s,0)):L("sbTipFew"); }
  else if(st==="faults") tx=L("sbFaults")(f);
  else{ tx=L("sbNone"); if(ap&&ap.noise) tip=L("sbNoiseOnly"); }
  return {tx,tip,amber,dirty:!!(sp&&sp.dirty)};
}
function paintHeader(){
  /* 장치 */
  const d=S.device;
  setCls($("dot"),"dot"+((!(S.conn||S.fixture)||!d||d.kind==="none")?" off":""));
  let nm, sub;
  if(!S.conn&&!S.fixture&&S.hello){ nm=L("lost"); sub="–"; }
  else if(!d){ nm=L("connecting"); sub="–"; }
  else if(d.kind==="none"){ nm=L("devNone"); sub=L("devPick"); }
  else if(d.kind==="file"){
    const src=devSrc(d)||S.curSrc;
    nm=srcLabel(src)||d.label||baseName(d.name)||L("fileSrc");     /* 예시면 파일 id + 설명(서버 label 은 N7 · F2 같은 번호) */
    sub=(src&&src.kind==="library"?L("subLib"):L("subEx"))(khz(d),fin(d.dur_s)?nf(d.dur_s,0):null);
  }else{ nm=d.label||d.name||L("mic"); sub=L("subMic")(khz(d)); }
  setText($("devName"),nm); setText($("devSub"),sub); setAttr($("devBtn"),"title",sub==="–"?"":sub);      /* 둘째 줄(종류 · kHz · 길이)은 올리면 뜬다 */
  /* pill · 셋업 버튼 · 세션 · 카운터 — 10 Hz 로 불리므로 바뀐 것만 쓴다(setHtml · setText: 누르는 사이 버튼 안이 바뀌지 않게) */
  paintPill();
  /* 셋업 작업(적용 · 예시 시나리오 · 파일 넣기)이 도는 동안 셋업 버튼이 그 일을 알린다 — 눌렀는데 아무 일도 없어 보이지 않게 */
  const sb=setupBtnInfo(), b=$("bSetup"), bk=busyKind();
  setCls(b,"setupbtn demo-only"+(bk?" busy":sb.amber?" amber":""));
  setHtml(b,(bk?ICON.spin:ICON.set)+esc(L("setup"))+`<span class="st">${esc(bk?busyTx(bk):sb.tx)}</span>`+
            (!bk&&sb.dirty?`<span class="dirty">${esc(L("sbDirty"))}</span>`:""));
  setAttr(b,"title",bk?"":sb.tip);
  setHtml($("bBack"),ICON.back+esc(L("backDemo")));
  /* 기록 단추 — 오늘 검사한 녹음의 수(목록의 줄 수)를 옆에 적는다 */
  { const n=typeof logCount==="function"?logCount():0;
    setHtml($("bLog"),ICON.list+esc(L("logBtn"))+`<span class="st">${n}</span>`); setAttr($("bLog"),"title",L("logBtnTip")); }
  const mb=$("mapBusy"); if(mb){ setHidden(mb,!bk); if(bk) setHtml(mb,ICON.spinSm+esc(busyTx(bk))); }
  const ss=S.st&&fin(S.st.session_s)?S.st.session_s:null;
  if(ss!=null){ const t=Math.max(0,Math.floor(ss)); const h=Math.floor(t/3600),m=Math.floor(t/60)%60,s=t%60;
    setText($("sess"),`${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`); }
  const c=S.counts||{total:0,setup:0,inspect:0};
  setText($("cnt"),c.total|0);
  setAttr($("cntBox"),"title",L("tailCounts")(c.setup|0,c.inspect|0));      /* 나눠 센 것(셋업 · 검사)은 올리면 뜬다 */
}
const khz=d=>(((d&&d.sr)||(S.hello&&S.hello.sr)||48000)/1000)|0;
/* 파일 소스의 출처 — 서버는 device.src(예시 · 외부 녹음 · 파일) · device.id · device.url 을 준다 */
function devSrc(d){
  if(!d||d.kind!=="file") return null;
  if(d.src&&typeof d.src==="object") return d.src;
  return {kind:d.src||"file", id:d.id!=null?String(d.id):null, url:d.url||null};
}
/* 출처 이름 — 예시 파일은 파일 id + 짧은 설명(exTitle), 외부 녹음은 서버가 준 이름(L01 …) */
function srcLabel(src){
  if(!src) return null;
  const lib=src.kind==="library", list=lib?(S.sources.library||[]):(S.sources.examples||[]);
  for(const x of list) if(x&&String(x.id)===String(src.id)) return lib?(x.label||x.name||String(x.id)):exTitle(x);
  return null;
}
/* 예시 파일 이름 = 파일 id + 짧은 설명(정상 · 불량 · 소리 종류). examples.json 의 label(N1 · F2 …)은 쓰지 않는다 —
   셋업 예시 묶음마다 F 번호가 달라 메뉴의 'F2' 가 셋업의 'F2' 와 다른 파일일 수 있다(셋업 칩 이름은 그대로 N1 · F1 …).
   종류 코드는 서버가 예시마다 준다(kind: normal · room · tick · tone · hiss · loud · wobble · faint). 설명은 들리는 소리만 적는다. */
const KIND_KEY={tick:"kind_tick",tone:"kind_tone",hiss:"kind_hiss",loud:"kind_loud",wobble:"kind_wobble",faint:"kind_faint"};
function exTag(x){
  const role=String(x.role||"").toLowerCase(), kd=String(x.kind||"").toLowerCase(), parts=[];
  if(role==="noise"||kd==="room") parts.push(L("roleNoise"));
  else if(role==="normal") parts.push(L("roleN"));
  else if(role==="fault"){ parts.push(L("roleF")); if(KIND_KEY[kd]) parts.push(L(KIND_KEY[kd])); }
  if(role==="normal"&&fin(x.dur_s)&&+x.dur_s>=45) parts.push(L("sec")(nf(x.dur_s,0)));
  return parts.join(" · ");
}
function exTitle(x){ if(!x) return null; const t=exTag(x); return String(x.id)+(t?" · "+t:""); }
function paintWarn(st){
  const bad=[];
  if(st.slicer_alive===false) bad.push(L("wSlice"));
  if(st.src_alive===false) bad.push(L("wSrc"));
  if(!st.paused&&st.starved_s>3) bad.push(L("wStarve")(nf(st.starved_s,1)));
  if(st.qdepth>32) bad.push(L("wQueue")(st.qdepth));
  if(st.resyncs) bad.push(L("wResync")(st.resyncs));
  const wn=$("warn"); setText(wn,bad.join(" · ")); const ds=bad.length?"block":"none"; if(wn.style.display!==ds) wn.style.display=ds;
}

/* ── 입력 메뉴: 마이크 · 예시 파일(한 대 기준용 · 여러 대 기준용) · 외부 녹음 · 예시 시나리오(리허설) ── */
function presetNames(){
  const have=S.hello&&Array.isArray(S.hello.presets)?S.hello.presets:["base","range","faults","range_samples","clear"];
  return have.filter(n=>STR.ko["preset_"+n]!==undefined);      /* 이름 순서는 서버가 정한다 */
}
/* 예시 시나리오 단추(입력 메뉴 · 셋업 머리). 셋업 작업이 도는 동안은 누를 수 없고, 누르면 까닭을 알린다 */
function presetBtns(){
  const why=setupWhy();
  return presetNames().map(n=>`<button data-act="preset" data-v="${n}" title="${esc(L("presetTip_"+n))}"${whyAttr(why)}>${esc(L("preset_"+n))}</button>`).join("");
}
const EX_GROUPS=[["S","mExS"],["M","mExM"],[null,"mExRoom"]];
function buildSrcMenu(){
  const d=S.device||{}, src=devSrc(d)||S.curSrc;
  let h=`<div class="mh">${esc(L("mMic"))}</div>`;
  const mics=(S.inputs||[]).filter(x=>x&&x.index>=0);
  if(!mics.length) h+=`<div class="none">${esc(L("mNoMic"))}</div>`;
  for(const x of mics){
    const on=d.kind==="mic"&&d.index===x.index;
    h+=`<button class="mi" data-act="dev" data-index="${x.index|0}"><span class="ck">${on?"✓":""}</span>${esc(x.name)}${x.hint?" ★":""} <span class="note">(${x.channels|0}ch)</span></button>`;
  }
  const ex=S.sources.examples||[];
  h+=`<div class="sep"></div><div class="mh" title="${esc(S.view==="setup"?L("mPickSetup"):L("mPickDemo"))}">${esc(L("mEx"))}</div>`;
  if(!ex.length) h+=`<div class="none" title="${esc(L("mNoExTip"))}">${esc(L("mNoEx"))}</div>`;
  for(const [sc,key] of EX_GROUPS){
    const list=ex.filter(x=>x&&(sc===null?!(x.scene==="S"||x.scene==="M"):x.scene===sc)); if(!list.length) continue;
    h+=`<div class="ms" title="${esc(L(key+"Tip"))}">${esc(L(key))}</div>`;
    for(const x of list){
      const on=d.kind==="file"&&src&&src.kind==="example"&&String(src.id)===String(x.id), tg=exTag(x);
      /* 'normal_07 · 정상' · 'fault_tick · 불량 · 탁탁' — 설명은 역할 색(정상 파랑 · 불량 주황) */
      h+=`<button class="mi" data-act="src" data-kind="example" data-id="${esc(x.id)}"><span class="ck">${on?"✓":""}</span><span class="fid">${esc(x.id)}</span>`+
         (tg?`<span class="tg ${x.role==="normal"?"n":x.role==="fault"?"f":""}">· ${esc(tg)}</span>`:"")+`</button>`;
    }
  }
  const lib=S.sources.library||[];
  h+=`<div class="sep"></div><div class="mh">${esc(L("mLib"))}</div>`;
  if(!lib.length) h+=`<div class="none">${esc(L("mNoLib"))}</div>`;
  for(const x of lib){
    const on=d.kind==="file"&&src&&src.kind==="library"&&String(src.id)===String(x.id);
    const short=x.too_short?L("tooShort")(nf(TK().min_s,0)):null;      /* 틀어도 늘 버려지는 길이다 — 고르기 전에 알린다 */
    h+=`<button class="mi" data-act="src" data-kind="library" data-id="${esc(x.id)}"${whyAttr(short)}><span class="ck">${on?"✓":""}</span>${esc(x.label||x.name||x.id)}${short||fin(x.dur_s)?` <span class="note">(${esc(short||L("sec")(nf(x.dur_s,0)))})</span>`:""}</button>`;
  }
  h+=`<div class="sep"></div><div class="mh" title="${esc(L("mPresetNote"))}">${esc(L("mPreset"))}</div>`+
     `<div class="row">${presetBtns()}</div>`;
  h+=`<div class="sep"></div><div class="row"><button data-act="sessReset">${esc(L("sessReset"))}</button>`+
     `<button data-act="lang">${LANG==="ko"?"English":"한국어"}</button></div>`;
  setHtml($("srcMenu"),h);
}
ACT.srcMenu=()=>{
  const m=$("srcMenu");
  if(!m.hidden){ m.hidden=true; return; }
  buildSrcMenu();
  const r=$("devBtn").getBoundingClientRect();
  m.style.left=Math.max(8,Math.min(r.left,innerWidth-390))+"px"; m.style.top=(r.bottom+6)+"px";
  m.hidden=false;
};
/* 마이크를 골라도 바로 시작하지 않는다 — 모터를 돌려 놓고 pill 을 눌러야 듣는다 */
ACT.dev=el=>{ $("srcMenu").hidden=true; S.curSrc=null; stopMonitor(); send({cmd:"device",index:+el.dataset.index}); };
/* 예시 파일 · 외부 녹음은 서버가 실제 경로(ring → 10초 단위 → 엔진)로 한 번 흘린다. 소리는 이 클릭 안에서 페이지가 낸다.
   데모 화면에서 고르면 바로 시작한다: 같은 클릭이 입력을 바꾸고 · 흘리고 · 소리를 내고 · 녹음까지 간다.
   셋업 화면에서 고르면 입력만 바꾼다(셋업에 넣는 것은 카드의 '골라서 추가'). */
ACT.src=el=>{
  $("srcMenu").hidden=true;
  const src={kind:el.dataset.kind,id:el.dataset.id};
  const pick={cmd:"source",kind:src.kind,id:src.id};
  if(S.view==="demo"){ if(startFile(src,pick)){ S.curSrc=src; renderAll(); markStatic(); } return; }
  S.curSrc=src; S.start=null; stopMonitor(); send(pick);
  paintHeader();
};
/* 파일을 처음부터 흘리며 듣는다. cmd = source(그 파일을 고른다) 또는 replay(지금 파일을 되감는다) — start 를 붙이면 서버가 한 번에
   한다: 듣던 녹음을 버리고 → 입력을 바꾸고 → 바로 듣기 시작한다. 알림도 그 순서로 온다(앞 녹음의 take cancel → device → resume · take start).
   소리는 이 클릭(제스처) 안에서 켠다 — 나중에 켜면 브라우저가 막는다(맥 Safari). 그래서 그사이 지나가는 앞 녹음 · 앞 요청의 알림이 방금 켠
   소리를 끄거나 화면을 되돌리지 않게, 이 클릭의 녹음이 시작될 때까지(S.start) 그것들을 흘려보낸다.
   q = 아직 device 답이 오지 않은 요청들(빠르게 두 번 고르면 둘). 마지막 요청의 답 뒤에 오는 take start 가 이 클릭의 녹음이다.
   입력을 못 바꿨으면(error) 거두고, 답이 없으면 START_WAIT 뒤에 거두고 서버 상태(status)를 따른다. */
const START_WAIT=12000;
const starting=()=>!!S.start&&Date.now()<S.start.until;
const sameSrc=(a,b)=>!!a&&!!b&&String(a.kind)===String(b.kind)&&String(a.id)===String(b.id);
function startFile(src,cmd){
  if(!src||!send(Object.assign({},cmd,{start:true}))) return false;
  const me={q:(starting()?S.start.q:[]).concat({kind:src.kind,id:src.id}),until:Date.now()+START_WAIT}; S.start=me;
  stopResultAudio(); startMonitor(src);
  beginListening("inspect");
  setTimeout(()=>{ if(S.start===me) undoStart(); },START_WAIT+100);
  return true;
}
ACT.preset=el=>{
  $("srcMenu").hidden=true;
  const n=el.dataset.v, sp=S.setup;
  const has=sp&&((sp.normals||[]).length||(sp.faults||[]).length||(sp.noise&&sp.noise.done));
  if(has&&!confirm(n==="clear"?L("cfClear"):L("cfPreset"))) return;
  if(send({cmd:"preset",name:n})){ setWait("preset"); renderAll(); }    /* 서버가 예시를 읽고 기준을 계산하는 몇 초 동안 보이게 */
};
ACT.sessReset=()=>{ $("srcMenu").hidden=true; if(confirm(L("cfSession"))) send({cmd:"session",action:"reset"}); };
ACT.lang=()=>{ $("srcMenu").hidden=true; LANG=LANG==="ko"?"en":"ko"; try{localStorage.setItem("lang",LANG);}catch(_){} applyLang(); };

/* ── 서버 → 페이지: 공통 핸들러 ───────────────────────────────── */
H.hello=function(m){
  /* 서버 코드가 바뀐 뒤 재연결됐다면 이 탭은 옛 화면이다 — 스스로 새로고침한다 (click) */
  if(m.build){ if(S.build&&m.build!==S.build){ location.reload(); return; } S.build=m.build; }
  /* 같은 빌드의 서버가 다시 떴을 수도 있다 — 같은 id 가 다른 녹음이면 옛 표시 묶음 · 옛 소리가 나온다.
     다른 녹음의 표시 묶음과 늦게 오는 그 응답은 버리고, 소리는 다음 재생 때 새로 받는다. */
  dropRecCache(); staleAudio();
  /* 이 연결의 첫 상태다. 끊긴 동안 · 이어진 뒤 hello 전에 눌러 둔 소리는 여기서 멈춘다 — hello 가 다른 창의 마이크 녹음을 알릴 수 있다 */
  stopResultAudio(); stopMonitor(); S.ready=true;
  /* 서버가 다시 떴나 — 메시지 번호(ev)가 이 탭이 본 것보다 작으면 새 실행이다. 녹음은 메모리에만 있어 새 실행의 R0020 은 다른 녹음이다:
     메모 초안은 실행(S.run)과 녹음 번호로 묶는다(setup.js) */
  if(fin(m.ev)){ if(S.evMax!=null&&+m.ev<S.evMax) S.run=(S.run|0)+1; S.evMax=+m.ev; }
  S.hello=m;
  S.rev=m.rev|0;                 /* 서버가 다시 떴으면 rev 가 작아진다 — 비교하지 않고 받는다 (click) */
  S.lastToggle=0; S.start=null; S.gone=null; S.wait=null;
  S.device=m.device||null; S.inputs=m.inputs||[]; S.srcRev=srcRevOf(m);
  S.sources=Object.assign({examples:[],library:[]},m.sources||{});
  if(m.dial) S.dial=Object.assign({},S.dial,m.dial);
  S.paused=!!m.paused; S.phase=m.phase||"standby"; S.purpose=m.purpose||"inspect";
  const sp=m.setup?(m.setup.snapshot||m.setup):null;
  if(sp) acceptSetup(sp,true);
  S.take=m.take||null; S.again=false;
  S.wins=(m.take&&Array.isArray(m.take.windows)?m.take.windows:[]).filter(w=>w&&w.idx!=null&&!oldRef(w));      /* 도중에 붙은 탭 — 그때까지의 단위를 같이 받는다 */
  S.busy=(sp&&sp.busy)||null;
  if(m.session){ S.session=m.session; S.sessionRev=m.session.session_rev; if(m.session.counts) S.counts=m.session.counts; }
  if(typeof logHello==="function") logHello(m);      /* 기록 화면의 목록 — 장부(session.recs)는 hello 에만 실려 온다. 그 뒤로는 결과가 올 때마다 화면이 잇는다(log.js) */
  S.result=m.last_result&&!oldRef(m.last_result)?m.last_result:null; S.variants=m.last_variants||null;
  resetResultView();
  /* 다시 이었으면 그사이 흐름은 받지 못했다 — 옛 흐름 버퍼에 새 프레임을 이으면 시작 표시가 어긋난다 */
  liveReset();
  renderAll(); markStatic();
};
H.paused=function(m){
  if(!acceptRev(m)) return;
  if(asked()) return;                    /* 이 창이 방금 시작을 눌렀다 — 앞의 것이 멈췄다는 답이고, 누른 녹음은 곧 시작된다 */
  S.paused=true; stopMonitor();
  if(S.phase==="listening") S.phase=keepable(S.take)?"finishing":S.result?"result":"standby";
  renderAll(); markStatic();
};
H.resume=function(m){
  if(!acceptRev(m)) return;
  if(starting()&&S.start.cancel) return;      /* 거두는 중인 시작의 답이다 — 곧 그 번호로 취소한다 */
  if(!liveView()&&Date.now()-S.lastToggle>2000) beginListening(S.purpose);  /* 다른 곳(다른 탭)에서 시작한 경우 */
  S.paused=false; if(!isLivePhase()) S.phase="listening"; renderAll(); markStatic();
};
const devKey=d=>!d?"":d.kind==="file"?(()=>{ const s=devSrc(d); return "file:"+(s?s.kind+":"+s.id:""); })():d.kind+":"+(d.index!=null?d.index:"");
H.device=function(m){
  stopResultAudio();                                 /* 입력을 바꾸면 이전 결과의 A/B · 섞은 소리도 멈춘다 */
  const prevKey=devKey(S.device), sv=srcRevOf(m); if(sv!=null) S.srcRev=sv;
  S.device=m.device||S.device; if(m.inputs) S.inputs=m.inputs;
  /* 지난 status 의 재생 위치는 이전 입력의 것이다 — 다음 status 전까지 새 입력의 위치로 */
  if(S.st&&S.device&&S.device.kind==="file"){ S.st.src_pos=fin(S.device.pos_s)?+S.device.pos_s:0; S.st.src_ended=!!S.device.ended;
    if(fin(S.device.dur_s)) S.st.src_dur=+S.device.dur_s; }
  if(!S.device||S.device.kind!=="file") S.curSrc=null; else S.curSrc=devSrc(S.device)||S.curSrc;
  /* 이 창이 방금 고른(되감은) 파일의 답이면 화면과 소리를 그대로 둔다 — 듣기는 서버가 이어서 시작한다(take start) */
  const go=starting()?S.start:null;
  if(go){ const k=m.device?go.q.findIndex(x=>sameSrc(x,devSrc(S.device))):-1; if(k>=0) go.q.splice(0,k+1); }
  else{ stopMonitor(); liveReset(); if(m.standby){ S.paused=true; S.take=null; S.wins=[]; S.phase=S.result?"result":"standby"; } }
  /* 입력을 못 바꿨거나 다른 창이 바꾼 탓에 시작하지 못했으면 서버는 오류 바로 뒤에 지금 입력을 다시 알린다 — '입력 전환' 토스트로 그 이유를 덮지 않는다.
     같은 파일을 되감은 것은 입력이 바뀐 것이 아니다 — 알리지 않는다. */
  const failed=S.swFailAt&&Date.now()-S.swFailAt<2000; S.swFailAt=0;
  if(m.device&&!failed&&!(go&&go.q.length)&&devKey(S.device)!==prevKey) toast(L("inputSw")(S.device.kind==="file"?(srcLabel(S.curSrc)||S.device.label||L("fileSrc")):(S.device.label||S.device.name||"")));
  renderAll(); markStatic();
};
const NO_SWITCH={input_switch_failed:1,unknown_source:1,replay_unsupported:1};
const NO_SETUP={busy:1,apply_failed:1,preset_failed:1,import_failed:1,request_failed:1,setup_full:1,unknown_preset:1,not_found:1,bad_import:1};
const NO_START={source_changed:1,no_input:1,input_lost:1,record_needs_mic:1,busy:1,request_failed:1,setup_full:1};
H.error=function(m){
  console.warn("[server]", m.code, m.msg);
  if(m.code==="input_switch_failed"||m.code==="source_changed") S.swFailAt=Date.now();
  /* 누른 시작을 서버가 하지 못했다. 파일을 잇달아 골랐으면 오류는 가장 먼저 누른 요청의 것이고, 그 뒤의 요청은 아직 남아 있다.
     시작 자체의 거절(NO_START)은 이 창이 답을 기다리는 동안만 — 다른 요청의 거절과 섞지 않는다. 다음 status(0.1초)가 서버의 실제 상태로 맞춘다 */
  if(starting()&&(NO_SWITCH[m.code]||m.code==="source_changed")){ S.start.q.shift(); if(!S.start.q.length) undoStart(); }      /* source_changed: 다시 듣기를 누른 사이 다른 창이 입력을 바꿨다 */
  else if(NO_START[m.code]&&asked()&&!(starting()&&S.start.q.length)) undoStart();
  /* 감도 시연은 이 녹음 · 이 기준에서는 끝났다 — 다시 오지 않는다. 칸이 '계산하는 중' 에 머물지 않게 그 사실을 남긴다 */
  if(m.code==="variants_failed"&&variantsExpected(S.result)&&!curLadder()&&(m.take_id==null||m.take_id===S.result.rec.id)&&(m.applied_rev==null||m.applied_rev===S.result.applied_rev)){
    S.variants={take_id:S.result.rec.id,applied_rev:S.result.applied_rev,ladder:[],reason:"error"}; renderAll(); }
  /* 셋업 요청이 거절됐으면(바쁨 등) 기다리는 표시를 내린다 — 서버의 setup 답이 곧 오지만 그 전에도 */
  if(S.wait&&NO_SETUP[m.code]){ S.wait=null; renderAll(); }
  toast(errText(m.code));
};
function errText(code){ const k="err_"+code; return STR.ko[k]===undefined?L("errGeneric")(code||"?"):L(k); }

/* ── 전부 다시 칠하기 (메시지가 올 때 · 화면이 바뀔 때. stream 10Hz 에서는 부르지 않는다) ── */
function renderAll(){
  paintHeader();
  try{ renderDemo(); }catch(e){ console.error("[page] demo render failed",e); }
  try{ renderSetup(); }catch(e){ console.error("[page] setup render failed",e); }
  try{ if(typeof renderLog==="function") renderLog(); }catch(e){ console.error("[page] record render failed",e); }
}
function markStatic(){ S.staticDirty=true; }

/* ── 렌더 루프 ────────────────────────────────────────────────
   데이터는 10Hz 로 10프레임씩 오지만 화면은 매 프레임 그린다. 보간하는 것은 표시 위치뿐이고
   데이터는 건드리지 않는다 — 없는 신호를 만들어 보여주지 않는다 (click). 정지 화면(결과)은 바뀔 때만 다시 그린다. */
let tPrev=0;
function snapCanvas(o){ const c=document.createElement("canvas"); c.width=o.c.width||1; c.height=o.c.height||1;
  try{ c.getContext("2d").drawImage(o.c,0,0); }catch(_){} return c; }
function startXf(){ if(!CW||!CS) return; S.xf={wave:snapCanvas(CW),spec:snapCanvas(CS),t0:performance.now(),dur:170}; }
function fadeOut(xf,p){            /* 직전 화면을 점점 투명하게 덮는다 = 진짜 crossfade (opacity 깜빡임 없음) */
  for(const [o,snap] of [[CW,xf.wave],[CS,xf.spec]]){
    if(!snap||!o||!o.w) continue;
    o.g.save(); o.g.globalAlpha=1-p; o.g.drawImage(snap,0,0,o.w,o.h); o.g.restore();
  }
}
function frame(ts){
  const dt=Math.min(0.05,(tPrev?ts-tPrev:16)/1000); tPrev=ts;
  const lv=liveView();
  if(S.wasLive!==null&&lv!==S.wasLive) startXf();   /* 실시간 ↔ 결과 경계에서 직전 화면을 떠 둔다 */
  if(lv!==S.wasLive&&!lv) S.staticDirty=true;
  S.wasLive=lv;
  const xf=S.xf, p=xf?Math.min(1,(ts-xf.t0)/xf.dur):1;
  try{
    if(lv){ liveTick(dt); }
    else if(S.staticDirty||xf){ S.staticDirty=false; drawStaticWave(dt); drawStaticSpec(); }
    if(xf&&p<1) fadeOut(xf,p);
  }catch(e){ console.error("[page] draw failed",e); }
  try{ npTick(); }catch(e){ console.error("[page] now-playing mark failed",e); }
  if(xf&&p>=1){ S.xf=null; if(!lv) S.staticDirty=true; }
  requestAnimationFrame(frame);
}

/* ── 시작 ─────────────────────────────────────────────────────── */
function boot(){
  CW=reg("wave",()=>{ if(liveView()) drawLiveWave(); else drawStaticWave(0); });
  CS=reg("spec",()=>{ if(liveView()) drawLiveSpec(); else drawStaticSpec(); });
  applyLang();
  addEventListener("resize",()=>{ if(typeof fitTools==="function") fitTools(); for(const k in CV){ fit(CV[k]); CV[k].draw&&CV[k].draw(); } });
  requestAnimationFrame(frame);
  if(S.fixture){
    /* 개발용: ?fixture=base_out — 서버 없이 tests/web_fixtures/ 의 메시지를 재생한다. 평소에는 아무 일도 하지 않는다. */
    const s=document.createElement("script");
    s.src="../tests/web_fixtures/fixture.js";
    s.onload=()=>{ try{ FX.start(S.fixture); }catch(e){ console.error("[fixture] start failed",e); } };
    s.onerror=()=>{ toast(L("fxMissing")); S.fixture=null; connect(); };   /* 로더가 없으면(실제 서버) 평소처럼 잇는다 */
    document.body.appendChild(s);
  }else connect();
}

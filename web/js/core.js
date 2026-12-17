"use strict";
/* core — 공유 상태 · WebSocket · 캔버스 등록 · 헤더 · 화면 전환 · 렌더 루프.
   Python 이 오디오 · 엔진 · 모든 상태의 주인이다. 이 페이지는 받은 것을 그리고 들려줄 뿐이다
   (click 데모와 같은 원칙). 판정 · 잠금 여부는 서버가 정하고, 페이지는 문장을 코드와 숫자로 조립한다. */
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
  phase:"standby", purpose:"inspect", paused:true, cap:null, st:null,
  dial:{pos:0, rings:{"-1":2.4,"0":1.8,"1":1.4}, example:true},
  setup:null, session:null, counts:null,
  result:null, variants:null,
  view:"demo", tab:"a", sel:0, pair:"near", cmp:null, cmpReq:0,
  device:null, inputs:[], sources:{examples:[],library:[]}, curSrc:null,
  noiseDb:null, overNoiseDb:null,
  live:null, liveHist:[[],[],[],[],[]],
  xf:null, wasLive:null, staticDirty:true, rgain:null, swFailAt:0,
  busy:null, wait:null, auto:null,
};
const AXES=["wobble","tone","loud","sharp","perc"];
/* 지도의 5축 눈금 각도(svg 도, + = 아래). 서버가 hello.map_axis_deg 를 주면 그것을 쓴다(값의 주인은 app/config.py). */
const MAP_AXIS_DEG_DEFAULT={wobble:-126, perc:-54, sharp:18, loud:90, tone:162};

const ringOf=pos=>{const r=S.dial&&S.dial.rings; const v=r?(r[String(pos)]!=null?r[String(pos)]:r[pos]):null; return v==null?null:+v;};
/* '기준 정상 N대' 의 N = 서로 다른 모터 수(applied.n_motor). 같은 파일을 여러 번 넣으면 녹음 수(n_normal)보다 작다.
   옛 서버(n_motor 없음)면 녹음 수를 쓴다. */
const nNormal=()=>{const a=S.setup&&S.setup.applied; if(!a) return 0;
  return a.n_motor!=null&&isFinite(a.n_motor)?(a.n_motor|0):(a.n_normal|0);};
const nFault=()=>{const a=S.setup&&S.setup.applied; return a?(a.n_fault|0):0;};
/* 적용본의 정상 · 견본 목록 — 엔진이 실제로 쓴 것(applied.normals/faults 의 used !== false). 초안을 고쳐도
   적용하기 전까지는 이 목록이 그대로다. 옛 서버(목록 없음)면 초안에서 녹음 체크를 통과한 것. */
function appliedLists(){
  const sp=S.setup||{}, ap=sp.applied||{};
  const normals=Array.isArray(ap.normals)?ap.normals.filter(x=>x&&x.used!==false)
    :(sp.normals||[]).filter(x=>x&&(!x.check||x.check.ok!==false));
  const faults=Array.isArray(ap.faults)?ap.faults.filter(x=>x&&x.used!==false):(sp.faults||[]).filter(Boolean);
  return {normals,faults};
}
/* 데모 화면의 상태 = 보이는 결과가 잰 기준의 상태(없으면 적용된 셋업의 상태) */
function demoState(){
  if(S.result&&S.result.state) return S.result.state;
  return (S.setup&&S.setup.state)||"s0";
}
const isRefState=st=>st==="s1n"||st==="s2";
const isLivePhase=()=>S.phase==="armed"||S.phase==="capturing"||S.phase==="analysing";
/* 실시간 화면 = 정지가 아니고 듣는 중 · 녹음 중 · 분석 중. 분석 중에도 흐름은 계속 흐른다(서버 streamer 는 엔진과 독립). */
function liveView(){ return !S.paused && isLivePhase(); }

/* 서버 rev 보다 낡은 상태 메시지는 버린다 — in-flight 역전 차단 (click) */
function acceptRev(m){ if(m.rev===undefined) return true; if(m.rev<S.rev) return false; S.rev=m.rev; return true; }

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
  ws.onopen=()=>{S.conn=true;paintHeader();};
  ws.onmessage=e=>{let m;try{m=JSON.parse(e.data);}catch(err){console.error("[ws] bad message",err);return;}dispatch(m);};
  ws.onclose=()=>{S.conn=false;paintHeader();setTimeout(connect,1500);};
  ws.onerror=()=>{};
}
/* 핸들러 하나가 예외를 내도 그 메시지만 버린다 (click 에서 stream 핸들러가 5틱마다 죽어 지도가 빈 사고) */
function dispatch(m){
  const h=m&&H[m.type]; if(!h) return;
  try{ h(m); }catch(e){ console.error("[page] handler failed:", m.type, e); }
}
function send(o){
  if(S.fixture){ if(typeof FX!=="undefined"&&FX.onSend) FX.onSend(o); return true; }
  if(ws&&ws.readyState===1){ ws.send(JSON.stringify(o)); return true; }
  toast(L("notConn")); return false;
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
function setHtml(el,html){ if(!el||PAINTED.get(el)===html) return false; PAINTED.set(el,html); el.innerHTML=html; return true; }
function setText(el,tx){ if(!el) return false; tx=String(tx==null?"":tx); if(el.textContent===tx) return false; el.textContent=tx; return true; }
function setCls(el,cls){ if(el&&el.className!==cls) el.className=cls; }
function setAttr(el,k,v){ if(!el) return; if(v==null||v===""){ if(el.hasAttribute(k)) el.removeAttribute(k); } else if(el.getAttribute(k)!==v) el.setAttribute(k,v); }
const fin=v=>v!=null&&isFinite(v);
function nf(v,d){ if(!fin(v)) return "–"; const s=(+v).toFixed(d); return +s===0?(0).toFixed(d):s; }
function sg(v,d){ if(!fin(v)) return "–"; const s=nf(v,d); return (+s>0?"+":"")+s; }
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
  const sp=S.setup, ap=sp&&sp.applied;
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
   그 전에 떠난 요청의 응답은 캐시에도 화면에도 쓰지 않는다(r86 F8 재시작). */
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
document.addEventListener("keydown",e=>{ if(e.key==="Escape"){ const m=$("srcMenu"); if(m) m.hidden=true; } });

/* ── 화면 전환: 한 문서 · 두 화면. 숨은 캔버스는 0 크기라 보일 때 다시 맞추고 그린다. ── */
function setView(v){
  if(v!=="demo"&&v!=="setup") return;
  S.view=v; document.body.dataset.view=v;
  $("srcMenu").hidden=true;
  scrollTo(0,0);
  requestAnimationFrame(()=>{ for(const k in CV){ fit(CV[k]); } markStatic(); });
  renderAll();
}
ACT.openSetup=()=>{
  /* 셋업 화면에서는 검사를 멈춰 둔다 — 셋업 녹음 중에 모터를 켜도 검사 녹음으로 잡히지 않게 */
  if(!S.paused&&S.purpose==="inspect"&&isLivePhase()){ S.paused=true; S.lastToggle=Date.now(); send({cmd:"pause"}); stopMonitor(); }
  setView("setup");
};
ACT.closeSetup=()=>setView("demo");

/* ── 헤더 ───────────────────────────────────────────────────── */
const ICON={
  /* 네모 = 멈춤(듣는 중 · 녹음 중에 가운데 버튼과 듣기 단추가 보이는 것), 동그라미 = 녹음, 세모 = 재생 */
  stop:'<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="2.5"/></svg>',
  stopSm:'<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5.5" y="5.5" width="13" height="13" rx="2.5"/></svg>',
  spin:'<svg class="spin" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  spinSm:'<svg class="spin" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  mic:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/></svg>',
  file:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/></svg>',
  pause:'<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5" y="4" width="5" height="16" rx="1"/><rect x="14" y="4" width="5" height="16" rx="1"/></svg>',
  play:'<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4.5v15l12-7.5z"/></svg>',
  rec:'<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="7" fill="currentColor"/></svg>',
  wait:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  set:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2.2"/><circle cx="8" cy="17" r="2.2"/></svg>',
  try:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12h3l2-6 4 12 2-6h5"/></svg>',
  lock:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>',
  check:'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  plus:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
  arrow:'<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
  back:'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>',
  warn:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4l9 16H3z"/><path d="M12 10v4.5M12 17.4v.1"/></svg>',
  info:'<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.6v.1"/></svg>',
};
/* 듣기 단추의 아이콘 한 쌍: 멈춰 있으면 ▶, 소리가 나는 동안(.playing)은 ■ — CSS(.pico)가 하나만 보인다 */
const PICO='<span class="pico">'+ICON.play+ICON.stopSm+'</span>';
function capInfo(){ return S.cap||(S.st&&S.st.cap)||null; }
const fileDev=()=>!!(S.device&&S.device.kind==="file");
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
/* 셋업 녹음(방 소음 · 정상 · 불량)이 모터를 기다리는 중 · 녹음 중 · 정리 중인가 — 그동안 서버는 적용 · 비우기를 받지 않는다 */
const setupRecOn=()=>isLivePhase()&&!S.paused&&!!S.purpose&&S.purpose!=="inspect";
/* 가운데 상태 pill — 상태 하나에 painter 하나 (click 의 badge()).
   아이콘은 '누르면 하는 일' 이다: 듣는 중 · 녹음 중 = 네모(멈춤), 멈춘 뒤 = 동그라미(마이크: 다시 녹음) · 세모(파일: 다시 재생 · 녹음).
   녹음 중(꽉 찬 빨강 · 깜빡이는 네모)과 녹음 끝(옅은 분홍 · '녹음 끝 … 누르면 다시 녹음')이 한눈에 갈리게 한다. */
function pillInfo(){
  const st=demoState(), ph=S.phase, pur=S.purpose, r=S.result;
  const lab=r&&r.rec?r.rec.label:"";
  const cap=capInfo();
  const setupCap=pur&&pur!=="inspect";
  const file=fileDev();
  if(!S.fixture&&(!S.hello||!S.conn)) return {tone:"still",icon:"wait",text:S.hello?L("lost"):L("connecting")};
  if(S.view==="setup"&&!(isLivePhase()&&setupCap&&!S.paused)) return {tone:"still",icon:"set",text:L("pSetup")};
  if(S.device&&S.device.kind==="none") return {tone:"still",icon:"info",text:L("pNoSrc")};
  if(!S.paused&&ph==="capturing"){
    const t=cap&&fin(cap.t_s)?nf(cap.t_s,1):"0.0";
    const d=cap&&fin(cap.dur_s)?nf(cap.dur_s,0):nf(S.hello&&S.hello.rec?S.hello.rec.dur_s:12,0);
    return {tone:"rec",icon:"stop",text:L("pCap")(pur,t,d,cap&&cap.label||""),tip:L("pTipStop")};
  }
  if(!S.paused&&ph==="analysing") return {tone:"run",icon:"wait",text:L("pAna")(pur),tip:L("pTipStop")};
  if(!S.paused&&ph==="armed"){
    let tx;
    if(setupCap) tx=L("pArmedSetup")(pur);
    else if(file) tx=L("pArmedFile");
    else if(isRefState(st)) tx=L("pArmedRef");
    else tx=(S.counts?S.counts.total|0:0)>0?L("pArmedNext"):L("pArmedFirst");
    return {tone:"run",icon:"stop",text:tx,tip:L("pTipStop")};
  }
  if(st==="s1n"&&S.sel>0){ const v=curVariant(); if(v) return {tone:"try",icon:"try",text:L("pTry")(lab,sg(v.db,0)+" dB"),tip:L("pTipTry")}; }
  const icon=file?"play":"rec", tip=file?L("pTipFile"):L("pTipMic");
  if(r) return {tone:"pause",icon,text:(isRefState(st)?L("pDoneIns"):L("pDoneRec"))(lab,file),tip};
  return {tone:"pause",icon,text:L("pStandby")(file),tip};
}
const isHeld=r=>!!(r&&r.verdict&&r.verdict.kind==="hold");
/* 서버가 감도 시연(섞은 소리)을 계산해 보내는 결과인가 — 서버 조건(pipeline _wants_variants)과 같게: 검사 녹음(role test) ·
   보류 아님(정상만 상태는 부르는 쪽이 본다). 셋업 녹음 결과에 줄을 띄우면 '계산하는 중…' 이 끝나지 않는다.
   role 이 없는 옛 메시지(fixture)는 검사로 본다. */
const variantsExpected=r=>!!(r&&r.rec&&(r.rec.role==="test"||r.rec.role==null)&&!isHeld(r));
/* 지금 결과의 감도 시연 사다리. null = 아직 없음(계산 중) · [] = 받았지만 비었다.
   같은 녹음 · 같은 적용본(applied_rev)으로 잰 것만 쓴다 — 새 기준으로 다시 잰 결과에 옛 사다리를 얹지 않는다(F8).
   보류 결과에는 감도 시연이 없다: 섞은 소리도 모두 보류라 '밖' 으로 그려지면 거짓말이 된다(F9). */
function curLadder(){
  const r=S.result, v=S.variants;
  if(!r||!r.rec||isHeld(r)||!v||v.rec_id!==r.rec.id) return null;
  if(v.applied_rev!=null&&r.applied_rev!=null&&v.applied_rev!==r.applied_rev) return null;
  return Array.isArray(v.ladder)?v.ladder:[];
}
function curVariant(){ const lad=curLadder(); return lad&&S.sel>=1?(lad[S.sel-1]||null):null; }
function paintPill(){
  const pi=pillInfo(), b=$("pill");
  setCls(b,"pill"+(pi.tone==="pause"?"":" "+pi.tone));
  setHtml($("pillIco"),ICON[pi.icon]||"");
  setText($("pillTx"),pi.text);
  setAttr(b,"title",pi.tip||"");
  const live=isLivePhase()&&!S.paused;
  const noise=S.purpose==="noise";
  /* '지금 시작' — 듣는 중(armed)이면 늘. 파일 입력이면 대기(standby)에서도 보인다: 누르면 재생과 녹음이 지금 위치
     (막 고른 파일이면 처음)에서 같이 시작한다 — 소리가 작아 저절로 시작되지 않는 예시를 늦지 않게 잡는다(C13).
     끝난 파일에는 없다(서버가 file_ended 로 거절한다 — 가운데 버튼을 누르면 처음부터 다시 흐른다). */
  const dv=S.device, isFile=fileDev();
  const armedStart=live&&S.phase==="armed"&&!noise&&!(dv&&dv.kind==="none");
  const standbyStart=S.paused&&S.phase==="standby"&&isFile&&S.view==="demo"&&(!S.purpose||S.purpose==="inspect");
  const bs=$("bStart"), bc=$("bCancel");
  const showStart=(armedStart||standbyStart)&&!(isFile&&fileEnded());
  if(bs.hidden===showStart) bs.hidden=!showStart;
  setText(bs,L("startNow")); setAttr(bs,"title",L("startTip"));
  setText(bc,L("cancel"));
  const showCancel=live&&(S.phase==="capturing"||S.phase==="analysing"||(S.phase==="armed"&&S.purpose!=="inspect"));
  if(bc.hidden===showCancel) bc.hidden=!showCancel;
}
ACT.pill=()=>{
  const pi=pillInfo();
  if(pi.tone==="still") return;
  if(pi.tone==="try"){ S.sel=0; renderAll(); markStatic(); return; }
  S.lastToggle=Date.now();
  if(!S.paused&&isLivePhase()){
    S.auto=null; MON_KEEP=0;
    S.paused=true; send({cmd:"pause"}); stopMonitor();
  }else if(fileNoHead()){
    /* 조용한 머리 없이 모터와 같이 시작하는 파일(예시 normal_05 · normal_08): 저절로 잡을 '시작' 이 없다 — 처음으로 되감아
       파일 처음부터 녹음한다('누르면 다시 재생 · 녹음' 이 말 그대로 되게). 서버가 되감았다고 알리면 start 를 보낸다. */
    autoStart(devSrc(S.device)||S.curSrc,{cmd:"replay"},"start");
  }else{
    /* 결과에서 다음 모터로: 흐름 버퍼를 비운다 — 이전 모터 소리가 이음매 없이 붙어 보이지 않게 */
    if(!isLivePhase()) liveReset();
    S.sel=0;                                      /* 감도 시연은 멈춘 결과를 보는 방식 — 다음 모터로 가면 원래로 */
    S.paused=false; if(!isLivePhase()) S.phase="armed";
    const rw=rewindIfEnded(true);
    send({cmd:"resume"}); if(!rw) resumeMonitor();  /* 소리는 이 클릭 안에서 시작해야 재생이 허용된다 */
  }
  renderAll(); markStatic();
};
/* 대기 중인 파일에서 누르면 서버가 재개하고 지금 sample 을 모터 시작으로 녹음한다(main 'start') — 소리도 이 클릭
   안에서 같이 시작해야 브라우저가 재생을 허용한다(C13). 듣는 중이면 지금을 모터 시작으로 녹음만 건다. */
ACT.start=()=>{
  const fromStandby=S.paused&&!isLivePhase()&&!!(S.device&&S.device.kind==="file")&&!fileEnded();
  if(fromStandby){ S.lastToggle=Date.now(); liveReset(); S.sel=0; S.paused=false; S.phase="armed"; }
  if(send({cmd:"start"})&&fromStandby) resumeMonitor();
  if(fromStandby){ renderAll(); markStatic(); }
};
ACT.cancel=()=>{ send({cmd:"cancel"}); };

function setupBtnInfo(){
  const sp=S.setup, ap=sp&&sp.applied;
  const n=ap?nNormal():0, f=ap?ap.n_fault|0:0;
  let tx, amber=false;
  if(!ap||(n===0&&f===0)){ tx=ap&&ap.noise?L("sbNoiseOnly"):L("sbNone"); amber=true; }
  else if(n===0){ tx=L("sbFaultsOnly")(f); amber=true; }
  else if(n<5){ tx=L("sbFew")(n,f); amber=true; }
  else tx=f?L("sbRefSamples")(n,f):L("sbRefOnly")(n);
  return {tx,amber,dirty:!!(sp&&sp.dirty)};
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
    sub=(src&&src.kind==="library"?L("subLib"):L("subEx"))(khz(d))+(d.ended||(S.st&&S.st.src_ended)?L("subEnded"):"");
  }else{ nm=d.label||d.name||L("mic"); sub=L("subMic")(khz(d)); }
  setText($("devName"),nm); setText($("devSub"),sub);
  /* pill · 셋업 버튼 · 세션 · 카운터 — 10 Hz 로 불리므로 바뀐 것만 쓴다(setHtml · setText: 누르는 사이 버튼 안이 바뀌지 않게) */
  paintPill();
  /* 셋업 작업(적용 · 예시 시나리오 · 파일 넣기)이 도는 동안 셋업 버튼이 그 일을 알린다 — 눌렀는데 아무 일도 없어 보이지 않게 */
  const sb=setupBtnInfo(), b=$("bSetup"), bk=busyKind();
  setCls(b,"setupbtn demo-only"+(bk?" busy":sb.amber?" amber":""));
  setHtml(b,(bk?ICON.spin:ICON.set)+esc(L("setup"))+`<span class="st">${esc(bk?busyTx(bk):sb.tx)}</span>`+
            (!bk&&sb.dirty?`<span class="dirty">${esc(L("sbDirty"))}</span>`:""));
  setHtml($("bBack"),ICON.back+esc(L("backDemo")));
  const mb=$("mapBusy"); if(mb){ const on=!!bk; if(mb.hidden===on) mb.hidden=!on; if(on) setHtml(mb,ICON.spinSm+esc(busyTx(bk))); }
  const ss=S.st&&fin(S.st.session_s)?S.st.session_s:null;
  if(ss!=null){ const t=Math.max(0,Math.floor(ss)); const h=Math.floor(t/3600),m=Math.floor(t/60)%60,s=t%60;
    setText($("sess"),`${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`); }
  const c=S.counts||{total:0,setup:0,inspect:0};
  setText($("cnt"),c.total|0);
  const st=demoState();
  setText($("cntTail"),st==="s0"?L("tailS0"):st==="s1f"?L("tailLock"):L("tailCounts")(c.setup|0,c.inspect|0));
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
   종류는 examples.json(예시 원장, /assets/examples/)의 kind 코드(tick · tone · hiss · stored|loud · faint · normal · room)다.
   설명은 들리는 소리만 적는다: kind stored(또는 loud) = 다른 것보다 큰 소리. 원장을 못 읽으면(옛 설치 · fixture) 서버가 준
   kind, 그다음 파일 id 의 꼬리(fault_tick → tick)에서 읽는다. */
const EX_KINDS=["tick","tone","hiss","stored","loud","faint"];
const KIND_KEY={tick:"kind_tick",tone:"kind_tone",hiss:"kind_hiss",stored:"kind_loud",loud:"kind_loud",faint:"kind_faint"};
let EX_MAN=null;                       /* id → {kind, quiet_head} — loadExManifest 가 채운다 */
function loadExManifest(){
  if(EX_MAN!==null||typeof fetch!=="function") return;
  EX_MAN={};
  fetch("assets/examples/examples.json",{cache:"no-store"}).then(r=>r.ok?r.json():null).then(j=>{
    if(!j||!Array.isArray(j.items)) return;
    const m={};
    for(const it of j.items) if(it&&it.id!=null) m[String(it.id)]={kind:String(it.kind||"").toLowerCase(),
      quiet_head:typeof it.quiet_head==="boolean"?it.quiet_head:null};
    EX_MAN=m;
    /* 이미 그려진 이름(머리 · 열린 메뉴 · 셋업의 '예시에서 추가')만 다시 — 이름표일 뿐이라 실패해도 조용히 둔다 */
    try{ paintHeader(); }catch(_){}
    try{ if(!$("srcMenu").hidden) buildSrcMenu(); }catch(_){}
    try{ if(document.body.dataset.view==="setup") renderSetup(); }catch(_){}
  }).catch(()=>{});
}
function exKind(x){
  if(!x) return null;
  const role=String(x.role||"").toLowerCase(), k=String(x.kind||"").toLowerCase();
  const man=EX_MAN&&x.id!=null?EX_MAN[String(x.id)]:null, mk=man?man.kind:"";
  if(EX_KINDS.indexOf(mk)>=0) return mk;
  if(mk==="room"||mk==="noise") return "noise";
  if(mk==="normal") return "normal";
  if(EX_KINDS.indexOf(k)>=0) return k;
  if(role==="noise"||role==="room"||k==="noise"||k==="room") return "noise";
  if(role.indexOf("normal")===0||k==="normal") return "normal";
  const m=/^(?:fault|stored)_([a-z]+)/i.exec(String(x.id||"")), tail=m?m[1].toLowerCase():null;
  if(tail&&EX_KINDS.indexOf(tail)>=0) return tail;
  return role.indexOf("fault")===0||role==="stored"||k==="fault"?"fault":null;
}
function exTag(x){
  const kd=exKind(x), parts=[];
  if(kd==="noise") parts.push(L("roleNoise"));
  else if(kd==="normal") parts.push(L("roleN"));
  else if(kd){ parts.push(L("roleF")); if(KIND_KEY[kd]) parts.push(L(KIND_KEY[kd])); }
  return parts.join(" · ");
}
/* 이 파일에 모터가 돌기 전의 조용한 머리가 있는가: true · false · null(모름). 서버가 hello 의 예시 · 외부 녹음 항목에 quiet_head 를
   실어 주면 그것을, 아니면 예시 원장(examples.json)의 값을 쓴다. false 인 파일은 모터 시작을 저절로 잡을 수 없다 —
   파일 처음을 모터 시작으로 녹음한다('지금 시작' 과 같다). 모르면 저절로 잡는 쪽으로 둔다. */
function srcQuietHead(src){
  if(!src) return null;
  const lib=src.kind==="library", list=lib?(S.sources.library||[]):(S.sources.examples||[]);
  for(const x of list) if(x&&String(x.id)===String(src.id)){ if(typeof x.quiet_head==="boolean") return x.quiet_head; break; }
  const man=!lib&&EX_MAN?EX_MAN[String(src.id)]:null;
  return man&&typeof man.quiet_head==="boolean"?man.quiet_head:null;
}
function fileNoHead(){ return fileDev()&&srcQuietHead(devSrc(S.device)||S.curSrc)===false; }
function exTitle(x){ if(!x) return null; const t=exTag(x); return String(x.id)+(t?" · "+t:""); }
function paintWarn(st){
  const bad=[];
  if(st.slicer_alive===false) bad.push(L("wSlice"));
  if(st.src_alive===false) bad.push(L("wSrc"));
  if(!st.paused&&st.starved_s>3) bad.push(L("wStarve")(nf(st.starved_s,1)));
  if(st.qdepth>32) bad.push(L("wQueue")(st.qdepth));
  if(st.resyncs) bad.push(L("wResync")(st.resyncs));
  const wn=$("warn"); wn.textContent=bad.join(" · "); wn.style.display=bad.length?"block":"none";
}

/* ── 입력 메뉴: 마이크 · 예시 파일 · 외부 녹음 · 예시 시나리오(리허설) ── */
function presetNames(){
  const have=S.hello&&Array.isArray(S.hello.presets)?S.hello.presets:null;
  return ["s1n","s1f","s2","clear"].filter(n=>n==="clear"||!have||have.indexOf(n)>=0);
}
const ROLE_TAG={normal:["n","roleN"],fault:["f","roleF"],noise:["","roleNoise"]};
/* 예시 시나리오 단추(입력 메뉴 · 셋업 머리). 셋업 작업이 도는 동안은 누를 수 없고, 누르면 까닭을 알린다 */
function presetBtns(){
  const bk=busyKind(), why=bk?busyTx(bk):"";
  return presetNames().map(n=>`<button data-act="preset" data-v="${n}"${bk?` aria-disabled="true" data-why="${esc(L("whyBusy")(why))}"`:""}>${esc(L("preset_"+n))}</button>`).join("");
}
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
  h+=`<div class="sep"></div><div class="mh">${esc(L("mEx"))}</div>`;
  if(!ex.length) h+=`<div class="none">${esc(L("mNoEx"))}</div>`;
  else h+=`<div class="note">${esc(S.view==="setup"?L("mPickSetup"):L("mPickDemo"))}</div>`;
  for(const x of ex){
    const on=d.kind==="file"&&src&&src.kind==="example"&&String(src.id)===String(x.id);
    const rt=ROLE_TAG[x.role]||["",null], tg=exTag(x);
    /* 'normal_07 · 정상' · 'fault_tick · 불량 · 탁탁' — 설명은 역할 색(정상 파랑 · 불량 주황) */
    h+=`<button class="mi" data-act="src" data-kind="example" data-id="${esc(x.id)}"><span class="ck">${on?"✓":""}</span><span class="fid">${esc(x.id)}</span>`+
       (tg?`<span class="tg ${rt[0]}">· ${esc(tg)}</span>`:"")+`</button>`;
  }
  const lib=S.sources.library||[];
  h+=`<div class="sep"></div><div class="mh">${esc(L("mLib"))}</div>`;
  if(!lib.length) h+=`<div class="none">${esc(L("mNoLib"))}</div>`;
  for(const x of lib){
    const on=d.kind==="file"&&src&&src.kind==="library"&&String(src.id)===String(x.id);
    h+=`<button class="mi" data-act="src" data-kind="library" data-id="${esc(x.id)}"><span class="ck">${on?"✓":""}</span>${esc(x.label||x.name||x.id)}</button>`;
  }
  if(d.kind==="file") h+=`<div class="row"><button data-act="replay">${esc(L("replay"))}</button></div>`;
  h+=`<div class="sep"></div><div class="mh">${esc(L("mPreset"))}</div><div class="note">${esc(L("mPresetNote"))}</div>`+
     `<div class="row">${presetBtns()}</div>`;
  h+=`<div class="sep"></div><div class="row"><button data-act="sessReset">${esc(L("sessReset"))}</button>`+
     `<button data-act="lang">${LANG==="ko"?"English":"한국어"}</button></div>`;
  $("srcMenu").innerHTML=h;
}
ACT.srcMenu=()=>{
  const m=$("srcMenu");
  if(!m.hidden){ m.hidden=true; return; }
  buildSrcMenu();
  const r=$("devBtn").getBoundingClientRect();
  m.style.left=Math.max(8,Math.min(r.left,innerWidth-390))+"px"; m.style.top=(r.bottom+6)+"px";
  m.hidden=false;
};
/* 입력을 골라도 바로 시작하지 않는다 — 시작은 pill(제스처)이 한다 (click 원칙) */
ACT.dev=el=>{ $("srcMenu").hidden=true; S.curSrc=null; stopMonitor(); send({cmd:"device",index:+el.dataset.index}); };
/* 예시 파일 · 외부 녹음은 서버가 실제 경로(ring → trigger → capture)로 한 번 흘린다. 소리는 이 클릭 안에서 페이지가 낸다.
   데모 화면에서 고르면 바로 시작한다: 같은 클릭이 입력을 바꾸고 · 흘리고 · 소리를 내고 · 녹음까지 간다('지금 시작' 을 따로 찾지
   않아도 되게). 조용한 머리가 있는 파일은 모터 시작을 저절로 잡고, 머리가 없는 파일(예시 normal_05 · normal_08)은 파일 처음부터
   녹음한다. 셋업 화면에서 고르면 입력만 바꾼다(셋업에 넣는 것은 카드의 '골라서 추가'). */
ACT.src=el=>{
  $("srcMenu").hidden=true;
  const src={kind:el.dataset.kind,id:el.dataset.id};
  S.curSrc=src; stopMonitor(); S.auto=null;
  const first={cmd:"source",kind:src.kind,id:src.id};
  if(S.view==="demo"){ if(autoStart(src,first,srcQuietHead(src)===false?"start":"resume")){ renderAll(); markStatic(); } return; }
  send(first);                                         /* 서버는 닫힌 채로 준비한다 — 흐름과 소리는 pill 을 누르면 같이 시작 */
  paintHeader();
};
/* 파일을 처음부터 흘리며 녹음까지 간다. first = 먼저 보낼 명령(source: 그 파일을 고른다 · replay: 지금 파일을 되감는다),
   mode = 서버가 그 파일로 준비됐다고 알려 오면(device) 보낼 명령: resume(모터 시작을 저절로 잡는다) · start(지금 = 파일 처음을
   모터 시작으로 녹음한다). 소리는 이 클릭(제스처) 안에서 켠다 — 나중에 켜면 브라우저가 막는다(맥 Safari).
   서버는 입력을 바꾸며 paused · device(standby) 를 먼저 돌려보낸다. 그 메아리가 화면을 '정지' 로 되돌리거나 방금 켠 소리를
   끄지 않게 한다(S.auto · MON_KEEP). 입력을 못 바꿨으면(error) 그만두고, 4초 안에 답이 없으면 서버 상태(status)를 따른다. */
function autoStart(src,first,mode){
  S.auto=null;
  if(!src||!send(first)) return false;
  S.auto={kind:String(src.kind),id:String(src.id),mode,until:Date.now()+4000};
  stopResultAudio();
  startMonitor(src); MON_KEEP=Date.now()+2500; MON_KEEP_URL=src.url||srcUrl(src);
  if(S.device&&S.device.kind==="file"){ S.device.ended=false; S.device.pos_s=0; }
  if(S.st){ S.st.src_ended=false; S.st.src_pos=0; }                 /* 다음 status 전까지도 처음 자리 */
  liveReset(); S.sel=0; S.paused=false; S.phase="armed"; S.purpose="inspect"; S.lastToggle=Date.now();
  setTimeout(()=>{ if(S.auto&&Date.now()>=S.auto.until){ S.auto=null; S.lastToggle=0; if(S.paused||!keepMon()) stopMonitor(); } },4100);
  return true;
}
const autoPending=()=>!!S.auto&&Date.now()<S.auto.until;
function autoMatches(d){ const a=S.auto, s=devSrc(d); return !!(a&&s&&String(s.kind)===a.kind&&String(s.id)===a.id); }
/* 메뉴의 '처음으로' — 파일을 처음으로 되감고 대기한다. 흐름과 소리는 가운데 버튼을 누를 때 같이 시작한다
   (여기서 소리를 켜면 replay 의 메아리(paused · device standby)가 0.1 s 뒤에 끄고 서버는 대기에 남는다 — 실측). */
ACT.replay=()=>{ $("srcMenu").hidden=true; stopMonitor(); send({cmd:"replay"}); };
/* 끝난 파일에서 재생 · 셋업 녹음을 누르면 처음부터 다시 흘린다. 안 그러면 들어오는 소리가 없어 대기가
   끝나지 않는다(연달아 녹음할 때 실측). 서버는 명령을 순서대로 처리하므로 replay 를 먼저 보내면 된다.
   남은 소리가 녹음 하나(REC_MIN_S + 0.5 s)보다 짧아도 끝난 것으로 본다 — 수동 시작한 검사는 파일 끝 직전에
   결과가 나와(13.0 s 중 12.2 s) 다음 재생이 남은 0.8 s 만 흘리고 다시 대기로 갔다(r86 F3 인접, K9).
   처음 자리(0)는 끝이 아니다(녹음 하나보다 짧은 파일이 매번 되감기지 않게). */
function fileEnded(){
  const d=S.device; if(!(d&&d.kind==="file")) return false;
  if(d.ended||(S.st&&S.st.src_ended)) return true;
  const st=S.st||{}, dur=fin(d.dur_s)?+d.dur_s:(fin(st.src_dur)?+st.src_dur:null);
  const pos=fin(st.src_pos)?+st.src_pos:(fin(d.pos_s)?+d.pos_s:null);
  const minS=S.hello&&S.hello.rec&&fin(S.hello.rec.min_s)?+S.hello.rec.min_s:6;
  return dur!=null&&pos!=null&&pos>0&&dur-pos<minS+0.5;
}
/* replay 는 서버에서 '같은 파일을 다시 고른 것' 이라 paused · device(standby) 를 먼저 돌려보낸다. 그 메아리가 이 클릭이
   켠 소리를 끄지 않게 잠깐(2.5 s) 지킨다 — resume 이 오면 풀리고, 끝내 재개되지 않으면(셋업이 바쁨 등) 2.6 s 뒤에 끈다.
   play() 는 클릭 안에서 불러야 하므로(맥 Safari) 소리를 나중에 다시 켜는 방식은 쓰지 않는다(F13). */
let MON_KEEP=0, MON_KEEP_URL=null;
const keepMon=()=>Date.now()<MON_KEEP;
const monUrlOf=d=>{ const s=devSrc(d); return s?(s.url||srcUrl(s)):null; };
function rewindIfEnded(withSound){
  if(!fileEnded()) return false;
  const src=devSrc(S.device)||S.curSrc;
  if(!send({cmd:"replay"})) return false;
  S.device.ended=false; S.device.pos_s=0; if(S.st){ S.st.src_ended=false; S.st.src_pos=0; }   /* 다음 status 전까지도 처음 자리 */
  if(withSound&&src){
    startMonitor(src); MON_KEEP=Date.now()+2500; MON_KEEP_URL=src.url||srcUrl(src);
    setTimeout(()=>{ if(S.paused&&!keepMon()) stopMonitor(); },2600);
  }
  return true;
}
ACT.preset=el=>{
  $("srcMenu").hidden=true;
  const n=el.dataset.v, sp=S.setup;
  const has=sp&&((sp.normals||[]).length||(sp.faults||[]).length||(sp.noise&&sp.noise.done));
  if(has&&!confirm(n==="clear"?L("cfClear"):L("cfPreset"))) return;
  if(send({cmd:"preset",name:n})){ setWait("preset"); renderAll(); }    /* 서버가 예시를 읽고 기준을 계산하는 1–몇 초 동안 보이게 */
};
ACT.sessReset=()=>{ $("srcMenu").hidden=true; if(confirm(L("cfSession"))) send({cmd:"session",action:"reset"}); };
ACT.lang=()=>{ $("srcMenu").hidden=true; LANG=LANG==="ko"?"en":"ko"; try{localStorage.setItem("lang",LANG);}catch(_){} applyLang(); };

/* ── 서버 → 페이지: 공통 핸들러 ───────────────────────────────── */
H.hello=function(m){
  /* 서버 코드가 바뀐 뒤 재연결됐다면 이 탭은 옛 화면이다 — 스스로 새로고침한다 (click) */
  if(m.build){ if(S.build&&m.build!==S.build){ location.reload(); return; } S.build=m.build; }
  /* 같은 빌드의 서버가 다시 떴을 수도 있다 — 같은 id 가 다른 녹음이면 옛 표시 묶음 · 옛 소리가 나왔다(r86 F8).
     다른 녹음의 표시 묶음과 늦게 오는 그 응답은 버리고, 결과 청취 소리는 다음 재생 때 새로 받는다. */
  dropRecCache(); staleResultAudio();
  const prevRes=S.result&&S.result.rec?S.result.rec.id+"@"+S.result.applied_rev:null;
  S.hello=m;
  S.rev=m.rev|0;                 /* 서버가 다시 떴으면 rev 가 작아진다 — 비교하지 않고 받는다 (click P1) */
  S.lastToggle=0; S.auto=null; S.wait=null;
  S.device=m.device||null; S.inputs=m.inputs||[];
  S.sources=Object.assign({examples:[],library:[]},m.sources||{});
  if(m.dial) S.dial=Object.assign({},S.dial,m.dial);
  S.paused=!!m.paused; S.phase=m.phase||"standby"; S.purpose=m.purpose||"inspect";
  const sp=m.setup?(m.setup.snapshot||m.setup):null;
  if(sp) acceptSetup(sp,true);
  S.busy=(sp&&sp.busy)||null;
  if(m.session){ S.session=m.session; S.sessionRev=m.session.session_rev; if(m.session.counts) S.counts=m.session.counts; }
  S.result=m.last_result||null; S.variants=m.last_variants||null;
  const nowRes=S.result&&S.result.rec?S.result.rec.id+"@"+S.result.applied_rev:null;
  if(nowRes!==prevRes) stopResultAudio();          /* 보던 결과가 내려갔거나 바뀌었으면 그 결과의 소리도 멈춘다 */
  resetResultView();
  /* 다시 이었으면 그사이 흐름은 받지 못했다 — 옛 흐름 버퍼에 새 프레임을 이으면 녹음 시작 표시가 어긋난다(F19) */
  liveReset();
  renderAll(); markStatic();
};
H.paused=function(m){
  if(!acceptRev(m)) return;
  /* 방금 고른(되감은) 파일을 서버가 준비하며 잠깐 멈춘 것이면 화면을 '정지' 로 되돌리지 않는다 — 곧 device 가 오고 바로 다시 흐른다(A1) */
  if(autoPending()) return;
  S.paused=true; if(!keepMon()) stopMonitor(); renderAll(); markStatic();
};
H.resume=function(m){
  if(!acceptRev(m)) return;
  MON_KEEP=0;                                                              /* replay 메아리 지킴 끝 — 이제 정상 규칙 */
  if(S.paused&&Date.now()-S.lastToggle>2000){ liveReset(); S.sel=0; }      /* 다른 곳(다른 탭)에서 재개한 경우 */
  S.paused=false; if(!isLivePhase()) S.phase="armed"; renderAll(); markStatic();
};
const devKey=d=>!d?"":d.kind==="file"?(()=>{ const s=devSrc(d); return "file:"+(s?s.kind+":"+s.id:""); })():d.kind+":"+(d.index!=null?d.index:"");
H.device=function(m){
  liveReset();
  stopResultAudio();                                 /* 입력을 바꾸면 이전 결과의 A/B · 섞은 소리도 멈춘다(r86 F18) */
  const prevKey=devKey(S.device);
  S.device=m.device||S.device; if(m.inputs) S.inputs=m.inputs;
  /* 지난 status 의 재생 위치는 이전 입력의 것이다 — 다음 status 전까지 새 입력의 위치로(끝난 파일 판정 fileEnded) */
  if(S.st&&S.device&&S.device.kind==="file"){ S.st.src_pos=fin(S.device.pos_s)?+S.device.pos_s:0; S.st.src_ended=!!S.device.ended;
    if(fin(S.device.dur_s)) S.st.src_dur=+S.device.dur_s; }
  /* 지킴은 '방금 다시 흘린 같은 파일' 의 메아리에만 — 그사이 다른 입력으로 바뀌었으면(다른 탭) 바로 끈다 */
  if(keepMon()&&monUrlOf(S.device)!==MON_KEEP_URL) MON_KEEP=0;
  if(!keepMon()) stopMonitor();
  if(!S.device||S.device.kind!=="file") S.curSrc=null; else S.curSrc=devSrc(S.device)||S.curSrc;
  /* 고르자마자 시작(A1): 기다리던 그 파일로 서버가 준비됐다 — 이제 흘리라고(resume) 또는 파일 처음부터 녹음하라고(start) 보낸다.
     다른 입력의 소식이면(다른 탭이 바꿨다) 그만둔다. */
  const a=autoPending()&&m.device&&autoMatches(S.device)?S.auto:null;
  if(S.auto&&m.device) S.auto=null;
  if(a){
    S.lastToggle=Date.now(); S.paused=false; S.phase="armed";
    if(!send({cmd:a.mode==="start"?"start":"resume"})){ MON_KEEP=0; stopMonitor(); S.paused=true; S.phase="standby"; }
  }else if(m.standby){ S.paused=true; S.phase="standby"; }
  /* 입력을 못 바꿨으면 서버는 오류 바로 뒤에 지금 입력을 다시 알린다 — '입력 전환' 토스트로 그 이유를 덮지 않는다.
     같은 파일을 되감은 것(가운데 버튼의 다시 재생)은 입력이 바뀐 것이 아니다 — 알리지 않는다. */
  const failed=S.swFailAt&&Date.now()-S.swFailAt<2000; S.swFailAt=0;
  if(m.device&&!failed&&devKey(S.device)!==prevKey) toast(L("inputSw")(S.device.kind==="file"?(srcLabel(S.curSrc)||S.device.label||L("fileSrc")):(S.device.label||S.device.name||"")));
  renderAll();
};
H.error=function(m){
  console.warn("[server]", m.code, m.msg);
  if(m.code==="input_switch_failed") S.swFailAt=Date.now();
  /* 고른 파일로 바꾸지 못했다 — 켜 둔 소리를 끄고 '듣는 중' 으로 바꿔 둔 화면을 되돌린다(서버는 정지 · 대기다) */
  if(S.auto&&(m.code==="input_switch_failed"||m.code==="unknown_source"||m.code==="replay_unsupported")){
    S.auto=null; MON_KEEP=0; stopMonitor(); S.paused=true; if(isLivePhase()) S.phase="standby"; S.lastToggle=0; renderAll(); markStatic(); }
  /* 셋업 요청이 거절됐으면(바쁨 등) 기다리는 표시를 내린다 — 서버의 setup 답이 곧 오지만 그 전에도 */
  if(S.wait&&(m.code==="busy"||/_failed$/.test(m.code||"")||m.code==="unknown_preset"||m.code==="not_found"||m.code==="bad_import")){ S.wait=null; renderAll(); }
  toast(errText(m.code));
};
function errText(code){ const k="err_"+code; const v=L(k); return v===k?L("errGeneric")(code||"?"):v; }

/* ── 전부 다시 칠하기 (메시지가 올 때 · 화면이 바뀔 때. stream 10Hz 에서는 부르지 않는다) ── */
function renderAll(){
  paintHeader();
  try{ renderDemo(); }catch(e){ console.error("[page] demo render failed",e); }
  try{ renderSetup(); }catch(e){ console.error("[page] setup render failed",e); }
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
  loadExManifest();
  addEventListener("resize",()=>{ if(typeof fitTools==="function") fitTools(); for(const k in CV){ fit(CV[k]); CV[k].draw&&CV[k].draw(); } });
  requestAnimationFrame(frame);
  if(S.fixture){
    /* 개발용: ?fixture=s2 — 서버 없이 tests/web_fixtures/ 의 메시지를 재생한다. 평소에는 아무 일도 하지 않는다. */
    const s=document.createElement("script");
    s.src="../tests/web_fixtures/fixture.js";
    s.onload=()=>{ try{ FX.start(S.fixture); }catch(e){ console.error("[fixture] start failed",e); } };
    s.onerror=()=>{ toast(L("fxMissing")); S.fixture=null; connect(); };   /* 로더가 없으면(실제 서버) 평소처럼 잇는다 */
    document.body.appendChild(s);
  }else connect();
}

"use strict";
/* audio — 페이지에서 나는 소리.
   재생은 <audio> 로 하고 play() 는 클릭 핸들러 안에서 바로 부른다. click 데모가 맥에서 겪은 실패 셋:
   ① Promise 콜백 안에서 시작하면 사용자 제스처가 사라진다 ② 제스처 없이 만든 AudioContext 는 멈춘 채 시작한다
   ③ 재생을 그림용 decode 결과에 묶으면 decode 실패 때 소리도 안 난다. 그래서 재생과 그림은 서로 독립이다.
   A/B 듣기는 서버가 A 2초 → B 2초 × 2 를 파일 하나로 만들어 준다 — 두 번째 play() 에 기대지 않는다. */
const AEL=new Audio(); AEL.preload="auto";
let AEL_BTN=null, AEL_URL=null, AEL_STALE=false;
function paintPlaying(on){ if(AEL_BTN) AEL_BTN.classList.toggle("playing",!!on); NP_DIRTY=true; }

/* ── '지금 들리는 것' 표시 (번갈아 듣기 · 통째로 듣기) ─────────────────────
   A/B · 닮은 쌍 · 다른 쌍은 파일 하나가 A → B → A → B 로 이어진다(서버 AB_PART_S 초씩 AB_REPEAT 번 — hello.ab, 없으면 2초 × 2).
   소리가 저절로 바뀌므로 어느 쪽이 나는지 재생 위치로 알아내 보여 준다: ① 누른 단추 안의 두 이름(.np) ② 스펙트로그램 위의
   '지금 들리는 소리' 표(A/B) ③ 지도의 두 점(쌍 듣기). 녹음을 통째로 들을 때는 파형 · 스펙트로그램에 지금 자리를 선으로 긋는다.
   렌더 루프(frame → npTick)가 매 프레임 재생 위치를 읽고, 바뀔 때만 화면을 고친다. */
let NP=null;                 /* {url, kind:"pair"|"ab"|"whole", labs:[a,b], ids:[a,b], note, rec} — playUrl 이 재생을 시작하며 둔다 */
let NP_K=-2, NP_DIRTY=false;
function abPlan(){
  const a=S.hello&&S.hello.ab;
  return {part:a&&fin(a.part_s)&&+a.part_s>0?+a.part_s:2, rep:a&&fin(a.repeat)&&+a.repeat>=1?Math.round(+a.repeat):2};
}
/* 지금 나는 쪽: -1 = 없음 · 0 = 첫째 소리 · 1 = 둘째 소리(통째로 듣기는 늘 0) */
function npNow(){
  if(!NP||AEL_URL!==NP.url||AEL.paused||AEL.ended) return -1;
  if(NP.kind==="whole") return 0;
  const p=abPlan(), i=Math.floor(Math.max(0,AEL.currentTime)/p.part);
  return i>=2*p.rep?-1:i%2;
}
function npTick(){
  const k=npNow();
  if(k!==NP_K||NP_DIRTY){ NP_K=k; NP_DIRTY=false; npApply(k); }
  if(k>=0&&NP&&NP.kind==="whole") npHead(true);
}
function npApply(k){
  /* ① 단추 안의 두 이름 — 지금 소리를 내는 단추의 것만 */
  document.querySelectorAll(".np[data-k]").forEach(e=>{
    const own=e.closest(".listen,.pbtn"), on=k>=0&&+e.dataset.k===k&&(!own||own===AEL_BTN);
    if(e.classList.contains("on")!==on) e.classList.toggle("on",on);
  });
  /* ② 스펙트로그램 위의 표: 지금 들리는 소리 [이 모터] [닮은 정상] */
  const bd=$("npBadge");
  if(bd){
    const show=k>=0&&!!NP&&NP.kind==="ab"&&Array.isArray(NP.labs)&&S.view==="demo"&&!liveView();
    if(show){
      setHtml(bd,`<span>${esc(L("npNow"))}</span>`+NP.labs.map((t,i)=>`<span class="np" data-k="${i}">${esc(t)}</span>`).join("")+
                 (NP.note?`<span>${esc(NP.note)}</span>`:""));
      bd.querySelectorAll(".np").forEach(e=>e.classList.toggle("on",+e.dataset.k===k));
    }
    if(bd.hidden===show) bd.hidden=!show;
  }
  /* ③ 지도의 두 점 */
  if(typeof paintMapNow==="function") paintMapNow(k);
  if(!(k>=0&&NP&&NP.kind==="whole")) npHead(false);
}
/* 통째로 듣기의 지금 자리 — 화면의 결과가 그 녹음일 때만. 파형과 스펙트로그램은 같은 시간축이라 같은 x 다. */
function npHead(on){
  const wh=$("wHead"), sh=$("sHead"); if(!wh||!sh) return;
  const r=S.result, d=on&&r&&r.rec&&NP&&NP.rec===r.rec.id&&S.view==="demo"&&!liveView()?curDisp():null;
  const total=d?(fin(AEL.duration)&&AEL.duration>0?AEL.duration:Math.max(1,d.cols|0)*(d.hop_s||0.01)):0;
  const ok=total>0, x=ok?(Math.max(0,Math.min(1,AEL.currentTime/total))*100).toFixed(2)+"%":"0";
  for(const [el,show] of [[wh,ok],[sh,ok&&S.tab==="a"]]){
    if(el.hidden===show) el.hidden=!show;
    if(show&&el.style.left!==x) el.style.left=x;
  }
}
AEL.addEventListener("playing",()=>paintPlaying(true));
AEL.addEventListener("ended",()=>paintPlaying(false));
AEL.addEventListener("pause",()=>paintPlaying(!AEL.paused));      /* 다른 소리로 바꾸면 앞 소리의 pause 알림이 새 소리를 켠 뒤에 온다 */
AEL.addEventListener("error",()=>{ paintPlaying(false); if(AEL_URL) toast(L("playFail")); });
const isPlaying=url=>!!url&&AEL_URL===url&&!AEL.paused&&!AEL.ended;
/* play() 가 실제로 시작되기 전에 다른 소리를 고르거나 멈추면 그 play() 는 AbortError 로 끝난다 — 실패가 아니다. 파일을 잇달아 고르면 앞 것의
   AbortError 가 방금 켠 소리를 '브라우저가 막았다' 고 알리고 그 소리를 서버에 맞추는 일도 멈췄다. 그 밖의 거절만 알린다. */
const playAborted=err=>!!err&&err.name==="AbortError";
const playErr=err=>L(err&&err.name==="NotAllowedError"?"blocked":"playFail");
/* 결과 청취(A/B · 섞은 소리 · 녹음 듣기)를 멈춘다 — 입력을 바꾸거나 새 녹음이 시작되거나 결과가 내려갈 때.
   이전 모터의 소리가 계속 나면 마이크 녹음에 섞이고, 멈출 버튼도 화면에서 사라진다. */
function stopResultAudio(){ try{ if(!AEL.paused) AEL.pause(); }catch(_){} paintPlaying(false); }
/* 다시 이었으면(hello) 서버가 다시 떴을 수 있고, 그러면 같은 주소(/rec/R0003/ab.wav · /src/library/L01.wav …)가 다른 소리다 —
   결과 청취와 파일 소리 둘 다 다음 재생 때 새로 받는다 */
function staleAudio(){ AEL_STALE=true; MON_URL=null; }
/* 다시 그린 버튼에 재생 상태를 옮긴다(innerHTML 로 새로 만든 버튼이면 옛 버튼은 문서에서 빠졌다) */
function bindPlayBtn(btn,url){ if(btn&&url&&AEL_URL===url){ AEL_BTN=btn; btn.classList.toggle("playing",isPlaying(url)); NP_DIRTY=true; } }
/* np = 이 소리가 무엇인지(번갈아 듣기의 두 이름 등, 위 NP) — 주면 재생하는 동안 '지금 들리는 것' 을 표시한다.
   at = 몇 초부터(10초 점수 띠의 점을 누를 때: 그 10초의 시작). 서버가 /rec/<id>.wav 를 범위 요청으로 주므로 그 자리로 옮길 수 있다.
   아직 메타데이터 전이면 currentTime 은 '시작 위치' 로 맡겨지고, 그래도 옮겨지지 않았으면 메타데이터가 온 뒤 한 번 더 옮긴다. */
let AEL_AT=0;
function seekAel(t){ try{ if(Math.abs(AEL.currentTime-t)>0.05) AEL.currentTime=t; }catch(_){} }
AEL.addEventListener("loadedmetadata",()=>{ if(AEL_AT>0) seekAel(AEL_AT); });
function playUrl(url,btn,np,at){
  if(!url){ toast(L("noSound")); return; }
  if(!online()){ toast(L(S.conn?"connecting":"notConn")); return; }      /* 끊긴 동안 · hello 전에는 틀지 않는다 — 다른 창이 녹음 중인지 알 수 없다(core.js lostConn · online) */
  const from=Math.max(0,+at||0), jump=at!=null;
  tap(btn);
  if(!jump&&isPlaying(url)&&AEL_BTN===btn){ AEL.pause(); return; }        /* 같은 버튼을 다시 누르면 멈춘다 */
  try{
    if(AEL_BTN&&AEL_BTN!==btn) AEL_BTN.classList.remove("playing");
    AEL_BTN=btn;
    NP=np?Object.assign({},np,{url}):null; NP_DIRTY=true;
    AEL.pause();
    AEL_AT=from;
    if(AEL_URL!==url||AEL_STALE){ AEL.src=url; AEL_URL=url; AEL_STALE=false; }
    try{ AEL.currentTime=from; }catch(_){}
    const pr=AEL.play();                                          /* 제스처 안에서 바로 — 기다리지 않는다 */
    paintPlaying(true);
    if(pr&&pr.catch) pr.catch(err=>{ if(playAborted(err)) return; paintPlaying(false); console.warn("[audio] play rejected",err&&err.name); toast(playErr(err)); });
  }catch(e){ paintPlaying(false); toast(L("playFail")); }
}

/* 예시 파일 · 외부 녹음의 소리 — 서버는 파일을 실제 경로로 흘려 판정만 하고, 소리는 이 페이지가 같은 파일로 낸다(click 의 DEX).
   서버 읽기 위치(status.src_pos)에 맞추되, 평소에는 손대지 않는다: 매번 자리를 맞추면 그게 곧 끊김이었다(click).
   화면은 받은 프레임보다 약 0.3 s 뒤를 그리므로 소리도 그만큼 뒤를 튼다 — 들리는 소리와 화면 오른쪽 끝이 맞는다. */
const MON=new Audio(); MON.preload="auto";
const MON_LAG_S=0.3, MON_FIX_S=1.5;
let MON_URL=null, MON_ON=false, MON_GEN=0;
const srcUrl=src=>`/src/${encodeURIComponent(src.kind)}/${encodeURIComponent(src.id)}.wav`;
/* 소리 위치 옮기기 — 옮길 수 있을 때만. 서버가 범위 요청(Range)을 받지 않으면 브라우저는 seekable 을 [0,0] 으로 두고,
   그때 currentTime 을 바꾸면 처음(0)으로 돌아가 버린다(Chrome 실측). 그러면 syncMonitor 가 0.1 s 마다 다시 옮기려다 소리가
   처음에 묶인다. 옮길 수 없으면 지금 자리에서 그대로 잇는다.
   아직 메타데이터 전(readyState 0)이면 시작 위치로 맡겨 둔다(옮길 수 있는 서버면 그 자리에서 시작한다). */
function seekMon(t){
  try{
    if(MON.readyState>=1){ const s=MON.seekable; let ok=false;
      for(let i=0;i<s.length;i++) if(t>=s.start(i)-0.05&&t<=s.end(i)+0.05){ ok=true; break; }
      if(!ok) return false; }
    MON.currentTime=t; return true;
  }catch(_){ return false; }
}
function startMonitor(src){                 /* 파일을 고르거나 다시 듣는 클릭(제스처) 안에서 불린다 — 늘 처음부터 */
  if(!src||S.fixture) return;
  const url=src.url||srcUrl(src);
  try{
    if(MON_URL!==url){ MON.src=url; MON_URL=url; }
    try{ MON.currentTime=0; }catch(_){}
    const g=++MON_GEN, pr=MON.play(); MON_ON=true;
    if(pr&&pr.catch) pr.catch(err=>{ if(g!==MON_GEN||!MON_ON||playAborted(err)) return; MON_ON=false; toast(playErr(err)); });
  }catch(_){ MON_ON=false; }
}
function stopMonitor(){ MON_ON=false; try{ MON.pause(); }catch(_){} }
function syncMonitor(st){
  if(!MON_ON||!MON_URL||!st||st.src_pos==null) return;
  if(MON.paused) return;
  const tg=Math.max(0,+st.src_pos-MON_LAG_S);
  try{ if(Math.abs(MON.currentTime-tg)>MON_FIX_S) seekMon(tg); }catch(_){}
}

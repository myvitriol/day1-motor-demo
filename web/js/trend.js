"use strict";
/* trend — 판정 점수의 눈금 하나(이 띠와 소리의 지도가 같이 쓴다)와 '10초마다의 점수' 띠.
   점 하나 = 10초 단위 하나. 그 10초가 찬 순간의 자리에 찍으므로 듣는 동안 2.5초마다 하나씩 오른쪽으로 쌓인다.
   큰 점 = 서로 겹치지 않는 단위가 하나 늘어난 자리, 빈 회색 점 = 판정에 쓰지 않은 단위(소리 잘림 · 속도가 변함 …),
   굵은 선과 별 = 거기까지 모은 점수(판정은 이 값 하나로 한다). 기준이 없거나 모자라면 점수 없이 개수만 쌓인다.
   안 · 밖 · 셈에 넣었나 · 겹치지 않는 개수 · 거기까지의 점수는 모두 엔진이 단위마다 적어 준 것이다(ring_in · take) — 여기서 다시 세지 않는다. */

/* 점수 r → 0…1. 바깥 선(느슨)까지는 그대로 비례해서 knee 까지, 그 밖은 log 로 눌러 R_FAR 배까지 담는다 —
   멀쩡한 녹음끼리의 작은 차이가 보이면서, 40배 벗어난 소리도 같은 그림에 들어간다. 지도의 반지름도 이 함수다. */
const R_FAR=40, R_TEN=10;
function rUnit(r,knee){
  const R=marginMax(), v=Math.max(0,+r);
  return v<=R?v/R*knee:knee+(1-knee)*Math.min(1,Math.log(v/R)/Math.log(R_FAR/R));
}
/* 모은 점수의 흐름: 단위가 하나 늘 때마다 엔진이 낸 그때까지의 점수(take.r). 그때 판정을 보류했으면(take.hold) 선을 거기서 끊는다 — 앞뒤를
   이으면 보류였던 때에 안쪽 점수가 있었던 것처럼 보인다. end = 지금(마지막 단위까지)의 점, 지금이 보류면 null */
function runOf(rows,xs){
  const segs=[]; let cur=null;
  rows.forEach((w,k)=>{ const q=w.take, r=q&&!q.hold&&fin(q.r)?+q.r:null;
    if(k&&+w.idx!==+rows[k-1].idx+1) cur=null;      /* 빠진 단위(idx 가 건너뜀)를 가로질러 잇지 않는다 — 그때의 점수를 모른다 */
    if(r==null) cur=null; else{ if(!cur) segs.push(cur=[]); cur.push({x:xs[k],r}); } });
  return {segs,end:cur?cur[cur.length-1]:null};
}
/* 지금 이 화면의 단위들에 판정이 있나 — 셋업 녹음을 듣는 동안에는 기준이 있어도 판정하지 않는다 */
const judged=st=>isRefState(st)&&!(liveView()&&S.purpose!=="inspect");
/* 10초 단위 하나가 쓰였나: 녹음 체크를 통과했나. 판정이 있을 때는 점수에 들어갔는지까지 본다(엔진: 셈에 넣지 않은 단위는 ring_in 이 세 자리
   모두 null) — 판정이 없는 상태에서는 모든 단위가 그러므로 '뺐다' 는 뜻이 아니다. 5축 · 차이 지도도 이 함수를 쓴다. */
const noVote=w=>[-1,0,1].every(p=>!w.ring_in||w.ring_in[String(p)]==null);
const winUsed=(w,st)=>!(w.check&&w.check.ok===false)&&!(judged(st)&&noVote(w));
/* 뺀 까닭. 체크는 통과했는데 셈에 들지 않았으면 견줄 기준 단위가 없었던 것이다(엔진 no_ref) */
const winFlags=(w,ok)=>{ const f=w.check&&w.check.flags||[]; return ok||f.length?f:[w.check&&w.check.ok===false?"error":"no_ref"]; };
/* 띠에 그릴 것: 단위들 · 가로 길이(초) · 지금 자리 · 모은 점수의 흐름 · 서로 겹치지 않는 단위의 수 */
function trendData(st){
  const lv=liveView(), a=ANA(), r=S.result, tk=takeNow(), done=!lv&&r&&r.rec&&!r.pending;
  const rows=lv?S.wins:done?r.windows||[]:[], nbOf=w=>w&&w.take?w.take.n_block_valid|0:0;
  const list=rows.map((w,k)=>{ const s=lv?w.scores||{}:w, ok=winUsed(w,st);
    return {idx:+w.idx,t:+w.t_s,x:+w.t_s+a.win_s,r:fin(s.r)?+s.r:null,ok,flags:winFlags(w,ok),emb:s.emb,band:s.band,re:s.r_emb,rb:s.r_band,ring_in:w.ring_in,
            block:nbOf(w)>nbOf(rows[k-1])}; });
  let dur=a.win_s*3, now=null;
  if(lv){ dur=tk&&fin(tk.target_s)?+tk.target_s:targetOf(S.purpose); now=tk&&fin(tk.t_s)?+tk.t_s:0; }
  else if(done&&fin(r.rec.dur_s)) dur=+r.rec.dur_s;
  for(const w of list) dur=Math.max(dur,w.x);
  const run=judged(st)?runOf(rows,list.map(w=>w.x)):{segs:[],end:null};
  /* 결과의 별 = 녹음 전체의 최종 판정(엔진 verdict). 단위마다 그때 말한 점수(흐름)는 지나온 것이라 그대로 두고, 끝의 별만 최종 판정을 따른다 —
     10초에 멈춰 쓸 수 있는 단위가 모자라면 최종은 보류(few)다: 첫 단위의 잠정 점수를 마지막 별로 남기지 않는다 */
  if(done&&judged(st)){ const v=r.verdict, last=list[list.length-1];
    run.end=v&&(v.kind==="in"||v.kind==="out")&&fin(v.r)&&last?{x:last.x,r:+v.r}:null; }
  return {list,dur:Math.max(dur,a.win_s),now,lv,run,nb:nbOf(rows[rows.length-1])};
}
/* 이 단위가 지금 선 안인가 — 엔진이 반올림 전 값으로 정한 것(ring_in). true · false · null(셈에 넣지 않았다) */
const winIn=w=>w.ok?varIn(w,S.dial.pos):null;

/* 점수의 1.0 이 되는 것은 보통 기준에서 가장 벗어난 단위 하나다(한 대 기준이면 그 모터의 어느 10초, 여러 대 기준이면 모터 하나 —
   엔진 verdict.far_ref 가 그 이름). 기준이 아주 고르면 어느 단위도 거기까지 가지 않아 미리 정한 가장 작은 폭(엔진 THR_FLOOR = 1.0)이 그
   자리에 선다. 그때 '기준에서 가장 벗어난 것의 N배' 는 틀린 말이므로 문장을 따로 둔다 — 이름이 _fix 로 끝나는 것들이고 LF 가 고른다.
   결과는 그 결과가 적어 온 것(far_ref 가 빔)으로, 듣는 동안 · 결과가 없을 때는 기준선(thr)으로 가른다. */
function fixedWidth(){
  const lv=liveView(), r=S.result, v=!lv&&r&&r.verdict&&fin(r.verdict.r)?r.verdict:null; if(v&&v.far_ref!==undefined) return v.far_ref===null;
  const w=lv?S.wins[S.wins.length-1]:null, s=w&&w.scores, a=appl(), thr=v?v.thr:s&&fin(s.thr)?s.thr:a&&a.thr;
  return fin(thr)&&+thr<=1;
}
const LF=k=>L(fixedWidth()?k+"_fix":k);
function unitName(p){
  if(!p) return "";
  if(p.kind!=="block"||!fin(p.t_s)) return p.label||"";
  const many=(appliedLists().normals||[]).length>1, span=L("spanS")(ns(+p.t_s),ns(+p.t_s+ANA().win_s));
  return many&&p.take_id!=null?`${labelOf(p.take_id)} ${span}`:span;
}
function farUnit(){
  const r=S.result, mp=!liveView()&&r&&r.map&&r.map.mode==="polar"?r.map:(appl()||{}).map;
  const pts=((mp&&mp.points)||[]).filter(p=>p.role==="normal"&&fin(p.r)); if(!pts.length) return null;
  const p=pts.reduce((x,y)=>+y.r>+x.r?y:x); return {r:+p.r,name:unitName(p),id:p.id};
}
/* 점수 글자. inn = 지금 선 안인가(엔진이 반올림 전 값으로 정한 것)를 주면, 반올림한 숫자만 보아서는 선과 같거나 반대쪽으로 읽힐 때 부호로
   밝힌다 — 1.2504 는 선 1.25 밖이므로 '1.25' 가 아니라 '>1.25' 다 */
function scoreTx(r,inn){
  if(!fin(r)) return "–";
  const t=+r>=R_TEN?nf(r,0):nf(r,+r<1.995?2:1), m=marginOf(S.dial.pos);
  return m!=null&&inn===false&&+t<=m?">"+nf(m,2):m!=null&&inn===true&&+t>m?"≤"+nf(m,2):t;
}

/* ── 그리기 ─────────────────────────────────────────────────── */
const TR={w:0,h:0,x0:0,x1:0,dur:30,ro:null,pend:false};      /* 그림 칸 전체 = 0…dur 초 — 결과의 파형과 같은 x 가 같은 초 */
const trX=t=>TR.x0+(TR.x1-TR.x0)*clamp(t/TR.dur,0,1);
/* 판정 줄에 들어가는 숫자들: 점수(큰 숫자) · 지금 선. 1.0 이 무엇인가(기준에서 가장 벗어난 것 또는 미리 정한 폭)는 올리면 뜬다.
   cur = 지금 점수(없으면 –), inn = 선 안인가 */
function scoreHtml(cur,inn){
  const far=farUnit(), m=marginOf(S.dial.pos);
  const tip=LF("scoreFar")(far&&!fixedWidth()?nf(far.r,far.r<0.995||far.r>=1.005?2:1):"1.0",far?far.name:"")+"\n"+LF("scoreFarTip");
  return `<span class="vscore" title="${esc(tip)}"><span class="k">${esc(L("score"))}</span><b>${esc(scoreTx(cur,inn))}</b>`+
    (m!=null?`<span class="ln">${esc(L("lineLab")(nf(m,2)))}</span>`:"")+`</span>`;
}
function renderTrend(st){
  const el=$("trend"); if(!el) return;
  /* 셋업 녹음을 듣는 동안에는 판정이 없다 — 점수 없이 개수만 */
  const D=trendData(st), ref=judged(st), v=curVariant(), m=marginOf(S.dial.pos), n=D.list.length;
  setText($("trT"),L(ref?"trT":"trTn"));
  setAttr($("trT"),"title",n||(D.lv&&!S.again)?L("cntWins")(n,D.nb)+(n?"\n"+L("cntTip"):""):"");
  /* 그림에 올리면 뜨는 글: 듣는 동안에는 조용히 해 달라는 안내, 결과에서는 선 밖 단위들의 때와 뺀 단위들의 까닭 */
  let cap;
  if(D.lv) cap=L("capTrendQuiet");
  else if(!n) cap=S.result&&S.result.pending?L("tagAgain"):S.result&&S.result.rec?L("capTrendNone"):L(ref?"capTrendWait":"capTrendWaitN");
  else{
    const bad=D.list.filter(w=>!w.ok), outs=ref?D.list.filter(w=>winIn(w)===false):[], k=ref?verdictNow():null, part=[];
    if(outs.length&&k==="in") part.push(L("cntOuts")(n,outs.length,outs.slice(0,3).map(w=>L("sec")(Math.floor(w.x))).join(" · ")+(outs.length>3?" …":"")));
    if(bad.length) part.push(L("cntSkip")(bad.length,flagNames(bad)));
    cap=part.join(" · ")||L(ref?"capTrendRef":"capTrend_"+st);
  }
  setAttr($("trPlot"),"title",cap+"\n"+L(ref?"capTrendTip":"capTrendTipN"));
  drawTrend(st,D,ref,v,m);
  paintTrendNow();
  watchTrend();
}
const flagNames=ws=>{ const c={}; for(const w of ws) for(const f of (w.flags||[]).slice(0,1)) c[f]=(c[f]||0)+1;
  return Object.keys(c).sort((a,b)=>c[b]-c[a]).map(f=>L("flag_"+f)).join(" · "); };
function trTip(w,ref,play){
  const a=ANA(), parts=[L("spanS")(ns(w.t),ns(w.t+a.win_s))];
  if(!w.ok) parts.push(L("tipSkip")(flagNames([w])));
  if(ref&&fin(w.r)) parts.push(L("score")+" "+scoreTx(w.r,winIn(w))+(w.ok?"":" "+L("tipNoVote")));
  const ev=evidenceTx({r_emb:w.re,r_band:w.rb}); if(ref&&ev) parts.push(ev);
  return parts.join(" · ")+(play?"\n"+L("tipPlay"):"");
}
function drawTrend(st,D,ref,v,m){
  const box=$("trPlot"), b=box.getBoundingClientRect(), W=Math.max(120,Math.round(b.width)||340), Hh=Math.max(40,Math.round(b.height)||62);
  TR.w=b.width; TR.h=b.height; TR.x1=W; TR.dur=D.dur;
  const bot=Hh-15, top=5, f=x=>(+x).toFixed(1), Y=r=>bot-rUnit(r,0.62)*(bot-top);
  let h=`<svg viewBox="0 0 ${W} ${Hh}" width="${W}" height="${Hh}" role="group" aria-label="${esc(ref?L("ariaTrend"):L("ariaTrendN"))}">`;
  h+=`<rect x="${TR.x0}" y="${top}" width="${f(TR.x1-TR.x0)}" height="${f(bot-top)}" rx="4" fill="#fbfafb"/>`;
  const xs=[], step=[10,20,30,60].find(s=>(TR.x1-TR.x0)*s/D.dur>=46)||120;
  for(let t=0;t<=D.dur+0.01;t+=step) xs.push(t);
  for(const t of xs){ const x=trX(t), last=t===xs[xs.length-1];
    h+=`<line x1="${f(x)}" y1="${bot}" x2="${f(x)}" y2="${bot+3}" stroke="#b9b6b8" stroke-width="1"/>`+
       `<text x="${f(t===0?x-2:Math.min(x,W-2))}" y="${Hh-2}" font-size="11" fill="#625f62" text-anchor="${t===0?"start":x>W-22?"end":"middle"}">${esc(last?L("sec")(t):t)}</text>`; }
  if(ref&&m!=null){
    /* 눈금 이름(10배 · 선)은 그림 왼쪽 칸(.trow 의 왼쪽 44px)에 — 그림 안에 두면 듣는 동안 지금 자리 선 · 점과 겹친다. 선의 값은 판정 상자에 */
    const ym=Y(m), yl=ym+4.5, yt=Math.min(Y(R_TEN)+3.5,yl-12);
    h+=`<rect x="${TR.x0}" y="${f(ym)}" width="${f(TR.x1-TR.x0)}" height="${f(bot-ym)}" fill="#00a884" fill-opacity=".08"/>`;
    for(const p of [-1,0,1]){ const q=marginOf(p); if(q==null||p===S.dial.pos) continue;
      h+=`<line x1="${TR.x0}" y1="${f(Y(q))}" x2="${f(TR.x1)}" y2="${f(Y(q))}" stroke="#d0cdcf" stroke-width="1" stroke-dasharray="3 4"/>`; }
    h+=`<line x1="${TR.x0}" y1="${f(Y(R_TEN))}" x2="${f(TR.x1)}" y2="${f(Y(R_TEN))}" stroke="#d9d6d8" stroke-width="1" stroke-dasharray="1 4"/>`+
       `<text x="${TR.x0-5}" y="${f(yt)}" font-size="11" fill="#757274" text-anchor="end">${esc(L("times")(R_TEN))}</text>`+
       `<line x1="${TR.x0}" y1="${f(ym)}" x2="${f(TR.x1)}" y2="${f(ym)}" stroke="#00a884" stroke-width="2"/>`+
       `<text x="${TR.x0-5}" y="${f(yl)}" font-size="13" font-weight="700" fill="#00695c" text-anchor="end">${esc(L("dialT"))}</text>`;      /* 10배 글자와 붙으면 10배를 위로 비킨다(yt) */
  }else h+=`<line x1="${TR.x0}" y1="${f((top+bot)/2)}" x2="${f(TR.x1)}" y2="${f((top+bot)/2)}" stroke="#d0cdcf" stroke-width="1"/>`;
  /* 모은 점수의 흐름 — 단위 점수들보다 굵게, 끝에 별(지도의 별과 같은 값). 보류였던 때에서 끊긴다. 혼자 남은 값은 작은 점으로 */
  if(!v) for(const s of D.run.segs) h+=s.length>1?`<polyline points="${s.map(p=>f(trX(p.x))+","+f(Y(p.r))).join(" ")}" fill="none" stroke="#1f1d1e" stroke-width="1.8" stroke-linejoin="round" stroke-opacity=".75"/>`
    :`<circle cx="${f(trX(s[0].x))}" cy="${f(Y(s[0].r))}" r="1.8" fill="#1f1d1e" fill-opacity=".75"/>`;
  const gap=(TR.x1-TR.x0)*ANA().hop_s/D.dur, big=Math.min(4.4,Math.max(2.6,gap*0.36)), small=Math.max(1.9,big*0.7), hitR=clamp(gap*0.55,4,10), play=!D.lv&&!!(S.result&&S.result.audio);
  let hits="";
  D.list.forEach((w,i)=>{
    const x=trX(w.x), y=ref?(fin(w.r)?Y(w.r):bot-3):(top+bot)/2, R=w.block?big:small, tip=esc(trTip(w,ref,play));
    const inn=ref?winIn(w):null, col=!ref?"#1f1d1e":inn===false?"#c2570c":inn===true?"#00a884":"#8a8789";
    h+=w.ok?`<circle cx="${f(x)}" cy="${f(y)}" r="${f(R)}" fill="${col}" stroke="#fff" stroke-width="1"${v?' fill-opacity=".35"':""}/>`
           :`<circle cx="${f(x)}" cy="${f(y)}" r="${f(R)}" fill="#fff" stroke="#9e9b9d" stroke-width="1.6"/>`;
    /* 누르는 자리(점보다 넓다). 결과에서만 소리가 나고, 왼쪽 · 오른쪽 화살표로 옮겨 다닌다(탭 정지는 하나) */
    hits+=`<circle class="hit" cx="${f(x)}" cy="${f(y)}" r="${f(hitR)}" fill="transparent" data-w="${i}"${play?` data-act="winPlay" data-t="${w.t}" role="button" tabindex="${i===0?0:-1}" aria-label="${tip}"`:""}><title>${tip}</title></circle>`;
  });
  if(D.run.end&&!v){ const p=D.run.end; h+=`<path d="${starPath(trX(p.x),Y(p.r),7.5,3.2)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.2" pointer-events="none"/>`; }
  /* 감도 시연: 섞은 소리의 점수 한 줄 — 원래 녹음의 점들은 옅게 남긴다 */
  if(v&&fin(v.r)){ const y=Y(v.r), col=varIn(v,S.dial.pos)===false?"#b24a05":"#00796b";
    h+=`<line x1="${f(trX(ANA().win_s))}" y1="${f(y)}" x2="${f(TR.x1)}" y2="${f(y)}" stroke="${col}" stroke-width="1.6" stroke-dasharray="5 4"/><path d="${diamond(trX(D.dur*0.66),y,6)}" fill="${col}" stroke="#fff" stroke-width="1.2"/>`; }
  setHtml($("trSvg"),h+hits+"</svg>");
}
/* 10 Hz 로 움직이는 것만: 지금 자리 선 · 지나온 만큼 채운 바탕 · 첫 단위가 찰 때까지의 초읽기 */
function paintTrendNow(){
  const nowEl=$("trNow"), fill=$("trFill"), cd=$("trCount"); if(!nowEl) return;
  const lv=liveView(), tk=takeNow(), t=lv&&tk&&fin(tk.t_s)?+tk.t_s:null;
  setHidden(nowEl,t==null); setHidden(fill,t==null);
  if(t!=null){ const x=trX(t).toFixed(1)+"px", w=Math.max(0,trX(t)-TR.x0).toFixed(1)+"px";
    if(nowEl.style.left!==x) nowEl.style.left=x; if(fill.style.width!==w) fill.style.width=w; }
  const s=lv&&S.phase==="listening"?firstIn():0, wait=lv&&!S.wins.length&&S.purpose!=="noise";
  setHidden(cd,!wait);
  if(wait&&S.again) setHtml(cd,`<b>${esc(L("tagAgain"))}</b>`);      /* 새 기준이 적용돼 지금까지의 단위들을 다시 재는 중(live.js dropWins) */
  else if(wait) setHtml(cd,s>0?`<b>${esc(L(isRefState(appliedState())&&S.purpose==="inspect"?"cdFirstV":"cdFirst")(s))}</b>`:`<b>${esc(L("cdNow"))}</b>`);
  setAttr(cd,"title",wait&&!S.again&&s>0?L("cdDrop")(nf(TK().min_s,0)):"");
}
function watchTrend(){
  if(TR.ro||typeof ResizeObserver==="undefined") return;
  const box=$("trPlot"); if(!box) return;
  TR.ro=new ResizeObserver(()=>{ if(TR.pend) return; TR.pend=true;
    requestAnimationFrame(()=>{ TR.pend=false; const b=box.getBoundingClientRect();
      if(b.width<40||(Math.abs(b.width-TR.w)<1&&Math.abs(b.height-TR.h)<1)) return;
      try{ renderTrend(demoState()); }catch(e){ console.error("[page] trend redraw failed",e); } }); });
  TR.ro.observe(box);
}
/* 점 누르기 — 그 10초가 시작하는 자리부터 녹음을 끝까지 듣는다(파형 · 스펙트로그램에 지금 자리가 흐른다) */
ACT.winPlay=el=>{ const wi=wholeInfo(); if(wi) playUrl(wi.url,$("bWhole"),wi.np,+el.dataset.t||0); };
document.addEventListener("keydown",e=>{
  const t=e.target; if(!t||!t.classList||!t.classList.contains("hit")) return;
  if(e.key==="Enter"||e.key===" "){ e.preventDefault(); const f=ACT[t.dataset.act]; if(f) f(t,e); return; }
  if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight") return;
  e.preventDefault();
  const all=[...document.querySelectorAll("#trSvg .hit")], i=all.indexOf(t), n=all[i+(e.key==="ArrowRight"?1:-1)];
  if(n){ t.setAttribute("tabindex","-1"); n.setAttribute("tabindex","0"); n.focus(); }
});
/* 점 위에 올리면(또는 키보드로 고르면) 그 10초가 파형 · 스펙트로그램의 어디인지 덮어 보인다 */
function spanOver(i){
  const r=S.result, D=i!=null&&!liveView()&&r&&r.rec&&S.view==="demo"?trendData(demoState()):null, w=D?D.list[i]:null, on=!!w&&fin(r.rec.dur_s)&&+r.rec.dur_s>0;
  for(const id of ["wSpan","sSpan"]){ const el=$(id); if(!el) continue;
    const show=on&&(id==="wSpan"||S.tab==="a"); setHidden(el,!show);
    if(show){ el.style.left=clamp(w.t/r.rec.dur_s*100,0,100).toFixed(2)+"%"; el.style.width=(clamp((w.t+ANA().win_s)/r.rec.dur_s,0,1)*100-clamp(w.t/r.rec.dur_s,0,1)*100).toFixed(2)+"%"; } }
}
for(const [ev,on] of [["mouseover",1],["focusin",1],["mouseout",0],["focusout",0]])
  document.addEventListener(ev,e=>{ const t=e.target; if(t&&t.classList&&t.classList.contains("hit")) spanOver(on?+t.dataset.w:null); });

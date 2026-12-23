"use strict";
/* 기록 화면 — 오늘 검사한 녹음(M01, M02 …)을 다시 보고 듣는다.
   왼쪽 = 목록(새것이 위): 이름 · 시각 · 판정 · 점수 · 듣기. 오른쪽 = 고른 녹음 하나: 판정 → 파형 · 스펙트로그램 → 소리 5축.
   서버는 녹음마다 소리(/rec/{id}.wav)와 표시 묶음(/rec/{id}: 스펙트로그램 · 5축 · 지금 기준의 판정)을 내준다 — 이 화면은 읽기만 한다.
   · 목록: 장부(session.recs)는 hello 에만 실려 온다. 그 뒤로는 결과(result)가 올 때마다 화면이 한 줄씩 잇는다.
   · 판정: 지금 적용된 기준으로 잰 것만 적는다(서버의 장부와 같은 규칙). 기준을 바꾸면 줄의 판정이 비고, 줄을 열면 지금 기준으로 다시 잰다.
   · 보관: 녹음은 서버 메모리에만 있다. 오래된 검사 녹음은 상한을 넘으면 비워지고(그 줄은 열 때 사라진다), 서버를 끄면 모두 사라진다. */
const LOG={rows:[], sel:null, det:null, req:0, built:false, cw:null, cs:null, raf:0, follow:false};
const logCount=()=>LOG.rows.length;
const logRow=id=>LOG.rows.find(x=>x.id===id)||null;
const logUrl=id=>`/rec/${encodeURIComponent(id)}.wav`;

/* ── 목록 지키기 ────────────────────────────────────────────── */
function logHello(m){
  const ss=m&&m.session, pos=m&&m.dial&&m.dial.pos!=null?+m.dial.pos:S.dial.pos;
  const now=ss&&fin(ss.now_s)?+ss.now_s:null, t=Date.now();      /* 장부의 시계로 본 지금 — t_s 를 벽시계 시각으로 옮긴다 */
  /* 장부의 한 줄(판정 = 서버가 그때의 선 자리 pos 로 읽은 것). 다른 자리의 안/밖은 점수로 견준다 — 줄을 열면 정확한 값이 온다 */
  LOG.rows=(ss&&Array.isArray(ss.recs)?ss.recs:[]).filter(x=>x&&x.role==="test"&&x.id!=null).map(x=>({
    id:x.id, label:x.label||x.id, dur_s:x.dur_s, check:x.check||null, t_s:fin(x.t_s)?+x.t_s:null,
    at:now!=null&&fin(x.t_s)?t-Math.max(0,now-x.t_s)*1000:null,
    applied_rev:x.applied_rev!=null?x.applied_rev:null, kind:x.verdict||null, hold:null, r:fin(x.r)?+x.r:null, ring_in:null, pos0:pos}));
  if(LOG.sel&&!logRow(LOG.sel)){ LOG.sel=null; LOG.det=null; }
  else if(LOG.det) LOG.det.key=null;      /* 서버가 다시 떴을 수 있다 — 고른 녹음의 묶음은 새로 받는다 */
}
function logPut(m){
  const rc=m&&m.rec; if(!rc||rc.id==null||rc.role!=="test") return;
  const v=m.verdict||{}, rev=m.applied_rev!=null?m.applied_rev:null;
  let x=logRow(rc.id);
  if(x&&x.applied_rev!=null&&rev!=null&&rev<x.applied_rev) return;      /* 더 새 기준으로 잰 것이 이미 있다 */
  if(!x){
    x={id:rc.id, t_s:null, at:Date.now()}; LOG.rows.push(x);
    if(LOG.follow){ LOG.follow=false; LOG.sel=null; }      /* 듣던 검사를 멈추고 연 화면 — 그 결과가 왔으니 그것을 보인다 */
  }
  Object.assign(x,{label:rc.label||rc.id, dur_s:rc.dur_s, check:rc.check||null, applied_rev:rev, kind:v.kind||null, hold:v.hold||null,
                   r:fin(v.r)?+v.r:null, ring_in:v.ring_in&&typeof v.ring_in==="object"?v.ring_in:null, pos0:S.dial.pos});
  if(LOG.det&&LOG.det.id===rc.id) LOG.det.key=null;      /* 열어 둔 녹음이 다시 재졌다 — 묶음도 새로 받는다 */
  /* 화면에 올리지 않는 결과(옛 기준의 늦은 결과 등)도 줄은 바뀐다 — 결과 처리가 끝난 뒤에 목록을 한 번 그린다 */
  setTimeout(()=>{ if(S.view==="log") renderLog(); paintHeader(); },0);
}
function logClear(){ LOG.rows=[]; LOG.sel=null; LOG.det=null; LOG.follow=false; }
/* 화면을 열 때마다 가장 새 녹음부터 보인다. 듣던 검사를 멈추고 열었으면(cut) 곧 올 그 결과를 기다렸다가 그것을 보인다 */
function logOpen(cut){ LOG.sel=null; LOG.follow=!!cut; }

/* 줄의 판정을 지금 선 자리로 읽는다: "in" · "out" · "hold" · null(지금 기준으로 잰 판정이 없다) */
function logKind(x){
  if(!x||x.applied_rev==null||x.applied_rev!==S.appliedRev) return null;
  if(x.kind==="hold") return "hold";
  if(x.kind!=="in"&&x.kind!=="out") return null;
  const p=S.dial.pos, iv=x.ring_in?x.ring_in[String(p)]:undefined;
  if(iv===true||iv===false) return iv?"in":"out";
  if(p===x.pos0) return x.kind;
  const m=marginOf(p); return fin(x.r)&&m!=null?(+x.r<=m?"in":"out"):x.kind;
}
/* 보류한 까닭 — 판정이 말한 것, 없으면 녹음 체크의 까닭('10초 모자람' 은 다른 까닭의 결과라 혼자일 때만) */
function logHold(x){ const fl=(x.check&&x.check.flags)||[]; return {hold:x.hold||fl.find(f=>f!=="few")||fl[0]||"error"}; }
/* 녹음이 끝난 시각. 장부의 줄은 장부의 시계(t_s)로 온다 — hello 가 그 시계의 지금(now_s)을 주면 거기서 옮겨 적고(logHello),
   주지 않는 서버면 처음 그릴 때 상태의 세션 시계로 어림한다(두 시계의 시작이 몇 초 다를 수 있다) */
function logAt(x){
  if(x.at==null&&x.t_s!=null&&S.st&&fin(S.st.session_s)) x.at=Date.now()-Math.max(0,+S.st.session_s-x.t_s)*1000;
  if(x.at==null) return "";
  const d=new Date(x.at), z=n=>String(n).padStart(2,"0");
  return `${z(d.getHours())}:${z(d.getMinutes())}:${z(d.getSeconds())}`;
}

/* ── 고르기 · 듣기 ──────────────────────────────────────────── */
function logPick(id){
  const x=logRow(id); if(!x) return;
  const same=LOG.sel===id; LOG.sel=id;
  const key=id+"@"+S.appliedRev;
  if(same&&LOG.det&&LOG.det.id===id&&LOG.det.key===key&&(LOG.det.data||LOG.det.loading)) return;
  const rq=++LOG.req, old=LOG.det&&LOG.det.id===id?LOG.det.data:null;
  LOG.det={id, key, loading:true, data:old, err:false};      /* 같은 녹음을 다시 받는 동안에는 앞의 그림을 그대로 둔다 */
  fetchRec(id).then(d=>{
    if(rq!==LOG.req) return;
    LOG.det={id, key, loading:false, data:d, err:false};
    const v=d.verdict||{};      /* 열면서 받은 판정(지금 기준 · 반올림 전의 안/밖)을 줄에도 적는다 */
    Object.assign(x,{dur_s:d.dur_s!=null?d.dur_s:x.dur_s, check:d.check||x.check, applied_rev:d.applied_rev!=null?d.applied_rev:x.applied_rev,
                     kind:v.kind||null, hold:v.hold||null, r:fin(v.r)?+v.r:null, ring_in:v.ring_in&&typeof v.ring_in==="object"?v.ring_in:null, pos0:S.dial.pos});
    renderLog(); paintHeader();
  }).catch(e=>{
    if(rq!==LOG.req) return;
    if(e&&/http 404/.test(e.message||"")){      /* 서버에 없는 녹음(메모리 상한으로 비워졌다 · 세션을 비웠다) — 줄을 내린다 */
      LOG.rows=LOG.rows.filter(r=>r.id!==id); LOG.sel=null; LOG.det=null; toast(L("logGone")(x.label)); }
    else{ console.warn("[page] record fetch failed",id,e); LOG.det={id, key, loading:false, data:null, err:true}; }
    renderLog(); paintHeader();
  });
}
ACT.logPick=el=>{ logPick(el.dataset.id); renderLog(); };
/* 듣기 — 같은 녹음의 단추가 둘(줄 · 머리)이라 어느 쪽을 눌러도 나는 중이면 멈춘다 */
ACT.logPlay=(el,e)=>{
  const id=el.dataset.id, url=logUrl(id);
  if(liveView()){ toast(L("whyRec")); return; }
  if(isPlaying(url)){ AEL.pause(); return; }
  playUrl(url,el);
};
/* 파형 · 스펙트로그램을 누르면 그 자리부터 듣는다 */
ACT.logSeek=(el,e)=>{
  const d=LOG.det&&LOG.det.data; if(!d||!d.disp||liveView()) return;
  const r=el.getBoundingClientRect(), dur=logDur(d); if(!(r.width>4)||!(dur>0)) return;
  playUrl(logUrl(d.id),$("lgPlay"),null,clamp((e.clientX-r.left)/r.width,0,0.999)*dur);
};
const logDur=d=>d&&d.disp?(fin(d.disp.dur_s)?+d.disp.dur_s:(d.disp.cols|0)*(d.disp.hop_s||0.01)):0;
document.addEventListener("keydown",e=>{
  if(S.view!=="log"||(e.key!=="Enter"&&e.key!==" ")) return;
  const el=e.target&&e.target.classList&&e.target.classList.contains("lgrow")?e.target:null; if(!el) return;
  e.preventDefault(); logPick(el.dataset.id); renderLog();
});
/* 나는 소리의 표시: 그 녹음의 단추 둘을 ■ 로, 파형 · 스펙트로그램 위에 재생 위치의 세로 줄 */
function logPlayPaint(){
  if(S.view!=="log"){ cancelAnimationFrame(LOG.raf); LOG.raf=0; return; }
  for(const b of document.querySelectorAll("#viewLog [data-act='logPlay']")) b.classList.toggle("playing",isPlaying(logUrl(b.dataset.id)));
  const d=LOG.det&&LOG.det.data, ph=$("lgPh"), on=!!d&&isPlaying(logUrl(d.id)), dur=logDur(d);
  if(ph){ setHidden(ph,!(on&&dur>0)); if(on&&dur>0) ph.style.left=(clamp(AEL.currentTime/dur,0,1)*100).toFixed(2)+"%"; }
  cancelAnimationFrame(LOG.raf); LOG.raf=on?requestAnimationFrame(logPlayPaint):0;
}
for(const ev of ["playing","pause","ended","error","emptied"]) AEL.addEventListener(ev,()=>logPlayPaint());

/* ── 그리기 ─────────────────────────────────────────────────── */
function logBuild(){
  if(LOG.built) return;
  $("viewLog").innerHTML=
    `<section class="card lglist"><div class="ch"><h2 id="lgT"></h2><span class="lgsum" id="lgSum"></span></div>`+
      `<div class="lgrows" id="lgRows"></div><div class="lgfoot" id="lgFoot"></div></section>`+
    `<section class="card lgdet"><div class="ch" id="lgHead"></div><div class="lgv" id="lgV"></div>`+
      `<div class="lgplots" id="lgPlots" data-act="logSeek"><div class="plot w"><canvas id="lgWave"></canvas></div>`+
        `<div class="plot s"><canvas id="lgSpec"></canvas></div><i class="lghead" id="lgPh" hidden></i></div>`+
      `<div class="lgax" id="lgAx"></div><div class="lgmsg" id="lgMsg" hidden></div></section>`;
  LOG.cw=reg("lgWave",logDrawWave); LOG.cs=reg("lgSpec",logDrawSpec);
  new ResizeObserver(()=>{ if(S.view==="log") logAxes(); }).observe($("lgAx"));
  LOG.built=true;
}
function renderLog(){
  if(S.view!=="log") return;
  logBuild();
  const st=appliedState(), ref=isRefState(st), W=st==="base"?["logSame","logDiffer"]:["logIn","logOut"];
  /* 처음 열면 가장 새 녹음을 고른다. 고른 녹음의 묶음이 낡았으면(기준이 바뀜 · 다시 재짐) 새로 받는다 */
  if(!LOG.sel&&LOG.rows.length) logPick(LOG.rows[LOG.rows.length-1].id);
  else if(LOG.sel&&(!LOG.det||LOG.det.id!==LOG.sel||(LOG.det.key!==LOG.sel+"@"+S.appliedRev&&!LOG.det.loading))) logPick(LOG.sel);
  /* 목록 */
  const n={in:0,out:0,hold:0};
  const rows=LOG.rows.slice().reverse().map(x=>{
    const k=logKind(x), at=logAt(x); if(k) n[k]++;
    let tag, why="", tip="";
    if(k==="in"||k==="out"){ tag=`<span class="lgtag ${k}">${esc(L(W[k==="in"?0:1]))}</span>`; }
    else if(k==="hold"){ const h=logHold(x); tag=`<span class="lgtag hold">${esc(L("logHold"))}</span>`; why=holdK(h); tip=holdTx(h); }
    else{ tag=`<span class="lgtag">–</span>`; why=ref?L("logStaleK"):L({s0:"tagS0",diff:"tagDiff",faults:"tagLock"}[st]||"tagS0"); tip=L(ref?"logStale":"logNoRef"); }
    const sc=k==="in"||k==="out"?scoreTx(x.r,k==="in"):"";
    return `<div class="lgrow${x.id===LOG.sel?" sel":""}" role="button" tabindex="0" data-act="logPick" data-id="${esc(x.id)}"${tip?` title="${esc(tip)}"`:""}>`+
      `<span class="nm">${esc(x.label)}<span class="tm">${esc(at)}</span></span>`+
      `<span class="vd">${tag}${why?`<span class="why${k==="hold"?"":" q"}">${esc(why)}</span>`:""}</span>`+
      `<span class="sc${sc?"":" none"}">${esc(sc)}</span>`+
      `<button class="lgplay" data-act="logPlay" data-id="${esc(x.id)}" title="${esc(L("listen"))}" aria-label="${esc(x.label+" "+L("listen"))}">${PICO}</button></div>`;
  });
  setText($("lgT"),L("logTitle"));
  const chip=(c,t)=>`<span class="kchip${c?" "+c:""}">${esc(t)}</span>`;
  setHtml($("lgSum"),chip("",L("logAll")(LOG.rows.length))+(n.in?chip("in",L(W[0])+" "+n.in):"")+(n.out?chip("out",L(W[1])+" "+n.out):"")+(n.hold?chip("hold",L("logHold")+" "+n.hold):""));
  setHtml($("lgRows"),rows.join(""));      /* 비어 있을 때의 안내는 오른쪽 칸 한 곳에만 쓴다 */
  setText($("lgFoot"),rows.length?L("logKeep"):"");
  logDetail(st);
  logPlayPaint();
}
/* 고른 녹음 하나 */
function logDetail(st){
  const det=LOG.det, x=LOG.sel?logRow(LOG.sel):null, d=det&&det.data&&x&&det.data.id===x.id?det.data:null;
  const show=!!d, msg=$("lgMsg");
  for(const id of ["lgHead","lgV","lgPlots","lgAx"]) setHidden($(id),!show);
  setHidden(msg,show);
  if(!show){
    setHtml(msg,!x?`<b>${esc(L(LOG.rows.length?"logPickOne":"logEmpty"))}</b>`+(LOG.rows.length?"":`<span>${esc(L("logEmptyHow"))}</span>`)
      :det&&det.err?`<b>${esc(L("logErr"))}</b><button class="listen" data-act="logPick" data-id="${esc(x.id)}">${ICON.again}${esc(L("logRetry"))}</button>`
      :`<b>${ICON.spin} ${esc(L("logLoading")(x.label))}</b>`);
    return;
  }
  const ref=isRefState(st), k=logKind(x), v=d.verdict||{}, axes=AXES.map(key=>axByKey(d.axes)[key]||{key,valid:false});
  /* 머리: 이름 · 시각 · 길이 · 듣기 */
  const nU=axes.reduce((m,a)=>Math.max(m,(a.dist||[]).length),0);
  setHtml($("lgHead"),`<h2>${esc(x.label)}</h2><span class="kf">${esc([logAt(x),L("sec")(ns(d.dur_s)),nU?L("logUnits")(nU):""].filter(Boolean).join(" · "))}</span>`+
    `<button class="listen" id="lgPlay" data-act="logPlay" data-id="${esc(x.id)}">${PICO}<span>${esc(L("listen"))}</span></button>`);
  /* 판정 한 줄: 낱말 · 밖인 축 · 점수(지금 선). 데모 화면의 판정 상자와 같은 낱말 · 같은 색 */
  const W={base:["tagSame","tagDiffer"],range:["tagIn","tagOut"]}[st]||["tagIn","tagOut"];
  const kc=(c,t,tip,ic)=>`<span class="kchip${c?" "+c:""}"${tip?` title="${esc(tip)}"`:""}>${ic||""}${esc(t)}</span>`;
  let cls="lgv", w="", chips="", sc="";
  if(k==="in"||k==="out"){
    const outs=axes.filter(a=>a.out&&a.valid!==false);
    cls+=" "+k; w=L(W[k==="in"?0:1]);
    chips=outs.map(a=>`<span class="kchip"><i style="background:var(--ax-${a.key})"></i>${esc(L("axName_"+a.key))}<em>${esc(L("outTag"))}</em></span>`).join("");
    sc=`<span class="s"><span class="k">${esc(L("score"))}</span><b>${esc(scoreTx(x.r,k==="in"))}</b><span class="ln">${esc(L("lineLab")(nf(marginOf(S.dial.pos),2)))}</span></span>`;
  }else if(k==="hold"){ const h=logHold(x); cls+=" hold"; w=L("tagHold"); chips=kc("warn",holdK(h),holdTx(h),ICON.warn); }
  else if(det.loading){ w=L("tagAgain"); }
  else{ w=L(ref?"tagWait":({s0:"tagS0",diff:"tagDiff",faults:"tagLock"}[st]||"tagS0")); }
  setCls($("lgV"),cls); setHtml($("lgV"),`<span class="w">${esc(w)}</span><span class="cs">${chips}</span>${sc}`);
  setAttr($("lgPlots"),"title",L("logSeekTip"));
  LOG.cw&&LOG.cw.draw(); LOG.cs&&LOG.cs.draw();
  logAxes();
}
function logDrawWave(){
  const o=LOG.cw; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h; g.clearRect(0,0,w,h);
  const d=LOG.det&&LOG.det.data, disp=d&&d.disp; if(!disp||!Array.isArray(disp.env)||!disp.env.length) return;
  const env=disp.env, n=env.length, cy=h/2, amp=h*0.46;
  let peak=1e-4; for(let i=0;i<n;i+=3){ const e=env[i], a=Math.max(Math.abs(e[0]),Math.abs(e[1])); if(a>peak) peak=a; }
  const G=Math.min(60,0.92/peak), total=Math.max(n,disp.cols|0), PF=w/total, step=Math.max(1,Math.floor(1/Math.max(PF,1e-6))), path=new Path2D();
  for(let i=0;i<n;i+=step){
    let mn=0,mx=0; for(let j=i;j<Math.min(n,i+step);j++){ const e=env[j]; if(e[0]<mn) mn=e[0]; if(e[1]>mx) mx=e[1]; }
    const x=(i+step/2)*PF, lo=cy+Math.max(-amp,mn*G*amp), hi=cy+Math.min(amp,mx*G*amp);
    path.moveTo(x,lo); path.lineTo(x,Math.max(hi,lo+1));
  }
  g.lineWidth=Math.max(1,PF*step*0.9); g.strokeStyle="#00a884"; g.stroke(path);
}
function logDrawSpec(){
  const o=LOG.cs; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h; g.fillStyle="#440154"; g.fillRect(0,0,w,h);
  const d=LOG.det&&LOG.det.data, disp=d&&d.disp; if(!disp||!disp.spec) return;
  const im=dispImage(disp);
  g.imageSmoothingEnabled=true; g.drawImage(im,0,0,im.width,im.height,0,0,w,h);
  timeTicks(g,w,h,logDur(d));
}
/* 소리 5축 — 데모 화면의 그림과 같은 모양(.ax*) · 같은 자(axYz · axYm) · 같은 숫자(axNum · axZtx). 정지한 녹음 하나만 그린다:
   막대 = 쓸 수 있는 10초 단위들의 가운데값, 회색 띠 = 기준이 있던 범위, 점선 = 선, 막대 옆의 점 = 10초 단위마다의 값 */
const LOG_LINE_MIN=[150,200];      /* 꺾은선 칸의 폭 · 5축 그림의 높이(px)가 이보다 작으면 꺾은선을 뺀다 */
function logAxes(){
  const el=$("lgAx"), d=LOG.det&&LOG.det.data; if(!el||el.hidden||!d) return;
  const st=appliedState(), fOnly=st==="faults", src=axByKey(d.axes);
  const list=AXES.map(key=>Object.assign({key,valid:false},src[key]||{}));
  const zMode=list.some(a=>axHasZ(a)||fin(a.z)), y0=zMode?axYz(0):1;
  if(!el.dataset.ready){
    el.innerHTML=`<div class="axhead"><b id="lgAxT"></b><span class="axleg" id="lgAxLg"></span><span class="chips" id="lgAxC"></span></div>`+
      `<div class="axchart" id="lgAxCh" role="img"><div class="lgbars"><div class="axplot"><div class="axarea"><span class="axzlab" id="lgAxZl"></span>`+
        AXES.map((k,i)=>`<div class="axcol" id="lgAxK${i}" data-k="${k}"></div>`).join("")+`</div></div>`+
      `<div class="axfoot">${AXES.map((k,i)=>`<div class="axn" data-k="${k}" id="lgAxN${i}"></div>`).join("")}</div></div>`+
      `<div class="axln"><div class="axlnp" id="lgAxLnP"></div><div class="axlnx" id="lgAxLnX"></div></div></div>`;
    el.dataset.ready="1";
  }
  setText($("lgAxT"),L("axHead"));
  setHtml($("lgAxC"),!zMode&&!isRefState(st)?`<span class="chip">${esc(L(st==="s0"||!list.some(a=>fin(a.center))?"axNoRef":fOnly?"axFewF":"axFew"))}</span>`:"");
  /* 쓸 수 없는 10초 단위의 점은 그리지 않는다(데모 화면과 같다): 서버가 단위마다 알려 주면(pass) 그대로, 알려 주지 않는 서버면
     모든 단위를 쓴 녹음에서만 점 · 꺾은선을 그린다 — 어느 단위가 빠졌는지 모르는 채로 그리지 않는다 */
  const chk=d.check||{}, allOk=fin(chk.n_win)&&fin(chk.n_valid)&&+chk.n_valid===+chk.n_win;
  const useOf=dist=>Array.isArray(d.pass)&&d.pass.length===dist.length?d.pass:allOk?dist.map(()=>true):null;
  /* 막대 오른쪽의 꺾은선(이 화면의 5축 칸은 넓고 낮아 둘을 나란히 둔다): 같은 단위들을 시간 순으로, 다섯 축을 한 그림에(데모 화면과
     같은 그림 — axLineModel · axLineHtml). 쓸 수 없는 단위도 빈 점으로 남긴다. 그릴 단위가 없으면 칸째 빼고 막대가 폭을 다 쓴다 */
  const A=ANA(), ch=$("lgAxCh"), zl=$("lgAxZl"), zeroTx=zMode?L(fOnly?"axZeroF":"axZero"):"";
  const lnO={zMode,win:A.win_s,hop:A.hop_s,dur:Math.max(logDur(d)||0,A.win_s),t:i=>i*A.hop_s,zero:zeroTx,live:false,hit:false};
  const LM=axLineModel(list.map(a=>{ const dist=a.dist||[], use=useOf(dist); return Object.assign({},a,{dots:use?dist.map((x,i)=>({v:fin(x)?+x:null,z:null,pass:!!use[i]})):[]}); }),lnO);
  setText(zl,zeroTx); zl.style.top=axPct(y0);
  const g=AX_CTX||(AX_CTX=document.createElement("canvas").getContext("2d")), fam=getComputedStyle(ch).fontFamily;
  const hasLn=LM.n>0&&LM.nU>=2, gut0=zMode?Math.max(24,Math.ceil(zl.offsetWidth+9)):6;
  let gut=gut0;
  if(zMode&&hasLn&&LM.ticks.length){ g.font=`400 11px ${fam}`; gut=Math.max(gut,Math.ceil(Math.max(...LM.ticks.concat(-88).map(t=>g.measureText(axTickTx(t)).width))+9)); }
  /* 꺾은선을 빼는 때: 이을 단위가 둘이 안 될 때, 그리고 창이 좁거나 낮아 꺾은선이 설 자리가 안 나올 때 — 막대가 폭을 다 쓴다 */
  el.classList.toggle("nosp",!hasLn); ch.style.setProperty("--axg",gut+"px");
  if(hasLn&&($("lgAxLnP").getBoundingClientRect().width<LOG_LINE_MIN[0]||ch.getBoundingClientRect().height<LOG_LINE_MIN[1])){ el.classList.add("nosp"); gut=gut0; ch.style.setProperty("--axg",gut+"px"); }
  const lnOn=!el.classList.contains("nosp");
  /* 좁은 칸(꺾은선과 나란히 선 막대): 데모 화면과 같은 모양 — 이름 옆 색 표시 대신 이름 아래 색 줄, '밖' 표시는 숫자 아래로 */
  let cb=$("lgAxK0").getBoundingClientRect(); if(cb.width<2||cb.height<2) return;
  const narrow=cb.width<AX_NARROW; el.classList.toggle("narrow",narrow); cb=$("lgAxK0").getBoundingClientRect();
  const CW0=cb.width, SH=cb.height, bw=clamp(CW0*0.3,14,44);
  const nU=Math.max(1,...list.map(a=>(a.dist||[]).length)), small=nU>15, rr=small?2.5:3.5, pg=clamp(0.16*SH/nU,1.5,small?3:4.5);
  const gp=Math.round(rr+7), sh=Math.round((gp+rr)/2), bc=CW0/2-sh, lx=bc+bw/2+gp, minF=3/SH;
  ch.style.setProperty("--axbw",bw.toFixed(1)+"px"); ch.style.setProperty("--axs",sh+"px");
  /* 그림 아래 둘째 줄 '(영어 feature 이름, 단위)' 는 한 줄에: 칸이 좁으면 글자를 줄이고(11 px 까지), 그래도 넘치면 단위를 값 옆으로 옮긴다 */
  const fBase=parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--fs-min"))||13, fMin=11;
  const fFull=list.map(a=>`(${axFeat(a.key,a)}, ${axUnit(a.key,a)})`), fName=list.map(a=>`(${axFeat(a.key,a)})`);
  g.font=`400 ${fBase}px ${fam}`;
  const wd=ts=>Math.max(...ts.map(t=>g.measureText(axFeatTx(t)).width)), avail=CW0-(narrow?5:9), need=wd(fFull), fSplit=need*fMin/fBase>avail;
  ch.style.setProperty("--axff",clamp(Math.floor(fBase*avail/(fSplit?wd(fName):need)*10)/10,fMin,fBase)+"px");
  const ps=getComputedStyle(ch.querySelector(".axplot")), padT=parseFloat(ps.paddingTop)||0, padB=parseFloat(ps.paddingBottom)||0;
  const P=f=>axPct(f), aria=[]; let nDot=0;
  list.forEach((a,k)=>{
    const key=a.key, hz=axHasZ(a), c=fin(a.center)?+a.center:null, sp=hz?+a.spread:null;
    const zOf=(val,z)=>fin(z)?+z:hz&&fin(val)?(+val-c)/sp:null;
    const Y=zMode?(val,z)=>{ const q=zOf(val,z); return q==null?null:axYz(q); }:val=>fin(val)?axYm(key,val,a):null;
    let h="", eY=[null,null];
    if(!zMode) h+=`<i class="axtrk"></i>`;
    if(zMode&&hasBand(a)){ const e=3.5/SH; h+=`<i class="axband" style="top:${P(Math.max(0,Y(+a.band[1])-e))};bottom:${P(Math.max(0,1-Y(+a.band[0])-e))}"></i>`; }
    h+=`<i class="axzero" style="top:${P(y0)}"></i>`;
    if(zMode&&hz&&!fOnly) [0,1].forEach(i=>{ const e=Array.isArray(a.edge)?a.edge[i]:null; if(fin(e)){ eY[i]=Math.round(Y(+e)*SH); h+=`<i class="axedge" style="top:${eY[i]}px"></i>`; } });
    if(!zMode&&c!=null){ eY[1]=Math.round(Y(c)*SH); h+=`<i class="axctr" style="top:${eY[1]}px"></i>`; }
    /* 10초 단위마다의 점: 막대 오른쪽 세로 줄 위, 값의 높이에 하나씩 쌓는다 */
    const dist=a.dist||[], use=useOf(dist);
    const ys=use?dist.map((x,i)=>use[i]&&fin(x)?Y(+x,null):null).filter(y=>y!=null).map(y=>clamp(y,0,1)*SH):[], py=axPile(ys,pg,rr,SH-rr), ext=rr+5;
    const sy=py.length?[Math.max(0,(Math.min(...py)-ext)/SH),Math.min(1,(Math.max(...py)+ext)/SH)]:null;
    nDot+=py.length;
    if(sy) h+=`<i class="axrng" style="left:${P(lx/CW0)};top:${P(sy[0])};bottom:${P(1-sy[1])}"></i>`;
    h+=`<span class="axdots">${py.map(y=>`<i class="axdot${small?" s":""}" style="left:${P(lx/CW0)};top:${P(y/SH)}"></i>`).join("")}</span>`;
    /* 막대 */
    const ok=a.valid!==false&&fin(a.value), bv=ok?+a.value:null, bz=zMode&&ok?zOf(a.value,a.z):null;
    let yb=zMode?(bz==null?null:axYz(bz)):(bv==null?null:axYm(key,bv,a));
    const up=zMode?bz>=0:true, out=!!a.out&&yb!=null;
    if(yb!=null&&Math.abs(yb-y0)<minF) yb=up?y0-minF:y0+minF;
    if(yb!=null) h+=`<i class="axbar${up?"":" dn"}${out?" out":""}" style="top:${P(Math.min(yb,y0))};bottom:${P(1-Math.max(yb,y0))}"></i>`;
    /* 막대 끝의 숫자: z('+2.6σ') — 눈금만 있을 때는 잰 값 */
    if(yb!=null) h+=`<span class="axlab${out||!zMode?" big":""}${out?" o":""}" style="transition:none"><span class="axz">`+
      (zMode?`${esc(axZtx(bz))}<i>σ</i>`:`${esc(axNum(key,bv,a))}<i>${esc(axUnit(key,a))}</i>`)+`</span>`+(out?`<span class="outtag">${esc(L("outTag"))}</span>`:"")+`</span>`;
    const col=$("lgAxK"+k); setHtml(col,h);
    /* 숫자의 자리는 그려진 크기로 정한다: 막대 끝 바로 바깥, 점선 · 점에 걸리면 그 너머로(데모 화면과 같은 규칙 — axPlace) */
    const lab=col.querySelector(".axlab");
    if(lab){
      const obs=[[Math.min(yb,y0)*SH,Math.max(yb,y0)*SH]]; eY.forEach(e=>{ if(e!=null) obs.push([e-2,e+2]); });
      if(sy) obs.push([sy[0]*SH-2,sy[1]*SH+2,lx-rr-2,lx+rr+2]);
      const lh=lab.offsetHeight||22, lw=lab.offsetWidth||40;
      const [ty,dx]=axPlace({dir:up?-1:1,tip:yb*SH,y0:zMode?y0*SH:null,lh,lw,cx:bc,gap:out?7:4,obs,lo:-padT,hi:SH+padB-lh});
      lab.style.transform=`translate(calc(-50% - ${dx.toFixed(1)}px),${ty.toFixed(1)}px)`;
    }
    /* 그림 아래 세 줄: 이름 · (영어 feature 이름, 단위) · 잰 값 */
    const vt=!ok?(key==="wobble"&&!(a.dist||[]).some(fin)?L("noTrack"):"–"):fSplit?axFmt(key,bv,a):axNum(key,bv,a);
    setHtml($("lgAxN"+k),`<b style="grid-column:${k+1}"><i class="axsw"></i><span>${esc(L("axName_"+key))}</span></b>`+
      `<span class="axf" style="grid-column:${k+1}">${axFeatHtml(fSplit?fName[k]:fFull[k])}</span><span class="axv" style="grid-column:${k+1}">${esc(zMode||!ok?vt:"")}</span>`);
    /* 마우스를 올리면: 무엇을 재는지 · 이 녹음의 값 */
    const what=key!=="loud"?L("axTip_"+key):axAbs(a)||st==="s0"?L("axTip_loudAbs"):L(fOnly?"axTip_loudF":"axTip_loud");
    const tip=L("axName_"+key)+" — "+what+(ok?"\n"+d.label+": "+axTipV(key,bv,a)+(zMode&&bz!=null?" ("+axZtx(bz)+"σ)":""):"");
    setAttr(col,"title",tip); setAttr($("lgAxN"+k),"title",tip);
    aria.push(L("axName_"+key)+" "+(ok?axFmt(key,bv,a):"–")+(out?" "+L("outTag"):""));
  });
  setAttr(ch,"aria-label",aria.join(", "));
  const lp=$("lgAxLnP"), lin=lnOn?lp.getBoundingClientRect():null, lnH=lin&&lin.height>=2?axLineHtml(LM,Object.assign({w:lin.width-18,h:lin.height},lnO)):{plot:"",x:""};
  setHtml(lp,lnH.plot); setHtml($("lgAxLnX"),lnH.x); setAttr(lp,"title",L(zMode?"lnTip":"lnTipM"));
  /* 머리줄의 표식 하나: 막대 옆의 점 · 꺾은선이 무엇인지(데모 화면의 범례와 같은 항목) — 설명은 마우스를 올리면 */
  const sp=lnOn&&LM.n>0;
  setHtml($("lgAxLg"),nDot||sp?`<span title="${esc([nDot?L("lgWdotTip"):"",sp?L("lgSpTip"):""].filter(Boolean).join("\n"))}">${nDot?MK.axStrip:""}${sp?MK.axLines:""}<span>${esc(L("lgWdot"))}</span></span>`:"");
}

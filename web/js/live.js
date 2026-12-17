"use strict";
/* live — 실시간 흐름: 흐르는 파형 + 흐르는 스펙트로그램 (click web/index.html 의 drawWave · drawSpec · 렌더 루프 이식).
   - 격자: 1 프레임 = 10 ms. 파형 프레임 i 와 스펙트로그램 열 i 의 시작 sample 이 같다(서버 streamer 약속).
   - 두 패널은 같은 폭 · 같은 프레임 폭(PF)을 쓴다 — 같은 x 가 같은 시각이다.
   - 그림은 렌더 루프가 그린다. 메시지 핸들러에서 그리면 10Hz 로 10px 씩 튄다(click). */
const FR=100, LAG0=30, KP=1.4, VTAU=8;    /* click 이 시뮬레이션으로 고른 값 그대로: 고갈 0회 · 표시 지연 약 0.28 s */
const ENV_CAP=2400, SPEC_CAP=2400;          /* 24 s 버퍼 (화면 12 s + lag 상한 2.4 s 보다 넉넉히) */
const LV={env:[], envN:0, absLast:null, frameOfAbsLast:null, g:480, capWin:null};
S.lag=30; S.vel=100; S.gain=12;
/* 스펙트로그램 열은 도착할 때 한 번만 칠해 둥근 버퍼 캔버스에 쌓는다 — 매 프레임 1200×96 픽셀을 다시 칠하지 않게
   (click 은 매 프레임 다시 칠했다: 4 s 폭에서는 괜찮았지만 12 s 폭에서는 3배다). */
const SR={c:document.createElement("canvas"), g:null, rows:0, n:0, cap:SPEC_CAP};
SR.g=SR.c.getContext("2d");

const hopS=()=>(S.hello&&S.hello.disp&&S.hello.disp.hop_s)||0.01;
const spanS=()=>(S.hello&&S.hello.disp&&S.hello.disp.span_s)||12;
const srate=()=>(S.hello&&S.hello.sr)||48000;
const visFrames=()=>Math.max(60,Math.round(spanS()/hopS()));
const recDur=()=>(S.hello&&S.hello.rec&&S.hello.rec.dur_s)||12;
const recPre=()=>(S.hello&&S.hello.rec&&S.hello.rec.pre_s)||1;

function liveReset(){
  LV.env=[]; LV.envN=0; LV.absLast=null; LV.frameOfAbsLast=null; LV.capWin=null;
  SR.n=0; if(SR.rows){ SR.g.fillStyle="#440154"; SR.g.fillRect(0,0,SR.c.width,SR.c.height); }
  S.lag=LAG0; S.vel=FR; S.live=null; S.liveHist=[[],[],[],[],[]];
}
/* 흐름 버퍼만 비운다(녹음 구간 LV.capWin 은 절대 sample 이라 그대로 맞다) — 서버가 다시 떴거나(a0 가 뒤로 감)
   버퍼보다 긴 공백 뒤에 새로 시작할 때 */
function liveBufClear(){
  LV.env=[]; LV.envN=0; LV.absLast=null; LV.frameOfAbsLast=null; S.lag=LAG0; S.vel=FR;
  SR.n=0; if(SR.rows){ SR.g.fillStyle="#440154"; SR.g.fillRect(0,0,SR.c.width,SR.c.height); }
}
/* 서버가 건너뛴 k 프레임(따라잡기 · 재동기 · 정지 뒤 live edge · 느린 탭에서 버린 stream)을 빈 프레임으로 채운다 —
   그래야 '받은 프레임 번호 = 절대 sample' 이 유지되고 녹음 시작 표시가 모터 시작 자리에 그려진다(F19).
   빈 자리는 그리지 않는다(없는 신호를 만들어 보이지 않는다). */
function padFrames(k){
  for(let i=0;i<k;i++) LV.env.push(null);
  LV.envN+=k; S.lag+=k;
  if(SR.rows){ SR.g.fillStyle="#440154"; const x=SR.n%SR.cap, n1=Math.min(k,SR.cap-x);
    SR.g.fillRect(x,0,n1,SR.rows); if(k>n1) SR.g.fillRect(0,0,Math.min(k-n1,SR.cap),SR.rows); }
  SR.n+=k;
  if(LV.env.length>ENV_CAP) LV.env.splice(0,LV.env.length-ENV_CAP);
}
/* 절대 sample → 받은 프레임 번호. 서버가 메시지 첫 프레임의 절대 위치(a0)와 프레임 간격(g)을 준다 —
   녹음 시작 위치를 상수로 추정하지 않기 위해서다(click 에서 '0.7 s 앞' 상수가 창 길이가 바뀌며 틀렸다). */
function frameOfAbs(abs){
  if(LV.absLast==null||abs==null) return null;
  return LV.frameOfAbsLast-Math.round((LV.absLast-abs)/LV.g);
}
function pushSpecCols(sp){
  if(!sp||!sp.b64) return;
  const rows=sp.rows|0, cols=sp.cols|0; if(!rows||!cols) return;
  if(SR.rows!==rows){ SR.rows=rows; SR.c.width=SR.cap; SR.c.height=rows; SR.n=0;
    SR.g.fillStyle="#440154"; SR.g.fillRect(0,0,SR.cap,rows); }
  let b; try{ b=atob(sp.b64); }catch(e){ console.error("[live] bad spec chunk",e); return; }
  if(b.length<rows*cols) return;
  const img=SR.g.createImageData(cols,rows), a=img.data;
  for(let r=0;r<rows;r++){ const yy=rows-1-r;              /* row 0 = 가장 낮은 음 → 아래 */
    for(let c=0;c<cols;c++){ const v=b.charCodeAt(r*cols+c)*4, o=(yy*cols+c)*4;
      a[o]=VLUT[v]; a[o+1]=VLUT[v+1]; a[o+2]=VLUT[v+2]; a[o+3]=255; } }
  const x=SR.n%SR.cap;
  if(x+cols<=SR.cap) SR.g.putImageData(img,x,0);
  else{ const n1=SR.cap-x; SR.g.putImageData(img,x,0,0,0,n1,rows); SR.g.putImageData(img,-n1,0,n1,0,cols-n1,rows); }
  SR.n+=cols;
}

H.stream=function(m){
  if(m.env&&m.env.length){
    if(m.a0!=null&&m.g){
      if(LV.absLast!=null){
        /* 새 첫 프레임은 직전 마지막 프레임 + g 여야 한다. 아니면 그만큼 빠진 것이다. 1–2 프레임 겹침은 이어진 것으로 본다. */
        const k=m.g===LV.g?Math.round((m.a0-(LV.absLast+m.g))/m.g):-1e9;
        if(k<-2||k>ENV_CAP) liveBufClear();        /* 뒤로 감(서버 재시작) · 간격 바뀜 · 버퍼보다 긴 공백 = 새로 시작 */
        else if(k>0) padFrames(k);
      }
      LV.g=m.g; LV.absLast=m.a0+(m.env.length-1)*m.g; LV.frameOfAbsLast=LV.envN+m.env.length-1;
    }
    for(const e of m.env) LV.env.push(e);
    LV.envN+=m.env.length;
    S.lag+=m.env.length;                 /* 새로 도착한 만큼 뒤로 밀린다 — 렌더 루프가 소비한다 */
    if(LV.env.length>ENV_CAP) LV.env.splice(0,LV.env.length-ENV_CAP);
  }
  if(m.spec) pushSpecCols(m.spec);
  const st=m.status; if(!st) return;
  S.st=st;
  const before=S.phase+"|"+S.purpose+"|"+S.paused+"|"+S.dial.pos+"|"+busyKind();
  /* 셋업 작업 중(apply · import · preset)은 status 에도 실린다 — setup 메시지를 놓친 탭도 기다리는 표시가 맞게.
     방금 누른 요청의 표시(S.wait)는 여기서 내리지 않는다: 서버가 그 요청을 집기 전의 status 는 아직 busy 가 아니다. */
  if(st.busy!==undefined) S.busy=st.busy||null;
  const fresh=Date.now()-S.lastToggle>2000;
  /* 치유: rev 가 최신이고 토글 직후 2초가 지나도 어긋나 있으면 서버를 따른다 (click) */
  if(st.rev!==undefined&&st.rev>=S.rev&&fresh&&!!st.paused!==S.paused){ S.rev=st.rev; S.paused=!!st.paused; }
  /* 토글 직후에는 아직 옛 상태를 담은 status 가 온다 — 그 phase 로 화면을 되돌리지 않는다 */
  if(fresh||!!st.paused===S.paused){ if(st.phase) S.phase=st.phase; if(st.purpose) S.purpose=st.purpose; }
  S.cap=st.cap||null;
  if(st.cap&&st.cap.t0_abs!=null){
    /* status.cap.pre_s 가 없으면(옛 서버) 같은 녹음의 시작 메시지가 준 pre_s 를 이어 쓴다 */
    const w=LV.capWin, keep=w&&w.rec_id!=null&&w.rec_id===st.cap.rec_id&&fin(w.pre_s);
    setCapWin(st.cap, fin(st.cap.pre_s)||!keep?capPreS(st.cap):w.pre_s);
  }
  if(st.counts){ const was=S.counts?S.counts.total:null; S.counts=st.counts;
    if(was!==st.counts.total&&dropStaleResult()){ renderAll(); markStatic(); } }
  S.noiseDb=fin(st.noise_db)?+st.noise_db:null;
  S.overNoiseDb=fin(st.over_noise_db)?+st.over_noise_db:null;
  /* 적용된 방 소음이 체크에 실패했으면(디지털 무음 등) 잰 적 없는 것과 같다 — '177 dB 크다' · 2 px 소음 띠를 그리지 않는다(r86 K6) */
  if(!appliedNoiseOk()){ S.noiseDb=null; S.overNoiseDb=null; }
  if(st.dial!=null&&+st.dial!==S.dial.pos&&fresh) S.dial.pos=+st.dial;
  if(st.session_rev!=null&&S.sessionRev==null) S.sessionRev=st.session_rev;
  paintWarn(st);
  syncMonitor(st);
  const after=S.phase+"|"+S.purpose+"|"+S.paused+"|"+S.dial.pos+"|"+busyKind();
  if(after!==before) renderAll(); else { paintHeader(); paintLiveText(); if(S.view==="setup") paintSetupBusy(); }
};
/* 1 Hz 실시간 5축 (최근 1초). 지도와 '점선 밖'은 녹음이 끝난 뒤에만 정한다. */
H.axes=function(m){
  if(!m||!m.values) return;
  S.live={values:m.values, valid:m.valid||[], z:m.z||[], t:Date.now()};
  for(let k=0;k<5;k++){ const h=S.liveHist[k]; h.push(fin(m.values[k])?+m.values[k]:null); if(h.length>12) h.shift(); }
  if(liveView()) renderAxes(demoState());
};
/* 녹음 구간의 회색 머리 = 서버가 실제로 잡은 pre-roll(capture.start · status.cap 의 pre_s). 파일 처음에서 수동 시작하면 0 이고
   방 소음 녹음도 0 이다 — 늘 1초로 그리면 파일 시작 앞 빈 자리까지 회색이 늘었다(r86 F19, K8). pre_s 가 없는 옛 서버면 hello 의 값. */
function capPreS(c){ return c&&fin(c.pre_s)?Math.max(0,+c.pre_s):(c&&c.purpose==="noise"?0:recPre()); }
function setCapWin(c,pre){
  const dur=(fin(c.dur_s)?c.dur_s:recDur())*srate();
  LV.capWin={a:c.t0_abs-pre*srate(), t0:c.t0_abs, b:c.t0_abs+dur, rec_id:c.rec_id, pre_s:pre};
}
H.capture=function(m){
  if(!m) return;
  if(m.event==="start"){
    const pre=capPreS(m);
    S.cap={rec_id:m.rec_id, purpose:m.purpose, t0_abs:m.t0_abs, t_s:0, dur_s:m.dur_s, trigger:m.trigger, pre_s:pre};
    if(m.t0_abs!=null) setCapWin(m,pre);
    if(m.trigger!=="import"){
      stopResultAudio();                     /* 새 녹음이 시작되면 이전 결과의 청취 소리를 멈춘다 — 마이크 녹음에 섞이지 않게(r86 F18) */
      if(!S.paused) S.phase="capturing";
    }
  }else if(m.event==="cancel"){ S.cap=null; LV.capWin=null; toast(L("capCancel")); }
  else if(m.event==="done"){ if(!S.paused&&m.trigger!=="import") S.phase="analysing"; }
  renderAll();
};
/* stream 10Hz 마다 바뀌는 글자만 (pill 은 paintHeader 가 한다) */
function paintLiveText(){
  if(!liveView()) return;
  const el=$("waveMeta"); if(el) el.textContent=liveMeta();
  const ov=document.getElementById("overVal"); if(ov) ov.textContent=fin(S.overNoiseDb)?nf(S.overNoiseDb,0)+" dB":"–";
}
function liveMeta(){
  const cap=capInfo();
  if(S.phase==="capturing"&&cap) return L("mCapturing")(nf(cap.t_s||0,1),nf(fin(cap.dur_s)?cap.dur_s:recDur(),0));
  if(S.phase==="analysing") return L("mAnalysing");
  return L("mLive")(nf(spanS(),0));
}

function liveTick(dt){
  const v=FR+(S.lag-LAG0)*KP;               /* 지연이 크면 살짝 빨리 따라잡는다 */
  S.vel+=(v-S.vel)*Math.min(1,dt*VTAU);
  S.lag=Math.max(0,Math.min(240,S.lag-S.vel*dt));
  drawLiveWave(); drawLiveSpec();
}

function drawLiveWave(){
  const o=CW; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h;
  g.clearRect(0,0,w,h);
  const cy=h/2, amp=h*0.44;
  /* 버퍼가 폭만큼 안 찼을 때도 오른쪽에 붙여 그린다 — 처음부터 오른쪽→왼쪽으로 흐른다 (click) */
  const sub=S.lag-Math.floor(S.lag), end=LV.env.length-Math.floor(S.lag);
  if(end<=0){ g.fillStyle="#8a8789"; g.font="13px "+getComputedStyle(document.body).fontFamily;
    g.textAlign="center"; g.fillText(L("waitSound"),w/2,cy+4); g.textAlign="start"; return; }
  const VF=visFrames(), PF=w/VF, n=Math.min(end,VF), off=end-n, x0f=(VF-n-sub)*PF;
  const X=i=>x0f+(i+0.5)*PF;
  let peak=1e-4;
  for(let i=0;i<n;i++){ const e=LV.env[off+i]; if(!e) continue; const a=Math.max(Math.abs(e[0]),Math.abs(e[1])); if(a>peak) peak=a; }
  S.gain+=(Math.min(60,0.92/peak)-S.gain)*0.12;
  const G=S.gain;
  /* 방 소음 높이 — 셋업에서 잰 값(dBFS RMS → 대략의 진폭). 재지 않았으면 그리지 않는다. */
  const nl=S.noiseDb!=null?Math.pow(10,S.noiseDb/20)*1.414:null;
  const bh=nl!=null?Math.min(amp*0.30,Math.max(2,nl*G*amp)):0;
  /* 녹음 구간: 앞 pre-roll(회색 띠, 서버가 실제로 잡은 길이 — 0 이면 없음) + 녹음(옅은 청록) — 절대 sample 로 정확한 프레임에 */
  const base=LV.envN-LV.env.length;      /* LV.env[0] 의 프레임 번호 */
  let ca=null, ct=null, cb=null;
  if(LV.capWin){ const fa=frameOfAbs(LV.capWin.a), ft=frameOfAbs(LV.capWin.t0), fb=frameOfAbs(LV.capWin.b);
    if(fa!=null){ ca=fa-base-off; ct=ft-base-off; cb=Math.min(fb-base-off,n); } }
  if(ct!=null&&cb>0&&ct<n){
    const xa=Math.max(0,X(ca)-PF/2), xt=Math.max(0,X(ct)-PF/2), xb=Math.min(w,X(cb)-PF/2);
    if(xt>xa){ g.fillStyle="rgba(120,118,119,.10)"; g.fillRect(xa,0,xt-xa,h); }
    if(xb>xt){ g.fillStyle="rgba(0,168,132,.07)"; g.fillRect(xt,0,xb-xt,h); }
  }
  if(nl!=null){
    g.fillStyle="rgba(120,118,119,.08)"; g.fillRect(0,cy-bh,w,bh*2);
    g.strokeStyle="#55524f"; g.lineWidth=1.2; g.setLineDash([5,4]);
    g.beginPath(); g.moveTo(0,cy-bh+.5); g.lineTo(w,cy-bh+.5); g.moveTo(0,cy+bh-.5); g.lineTo(w,cy+bh-.5); g.stroke(); g.setLineDash([]);
  }
  /* 매 프레임 도는 경로라 컬럼마다 stroke() 하지 않고 색별로 path 를 모아 2회만 그린다 (click) */
  const hot=bh*1.9, pHot=new Path2D(), pDim=new Path2D();
  for(let i=0;i<n;i++){
    const e=LV.env[off+i]; if(!e) continue;               /* 빠진 프레임(빈 자리) */
    let lo=cy+Math.max(-amp,Math.min(amp,e[0]*G*amp));
    let hi=cy+Math.max(-amp,Math.min(amp,e[1]*G*amp));
    if(hi-lo<1) hi=lo+1;
    const inCap=ct!=null&&i>=ct&&i<cb;
    const pp=(inCap||(bh>0&&Math.max(cy-lo,hi-cy)>hot))?pHot:pDim;
    pp.moveTo(X(i),lo); pp.lineTo(X(i),hi);
  }
  /* 선 굵기는 프레임 폭만큼(최소 1px) — 모터 몸통이 목업처럼 꽉 차 보이게(click 은 1px 로 되돌려 틈이 보였다) */
  g.lineWidth=Math.max(1,PF*0.9);
  g.strokeStyle="#bdbbbc"; g.stroke(pDim);
  g.strokeStyle="#00a884"; g.stroke(pHot);
  const ff=getComputedStyle(document.body).fontFamily;
  if(ct!=null&&ct>=0&&ct<n){
    const xt=X(ct)-PF/2;
    g.strokeStyle="#00796b"; g.lineWidth=1.5; g.setLineDash([4,4]);
    g.beginPath(); g.moveTo(xt,0); g.lineTo(xt,h); g.stroke(); g.setLineDash([]);
    g.fillStyle="#00695c"; g.font="700 11px "+ff; g.fillText(L("capStart"),Math.min(xt+5,w-60),12);
  }
  /* 오른쪽 끝 = 지금 */
  g.strokeStyle="#333132"; g.lineWidth=1.5; g.beginPath(); g.moveTo(w-.75,0); g.lineTo(w-.75,h); g.stroke();
  g.fillStyle="#333132"; g.font="700 10px "+ff; g.textAlign="right"; g.fillText(L("now"),w-5,11); g.textAlign="start";
}

function drawLiveSpec(){
  const o=CS; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h;
  g.fillStyle="#440154"; g.fillRect(0,0,w,h);       /* 아직 안 찬 왼쪽은 배경 */
  if(!SR.rows) return;
  /* 컬럼 하나 = 10 ms 고정. 채워진 만큼의 폭만 오른쪽에 붙인다 — 늘려 그리면 왼쪽에 쌓이며 줄어드는 것처럼 보인다 (click) */
  const VF=visFrames(), PF=w/VF, sub=S.lag-Math.floor(S.lag);
  const end=SR.n-Math.floor(S.lag); if(end<=0) return;
  const n=Math.min(end,VF,SR.cap), x0=(VF-n-sub)*PF, s0=end-n;
  const a=((s0%SR.cap)+SR.cap)%SR.cap;
  g.imageSmoothingEnabled=true;
  if(a+n<=SR.cap) g.drawImage(SR.c,a,0,n,SR.rows,x0,0,n*PF,h);
  else{ const n1=SR.cap-a; g.drawImage(SR.c,a,0,n1,SR.rows,x0,0,n1*PF,h); g.drawImage(SR.c,0,0,n-n1,SR.rows,x0+n1*PF,0,(n-n1)*PF,h); }
  if(LV.capWin){
    const ft=frameOfAbs(LV.capWin.t0);
    if(ft!=null){ const base=LV.envN-LV.env.length, VFw=visFrames(), endE=LV.env.length-Math.floor(S.lag);
      const nE=Math.min(endE,VFw), offE=endE-nE, x0E=(VFw-nE-sub)*PF, i=ft-base-offE;
      if(i>=0&&i<nE){ const xt=x0E+i*PF;
        g.strokeStyle="rgba(255,255,255,.9)"; g.lineWidth=1.5; g.setLineDash([4,4]);
        g.beginPath(); g.moveTo(xt,0); g.lineTo(xt,h); g.stroke(); g.setLineDash([]); } }
  }
  g.strokeStyle="rgba(255,255,255,.95)"; g.lineWidth=1.5; g.beginPath(); g.moveTo(w-.75,0); g.lineTo(w-.75,h); g.stroke();
}

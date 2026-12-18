"use strict";
/* live — 실시간 흐름: 흐르는 파형 + 흐르는 스펙트로그램 (click web/index.html 의 drawWave · drawSpec · 렌더 루프 이식)과
   듣는 동안 쌓이는 것(take · window · axes 메시지).
   - 격자: 1 프레임 = 10 ms. 파형 프레임 i 와 스펙트로그램 열 i 의 시작 sample 이 같다(서버 streamer 약속).
   - 두 패널은 같은 폭 · 같은 프레임 폭(PF)을 쓴다 — 같은 x 가 같은 시각이다.
   - 그림은 렌더 루프가 그린다. 메시지 핸들러에서 그리면 10Hz 로 10px 씩 튄다(click). */
const FR=100, LAG0=30, KP=1.4, VTAU=8;    /* click 이 시뮬레이션으로 고른 값 그대로: 고갈 0회 · 표시 지연 약 0.28 s */
const ENV_CAP=2400, SPEC_CAP=2400;          /* 24 s 버퍼 (화면 12 s + lag 상한 2.4 s 보다 넉넉히) */
const LV={env:[], envN:0, absLast:null, frameOfAbsLast:null, g:480, win:null};     /* win = 지금 녹음 {id, t0(절대 sample), exact} */
S.lag=30; S.vel=100; S.gain=12;
/* 스펙트로그램 열은 도착할 때 한 번만 칠해 둥근 버퍼 캔버스에 쌓는다 — 매 프레임 1200×96 픽셀을 다시 칠하지 않게
   (click 은 매 프레임 다시 칠했다: 4 s 폭에서는 괜찮았지만 12 s 폭에서는 3배다). */
const SR={c:document.createElement("canvas"), g:null, rows:0, n:0, cap:SPEC_CAP};
SR.g=SR.c.getContext("2d");

const dispOf=()=>(S.hello&&S.hello.disp)||{};
const hopS=()=>dispOf().hop_s||0.01;
const spanS=()=>dispOf().span_s||12;
const srate=()=>(S.hello&&S.hello.sr)||48000;
const visFrames=()=>Math.max(60,Math.round(spanS()/hopS()));

/* 새 녹음 · 새 입력: 흐름 버퍼와 이번 녹음의 자취를 비운다 */
function liveReset(){ liveBufClear(); LV.win=null; S.live=null; S.liveHist=[[],[],[],[],[]]; }
/* 새 기준이 적용됐다 — 옛 기준으로 잰 것(단위들 · 축 · 지금까지의 판정)을 모두 버린다. 듣던 녹음이면 서버가 그 단위들을 새 기준으로 다시
   보내 준다(같은 idx, 새 applied_rev). 그때까지(S.again) 판정 줄과 점수 띠는 '다시 계산 중' 이다 — 옛 판정을 새 기준 옆에 두지 않는다. */
function dropWins(){ S.again=liveView()&&S.purpose==="inspect"&&(S.again||S.wins.length>0); S.wins=[]; S.live=null; S.liveHist=[[],[],[],[],[]]; }
/* 흐름 버퍼만 비운다(녹음 구간 LV.win 은 절대 sample 이라 그대로 맞다) — 서버가 다시 떴거나(a0 가 뒤로 감)
   버퍼보다 긴 공백 뒤에 새로 시작할 때 */
function liveBufClear(){
  LV.env=[]; LV.envN=0; LV.absLast=null; LV.frameOfAbsLast=null; S.lag=LAG0; S.vel=FR;
  SR.n=0; if(SR.rows){ SR.g.fillStyle="#440154"; SR.g.fillRect(0,0,SR.c.width,SR.c.height); }
}
/* 서버가 건너뛴 k 프레임(따라잡기 · 재동기 · 느린 탭에서 버린 stream)을 빈 프레임으로 채운다 —
   그래야 '받은 프레임 번호 = 절대 sample' 이 유지되고 시작 표시가 제자리에 그려진다.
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
   시작 위치를 상수로 추정하지 않기 위해서다(click 에서 '0.7 s 앞' 상수가 창 길이가 바뀌며 틀렸다). */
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

/* 지금 녹음이 시작된 절대 sample. status.take 가 t0_abs 를 주면 그대로, 없으면 이번 메시지가 담은 마지막 sample 에서 지난 시간(t_s)을
   뺀다 — 서버가 t_s 를 재는 순간은 그 sample 보다 조금 뒤라 어림값은 늘 조금 이르다. 그래서 지금까지의 어림 가운데 가장 늦은 것을 쓴다. */
function markTake(tk,m){
  if(!tk||tk.id==null) return;
  let t0=fin(tk.t0_abs)?+tk.t0_abs:null; const exact=t0!=null;
  if(!exact){ if(!m||!m.env||!m.env.length||m.a0==null||!m.g||!fin(tk.t_s)) return;
    t0=m.a0+(m.env.length-1)*m.g+(dispOf().nfft||2048)-(+tk.t_s)*srate(); }
  const w=LV.win;
  if(!w||w.id!==tk.id) LV.win={id:tk.id,t0,exact};
  else if(exact){ w.t0=t0; w.exact=true; }
  else if(!w.exact&&t0>w.t0) w.t0=t0;
}

/* 입력에서 아무 소리도 오지 않나(빠진 케이블 · 음 소거 · 한 값에 멈춘 입력) — 마지막 1초의 파형이 평평하다. 서버는 디지털 무음인 1초를
   재지 않아(level · 5축) 앞의 값이 그대로 남는다: 그것을 '지금 소리' 로 두지 않는다. 파형 값은 소수 넷째 자리까지 온다. */
const noInput=()=>{ const e=LV.env, n=e.length; if(n<FR) return false;
  for(let i=n-1;i>=n-FR;i--) if(!e[i]||Math.abs(e[i][1]-e[i][0])>=1e-4) return false; return true; };
const LIVE_KEEP_MS=4000;             /* 1초마다 오는 값이 이보다 오래 안 오면 낡은 것이다(10초 단위를 재는 동안에는 2초쯤 늦을 수 있다) */
function dropLive(){
  S.live=null; for(const h of S.liveHist){ const e=h[h.length-1]; if(e&&(e.v!=null||e.z!=null)){ h.push({v:null,z:null}); if(h.length>14) h.shift(); } }
  if(liveView()) renderAxes(demoState());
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
  const sig=()=>S.phase+"|"+S.purpose+"|"+S.paused+"|"+S.dial.pos+"|"+busyKind(), before=sig();
  /* 셋업 작업 중(apply · import · preset)은 status 에도 실린다 — setup 메시지를 놓친 탭도 기다리는 표시가 맞게.
     방금 누른 요청의 표시(S.wait)는 여기서 내리지 않는다: 서버가 그 요청을 집기 전의 status 는 아직 busy 가 아니다. */
  if(st.busy!==undefined) S.busy=st.busy||null;
  /* 방금 고른 파일의 녹음이 시작되기 전(S.start)에 오는 status 는 앞 녹음 · 앞 입력의 것이다 — 흐름 · 소리 위치를 거기에 맞추지 않는다 */
  const go=starting(), fresh=!go&&Date.now()-S.lastToggle>2000;
  /* 치유: rev 가 최신이고 토글 직후 2초가 지나도 어긋나 있으면 서버를 따른다 (click) */
  if(st.rev!==undefined&&st.rev>=S.rev&&fresh&&!!st.paused!==S.paused){ S.rev=st.rev; S.paused=!!st.paused; }
  /* 토글 직후에는 아직 옛 상태를 담은 status 가 온다 — 그 phase 로 화면을 되돌리지 않는다 */
  if(!go){
    if(fresh||!!st.paused===S.paused){ if(st.phase) S.phase=st.phase; if(st.purpose) S.purpose=st.purpose; }
    if(st.take&&st.take.id!=null&&st.take.id===S.gone){ if(!liveView()) S.take=null; }        /* 방금 거둔 녹음 — 서버가 취소를 받기 전의 status 다 */
    else if(st.take){
      if(S.take&&S.take.id!=null&&st.take.id!=null&&st.take.id!==S.take.id){ S.wins=[]; S.again=false; }     /* 다른 녹음이다(이 탭의 멈춤 · 취소가 닿지 않은 사이 시작됐다) */
      S.take=st.take; markTake(st.take,m);
    }else if(!liveView()) S.take=null;
  }
  if(st.counts){ const was=S.counts?S.counts.total:null; S.counts=st.counts;
    if(was!==st.counts.total&&dropStaleResult()){ renderAll(); markStatic(); } }
  S.noiseDb=fin(st.noise_db)?+st.noise_db:null;
  S.overNoiseDb=fin(st.over_noise_db)?+st.over_noise_db:null;
  /* 적용된 방 소음이 체크에 실패했으면(디지털 무음 등) 잰 적 없는 것과 같다 — '177 dB 크다' · 2 px 소음 띠를 그리지 않는다 */
  if(!appliedNoiseOk()){ S.noiseDb=null; S.overNoiseDb=null; }
  if(S.phase==="listening"){ const dead=noInput(); if(dead) S.overNoiseDb=null; if(S.live&&(dead||Date.now()-S.live.t>LIVE_KEEP_MS)) dropLive(); }
  if(st.dial!=null&&+st.dial!==S.dial.pos&&fresh) S.dial.pos=+st.dial;
  if(st.session_rev!=null&&S.sessionRev==null) S.sessionRev=st.session_rev;
  paintWarn(st);
  if(!go) syncMonitor(st);
  if(sig()!==before) renderAll(); else { paintHeader(); paintLiveText(); if(S.view==="setup") paintSetupBusy(); }
};
/* 1 Hz 실시간 5축 (지금 소리 1초). 판정 · '점선 밖' 은 10초 단위로만 정한다. */
H.axes=function(m){
  if(!m||!m.values||starting()||noInput()) return;
  /* t_abs = 그 1초 창이 끝나는 절대 sample. 같은 1초가 다시 왔으면 아무것도 새로 두지 않는다 — '지금 소리' 의 4초 시계(LIVE_KEEP_MS)는
     새 시각이 올 때만 다시 간다. 1초 넘게 건너뛰었으면(서버가 밀려 재지 못한 초) 자취를 그 자리에서 끊는다 — 빠진 초를 가로질러 잇지 않는다 */
  const t=fin(m.t_abs)?+m.t_abs:null, p=S.live&&fin(S.live.tAbs)?+S.live.tAbs:null;
  if(t!=null&&t===p) return;
  const brk=t!=null&&p!=null&&(t<p||t-p>1.5*srate());
  S.live={values:m.values, valid:m.valid||[], z:m.z||[], t:Date.now(), tAbs:t};
  for(let k=0;k<5;k++){ const ok=S.live.valid[k]!==false, h=S.liveHist[k], e=h[h.length-1];
    if(brk&&e&&(e.v!=null||e.z!=null)) h.push({v:null,z:null});
    h.push({v:ok&&fin(m.values[k])?+m.values[k]:null, z:ok&&fin(S.live.z[k])?+S.live.z[k]:null}); while(h.length>14) h.shift(); }
  if(liveView()) renderAxes(demoState());
};
/* 녹음의 시작과 끝. start = 이 순간부터 담는다 · done = 다 들었다(목표 길이 · 파일 끝 · 10초를 넘기고 멈춤) → 정리 → 결과 ·
   short = 10초가 안 돼 버렸다 · cancel = 버렸다. 셋업에 파일을 넣은 것(trigger import)은 화면 흐름과 무관하다.
   이 창이 지금 듣는(또는 방금 시작을 누른) 녹음이 아닌 것의 끝은 화면도 소리도 건드리지 않는다 — 파일 B 를 고르면 서버는 A 를 버렸다고
   먼저 알리는데, 그 알림이 방금 켠 B 의 소리를 껐다. */
H.take=function(m){
  if(!m||m.trigger==="import") return;
  if(m.event==="start"){
    if(starting()&&S.start.q.length) return;      /* 잇달아 고른 파일 가운데 먼저 것의 시작 — 서버가 곧 버리고 다음 것으로 간다 */
    if(starting()&&S.start.cancel){               /* 답을 기다리다 취소를 눌렀다(cancelEarly) — 이 시작이 이 창의 것이면 그 번호로 거둔다 */
      const c=S.start; S.start=null;
      if(!c.mic||m.purpose===c.pur){ S.gone=m.take_id; S.lastToggle=Date.now(); send({cmd:"cancel",take_id:m.take_id}); }
      renderAll(); return; }
    if(S.start||!liveView()) liveReset();         /* 파일: 누른 뒤에 들어온 앞 입력의 흐름까지 비운다. 마이크는 누를 때 이미 비웠다(beginListening) */
    S.start=null; S.again=false;
    S.take={id:m.take_id,purpose:m.purpose||"inspect",label:m.label||"",t_s:0,target_s:m.target_s,n_win:0,t0_abs:m.t0_abs};
    S.wins=[]; S.purpose=m.purpose||"inspect"; S.paused=false; S.phase="listening"; S.sel=0;
    stopResultAudio();                     /* 새로 듣기 시작하면 이전 결과의 청취 소리를 멈춘다 — 마이크 녹음에 섞이지 않게 */
  }else if(asked()||(liveView()&&S.take&&S.take.id!=null&&m.take_id!=null&&m.take_id!==S.take.id)){
    if(m.event==="short") toast(L("tkShort")(nf(TK().min_s,0)));
    return;
  }else if(m.event==="done"){
    if(S.take&&fin(m.dur_s)) S.take.t_s=+m.dur_s;
    S.phase="finishing";
  }else{                                    /* cancel · short */
    S.take=null; S.wins=[]; S.again=false; LV.win=null; S.paused=true; S.phase=S.result?"result":"standby";
    stopMonitor(); toast(m.event==="short"?L("tkShort")(nf(TK().min_s,0)):L("tkCancel"));
  }
  renderAll(); markStatic();
};
/* 10초 단위 하나(2.5초마다). 점 하나가 쌓이고, 지금까지의 판정(m.take)이 새로 온다. 지금 듣는 녹음의 것이고 지금 적용된 기준으로 잰
   것만 받는다 — 늦게 온 옛 기준의 판정이 화면에 되살아나지 않게. */
H.window=function(m){
  if(!m||m.idx==null||!liveView()||!S.take||S.take.id==null||m.take_id!==S.take.id||oldRef(m)) return;
  S.again=false;
  const i=S.wins.findIndex(w=>w.idx===m.idx); if(i>=0) S.wins[i]=m; else S.wins.push(m);
  S.wins.sort((a,b)=>a.idx-b.idx);
  S.take.n_win=Math.max(S.take.n_win|0,fin(m.n_win)?+m.n_win:S.wins.length);
  renderAll();
};
const lastWin=()=>S.wins.length?S.wins[S.wins.length-1]:null;
/* stream 10Hz 마다 바뀌는 글자만 (pill 은 paintHeader 가 한다) */
function paintLiveText(){
  if(!liveView()||S.view!=="demo") return;
  setText($("waveMeta"),liveMeta());
  if(document.getElementById("overVal")) paintOver(S.overNoiseDb);
  paintTrendNow();
}
function liveMeta(){
  const tk=takeNow();
  if(S.phase==="finishing") return L("mFinish");
  return L("mListen")(nf(tk&&fin(tk.t_s)?tk.t_s:0,1),nf(tk&&fin(tk.target_s)?tk.target_s:targetOf(S.purpose),0));
}

function liveTick(dt){
  const v=FR+(S.lag-LAG0)*KP;               /* 지연이 크면 살짝 빨리 따라잡는다 */
  S.vel+=(v-S.vel)*Math.min(1,dt*VTAU);
  S.lag=Math.max(0,Math.min(240,S.lag-S.vel*dt));
  drawLiveWave(); drawLiveSpec();
}
/* 화면에 보이는 프레임 구간: n 개, 첫 프레임의 버퍼 번호 off, x 좌표 함수 X(i = 화면 안 번호) */
function liveGeom(w){
  const sub=S.lag-Math.floor(S.lag), end=LV.env.length-Math.floor(S.lag); if(end<=0) return null;
  const VF=visFrames(), PF=w/VF, n=Math.min(end,VF), off=end-n, x0=(VF-n-sub)*PF, base=LV.envN-LV.env.length;
  return {PF,n,off,x0,X:i=>x0+(i+0.5)*PF, at:abs=>{ const f=frameOfAbs(abs); return f==null?null:f-base-off; }};     /* at = 절대 sample → 화면 안 번호 */
}

/* 파형 위의 글자 — 파형에 묻히지 않게 흰 바탕을 깐다. right = 그 x 에서 끝나게 */
function waveTag(g,t,x,y,color,right){
  const tw=g.measureText(t).width; if(right) x-=tw;
  g.fillStyle="rgba(255,255,255,.88)"; g.fillRect(x-4,y-10.5,tw+8,14); g.fillStyle=color; g.fillText(t,x,y); return tw;
}
function drawLiveWave(){
  const o=CW; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h, ff=getComputedStyle(document.body).fontFamily;
  g.clearRect(0,0,w,h);
  const cy=h/2, amp=h*0.44;
  /* 버퍼가 폭만큼 안 찼을 때도 오른쪽에 붙여 그린다 — 처음부터 오른쪽→왼쪽으로 흐른다 (click) */
  const q=liveGeom(w);
  if(!q){ g.fillStyle="#8a8789"; g.font="13px "+ff; g.textAlign="center"; g.fillText(L("waitSound"),w/2,cy+4); g.textAlign="start"; return; }
  const {PF,n,off,X}=q;
  let peak=1e-4;
  for(let i=0;i<n;i++){ const e=LV.env[off+i]; if(!e) continue; const a=Math.max(Math.abs(e[0]),Math.abs(e[1])); if(a>peak) peak=a; }
  S.gain+=(Math.min(60,0.92/peak)-S.gain)*0.12;
  const G=S.gain;
  /* 방 소음 높이 — 셋업에서 잰 값(dBFS RMS → 대략의 진폭). 재지 않았으면 그리지 않는다. */
  const nl=S.noiseDb!=null?Math.pow(10,S.noiseDb/20)*1.414:null;
  const bh=nl!=null?Math.min(amp*0.30,Math.max(2,nl*G*amp)):0;
  /* 지금 녹음에 들어가는 구간(옅은 청록) — 절대 sample 로 정확한 프레임에 */
  const it=LV.win?q.at(LV.win.t0):null;
  if(it!=null&&it<n){ const xt=Math.max(0,X(it)-PF/2); g.fillStyle="rgba(0,168,132,.07)"; g.fillRect(xt,0,w-xt,h); }
  if(nl!=null){
    g.fillStyle="rgba(120,118,119,.08)"; g.fillRect(0,cy-bh,w,bh*2);
    g.strokeStyle="#55524f"; g.lineWidth=1.2; g.setLineDash([5,4]);
    g.beginPath(); g.moveTo(0,cy-bh+.5); g.lineTo(w,cy-bh+.5); g.moveTo(0,cy+bh-.5); g.lineTo(w,cy+bh-.5); g.stroke(); g.setLineDash([]);
  }
  /* 매 프레임 도는 경로라 컬럼마다 stroke() 하지 않고 색별로 path 를 모아 2회만 그린다 (click) */
  const pIn=new Path2D(), pOut=new Path2D();
  for(let i=0;i<n;i++){
    const e=LV.env[off+i]; if(!e) continue;               /* 빠진 프레임(빈 자리) */
    const lo=cy+clamp(e[0]*G*amp,-amp,amp); let hi=cy+clamp(e[1]*G*amp,-amp,amp);
    if(hi-lo<1) hi=lo+1;
    const pp=it==null||i>=it?pIn:pOut; pp.moveTo(X(i),lo); pp.lineTo(X(i),hi);
  }
  /* 선 굵기는 프레임 폭만큼(최소 1px) — 몸통이 꽉 차 보이게(click 은 1px 로 되돌려 틈이 보였다) */
  g.lineWidth=Math.max(1,PF*0.9);
  g.strokeStyle="#bdbbbc"; g.stroke(pOut);
  g.strokeStyle="#00a884"; g.stroke(pIn);
  if(it!=null&&it>=0&&it<n){
    const xt=X(it)-PF/2;
    g.strokeStyle="#00796b"; g.lineWidth=1.5; g.setLineDash([4,4]);
    g.beginPath(); g.moveTo(xt,0); g.lineTo(xt,h); g.stroke(); g.setLineDash([]);
    /* 이름은 선의 오른쪽에. 막 시작해 자리가 없으면(오른쪽 끝의 '지금' 과 겹치면) 선과 '지금' 의 왼쪽에 */
    g.font="700 11px "+ff; const t=L("capStart"), tw=g.measureText(t).width, lim=w-18-g.measureText(L("now")).width;
    waveTag(g,t,xt+7+tw<lim?xt+7:Math.max(4,Math.min(xt-7,lim)-tw),12,"#00695c");
  }
  /* 방금 잰 10초 단위 — 파형 아래에 그 구간을 괄호로 묶는다. 2.5초마다 새 단위가 오면 괄호가 오른쪽으로 옮겨 온다 */
  const lw=lastWin();
  if(lw&&LV.win&&fin(lw.t_s)){
    const a=q.at(LV.win.t0+lw.t_s*srate()), b=q.at(LV.win.t0+(+lw.t_s+ANA().win_s)*srate());
    if(a!=null&&b>0&&a<n){ const xa=Math.max(1,X(a)), xb=Math.min(w-1,X(b)), y=h-1.5;
      g.strokeStyle="#1f1d1e"; g.lineWidth=2; g.beginPath();
      if(a>0){ g.moveTo(xa,y-6); g.lineTo(xa,y); } else g.moveTo(xa,y);
      g.lineTo(xb,y); if(b<n) g.lineTo(xb,y-6); g.stroke();
      const t=L("winMark")(ns(ANA().win_s)); g.font="700 11px "+ff; const tw=g.measureText(t).width, xm=clamp((xa+xb)/2-tw/2,2,w-tw-2);
      waveTag(g,t,xm,h-6.5,"#1f1d1e"); }
  }
  /* 오른쪽 끝 = 지금 */
  g.strokeStyle="#333132"; g.lineWidth=1.5; g.beginPath(); g.moveTo(w-.75,0); g.lineTo(w-.75,h); g.stroke();
  g.font="700 11px "+ff; waveTag(g,L("now"),w-7,12,"#333132",true);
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
  const q=LV.win?liveGeom(w):null, it=q?q.at(LV.win.t0):null;
  if(it!=null&&it>=0&&it<q.n){ const xt=q.X(it)-q.PF/2;
    g.strokeStyle="rgba(255,255,255,.9)"; g.lineWidth=1.5; g.setLineDash([4,4]);
    g.beginPath(); g.moveTo(xt,0); g.lineTo(xt,h); g.stroke(); g.setLineDash([]); }
  g.strokeStyle="rgba(255,255,255,.95)"; g.lineWidth=1.5; g.beginPath(); g.moveTo(w-.75,0); g.lineTo(w-.75,h); g.stroke();
}

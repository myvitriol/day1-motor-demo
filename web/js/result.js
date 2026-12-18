"use strict";
/* result — 데모 화면의 파형 · 소리 5축 · 스펙트로그램 카드와 판정 줄, 그리고 결과 메시지.
   상태(s0 · diff · base · range · faults)마다 페이지가 따로 있는 것이 아니라 한 화면의 패널이 바뀐다. 듣는 동안에도 같은 패널이
   10초 단위마다 쌓이며 움직이고, 끝나면 그 자리에 엔진의 결과가 그대로 놓인다.
   판정 · 잠금은 서버가 정한다. 페이지는 코드와 숫자로 문장을 조립할 뿐이다(언어 전환이 되게). */

function resetResultView(){ S.tab="a"; S.sel=0; S.pair="near"; S.cmp=null; S.cmpReq++; }
function curDisp(){ const v=curVariant(); return v&&v.disp?v.disp:(S.result?S.result.disp:null); }
function curDiff(){ const v=curVariant(); return v?(v.diff||null):(S.result?S.result.diff:null); }
function curBox(){ const v=curVariant(); return v?(v.box||null):(S.result?S.result.box:null); }
/* 5축 목록 → {축 이름: 객체}. 목록(배열)과 이름으로 묶은 것(객체)을 다 받는다 */
function axByKey(list){ const o={}; if(Array.isArray(list)) list.forEach((a,i)=>{ if(a) o[a.key||AXES[i]]=a; }); else if(list&&typeof list==="object") for(const k of AXES) if(list[k]) o[k]=list[k]; return o; }
/* 섞은 소리 하나가 지금 선 안인가: true · false · null(판정 보류 = 모름) */
function varIn(v,pos){
  if(!v) return null;
  const iv=v.ring_in&&typeof v.ring_in==="object"?v.ring_in[String(pos)]:undefined;
  if(iv===true||iv===false) return iv;
  const m=marginOf(pos); return iv===undefined&&fin(v.r)&&m!=null?+v.r<=m:null;
}
const diffMargin=()=>(S.hello&&S.hello.diff_margin_db)||3.0;
const injBand=()=>{ const v=S.variants; return (v&&Array.isArray(v.band)&&v.band.length===2?v.band:null)||((S.hello&&S.hello.inject)||{}).band||[3000,7000]; };
/* 적용된 방 소음이 체크에 실패했으면(ok=false — 디지털 무음 · 들쭉날쭉) 기준으로 쓰지 않는다: 잰 적 없는 것과 같다.
   안 그러면 −197 dBFS 무음이 기준이 되어 '방 소음보다 177 dB 크다' 가 뜬다. */
function appliedNoiseOk(){ const a=appl(), n=a&&a.noise; return !(n&&typeof n==="object"&&n.ok===false); }
function appliedNoiseDb(){
  if(!appliedNoiseOk()) return null;
  if(S.noiseDb!=null) return S.noiseDb;
  const a=appl(); return a&&a.noise&&fin(a.noise.level_db)?+a.noise.level_db:null;
}
const noiseKnown=()=>appliedNoiseOk()&&(appliedNoiseDb()!=null||!!(appl()&&appl().noise));
/* 결과의 '방 소음보다 N dB' 를 잰 방 소음 녹음의 id(result.level.noise_id) — 셋업 카드는 자기 소음과 같을 때만 그 값을 쓴다.
   noise_id 가 없는 메시지면: 셋업 카드의 소음이 적용된 소음과 같은 녹음일 때(level 이 같다)만 그 id, 모르면 undefined(쓰지 않는다). */
function overNoiseId(level){
  if(!level||typeof level!=="object") return undefined;
  if(Object.prototype.hasOwnProperty.call(level,"noise_id")) return level.noise_id==null?null:String(level.noise_id);
  const sp=S.setup, n=sp&&sp.noise, an=(appl()||{}).noise;
  return n&&n.id!=null&&an&&typeof an==="object"&&fin(an.level_db)&&fin(n.level_db)&&+an.level_db===+n.level_db?String(n.id):undefined;
}

function renderDemo(){
  const st=demoState();
  renderWaveCard(st); renderAxes(st); renderSpecCard(st); renderMapCard(st);
}

/* ── 파형 카드 ─────────────────────────────────────────────── */
function checkTx(c){
  if(!c) return L("chkOk");
  const n=c.counts&&typeof c.counts==="object"?c.counts:{}, bad=fin(c.n_win)&&fin(c.n_valid)?c.n_win-c.n_valid:0;
  /* 까닭 하나만 — '쓸 수 있는 10초가 모자람(few)' 은 다른 까닭의 결과라 혼자일 때만 적는다 */
  if(c.ok===false){ const fl=c.flags||[], w=fl.find(f=>f!=="few")||fl[0]; return L("chkBad")(w?L("flag_"+w):L("flag_error")); }
  if(bad>0) return L("chkSkip")(bad,Object.keys(n).sort((a,b)=>n[b]-n[a]).slice(0,1).map(f=>L("flag_"+f)).join(" · "));
  return L("chkOk");
}
/* '방 소음보다 21 dB 더 크다' 의 세 조각. 더 작을 수도 있다(모터를 끈 채 · 마이크가 빠진 채) — 부호 대신 말을 바꾼다 */
function paintOver(v){
  const less=fin(v)&&+nf(v,0)<0;
  setText($("overA"),L(less?"underA":"overA")); setText($("overVal"),fin(v)?nf(Math.abs(v),0)+" dB":"–"); setText($("overB"),L(less?"underB":"overB"));
}
function renderWaveCard(st){
  const r=S.result, lv=liveView(), known=noiseKnown(), v=curVariant();
  let meta="";
  if(lv) meta=liveMeta();
  else if(r&&r.rec) meta=v?L("mVar")(r.rec.label,sg(v.db,0)+" dB",nf(r.rec.dur_s,0)):L("mRec")(r.rec.label,nf(r.rec.dur_s,0),checkTx(r.rec.check));
  setText($("waveMeta"),meta);
  setHtml($("waveLeft"),`<b>${esc(L("noiseK"))}</b><span>${esc(known?L("noiseAtSetup"):L("noiseNotYet"))}</span>`);
  /* 글자 묶음(.ro)은 흐름 안에 둔다 — 칸 높이가 화면에 따라 줄어도 글자보다 작아지지 않는다. 화살표는 그 왼쪽에 겹쳐 그린다. */
  setHtml($("waveRight"),!known?`<div class="lockmsg">${ICON.lock}<span>${esc(L("noiseLock"))}</span></div>`:
    `<div class="rd"><svg class="arrow" width="14" height="52" viewBox="0 0 14 52" aria-hidden="true"><line x1="7" y1="9" x2="7" y2="43" stroke="#00796b" stroke-width="2"/>`+
    `<path d="M7,3l-5,8h10z" fill="#00796b"/><path d="M7,49l-5,-8h10z" fill="#00796b"/></svg>`+
    `<div class="ro"><span id="overA"></span><b id="overVal"></b><span id="overB"></span></div></div>`);
  const val=lv?S.overNoiseDb:(r&&r.level?r.level.over_noise_db:null);
  if(known) paintOver(val);
  setText($("waveCap"),lv?L("capLive")(ns(ANA().hop_s),ns(ANA().win_s)):r?L(known?"capWave":"capWaveNoNoise"):L("capIdle"));
  const wm=$("waveMsg"); setHidden(wm,!!(lv||r)); setText(wm,L("waveEmpty"));
}

/* ── 소리 5축 ──────────────────────────────────────────────────
   축 하나의 그림 = 왼쪽: 기준 값들(회색 점) · 가운데: 막대(기준의 가운데에서 이 녹음의 가운데값까지) · 오른쪽: 이 녹음의 10초
   단위마다의 값(작은 점, 왼쪽이 처음). 회색 띠 = 기준이 있던 범위, 점선 = 띠에 여유를 더한 선(넘으면 '점선 밖').
   판정에는 들어가지 않는다 — 판정은 오른쪽 점수 하나. 듣는 동안에는 단위가 들어올 때마다 점이 쌓이고, 지금 소리 1초의 값은
   파란 줄로 따로 움직인다. 기준이 없으면(관찰) 이 녹음의 값과 퍼짐만, 기준이 적으면(차이 보기) 기준 값과의 차이만 그린다.
   처음 보는 사람이 읽을 수 있게 그림 아래에 읽는 법 한 줄을 늘 두고, 축마다 마우스를 올리면 무엇을 재는지 쉬운 말로 뜬다(axTip). */
function axGeom(W,H){
  W=Math.max(48,Math.round(W)||120); H=Math.max(40,Math.round(H)||100);
  const T=8, U=H-16, bx=Math.round(W*0.04), barW=clamp(W*0.15,11,22);
  return {W,H,T,bx,bw:W-2*bx,yz:z=>T+(5-clamp(z,-3,5))*U/8, ya:q=>H/2-clamp(q,-1,1)*(H/2-T),
          barW,barX:W*0.455-barW/2, d0:W*0.085,d1:W*0.33, t0:W*0.62,t1:W*0.94, o0:W*0.12,o1:W*0.88};
}
const axDec=key=>key==="wobble"?2:1;
function axUnit(key,a){ return (a&&a.unit)||((key==="wobble"||key==="perc")?"%":"dB"); }
function axNum(key,v,a){ if(!fin(v)) return "–"; const d=axDec(key); return (key==="loud"&&!(a&&a.aux&&a.aux.mode==="dbfs"))?sg(v,d):nf(v,d); }
function axFmt(key,v,a){ return fin(v)?axNum(key,v,a)+" "+axUnit(key,a):"–"; }
function axSub(key,a,st){
  if(key==="tone") return a&&a.aux&&fin(a.aux.hz)?L("axSub_toneHz")(fmtHz(a.aux.hz)):L("axSub_tone");
  if(key==="loud"){ if(a&&a.aux&&a.aux.mode==="dbfs") return L("axSub_loudAbs"); return L(st==="faults"?"axSub_loudF":"axSub_loud"); }
  return L("axSub_"+key);
}
const hasBand=a=>!!(a&&fin(a.center)&&fin(a.spread)&&+a.spread>0&&Array.isArray(a.band)&&fin(a.band[0])&&fin(a.band[1]));
/* 축마다 이만큼(위아래 각각)은 늘 보이게 한다 — 고른 녹음의 아주 작은 흔들림이 칸을 꽉 채워 커 보이지 않게(화면 전용 값) */
const AX_SPAN={wobble:0.12,tone:4,loud:3,sharp:3,perc:4};
/* 적용된 기준의 5축 통계(가운데 · 퍼짐 · 띠 · 점선 · 기준 값들) — 듣는 동안의 그림이 쓴다. 서버가 적용본에 실어 주면(applied.axes)
   그것을, 없으면 같은 적용본으로 잰 직전 결과의 것을 쓴다. 둘 다 없으면 메시지의 z(퍼짐의 몇 배인가)만으로 그린다. */
function refAxes(){
  const a=appl(), o=axByKey(a&&a.axes); if(AXES.some(k=>o[k]&&fin(o[k].center))) return o;
  const r=S.result; if(r&&r.state===appliedState()&&(r.applied_rev==null||r.applied_rev===S.appliedRev)) return axByKey(r.axes);
  return {};
}
/* 지금 그릴 5축: 결과면 엔진이 준 것 그대로(감도 시연을 고르면 섞은 소리의 것), 듣는 중이면 지금까지의 단위로 같은 규칙을 센다
   (가운데값 = 쓸 수 있는 단위들의 median · 점선 밖 = 그 값이 점선을 넘음). */
function axesView(st){
  const lv=liveView(), r=S.result, v=curVariant();
  if(!lv){ const src=axByKey(v&&v.axes?v.axes:r&&r.axes); return AXES.map(k=>{ const a=src[k]||{key:k,valid:false};
      const ok=v?null:(r&&r.windows||[]).map(w=>winUsed(w,r.state));
      return Object.assign({},a,{key:k,dots:(a.dist||[]).map((x,i)=>({v:fin(x)?+x:null,ok:!ok||!ok.length||ok[i]!==false})),n:(a.dist||[]).length}); }); }
  const ref=refAxes(), tk=takeNow(), A=ANA(), goal=tk&&fin(tk.target_s)?+tk.target_s:targetOf(S.purpose);
  const n=Math.max(S.wins.length,Math.floor((goal-A.win_s)/A.hop_s)+1,1);
  return AXES.map((k,i)=>{
    const a=ref[k]||{}, dots=S.wins.map(w=>{ const x=w.axes&&w.axes[k]; return {v:x&&fin(x.value)?+x.value:null,z:x&&fin(x.z)?+x.z:null,ok:winUsed(w,st),pass:!(w.check&&w.check.ok===false)}; });
    const use=dots.filter(d=>d.pass&&d.v!=null), value=med(use.map(d=>d.v)),      /* 쓸 수 있는 단위가 없으면 값도 없다(엔진과 같다) — 빈 점만 남는다 */
       edge=Array.isArray(a.edge)?a.edge:[null,null];
    const out=isRefState(st)&&value!=null&&((fin(edge[1])&&value>+edge[1])||(fin(edge[0])&&value<+edge[0]));
    const mode=k==="loud"?{mode:(a.aux&&a.aux.mode)||(st==="s0"?"dbfs":"delta")}:{};
    return {key:k,unit:axUnit(k,a),aux:mode,center:a.center,spread:a.spread,band:a.band,edge,side:a.side,ref:a.ref||[],value,valid:value!=null||!S.wins.length,
            z:med(use.map(d=>d.z)),out,dots,n};
  });
}
/* 그림 하나. o = {st, live(지금 1초의 값 · z), hist(첫 단위 전까지 1초마다의 자취), cmp(견주는 녹음의 값), color} */
function axSvg(a,o,g){
  const key=a.key, f=v=>(+v).toFixed(1), fOnly=o.st==="faults", x1=g.bx+g.bw, dotC=fOnly?"#c2570c":"#5f5c5e", ink="#1f1d1e";
  const refs=(a.ref||[]).filter(fin).map(Number), vals=a.dots.filter(d=>d.v!=null).map(d=>d.v);
  /* 세로 자: ①띠가 있으면 퍼짐의 몇 배(−3…+5) ②기준 값만 있으면 그 가운데에서의 차이 ③기준이 없으면 이 녹음의 가운데에서의 차이 ④z 만 */
  let Y=null, c=null, zOnly=false, self=false; const band=hasBand(a);
  if(band){ c=+a.center; Y=v=>g.yz((v-c)/a.spread); }
  else if(isRefState(o.st)&&!fin(a.center)&&(a.dots.some(d=>d.z!=null)||(o.live&&fin(o.live.z)))){ zOnly=true; }
  else{ const h=(o.hist||[]).map(x=>x.v).filter(fin), base=fin(a.center)?+a.center:vals.length?med(vals):h.length?med(h):null;
    self=!fin(a.center); c=base;
    if(c!=null){ const far=Math.max(0,...refs.concat(vals,vals.length?[]:h).map(v=>Math.abs(v-c))), half=Math.max(AX_SPAN[key],far*1.12); Y=v=>g.ya((v-c)/half); } }
  const yOf=(v,z)=>zOnly?(fin(z)?g.yz(+z):null):(Y&&fin(v)?Y(+v):null);
  let h=`<svg viewBox="0 0 ${g.W} ${g.H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="${esc(o.aria||"")}">`;
  if(band){ const yt=Y(+a.band[1])-3.4, yb=Y(+a.band[0])+3.4;
    h+=`<rect x="${g.bx}" y="${f(yt)}" width="${g.bw}" height="${f(Math.max(2,yb-yt))}" rx="6" fill="${fOnly?"#f6e4d6":"#ebe9ea"}"/>`;
  }else h+=`<rect x="${g.bx}" y="6" width="${g.bw}" height="${g.H-12}" rx="6" fill="#f7f6f7"/>`;
  if(band&&!fOnly&&Array.isArray(a.edge)) for(const e of a.edge) if(fin(e)){ const y=f(Y(+e));
    h+=`<line x1="${g.bx}" y1="${y}" x2="${x1}" y2="${y}" stroke="#9e9b9d" stroke-width="1.3" stroke-dasharray="4 4"/>`; }
  const y0=zOnly?g.yz(0):Y&&c!=null?Y(c):null;
  if(y0!=null&&!self) h+=`<line x1="${g.bx}" y1="${f(y0)}" x2="${x1}" y2="${f(y0)}" stroke="#7d7a7c" stroke-width="1.3"/>`;
  /* 기준 값들: 순서대로 왼쪽에(블록 · 모터) */
  const rn=refs.length; if(Y) refs.forEach((v,i)=>{ const x=rn>1?g.d0+(g.d1-g.d0)*i/(rn-1):(g.d0+g.d1)/2;
    h+=`<circle cx="${f(x)}" cy="${f(Y(v))}" r="3.2" fill="${dotC}" stroke="#fff" stroke-width="1"/>`; });
  /* 이 녹음의 단위들: 시간 순서대로. 자리는 다 들었을 때의 개수로 나눠 두어 듣는 동안 점이 밀리지 않는다 */
  const xa=self?g.o0:g.t0, xb=self?g.o1:(fin(o.cmp)?g.W*0.80:g.t1), nx=Math.max(1,(a.n||1)-1), px=i=>xa+(xb-xa)*Math.min(1,i/nx), rr=a.n>24?1.8:2.5;
  if(!a.dots.length&&o.hist&&o.hist.length){          /* 첫 10초가 차기 전: 1초마다의 값이 지나온 자취. 값이 없던 1초에서 끊고, 끝 점은 지금 값이 있을 때만 */
    const px1=i=>xa+(xb-xa)*Math.min(1,i/9), segs=[[]];
    o.hist.forEach((p,i)=>{ const y=yOf(p.v,p.z); if(y!=null) segs[segs.length-1].push([px1(i),y]); else if(segs[segs.length-1].length) segs.push([]); });
    for(const s of segs) if(s.length>1) h+=`<polyline points="${s.map(p=>f(p[0])+","+f(p[1])).join(" ")}" fill="none" stroke="#2a6fb0" stroke-width="1.5" stroke-linejoin="round" stroke-opacity=".7"/>`;
    const n=o.hist.length-1, e=o.hist[n], ye=yOf(e.v,e.z); if(ye!=null) h+=`<circle cx="${f(px1(n))}" cy="${f(ye)}" r="2.8" fill="#2a6fb0"/>`; }
  a.dots.forEach((d,i)=>{ const y=yOf(d.v,d.z); if(y==null) return;
    h+=d.ok?`<circle cx="${f(px(i))}" cy="${f(y)}" r="${rr}" fill="${ink}" fill-opacity=".62"/>`:`<circle cx="${f(px(i))}" cy="${f(y)}" r="${rr}" fill="#fff" stroke="#9e9b9d" stroke-width="1.3"/>`; });
  /* 막대(기준의 가운데 → 이 녹음의 가운데값). 기준이 없으면 가운데값 자리의 굵은 줄 */
  const yv=yOf(a.value,a.z), showBar=yv!=null&&a.valid!==false&&(a.value!=null||zOnly)&&!(liveView()&&!a.dots.length);
  if(showBar&&self) h+=`<line x1="${f(g.o0-4)}" y1="${f(yv)}" x2="${f(g.o1+4)}" y2="${f(yv)}" stroke="${ink}" stroke-width="2.6" stroke-linecap="round"/>`;
  else if(showBar&&y0!=null){
    const up=yv<=y0, hh=Math.max(4,Math.abs(yv-y0)), t=up?y0-hh:y0, cx=g.barX+g.barW/2, z=band?(a.value-c)/a.spread:zOnly?a.z:null;
    h+=`<rect x="${f(g.barX)}" y="${f(t)}" width="${f(g.barW)}" height="${f(hh)}" rx="3" fill="${ink}"/>`;
    if(z!=null&&z>5) h+=`<path d="M${f(cx-6)},6 L${f(cx)},0 L${f(cx+6)},6" fill="none" stroke="${ink}" stroke-width="2"/>`;
    if(z!=null&&z<-3) h+=`<path d="M${f(cx-6)},${g.H-6} L${f(cx)},${g.H} L${f(cx+6)},${g.H-6}" fill="none" stroke="${ink}" stroke-width="2"/>`;
    if(a.out) h+=`<rect x="${f(g.barX-5)}" y="${f(Math.max(1,t-5))}" width="${f(g.barW+10)}" height="${f(Math.min(hh+10,g.H-Math.max(1,t-5)-1))}" rx="5" fill="none" stroke="#333132" stroke-width="2"/>`;
  }
  /* 견주는 녹음(스펙트로그램 탭에서 고른 것)의 값: 빈 막대 */
  if(fin(o.cmp)&&y0!=null&&Y){ const yc=Y(+o.cmp), hh=Math.max(4,Math.abs(yc-y0)), bw=g.barW*0.8;
    h+=`<rect x="${f(g.W*0.9-bw/2)}" y="${f(Math.min(yc,y0))}" width="${f(bw)}" height="${f(hh)}" rx="3" fill="none" stroke="${o.cmpCol}" stroke-width="2" stroke-dasharray="4 3"/>`; }
  /* 지금 소리 1초: 막대 자리를 가로지르는 파란 줄 */
  if(o.live){ const y=yOf(o.live.v,o.live.z); if(y!=null){ const xm=self?(g.o0+g.o1)/2:g.barX+g.barW/2, hw=self?(g.o1-g.o0)/2+5:g.barW/2+6;
    h+=`<line x1="${f(xm-hw)}" y1="${f(y)}" x2="${f(xm+hw)}" y2="${f(y)}" stroke="#2a6fb0" stroke-width="3" stroke-linecap="round"/>`; } }
  return h+"</svg>";
}
/* 스펙트로그램에서 고른 비교 녹음(닮은 정상 · 닮은 견본)의 5축 값. 한 대 기준의 '기준 녹음' 은 가운데 실선이 곧 그 값이라 따로 그리지 않는다 */
function cmpInfo(st){
  const r=S.result; if(liveView()||!r||!r.nearest||S.tab==="a"||S.tab==="d") return null;
  const id=tabSrcId(st,S.tab), normal=S.tab==="b"&&st!=="faults"; if(!id||(oneRef(st)&&normal)) return null;
  const ok=S.cmp&&S.cmp.id===id&&S.cmp.data;
  return {id,fault:!normal,label:labelOf(id),axes:ok?axByKey(S.cmp.data.axes):null};
}
const MK={
  bar:'<span class="mk" style="width:9px;height:12px;border-radius:2px;background:#1f1d1e"></span>',
  med:'<span class="mk" style="width:16px;height:0;border-top:2.6px solid #1f1d1e;border-radius:2px"></span>',
  wdot:'<svg class="mk" width="18" height="10" viewBox="0 0 18 10" aria-hidden="true"><g fill="#1f1d1e" fill-opacity=".62"><circle cx="2.5" cy="6" r="2.3"/><circle cx="9" cy="3.5" r="2.3"/><circle cx="15.5" cy="5.5" r="2.3"/></g></svg>',
  skip:'<span class="mk" style="width:8px;height:8px;border-radius:50%;border:1.5px solid #9e9b9d;background:#fff"></span>',
  now:'<span class="mk" style="width:14px;height:0;border-top:3px solid #2a6fb0;border-radius:2px"></span>',
  dot:'<span class="mk" style="width:7px;height:7px;border-radius:50%;background:#5f5c5e"></span>',
  fdot:'<span class="mk" style="width:7px;height:7px;border-radius:50%;background:#c2570c"></span>',
  zero:'<span class="mk" style="width:16px;height:0;border-top:1.5px solid #7d7a7c"></span>',
  band:'<span class="mk" style="width:14px;height:10px;border-radius:3px;background:#ebe9ea"></span>',
  fband:'<span class="mk" style="width:14px;height:10px;border-radius:3px;background:#f6e4d6"></span>',
  margin:'<span class="mk" style="width:16px;height:0;border-top:1.5px dashed #9e9b9d"></span>',
  ov:'<svg class="mk" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><rect x="1.5" y="1.5" width="8" height="9" rx="2" fill="none" stroke="#625f62" stroke-width="1.8" stroke-dasharray="3 2"/></svg>',
  ovf:'<svg class="mk" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><rect x="1.5" y="1.5" width="8" height="9" rx="2" fill="none" stroke="#c2570c" stroke-width="1.8" stroke-dasharray="3 2"/></svg>',
  normal:'<span class="mk" style="width:9px;height:9px;border-radius:50%;background:#5f5c5e"></span>',
  block:'<span class="mk" style="width:7px;height:7px;border-radius:50%;background:#8a8789"></span>',
  fault:'<span class="mk" style="width:10px;height:10px;border-radius:50%;background:#c2570c"></span>',
  star:'<span class="mk" style="font-size:13px;line-height:1;color:#1f1d1e">★</span>',
  trail:'<svg class="mk" width="16" height="10" viewBox="0 0 16 10" aria-hidden="true"><g fill="#1f1d1e" fill-opacity=".34"><circle cx="2.5" cy="6.5" r="2"/><circle cx="8" cy="3.5" r="2"/><circle cx="13.5" cy="6" r="2"/></g></svg>',
  diaIn:'<span class="mk" style="width:9px;height:9px;transform:rotate(45deg);border:2.5px solid #00796b;background:#fff"></span>',
  diaOut:'<span class="mk" style="width:9px;height:9px;transform:rotate(45deg);border:2.5px solid #b24a05;background:#fff"></span>',
  ring:'<span class="mk" style="width:11px;height:11px;border-radius:50%;border:2.2px solid #00a884;background:rgba(0,168,132,.07)"></span>',
};
const legItem=(mk,tx)=>`<span>${mk}${esc(tx)}</span>`;
/* 축 한 칸의 설명(마우스를 올리면): 이 축이 무엇을 재는지 · 그림을 읽는 법 · 아래 숫자가 무엇인지. 쉬운 말로만 쓴다. */
function axTip(key,a,st,vt,kind){
  const what=key!=="loud"?L("axTip_"+key):a&&a.aux&&a.aux.mode==="dbfs"?L("axTip_loudAbs"):L(st==="faults"?"axTip_loudF":"axTip_loud");
  return L("axName_"+key)+" — "+what+"\n"+L("axTipHow_"+kind)+(vt?"\n"+L("axTipVal")(vt):"");
}
/* 기준 쪽 한 줄: 띠(기준이 있던 범위)의 숫자. 범위 숫자와 단위는 한 덩어리로(줄바꿈 없는 공백 · word joiner) — 좁은 칸에서 단위나
   뒤 숫자만 다음 줄로 떨어지지 않게. 줄은 이름과 숫자 사이에서만 바뀐다. */
function axRange(a,st){
  const key=a.key, rg=(lo,hi)=>`${axNum(key,lo,a)}\u00a0–\u2060\u00a0${axNum(key,hi,a)}\u00a0${axUnit(key,a)}`, refs=(a.ref||[]).filter(fin).map(Number);
  if(st==="s0"){ const v=a.dots.filter(d=>d.v!=null).map(d=>d.v); return v.length>1?L("rgSelf")(rg(Math.min(...v),Math.max(...v))):v.length?L("rgSelf")(axFmt(key,v[0],a)):""; }
  if(hasBand(a)) return L("rg_"+st)(rg(a.band[0],a.band[1]));
  if(st==="faults"&&refs.length) return L("rg_faults")(refs.length>1?rg(Math.min(...refs),Math.max(...refs)):axFmt(key,refs[0],a));      /* 견본은 기준이 아니다 */
  if(!refs.length) return isRefState(st)&&!fin(a.center)?"":L("rgNone");
  return L("rgFew")(refs.length>1?rg(Math.min(...refs),Math.max(...refs)):axFmt(key,refs[0],a));
}
function axSkeleton(el){
  if(el.dataset.ready) return;
  const row=(t,c,p)=>[0,1,2,3,4].map(i=>`<${t} class="${c}" id="${p}${i}"></${t}>`).join("");
  el.innerHTML=`<div class="axhead"><b id="axT"></b><span class="note" id="axNote"></span><span class="chips" id="axChips"></span></div>`+
    `<div class="axgrid">${row("div","axn","axN")}${row("span","axs","axS")}${row("div","axplot","axP")}${row("span","axv","axV")}${row("span","axr","axR")}</div><div class="axleg" id="axLeg"></div>`;
  el.dataset.ready="1";
}
/* '점선 밖' 표시의 글자. 다섯 이름 옆에 모두 들어가면 그대로, 하나라도 안 들어가면 다섯 칸 다 짧은 '밖' — 표시가 생기고 없어질 때
   이름 줄이 두 줄이 되어 그림이 움직이는 일이 없고, 한 줄에 두 가지 표시가 섞이지 않는다 */
const outTagOf=w=>L(AXES.every(k=>labW(L("axName_"+k),13)*0.98+8+labW(L("outTag"),11)+18<=w)?"outTag":"outTagS");
function renderAxes(st){
  const el=$("axPanel"); if(!el) return;
  axSkeleton(el);
  const r=S.result, lv=liveView(), live=lv&&S.live&&S.phase==="listening", v=curVariant(), lab=r&&r.rec?r.rec.label:"";
  const list=axesView(st), again=!lv&&!!(r&&r.pending), any=lv||!!(r&&r.rec&&!again), nw=list.length?Math.max(...list.map(a=>a.dots.length)):0, cmp=cmpInfo(st);
  const idle=!any?refAxes():null, banded=AXES.some((k,i)=>hasBand(idle?idle[k]:list[i]));      /* 띠는 기준이 넷부터 생긴다(엔진) — 판정 전이라도 있으면 그린다 */
  const kind=isRefState(st)?"bar":st==="faults"?"faults":st==="diff"?(banded?"diffB":"diff"):"self";
  const refDots=()=>legItem(MK.dot,oneRef(st)?L("lgRefB")(nBlock()):L("lgRefM")(nMotor()));      /* 한 대 기준의 점은 그 모터의 10초들이다 */
  /* 머리줄: 이름 · 상태 칩 · 설명 한 줄 */
  setText($("axT"),L("axHead"));
  setText($("axNote"),!any?L(again?"tagAgain":"axNoteWait"):L("axNote_"+kind));
  let chip="";
  if(lv) chip=`<span class="chip live"><i></i>${esc(nw?L("chipLiveN")(nw):L("chipLive"))}</span>`;
  else if(any) chip=v?`<span class="chip try">${ICON.try}${esc(L("chipTry")(lab,sg(v.db,0)+" dB"))}</span>`
                         :`<span class="chip">${esc(L("chipSum")(lab,list[0].n||0))}</span>`;
  setHtml($("axChips"),chip);
  const g=axGeomOf(), outTag=outTagOf(g.W);
  list.forEach((a,k)=>{
    /* 첫 녹음 전: 빈 칸 다섯을 그려 둔다. 적용된 기준이 있으면 그 자리(점 · 띠 · 점선)까지 — 듣기 시작하면 그 위에 값이 얹힌다 */
    if(idle) a=Object.assign({},idle[a.key]||{},{key:a.key,value:null,valid:false,out:false,dots:[],n:1});
    const key=a.key, lval=live?{v:S.live.valid[k]!==false&&fin(S.live.values[k])?+S.live.values[k]:null,z:S.live.valid[k]!==false&&fin(S.live.z[k])?+S.live.z[k]:null}:null;
    /* 숫자 줄: 단위가 하나라도 있으면 가운데값(검정), 아직 없으면 지금 1초의 값(파랑 — 파란 줄과 같은 것) */
    const early=lv&&!a.dots.length, val=early?(lval?lval.v:null):a.value, ok=early?true:a.valid!==false&&fin(val);
    const vt=!any?(again?"–":""):!ok?(key==="wobble"&&!a.dots.some(d=>d.v!=null)?L("noTrack"):"–"):axFmt(key,val,a), tip=any?axTip(key,a,st,ok&&fin(val)?vt:"",kind):L("axName_"+key)+" — "+L("axTip_"+(key==="loud"?"loudAbs":key));
    setHtml($("axN"+k),`<b>${esc(L("axName_"+key))}</b>${a.out&&!early?`<span class="outtag">${esc(outTag)}</span>`:""}`);
    setText($("axS"+k),axSub(key,a,st));
    const c=cmp&&cmp.axes&&cmp.axes[key]&&fin(cmp.axes[key].value)?+cmp.axes[key].value:null;
    setHtml($("axP"+k),axSvg(a,{st,live:lval,hist:lv?S.liveHist[k]:null,cmp:c,cmpCol:cmp&&cmp.fault?"#c2570c":"#625f62",aria:L("axName_"+key)+" "+(vt||L("axNoteWait"))},g));
    setText($("axV"+k),vt); setCls($("axV"+k),"axv"+(early&&ok&&fin(val)?" now":ok&&fin(val)?"":" dim"));
    setText($("axR"+k),any||(st!=="s0"&&fin(a.center))?axRange(a,st):"");
    for(const p of ["axN","axS","axP","axV","axR"]) setAttr($(p+k),"title",tip);
  });
  /* 범례 — 맨 앞은 읽는 법 한 줄(가운데 실선 · 위아래 · 막대 길이에 단위가 없다는 것 · 아래 숫자가 잰 값이라는 것), 그 뒤는 표식 */
  let leg="";
  if(any||again){      /* 다시 계산하는 동안에도 같은 범례를 둔다 — 줄 수가 바뀌어 그림이 움직이지 않게 */
    const it=[`<span class="how">${kind==="self"?MK.med:MK.zero}${esc(L("lgHow_"+kind))}</span>`];
    if(kind!=="self") it.push(legItem(MK.bar,L(v?"lgBarMix":"lgBar")));
    it.push(legItem(MK.wdot,L("lgWdot")));
    if(list.some(a=>a.dots.some(d=>!d.ok))) it.push(legItem(MK.skip,L("lgSkip")));
    if(kind==="bar"){ it.push(refDots(),legItem(MK.band,L("lgBand")),legItem(MK.margin,L("lgMargin")(outTag))); }
    else if(kind==="faults"){ it.push(legItem(MK.fdot,L("lgRefF"))); if(banded) it.push(legItem(MK.fband,L("lgBandF"))); }
    else if(st==="diff"){ it.push(refDots()); if(banded) it.push(legItem(MK.band,L("lgBand"))); }
    if(lv) it.push(legItem(MK.now,L("lgNow")));
    if(cmp) it.push(legItem(cmp.fault?MK.ovf:MK.ov,L("lgCmp")(cmp.label)));
    leg=it.join("");
  }else if(AXES.some(x=>idle[x]&&fin(idle[x].center)))       /* 첫 녹음 전, 기준의 자리만 보일 때 */
    leg=(kind==="bar"?[refDots(),legItem(MK.band,L("lgBand")),legItem(MK.margin,L("lgMargin")(outTag))]
        :kind==="faults"?[legItem(MK.fdot,L("lgRefF"))].concat(banded?[legItem(MK.fband,L("lgBandF"))]:[]):[refDots()].concat(banded?[legItem(MK.band,L("lgBand"))]:[])).join("");
  setHtml($("axLeg"),leg);
  watchAxes();
}
/* 칸 크기(다섯 칸이 같은 줄 · 같은 폭)를 재서 그 크기로 그린다 — 화면 크기에 따라 칸이 바뀌어도 점이 찌그러지지 않는다.
   칸 크기가 바뀌면(창 크기 · 옆 카드의 글자 줄 수) 다시 그린다. 그림은 칸 안에 절대 위치라 칸 크기를 바꾸지 않는다. */
let AX_SIZE=null, AX_RO=null, AX_PEND=false;
function axGeomOf(){
  const p=$("axP0"), b=p?p.getBoundingClientRect():null, ok=b&&b.width>=2&&b.height>=2;
  AX_SIZE=ok?[b.width,b.height]:null;
  return axGeom(ok?b.width:120,ok?b.height:100);
}
function watchAxes(){
  if(AX_RO||typeof ResizeObserver==="undefined") return;
  AX_RO=new ResizeObserver(()=>{
    if(AX_PEND) return; AX_PEND=true;
    requestAnimationFrame(()=>{ AX_PEND=false;
      const p=$("axP0"); if(!p) return; const b=p.getBoundingClientRect(); if(b.width<2||b.height<2) return;
      if(AX_SIZE&&Math.abs(b.width-AX_SIZE[0])<1.5&&Math.abs(b.height-AX_SIZE[1])<1.5) return;
      try{ renderAxes(demoState()); }catch(e){ console.error("[page] axes redraw failed",e); }
    });
  });
  AX_RO.observe($("axPanel"));
}

/* ── 스펙트로그램 카드 ─────────────────────────────────────── */
function tabSrcId(st,tab){
  const n=S.result&&S.result.nearest; if(!n) return null;      /* 보류면 비어 있을 수 있다(null · [] · 값이 모두 null) — 그러면 그 탭을 만들지 않는다 */
  if(tab==="b") return (st==="faults"?n.sample:n.normal)||null;
  return tab==="c"?n.sample||null:null;
}
/* 견주는 것이 모터 한 대의 기준 녹음뿐인가(한 대 기준 · 아직 60초가 안 된 한 대) — '닮은 정상' 이 아니라 '기준 녹음' 이라고 부른다 */
const oneRef=st=>st==="base"||(st==="diff"&&nMotor()===1);
function specTabs(st){
  const r=S.result; if(!r||!r.rec) return [];
  const me=r.rec.id, b=tabSrcId(st,"b"), c=tabSrcId(st,"c"), T=[{k:"a",t:L("tabMotor")(r.rec.label)}];
  if(st==="faults"){ if(b&&b!==me) T.push({k:"b",t:L("tabNearRec")(labelOf(b))}); T.push({k:"d",t:L("tabDiff"),lock:true}); return T; }
  if(st==="s0"){ T.push({k:"d",t:L("tabDiff"),lock:true}); return T; }
  if(b&&b!==me) T.push({k:"b",t:L(oneRef(st)?"tabRef":"tabNearN")(labelOf(b))});
  if(c&&c!==me) T.push({k:"c",t:L("tabNearF")(labelOf(c))});
  T.push({k:"d",t:L("tabDiff")});
  return T;
}
/* 글 틀(fn(a, b) → '닮은 쌍 · a ↔ b')에 두 소리 이름을 .np 로 넣는다 — 재생하는 동안 지금 나는 쪽이 채워진다(audio.js npApply) */
function npHtml(fn,a,b){
  return esc(fn("\u0001","\u0002")).replace("\u0001",`<span class="np" data-k="0">${esc(a)}</span>`)
                                     .replace("\u0002",`<span class="np" data-k="1">${esc(b)}</span>`);
}
/* 듣기 단추 둘.
   wholeInfo = 지금 보는 녹음을 처음부터 끝까지(셋업 칩의 '듣기' 와 같은 소리). 감도 시연을 고른 동안에는 '원래 녹음'.
   listenInfo = 번갈아 듣기(A/B · 대역 A/B · 가장 닮은 녹음과) 또는 섞은 소리. 없으면 null.
   np = 그 소리가 무엇인지 — 재생하는 동안 지금 들리는 쪽 · 지금 자리를 표시한다. */
function wholeInfo(){
  const r=S.result; if(liveView()||!r||!r.rec||!r.audio) return null;
  return {url:r.audio, text:curVariant()?L("lsOrig"):L("lsWhole"), tip:L("lsWholeTip")(r.rec.label,nf(r.rec.dur_s,0)), np:{kind:"whole",rec:r.rec.id}};
}
function listenInfo(st){
  const r=S.result; if(liveView()||!r||!r.rec) return null;
  const v=curVariant(), me=r.rec.label, part=ns(abPlan().part);
  /* 섞은 소리는 적용본과 상관없지만 주소에 applied_rev 를 넣어 브라우저가 받아 둔 옛 소리를 다시 틀지 않게 한다(서버는 무시한다) */
  if(v){ const rev=r.applied_rev!=null?r.applied_rev:S.appliedRev;
    return {url:`/rec/${encodeURIComponent(r.rec.id)}/inject.wav?db=${encodeURIComponent(v.db)}&rev=${encodeURIComponent(rev)}`,
            text:L("lsInj")(sg(v.db,0)+" dB"), np:{kind:"whole",rec:r.rec.id}}; }
  if(!r.ab) return null;
  /* 번갈아 나는 둘째 소리 = 주소의 ref(가장 닮은 기준 녹음, 불량만이면 가장 닮은 견본) */
  const m=/[?&]ref=([^&]+)/.exec(r.ab), n=r.nearest||{}; let ref=st==="faults"?n.sample:n.normal;
  if(m){ try{ ref=decodeURIComponent(m[1]); }catch(_){ ref=m[1]; } }
  if(!ref) return null;                    /* 견줄 녹음이 없다 — 쓸 단위가 하나도 없는 보류에는 가장 닮은 기준도 없다(nearest 가 빔) */
  const o=labelOf(ref), np={kind:"ab",labs:[me,o],ids:[r.rec.id,ref]}, b=r.box;
  if(st==="faults") return {url:r.ab, html:npHtml(L("lsAlt"),me,o), text:L("lsAlt")(me,o), tip:L("lsAbTip")(me,o,part), np};
  const band=b&&fin(b.f_lo)&&fin(b.f_hi)?(r.ab_band||(/[?&]lo=/.test(r.ab)?r.ab:r.ab+(r.ab.indexOf("?")<0?"?":"&")+"lo="+encodeURIComponent(b.f_lo)+"&hi="+encodeURIComponent(b.f_hi))):null;
  if(band){ const bt=fmtBand(b.f_lo,b.f_hi); np.note=L("npBand")(bt);
    return {url:band, text:L("lsAbBand")(bt), tip:L("lsAbTip")(me,o,part)+" "+L("lsAbBandTip")(bt), np}; }
  return {url:r.ab, text:L("lsAbAll")(o), tip:L("lsAbTip")(me,o,part), np};
}
/* 탭 줄이 좁아 듣기 단추 둘이 다음 줄로 넘어가면(탭 넷 · 좁은 창 · 긴 글자) '녹음 듣기' 단추를 아이콘만 남긴다 — 줄 하나를 아껴 한 화면에
   들어가게 한다(이름은 title · aria-label 에 그대로 있다). 창 크기가 바뀌면 다시 잰다(core.js 의 resize). */
function fitTools(){
  const seg=$("specSeg"), lb=document.querySelector("#specCard .lbtns"); if(!seg||!lb) return;
  lb.classList.remove("tight");
  if(lb.offsetTop>seg.offsetTop+4) lb.classList.add("tight");
}
function paintListen(b,li){
  setHidden(b,!li);
  if(!li) return;
  setHtml(b,PICO+`<span>${li.html||esc(li.text)}</span>`); b.dataset.url=li.url; setAttr(b,"title",li.tip||""); setAttr(b,"aria-label",li.text||"");
  /* 이 단추가 낸 소리일 때만 '재생 중' — 쌍 듣기가 같은 주소(전체 대역 A/B)를 틀고 있어도 이 단추가 켜지지 않게 */
  b.classList.toggle("playing",isPlaying(li.url)&&AEL_BTN===b);
}
/* 차이 지도에서 기준과 다른 칸 수 */
function diffCount(d){
  if(!d) return 0;
  if(d._n!=null) return d._n;
  let n=0;
  if(Array.isArray(d.flag)) for(const row of d.flag) if(Array.isArray(row)) for(const v of row) if(fin(v)&&+v!==0) n++;
  Object.defineProperty(d,"_n",{value:n,enumerable:false,writable:true});
  return n;
}
/* '다른 부분' 의 시간 구간(초) — 엔진이 초로 준다(t_lo_s · t_hi_s). 없으면 단위 번호에서 센다 */
function boxSpan(box){
  const a=ANA(), lo=fin(box.t_lo_s)?+box.t_lo_s:fin(box.win_lo)?box.win_lo*a.hop_s:0, hi=fin(box.t_hi_s)?+box.t_hi_s:fin(box.win_hi)?box.win_hi*a.hop_s+a.win_s:lo+a.win_s;
  return [lo,hi];
}
function boxFrac(box,disp,rec){
  if(!box||!disp||!fin(box.f_lo)||!fin(box.f_hi)) return null;
  const dur=Math.max(0.1,fin(disp.dur_s)?+disp.dur_s:rec&&fin(rec.dur_s)?+rec.dur_s:(disp.cols|0)*(disp.hop_s||0.01)), [ta,tb]=boxSpan(box);
  const flo=disp.f_lo||50, fhi=disp.f_hi||12000, lf=f=>Math.log(clamp(f,flo,fhi)/flo)/Math.log(fhi/flo);
  let y0=1-lf(+box.f_hi), y1=1-lf(+box.f_lo);
  if(y1-y0<0.04){ const m=(y0+y1)/2; y0=m-0.02; y1=m+0.02; }
  return {x0:clamp(ta/dur,0,1),x1:clamp(tb/dur,0,1),y0:clamp(y0,0,1),y1:clamp(y1,0,1)};
}
/* 고른 섞은 소리를 엔진이 보류했나(키우다 소리가 잘린 것 등) — 보류면 까닭(말), 아니면 null. 보류한 소리에는 다른 칸 · 상자가 늘 비어 있다:
   '다른 곳이 없다' 가 아니라 '고르지 않았다' 다 */
const mixHold=v=>v&&(v.kind==="hold"||v.hold)?L("flag_"+(STR.ko["flag_"+v.hold]!==undefined?v.hold:"error")):null;
/* 스펙트로그램 탭이 지금 보이는 녹음(이 모터 · 견주는 녹음)의 표시 묶음. 견주는 녹음을 아직 받지 못했으면 null */
function shownDisp(st){
  if(S.tab==="a") return curDisp();
  const id=tabSrcId(st,S.tab); return S.cmp&&S.cmp.id===id&&S.cmp.data?S.cmp.data.disp||null:null;
}
function renderSpecCard(st){
  const r=S.result, lv=liveView(), seg=$("specSeg"), v=curVariant(), mh=mixHold(v);
  const tabs=lv?[]:specTabs(st);
  if(!lv&&!tabs.some(t=>t.k===S.tab&&!t.lock)) S.tab="a";
  setCls(seg,lv||!r?"seg live":"seg");
  setHtml(seg,lv||!r?`<button class="on" disabled>${esc(lv?L("tabLive"):L("tabNone"))}</button>`:
    tabs.map(t=>t.lock?`<button disabled title="${esc(L("tabLocked")(t.t))}" aria-label="${esc(L("tabLocked")(t.t))}">${ICON.lock}${esc(t.t)}</button>`
      :`<button class="${S.tab===t.k?"on":""}" aria-pressed="${S.tab===t.k}" data-act="tab" data-v="${t.k}">${esc(t.t)}</button>`).join(""));
  paintListen($("bWhole"),wholeInfo());
  paintListen($("bListen"),listenInfo(st));
  fitTools();
  const tab=lv?"a":S.tab;
  /* '다른 부분' 상자 — 스펙트로그램 위의 자리(초 · 주파수)와 dB 글자 */
  const box=curBox(), disp=curDisp(), bf=(!lv&&r&&tab==="a")?boxFrac(box,disp,r.rec):null;
  const sb=$("sBox"), sl=$("sLab");
  if(bf){
    Object.assign(sb.style,{left:(bf.x0*100)+"%",width:((bf.x1-bf.x0)*100)+"%",top:(bf.y0*100)+"%",height:((bf.y1-bf.y0)*100)+"%"});
    const band=fmtBand(box.f_lo,box.f_hi);
    /* 상자의 dB 는 늘 그 상자에서 잰 차이(box.mean_db)다 — 섞은 소리를 골라도. 키운 양(+3 dB)은 키운 대역(3–7 kHz)의 것이라
       오른쪽 주파수 눈금에 따로 표시한다(아래 fAxis 의 막대) */
    setText(sl,L(oneRef(st)?"boxDiffB":"boxDiff")(band,sg(box.mean_db,1)+" dB"));
    /* 글자 상자는 스펙트로그램 안에만 둔다. 가로: 상자 가운데에 맞추되 자기 폭의 그만큼을 왼쪽으로 당겨 양 끝을 넘지 않게.
       세로: 상자 아래(또는 위)에 놓되 끝에서 28px 안쪽까지만. */
    const below=bf.y1<0.8, X=((bf.x0+bf.x1)*50).toFixed(1);
    Object.assign(sl.style,{left:X+"%",transform:`translateX(-${X}%)`,
      top:below?`min(calc(${(bf.y1*100).toFixed(1)}% + 8px), calc(100% - 28px))`:"",
      bottom:below?"":`min(calc(${((1-bf.y0)*100).toFixed(1)}% + 8px), calc(100% - 28px))`});
  }
  setHidden(sb,!bf); setHidden(sl,!bf);
  /* 탭 데이터 상태 문구. '차이만' 에 칠한 칸이 하나도 없으면 빈 격자만 남아 고장처럼 보인다 — 그림 안에 '3 dB 넘게 다른 칸이 없다' 를
     또렷이 적는다(이 지도가 아는 것은 거기까지다: 더 작은 차이로 판정이 '다르다' 일 수 있다). 차이 지도 자체가 없을 때는 그 사실을. */
  const sm=$("specMsg"); let msg="", say="";
  if(!lv&&!r) msg=L("specEmpty");
  else if(tab==="b"||tab==="c"){ const id=tabSrcId(st,tab); if(!(S.cmp&&S.cmp.id===id&&S.cmp.data)) msg=S.cmp&&S.cmp.err?L("recGone"):L("loading"); }
  else if(tab==="d"){ const d=curDiff();
    if(!d||!(d.rows|0)||!(d.cols|0)) msg=L("noDiff");
    else if(!diffCount(d)){ const k=v?null:verdictNow(), M=nf(diffMargin(),0), held=!v&&heldNow(); say=!held&&(k==="in"||k==="none")?"check":"info";
      msg=mh?L("diffNoneMix")(mh):k==="hold"?L("diffNoneHold"):held?L("diffNoneUse"):k==="out"?L("diffNoneOut")(M):L(oneRef(st)?"diffNoneB":"diffNone")(M); } }
  setCls(sm,"smsg"+(say?" say":tab==="d"?" dark":""));
  setHtml(sm,say?`<span>${ICON[say]}<span>${esc(msg)}</span></span>`:esc(msg));
  setHidden(sm,!msg);
  $("spec").parentElement.classList.toggle("paper",tab==="d"&&diffGrid());      /* 차이 지도는 흰 바탕 — 둥근 모서리에 스펙트로그램의 짙은 바탕이 비치지 않게 */
  setText($("specCap"),specCaption(st,lv));
  /* 가로 · 세로의 숫자는 지금 보이는 녹음의 것이다 — 견주는 녹음은 길이가 다르다(한 대 기준 60초와 방금 들은 30초) */
  const dd=dispOf(), other=tab==="b"||tab==="c", sd=lv||tab==="d"?null:shownDisp(st), flo=sd&&sd.f_lo||dd.f_lo||50, fhi=sd&&sd.f_hi||dd.f_hi||12000;
  const dur=lv||!r||!r.rec?nf(spanS(),0):!other?nf(r.rec.dur_s,0):sd?nf(fin(sd.dur_s)?sd.dur_s:(sd.cols|0)*(sd.hop_s||0.01),0):null;
  if(tab==="d"){
    const d=curDiff();
    /* 다른 칸 수를 맨 앞에 — 좁은 창에서는 이 줄이 한 줄로 잘리는데(.foot), 그때 뒤쪽(격자 설명)이 잘리고 개수는 남는다 */
    setText($("specAxis"),d?((v?!mh:!heldNow())?L("axDiffN")(diffCount(d),nf(diffMargin(),0))+" · ":"")+L("axDiff")(d.cols|0,d.rows|0,ns(ANA().win_s)):"");
    setHtml($("specLegend"),`<span class="leg"><span class="sw" style="background:#2f5d8a"></span>${esc(L("lgLess"))}`+
      `<span class="sw" style="background:#efedee"></span>${esc(L("lgWithin")(nf(diffMargin(),0)))}<span class="sw" style="background:#b24a05"></span>${esc(L("lgMore"))}</span>`);
  }else{
    setText($("specAxis"),dur==null?"":L("axSpec")(dur,fmtHz(flo),fmtHz(fhi)));
    setHtml($("specLegend"),`<span class="leg">${esc(L("weak"))}<span class="grad"></span>${esc(L("strong"))}</span>`);
  }
  setText($("specMeta"),dur==null?"":other?L("specMetaRec")(labelOf(tabSrcId(st,tab)),dur):L("specMeta")(dur));
  /* 오른쪽 주파수 눈금 (파형 칸과 폭을 맞추느라 생긴 오른쪽 자리를 쓴다). 5k · 1k · 200 은 보조 눈금 — 스펙트로그램이
     낮게 그려지는 화면에서는 CSS 가 빼서 글자끼리 겹치지 않게 한다(index.html .fax). 차이 지도는 아래 시각 줄만큼 짧다(tb) */
  const lf=f=>Math.log(f/flo)/Math.log(fhi/flo), MINOR={5000:1,1000:1,200:1};
  setCls($("fAxis"),"tright fax"+(tab==="d"&&diffGrid()?" cut":""));
  /* 섞은 소리를 고르면 키운 대역(엔진 variants.band, 3–7 kHz)에 막대와 키운 양을 단다 — 녹음 전체에서 그 대역을 키웠다 */
  const ib=v&&!lv&&(tab==="a"||tab==="d")?injBand():null, cl=f=>Math.min(fhi,Math.max(flo,+f));
  const inj=ib&&fin(ib[0])&&fin(ib[1])?(()=>{ const y0=1-lf(cl(ib[1])), y1=1-lf(cl(ib[0])), tip=esc(L("injTip")(fmtBand(ib[0],ib[1]),sg(v.db,0)+" dB"));
    return `<i class="inj" style="--y0:${y0.toFixed(3)};--y1:${y1.toFixed(3)}" title="${tip}"></i><b class="injt" style="--y:${((y0+y1)/2).toFixed(3)}" title="${tip}">${esc(sg(v.db,0)+" dB")}</b>`; })():"";
  setHtml($("fAxis"),[10000,5000,2000,1000,500,200,100].filter(f=>f>flo*1.05&&f<fhi*0.97)
    .map(f=>`<span${MINOR[f]?' class="minor"':""} style="--y:${(1-lf(f)).toFixed(3)}">${f>=1000?f/1000+"k":f}</span>`).join("")+inj);
}
const diffGrid=()=>{ const d=curDiff(); return !!(d&&(d.rows|0)&&(d.cols|0)); };
function specCaption(st,lv){
  const r=S.result;
  if(lv) return L("capSpecLive");
  if(!r||!r.rec) return L("capSpecIdle");
  const lab=r.rec.label, box=curBox(), v=curVariant(), M=nf(diffMargin(),0), base=oneRef(st), ib=injBand(), mh=mixHold(v);
  if(mh&&(S.tab==="a"||S.tab==="d")) return L("capInjHold")(lab,fmtBand(ib[0],ib[1]),sg(v.db,0)+" dB",mh);
  if(S.tab==="d"){ const d=curDiff(); if(!d) return L("noDiff");
    let t=diffCount(d)?L(base?"capDiffB":"capDiff")(M):!curVariant()&&heldNow()?L("capDiffHold"):L(base?"capDiffNoneB":"capDiffNone")(M);
    if(st==="diff"&&!heldNow()) t+=" "+L("capDiffFew")(nMotor()); return t; }
  if(S.tab==="b"||S.tab==="c"){
    const o=labelOf(tabSrcId(st,S.tab));
    if(st==="faults") return L("capNearRec")(lab,o);
    if(S.tab==="c") return L("capNearF")(lab,o);
    return (base?L("capRef")(o):L("capNearN")(lab,o))+(box&&box.sign>0?" "+L("capNearNbox")(lab,fmtBand(box.f_lo,box.f_hi),o):"");
  }
  if(v) return L("capInj")(lab,fmtBand(ib[0],ib[1]),sg(v.db,0)+" dB",!!box,M,base);
  if(st==="s0"||st==="faults") return L("capOne")(lab);
  if(box){ const [a,b]=boxSpan(box), whole=a<=0.1&&b>=(+r.rec.dur_s||0)-ANA().hop_s-0.1, less=box.sign<0||box.mean_db<0;
    return L(base?"capBoxB":"capBox")(nMotor(),fmtBand(box.f_lo,box.f_hi),nf(Math.abs(box.mean_db),1),less,whole?L("wholeTake"):L("spanIn")(ns(a),ns(Math.min(b,+r.rec.dur_s||b)))); }
  if(!curDiff()) return L("capOne")(lab);
  /* 상자가 없다 = 3 dB 넘게 벗어난 대역이 없다는 것까지만 안다. 판정이 '밖' 이면 점수가 무엇을 셌는지 한마디 덧붙인다 */
  const k=verdictNow();
  return k==="hold"?L("capNoBoxHold")(lab):heldNow()?L("capNoBoxUse")(lab):L(base?"capNoBoxB":"capNoBox")(lab,M)+(k==="out"?" "+L("capSmall"):"");
}
ACT.tab=el=>{
  const st=demoState(); S.tab=el.dataset.v;
  const id=tabSrcId(st,S.tab); if(id) ensureCmp(id);
  renderAxes(st); renderSpecCard(st); markStatic();
};
ACT.listen=el=>{ const li=listenInfo(demoState()); if(li) playUrl(li.url,el,li.np); };
ACT.listenWhole=el=>{ const wi=wholeInfo(); if(wi) playUrl(wi.url,el,wi.np); };
function ensureCmp(id){
  if(!id) return;
  if(S.cmp&&S.cmp.id===id&&(S.cmp.data||S.cmp.loading)) return;
  const rq=++S.cmpReq; S.cmp={id,loading:true,data:null};
  fetchRec(id).then(d=>{ if(rq!==S.cmpReq) return; S.cmp={id,data:d}; const st=demoState(); renderAxes(st); renderSpecCard(st); markStatic(); })
    .catch(e=>{ if(rq!==S.cmpReq) return; console.warn("[page] rec fetch failed",id,e); S.cmp={id,err:true}; renderSpecCard(demoState()); });
}
function prefetchCmp(){
  const r=S.result; if(!r||!r.nearest) return;
  for(const id of [r.nearest.normal,r.nearest.sample]) if(id) fetchRec(id).catch(()=>{});
}

/* 정지 화면 그리기 — 결과 녹음의 표시 묶음을 전체 폭에. 데이터가 바뀔 때만 다시 그린다. */
function dispImage(disp){
  if(disp._cv) return disp._cv;
  const rows=disp.rows|0, cols=disp.cols|0, c=document.createElement("canvas");
  c.width=Math.max(1,cols); c.height=Math.max(1,rows);
  try{
    const b=atob(disp.spec||""), g=c.getContext("2d"), img=g.createImageData(c.width,c.height), a=img.data;
    if(b.length>=rows*cols) for(let r=0;r<rows;r++){ const yy=rows-1-r;
      for(let k=0;k<cols;k++){ const v=b.charCodeAt(r*cols+k)*4, o=(yy*cols+k)*4; a[o]=VLUT[v];a[o+1]=VLUT[v+1];a[o+2]=VLUT[v+2];a[o+3]=255; } }
    g.putImageData(img,0,0);
  }catch(e){ console.error("[page] bad display bundle",e); }
  Object.defineProperty(disp,"_cv",{value:c,enumerable:false,writable:true});
  return c;
}
function drawStaticWave(dt){
  const o=CW; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h; g.clearRect(0,0,w,h);
  const r=S.result, disp=curDisp(); if(!r||!disp||!Array.isArray(disp.env)||!disp.env.length) return;
  const env=disp.env, n=env.length, cy=h/2, amp=h*0.44;
  let peak=1e-4; for(let i=0;i<n;i+=3){ const e=env[i]; const a=Math.max(Math.abs(e[0]),Math.abs(e[1])); if(a>peak) peak=a; }
  /* 배율은 실시간 배율에서 이어받아 목표로 서서히 옮긴다(정지 순간 크기가 튀지 않게, click) */
  const tgt=Math.min(60,0.92/peak);
  if(S.rgain==null||!fin(S.rgain)) S.rgain=fin(S.gain)?S.gain:tgt;
  S.rgain+=(tgt-S.rgain)*Math.min(1,(dt||0.016)*5);
  if(Math.abs(tgt-S.rgain)>0.01*tgt) S.staticDirty=true; else S.rgain=tgt;
  const G=S.rgain;
  /* 열은 비율로 놓는다 — 스펙트로그램과 같은 폭 · 같은 시각 */
  const total=Math.max(n,disp.cols|0), PF=w/total, nd=appliedNoiseDb();
  if(nd!=null){ const bh=Math.min(amp*0.30,Math.max(2,Math.pow(10,nd/20)*1.414*G*amp));
    g.strokeStyle="#55524f"; g.lineWidth=1.2; g.setLineDash([5,4]);
    g.beginPath(); g.moveTo(0,cy-bh+.5); g.lineTo(w,cy-bh+.5); g.moveTo(0,cy+bh-.5); g.lineTo(w,cy+bh-.5); g.stroke(); g.setLineDash([]); }
  const path=new Path2D(), step=Math.max(1,Math.floor(1/Math.max(PF,1e-6)));     /* 한 px 에 프레임이 여럿이면 묶어서 min/max */
  for(let i=0;i<n;i+=step){
    let mn=0,mx=0; for(let j=i;j<Math.min(n,i+step);j++){ const e=env[j]; if(e[0]<mn) mn=e[0]; if(e[1]>mx) mx=e[1]; }
    const x=(i+step/2)*PF, lo=cy+Math.max(-amp,mn*G*amp), hi=cy+Math.min(amp,mx*G*amp);
    path.moveTo(x,lo); path.lineTo(x,Math.max(hi,lo+1));
  }
  g.lineWidth=Math.max(1,PF*step*0.9);
  g.strokeStyle="#00a884"; g.stroke(path);
}
function drawStaticSpec(){
  const o=CS; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h, r=S.result, st=demoState();
  if(S.tab==="d"&&r){ drawDiff(g,w,h); return; }
  g.fillStyle="#440154"; g.fillRect(0,0,w,h);
  if(!r) return;
  const disp=shownDisp(st); if(!disp) return;
  const im=dispImage(disp);
  g.imageSmoothingEnabled=true; g.drawImage(im,0,0,im.width,im.height,0,0,w,h);
  timeTicks(g,w,h,fin(disp.dur_s)?+disp.dur_s:(disp.cols|0)*(disp.hop_s||0.01));
}
/* 스펙트로그램 아래 끝의 시각 눈금(흰 짧은 줄과 초) — 상자와 설명이 말하는 '10–20초' 가 어디인지 보이게 */
function timeTicks(g,w,h,dur){
  if(!(dur>0)) return;
  const step=[5,10,20,30].find(s=>w*s/dur>=62)||60;
  g.font='11px "IBM Plex Mono",ui-monospace,Menlo,Consolas,monospace'; g.lineJoin="round";
  for(let t=step;t<dur-0.2;t+=step){ const x=w*t/dur, s=L("sec")(t);
    g.strokeStyle="rgba(255,255,255,.75)"; g.lineWidth=1; g.beginPath(); g.moveTo(x,h); g.lineTo(x,h-5); g.stroke();
    g.textAlign="center"; g.strokeStyle="rgba(40,10,60,.75)"; g.lineWidth=3; g.strokeText(s,x,h-8); g.fillStyle="rgba(255,255,255,.95)"; g.fillText(s,x,h-8); }
  g.textAlign="start";
}
/* 차이 지도: 가로 한 칸 = 10초 단위 하나(2.5초 간격) × 세로 30대역. 기준보다 큼 = 주황, 작음 = 파랑, 기준이 있던 범위 ±3 dB 안 = 비움.
   맨 아래 줄 = 서로 겹치지 않는 단위의 시간(0–10초 · 10–20초 …) */
const HOT0=[244,207,169], HOT1=[178,74,5], COLD0=[201,219,238], COLD1=[47,93,138], DIFF_TB=17;
const mix=(a,b,t)=>`rgb(${a.map((x,i)=>Math.round(x+(b[i]-x)*t)).join(",")})`;
function drawDiff(g,w,h){
  g.fillStyle="#fff"; g.fillRect(0,0,w,h);
  const d=curDiff(); if(!d) return;
  const rows=d.rows|0, cols=d.cols|0; if(!rows||!cols) return;
  const at=(m,r,c)=>{ const v=Array.isArray(m)&&m[r]?m[r][c]:null; return fin(v)?+v:null; };
  const M=diffMargin(), H0=h-DIFF_TB, cw=w/cols, ch=H0/rows, gx=cw>12?3:1, gy=ch>5?2:1;
  /* 다른 칸이 하나도 없으면 격자를 더 옅게 — 그 위에 '다른 곳이 없다' 안내가 선다(renderSpecCard) */
  const blank=diffCount(d)?"#efedee":"#f5f4f5", A=ANA(), be=blockEvery(), idx=Array.isArray(d.idx)&&d.idx.length===cols?d.idx:[...Array(cols).keys()];
  const skip=S.result&&!curVariant()?new Set((S.result.windows||[]).filter(x=>!winUsed(x,S.result.state)).map(x=>x.idx)):new Set();
  for(let c=0;c<cols;c++) for(let r=0;r<rows;r++){
    const fl=at(d.flag,r,c)||0, v=at(d.val,r,c), y=H0-(r+1)*ch;
    if(v==null) continue;                 /* 이 녹음이나 기준에 없는 대역 — 잰 값이 없다(0 이 아니다): 빈자리로 둔다 */
    g.fillStyle=fl>0?mix(HOT0,HOT1,clamp((v-M)/6,0,1)):fl<0?mix(COLD0,COLD1,clamp((-v-M)/6,0,1)):blank;
    g.fillRect(c*cw+gx/2,y+gy/2,Math.max(1,cw-gx),Math.max(1,ch-gy));
  }
  /* 판정에 쓰지 않은 단위의 칸은 빗금 — 거기는 견주지 않았다 */
  g.strokeStyle="rgba(138,135,137,.55)"; g.lineWidth=1;
  for(let c=0;c<cols;c++) if(skip.has(idx[c])){ g.save(); g.beginPath(); g.rect(c*cw+gx/2,0,cw-gx,H0); g.clip(); g.beginPath();
    for(let y=-cw;y<H0;y+=9){ g.moveTo(c*cw,y+cw); g.lineTo((c+1)*cw,y); } g.stroke(); g.restore(); }
  g.font="11px "+getComputedStyle(document.body).fontFamily; g.textAlign="center"; g.fillStyle="#625f62"; let last=-1e9;
  for(let c=0;c<cols;c++){ if(idx[c]%be) continue;
    const t=L("spanS")(ns(idx[c]*A.hop_s),ns(idx[c]*A.hop_s+A.win_s)), tw=g.measureText(t).width, x=clamp((c+0.5)*cw,tw/2+1,w-tw/2-1);
    if(x-tw/2<last+8) continue; last=x+tw/2; g.fillText(t,x,h-4); }
  g.textAlign="start";
}

/* ── 판정 줄 ────────────────────────────────────────────────
   판정은 점수 하나로 한다. 무엇과 견줬는지는 카드 머리(mapSub)에, 점수의 숫자는 바로 아래 띠의 머리에 있고, 여기는
   말로 된 판정(같다 · 다르다 / 범위 안 · 밖) · 그 뜻 한 문장 · 근거 두 조각(소리 지문 · 대역)이다. 겹치지 않는 10초가 둘 모이기
   전(20초 전)에는 '잠정' 으로 옅게 그린다. */
function vNow(){
  if(liveView()){ if(S.purpose!=="inspect") return null; const w=lastWin(), t=w&&w.take; return t?Object.assign({live:true,provisional:w.provisional!==false},t):null; }
  const r=S.result; return r&&r.verdict?r.verdict:null;
}
/* 쓸 수 있는 소리가 모자란 녹음인가 — 판정이 있는 상태에서는 kind "hold", 판정이 없는 상태(셋업 전 · 차이만 · 견본만)에서는
   까닭(hold)만 온다. 그때도 '다른 칸이 없다' 고 말하면 안 된다: 재지 못한 것이지 같은 것이 아니다 */
const heldNow=()=>{ const v=vNow(); return !!v&&(v.kind==="hold"||!!v.hold); };
const holdTx=v=>L("hold_"+(STR.ko["hold_"+v.hold]!==undefined?v.hold:"x"));
function verdictNow(){
  const v=vNow(); if(!v) return null;
  if(v.kind!=="in"&&v.kind!=="out") return v.kind;
  const p=String(S.dial.pos); if(v.ring_in&&v.ring_in[p]!=null) return v.ring_in[p]?"in":"out";
  const m=marginOf(S.dial.pos); return fin(v.r)&&m!=null?(+v.r<=m?"in":"out"):v.kind;
}
/* 감도 시연은 이 녹음에서 겹치지 않는 10초들만 다시 잰다(엔진 windows "blocks"). 섞기 전 그 10초들의 점수가 r0 — 녹음 전체의 점수와 조금
   다르고, 드물게 선의 반대쪽이다. '몇 dB 부터 선 밖' 과 '원래도 선 밖' 은 이 출발점으로 말한다.
   안/밖은 엔진이 반올림 전 r0 로 정한 것(r0_ring_in, 다이얼 자리 "-1" · "0" · "1")을 쓴다 — 1.25020 은 1.250 으로 오지만 이미 선 밖이다.
   그 칸이 없는 옛 서버에서만 반올림된 r0 를 선과 견준다.
   반환 {out: 섞기 전부터 지금 선 밖인가, only: 녹음 전체의 판정과 다른 쪽인가} */
function ladderStart(){
  const v=S.variants, m=marginOf(S.dial.pos), take=verdictNow()==="out",
        ri=v&&v.r0_ring_in&&typeof v.r0_ring_in==="object"?v.r0_ring_in[String(S.dial.pos)]:undefined,
        out=ri===true||ri===false?!ri:v&&fin(v.r0)&&m!=null?+v.r0>m:take;
  return {out,only:out!==take};
}
/* 근거 두 조각: 부분(소리 지문 · 대역)마다 '기준에서 가장 벗어난 것의 몇 배인가'(엔진 r_emb · r_band) — 점수와 같은 뜻이다.
   둘 다 1 아래인데 점수가 1을 넘으면 한쪽이 튄 것이 아니라 둘이 함께 조금씩 벗어난 것이다 — 한쪽을 짚지 않고 그렇게 적는다. */
const bothMild=v=>!!v&&fin(v.r_emb)&&fin(v.r_band)&&+v.r_emb<1&&+v.r_band<1&&fin(v.r)&&+v.r>1;
function evidenceTx(v,plain){
  if(!v) return "";
  const e=v.r_emb, b=v.r_band, x=q=>+q>R_TEN?L("over10"):L("times")(scoreTx(q)), it=[], mild=bothMild(v);
  if(fin(e)) it.push([L("evEmb"),x(e),!mild&&fin(b)&&+e>=+b]); if(fin(b)) it.push([L("evBand"),x(b),!mild&&(!fin(e)||+b>+e)]);
  return it.map(([n,t,big])=>plain?n+" "+t:`<span>${esc(n)} ${big?`<b>${esc(t)}</b>`:esc(t)}</span>`).join(plain?" · ":"");
}
/* 점선 밖인 축의 이름(문장용) — 튀는 음은 몇 Hz 인지 알면 같이 적는다 */
function axesOutNames(list){
  return list.filter(a=>a.out).map(a=>a.key==="tone"?L("axSent_tone")(a.aux&&fin(a.aux.hz)?fmtHz(a.aux.hz):""):L("axName_"+a.key));
}
function joinAnd(n){ if(n.length===1) return n[0]; if(LANG!=="ko") return n.length===2?n[0]+" and "+n[1]:n.slice(0,-1).join(", ")+" and "+n[n.length-1]; if(n.length===2) return n[0]+josa(n[0],"과","와")+" "+n[1]; return n.join(" · "); }
function renderStrip(st){
  const r=S.result, el=$("vStrip"), lv=liveView(), v=vNow(), mx=curVariant(), list=axesView(st);
  let cls="vstrip", h="";
  const tag=(c,t,ic)=>`<span class="tag${c?" "+c:""}">${ic||""}${esc(t)}</span>`, sent=t=>`<p class="sent">${esc(t)}</p>`;
  const why=v&&v.hold&&!isRefState(st)?`<span class="sent w">${ICON.warn}<span>${esc(holdTx(v))}</span></span>`:"";      /* 판정이 없는 상태에서도 못 쓰는 녹음이면 그 까닭을 */
  const cta=k=>`<button class="cta" data-act="openSetup">${esc(L(k))}${ICON.arrow}</button>`;
  const note=(c,ic,t)=>`<div class="nrow ${c}"><i>${ic}</i><span>${esc(t)}</span></div>`;
  if(lv&&S.purpose!=="inspect"){ h=`<div class="vrow">${tag("wait",L("tagSetupRec"))}</div>${sent(L("sentSetupRec"))}`; }
  else if(st==="s0") h=`<div class="vrow one">${tag("lock",L("tagS0"),ICON.lock)}${why||`<span class="sent">${esc(L("sentS0")(nf(TK().ref_s,0)))}</span>`}${cta("ctaOpen")}</div>`;
  else if(st==="diff"){ const one=nMotor()===1;
    h=`<div class="vrow one">${tag("tryin",L("tagDiff"))}${why||`<span class="sent">${esc(one?L("sentDiffOne")(ns(nBlock()*ANA().win_s),nf(TK().ref_s,0)):L("sentDiff")(nMotor()))}</span>`}${cta("ctaMore")}</div>`; }
  else if(st==="faults"){
    const mp=curMap(st), pr=mp&&mp.pairs, n=mp?(mp.points||[]).length+(mp.self&&fin(mp.self.x)?1:0):nSample(), two=pr&&pairOk(pr.near)&&pairOk(pr.far)&&!samePair(pr);
    h=`<div class="vrow one">${tag("lock",L("tagLock"),ICON.lock)}${why||`<span class="sent">${esc(L("sentFaults")(n)+(two?" "+L("sentPairs")(labelOf(pr.near[0]),labelOf(pr.near[1]),labelOf(pr.far[0]),labelOf(pr.far[1])):""))}</span>`}${cta("ctaNormals")}</div>`;
  }else{
    cls+=" v"; const W={base:["tagSame","tagDiffer"],range:["tagIn","tagOut"]}[st]||["tagIn","tagOut"], k=verdictNow(), prov=!!(v&&v.provisional), two=ns(2*ANA().win_s);
    if(mx){
      const inn=varIn(mx,S.dial.pos), {out:was,only}=ladderStart(), db=sg(mx.db,0)+" dB", lab=r.rec.label;
      h=`<div class="vrow">${inn===null?tag("hold",L("tagHold"),ICON.warn):tag(inn?"tryin":"tryout",L(W[inn?0:1]))}<span class="chip try">${esc(L("chipMix")(db))}</span>${scoreHtml(mx.r,inn,mx)}</div>`+
        sent(inn===null?L("sentTryHold")(lab,db,mixHold(mx)||L("flag_error")):(only?L("tryOnly"):"")+L(inn?(was?"sentTryBack":"sentTryIn"):was?"sentTryStill":"sentTryOut")(lab,db))+evRow(mx);
    }else if(!lv&&r&&r.pending) h=`<div class="vrow">${tag("wait",L("tagAgain"),ICON.spinSm)}</div>${sent(L("sentAgain"))}`;
    else if(lv&&S.again) h=`<div class="vrow">${tag("wait",L("tagAgain"),ICON.spinSm)}</div>${sent(L("sentAgainLive"))}`;
    else if(!v){
      h=`<div class="vrow">${tag("wait",lv?L("tagListen"):L("tagWait"))}${scoreHtml(null)}</div>${sent(lv?L("sentWaitLive")(ns(ANA().win_s),two):L("sentWait")(fileDev()))}`;
    }else if(k==="hold"){
      h=`<div class="vrow">${tag("hold",L("tagHold"),ICON.warn)}</div>${sent(holdTx(v))}`;
    }else if(k==="in"||k==="out"){
      const out=k==="out", names=axesOutNames(list), rr=fin(v.r)?+v.r:null;
      if(out) cls+=" out"; if(prov) cls+=" prov";
      const chip=prov?`<span class="chip prov" title="${esc(L("provTip")(two))}">${esc(L("chipProv"))}</span>`:lv?`<span class="chip live"><i></i>${esc(L("chipSoFar"))}</span>`:"";
      let s;
      if(prov) s=lv?L("sentProv")(two):L("sentProvEnd");
      else if(v.unit_based) s=L("sentUnit")(r.rec.label);
      else if(!out) s=LF(rr!=null&&rr<=1?"sentCore":"sentNear");
      else s=rr!=null&&rr>R_TEN?LF("sentOver10"):LF("sentOut")(scoreTx(rr));
      /* 반올림한 숫자가 선과 같아 보이는 '밖' 은 그 사실을 말로 적는다 */
      if(out&&!prov&&!v.unit_based&&rr!=null&&scoreTx(rr)===nf(marginOf(S.dial.pos),2)) s+=" "+L("sentJust");
      if(out&&!prov) s+=" "+(names.length?L("sentAxes")(joinAnd(names)):L("sentNoAxis"));
      h=`<div class="vrow">${tag(prov?(out?"tryout":"tryin"):(out?"out":""),L(W[out?1:0]))}${chip}${scoreHtml(rr,!out)}</div>${sent(s)}${evRow(v)}`;
      if(!out&&names.length) h+=note("",ICON.info,L("noteAxis")(joinAnd(names)));
    }else h=`<div class="vrow">${tag("wait",L("tagWait"))}</div>${sent(L("sentWait")(fileDev()))}`;
  }
  /* 셋업을 바꿨는데 보고 있는 결과가 바뀌기 전 기준으로 잰 것이면 그 사실을 적는다(대개는 서버가 새 기준으로 다시 재서 보낸다) */
  if(!lv&&r&&r.state&&S.setup&&(r.state!==appliedState()||(r.applied_rev!=null&&S.appliedRev>=0&&r.applied_rev!==S.appliedRev))&&!busyKind()) h+=`<div class="note">${esc(L("staleRef"))}</div>`;
  setCls(el,cls); setHtml(el,h);
}
/* 두 수가 무엇 대비인가. 부분마다 기준 단위들의 그 부분 값 중 가장 큰 것으로 나눈 것인데, 기준이 그쪽으로 아주 고르면 엔진이 미리 정한
   가장 작은 폭으로 나눈다 — 어느 쪽인지는 엔진이 부분마다 적어 준다(fixed {emb, band}). 반환 = 폭으로 나눈 부분의 이름들, 화면에 적힌
   부분이 모두 그러면 all */
function evFixed(v){
  const p=[["evEmb","emb"],["evBand","band"]].filter(([,q])=>fin(v["r_"+q])), f=p.filter(([,q])=>v.fixed&&v.fixed[q]===true);
  return {names:f.map(([k])=>L(k)),all:f.length>0&&f.length===p.length};
}
function evRow(v){
  const t=evidenceTx(v); if(!t) return "";
  const fx=evFixed(v), part=fx.all?"":fx.names.join(" · "), cap=bothMild(v)?L("evBoth"):fx.all?L("evCap_fix"):part?L("evCap_mix")(part):L("evCap");
  return `<div class="ev" title="${esc(L("evTip")(fx.all,part))}"><span class="k">${esc(L("evK"))}</span>${t}<span class="c">${esc(cap)}</span></div>`;
}

/* ── 결과 메시지 ───────────────────────────────────────────── */
H.result=function(m){
  if(oldRef(m)) return;                  /* 새 기준이 적용된 뒤에 도착한 옛 기준의 결과는 버린다 */
  /* rev 가 앞서 본 것보다 작은 결과: 듣는 중(또는 시작을 누른 뒤)이면 다시 듣기 전의 늦은 결과라 버린다. 듣는 중이 아니면 서버가 지금 쥔
     결과를 다시 보낸 것이다(취소 · 너무 짧은 녹음 뒤에 앞 결과가 다시 뜰 때, 어긋난 요청의 답) — 그 결과는 처음 만든 때의 rev 를 그대로
     지니므로 작아도 받는다. 서버는 늘 지금 쥔 결과를 보내고 메시지는 순서대로 오니 더 새 결과를 덮지 않는다 */
  if(!acceptRev(m)&&(liveView()||starting())) return;
  /* 같은 녹음이라도 다른 적용본(applied_rev)으로 다시 잰 결과면 새 보기다 — 원래 보기로 돌리고 옛 감도 시연을 버린다.
     안 그러면 새 기준의 지도 옆에 옛 기준의 '섞은 소리 · 다르다' 가 남는다. */
  const same=!!(S.result&&S.result.rec&&m.rec&&S.result.rec.id===m.rec.id&&S.result.applied_rev===m.applied_rev);
  /* 셋업의 방 소음 카드 '모터 소리는 이 소음보다 N dB 크다' 는 입력을 바꿔(result_clear) 결과가 내려가도 남긴다 —
     이 결과가 잰 방 소음(level.noise_id)과 카드의 소음이 같을 때만(초안에 새로 녹음한 소음이면 그 값은 낡았다) */
  if(m.level&&fin(m.level.over_noise_db)){ const nid=overNoiseId(m.level); S.lastOver=nid?{v:+m.level.over_noise_db,noise:nid}:null; }
  if(m.session_rev!=null) S.sessionRev=m.session_rev;
  if(m.counts) S.counts=m.counts;
  /* 지금 듣는(또는 이 창이 누른 시작의 답을 기다리는) 녹음의 결과가 아니다 — 앞 녹음의 분석이 이제 끝난 것이다. 화면은 듣는 그대로 두고
     가장 새 결과로 넣어 둔다: 시작이 안 되거나(입력을 못 바꿈) 그 녹음이 버려지면 이것이 보인다 — 서버도 그때 이것을 보이는 결과로 쥔다.
     입력을 바꿔 시작했으면 서버가 result_clear(source)로 내린다. */
  if(liveView()&&S.take&&m.rec&&m.rec.id!==S.take.id){
    S.result=m; if(!same){ resetResultView(); S.variants=null; }
    renderAll(); return; }
  S.result=m; S.paused=true; S.phase="result"; S.take=null; S.wins=[]; S.again=false; S.rgain=null;
  if(!same){ resetResultView(); S.variants=null; stopResultAudio(); }   /* 새 기준으로 다시 잰 결과면 옛 섞은 소리 · A/B 도 멈춘다 */
  stopMonitor();
  prefetchCmp();
  renderAll(); markStatic();
};
/* 보여 주던 녹음이 서버에서 사라졌으면(세션 비우기 · 셋업 녹음 지우기) 화면에서도 내린다.
   서버는 이때 따로 알리지 않는다 — counts 와 셋업 목록으로 알아챈다. 명시적인 result_clear 가 오면 그것도 받는다. */
function dropStaleResult(){
  const r=S.result; if(!r||!r.rec) return false;
  let gone=!!(S.counts&&(S.counts.total|0)===0);
  if(!gone&&(r.rec.role==="normal"||r.rec.role==="fault"||r.rec.role==="sample")&&S.setup){
    const a=appl()||{}, ids=[S.setup.normals,S.setup.faults,a.normals,a.faults].flatMap(l=>Array.isArray(l)?l:[]).map(x=>x.id);
    gone=ids.indexOf(r.rec.id)<0;
  }
  if(!gone) return false;
  S.result=null; S.variants=null; if(S.phase==="result") S.phase="standby"; resetResultView(); return true;
}
/* 입력을 바꾸면 서버가 직전 결과를 내린다(result_clear) — 새 입력 이름 옆에 옛 모터의 판정이 남지 않게.
   그 결과의 소리도 멈춘다(멈출 단추가 같이 사라진다).
   까닭이 새 기준이면(reason "reference") 서버가 같은 녹음을 새 기준으로 다시 재서 곧 보낸다(0–3초). 그동안 소리 자체(파형 · 스펙트로그램 ·
   녹음 듣기)는 두고, 기준에 기댄 것(판정 · 점수 · 5축 · 별 · 차이 · 번갈아 듣기)은 모두 지운 채 '다시 계산 중' 만 보인다.
   끝내 오지 않으면(다시 잴 수 없는 녹음) 12초 뒤에 그 녹음도 내린다.
   듣는 중에 새 기준이 적용돼도 같은 까닭으로 온다 — 앞 결과도, 지금 녹음의 옛 기준 점수도 모두 버린다(live.js dropWins). */
H.result_clear=function(m){
  const r=S.result, ref=!!m&&m.reason==="reference", keep=ref&&!liveView()&&r&&r.rec;
  S.result=keep?{pending:true,rec:r.rec,audio:r.audio,disp:r.disp,level:r.level,embedding:r.embedding}:null; S.variants=null;
  if(ref&&liveView()) dropWins();
  resetResultView(); stopResultAudio(); if(S.phase==="result") S.phase="standby"; renderAll(); markStatic();
  if(keep){ const me=S.result; setTimeout(()=>{ if(S.result===me){ S.result=null; renderAll(); markStatic(); } },12000); }
};
H.variants=function(m){
  const r=S.result; if(!r||!r.rec||m.take_id!==r.rec.id) return;    /* 다른 녹음의 감도 시연은 버린다 */
  if(m.applied_rev!=null&&r.applied_rev!=null&&m.applied_rev!==r.applied_rev) return;   /* 옛 기준으로 잰 것도 */
  S.variants=m;
  if(S.sel>((m.ladder||[]).length)){ S.sel=0; stopResultAudio(); }
  renderAll(); markStatic();
};

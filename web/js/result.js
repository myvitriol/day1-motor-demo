"use strict";
/* result — 데모 화면 카드 셋. 네 상태(s0 · diff · s1n · s1f · s2)는 페이지 넷이 아니라 한 화면의 패널이 바뀌는 것이다.
   - 파형/5축 카드, 스펙트로그램 카드(탭 · 차이 지도 · '다른 부분' 상자), 소리의 지도 카드(판정 줄 · 지도 · 판정 기준).
   - 판정 · 잠금은 서버가 정한다. 페이지는 코드와 숫자로 문장을 조립할 뿐이다(언어 전환이 되게). */

function resetResultView(){ S.tab="a"; S.sel=0; S.pair="near"; S.cmp=null; S.cmpReq++; }
function curAxes(){ const v=curVariant(); return v&&v.axes?v.axes:(S.result?S.result.axes:null); }
function curDisp(){ const v=curVariant(); return v&&v.disp?v.disp:(S.result?S.result.disp:null); }
function curDiff(){ const v=curVariant(); return v?(v.diff||null):(S.result?S.result.diff:null); }
function curBox(){ const v=curVariant(); return v?(v.box||null):(S.result?S.result.box:null); }
function axByKey(list){ const o={}; if(Array.isArray(list)) list.forEach((a,i)=>{ if(a) o[a.key||AXES[i]]=a; }); return o; }
/* 섞은 소리 하나가 지금 자리 원 안인가: true · false · null(모름). in[pos] 가 null 이면 판정을 보류한 것이지
   '밖' 이 아니다(F9). in 이 없으면(옛 서버) 점수와 원 크기로 가린다. */
function varIn(v,pos,ring){
  if(!v) return null;
  const iv=v.in&&typeof v.in==="object"?v.in[String(pos)]:undefined;
  if(iv===true||iv===false) return iv;
  if(iv===null) return null;
  const rr=ring!=null?ring:ringOf(pos);
  return fin(v.s)&&rr!=null?+v.s<=rr:null;
}
const segS=()=>(S.hello&&S.hello.rec&&S.hello.rec.seg_s)||1.0;
/* 1부터 센 구간 번호 → 그 구간이 시작하는 칸 수(모터 시작 뒤, 0 이상). 구간 1 = 모터 시작부터. */
const segStart=k=>Math.max(0,(fin(k)?+k:1)-1);
const diffMargin=()=>(S.hello&&S.hello.diff_margin_db)||3.0;
const injInfo=()=>Object.assign({band:[3000,7000],from_seg:4},(S.hello&&S.hello.inject)||{});
/* 적용된 방 소음이 녹음 체크에 실패했으면(ok=false — 디지털 무음 · 들쭉날쭉) 기준으로 쓰지 않는다: 잰 적 없는 것과 같다.
   안 그러면 −197 dBFS 무음이 기준이 되어 '방 소음보다 177 dB 크다' 가 떴다(r86 F20 인접, K6). */
function appliedNoiseOk(){ const ap=S.setup&&S.setup.applied, n=ap&&ap.noise; return !(n&&typeof n==="object"&&n.ok===false); }
function appliedNoiseDb(){
  if(!appliedNoiseOk()) return null;
  if(S.noiseDb!=null) return S.noiseDb;
  const sp=S.setup, ap=sp&&sp.applied;
  if(!ap||!ap.noise) return null;
  if(typeof ap.noise==="object"&&fin(ap.noise.level_db)) return +ap.noise.level_db;
  return sp.noise&&fin(sp.noise.level_db)?+sp.noise.level_db:null;
}
const noiseKnown=()=>appliedNoiseOk()&&(appliedNoiseDb()!=null||!!(S.setup&&S.setup.applied&&S.setup.applied.noise));
/* 결과의 '방 소음보다 N dB' 를 잰 방 소음 녹음의 id(result.level.noise_id, r86 K1) — 셋업 카드는 자기 소음과 같을 때만 그 값을 쓴다.
   noise_id 가 없는 옛 서버면: 셋업 카드의 소음이 적용된 소음과 같은 녹음일 때(level 이 같다)만 그 id, 모르면 undefined(쓰지 않는다). */
function overNoiseId(level){
  if(!level||typeof level!=="object") return undefined;
  if(Object.prototype.hasOwnProperty.call(level,"noise_id")) return level.noise_id==null?null:String(level.noise_id);
  const sp=S.setup, n=sp&&sp.noise, an=sp&&sp.applied&&sp.applied.noise;
  return n&&n.id!=null&&an&&typeof an==="object"&&fin(an.level_db)&&fin(n.level_db)&&+an.level_db===+n.level_db?String(n.id):undefined;
}
function nRef(st){ const r=S.result; const a=curAxes(); const k0=a&&a[0]&&Array.isArray(a[0].ref)?a[0].ref.length:null;
  if(st==="s1f") return nFault()||(r&&r.map&&r.map.points?r.map.points.length+1:(k0||0));
  return nNormal()||k0||0; }

function renderDemo(){
  const st=demoState();
  renderWaveCard(st); renderAxes(st); renderSpecCard(st); renderMapCard(st);
}

/* ── 파형 카드 ─────────────────────────────────────────────── */
function checkTx(c){
  if(!c||c.ok!==false) return L("chkOk");
  return L("chkBad")((c.flags||[]).map(f=>L("flag_"+f)).join(" · "));
}
function renderWaveCard(st){
  const r=S.result, lv=liveView(), known=noiseKnown();
  const v=curVariant();
  let meta="";
  if(lv) meta=liveMeta();
  else if(r&&r.rec) meta=v?L("mVar")(r.rec.label,sg(v.db,0)+" dB",nf(r.rec.dur_s,0)):L("mRec")(r.rec.label,nf(r.rec.dur_s,0),checkTx(r.rec.check));
  $("waveMeta").textContent=meta;
  $("waveLeft").innerHTML=`<b>${esc(L("noiseK"))}</b><span>${esc(known?L("noiseAtSetup"):L("noiseNotYet"))}</span>`;
  const val=lv?S.overNoiseDb:(r&&r.level?r.level.over_noise_db:null);
  if(!known) $("waveRight").innerHTML=`<div class="lockmsg">${ICON.lock}<span>${esc(L("noiseLock"))}</span></div>`;
  else $("waveRight").innerHTML=
    `<svg class="arrow" width="14" height="128" viewBox="0 0 14 128" aria-hidden="true"><line x1="7" y1="16" x2="7" y2="49" stroke="#00796b" stroke-width="2"/>`+
    `<path d="M7,10l-5,8h10z" fill="#00796b"/><path d="M7,55l-5,-8h10z" fill="#00796b"/></svg>`+
    `<div class="ro" style="top:6px"><span>${esc(L("overA"))}</span><b id="overVal">${fin(val)?esc(nf(val,0))+" dB":"–"}</b><span>${esc(L("overB"))}</span></div>`;
  let cap;
  if(lv) cap=L("capLive")(nf(recDur(),0));
  else if(r) cap=known?L("capWave")(isRefState(st)?L("whoIns"):L("whoRec")):L("capWaveNoNoise");
  else cap=L("capIdle");
  $("waveCap").textContent=cap;
  const wm=$("waveMsg"); wm.hidden=!!(lv||r); if(!wm.hidden) wm.textContent=L("waveEmpty");
}

/* ── 소리 5축 ──────────────────────────────────────────────────
   막대 = (값 − 정상 가운데) / 퍼짐. 띠 = 정상들의 min–max, 점선 = 띠 끝 + 여유, 점 = 기준 녹음 하나하나.
   '점선 밖' 은 12초 녹음 요약에만 붙인다(실시간 1초 값에는 없음). 판정에는 쓰지 않는다 — 판정은 지도 하나. */
const yz=z=>8+(5-Math.max(-3,Math.min(5,z)))*18;
function barBox(z){ const y0=yz(0), yv=yz(z); if(z>=0){ const h=Math.max(y0-yv,4); return [y0-h,h]; } return [y0,Math.max(yv-y0,4)]; }
function axDec(key,a){ if(key==="wobble") return 2; if(key==="loud"&&a&&a.aux&&a.aux.mode==="dbfs") return 0; return 1; }
function axUnit(key,a){ return (a&&a.unit)||((key==="wobble"||key==="perc")?"%":"dB"); }
function axNum(key,v,a){ if(!fin(v)) return "–"; const d=axDec(key,a); return (key==="loud"&&!(a&&a.aux&&a.aux.mode==="dbfs"))?sg(v,d):nf(v,d); }
function axFmt(key,v,a){ return fin(v)?axNum(key,v,a)+" "+axUnit(key,a):"–"; }
function axSub(key,a,st,n){
  if(key==="tone") return a&&a.aux&&fin(a.aux.hz)?L("axSub_toneHz")(fmtHz(a.aux.hz)):L("axSub_tone");
  if(key==="loud"){ if(a&&a.aux&&a.aux.mode==="dbfs") return L("axSub_loudAbs"); return st==="s1f"?L("axSub_loudF")(n):L("axSub_loud"); }
  return L("axSub_"+key);
}
function hasBand(a){ return !!(a&&fin(a.center)&&fin(a.spread)&&a.spread>0&&Array.isArray(a.band)&&fin(a.band[0])&&fin(a.band[1])); }
function axBarSvg(k,a,zbar,o){
  const key=AXES[k], c=+a.center, s=+a.spread, Z=x=>(x-c)/s;
  let h=`<svg viewBox="0 0 120 160" role="img" aria-label="${esc(L("axName_"+key))}">`;
  if(Array.isArray(a.band)&&fin(a.band[0])&&fin(a.band[1])){
    const lo=Z(+a.band[0]), hi=Z(+a.band[1]), yt=yz(hi)-3.4, yb=yz(lo)+3.4;
    h+=`<rect x="6" y="${yt.toFixed(1)}" width="108" height="${Math.max(2,yb-yt).toFixed(1)}" rx="6" fill="${o.bandFill}"/>`;
  }else h+=`<rect x="6" y="8" width="108" height="144" rx="6" fill="#f7f6f7"/>`;
  if(o.margins&&Array.isArray(a.edge)) for(const e of a.edge) if(fin(e)){ const y=yz(Z(+e)).toFixed(1);
    h+=`<line x1="6" y1="${y}" x2="114" y2="${y}" stroke="#9e9b9d" stroke-width="1.3" stroke-dasharray="4 4"/>`; }
  h+=`<line x1="6" y1="${yz(0)}" x2="114" y2="${yz(0)}" stroke="#7d7a7c" stroke-width="1.3"/>`;
  const ref=Array.isArray(a.ref)?a.ref.filter(fin):[];
  const sp=ref.length>1?Math.min(5.2,30/(ref.length-1)):5.2;
  const st=Array.isArray(a.ref_stored)?a.ref_stored:null;
  ref.forEach((v,i)=>{ const x=(14+i*sp).toFixed(1), y=yz(Z(+v)).toFixed(1);
    h+=(st&&st[i])?`<circle cx="${x}" cy="${y}" r="3.3" fill="#fff" stroke="${o.dot}" stroke-width="2"/>`
                  :`<circle cx="${x}" cy="${y}" r="3.4" fill="${o.dot}" stroke="#fff" stroke-width="1"/>`; });
  if(fin(zbar)){ const [t,hh]=barBox(zbar);
    h+=`<rect x="50" y="${t.toFixed(1)}" width="24" height="${hh.toFixed(1)}" rx="3" fill="#1f1d1e"/>`;
    if(zbar>5) h+=`<path d="M56,4 L62,-2 L68,4" fill="none" stroke="#1f1d1e" stroke-width="2"/>`;
    if(zbar<-3) h+=`<path d="M56,156 L62,162 L68,156" fill="none" stroke="#1f1d1e" stroke-width="2"/>`;
    if(o.out) h+=`<rect x="44" y="${(t-5).toFixed(1)}" width="36" height="${(hh+10).toFixed(1)}" rx="5" fill="none" stroke="#333132" stroke-width="2"/>`; }
  if(fin(o.cmpZ)){ const [t,hh]=barBox(o.cmpZ);
    h+=`<rect x="86" y="${t.toFixed(1)}" width="22" height="${hh.toFixed(1)}" rx="3" fill="none" stroke="${o.cmpCol}" stroke-width="2.2" stroke-dasharray="4 3"/>`; }
  return h+"</svg>";
}
function axSparkSvg(k,vals){
  const key=AXES[k], v=(vals||[]).map(x=>fin(x)?+x:null);
  const pts=v.map((x,i)=>[i,x]).filter(p=>p[1]!=null);
  let h=`<svg viewBox="0 0 120 60" role="img" aria-label="${esc(L("axName_"+key))}"><rect x="6" y="2" width="108" height="56" rx="6" fill="#f7f6f7"/>`;
  if(pts.length){
    let mn=Math.min(...pts.map(p=>p[1])), mx=Math.max(...pts.map(p=>p[1]));
    if(mx-mn<1e-9){ mn-=1; mx+=1; }
    const n=Math.max(2,v.length);
    const xy=pts.map(p=>[12+p[0]*(94/(n-1)), 52-(p[1]-mn)/(mx-mn)*44]);
    if(xy.length>1) h+=`<polyline points="${xy.map(p=>p[0].toFixed(1)+","+p[1].toFixed(1)).join(" ")}" fill="none" stroke="#1f1d1e" stroke-width="1.6" stroke-linejoin="round"/>`;
    const l=xy[xy.length-1]; h+=`<circle cx="${l[0].toFixed(1)}" cy="${l[1].toFixed(1)}" r="3.2" fill="#1f1d1e"/>`;
  }
  return h+"</svg>";
}
function cmpInfo(st){
  const r=S.result; if(!r||!r.nearest) return null;
  let id=null, fault=false;
  if(st==="s1f"){ id=r.nearest.fault; fault=true; }
  else if(st==="s2"||st==="diff"){ if(S.tab==="b"){ id=r.nearest.normal; } else if(S.tab==="c"){ id=r.nearest.fault; fault=true; } }
  if(!id) return null;
  const ok=S.cmp&&S.cmp.id===id&&S.cmp.data;
  return {id, fault, label:labelOf(id), stored:fault&&storedOf(id), axes:ok?axByKey(S.cmp.data.axes):null};
}
const MK={
  bar:'<span class="mk" style="width:10px;height:12px;border-radius:2px;background:#1f1d1e"></span>',
  dot:'<span class="mk" style="width:7px;height:7px;border-radius:50%;background:#5f5c5e"></span>',
  fdot:'<span class="mk" style="width:7px;height:7px;border-radius:50%;background:#c2570c"></span>',
  fhollow:'<span class="mk" style="width:8px;height:8px;border-radius:50%;border:2px solid #c2570c;background:#fff"></span>',
  band:'<span class="mk" style="width:14px;height:10px;border-radius:3px;background:#ebe9ea"></span>',
  fband:'<span class="mk" style="width:14px;height:10px;border-radius:3px;background:#f6e4d6"></span>',
  margin:'<span class="mk" style="width:16px;height:0;border-top:1.5px dashed #9e9b9d"></span>',
  ov:'<svg width="16" height="12" viewBox="0 0 16 12" aria-hidden="true"><rect x="1.5" y="1.5" width="13" height="9" rx="2" fill="none" stroke="#625f62" stroke-width="2" stroke-dasharray="3 2"/></svg>',
  ovf:'<svg width="16" height="12" viewBox="0 0 16 12" aria-hidden="true"><rect x="1.5" y="1.5" width="13" height="9" rx="2" fill="none" stroke="#c2570c" stroke-width="2" stroke-dasharray="3 2"/></svg>',
  normal:'<span class="mk" style="width:9px;height:9px;border-radius:50%;background:#5f5c5e"></span>',
  fault:'<span class="mk" style="width:10px;height:10px;border-radius:50%;background:#c2570c"></span>',
  stored:'<span class="mk" style="width:10px;height:10px;border-radius:50%;border:3px solid #c2570c;background:#fff"></span>',
  test:'<span class="mk" style="width:10px;height:10px;border-radius:50%;border:2px solid #8a8789;background:#fff"></span>',
  star:'<span class="mk" style="font-size:13px;line-height:1;color:#1f1d1e">★</span>',
  diaIn:'<span class="mk" style="width:10px;height:10px;transform:rotate(45deg);border:2.5px solid #00796b;background:#fff"></span>',
  diaOut:'<span class="mk" style="width:10px;height:10px;transform:rotate(45deg);border:2.5px solid #b24a05;background:#fff"></span>',
  tick:'<span class="mk" style="width:10px;height:0;border-top:3px solid #8a8789;border-radius:2px"></span>',
};
const legItem=(mk,tx)=>`<span>${mk}${esc(tx)}</span>`;

function renderAxes(st){
  const el=$("axPanel"); if(!el) return;
  const r=S.result, lv=liveView(), live=lv&&S.live&&Date.now()-S.live.t<4000;
  const src=axByKey(curAxes());
  const geom=Object.keys(src).length?src:axByKey(S.setup&&S.setup.axes);
  const n=nRef(st), fOnly=st==="s1f";
  const anyBand=AXES.some(k=>hasBand(geom[k]));
  const lab=r&&r.rec?r.rec.label:"";
  const v=curVariant();
  /* 머리줄: 이름 · 설명 · 상태 칩 */
  let note;
  if(!r&&!live) note=L("axNoteWait");
  else if(!anyBand&&live&&isRefState(st)) note=L("axNoteNoBand");
  else if(anyBand&&fOnly) note=L("axNoteF")(n);
  else if(anyBand) note=L("axNote");
  else if(st==="diff") note=L("axNoteDiff")(nNormal());
  else note=L("axNoteS0");
  let chip="";
  if(live) chip=`<span class="chip live"><i></i>${esc(anyBand||isRefState(st)?L("chipLiveRef"):L("chipLive"))}</span>`;
  else if(r&&r.rec) chip=v?`<span class="chip try">${ICON.try}${esc(L("chipTry")(lab,sg(v.db,0)+" dB"))}</span>`
                         :`<span class="chip">${esc(L("chipSum")(lab,nf(r.rec.dur_s,0)))}</span>`;
  const cmp=live?null:cmpInfo(st);
  const cols=AXES.map((key,k)=>{
    const a=geom[key]||{}, me=src[key]||{};
    const value=live?S.live.values[k]:me.value;
    const valid=live?S.live.valid[k]!==false:me.valid!==false;
    let body, rng;
    const showOut=!live&&!fOnly&&me.out===true;
    if(!hasBand(a)&&live&&isRefState(st)&&fin(S.live.z[k])){
      /* 기준은 있는데 축별 띠 정보가 아직 없다(첫 검사 전) — 서버가 준 z 로 막대만 */
      body=axBarSvg(k,{center:0,spread:1,band:null,edge:null,ref:[]},valid?+S.live.z[k]:null,{bandFill:"#ebe9ea",dot:"#5f5c5e",margins:false,out:false,cmpZ:null});
      rng=L("axNoBandYet");
    }else if(hasBand(a)){
      let z=null;
      if(live) z=fin(S.live.z[k])?+S.live.z[k]:(fin(value)?(value-a.center)/a.spread:null);
      else z=fin(value)?(value-a.center)/a.spread:(fin(me.z)?+me.z:null);
      if(!valid) z=null;
      const cz=cmp&&cmp.axes&&cmp.axes[key]&&fin(cmp.axes[key].value)?(cmp.axes[key].value-a.center)/a.spread:null;
      body=axBarSvg(k,a,z,{bandFill:fOnly?"#f6e4d6":"#ebe9ea",dot:fOnly?"#c2570c":"#5f5c5e",margins:!fOnly,out:showOut,
                           cmpZ:cz,cmpCol:cmp&&cmp.fault?"#c2570c":"#625f62"});
      const rg=`${axNum(key,a.band[0],a)} – ${axNum(key,a.band[1],a)} ${axUnit(key,a)}`;
      rng=fOnly?L("axRangeF")(n,rg):L("axRangeN")(n,rg);
    }else{
      body=axSparkSvg(k,live?S.liveHist[k]:me.trace);
      rng=!r&&!live?"":st==="diff"?L("axFewN")(nNormal()):L("axNoRef");
    }
    const vt=!valid?(key==="wobble"?L("noTrack"):"–"):axFmt(key,value,a.unit?a:me);
    return `<div class="axcol"><div class="axn"><b>${esc(L("axName_"+key))}</b>${showOut?`<span class="outtag">${esc(L("outTag"))}</span>`:""}</div>`+
      `<span class="axs">${esc(axSub(key,me.aux?me:a,st,n))}</span>${body}`+
      `<span class="axv${valid&&fin(value)?"":" dim"}">${esc(vt)}</span><span class="axr">${esc(rng)}</span></div>`;
  }).join("");
  /* 범례 (막대 모드만) */
  let leg="";
  if(anyBand){
    const it=[];
    if(live) it.push(legItem(MK.bar,L("lgNow")));
    else if(st==="s1n") it.push(legItem(MK.bar,L("lgS1n")(lab)));
    else if(fOnly) it.push(legItem(MK.bar,L("lgThisF")(lab,r&&r.rec&&storedOf(r.rec.id))));
    else it.push(legItem(MK.bar,L("lgThis")(lab)));
    if(fOnly){ it.push(legItem(MK.fdot,L("lgOthersF")(Math.max(0,n-1)))); it.push(legItem(MK.fhollow,L("stored"))); it.push(legItem(MK.fband,L("lgBandF")(n))); }
    else{ it.push(legItem(MK.dot,L("lgRefN")(n))); it.push(legItem(MK.band,L("lgBandN")(n))); it.push(legItem(MK.margin,L("lgMargin"))); }
    if(!live&&(st==="s2"||st==="diff")) it.push(legItem(MK.ov,cmp?(cmp.fault?L("lgCmpF")(cmp.label,cmp.stored):L("lgCmpN")(cmp.label)):L("lgCmpPick")));
    if(!live&&fOnly&&cmp) it.push(legItem(MK.ovf,L("lgCmpNear")(cmp.label,cmp.stored)));
    leg=`<div class="axleg">${it.join("")}</div>`;
  }
  el.innerHTML=`<div class="axhead"><b>${esc(L("axHead"))}</b><span class="note">${esc(note)}</span><span class="chips">${chip}</span></div>`+
               `<div class="axgrid">${cols}</div>${leg}`;
}

/* ── 스펙트로그램 카드 ─────────────────────────────────────── */
function tabSrcId(st,tab){
  const r=S.result; if(!r||!r.nearest) return null;
  if(tab==="b") return st==="s1f"?r.nearest.fault:r.nearest.normal;
  if(tab==="c") return r.nearest.fault;
  return null;
}
function specTabs(st){
  const r=S.result; if(!r||!r.rec) return [];
  const lab=r.rec.label, nn=r.nearest&&r.nearest.normal, nfa=r.nearest&&r.nearest.fault, T=[];
  if(st==="s1n"){ T.push({k:"a",t:L("tabThis")}); T.push({k:"d",t:L("tabDiff")}); return T; }
  T.push({k:"a",t:L("tabMotor")(lab)});
  if(st==="s2"||st==="diff"){
    if(nn) T.push({k:"b",t:L("tabNearN")(labelOf(nn))});
    if(nfa&&st==="s2") T.push({k:"c",t:L("tabNearF")(labelOf(nfa))});
    T.push({k:"d",t:L("tabDiff")});
  }else if(st==="s1f"){ if(nfa) T.push({k:"b",t:L("tabNearRec")(labelOf(nfa))}); T.push({k:"d",t:L("tabDiff"),lock:true}); }
  else T.push({k:"d",t:L("tabDiff"),lock:true});
  return T;
}
function listenInfo(st){
  const r=S.result; if(!r||!r.rec) return null;
  const v=curVariant();
  /* 섞은 소리는 적용본이 정렬한 원점에서 만든다 — 다시 적용하면 같은 db 라도 소리가 달라진다. 주소에 applied_rev 를 넣어
     브라우저가 이미 받아 둔 옛 소리를 다시 틀지 않게 한다(r86 F18, K7 — 서버는 모르는 query 를 무시한다) */
  if(v){ const rev=r.applied_rev!=null?r.applied_rev:S.appliedRev;
    return {url:`/rec/${encodeURIComponent(r.rec.id)}/inject.wav?db=${encodeURIComponent(v.db)}&rev=${encodeURIComponent(rev)}`, text:L("lsInj")(sg(v.db,0)+" dB")}; }
  if(st==="s1f"){ const f=r.nearest&&r.nearest.fault; if(r.ab&&f) return {url:r.ab,text:L("lsAlt")(r.rec.label,labelOf(f))}; }
  else if(r.ab&&st!=="s0"){ const b=r.box;
    /* 대역 A/B: 서버가 준 ab_band, 없으면 ARCH 7 의 ?ref=&lo=&hi= 로 만든다 */
    const band=b&&fin(b.f_lo)&&fin(b.f_hi)?(r.ab_band||(/[?&]lo=/.test(r.ab)?r.ab:r.ab+(r.ab.indexOf("?")<0?"?":"&")+"lo="+encodeURIComponent(b.f_lo)+"&hi="+encodeURIComponent(b.f_hi))):null;
    if(band) return {url:band,text:L("lsAbBand")(fmtBand(b.f_lo,b.f_hi))};
    return {url:r.ab,text:L("lsAbAll")}; }
  return r.audio?{url:r.audio,text:L("lsThis")}:null;
}
function boxFrac(box,disp,rec){
  if(!box||!disp||!fin(box.f_lo)||!fin(box.f_hi)) return null;
  const hop=disp.hop_s||0.01, total=Math.max(1,disp.cols|0)*hop;
  const t0=rec&&fin(rec.t0_s)?+rec.t0_s:((disp.t0_col|0)*hop);
  /* 엔진의 구간 번호는 1부터 세고 양 끝을 포함한다: 구간 k = 모터 시작(t0) 뒤 (k−1)·seg_s … k·seg_s
     (ENGINE_v1 §7 · ARCH §5). 그래서 상자는 t0 + (seg_lo−1)·seg_s 에서 t0 + seg_hi·seg_s 까지 — 앞은 t0 아래로 내리지 않는다. */
  const xa=(t0+segStart(box.seg_lo)*segS())/total, xb=(t0+(fin(box.seg_hi)?+box.seg_hi:((rec&&rec.segs)||0))*segS())/total;
  const flo=disp.f_lo||50, fhi=disp.f_hi||12000;
  const lf=f=>Math.log(Math.max(flo,Math.min(fhi,f))/flo)/Math.log(fhi/flo);
  const c=x=>Math.max(0,Math.min(1,x));
  let y0=1-lf(+box.f_hi), y1=1-lf(+box.f_lo);
  if(y1-y0<0.04){ const m=(y0+y1)/2; y0=m-0.02; y1=m+0.02; }
  return {x0:c(xa),x1:c(xb),y0:c(y0),y1:c(y1)};
}
function renderSpecCard(st){
  const r=S.result, lv=liveView(), seg=$("specSeg"), lb=$("bListen");
  const tabs=lv?[]:specTabs(st);
  if(!tabs.some(t=>t.k===S.tab&&!t.lock)) S.tab="a";
  if(lv||!r){
    seg.className="seg live";
    seg.innerHTML=`<button class="on" disabled>${esc(lv?L("tabLive"):L("tabNone"))}</button>`;
  }else{
    seg.className="seg";
    seg.innerHTML=tabs.map(t=>t.lock?`<button disabled aria-label="${esc(L("tabLocked")(t.t))}">${ICON.lock}${esc(t.t)}</button>`
      :`<button class="${S.tab===t.k?"on":""}" data-act="tab" data-v="${t.k}">${esc(t.t)}</button>`).join("");
  }
  const li=lv?null:listenInfo(st);
  lb.hidden=!li;
  if(li){ lb.innerHTML=ICON.play+esc(li.text); lb.dataset.url=li.url; lb.classList.toggle("playing",isPlaying(li.url)); bindPlayBtn(lb,li.url); }
  /* '다른 부분' 상자 — 파형 · 스펙트로그램 · dB 글자가 같은 구간을 가리킨다 */
  const box=curBox(), disp=curDisp(), bf=(!lv&&r&&S.tab==="a")?boxFrac(box,disp,r.rec):null;
  const sb=$("sBox"), sl=$("sLab");
  if(bf){
    Object.assign(sb.style,{left:(bf.x0*100)+"%",width:((bf.x1-bf.x0)*100)+"%",top:(bf.y0*100)+"%",height:((bf.y1-bf.y0)*100)+"%"});
    const v=curVariant(), band=fmtBand(box.f_lo,box.f_hi);
    sl.textContent=v?L("boxInj")(band,sg(v.db,0)+" dB"):L("boxDiff")(band,sg(box.mean_db,1)+" dB");
    const below=bf.y1<0.8;
    Object.assign(sl.style,{left:(Math.min(bf.x0,0.62)*100)+"%",top:below?`calc(${bf.y1*100}% + 8px)`:"",bottom:below?"":`calc(${(1-bf.y0)*100}% + 8px)`});
    sb.hidden=false; sl.hidden=false;
  }else{ sb.hidden=true; sl.hidden=true; }
  /* 탭 데이터 상태 문구 */
  const sm=$("specMsg"); let msg="";
  if(!lv&&!r) msg=L("specEmpty");
  else if(!lv&&(S.tab==="b"||S.tab==="c")){ const id=tabSrcId(st,S.tab); if(!(S.cmp&&S.cmp.id===id&&S.cmp.data)) msg=S.cmp&&S.cmp.err?L("recGone"):L("loading"); }
  else if(!lv&&S.tab==="d"&&!curDiff()) msg=L("noDiff");
  sm.hidden=!msg; sm.textContent=msg; sm.style.color=S.tab==="d"?"#625f62":"";
  $("specCap").textContent=specCaption(st,lv);
  const dispFor=S.tab==="a"?disp:null;
  const flo=(dispFor&&dispFor.f_lo)||(S.hello&&S.hello.disp&&S.hello.disp.f_lo)||50;
  const fhi=(dispFor&&dispFor.f_hi)||(S.hello&&S.hello.disp&&S.hello.disp.f_hi)||12000;
  const dur=r&&r.rec&&!lv?nf(r.rec.dur_s,0):nf(spanS(),0);
  if(!lv&&S.tab==="d"){
    const d=curDiff();
    $("specAxis").textContent=L("axDiff")(d?d.cols|0:(r&&r.rec?r.rec.segs|0:0),d?d.rows|0:30);
    $("specLegend").innerHTML=`<span class="leg"><span class="sw" style="background:#2f5d8a"></span>${esc(L("lgLess"))}`+
      `<span class="sw" style="background:#efedee"></span>${esc(L("lgWithin")(nf(diffMargin(),0)))}<span class="sw" style="background:#b24a05"></span>${esc(L("lgMore"))}</span>`;
  }else{
    $("specAxis").textContent=L("axSpec")(dur,fmtHz(flo),fmtHz(fhi));
    $("specLegend").innerHTML=`<span class="leg">${esc(L("weak"))}<span class="grad"></span>${esc(L("strong"))}</span>`;
  }
  $("specMeta").textContent=L("specMeta")(dur);
  /* 오른쪽 주파수 눈금 (파형 칸과 폭을 맞추느라 생긴 104px 자리를 쓴다) */
  const lf=f=>Math.log(f/flo)/Math.log(fhi/flo);
  $("fAxis").innerHTML=[10000,5000,2000,1000,500,200,100].filter(f=>f>flo*1.05&&f<fhi*0.97)
    .map(f=>`<span style="top:${((1-lf(f))*100).toFixed(1)}%">${f>=1000?f/1000+"k":f}</span>`).join("");
}
function specCaption(st,lv){
  const r=S.result;
  if(lv) return L("capSpecLive");
  if(!r||!r.rec) return L("capSpecIdle");
  const lab=r.rec.label, box=curBox(), v=curVariant();
  if(S.tab==="d"){ let t=L("capDiff")(nf(diffMargin(),0)); if(st==="diff") t+=" "+L("capDiffFew")(nNormal()); return t; }
  if(S.tab==="b"||S.tab==="c"){
    const id=tabSrcId(st,S.tab), o=labelOf(id);
    if(st==="s1f") return L("capNearRec")(lab,o);
    if(S.tab==="b"){ let t=L("capNearN")(lab,o); if(box&&box.sign>0) t+=" "+L("capNearNbox")(lab,fmtBand(box.f_lo,box.f_hi),o); return t; }
    return L("capNearF")(lab,o,storedOf(id));
  }
  if(st==="s0") return L("capS0")(lab);
  if(st==="s1f") return L("capS1f")(lab);
  if(v){ const inj=injInfo(); return L("capInj")(lab,fmtBand(inj.band[0],inj.band[1]),nf(segStart(inj.from_seg)*segS(),0),sg(v.db,0)+" dB",!!box); }
  if(box){ const seg=r.rec.segs|0, until=fin(box.seg_hi)&&seg&&box.seg_hi<seg?nf(box.seg_hi*segS(),0):null;
    return L("capBox")(nNormal(),fmtBand(box.f_lo,box.f_hi),nf(Math.abs(box.mean_db),1),box.sign<0||box.mean_db<0,nf(segStart(box.seg_lo)*segS(),0),until); }
  return L("capNoBox")(lab,isRefState(st),nf(diffMargin(),0));
}
ACT.tab=el=>{
  const st=demoState(); S.tab=el.dataset.v;
  const id=tabSrcId(st,S.tab); if(id) ensureCmp(id);
  renderAxes(st); renderSpecCard(st); markStatic();
};
ACT.listen=el=>{ const li=listenInfo(demoState()); if(li) playUrl(li.url,el); };
function ensureCmp(id){
  if(!id) return;
  if(S.cmp&&S.cmp.id===id&&(S.cmp.data||S.cmp.loading)) return;
  const rq=++S.cmpReq; S.cmp={id,loading:true,data:null};
  fetchRec(id).then(d=>{ if(rq!==S.cmpReq) return; S.cmp={id,data:d}; const st=demoState(); renderAxes(st); renderSpecCard(st); markStatic(); })
    .catch(e=>{ if(rq!==S.cmpReq) return; console.warn("[page] rec fetch failed",id,e); S.cmp={id,err:true}; renderSpecCard(demoState()); });
}
function prefetchCmp(){
  const r=S.result; if(!r||!r.nearest) return;
  const st=r.state;
  if(st==="s1f"&&r.nearest.fault) ensureCmp(r.nearest.fault);
  for(const id of [r.nearest.normal,r.nearest.fault]) if(id) fetchRec(id).catch(()=>{});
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
  const total=Math.max(n,disp.cols|0), PF=w/total;
  const hop=disp.hop_s||0.01, t0=fin(r.rec&&r.rec.t0_s)?Math.round(r.rec.t0_s/hop):(disp.t0_col|0);
  const nd=appliedNoiseDb();
  if(nd!=null){ const bh=Math.min(amp*0.30,Math.max(2,Math.pow(10,nd/20)*1.414*G*amp));
    g.strokeStyle="#55524f"; g.lineWidth=1.2; g.setLineDash([5,4]);
    g.beginPath(); g.moveTo(0,cy-bh+.5); g.lineTo(w,cy-bh+.5); g.moveTo(0,cy+bh-.5); g.lineTo(w,cy+bh-.5); g.stroke(); g.setLineDash([]); }
  const pPre=new Path2D(), pMot=new Path2D();
  const step=Math.max(1,Math.floor(1/Math.max(PF,1e-6)));     /* 한 px 에 프레임이 여럿이면 묶어서 min/max */
  for(let i=0;i<n;i+=step){
    let mn=0,mx=0; for(let j=i;j<Math.min(n,i+step);j++){ const e=env[j]; if(e[0]<mn) mn=e[0]; if(e[1]>mx) mx=e[1]; }
    const x=(i+step/2)*PF, lo=cy+Math.max(-amp,mn*G*amp), hi=cy+Math.min(amp,mx*G*amp);
    const pp=i<t0?pPre:pMot; pp.moveTo(x,lo); pp.lineTo(x,Math.max(hi,lo+1));
  }
  g.lineWidth=Math.max(1,PF*step*0.9);
  g.strokeStyle="#bdbbbc"; g.stroke(pPre);
  g.strokeStyle="#00a884"; g.stroke(pMot);
  if(t0>0&&t0<total){ g.strokeStyle="#00a884"; g.lineWidth=2; g.beginPath(); g.moveTo(t0*PF,cy-amp); g.lineTo(t0*PF,cy+amp); g.stroke(); }
}
function drawStaticSpec(){
  const o=CS; if(!o||!o.w) return;
  const g=o.g, w=o.w, h=o.h;
  const r=S.result, st=demoState();
  if(S.tab==="d"&&r){ drawDiff(g,w,h); return; }
  g.fillStyle="#440154"; g.fillRect(0,0,w,h);
  if(!r) return;
  let disp=null;
  if(S.tab==="a") disp=curDisp();
  else { const id=tabSrcId(st,S.tab); if(S.cmp&&S.cmp.id===id&&S.cmp.data) disp=S.cmp.data.disp; }
  if(!disp) return;
  const im=dispImage(disp);
  g.imageSmoothingEnabled=true; g.drawImage(im,0,0,im.width,im.height,0,0,w,h);
}
/* 차이 지도: 칸 = 1초 구간 × 30대역. 기준보다 큼 = 주황, 작음 = 파랑, 정상끼리 나는 차이(±3 dB) 안 = 비움 */
const HOT0=[244,207,169], HOT1=[178,74,5], COLD0=[201,219,238], COLD1=[47,93,138];
const mix=(a,b,t)=>`rgb(${a.map((x,i)=>Math.round(x+(b[i]-x)*t)).join(",")})`;
function drawDiff(g,w,h){
  g.fillStyle="#fff"; g.fillRect(0,0,w,h);
  const d=curDiff(); if(!d) return;
  const rows=d.rows|0, cols=d.cols|0; if(!rows||!cols) return;
  const byRow=Array.isArray(d.val)&&d.val.length===rows;           /* [row][col] 이 기본, [col][row] 도 받는다 */
  const at=(m,r,c)=>{ if(!Array.isArray(m)) return 0; const v=byRow?(m[r]&&m[r][c]):(m[c]&&m[c][r]); return fin(v)?+v:0; };
  const M=diffMargin(), cw=w/cols, ch=h/rows, gap=3;
  for(let r=0;r<rows;r++) for(let c=0;c<cols;c++){
    const fl=at(d.flag,r,c), v=at(d.val,r,c);
    g.fillStyle=fl>0?mix(HOT0,HOT1,Math.max(0,Math.min(1,(v-M)/4))):fl<0?mix(COLD0,COLD1,Math.max(0,Math.min(1,(-v-M)/4))):"#efedee";
    const y=h-(r+1)*ch;
    g.fillRect(c*cw+gap/2,y+gap/2,Math.max(1,cw-gap),Math.max(1,ch-gap));
  }
}

/* ── 소리의 지도 카드 ─────────────────────────────────────────
   기준이 있으면 극좌표: 반지름 = 판정 점수 s, 원 = 판정 기준 세 자리. 원 밖 점의 방향 = 가장 크게 다른 소리 쪽(불량 종류 아님).
   기준이 없으면(셋업 전 · 정상 1–4 · 불량만) 녹음끼리 거리로 펼친 그림(MDS)과 가장 닮은 쌍 · 가장 다른 쌍. */
const MW=460, MH=380, CX=185, CY=175;
const pct=(x,y)=>`left:${(x/MW*100).toFixed(2)}%;top:${(y/MH*100).toFixed(2)}%`;
const LVLKEY={"-1":"loose","0":"normal","1":"strict"};
function starPath(cx,cy,R=12,r=5){ let d=""; for(let i=0;i<10;i++){ const a=-Math.PI/2+i*Math.PI/5, q=i%2?r:R;
  d+=(i?"L":"M")+(cx+q*Math.cos(a)).toFixed(1)+","+(cy+q*Math.sin(a)).toFixed(1);} return d+"Z"; }
const diamond=(x,y,r=6.5)=>`M${x.toFixed(1)},${(y-r).toFixed(1)}L${(x+r).toFixed(1)},${y.toFixed(1)}L${x.toFixed(1)},${(y+r).toFixed(1)}L${(x-r).toFixed(1)},${y.toFixed(1)}Z`;
function mapAxisDeg(){ return Object.assign({},MAP_AXIS_DEG_DEFAULT,(S.hello&&S.hello.map_axis_deg)||{}); }
/* 기준은 적용됐지만 아직 검사 녹음이 없을 때: 셋업 기록의 점수로 점을 놓는다(원 안 방향은 뜻이 없다 — 이름 순 고정 각도). */
function derivedMap(){
  const sp=S.setup; if(!sp) return null;
  const am=(sp.applied&&sp.applied.map)||sp.map;
  if(am&&am.mode&&am.mode!=="empty") return am;
  const al=appliedLists(), pts=[];
  al.normals.forEach((x,i)=>{ if(fin(x.s)) pts.push({id:x.id,label:x.label,role:"normal",stored:false,r:+x.s,deg:-95+i*137.5,dir:false}); });
  al.faults.forEach((x,i)=>{ if(fin(x.s)) pts.push({id:x.id,label:x.label,role:"fault",stored:!!x.stored,r:+x.s,deg:-40+i*67,dir:false}); });
  return {mode:"polar",rings:S.dial.rings,points:pts,self:null,pairs:null};
}
/* 지금 그리는 지도 — 결과가 있으면 결과의 지도. 없으면 적용본의 지도: 기준이 있으면 극좌표(셋업 녹음의 점수),
   정상 1–4대 · 불량만이면 녹음끼리 거리로 펼친 그림(별 없이). 첫 검사 전에도 판정 줄의 '견준 그림' 이 보이게(F16). */
function curMap(st){
  const r=S.result;
  if(r&&r.map&&r.map.mode) return r.map;
  if(isRefState(st)) return derivedMap();
  const am=S.setup&&S.setup.applied&&S.setup.applied.map;
  return am&&am.mode==="mds"&&Array.isArray(am.points)&&am.points.length?Object.assign({},am,{self:null}):null;
}
function renderMapCard(st){
  const r=S.result;
  $("mapSub").textContent=st==="s1f"?L("mapSubF"):st==="s0"?L("mapSubS0"):st==="diff"?L("mapSubDiff")(nNormal()):L("mapSubRef");
  renderStrip(st);
  const mp=curMap(st);
  let out={svg:"",labs:"",leg:[]};
  if(mp&&mp.mode==="polar") out=polarMap(st,mp);
  else if(mp&&mp.mode==="mds"&&((mp.points&&mp.points.length)||mp.self)) out=mdsMap(st,mp);
  else out=emptyMap(st);
  $("mapSvg").innerHTML=out.svg; $("mapLabs").innerHTML=out.labs;
  $("mapSvg").setAttribute("aria-label",out.aria||L("tMap"));
  $("mapLegend").innerHTML=out.leg.join("");
  const pb=$("pairBtns");
  if(mp&&mp.mode==="mds"&&mp.pairs&&(mp.pairs.near||mp.pairs.far)){
    const b=(k,ids)=>ids&&ids.length===2?`<button class="pbtn${S.pair===k?" sel":""}" data-act="pair" data-v="${k}">${ICON.play}${esc(L(k==="near"?"pairNear":"pairFar")(labelOf(ids[0]),labelOf(ids[1])))}</button>`:"";
    pb.innerHTML=b("near",mp.pairs.near)+b("far",mp.pairs.far); pb.hidden=false;
  }else{ pb.innerHTML=""; pb.hidden=true; }
  /* 마름모 문장은 감도 시연이 있을 결과에만 — 결과가 없거나(첫 검사 전 · 입력을 바꾼 뒤) 보류면 기준 설명만 */
  $("mapCap").textContent=mp&&mp.mode==="polar"?(st==="s1n"&&r&&r.rec&&!isHeld(r)?L("capMapS1n")(r.rec.label):L("capMapRef"))
    :mp&&mp.mode==="mds"&&out.svg?L("capMapMds"):(r?L("capMapS0"):L("capMapNone"));
  renderBottom(st);
}
function polarMap(st,mp){
  const pos=S.dial.pos, rings=Object.assign({},S.dial.rings,mp.rings||{});
  const RL=+rings["-1"]||2.4, RN=+rings["0"]||1.8, RS=+rings["1"]||1.4;
  const K=56*2.4/Math.max(2.4,RL,RN,RS), R0=Math.max(RL,RN,RS)*K, RMAX=Math.max(RL,RN,RS)*1.27;
  const P=(rr,deg)=>{ const a=(fin(deg)?deg:0)*Math.PI/180, q=Math.min(+rr,RMAX)*K; return [CX+q*Math.cos(a),CY+q*Math.sin(a)]; };
  let svg="", labs=[];
  /* 5축 눈금: 바깥 원 바로 밖 짧은 선 + 이름. '점선 밖' 인 축의 이름은 테두리 */
  const deg=mapAxisDeg(), axOut=axByKey(curAxes());
  for(const key of AXES){ const th=(+deg[key])*Math.PI/180;
    svg+=`<line x1="${(CX+1.03*R0*Math.cos(th)).toFixed(1)}" y1="${(CY+1.03*R0*Math.sin(th)).toFixed(1)}" x2="${(CX+1.13*R0*Math.cos(th)).toFixed(1)}" y2="${(CY+1.13*R0*Math.sin(th)).toFixed(1)}" stroke="#8a8789" stroke-width="2.6" stroke-linecap="round"/>`;
    const on=!liveView()&&st!=="s1f"&&axOut[key]&&axOut[key].out===true;
    labs.push(`<span class="lab ax${on?" on":""}" style="${pct(CX+1.25*R0*Math.cos(th),CY+1.25*R0*Math.sin(th))}">${esc(L("axMap_"+key))}</span>`); }
  /* 원: 느슨 · 엄격은 회색 점선, 지금 자리는 청록 실선 (click 의 원 문법) */
  for(const rr of [RL,RS]) svg+=`<circle cx="${CX}" cy="${CY}" r="${(rr*K).toFixed(1)}" fill="none" stroke="#c9c7c8" stroke-width="1.4" stroke-dasharray="4 5"/>`;
  const rc=ringOf(pos)||RN;
  svg+=`<circle cx="${CX}" cy="${CY}" r="${(rc*K).toFixed(1)}" fill="#00a884" fill-opacity="0.07" stroke="#00a884" stroke-width="2.5"/>`;
  [[-1,RL],[0,RN],[1,RS]].forEach(([p,rr])=>labs.push(`<span class="lab ring${p===pos?" on":""}" style="${pct(CX-0.588*rr*K,CY+0.809*rr*K)}">${esc(L(LVLKEY[String(p)]))}</span>`));
  const pts=mp.points||[], nN=pts.filter(p=>p.role==="normal").length;
  if(nN) labs.push(`<span class="lab ttl" style="${pct(CX,CY-R0-25)}">${esc(L("mapTitle")(nN))}</span>`);
  const r=S.result, far=r&&r.verdict?r.verdict.far_ref:null;
  let farLab=far; if(!farLab){ let mx=-1; for(const p of pts) if(p.role==="normal"&&fin(p.r)&&p.r>mx){ mx=p.r; farLab=p.label; } }
  let anyStored=false, anyFault=false;
  for(const p of pts){ if(!fin(p.r)) continue; const [x,y]=P(p.r,p.deg);
    if(p.role==="normal"){ svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="#5f5c5e"/>`;
      if(farLab&&p.label===farLab&&isRefState(st)) labs.push(`<span class="lab c" style="${pct(x+14,y-9)};color:#333132">${esc(p.label)}</span>`); }
    else if(p.role==="fault"){ anyFault=true;
      if(p.stored){ anyStored=true; svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5.5" fill="#fff" stroke="#c2570c" stroke-width="3"/>`; }
      else svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="6.5" fill="#c2570c"/>`;
      labs.push(`<span class="lab f" style="${pct(x+(x>CX+150?-28:10),y-8)}">${esc(p.label)}</span>`); }
    else svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="#fff" stroke="#8a8789" stroke-width="2"/>`;
  }
  const self=mp.self&&fin(mp.self.r)?mp.self:null;
  let sx=null, sy=null;
  if(self){ [sx,sy]=P(self.r,self.deg); }
  /* 감도 시연(정상만): 이 녹음에 변화를 섞으면 가는 세 자리. 지금 자리 원 안 = 청록, 밖 = 주황, 고른 것은 채움 */
  const lad=st==="s1n"?(curLadder()||[]):[];      /* 같은 녹음 · 같은 적용본 · 보류 아님(F8 · F9) */
  let anyIn=false, anyOut=false, lp=[];
  if(lad.length&&self){
    lp=lad.map(v=>fin(v.s)?P(v.s,v.deg):null);
    const path="M"+sx.toFixed(1)+","+sy.toFixed(1)+lp.filter(Boolean).map(p=>"L"+p[0].toFixed(1)+","+p[1].toFixed(1)).join("");
    svg+=`<path d="${path}" fill="none" stroke="#8a8789" stroke-width="1.4" stroke-dasharray="2 5"/>`;
    lad.forEach((v,i)=>{ const p=lp[i]; if(!p) return; const inn=varIn(v,pos,rc);
      if(inn===true) anyIn=true; else if(inn===false) anyOut=true;
      const col=inn===true?"#00796b":inn===false?"#b24a05":"#8a8789";
      svg+=`<path d="${diamond(p[0],p[1])}" fill="${S.sel===i+1?col:"#fff"}" stroke="${col}" stroke-width="2.6"/>`;
      labs.push(`<span class="lab c mono" style="${pct(p[0],p[1]+16)};font-size:11px;font-weight:500;color:#333132">${esc(sg(v.db,0))}</span>`); });
  }
  if(self){
    svg+=`<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="19" fill="#1f1d1e" fill-opacity="0.09"/><path d="${starPath(sx,sy)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.5"/>`;
    if(+self.r>RMAX){ const a=(self.deg||0)*Math.PI/180, ex=sx+24*Math.cos(a), ey=sy+24*Math.sin(a);
      svg+=`<path d="M${(ex-5*Math.sin(a)).toFixed(1)},${(ey+5*Math.cos(a)).toFixed(1)}L${(ex+7*Math.cos(a)).toFixed(1)},${(ey+7*Math.sin(a)).toFixed(1)}L${(ex+5*Math.sin(a)).toFixed(1)},${(ey-5*Math.cos(a)).toFixed(1)}" fill="none" stroke="#1f1d1e" stroke-width="2"/>`; }
    const lt=L("starLab")(self.label||(r&&r.rec?r.rec.label:""),false);
    const l0=lp.find(Boolean);                      /* 마름모 길과 반대쪽에 이름을 단다 */
    const left=l0?(l0[0]>=sx):(sx>MW-95);
    labs.push(`<span class="lab star" style="${pct(left?sx-17:sx+17,sy-12)};${left?"transform:translateX(-100%)":""}">${esc(lt)}</span>`);
  }
  const leg=[legItem(MK.normal,L("lgMapNormal"))];
  if(st!=="s1n"){ if(anyFault) leg.push(legItem(MK.fault,L("lgMapFault"))); if(anyStored) leg.push(legItem(MK.stored,L("lgMapStored"))); }
  if(self) leg.push(legItem(MK.star,isRefState(st)?L("lgMapStarIns"):L("lgMapStarRec")));
  if(lad.length){ leg.push(legItem(MK.diaIn,L("lgDiaIn"))); leg.push(legItem(MK.diaOut,L("lgDiaOut"))); }
  leg.push(legItem(MK.tick,L("lgTick")));
  return {svg,labs:labs.join(""),leg,aria:L("ariaPolar")};
}
function mdsMap(st,mp){
  const XY=(x,y)=>[230+(fin(x)?+x:0)*165, 188+(fin(y)?+y:0)*128];
  const pts=mp.points||[], self=mp.self||null, byId={};
  for(const p of pts) byId[p.id]=p; if(self) byId[self.id]=self;
  let svg="", labs=[];
  const pair=(ids,kind)=>{ if(!ids||ids.length!==2||!byId[ids[0]]||!byId[ids[1]]) return null;
    const a=XY(byId[ids[0]].x,byId[ids[0]].y), b=XY(byId[ids[1]].x,byId[ids[1]].y), on=S.pair===kind;
    svg+=`<line x1="${a[0].toFixed(1)}" y1="${a[1].toFixed(1)}" x2="${b[0].toFixed(1)}" y2="${b[1].toFixed(1)}" stroke="${on?"#00796b":"#b9b6b8"}" stroke-width="${on?3.2:1.6}"${kind==="far"?' stroke-dasharray="5 6"':""}/>`;
    return [a,b]; };
  const pr=mp.pairs||{};
  const ef=pair(pr.far,"far"), en=pair(pr.near,"near");
  /* 쌍 이름은 선의 가운데에서 수직으로 비켜, 다른 쌍의 선과 반대쪽에 놓는다(목업: 닮은 쌍 오른쪽 · 다른 쌍 왼쪽) */
  const mid=e=>[(e[0][0]+e[1][0])/2,(e[0][1]+e[1][1])/2];
  const side=(e,away,w)=>{ const m=mid(e); let nx=-(e[1][1]-e[0][1]), ny=e[1][0]-e[0][0]; const l=Math.hypot(nx,ny)||1; nx/=l; ny/=l;
    if(away&&nx*(away[0]-m[0])+ny*(away[1]-m[1])>0){ nx=-nx; ny=-ny; }
    return [m[0]+nx*(w/2+10), m[1]+ny*16]; };
  if(en) labs.push(`<span class="lab c" style="${pct(...side(en,ef?mid(ef):null,70))};font-weight:700;color:#00695c">${esc(L("nearPair"))}</span>`);
  if(ef) labs.push(`<span class="lab c" style="${pct(...side(ef,en?mid(en):null,70))};color:#625f62">${esc(L("farPair"))}</span>`);
  let sx=null, sy=null; if(self) [sx,sy]=XY(self.x,self.y);
  let anyF=false, anyS=false, anyN=false, anyT=false;
  for(const p of pts){ const [x,y]=XY(p.x,p.y);
    if(p.role==="fault"){ anyF=true; if(p.stored){ anyS=true; svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="6" fill="#fff" stroke="#c2570c" stroke-width="3"/>`; }
      else svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="7" fill="#c2570c"/>`; }
    else if(p.role==="normal"){ anyN=true; svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5.5" fill="#5f5c5e"/>`; }
    else { anyT=true; svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5.5" fill="#fff" stroke="#8a8789" stroke-width="2"/>`; }
    /* 별 쪽으로 붙은 점은 이름을 반대편에(별 이름 · 쌍 이름과 겹치지 않게) */
    const nearStar=(sx!=null&&((x>sx-8&&x<sx+70&&Math.abs(y-sy)<26)||(x<sx&&sx-x<80&&Math.abs(y-sy)<60)))||x>MW-60;
    const col=p.role==="fault"?"color:#8f3f06;font-weight:700;font-size:13px":"color:#625f62;font-weight:700";
    labs.push(`<span class="lab" style="${pct(nearStar?x-30:x+12,y-8)};${col}">${esc(p.label)}</span>`);
  }
  if(self){
    svg+=`<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="19" fill="#1f1d1e" fill-opacity="0.09"/><path d="${starPath(sx,sy)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.5"/>`;
    const r=S.result, stored=r&&r.rec&&r.rec.role==="fault"&&storedOf(r.rec.id);
    const left=sx>MW-150;
    labs.push(`<span class="lab star" style="${pct(left?sx-17:sx+17,sy+6)};${left?"transform:translateX(-100%)":""}">${esc(L("starLab")(self.label||"",stored))}</span>`);
  }
  labs.push(`<span class="lab" style="left:0;bottom:0;display:inline-flex;align-items:center;gap:8px;color:#625f62"><span style="width:44px;height:0;border-top:2px solid #8a8789;display:inline-block"></span>${esc(L("closerSimilar"))}</span>`);
  const leg=[];
  if(anyN) leg.push(legItem(MK.normal,L("lgMapNormal")));
  if(anyF) leg.push(legItem(MK.fault,L("lgMapFaultS")));
  if(anyS) leg.push(legItem(MK.stored,L("stored")));
  if(anyT) leg.push(legItem(MK.test,L("lgMapTest")));
  if(self) leg.push(legItem(MK.star,L("lgMapStarRec")));
  return {svg,labs:labs.join(""),leg,aria:L("ariaMds")};
}
function emptyMap(st){
  const r=S.result, rings=[+S.dial.rings["-1"]||2.4,+S.dial.rings["0"]||1.8,+S.dial.rings["1"]||1.4];
  let svg=rings.map(rr=>`<circle cx="200" cy="205" r="${(rr*46).toFixed(1)}" fill="none" stroke="#dddbdc" stroke-width="1.4" stroke-dasharray="3 6"/>`).join("");
  const labs=[`<span class="lab c" style="${pct(200,205)};color:#8a8789">${esc(L("emptyCenter"))}</span>`,
              `<span class="lab c" style="${pct(200,54)};color:#625f62">${esc(L("emptyTop"))}</span>`];
  if(r&&r.rec){ svg+=`<circle cx="380" cy="76" r="19" fill="#1f1d1e" fill-opacity="0.09"/><path d="${starPath(380,76)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.5"/>`;
    labs.push(`<span class="lab star" style="${pct(305,100)}">${esc(L("starNoPlace")(r.rec.label))}</span>`); }
  return {svg,labs:labs.join(""),leg:[],aria:L("ariaEmpty")};
}
ACT.pair=el=>{
  S.pair=el.dataset.v;
  const mp=curMap(demoState()), ids=mp&&mp.pairs?mp.pairs[S.pair]:null;
  if(ids&&ids.length===2) playUrl(`/rec/${encodeURIComponent(ids[0])}/ab.wav?ref=${encodeURIComponent(ids[1])}`,el);
  renderMapCard(demoState());
  const nb=document.querySelector(`#pairBtns [data-v="${S.pair}"]`); if(nb) bindPlayBtn(nb,AEL_URL);
};

/* 판정 줄: 상태 tag + 문장(코드 · 숫자로 조립) + 필요하면 셋업으로 가는 버튼 · 감도 시연 고르기 */
function axesOutNames(){ const a=axByKey(curAxes()); return AXES.filter(k=>a[k]&&a[k].out===true).map(k=>L("axName_"+k)); }
function joinAnd(names){ if(names.length===1) return names[0]; if(LANG!=="ko") return names.length===2?names[0]+" and "+names[1]:names.join(", "); if(names.length===2) return names[0]+josa(names[0],"과","와")+" "+names[1]; return names.join(" · "); }
function verdictNow(){
  const r=S.result; if(!r||!r.verdict) return null;
  const vd=r.verdict;
  if(vd.kind!=="in"&&vd.kind!=="out") return vd.kind;
  if(vd.ring_in&&vd.ring_in[String(S.dial.pos)]!=null) return vd.ring_in[String(S.dial.pos)]?"in":"out";
  const rr=ringOf(S.dial.pos); if(fin(vd.s)&&rr!=null) return +vd.s<=rr?"in":"out";
  return vd.kind;
}
function renderStrip(st){
  const r=S.result, el=$("vStrip"), lv=liveView();
  let cls="vstrip", row="", extra="";
  const prev=r&&r.rec&&lv?`<span class="chip prev">${esc(L("prevRes")(r.rec.label))}</span>`:"";
  const cta=(k)=>`<button class="cta" data-act="openSetup">${esc(L(k))}${ICON.arrow}</button>`;
  if(st==="s0"){ row=`${prev}<span class="tag lock">${ICON.lock}${esc(L("tagS0"))}</span><span class="sent">${esc(L("sentS0"))}</span>${cta("ctaOpen")}`; }
  else if(st==="s1f"){
    const mp=curMap(st), pr=mp&&mp.pairs, n=mp?((mp.points||[]).length+(mp.self?1:0)):nFault();
    let s=L("sentS1f")(n);
    if(pr&&pr.near&&pr.far&&pr.near.length===2&&pr.far.length===2){
      const a=labelOf(pr.near[0]), b=labelOf(pr.near[1]), c=labelOf(pr.far[0]), d=labelOf(pr.far[1]);
      s+=" "+L("sentPairs")(a,b,c,d);
      if(storedOf(pr.near[0])&&storedOf(pr.near[1])) s+=" "+L("sentPairStored")(a,b);
    }
    row=`${prev}<span class="tag lock">${ICON.lock}${esc(L("tagLock"))}</span><span class="sent">${esc(s)}</span>${cta("ctaNormals")}`;
  }else if(st==="diff"){
    row=`${prev}<span class="tag tryin">${esc(L("tagDiff"))}</span><span class="sent">${esc(L("sentDiff")(nNormal()))}</span>${cta("ctaMore")}`;
  }else if(!r||!r.rec){
    row=`<span class="tag wait">${esc(L("tagWait"))}</span><span class="sent">${esc(lv?L("sentWaitLive"):L("sentWait"))}</span>`;
  }else{
    const vd=r.verdict||{}, k=verdictNow(), lab=r.rec.label, v=curVariant(), n=nNormal();
    if(v){
      const inn=varIn(v,S.dial.pos), dbt=sg(v.db,0)+" dB";
      if(inn===null) row=`<span class="tag hold">${ICON.warn}${esc(L("tagHold"))}</span><span class="sent">${esc(L("sentTryHold")(lab,dbt))}</span>`;
      else row=`<span class="tag ${inn?"tryin":"tryout"}">${esc(inn?L("tagTryIn"):L("tagTryOut"))}</span><span class="sent">${esc(inn?L("sentTryIn")(lab,dbt):L("sentTryOut")(lab,dbt))}</span>`;
    }else if(k==="hold"){
      row=`${prev}<span class="tag hold">${ICON.warn}${esc(L("tagHold"))}</span><span class="sent">${esc(L("hold_"+(vd.hold||"x")))}</span>`;
    }else if(k==="in"){
      const strict=ringOf(1), ratio=fin(vd.far_ratio)?+vd.far_ratio:null;
      let s;
      if(fin(vd.s)&&strict!=null&&+vd.s<=strict) s=L("sentInCore")(lab,n);
      else if(ratio!=null&&ratio>=1) s=L("sentInFar")(lab,vd.far_ref||"",nf(ratio,1));
      else s=L("sentIn")(lab,n,vd.far_ref||"");
      row=`${prev}<span class="tag">${esc(L("tagIn"))}</span><span class="sent">${esc(s)}</span>`;
    }else{
      cls+=" out";
      const ratio=fin(vd.far_ratio)?+vd.far_ratio:null, names=axesOutNames();
      let s=ratio!=null&&vd.far_ref?(ratio>=1?L("sentOut")(vd.far_ref,nf(ratio,1)):L("sentOutNear")(vd.far_ref,nf(ratio,1))):L("sentOutPlain");
      s+=" "+(names.length?L("sentAxes")(joinAnd(names)):L("sentNoAxis"));
      row=`${prev}<span class="tag out">${esc(L("tagOut"))}</span><span class="sent">${esc(s)}</span>`;
    }
    /* 감도 시연 고르기 — 보류 결과에는 없다(섞은 소리도 모두 보류). 사다리가 비어 돌아왔으면(계산 실패) 줄을 내린다.
       서버는 검사 녹음(role test)에만 섞은 소리를 계산한다 — 셋업 녹음 결과에 줄을 띄우면 '계산하는 중…' 이 끝나지 않는다. */
    const tryOk=st==="s1n"&&variantsExpected(r);
    const lad=tryOk?curLadder():null;
    if(tryOk&&!(lad&&!lad.length)){
      const have=!!(lad&&lad.length);
      const names=[L("selOrig")(lab)].concat(have?lad.map(x=>sg(x.db,0)+" dB"):[]);
      extra=`<div class="tryrow"><b>${esc(L("tryHead"))}</b><span class="note">${esc(have?L("tryNote"):L("tryWait"))}</span>`+
            `<div class="seg" role="group">${names.map((t,i)=>`<button class="${S.sel===i?"on":""}" data-act="sel" data-v="${i}">${esc(t)}</button>`).join("")}</div></div>`;
    }
  }
  if(r&&r.state&&S.setup&&S.setup.state&&r.state!==S.setup.state) extra+=`<div class="note">${esc(L("staleRef"))}</div>`;
  el.className=cls;
  el.innerHTML=`<div class="vrow">${row}</div>${extra}`;
}
ACT.sel=el=>{ S.sel=+el.dataset.v||0; renderAll(); markStatic(); };

/* 판정 기준(dial) · 셋업 녹음을 지금 기준으로 다시 잰 것 */
function dialHtml(pos){
  const P=[0.2,0.5,0.85][pos+1]!=null?[0.2,0.5,0.85][pos+1]:0.5, th=Math.PI-P*Math.PI;
  const kx=80+60*Math.cos(th), ky=90-60*Math.sin(th);
  const pills=[-1,0,1].map(p=>`<button class="${p===pos?"on":""}" data-act="dial" data-v="${p}">${esc(L(LVLKEY[String(p)]))}</button>`).join("");
  return `<div class="dial"><span class="dialhead"><b>${esc(L("dialT"))}</b><span class="note">${esc(L("dialNote"))}</span></span>`+
    `<svg width="150" height="92" viewBox="0 0 160 98" role="img" aria-label="${esc(L("dialAria"))}"><path d="M20,90 A60,60 0 0,1 140,90" fill="none" stroke="#ebe9ea" stroke-width="12" stroke-linecap="round"/>`+
    `<path d="M20,90 A60,60 0 0,1 ${kx.toFixed(1)},${ky.toFixed(1)}" fill="none" stroke="#00a884" stroke-width="12" stroke-linecap="round"/>`+
    `<circle cx="${kx.toFixed(1)}" cy="${ky.toFixed(1)}" r="8" fill="#fff" stroke="#00796b" stroke-width="3"/></svg>`+
    `<div class="dialname">${esc(L(LVLKEY[String(pos)]))}</div><div class="lvls" role="group">${pills}</div>`+
    (S.dial.example!==false?`<span class="chip ex" title="${esc(L("exTitle"))}">${esc(L("exChipDial"))}</span>`:"")+`</div>`;
}
ACT.dial=el=>{ const p=+el.dataset.v; if(p===S.dial.pos) return; send({cmd:"dial",pos:p}); };   /* 서버가 dial 로 확정한다 (click) */
H.dial=function(m){ if(m.pos!=null) S.dial.pos=+m.pos; if(m.rings) S.dial.rings=m.rings; S.lastToggle=0; renderAll(); };
function uchips(list,ring,stored){
  return list.map(x=>{ const out=fin(x.s)&&ring!=null&&+x.s>ring;
    return `<span class="uchip${out?" out":""}" title="${fin(x.s)?esc(L("scoreTip")(nf(x.s,2))):""}">${stored&&x.stored?'<span class="ring8"></span>':""}${esc(x.label)}</span>`; }).join("");
}
function renderBottom(st){
  const el=$("mapBottom"), sp=S.setup||{}, pos=S.dial.pos, ring=ringOf(pos);
  /* 적용본 목록(엔진이 실제로 쓴 정상 · 점수를 매긴 견본) — 초안을 고쳐도 적용 전까지 분모가 바뀌지 않는다(F7).
     '기준 정상 N대' 의 N 은 서로 다른 모터 수다(같은 파일을 여러 번 넣어도 한 대 — F6). */
  const al=appliedLists(), normals=al.normals, faults=al.faults, nN=nNormal()||normals.length;
  if(isRefState(st)){
    const nOut=normals.filter(x=>fin(x.s)&&+x.s>ring).length;
    let h=`<div class="rechk">`;
    if(st==="s2"){
      const fOut=faults.filter(x=>fin(x.s)&&+x.s>ring).length;
      h+=`<span class="hd">${esc(L("rechkS2"))}</span>`;
      h+=`<div class="cg"><div class="h"><b>${esc(L("cgFaults")(faults.length))}</b><span>${esc(L("outCount")(fOut))}</span></div><div class="uchips">${uchips(faults,ring,true)}</div></div>`;
      h+=`<div class="cg"><div class="h"><b>${esc(L("cgNormals")(nN))}</b><span>${esc(L("outCount")(nOut))}</span></div><div class="uchips">${uchips(normals,ring,false)}</div></div>`;
      /* 제안 문장은 'ok'(자리 있음)와 'none'(정상을 모두 안에 두는 자리 없음)에만. no_split(어느 자리도 견본을 못 가름) ·
         no_faults · few_normals · 모르는 값이면 쓰지 않는다 — 가르지 못한 자리를 '가장 많이 가른다' 고 하지 않게(C3). */
      const pr=sp.proposal||{};
      if(pr.reason==="ok"&&pr.pos!=null) h+=`<div class="nrow"><i>${ICON.info}</i><span><strong>${esc(L("propOk")(L(LVLKEY[String(pr.pos)])))}</strong> ${esc(L("propWhy"))} ${esc(L("propCaveat")(nN+faults.length))}</span></div>`;
      else if(pr.reason==="none") h+=`<div class="nrow orange"><i>${ICON.warn}</i><span>${esc(L("propNone"))} ${esc(L("propCaveat")(nN+faults.length))}</span></div>`;
      const strict=Math.min(+(S.dial.rings["-1"]||9),+(S.dial.rings["0"]||9),+(S.dial.rings["1"]||9));
      const always=faults.filter(x=>fin(x.s)&&+x.s<=strict).map(x=>x.label);
      if(always.length) h+=`<div class="nrow orange"><i>${ICON.warn}</i><span>${esc(L("alwaysIn")(always.join(" · "),faults.length))}</span></div>`;
      const stored=faults.filter(x=>x.stored).map(x=>x.label);
      if(stored.length) h+=`<div class="nrow amber"><i>${ICON.warn}</i><span>${esc(L("storedNote")(stored.join(" · ")))}</span></div>`;
      h+=`<span class="note">${esc(L("fixedSamples"))}</span>`;
    }else{
      /* 섞은 변화 묶음 — 보류 결과에는 없다(섞은 소리도 모두 보류). in[pos] 가 null 인 칸은 '밖' 이 아니라 보류(F9). */
      const r=S.result, held=isHeld(r), want=variantsExpected(r), lad=want?curLadder():null;
      h+=`<span class="hd">${esc(L("rechkS1n"))}</span>`;
      if(lad&&lad.length){
        const ins=lad.map(v=>varIn(v,pos,ring)), first=ins.indexOf(false);
        const head=first>=0?L("ladderFrom")(sg(lad[first].db,0)+" dB"):(ins.every(x=>x===true)?L("ladderAllIn"):L("ladderHold"));
        h+=`<div class="cg"><div class="h"><b>${esc(L("cgLadder")(lad.length))}</b><span>${esc(head)}</span></div>`+
           `<div class="uchips">${lad.map((v,i)=>`<span class="uchip${ins[i]===false?" out":ins[i]===null?" hold":""}">${esc(sg(v.db,0)+" dB")}</span>`).join("")}</div></div>`;
      }else if(want&&!held&&lad===null) h+=`<div class="cg"><div class="h"><b>${esc(L("cgLadder")(3))}</b><span>${esc(L("tryWait"))}</span></div></div>`;
      h+=`<div class="cg"><div class="h"><b>${esc(L("cgNormals")(nN))}</b><span>${esc(L("outCount")(nOut))}</span></div><div class="uchips">${uchips(normals,ring,false)}</div></div>`;
      let far=null, mx=-1; for(const x of normals) if(fin(x.s)&&+x.s>mx){ mx=+x.s; far=x.label; }
      if(far&&nN>=5) h+=`<div class="nrow"><i>${ICON.info}</i><span>${esc(L("farNormal")(far,nN))}</span></div>`;
      h+=`<div class="nrow amber"><i>${ICON.warn}</i><span>${esc(L("fixedInject"))}</span></div>`;
    }
    h+=`</div>`;
    el.className="bottom"; el.innerHTML=dialHtml(pos)+h; return;
  }
  el.className="bottom col";
  const row=(num,tx,on,wide)=>`<div class="steprow${on?" on":""}"><span class="num${wide?" w":""}">${esc(num)}</span><span>${esc(tx)}</span></div>`;
  if(st==="s1f"){
    el.innerHTML=`<div class="dialhead"><b>${esc(L("dialT"))}</b><span class="note">${esc(L("dialLockF"))}</span></div>`+
      row(L("n1"),L("unl1"))+row(L("n5"),L("unl5F"))+`<span class="note">${esc(L("savedAsSamples")(nFault()||faults.length))}</span>`;
  }else if(st==="diff"){
    const n=nNormal();
    el.innerHTML=`<div class="dialhead"><b>${esc(L("dialT"))}</b><span class="note">${esc(L("dialLockDiff"))}</span></div>`+
      row(L("nN")(n),L("unl1On"),true)+row(L("n5"),L("unl5"))+`<span class="note">${esc(L("moreToOpen")(Math.max(0,5-n)))}</span>`;
  }else{
    el.innerHTML=`<b>${esc(L("s0BottomT"))}</b>`+row(L("s0r1k")(nf(noiseS(),0)),L("s0r1"),false,true)+row(L("s0r2k"),L("unl1"),false,true)+
      row(L("s0r3k"),L("s0r3"),false,true)+row(L("s0r4k"),L("s0r4"),false,true);
  }
}

/* ── 결과 메시지 ───────────────────────────────────────────── */
H.result=function(m){
  if(!acceptRev(m)) return;              /* 재개 뒤에 도착한 낡은 결과는 버린다 */
  /* 같은 녹음이라도 다른 적용본(applied_rev)으로 다시 잰 결과면 새 보기다 — 원래 보기로 돌리고 옛 감도 시연을 버린다.
     안 그러면 새 기준의 지도(원 안) 옆에 옛 기준의 '섞은 소리 · 범위 밖' 이 남는다(F8). */
  const same=!!(S.result&&S.result.rec&&m.rec&&S.result.rec.id===m.rec.id&&S.result.applied_rev===m.applied_rev);
  /* 셋업의 방 소음 카드 '모터 소리는 이 소음보다 N dB 크다' 는 입력을 바꿔(result_clear) 결과가 내려가도 남긴다 —
     이 결과가 잰 방 소음(level.noise_id)과 카드의 소음이 같을 때만(초안에 새로 녹음한 소음이면 그 값은 낡았다, r86 K1) */
  if(m.level&&fin(m.level.over_noise_db)){ const nid=overNoiseId(m.level); S.lastOver=nid?{v:+m.level.over_noise_db,noise:nid}:null; }
  S.result=m; S.paused=true; S.phase="result"; S.rgain=null;
  if(!same){ resetResultView(); S.variants=null; stopResultAudio(); }   /* 새 기준으로 다시 잰 결과면 옛 섞은 소리 · A/B 도 멈춘다 */
  if(m.session_rev!=null) S.sessionRev=m.session_rev;
  if(m.counts) S.counts=m.counts;
  if(m.dial!=null&&fin(+m.dial)) S.dial.pos=+m.dial;
  stopMonitor();
  prefetchCmp();
  renderAll(); markStatic();
};
/* 보여 주던 녹음이 서버에서 사라졌으면(세션 비우기 · 셋업 녹음 지우기) 화면에서도 내린다.
   서버는 이때 따로 알리지 않는다 — counts 와 셋업 목록으로 알아챈다. 명시적인 result_clear 가 오면 그것도 받는다. */
function dropStaleResult(){
  const r=S.result; if(!r||!r.rec) return false;
  let gone=!!(S.counts&&(S.counts.total|0)===0);
  if(!gone&&(r.rec.role==="normal"||r.rec.role==="fault")&&S.setup){
    const ids=(S.setup.normals||[]).concat(S.setup.faults||[]).map(x=>x.id);
    gone=ids.indexOf(r.rec.id)<0;
  }
  if(!gone) return false;
  S.result=null; S.variants=null; resetResultView(); return true;
}
/* 입력을 바꾸면 서버가 직전 결과를 내린다(result_clear) — 새 입력 이름 옆에 옛 모터의 판정이 남지 않게. 화면은 대기로. */
/* 셋업을 다시 적용했는데 그 결과를 새 기준으로 다시 잴 수 없을 때도 온다(r86 K5) — 옛 기준의 판정을 새 기준 이름 옆에 두지 않는다.
   그 결과의 A/B · 섞은 소리도 멈춘다(멈출 버튼이 같이 사라진다). */
H.result_clear=function(){ S.result=null; S.variants=null; resetResultView(); stopResultAudio(); if(S.phase==="result") S.phase="standby"; renderAll(); markStatic(); };
H.variants=function(m){
  if(!S.result||!S.result.rec||m.rec_id!==S.result.rec.id) return;    /* 다른 녹음의 감도 시연은 버린다 */
  if(m.applied_rev!=null&&S.result.applied_rev!=null&&m.applied_rev!==S.result.applied_rev) return;   /* 옛 기준으로 잰 것도(F8) */
  S.variants=m;
  if(S.sel>((m.ladder||[]).length)) S.sel=0;
  renderAll(); markStatic();
};

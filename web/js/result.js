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
/* 녹음 체크: 통과면 화면에 아무것도 두지 않는다(올리면 '녹음 체크 통과'). 실패 · 뺀 단위는 칩으로 — {chip, warn, tip} */
function checkInfo(c){
  if(!c) return {chip:"",tip:L("chkOk")};
  const n=c.counts&&typeof c.counts==="object"?c.counts:{}, bad=fin(c.n_win)&&fin(c.n_valid)?c.n_win-c.n_valid:0;
  /* 까닭 하나만 — '쓸 수 있는 10초가 모자람(few)' 은 다른 까닭의 결과라 혼자일 때만 적는다 */
  /* 실패 칩은 짧은 말 하나(좁은 왼쪽 열의 파형 머리) — 까닭은 올리면 뜨고, 보류한 판정에서는 판정 상자의 칩이 말한다 */
  if(c.ok===false){ const fl=c.flags||[], w=fl.find(f=>f!=="few")||fl[0], t=L("chkBad")(w?L("flag_"+w):L("flag_error")); return {chip:L("chkBadK"),warn:true,tip:t}; }
  if(bad>0){ const why=Object.keys(n).sort((a,b)=>n[b]-n[a]).slice(0,1).map(f=>L("flag_"+f)).join(" · "); return {chip:L("chkSkip")(bad),tip:L("chkSkipTip")(bad,why)}; }
  return {chip:"",tip:L("chkOk")};
}
/* '방 소음 +21 dB' — 모터 소리가 방 소음보다 얼마나 큰가. 더 작을 수도 있다(모터를 끈 채 · 마이크가 빠진 채) — 그때는 − 부호.
   풀어 쓴 말('방 소음보다 21 dB 더 크다')은 올리면 뜬다. 파형 카드 머리 오른쪽 끝의 키워드 하나다(파형이 칸 폭을 다 쓴다) */
function paintOver(v){
  const el=$("overVal"); if(!el) return;
  const ok=fin(v), less=ok&&+nf(v,0)<0, num=ok?(less?"−":"+")+nf(Math.abs(v),0):"–";
  setHtml(el,esc(num)+(ok?`<small>dB</small>`:""));
  setAttr(el.parentElement,"title",ok?`${L(less?"underA":"overA")} ${nf(Math.abs(v),0)} dB ${L(less?"underB":"overB")}`:"");
}
/* 파형 카드 머리 오른쪽: 녹음 이름 · 길이 + 알림 칩(녹음 체크 실패 · 뺀 단위 · 섞은 소리). 듣는 동안에는 이름만(초는 가운데 단추에 있다) */
function paintWaveMeta(){
  const r=S.result, lv=liveView(), v=curVariant(), el=$("waveMeta"); if(!el) return;
  let h="", tip="";
  if(lv){ const tk=takeNow(), lab=tk&&tk.label||""; h=lab?`<b>${esc(lab)}</b>`:""; }
  else if(r&&r.rec){
    const ck=checkInfo(r.rec.check); tip=ck.tip;
    h=`<b>${esc(L("mRec")(r.rec.label,nf(r.rec.dur_s,0)))}</b>`+
      (v?`<span class="kchip try">${esc(L("chipMix")(sg(v.db,0)+" dB"))}</span>`:ck.chip?`<span class="kchip${ck.warn?" warn":""}">${ck.warn?ICON.warn:""}${esc(ck.chip)}</span>`:"");
  }
  setHtml(el,h); setAttr(el,"title",tip);
}
function renderWaveCard(st){
  const r=S.result, lv=liveView(), known=noiseKnown();
  paintWaveMeta();
  /* 머리 오른쪽 끝: '방 소음 +21 dB'(점선 표식 = 파형 위 방 소음 높이). 방 소음을 재지 않았으면 숫자 자리에 '–' 와 자물쇠(올리면 까닭) */
  setHtml($("waveNoise"),`<span class="wn${known?"":" none"}"${known?"":` title="${esc(L("noiseLock"))}"`}>${known?"<i></i>":ICON.lock}${esc(L("noiseK"))}<b id="overVal">–</b></span>`);
  const val=lv?S.overNoiseDb:(r&&r.level?r.level.over_noise_db:null);
  if(known) paintOver(val);
  /* 그림 읽는 법은 그림에 올리면 뜬다 */
  setAttr($("wavePlot"),"title",lv?L("capLive")(ns(ANA().hop_s),ns(ANA().win_s)):r?L(known?"capWave":"capWaveNoNoise"):L("capIdle"));
  const wm=$("waveMsg"); setHidden(wm,!!(lv||r)); setText(wm,L("recNone")); setAttr(wm,"title",L("waveEmpty"));
}

/* ── 소리 5축 ──────────────────────────────────────────────────
   그림 하나에 막대 다섯 — 축마다 제 색, 세로 자는 하나다: z = (값 − 기준의 가운데) ÷ 기준의 퍼짐. 가운데 실선 = 기준의 가운데,
   위 = 기준보다 큼. 칸마다 뒤에서 앞으로: 회색 띠(기준 값들이 있던 범위) · 점선(띠 + 여유 — 막대가 넘으면 '밖') · 10초 단위의
   점(막대 오른쪽 세로 줄 위, 값의 높이에 하나씩 — 줄 = 가장 낮은 단위부터 가장 높은 단위까지) · 막대(쓸 수 있는 단위들의 가운데값) ·
   견주는 녹음의 빈 표식 · 듣는 동안 지금 1초의 줄. 그림 아래는 세 줄: 이름 · (영어 feature 이름, 단위) · 잰 값.
   판정에는 들어가지 않는다 — 판정은 오른쪽 점수 하나. 듣는 동안에는 10초 단위가 들어올 때마다 막대가 새 가운데값으로 옮겨 가고,
   첫 단위가 차기 전에는 지금 1초의 값을 옅은 막대로 따라간다. 기준의 퍼짐이 없으면(기준 없음 · 기준이 두세 개) z 가 없다 —
   축마다 미리 정한 눈금(화면 전용)에 잰 값을 그대로 세운다 — 칸마다 옅은 기둥(그 축 눈금의 전체)을 깔아 견준 막대가 아님을 보인다.
   그림의 요소는 한 번만 만들고(axSkeleton) 자리만 바꾼다. 메시지마다 다시 만들면 막대가 움직이지 않는다.
   화면에는 이름 · 숫자 · 표식만 둔다. 읽는 법은 마우스를 올리면 뜬다(title). */
const axDec=key=>key==="wobble"?2:1;
/* 화면에 적는 단위와 값. 다섯 가운데 dB 는 둘뿐이고 둘 다 무엇과 견준 것인지 이름이 말한다 — 절대 음압(dB SPL)은 어디에도 없다(마이크를 보정하지 않는다).
   · 튀는 음 — 봉우리 ÷ 그 양옆 바닥 (dB, 비율)
   · 크기 — 기준의 가운데와의 차이면 dB(부호를 늘 붙인다), 기준이 없어 녹음된 level 그대로면 dBFS
   · 고음 쏠림 — 엔진은 2 kHz 위 A-weighted power ÷ 전체를 dB 로 준다. σ · 띠 · 선은 그 dB 값으로 잰 그대로 두고, 숫자만 같은 값을 몫(%)으로 옮겨 적는다: 100·10^(dB/10) */
const axAbs=a=>!!(a&&a.aux&&a.aux.mode==="dbfs");
const axShare=v=>100*Math.pow(10,+v/10);
function axUnit(key,a){ return key==="sharp"?"%":key==="loud"?(axAbs(a)?"dBFS":"dB"):(a&&a.unit)||(key==="tone"?"dB":"%"); }
function axNum(key,v,a){ if(!fin(v)) return "–";
  if(key==="sharp"){ const q=axShare(v); return nf(q,q>=9.95?1:2); }
  const d=axDec(key); return (key==="loud"&&!axAbs(a)?sg(v,d):nf(v,d)).replace("-","\u2212"); }      /* 음수는 z 의 숫자와 같은 빼기 기호로 */
function axFmt(key,v,a){ return fin(v)?axNum(key,v,a)+" "+axUnit(key,a):"–"; }
/* 마우스를 올리면 뜨는 풀이에 적는 값: 몫(%)으로 옮겨 적는 고음 쏠림은 σ · 띠 · 선을 재는 dB 값도 함께 적는다('50.2 % (−3.0 dB)').
   기준의 퍼짐은 엔진이 잰 단위로 적는다 — 고음 쏠림의 퍼짐은 dB 다(% 로는 위아래 폭이 달라 숫자 하나가 못 된다) */
const axTipV=(key,v,a)=>axFmt(key,v,a)+(key==="sharp"&&fin(v)?" ("+nf(v,1).replace("-","\u2212")+" dB)":"");
const axSpread=(key,sp,a)=>nf(sp,axDec(key)+1)+" "+(key==="sharp"?"dB":axUnit(key,a));
/* 이름 아래 괄호 속 영어 feature 이름. 크기는 기준이 없으면 차이가 아니라 level 그대로라 이름이 다르다. 'L_A' 의 밑줄 뒤 한 글자는 아래 첨자로 그린다 */
const axFeat=(key,a)=>L(key==="loud"&&axAbs(a)?"axFeat_loudAbs":"axFeat_"+key);
const axFeatTx=t=>String(t).replace(/_/g,""), axFeatHtml=t=>esc(String(t)).replace(/_([A-Za-z0-9])/g,"<sub>$1</sub>");
function axSub(key,a,st){
  if(key==="tone") return a&&a.aux&&fin(a.aux.hz)?L("axSub_toneHz")(fmtHz(a.aux.hz)):L("axSub_tone");
  if(key==="loud"){ if(axAbs(a)) return L("axSub_loudAbs"); return L(st==="faults"?"axSub_loudF":"axSub_loud"); }
  return L("axSub_"+key);
}
const hasBand=a=>!!(a&&fin(a.center)&&fin(a.spread)&&+a.spread>0&&Array.isArray(a.band)&&fin(a.band[0])&&fin(a.band[1]));
const axHasZ=a=>!!(a&&fin(a.center)&&fin(a.spread)&&+a.spread>0);
/* 세로 자(화면 전용 값). z 는 −3 … +4 사이를 고르게, 그 밖은 눌러서 그린다 — 아무리 커도 잘리지 않고, 큰 것이 늘 더 위다.
   자의 범위를 고정해 두어 녹음이 바뀌어도 가운데 실선과 점선이 제자리에 있다. */
const AXZ={up:4,upR:2,dn:3,dnR:0.6,lo:-3.8,hi:6.15};
function axU(z){ z=+z; return z>AXZ.up?AXZ.up+AXZ.upR*(1-AXZ.up/z):z<-AXZ.dn?-(AXZ.dn+AXZ.dnR*(1+AXZ.dn/z)):z; }
const axYz=z=>(AXZ.hi-axU(z))/(AXZ.hi-AXZ.lo);      /* 0 = 맨 위 · 1 = 맨 아래 */
/* 기준의 퍼짐이 없을 때의 눈금(화면 전용 값): 축마다 [바닥, 꼭대기]. 크기는 기준의 가운데가 있으면 그 가운데와의 차이(dB)다.
   고음 쏠림은 화면에 적는 몫(%)을 0–100 % 눈금에 세운다. */
const AX_METER={wobble:[0,1.5],tone:[0,40],loud:[-60,0],sharp:[0,100],perc:[0,10]}, AX_METER_DELTA=[-12,12];
function axYm(key,v,a){
  const m=key==="loud"&&!axAbs(a)?AX_METER_DELTA:AX_METER[key], x=key==="sharp"?axShare(v):+v;
  let f=(x-m[0])/(m[1]-m[0]); f=f>0.9?0.9+0.1*(1-0.9/f):Math.max(0,f);
  return 1-f;
}
/* '+2.6' · '−0.5' · '+37' — 부호는 늘, 10 아래는 소수 한 자리, 10 부터는 정수 */
function axZtx(z){ if(!fin(z)) return "–"; const a=Math.abs(+z), s=a>=9.95?String(Math.round(a)):a.toFixed(1); return (+s===0?"":+z>0?"+":"\u2212")+s; }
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
      const ok=v?null:(r&&r.windows||[]).map(w=>winUsed(w,r.state)), ps=v?null:(r&&r.windows||[]).map(w=>!(w.check&&w.check.ok===false));
      return Object.assign({},a,{key:k,dots:(a.dist||[]).map((x,i)=>({v:fin(x)?+x:null,ok:!ok||!ok.length||ok[i]!==false,pass:!ps||!ps.length||ps[i]!==false})),n:(a.dist||[]).length}); }); }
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
/* 스펙트로그램에서 고른 비교 녹음(닮은 정상 · 닮은 견본)의 5축 값. 한 대 기준의 '기준 녹음' 은 가운데 실선이 곧 그 값이라 따로 그리지 않는다 */
function cmpInfo(st){
  const r=S.result; if(liveView()||!r||!r.nearest||S.tab==="a"||S.tab==="d") return null;
  const id=tabSrcId(st,S.tab), normal=S.tab==="b"&&st!=="faults"; if(!id||(oneRef(st)&&normal)) return null;
  const ok=S.cmp&&S.cmp.id===id&&S.cmp.data;
  return {id,fault:!normal,label:labelOf(id),axes:ok?axByKey(S.cmp.data.axes):null};
}
const MK={
  normal:'<span class="mk" style="width:9px;height:9px;border-radius:50%;background:#5f5c5e"></span>',
  block:'<span class="mk" style="width:7px;height:7px;border-radius:50%;background:#8a8789"></span>',
  fault:'<span class="mk" style="width:10px;height:10px;border-radius:50%;background:#c2570c"></span>',
  star:'<span class="mk" style="font-size:13px;line-height:1;color:#1f1d1e">★</span>',
  trail:'<svg class="mk" width="16" height="10" viewBox="0 0 16 10" aria-hidden="true"><g fill="#1f1d1e" fill-opacity=".34"><circle cx="2.5" cy="6.5" r="2"/><circle cx="8" cy="3.5" r="2"/><circle cx="13.5" cy="6" r="2"/></g></svg>',
  diaIn:'<span class="mk" style="width:9px;height:9px;transform:rotate(45deg);border:2.5px solid #00796b;background:#fff"></span>',
  diaOut:'<span class="mk" style="width:9px;height:9px;transform:rotate(45deg);border:2.5px solid #b24a05;background:#fff"></span>',
  ring:'<span class="mk" style="width:11px;height:11px;border-radius:50%;border:2.2px solid #00a884;background:rgba(0,168,132,.07)"></span>',
  /* 5축 그림의 표식 */
  axBar:'<span class="mk axmk" aria-hidden="true">'+[["wobble",7],["tone",12],["loud",5],["sharp",9],["perc",6]].map(x=>`<i style="height:${x[1]}px;background:var(--ax-${x[0]})"></i>`).join("")+'</span>',
  axBarE:'<span class="mk axmk" aria-hidden="true" style="opacity:.55">'+[["wobble",7],["tone",12],["loud",5],["sharp",9],["perc",6]].map(x=>`<i style="height:${x[1]}px;background:var(--ax-${x[0]})"></i>`).join("")+'</span>',
  axBand:'<span class="mk" style="width:16px;height:11px;border-radius:3px;background:#e4e2e3"></span>',
  axLine:'<span class="mk" style="width:16px;height:1.5px;background:repeating-linear-gradient(90deg,#625f62 0 6px,transparent 6px 10px)"></span>',
  axStrip:'<svg class="mk" width="10" height="16" viewBox="0 0 10 16" aria-hidden="true"><path d="M5 2.5v11" stroke="#8a8789" stroke-width="1.6" stroke-linecap="round" opacity=".6"/><g fill="#8a8789" stroke="#fff" stroke-width="1"><circle cx="5" cy="3" r="2.6"/><circle cx="5" cy="8.4" r="2.6"/><circle cx="5" cy="13" r="2.6"/></g></svg>',
  axLines:'<svg class="mk" width="22" height="12" viewBox="0 0 22 12" aria-hidden="true" fill="none" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2 9 8 6.5 14 8.5 20 4" style="stroke:var(--ax-wobble)"/><path d="M2 4.5 8 3 14 5.5 20 9" style="stroke:var(--ax-perc)"/></svg>',
  axNow:'<span class="mk" style="width:16px;height:3px;border-radius:2px;background:#1f1d1e"></span>',
  axCtr:'<span class="mk" style="width:14px;height:0;border-top:2px solid #9e9b9d"></span>',
  axCmp:'<span class="mk" style="box-sizing:border-box;width:18px;height:9px;border-radius:5px;border:2px solid #625f62;background:#fff"></span>',
  axCmpF:'<span class="mk" style="box-sizing:border-box;width:18px;height:9px;border-radius:5px;border:2px solid #c2570c;background:#fff"></span>',
};
const legItem=(mk,tx)=>`<span>${mk}${esc(tx)}</span>`;
function axSkeleton(el){
  if(el.dataset.ready) return;
  const col=(k,i)=>`<div class="axcol" id="axC${i}" data-k="${k}"><i class="axtrk" id="axK${i}" hidden></i><i class="axband" id="axB${i}" hidden></i><i class="axzero" id="axZ0${i}"></i>`+
    `<i class="axedge" id="axEh${i}" hidden></i><i class="axedge" id="axEl${i}" hidden></i><i class="axctr" id="axCt${i}" hidden></i><i class="axrng" id="axR${i}" hidden></i><span class="axdots" id="axD${i}"></span>`+
    `<i class="axbar off" id="axBar${i}"></i><i class="axcmp" id="axCm${i}" hidden></i><i class="axnow off" id="axNw${i}"></i>`+
    `<span class="axlab off" id="axL${i}"><span class="axz" id="axZ${i}"></span><span class="outtag" id="axO${i}" hidden></span></span></div>`;
  el.innerHTML=`<div class="axhead"><b id="axT"></b><span class="chips" id="axChips"></span></div>`+
    `<div class="axchart" id="axChart" role="img"><div class="axplot" id="axPlot"><div class="axarea"><span class="axzlab" id="axZl"></span>${AXES.map(col).join("")}</div></div>`+
    `<div class="axfoot">${AXES.map((k,i)=>`<div class="axn" id="axN${i}" data-k="${k}"><b id="axNm${i}" style="grid-column:${i+1}"></b>`+
      `<span class="axf" id="axF${i}" style="grid-column:${i+1}"></span><span class="axv" id="axV${i}" style="grid-column:${i+1}"></span></div>`).join("")}</div>`+
    `</div>`+
    `<div class="axleg" id="axLeg"></div>`;
  el.dataset.ready="1";
}
/* 같은 값이면 style 을 건드리지 않는다 — 1초마다 불려도 진행 중인 움직임(transition)이 끊기지 않는다 */
function axCss(el,k,v){ if(!el) return; const c=el._ax||(el._ax={}); if(c[k]===v) return; c[k]=v; el.style.setProperty(k,v); }
const axPct=f=>(f*100).toFixed(2)+"%";
/* 10초 단위의 점들: 있는 요소는 그대로 두고 자리만 고친다(새로 들어온 것만 생긴다) */
function axDots(box,pts){
  while(box.children.length>pts.length) box.removeChild(box.lastChild);
  pts.forEach((p,i)=>{ let d=box.children[i]; if(!d){ d=document.createElement("i"); box.appendChild(d); }
    setCls(d,"axdot"+(p.small?" s":"")+(p.last?" new":"")); axCss(d,"left",p.x); axCss(d,"top",p.y); });
}
/* 세로 줄 위의 점 자리: 줄을 벗어나지 않는다(옆으로 비키지 않는다). 값의 높이에 놓되, 앞의 점과 g 보다 가까우면 줄을 따라 가장 가까운
   빈 자리로 옮긴다 — 값이 몰려 있으면 그 자리에 세로로 쌓인다. 먼저 놓인 점은 움직이지 않는다(듣는 동안 새 점이 들어와도 앞의 점이
   뛰지 않는다). ys = px, 돌려주는 값 = 줄 위의 자리(px) */
function axPile(ys,g,lo,hi){
  const P=[];
  return ys.map(y0=>{ const y=clamp(y0,lo,hi), free=t=>t>=lo-0.01&&t<=hi+0.01&&P.every(q=>Math.abs(q-t)>=g-0.01);
    let best=free(y)?y:null;
    if(best==null) for(const q of P) for(const t of [q-g,q+g]) if(free(t)&&(best==null||Math.abs(t-y)<Math.abs(best-y))) best=t;
    if(best==null) best=y;
    P.push(best); return best; });
}
/* 다섯 축의 꺾은선(데모 화면 = 5축 · 지도 아래의 한 줄, 기록 화면 = 막대 오른쪽. 한 그림에 겹친다): 10초 단위마다의 값을 시간 순으로 잇는다 — 막대가 '가운데값 하나' 라면 이 선은
   '듣는 동안 어떻게 움직였나' 다. 색은 위 막대와 같다(이름 줄이 범례).
   · 가로 = 시간. 단위 하나를 그 10초가 찬 순간에 둔다('10초마다의 점수' 띠와 같은 초) — 첫 단위가 왼쪽 끝(10초), 녹음의 끝이 오른쪽 끝.
   · 세로 = σ(기준의 가운데에서 벗어난 정도). 다섯 축이 한 자를 같이 쓴다. 고르게 나눈 자이고(누르지 않는다) 범위는 이 녹음의 단위들이
     다 들어오게 잡는다(적어도 −2 … +2σ) — 위 막대의 자는 큰 값을 눌러 그리므로 움직임이 안 보인다. 띠 · 점선은 축마다 달라 여기에는
     그리지 않는다('밖' 은 위 막대가 말한다).
     기준의 퍼짐이 없으면(z 가 없다) 축마다 제 눈금에서의 높이(0…1)로 그린다 — 위 막대의 높이와 같다. 세로 눈금 글자는 없다.
   · 체크를 통과하지 못한 단위는 빈 점 + 점선으로 남긴다(보류가 왜 났는지가 여기서 보인다). 그런 단위는 자를 한 배까지만 넓히고 그 너머는
     가장자리에 붙인다 — 쓸 수 있는 단위들의 움직임이 눌리지 않게. 쓸 수 있는 단위가 하나도 없으면 있는 그대로 다 담는다.
   list = axesView 의 축들(dots:[{v,z,pass}]) · o = {zMode, win, hop, dur(초), t:i=>단위 i 가 시작하는 초} */
const AX_LINE_MIN=470;      /* 5축 · 지도 칸(둘 + 그 아래 꺾은선 줄)이 이보다 낮으면 꺾은선 줄을 뺀다 — 막대와 지도가 설 자리가 먼저다 */
const AX_FIXED=typeof matchMedia==="function"?matchMedia("(min-width:1180px) and (min-height:560px)"):null;      /* 높이가 정해진(스크롤 없는) 배치 */
const axNice=x=>{ const p=Math.pow(10,Math.floor(Math.log10(x))), m=x/p; return (m<=1?1:m<=2?2:m<=5?5:10)*p; };
const axTickTx=v=>v===0?"0":(v>0?"+":"\u2212")+String(Math.abs(+v.toFixed(2)))+"σ";
function axLineModel(list,o){
  const ser=list.map(a=>{ const hz=axHasZ(a), c=fin(a.center)?+a.center:null, sp=hz?+a.spread:null, pts=[];
    (a.dots||[]).forEach((d,i)=>{ const y=o.zMode?(fin(d.z)?+d.z:hz&&fin(d.v)?(+d.v-c)/sp:null):(fin(d.v)?1-axYm(a.key,d.v,a):null);
      if(y!=null&&isFinite(y)) pts.push({i,y,v:d.v,ok:d.pass!==false}); });
    return {a,pts}; });
  const all=[].concat(...ser.map(s=>s.pts)), nU=Math.max(0,...list.map(a=>(a.dots||[]).length));
  let lo=0, hi=1, step=0; const ticks=[];
  if(o.zMode){
    const good=all.filter(p=>p.ok), base=good.length?good:all;
    lo=-2; hi=2; for(const p of base){ if(p.y<lo) lo=p.y; if(p.y>hi) hi=p.y; }
    const far=hi-lo, lo0=lo, hi0=hi;
    if(good.length) for(const p of all) if(!p.ok){ lo=Math.min(lo,Math.max(p.y,lo0-far)); hi=Math.max(hi,Math.min(p.y,hi0+far)); }
    step=axNice((hi-lo)/4.5); const q=step/5;
    lo=Math.floor((lo-0.15*step)/q)*q; hi=Math.ceil((hi+0.15*step)/q)*q;
    for(let k=Math.ceil(lo/step-1e-9);k*step<=hi+1e-9;k++) ticks.push(k*step);
  }
  const span=Math.max(0,o.dur-o.win);
  return {ser,n:all.length,nU,lo,hi,step,ticks,span,X:i=>span>0?clamp(o.t(i)/span,0,1):0,Y:y=>clamp((hi-y)/(hi-lo),0.02,0.98)};
}
/* 그림 칸의 HTML. o 에 더해: w · h(선이 그려지는 칸의 px), zero(가운데 실선의 이름), live(듣는 중 — 가장 새 단위가 톡 들어온다),
   hit(단위에 올리면 그 10초가 파형 · 스펙트로그램에 덮여 보인다 — 데모 화면의 결과에서만) */
function axLineHtml(M,o){
  const f=x=>(x*100).toFixed(2), W=Math.max(60,o.w||400), H=Math.max(40,o.h||150);
  let h="";
  if(o.zMode){
    const gap=M.step/(M.hi-M.lo)*H, skip=gap<19?2:1;
    for(const t of M.ticks){ const y=(M.hi-t)/(M.hi-M.lo), k=Math.round(t/M.step);
      h+=t===0?`<i class="z" style="top:${f(y)}%"></i><span class="axzlab" style="top:${f(y)}%">${esc(o.zero||"0")}</span>`
        :`<i class="g" style="top:${f(y)}%"></i>`+(k%skip===0?`<span class="axzlab" style="top:${f(y)}%">${esc(axTickTx(t))}</span>`:""); }
  }else h+='<i class="z" style="top:100%"></i>';
  /* 가로 눈금: 10초의 배수(칸이 좁으면 20 · 30 · 60초 …). 그 초에 찬 단위의 자리. 20초가 안 되는 녹음은 5초 눈금까지 쓰고,
     단위가 하나뿐이면 그 자리(10초)만 적는다 */
  const xOf=t=>M.span>0?clamp((t-o.win)/M.span,0,1):0;
  const sStep=(M.span<o.win?[5]:[]).concat([10,20,30,60,120,300,600]).find(s=>M.span>0&&W*s/M.span>=46)||0, xs=[];
  if(sStep) for(let t=Math.ceil((o.win-0.01)/sStep)*sStep;t<=o.dur+0.02*M.span;t+=sStep) xs.push(t);
  else if(M.span<=0&&M.n) xs.push(o.win);
  let inn=xs.map(t=>`<i class="xt" style="left:${f(xOf(t))}%"></i>`).join("");
  /* 선: 이어지는 쓸 수 있는 단위들은 실선 한 줄, 쓸 수 없는 단위나 빠진 단위를 건너는 곳은 점선 */
  const stepPx=M.span>0?W*o.hop/M.span:W, size=stepPx>=12?"":null;      /* 단위가 촘촘하면(긴 녹음) 점 없이 선만 — 마지막 단위와 쓸 수 없는 단위의 점은 남긴다 */
  let svg="", dots="";
  M.ser.forEach(s=>{ const P=s.pts; if(!P.length) return; let run=[P[0]], g="";
    const flush=()=>{ if(run.length>1) g+=`<polyline class="l" points="${run.map(p=>f(M.X(p.i))+","+f(M.Y(p.y))).join(" ")}"/>`; };
    for(let j=1;j<P.length;j++){ const p=P[j-1], q=P[j];
      if(p.ok&&q.ok&&q.i===p.i+1&&o.t(q.i)-o.t(p.i)<=o.hop*1.5+1e-6) run.push(q);
      else{ flush(); run=[q]; g+=`<line class="l x" x1="${f(M.X(p.i))}" y1="${f(M.Y(p.y))}" x2="${f(M.X(q.i))}" y2="${f(M.Y(q.y))}"/>`; } }
    flush(); svg+=`<g data-k="${s.a.key}">${g}</g>`;
    P.forEach((p,j)=>{ const last=j===P.length-1; if(size==null&&!last&&p.ok) return;
      dots+=`<i class="d${size==null?" s":""}${p.ok?"":" x"}${o.live&&last&&p.i===M.nU-1?" new":""}" data-k="${s.a.key}" style="left:${f(M.X(p.i))}%;top:${f(M.Y(p.y))}%"></i>`; }); });
  if(svg) inn+=`<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${svg}</svg>`;
  inn+=dots;
  /* 단위마다 세로 칸 하나: 올리면 그 10초의 다섯 값 */
  const wPct=M.span>0?clamp(o.hop/M.span*100,2,24):24, seen=new Set(); M.ser.forEach(s=>s.pts.forEach(p=>seen.add(p.i)));
  [...seen].sort((a,b)=>a-b).forEach(i=>{ const t=o.t(i), rows=[L("spanS")(ns(t),ns(t+o.win))]; let bad=false;
    M.ser.forEach(s=>{ const p=s.pts.find(q=>q.i===i); if(!p) return; if(!p.ok) bad=true; const key=s.a.key, mv=fin(p.v)?axFmt(key,p.v,s.a):"";
      rows.push(L("axName_"+key)+"  "+(o.zMode?axZtx(p.y)+"σ"+(mv?" ("+mv+")":""):mv)); });
    if(bad) rows.push(L("lnTipX"));
    const x0=Math.max(-2,M.X(i)*100-wPct/2), x1=Math.min(102,M.X(i)*100+wPct/2);
    inn+=`<i class="h${o.hit?" hit":""}" data-w="${i}" style="left:${x0.toFixed(2)}%;width:${(x1-x0).toFixed(2)}%" title="${esc(rows.join("\n"))}"></i>`; });
  /* 눈금 글자는 눈금 가운데에. 마지막 글자('30초')만, 칸의 오른쪽 끝을 넘을 때 끝에 붙인다 */
  const xl=xs.map((t,j)=>{ const x=xOf(t), last=j===xs.length-1, tx=last?L("sec")(t):String(t), over=x*W+(6.4*tx.length+5)/2>W+9;
    return `<span${last&&over?' class="r"':` style="left:${f(x)}%"`}>${esc(tx)}</span>`; }).join("");
  return {plot:h+`<div class="in">${inn}</div>`,x:xl};
}
/* 막대 끝 숫자의 자리(px, 칸의 위가 0). 막대 끝 바로 바깥에서 시작해 걸리는 것(점선 · 비교 표식 · 지금 1초 줄 · 막대) 너머로
   옮긴다. 10초 단위의 줄과 점은 둘 중 덜 움직이는 쪽으로 비켜 간다: 줄 끝 너머(위아래로 — 숫자의 높이가 값처럼 읽히므로 많이 움직이면
   안 좋다) 또는 막대 끝 그대로 왼쪽으로(칸 안에서만). 왼쪽으로 다 못 비키면 줄에 조금 걸치더라도 막대 끝에 둔다 — 실선 건너편에 놓인
   숫자는 부호가 반대로 읽힌다. 막대 끝에 아예 자리가 없을 때만 가운데 실선 건너편, 그래도 없으면 칸 끝에 가둔다.
   걸리는 것 = [위, 아래] (칸 폭 전체) 또는 [위, 아래, 왼쪽, 오른쪽] (10초 단위 줄). 돌려주는 값 = [위치, 왼쪽으로 비킨 px] */
function axPlace(o){
  const hitY=(q,ty)=>ty-2<q[1]&&ty+o.lh+2>q[0], hitX=q=>q[2]==null||(o.cx-o.lw/2<q[3]&&o.cx+o.lw/2>q[2]);
  const run=(dir,from,qs)=>{ let ty=dir<0?from-o.gap-o.lh:from+o.gap;
    for(let i=0;i<12;i++){ const hs=qs.filter(q=>hitX(q)&&hitY(q,ty)); if(!hs.length) break;
      ty=dir<0?Math.min(...hs.map(q=>q[0]))-3-o.lh:Math.max(...hs.map(q=>q[1]))+3; }
    return ty; };
  const fits=ty=>ty>=o.lo-0.5&&ty<=o.hi+0.5, wide=o.obs.filter(q=>q[2]==null), lim=Math.max(0,o.cx-o.lw/2+1);
  const shift=ty=>{ const nq=o.obs.filter(q=>q[2]!=null&&hitY(q,ty)); return nq.length?Math.max(0,...nq.map(q=>o.cx+o.lw/2-q[2]+2)):0; };
  const t1=run(o.dir,o.tip,o.obs), tN=run(o.dir,o.tip,wide), dN=shift(tN), hOk=fits(tN)&&dN<=lim;
  if(fits(t1)&&(!hOk||Math.abs(t1-tN)<=0.6*dN+0.5)) return [t1,0];
  if(hOk) return [tN,dN];
  if(fits(tN)) return [tN,Math.min(dN,lim)];
  if(o.y0!=null){ const t2=run(-o.dir,o.y0,o.obs); if(fits(t2)) return [t2,0]; }
  const t3=clamp(tN,o.lo,o.hi); return [t3,Math.min(shift(t3),lim)];
}
/* 섞은 소리(감도 시연)의 단위는 녹음의 단위 가운데 일부다 — 보통 서로 겹치지 않는 것만(0 · 10 · 20초에 시작하는 셋). 꺾은선은 그
   단위가 실제로 시작하는 초에 둔다. list = trendData 의 단위들 · n = 섞은 소리의 단위 수. 수가 안 맞으면(알 수 없으면) 고르게 놓는다 */
function mixUnitT(list,n){
  const A=ANA(), m=S.variants&&S.variants.windows, hop=m==="all"?A.hop_s:A.win_s;
  const pick=m==="blocks"?list.filter(w=>w.block):m==="all"?list.filter(w=>w.ok):null;
  return {hop,t:pick&&pick.length===n&&pick.every(w=>fin(w.t))?pick.map(w=>w.t):Array.from({length:n},(_,i)=>i*hop)};
}
/* 낮은 칸: 범례를 빼고 숫자를 한 단계 작게 · 좁은 칸(옆 지도와 나란히 선 5축): 이름 옆 색 표시를 빼고, '밖' 표시는 숫자 아래로 */
const AX_TIGHT=215, AX_NARROW=104;
function renderAxes(st){
  const el=$("axPanel"); if(!el) return;
  axSkeleton(el);
  const r=S.result, lv=liveView(), live=lv&&S.live&&S.phase==="listening", v=curVariant(), lab=r&&r.rec?r.rec.label:"";
  const again=!lv&&!!(r&&r.pending), any=lv||!!(r&&r.rec&&!again), cmp=cmpInfo(st), idle=!any?refAxes():null, fOnly=st==="faults";
  /* 첫 녹음 전: 빈 칸 다섯. 적용된 기준이 있으면 그 자리(띠 · 점선)까지 — 듣기 시작하면 그 위에 막대가 선다 */
  const list=axesView(st).map(a=>idle?Object.assign({},idle[a.key]||{},{key:a.key,value:null,valid:false,out:false,z:null,dots:[],n:1}):a);
  const nw=Math.max(0,...list.map(a=>a.dots.length));
  const lval=k=>live?{v:S.live.valid[k]!==false&&fin(S.live.values[k])?+S.live.values[k]:null,z:S.live.valid[k]!==false&&fin(S.live.z[k])?+S.live.z[k]:null}:null;
  /* z 로 그리나(기준의 퍼짐을 안다 · 메시지에 z 가 온다), 잰 값을 그대로 세우나 */
  const zMode=list.some((a,k)=>axHasZ(a)||fin(a.z)||a.dots.some(d=>d.z!=null)||(live&&lval(k).z!=null)), anyCtr=list.some(a=>fin(a.center));
  /* 머리줄: 이름 + 칩 하나 — 화면의 다른 곳에 없는 것만(듣는 중 · 기준 없음/적음 · 다시 계산 중 · 섞은 소리). 녹음 이름은 파형 카드에 있다 */
  setText($("axT"),L("axHead")); setAttr($("axT"),"title",L(!zMode?"axHeadTipM":fOnly?"axHeadTipF":"axHeadTip"));
  const ct=(cls,tx,pre)=>`<span class="chip${cls?" "+cls:""}">${pre||""}<span class="axct">${esc(tx)}</span></span>`;
  let chip="";
  if(!zMode&&!isRefState(st)) chip=ct("",L(st==="s0"||!anyCtr?"axNoRef":fOnly?"axFewF":"axFew"));
  else if(lv) chip=ct("live",nw?L("chipLiveN")(nw):L("chipLive"),"<i></i>");
  else if(again) chip=ct("",L("tagAgain"));
  else if(any&&v) chip=ct("try",L("chipTry")(lab,sg(v.db,0)+" dB"),ICON.try);
  setHtml($("axChips"),chip);
  /* 꺾은선의 자: 가로 = '10초마다의 점수' 띠와 같은 초, 세로 = 이 녹음의 단위들이 다 들어오는 σ */
  const A=ANA(), uw=lv?S.wins:(r&&r.windows)||[], zeroTx=zMode?L(fOnly?"axZeroF":"axZero"):"", TD=trendData(st);
  const mixT=v&&!lv?mixUnitT(TD.list,nw):null;
  const lnO={zMode,win:A.win_s,hop:mixT?mixT.hop:A.hop_s,dur:TD.dur,t:i=>mixT?mixT.t[i]:uw[i]&&fin(uw[i].t_s)?+uw[i].t_s:i*A.hop_s,zero:zeroTx,live:lv,hit:!lv&&any&&!v}, LM=axLineModel(list,lnO);
  /* 단위에 마우스를 올려 둔 채로 화면이 바뀌면(다음 녹음이 시작됐다 · 감도 단계를 골랐다) 파형 위에 덮어 둔 10초를 걷는다 */
  if(AX_HIT&&!lnO.hit) spanOver(null);
  AX_HIT=!!lnO.hit;
  /* 칸의 크기(px) — 최소 막대 높이 · 점의 자리 · 숫자의 자리에 쓴다 */
  const mb=el.parentElement, mbH=mb.getBoundingClientRect().height;
  if(mbH>=2) mb.classList.toggle("noln",!!(AX_FIXED&&AX_FIXED.matches)&&mbH<AX_LINE_MIN);      /* 스크롤 배치에서는 줄이 늘 선다 */
  const lnOn=!mb.classList.contains("noln");
  const pb=el.getBoundingClientRect(); el.classList.toggle("tight",pb.height>=2&&pb.height<AX_TIGHT);
  /* 왼쪽 여백 = 가운데 실선 이름('기준')과 꺾은선 세로 눈금 글자('+10σ') 가운데 넓은 것만큼 — 눈금만 있을 때는 글자가 없어 거의 0 */
  const y0=zMode?axYz(0):1, ech=$("axChart");
  setText($("axZl"),zeroTx); axCss($("axZl"),"top",axPct(y0));
  let gut=zMode?Math.max(24,Math.ceil($("axZl").offsetWidth+9)):6;
  if(zMode&&lnOn&&LM.ticks.length){ const g=AX_CTX||(AX_CTX=document.createElement("canvas").getContext("2d")), cs=getComputedStyle($("axZl"));
    g.font=`${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    gut=Math.max(gut,Math.ceil(Math.max(...LM.ticks.concat(-88).map(t=>g.measureText(axTickTx(t)).width))+9)); }      /* 두 자리 눈금('−30σ')까지는 처음부터 잡아 둔다 — 듣는 동안 범위가 넓어져도 막대가 옆으로 밀리지 않는다 */
  axCss(ech,"--axg",gut+"px"); axCss($("axTime"),"--axg",gut+"px");      /* 막대와 아래 꺾은선의 왼쪽 끝을 맞춘다 */
  let cb=$("axC0").getBoundingClientRect(); el.classList.toggle("narrow",cb.width>=2&&cb.width<AX_NARROW);
  cb=$("axC0").getBoundingClientRect();
  const sized=cb.width>=2&&cb.height>=2, CW=sized?cb.width:130, SH=sized?cb.height:130, bw=clamp(CW*0.3,14,44);
  AX_SIZE=sized?[CW,SH]:null;
  /* 가로 자리(칸마다 같다): 막대 오른쪽에 10초 단위의 세로 줄 — 둘을 한 덩이로 칸 가운데에 둔다(막대를 sh 만큼 왼쪽으로).
     점은 그 줄 위에만 세로로 쌓인다. 단위가 많으면(긴 녹음) 점을 작고 옅게, 쌓는 간격도 좁게 — 쌓인 길이가 그림 높이의 한 토막을 넘지 않는다 */
  const nU=Math.max(1,...list.map(a=>Math.max(a.n||1,a.dots.length))), small=nU>15, rr=small?2.5:3.5;
  const pg=clamp(0.16*SH/nU,1.5,small?3:4.5);
  const gp=Math.round(rr+7), sh=Math.round((gp+rr)/2), bc=CW/2-sh, lx=bc+bw/2+gp;
  axCss(ech,"--axbw",bw.toFixed(1)+"px"); axCss(ech,"--axs",sh+"px");
  const ps=getComputedStyle($("axPlot")), padT=parseFloat(ps.paddingTop)||0, padB=parseFloat(ps.paddingBottom)||0, LH=$("axL0").offsetHeight||22;
  const minF=3/SH, aria=[]; let anyBand=false, anyEdge=false, nDot=0;
  /* 그림 아래 둘째 줄 '(영어 feature 이름, 단위)' 는 한 줄에 둔다: 칸이 좁으면 글자를 조금 줄이고(11px 까지 — 글꼴마다 폭이 몇 % 씩 달라 여유를 둔다), 그래도 넘치면 단위를
     셋째 줄의 값 옆으로 옮긴다('(F0 wobble)' · '0.05 %') — 쉼표 뒤에서 접혀 단위만 따로 떨어지지 않게 */
  const fBase=parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--fs-min"))||13, fMin=11;
  const fFull=list.map(a=>`(${axFeat(a.key,a)}, ${axUnit(a.key,a)})`), fName=list.map(a=>`(${axFeat(a.key,a)})`);
  let fSplit=false, fFs=fBase;
  if(sized){
    const g=AX_CTX||(AX_CTX=document.createElement("canvas").getContext("2d")), cs=getComputedStyle($("axF0"));
    g.font=`${cs.fontStyle} ${cs.fontWeight} ${fBase}px ${cs.fontFamily}`;
    const wd=ts=>Math.max(...ts.map(t=>g.measureText(axFeatTx(t)).width)), avail=CW-(el.classList.contains("narrow")?2:6)-3, need=wd(fFull);
    fSplit=need*fMin/fBase>avail;
    fFs=clamp(Math.floor(fBase*avail/(fSplit?wd(fName):need)*10)/10,fMin,fBase);
  }
  axCss(ech,"--axff",fFs+"px");
  list.forEach((a,k)=>{
    const key=a.key, hz=axHasZ(a), c=fin(a.center)?+a.center:null, sp=hz?+a.spread:null, lvk=lval(k), early=lv&&!a.dots.length;
    const zOf=(val,z)=>fin(z)?+z:hz&&fin(val)?(+val-c)/sp:null;
    const Y=zMode?(val,z)=>{ const q=zOf(val,z); return q==null?null:axYz(q); }:val=>fin(val)?axYm(key,val,a):null;
    /* 띠 · 점선 · 가운데 줄 · (눈금만일 때) 옅은 기둥 = 그 축 눈금의 전체 */
    setHidden($("axK"+k),zMode);
    const band=zMode&&hasBand(a), eb=$("axB"+k); setHidden(eb,!band);
    if(band){ anyBand=true; const e=3.5/SH; axCss(eb,"top",axPct(Math.max(0,Y(+a.band[1])-e))); axCss(eb,"bottom",axPct(Math.max(0,1-Y(+a.band[0])-e))); }
    const eds=[], eY=[null,null];
    [["axEl",0],["axEh",1]].forEach(p=>{ const e=Array.isArray(a.edge)?a.edge[p[1]]:null, on=zMode&&hz&&!fOnly&&fin(e), ee=$(p[0]+k); setHidden(ee,!on);
      if(on){ anyEdge=true; eY[p[1]]=Math.round(Y(+e)*SH); axCss(ee,"top",eY[p[1]]+"px"); eds.push(axZtx((+e-c)/sp)+"σ ("+axFmt(key,e,a)+")"); } });
    axCss($("axZ0"+k),"top",axPct(y0));
    const ctr=!zMode&&c!=null, ec=$("axCt"+k); setHidden(ec,!ctr); if(ctr){ eY[1]=Math.round(Y(c)*SH); axCss(ec,"top",eY[1]+"px"); }      /* 숫자가 이 줄도 비켜 간다 */
    /* 10초 단위마다의 점: 막대 오른쪽 세로 줄 위, 값의 높이에 하나씩 쌓는다(쓸 수 없는 단위는 그리지 않는다). 듣는 동안 가장 새
       단위의 점은 진하게 */
    const pts=[]; a.dots.forEach((d,i)=>{ if(d.pass===false||d.v==null) return; const y=Y(d.v,d.z); if(y!=null) pts.push({y:clamp(y,0,1),last:lv&&i===a.dots.length-1}); });
    const py=axPile(pts.map(p=>p.y*SH),pg,rr,SH-rr), er=$("axR"+k), ext=rr+5; nDot+=pts.length;
    const sy=pts.length?[Math.max(0,(Math.min(...py)-ext)/SH),Math.min(1,(Math.max(...py)+ext)/SH)]:null;      /* 줄 = 쌓인 점들의 양 끝보다 조금 더 길게 */
    axDots($("axD"+k),pts.map((p,i)=>({x:axPct(lx/CW),y:axPct(py[i]/SH),small,last:p.last})));
    setHidden(er,!sy); if(sy){ axCss(er,"left",axPct(lx/CW)); axCss(er,"top",axPct(sy[0])); axCss(er,"bottom",axPct(1-sy[1])); }
    /* 막대: 쓸 수 있는 단위들의 가운데값. 첫 단위가 차기 전에는 지금 1초의 값(옅게) */
    const bv=early?(lvk?lvk.v:null):(a.valid!==false&&fin(a.value)?+a.value:null), bz=!zMode?null:early?(lvk?zOf(lvk.v,lvk.z):null):(a.valid!==false?zOf(a.value,a.z):null);
    let yb=zMode?(bz==null?null:axYz(bz)):(bv==null?null:axYm(key,bv,a));
    const up=zMode?bz>=0:true, out=!!a.out&&!early&&yb!=null, eBar=$("axBar"+k), eLab=$("axL"+k);
    if(yb!=null&&Math.abs(yb-y0)<minF) yb=up?y0-minF:y0+minF;
    setCls(eBar,"axbar"+(yb==null?" off":"")+(up?"":" dn")+(early?" early":"")+(out?" out":""));
    axCss(eBar,"top",axPct(yb==null?y0:Math.min(yb,y0))); axCss(eBar,"bottom",axPct(yb==null?1-y0:1-Math.max(yb,y0)));
    /* 지금 소리 1초(첫 단위가 들어온 뒤) */
    const yn=live&&!early&&lvk?Y(lvk.v,lvk.z):null, en=$("axNw"+k); setCls(en,"axnow"+(yn==null?" off":"")); if(yn!=null) axCss(en,"top",axPct(yn));
    /* 견주는 녹음 */
    const cv=cmp&&cmp.axes&&cmp.axes[key]&&fin(cmp.axes[key].value)?+cmp.axes[key].value:null, yc=cv!=null?Y(cv,null):null, em=$("axCm"+k);
    setHidden(em,yc==null); setCls(em,"axcmp"+(cmp&&cmp.fault?" f":"")); if(yc!=null) axCss(em,"top",axPct(yc));
    /* 막대 끝의 숫자: z('+2.6σ') — 눈금만 있을 때는 잰 값. 막대 끝(지금 1초의 줄이 더 바깥이면 그 줄) 바로 바깥에 두고, 점선 ·
       비교 표식 · 10초 단위의 줄과 점에 걸리면 그 너머로 넘긴다(axPlace). 좁은 칸에서는 '밖' 표시가 숫자 아래로 간다 */
    const eo=$("axO"+k); setHidden(eo,!out); setText(eo,L("outTag"));
    setCls(eLab,"axlab"+(yb==null?" off":"")+(early?" early":"")+(out||!zMode?" big":"")+(out?" o":"")+(yn!=null&&yb!=null&&(up?yn<yb:yn>yb)?" nw":""));
    if(yb!=null){
      setHtml($("axZ"+k),zMode?`${esc(axZtx(bz))}<i>σ</i>`:`${esc(axNum(key,bv,a))}<i>${esc(axUnit(key,a))}</i>`);
      const lh=eLab.offsetHeight||LH, lw=eLab.offsetWidth||40, obs=[[Math.min(yb,y0)*SH,Math.max(yb,y0)*SH]];
      eY.forEach(e=>{ if(e!=null) obs.push([e-2,e+2]); });
      if(yc!=null) obs.push([yc*SH-6,yc*SH+6]);
      if(yn!=null) obs.push([yn*SH-3,yn*SH+3]);
      if(sy) obs.push([sy[0]*SH-2,sy[1]*SH+2,lx-rr-2,lx+rr+2]);
      const tipY=(yn==null?yb:up?Math.min(yb,yn):Math.max(yb,yn))*SH;
      const [ty,dx]=axPlace({dir:up?-1:1,tip:tipY,y0:zMode?y0*SH:null,lh,lw,cx:bc,gap:out?7:4,obs,lo:-padT,hi:SH+padB-lh});
      axCss(eLab,"transform",`translate(calc(-50% - ${dx.toFixed(1)}px),${ty.toFixed(1)}px)`);
    }
    /* 그림 아래 세 줄: 이름 · (영어 feature 이름, 단위) · 잰 값(단위 없이 — 단위는 둘째 줄에. 아주 좁은 칸에서만 단위가 값 옆으로 온다).
       눈금만 있을 때는 막대 끝의 숫자가 곧 잰 값이라 셋째 줄을 비워 둔다 */
    const ok=bv!=null, vt=!any?(again?"–":""):!ok?(early&&!lvk?"":key==="wobble"&&!a.dots.some(d=>d.v!=null)&&!early?L("noTrack"):"–"):axNum(key,bv,a);
    setHtml($("axNm"+k),`<i class="axsw"></i><span>${esc(L("axName_"+key))}</span>`);
    setHtml($("axF"+k),axFeatHtml(fSplit?fName[k]:fFull[k]));
    setText($("axV"+k),zMode?(ok&&any&&fSplit?axFmt(key,bv,a):vt||"\u00a0"):ok?"":vt); setCls($("axV"+k),"axv"+(early?" early":""));
    /* 마우스를 올리면: 무엇을 재는지 · 기준(가운데 · 퍼짐 · 개수) · 이 모터(잰 값 · z) · 선 · σ 읽는 법 */
    const what=key!=="loud"?L("axTip_"+key):axAbs(a)||st==="s0"?L("axTip_loudAbs"):L(fOnly?"axTip_loudF":"axTip_loud");
    const tip=[L("axName_"+key)+" — "+what,axSub(key,a,st)], nref=(a.ref||[]).filter(fin).length, zt=zMode&&bz!=null?axZtx(bz)+"σ":"";
    if(c!=null) tip.push(L(fOnly?"axTipRefF":"axTipRef")(axTipV(key,c,a),hz?axSpread(key,sp,a):"",nref?L(fOnly?"axTipN_f":oneRef(st)?"axTipN_b":"axTipN_m")(nref):""));
    if(ok) tip.push(L(v?"axTipMix":early?"axTipNow":"axTipMe")(axTipV(key,bv,a),zt));
    if(eds.length) tip.push(L("axTipLine")(eds.join(" · ")));
    if(zMode) tip.push(L("axTipSigma"));
    const tt=tip.join("\n"); setAttr($("axC"+k),"title",tt); setAttr($("axN"+k),"title",tt);
    aria.push(L("axName_"+key)+" "+(ok?axFmt(key,bv,a):"–")+(zt?" "+zt:"")+(out?" "+L("outTag"):""));
  });
  setAttr($("axChart"),"aria-label",L("axHead")+": "+aria.join(", "));
  /* 5축 · 지도 아래 줄의 꺾은선: 같은 단위들을 시간 순으로, 다섯 축을 한 그림에 */
  const lp=$("axLnP"), lin=lnOn?lp.getBoundingClientRect():null, lnH=lin&&lin.height>=2?axLineHtml(LM,Object.assign({w:lin.width-18,h:lin.height},lnO)):{plot:"",x:""};
  setHtml(lp,lnH.plot); setHtml($("axLnX"),lnH.x); setAttr(lp,"title",L(zMode?"lnTip":"lnTipM"));
  setText($("axTmT"),L("axTimeT")); setAttr($("axTmT"),"title",L(zMode?"lnTip":"lnTipM"));
  setHtml($("axTmLg"),AXES.map(k=>`<span data-k="${k}"><i></i>${esc(L("axName_"+k))}</span>`).join(""));
  /* 범례 한 줄: 표식 + 한두 낱말. 설명은 마우스를 올리면 */
  const li=(mk,tx,tip)=>`<span title="${esc(tip)}">${mk}<span>${esc(tx)}</span></span>`, it=[];
  if(any) it.push(lv&&!nw?li(MK.axBarE,L("lgNow"),L("lgBarTip")):li(MK.axBar,L(v?"lgBarMix":"lgBar"),L("lgBarTip")));      /* 첫 10초가 차기 전: 막대 = 지금 1초 */
  if(anyBand) it.push(li(MK.axBand,L("lgBand_"+st),L("lgBandTip")));
  if(anyEdge) it.push(li(MK.axLine,L("lgLine"),L("lgLineTip")));
  if(!zMode&&anyCtr) it.push(li(MK.axCtr,L(fOnly?"lgCtrF":"lgCtr"),L(fOnly?"lgCtrTipF":"lgCtrTip")));
  if(nDot) it.push(li(MK.axStrip,L("lgWdot"),L("lgWdotTip")));      /* 아래 꺾은선 줄은 제 머리줄에 이름과 색을 적는다 */
  if(lv&&nw) it.push(li(MK.axNow,L("lgNow"),L("lgNowTip")));
  if(cmp) it.push(li(cmp.fault?MK.axCmpF:MK.axCmp,L("lgCmp")(cmp.label),L("lgCmpTip")));
  setHtml($("axLeg"),it.join(""));
  watchAxes();
}
/* 칸 크기가 바뀌면(창 크기 · 옆 카드의 줄 수) 다시 그린다 — 막대와 띠는 칸에 대한 비율(%)이라 그대로 따라오고, 점의 자리 · 숫자의
   자리 · 가장 작은 막대 높이만 px 로 다시 센다. */
let AX_SIZE=null, AX_RO=null, AX_PEND=false, AX_CTX=null, AX_HIT=false;
function watchAxes(){
  if(AX_RO||typeof ResizeObserver==="undefined") return;
  AX_RO=new ResizeObserver(()=>{
    if(AX_PEND) return; AX_PEND=true;
    requestAnimationFrame(()=>{ AX_PEND=false;
      const p=$("axC0"); if(!p) return; const b=p.getBoundingClientRect(); if(b.width<2||b.height<2) return;
      if(AX_SIZE&&Math.abs(b.width-AX_SIZE[0])<1.5&&Math.abs(b.height-AX_SIZE[1])<1.5) return;
      try{ renderAxes(demoState()); }catch(e){ console.error("[page] axes redraw failed",e); }
    });
  });
  AX_RO.observe($("axPanel")); AX_RO.observe($("axC0"));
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
  /* t = 탭 이름 전체, f · l = 글 틀과 녹음 이름(자리가 모자라면 녹음 이름을 뺀다 — renderSpecCard · fitTools) */
  const tb=(k,key,l)=>({k,t:L(key)(l),f:L(key),l});
  const me=r.rec.id, b=tabSrcId(st,"b"), c=tabSrcId(st,"c"), T=[tb("a","tabMotor",r.rec.label)];
  if(st==="faults"){ if(b&&b!==me) T.push(tb("b","tabNearRec",labelOf(b))); T.push({k:"d",t:L("tabDiff"),lock:true}); return T; }
  if(st==="s0"){ T.push({k:"d",t:L("tabDiff"),lock:true}); return T; }
  if(b&&b!==me) T.push(tb("b",oneRef(st)?"tabRef":"tabNearN",labelOf(b)));
  if(c&&c!==me) T.push(tb("c","tabNearF",labelOf(c)));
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
  /* 'A/B' 뒤의 대역 · 이름은 자리가 모자라면 뺀다(.ll — fitTools). 다 쓴 이름은 aria-label · title 에 그대로 */
  const lh=(fn,x)=>esc(fn("\u0001")).replace("\u0001",`<em class="ll">${esc(x)}</em>`);
  if(st==="faults"){ const h=npHtml(L("lsAlt"),me,o), i=h.indexOf('<span class="np"');
    return {url:r.ab, html:i>0?h.slice(0,i)+`<em class="ll">${h.slice(i)}</em>`:h, text:L("lsAlt")(me,o), tip:L("lsAbTip")(me,o,part), np}; }
  const band=b&&fin(b.f_lo)&&fin(b.f_hi)?(r.ab_band||(/[?&]lo=/.test(r.ab)?r.ab:r.ab+(r.ab.indexOf("?")<0?"?":"&")+"lo="+encodeURIComponent(b.f_lo)+"&hi="+encodeURIComponent(b.f_hi))):null;
  if(band){ const bt=fmtBand(b.f_lo,b.f_hi); np.note=L("npBand")(bt);
    return {url:band, html:lh(L("lsAbBand"),bt), text:L("lsAbBand")(bt), tip:L("lsAbTip")(me,o,part)+" "+L("lsAbBandTip")(bt), np}; }
  return {url:r.ab, html:lh(L("lsAbAll"),o), text:L("lsAbAll")(o), tip:L("lsAbTip")(me,o,part), np};
}
/* 탭 줄은 한 줄이다(왼쪽 칸이 좁다). 탭 글자가 '…' 로 줄어들 만큼 좁으면 들어가는 첫 모양을 고른다:
   '듣기' 단추는 아이콘만(.tight) → 'A/B' 뒤의 대역 · 이름을 뺀다(.t2) → 둘 다 → 탭의 녹음 이름도 뺀다(.t3) → 탭을 촘촘하게(.t4) →
   그래도 모자라면 '…'. 뺀 이름은 title · aria-label 에 그대로 있다. 창 크기가 바뀌면 다시 잰다(core.js 의 resize). */
function fitTools(){
  const seg=$("specSeg"), lb=document.querySelector("#specCard .lbtns"), tl=seg&&seg.closest(".tools"); if(!seg||!lb||!tl) return;
  /* 1px 만 넘쳐도 '…' 가 글자 몇 개를 먹는다 — 여유 없이 잰다 */
  const cut=()=>[...seg.querySelectorAll("button>span")].some(b=>b.scrollWidth>b.clientWidth)||lb.offsetTop>seg.offsetTop+4;
  const set=ks=>{ lb.classList.toggle("tight",ks.includes("tight")); for(const k of ["t2","t3","t4"]) tl.classList.toggle(k,ks.includes(k)); };
  for(const ks of [[],["tight"],["t2"],["tight","t2"],["tight","t2","t3"]]){ set(ks); if(!cut()) return; }
  set(["tight","t2","t3","t4"]);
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
  /* 탭 글자는 span 안에 — 자리가 모자라면 녹음 이름(.tl)을 빼고(fitTools), 그래도 모자라면 '…'. 다 쓴 이름은 올리면 뜬다 */
  const th=t=>t.f?esc(t.f("\u0001")).replace("\u0001",`<em class="tl">${esc(t.l)}</em>`):esc(t.t);
  setHtml(seg,lv||!r?`<button class="on" disabled><span>${esc(lv?L("tabLive"):L("tabNone"))}</span></button>`:
    tabs.map(t=>t.lock?`<button disabled title="${esc(L("tabLocked")(t.t))}" aria-label="${esc(L("tabLocked")(t.t))}">${ICON.lock}<span>${esc(t.t)}</span></button>`
      :`<button class="${S.tab===t.k?"on":""}" aria-pressed="${S.tab===t.k}" data-act="tab" data-v="${t.k}" title="${esc(t.t)}"><span>${th(t)}</span></button>`).join(""));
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
    setText(sl,L("boxDiff")(band,sg(box.mean_db,1)+" dB")); setAttr(sl,"title",L(oneRef(st)?"boxTipB":"boxTip"));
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
  /* 그림 안의 글은 키워드만('3 dB 넘는 차이 없음' · '판정 보류 · 소리 잘림') — 풀어 쓴 까닭은 그 글에 올리면 뜬다(mtip) */
  const sm=$("specMsg"); let msg="", say="", mtip="";
  if(!lv&&!r) msg=L("recNone");
  else if(tab==="b"||tab==="c"){ const id=tabSrcId(st,tab); if(!(S.cmp&&S.cmp.id===id&&S.cmp.data)) msg=S.cmp&&S.cmp.err?L("recGone"):L("loading"); }
  else if(tab==="d"){ const d=curDiff();
    if(!d||!(d.rows|0)||!(d.cols|0)) msg=L("noDiff");
    else if(!diffCount(d)){ const k=v?null:verdictNow(), M=nf(diffMargin(),0), held=!v&&heldNow(); say=!held&&(k==="in"||k==="none")?"check":"info";
      msg=mh?L("diffHoldK")(mh):k==="hold"?L("tagHold"):held?L("diffHoldK")(L("flag_few")):L("diffNoneK")(M);
      mtip=mh?L("diffNoneMix")(mh):k==="hold"?L("diffNoneHold"):held?L("diffNoneUse"):k==="out"?L("diffNoneOut")(M):L(oneRef(st)?"diffNoneB":"diffNone")(M); } }
  setCls(sm,"smsg"+(say?" say":tab==="d"?" dark":""));
  setHtml(sm,say?`<span>${ICON[say]}<span>${esc(msg)}</span></span>`:esc(msg));
  setHidden(sm,!msg);
  $("spec").parentElement.classList.toggle("paper",tab==="d"&&diffGrid());      /* 차이 지도는 흰 바탕 — 둥근 모서리에 스펙트로그램의 짙은 바탕이 비치지 않게 */
  /* 가로 · 세로의 숫자는 지금 보이는 녹음의 것이다 — 견주는 녹음은 길이가 다르다(한 대 기준 60초와 방금 들은 30초) */
  const dd=dispOf(), other=tab==="b"||tab==="c", sd=lv||tab==="d"?null:shownDisp(st), flo=sd&&sd.f_lo||dd.f_lo||50, fhi=sd&&sd.f_hi||dd.f_hi||12000;
  const dur=lv||!r||!r.rec?nf(spanS(),0):!other?nf(r.rec.dur_s,0):sd?nf(fin(sd.dur_s)?sd.dur_s:(sd.cols|0)*(sd.hop_s||0.01),0):null;
  /* 카드 머리 오른쪽: (견주는 녹음이면 그 이름 · 길이) · (차이 지도면 다른 칸 수) · 색 범례. 가로 · 세로가 무엇인지와 그림 설명은
     그림에 올리면 뜬다(title) */
  let axTx="";
  if(tab==="d"){
    const d=curDiff(), cnt=d&&(v?!mh:!heldNow())?L("axDiffN")(diffCount(d)):"";
    setText($("specAxis"),cnt); axTx=d?(cnt?L("axDiffTip")(diffCount(d),nf(diffMargin(),0))+" · ":"")+L("axDiff")(d.cols|0,d.rows|0,ns(ANA().win_s)):"";
    setHtml($("specLegend"),`<span class="leg"><span class="sw" style="background:#2f5d8a"></span>${esc(L("lgLess"))}`+
      `<span class="sw" style="background:#efedee"></span>${esc(L("lgWithin")(nf(diffMargin(),0)))}<span class="sw" style="background:#b24a05"></span>${esc(L("lgMore"))}</span>`);
  }else{
    setText($("specAxis"),""); axTx=dur==null?"":L("axSpec")(dur,fmtHz(flo),fmtHz(fhi));
    setHtml($("specLegend"),`<span class="leg">${esc(L("weak"))}<span class="grad"></span>${esc(L("strong"))}</span>`);
  }
  setAttr($("specAxis"),"title",axTx); setAttr($("specLegend"),"title",tab==="d"?L("lgDiffTip")(nf(diffMargin(),0)):"");
  setAttr($("specPlot"),"title",[mtip||specCaption(st,lv),axTx].filter(Boolean).join("\n"));
  setHtml($("specMeta"),dur!=null&&other?`<b>${esc(L("specMetaRec")(labelOf(tabSrcId(st,tab)),dur))}</b>`:"");
  setAttr($("specMeta"),"title",dur==null?"":other?"":L("specMeta")(dur));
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
   판정은 점수 하나로 한다. 이 줄이 화면의 주인공이다: 판정 낱말(같다 · 다르다 / 범위 안 · 밖)을 가장 큰 글자로, 그 옆에 점수와 지금 선,
   아래에 키워드 칩(밖인 축 · 근거 두 조각 · 알림). 문장은 화면에 두지 않는다 — 뜻을 푸는 말은 판정 낱말과 칩에 올리면 뜬다(title).
   겹치지 않는 10초가 둘 모이기 전(20초 전)에는 '잠정' 칩과 함께 옅게 그린다. */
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
/* [이름, '×3.4', 더 큰 쪽인가] 들 */
function evidenceParts(v){
  if(!v) return [];
  const e=v.r_emb, b=v.r_band, x=q=>+q>R_TEN?L("xOver10"):L("xTimes")(scoreTx(q)), it=[], mild=bothMild(v);
  if(fin(e)) it.push([L("evEmb"),x(e),!mild&&fin(b)&&+e>=+b]); if(fin(b)) it.push([L("evBand"),x(b),!mild&&(!fin(e)||+b>+e)]);
  return it;
}
const evidenceTx=v=>evidenceParts(v).map(([n,t])=>n+" "+t).join(" · ");      /* 점수 띠의 점에 올리면 뜨는 글 */
/* 점선 밖인 축의 이름(문장용) — 튀는 음은 몇 Hz 인지 알면 같이 적는다 */
function axesOutNames(list){
  return list.filter(a=>a.out).map(a=>a.key==="tone"?L("axSent_tone")(a.aux&&fin(a.aux.hz)?fmtHz(a.aux.hz):""):L("axName_"+a.key));
}
/* 밖인 축의 칩: 축 색의 네모 + 이름 + '밖'(색만으로 알리지 않는다). 튀는 음은 몇 Hz 인지 알면 같이.
   줄이 모자랄 때 쓰는 묶음 칩('3축 밖' + 색 네모들)도 같이 만든다 — 어느 쪽을 보일지는 fitChips 가 잰 뒤에 정한다 */
function axesOutChips(list,tip){
  const o=list.filter(a=>a.out), t=tip?` title="${esc(tip)}"`:""; if(!o.length) return [];
  return o.map(a=>`<span class="kchip b axc"${t}><i style="background:var(--ax-${a.key})"></i>`+
    `${esc(L("axName_"+a.key))}${a.key==="tone"&&a.aux&&fin(a.aux.hz)?`<span class="hz"> ${esc(fmtHz(a.aux.hz))}</span>`:""}<em>${esc(L("outK"))}</em></span>`)
    .concat(`<span class="kchip b axall"${t}>${o.map(a=>`<i style="background:var(--ax-${a.key})"></i>`).join("")}${esc(L("axesOutN")(o.length))}</span>`);
}
function joinAnd(n){ if(n.length===1) return n[0]; if(LANG!=="ko") return n.length===2?n[0]+" and "+n[1]:n.slice(0,-1).join(", ")+" and "+n[n.length-1]; if(n.length===2) return n[0]+josa(n[0],"과","와")+" "+n[1]; return n.join(" · "); }
const holdK=v=>L("flag_"+(STR.ko["flag_"+v.hold]!==undefined?v.hold:"error"));      /* 보류한 까닭 — 칩에 쓰는 짧은 말(세 낱말 안쪽) */
function renderStrip(st){
  const r=S.result, el=$("vStrip"), lv=liveView(), v=vNow(), mx=curVariant(), list=axesView(st);
  let cls="vstrip", main="", sc="", chips=[];      /* main = 판정 낱말(+ 셋업 열기) · sc = 점수 · 지금 선 */
  const tt=t=>t?` title="${esc(t)}"`:"";
  const hero=(c,t,tip,ic)=>`<span class="hero${c?" "+c:""}"${tt(tip)}>${ic||""}${esc(t)}</span>`;
  const kc=(c,t,tip,ic)=>`<span class="kchip${c?" "+c:""}"${tt(tip)}>${ic||""}${esc(t)}</span>`;
  const cta=`<button class="cta" data-act="openSetup">${esc(L("ctaOpen"))}${ICON.arrow}</button>`;
  /* 판정이 없는 상태에서도 못 쓰는 녹음이면 그 까닭을 칩으로 */
  const why=v&&v.hold&&!isRefState(st)?kc("warn",holdK(v),holdTx(v),ICON.warn):"";
  if(lv&&S.purpose!=="inspect") main=hero("",L("tagSetupRec"),L("sentSetupRec"));
  else if(st==="s0"){ main=hero("",L("tagS0"),L("sentS0")(nf(TK().ref_s,0)))+cta; if(why) chips.push(why); }
  else if(st==="diff"){ const one=nMotor()===1;
    main=hero("",L("tagDiff"),one?L("sentDiffOne")(ns(nBlock()*ANA().win_s),nf(TK().ref_s,0)):L("sentDiff")(nMotor()))+cta; if(why) chips.push(why); }
  else if(st==="faults"){
    const mp=curMap(st), pr=mp&&mp.pairs, n=mp?(mp.points||[]).length+(mp.self&&fin(mp.self.x)?1:0):nSample(), two=pr&&pairOk(pr.near)&&pairOk(pr.far)&&!samePair(pr);
    main=hero("",L("tagLock"),L("sentFaults")(n)+(two?" "+L("sentPairs")(labelOf(pr.near[0]),labelOf(pr.near[1]),labelOf(pr.far[0]),labelOf(pr.far[1])):""),ICON.lock)+cta; if(why) chips.push(why);
  }else{
    const W={base:["tagSame","tagDiffer"],range:["tagIn","tagOut"]}[st]||["tagIn","tagOut"], k=verdictNow(), prov=!!(v&&v.provisional), two=ns(2*ANA().win_s);
    if(mx){
      const inn=varIn(mx,S.dial.pos), {out:was,only}=ladderStart(), db=sg(mx.db,0)+" dB", lab=r.rec.label;
      const s=inn===null?L("sentTryHold")(lab,db,mixHold(mx)||L("flag_error")):(only?L("tryOnly"):"")+L(inn?(was?"sentTryBack":"sentTryIn"):was?"sentTryStill":"sentTryOut")(lab,db);
      cls+=" try";
      main=inn===null?hero("hold",L("tagHold"),s):hero(inn?"in":"out",L(W[inn?0:1]),s); sc=scoreHtml(mx.r,inn);
      chips.push(kc("try",L("chipMix")(db),s,ICON.try));
      if(inn===null) chips.push(kc("warn",mixHold(mx)||L("flag_error"),s,ICON.warn));
      chips.push(...evChips(mx));
    }else if(!lv&&r&&r.pending){ main=hero("",L("tagAgain"),L("sentAgain")); sc=scoreHtml(null); }
    else if(lv&&S.again){ main=hero("",L("tagAgain"),L("sentAgainLive")); sc=scoreHtml(null); }
    else if(!v){ main=hero("",lv?L("tagListen"):L("tagWait"),lv?L("sentWaitLive")(ns(ANA().win_s),two):L("sentWait")(fileDev())); sc=scoreHtml(null); }
    else if(k==="hold"){ cls+=" hold"; main=hero("hold",L("tagHold"),holdTx(v)); chips.push(kc("warn",holdK(v),holdTx(v),ICON.warn)); }
    else if(k==="in"||k==="out"){
      const out=k==="out", names=axesOutNames(list), rr=fin(v.r)?+v.r:null;
      cls+=out?" out":" in"; if(prov) cls+=" prov";
      /* 뜻을 푸는 문장(판정 낱말에 올리면 뜬다) */
      let s;
      if(prov) s=lv?L("sentProv")(two):L("sentProvEnd");
      else if(v.unit_based) s=L("sentUnit")(r.rec.label);
      else if(!out) s=LF(rr!=null&&rr<=1?"sentCore":"sentNear");
      else s=rr!=null&&rr>R_TEN?LF("sentOver10"):LF("sentOut")(scoreTx(rr));
      /* 반올림한 숫자가 선과 같아 보이는 '밖' 은 그 사실을 말로 적는다 */
      if(out&&!prov&&!v.unit_based&&rr!=null&&scoreTx(rr)===nf(marginOf(S.dial.pos),2)) s+=" "+L("sentJust");
      if(out&&!prov) s+=" "+(names.length?L("sentAxes")(joinAnd(names)):L("sentNoAxis"));
      const axTip=names.length?(out?L("sentAxes")(joinAnd(names)):L("noteAxis")(joinAnd(names))):"";
      main=hero(out?"out":"in",L(W[out?1:0]),s); sc=scoreHtml(rr,!out);
      if(prov) chips.push(kc("prov",L("chipProv"),L("provTip")(two)));
      else if(lv) chips.push(kc("live",L("chipSoFar")));
      if(v.unit_based) chips.push(kc("",L("chipUnit"),L("sentUnit")(r.rec.label)));
      chips.push(...axesOutChips(list,axTip),...evChips(v));
    }else{ main=hero("",L("tagWait"),L("sentWait")(fileDev())); sc=scoreHtml(null); }
  }
  /* 셋업을 바꿨는데 보고 있는 결과가 바뀌기 전 기준으로 잰 것이면 그 사실을 적는다(대개는 서버가 새 기준으로 다시 재서 보낸다) */
  if(!lv&&r&&r.state&&S.setup&&(r.state!==appliedState()||(r.applied_rev!=null&&S.appliedRev>=0&&r.applied_rev!==S.appliedRev))&&!busyKind()) chips.unshift(kc("warn",L("chipStale"),L("staleRef"),ICON.warn));
  /* 선의 세 자리(느슨 · 보통 · 엄격)는 판정이 있는 상태에서 점수 바로 아래에 — 선의 값은 점수 옆 '선 1.25' 한 곳에만 적는다.
     '예시 기준' 은 이 상자 아래 한 줄(기준 옆)에 있다(map.js renderBottom) */
  const dial=isRefState(st)?`<div class="vdial">${dialHtml(S.dial.pos)}</div>`:"";
  if(!sc&&!dial) cls+=" solo";
  setCls(el,cls); setHtml(el,`<div class="vmain">${main}</div>${sc}<div class="vchips">${chips.join("")}</div>${dial}`);
  fitHero(); watchHero();
}
/* 판정 낱말이 줄보다 길면(영어 · 좁은 창) 들어가는 만큼만 줄인다 — 낱말을 자르거나 점수를 밀어내지 않는다 */
function fitHero(){
  const el=$("vStrip"), h=el&&el.querySelector(".hero"); if(!h) return;
  h.style.removeProperty("--hk");
  const need=h.scrollWidth, have=h.clientWidth;
  if(have>40&&need>have+0.5) h.style.setProperty("--hk",Math.max(0.45,have/need*0.985).toFixed(3));
  fitChips();
}
/* 칩 줄이 넘치면 덜 중요한 것부터 접는다 — 숫자가 든 칩이 '…' 로 잘리지 않게:
   k1 = 튀는 음의 Hz 를 뺀다 · k2 = 축 칩들을 '3축 밖' 하나로 묶는다 · k4 = 그래도 넘치면 줄인다 */
function fitChips(){
  const el=$("vStrip"), c=el&&el.querySelector(".vchips"); if(!c) return;
  c.className="vchips";
  for(const k of ["k1","k2","k4"]){ if(c.clientWidth<40||c.scrollWidth<=c.clientWidth+0.5) break; c.classList.add(k); }
}
let HERO_RO=null;
function watchHero(){
  if(HERO_RO||typeof ResizeObserver==="undefined") return;
  const el=$("vStrip"); if(!el) return; let w0=0;
  HERO_RO=new ResizeObserver(()=>{ const w=el.clientWidth; if(Math.abs(w-w0)<1) return; w0=w; requestAnimationFrame(fitHero); });
  HERO_RO.observe(el);
}
/* 두 수가 무엇 대비인가. 부분마다 기준 단위들의 그 부분 값 중 가장 큰 것으로 나눈 것인데, 기준이 그쪽으로 아주 고르면 엔진이 미리 정한
   가장 작은 폭으로 나눈다 — 어느 쪽인지는 엔진이 부분마다 적어 준다(fixed {emb, band}). 반환 = 폭으로 나눈 부분의 이름들, 화면에 적힌
   부분이 모두 그러면 all */
function evFixed(v){
  const p=[["evEmb","emb"],["evBand","band"]].filter(([,q])=>fin(v["r_"+q])), f=p.filter(([,q])=>v.fixed&&v.fixed[q]===true);
  return {names:f.map(([k])=>L(k)),all:f.length>0&&f.length===p.length};
}
/* 근거 칩 둘: '소리 지문 ×10+' · '대역 ×3.4' — 더 큰 쪽이 굵다. 무엇 대비인지와 두 낱말의 뜻은 올리면 뜬다 */
function evChips(v){
  const it=evidenceParts(v); if(!it.length) return [];
  const fx=evFixed(v), part=fx.all?"":fx.names.join(" · "), cap=bothMild(v)?L("evBoth"):fx.all?L("evCap_fix"):part?L("evCap_mix")(part):L("evCap");
  const tip=esc(cap+"\n"+L("evTip")(fx.all,part));
  return it.map(([n,t,big])=>`<span class="kchip${big?" b":""}" title="${tip}">${esc(n)} ${esc(t)}</span>`);
}

/* ── 결과 메시지 ───────────────────────────────────────────── */
H.result=function(m){
  if(typeof logPut==="function") logPut(m);      /* 기록 화면의 목록에 잇는다 — 아래에서 화면에 올리지 않는 결과도 녹음은 장부에 있다 */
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
  if(m&&m.reason==="session"&&typeof logClear==="function") logClear();      /* 세션을 비웠다 — 검사 녹음도 서버에서 사라졌다 */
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

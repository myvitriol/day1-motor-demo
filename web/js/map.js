"use strict";
/* map — 소리의 지도 카드: 지도 그림 · 이름표 자리 · 쌍 듣기 · 차이를 표시할 선(dial) · 그 아래 설명들.
   기준이 있으면 극좌표: 반지름 = 판정 점수 r(10초 점수 띠와 같은 눈금, trend.js rUnit), 원 = 선의 세 자리. 바깥 원 밖은 눌러 그려
   40배 벗어난 소리도 한 그림에 들어간다. 원 밖 점의 방향 = 가장 크게 다른 소리 쪽(불량 종류가 아니다).
   기준 점 = 한 대 기준이면 그 녹음의 겹치지 않는 10초들, 여러 대 기준이면 모터들. 별 = 지금 녹음, 옅은 점들 = 그 10초 단위들.
   기준이 없으면(관찰 · 차이 보기 · 불량만) 녹음끼리 거리로 펼친 그림(MDS)과 가장 닮은 쌍 · 가장 다른 쌍. */
const MW=460, MH=380, CX=185, CY=175, MAP_R0=106, MAP_RMAX=148, MAP_AX=170;     /* 느슨 자리 원 · 가장 먼 자리 · 5축 이름의 반지름 */
const mapR=r=>rUnit(r,MAP_R0/MAP_RMAX)*MAP_RMAX;
const pct=(x,y)=>`left:${(x/MW*100).toFixed(2)}%;top:${(y/MH*100).toFixed(2)}%`;
const LVLKEY={"-1":"loose","0":"normal","1":"strict"};
function starPath(cx,cy,R=12,r=5){ let d=""; for(let i=0;i<10;i++){ const a=-Math.PI/2+i*Math.PI/5, q=i%2?r:R;
  d+=(i?"L":"M")+(cx+q*Math.cos(a)).toFixed(1)+","+(cy+q*Math.sin(a)).toFixed(1);} return d+"Z"; }
const diamond=(x,y,r=6.5)=>`M${x.toFixed(1)},${(y-r).toFixed(1)}L${(x+r).toFixed(1)},${y.toFixed(1)}L${x.toFixed(1)},${(y+r).toFixed(1)}L${(x-r).toFixed(1)},${y.toFixed(1)}Z`;
const mapAxisDeg=()=>Object.assign({},MAP_AXIS_DEG_DEFAULT,(S.hello&&S.hello.map_axis_deg)||{});

/* ── 듣는 동안의 별 ── 결과와 같은 규칙으로 방향을 정한다(엔진 scoring.polar_dir · gap_angle): 점선을 넘은 축 가운데 가장 크게 벗어난
   쪽, 이웃 축도 넘었으면 그쪽으로 20도까지 기운다. 넘은 축이 없으면 기준 점들 사이의 가장 넓은 틈. 그래야 결과가 오는 순간 별이 뛰지 않는다. */
const wrapDeg=d=>((d+180)%360+360)%360-180;
function polarDir(list){
  const deg=mapAxisDeg(), z={}, up=[];
  for(const a of list){ const e=Array.isArray(a.edge)?a.edge[1]:null, sp=+a.spread;
    if(!fin(a.center)||!(sp>0)||!fin(e)||!fin(a.value)) continue;
    const v=(a.value-a.center)/sp; if(v>(e-a.center)/sp){ z[a.key]=v; up.push(a.key); } }
  if(!up.length) return null;
  const k=up.reduce((x,y)=>z[y]>z[x]?y:x), ord=[...AXES].sort((x,y)=>wrapDeg(deg[x])-wrapDeg(deg[y])), i=ord.indexOf(k);
  const nb=[ord[(i+4)%5],ord[(i+1)%5]].filter(x=>up.indexOf(x)>=0); let a=+deg[k];
  if(nb.length){ const j=nb.reduce((x,y)=>z[y]>z[x]?y:x), d=wrapDeg(deg[j]-a); a+=(d>0?1:-1)*20*Math.min(1,z[j]/Math.max(z[k],1e-9)); }
  return wrapDeg(a);
}
function gapDeg(pts){
  const d=pts.filter(p=>!p.dir&&fin(p.deg)).map(p=>((+p.deg%360)+360)%360).sort((x,y)=>x-y); if(!d.length) return -90;
  let g=-1, at=0; d.forEach((v,i)=>{ const q=((d[(i+1)%d.length]-v)%360+360)%360||360; if(q>g+1e-6){ g=q; at=v; } });
  return wrapDeg(at+g/2);
}
function liveSelf(st,am){
  const w=lastWin(), t=w&&w.take, tk=takeNow(); if(S.purpose!=="inspect"||!t||!fin(t.r)) return null;
  const dir=varIn(t,1)===false?polarDir(axesView(st)):null;
  return {id:tk?tk.id:null,label:tk&&tk.label||"",r:+t.r,deg:dir==null?gapDeg(am.points||[]):dir,dir:dir!=null,
          trail:S.wins.map(x=>winUsed(x,st)&&x.scores&&fin(x.scores.r)?+x.scores.r:null)};
}
/* 지금 그리는 지도 — 결과가 있으면 결과의 지도, 듣는 중 · 첫 녹음 전이면 적용본의 지도(기준 점들)에 지금까지의 별을 얹는다. */
function curMap(st){
  const r=S.result, lv=liveView(), am=(appl()||{}).map;
  if(!lv&&r&&r.map&&r.map.mode) return r.map;
  if(!am||!am.mode||am.mode==="empty"||!(am.points||[]).length) return isRefState(st)?{mode:"polar",points:[],self:null,pairs:null}:null;
  return Object.assign({},am,{self:lv&&am.mode==="polar"?liveSelf(st,am):null,pairs:am.pairs||null});
}
const samePair=pr=>pairOk(pr.near)&&pairOk(pr.far)&&[...pr.near].map(String).sort().join()===[...pr.far].map(String).sort().join();
function renderMapCard(st){
  const r=S.result, lv=liveView(), n=nMotor();
  /* 무엇과 견주는지 — 카드 이름에 올리면 뜬다 */
  setAttr($("mapT"),"title",st==="base"?L("cmpBase")(appliedLists().normals.length>1):st==="range"?L("cmpRange")(n):st==="diff"?L("cmpDiff")(n):st==="faults"?L("cmpFaults"):L("cmpS0"));
  const em=$("embChip"); setHidden(em,!(isRefState(st)&&(lv||!r?!embOn()||(appl()||{}).embedding===false:r.embedding===false)));
  setText(em,L("embOff")); setAttr(em,"title",L("embOffTip"));
  renderStrip(st); renderTrend(st);
  const mp=curMap(st), out=paintMap(st,mp);
  /* 쌍 듣기 단추 — 가장 닮은 쌍 · 가장 다른 쌍. 견줄 녹음이 하나뿐이면(한 대 기준 + 방금 녹음) 둘이 같은 쌍이라 하나만 둔다.
     두 이름은 .np — 재생하는 동안 지금 나는 쪽이 채워진다. 고른 쌍의 표시(.sel)는 쌍의 선을 늘 그리는 펼친 그림에서만.
     듣는 동안에는 숨긴다(소리를 틀면 마이크 녹음에 섞인다) — 줄의 자리는 남겨 지도 크기가 바뀌지 않게 한다. */
  const pb=$("pairBtns"), pr=!lv&&mp&&(mp.mode==="mds"||mp.mode==="polar")?mp.pairs:null, has=!!(pr&&(pairOk(pr.near)||pairOk(pr.far)));
  if(has){
    const sel=mp.mode==="mds", part=ns(abPlan().part), one=samePair(pr);
    const b=(k,ids,key)=>{ if(!pairOk(ids)) return ""; const a=labelOf(ids[0]), c=labelOf(ids[1]);
      return `<button class="pbtn${sel&&!one&&S.pair===k?" sel":""}" data-act="pair" data-v="${k}" title="${esc(L("lsAbTip")(a,c,part))}">${PICO}<span>${npHtml(L(key),a,c)}</span></button>`; };
    setHtml(pb,b("near",pr.near,one?"pairOne":"pairNear")+(one?"":b("far",pr.far,"pairFar")));
    for(const k of ["near","far"]){ const el=pb.querySelector(`[data-v="${k}"]`); if(!el) continue;
      const u=pairUrl(pr[k]); el.classList.toggle("playing",isPlaying(u)&&AEL_BTN===el); bindPairBtn(el,u); }
  }else setHtml(pb,"");
  setCls(pb,"pairs"+(isRefState(st)?" keep":"")); setHidden(pb,!has&&!isRefState(st));
  setAttr($("mapFrame"),"title",mp&&mp.mode==="polar"?L(out.dia?"capMapTry":"capMapRef"):mp&&mp.mode==="mds"&&out.svg?L("capMapMds"):L(r?"capMapS0":"capMapNone"));
  renderBottom(st);
}

/* ── 이름표 자리 고르기 ── 디자인 단위(460×380)로 글자 상자를 어림해, 이미 놓인 상자 · 점과 덜 겹치는 후보를 고른다.
   글자는 px 크기라 지도가 작게 그려질수록 상대적으로 커진다 — 지금 그려지는 폭으로 px → 디자인 단위를 바꾼다(LAB_SCL). */
let LAB_SCL=1/0.68;          /* paintMap 이 지도 실제 폭으로 다시 정한다(못 쟀으면 가장 작게 그려질 때 배율 약 0.68) */
/* 글자 폭 어림: 한글 · ★ = 1em, 영어 대문자 0.7em, 그 밖 0.62em, 빈칸 0.3em */
function labW(t,px){ let w=0; for(const ch of String(t)) w+=/[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3\u2605]/.test(ch)?px:(ch===" "?px*0.3:/[A-Z]/.test(ch)?px*0.7:px*0.62); return w; }
/* 이름표 글자 크기(px) — 한 화면 배치에서는 지도 칸 크기에 따라 바뀐다(index.html .lab). paintMap 이 숨은 견본 글자로 한 번 잰다. */
let LAB_PX={n:13,star:13,ax:13};
function measureLabPx(){
  const box=$("mapLabs"); if(!box) return;
  const o={};
  for(const [k,c,d] of [["n","lab",13],["star","lab star",13],["ax","lab ax",13]]){
    const sp=document.createElement("span"); sp.className=c; sp.style.visibility="hidden"; sp.textContent="x"; box.appendChild(sp);
    const v=parseFloat(getComputedStyle(sp).fontSize); o[k]=v>=8&&v<=24?v:d; sp.remove(); }
  LAB_PX=o;
}
function labBox(x,y,t,px,padX,padY,ax,ay){ const w=(labW(t,px)+2*padX+2)*LAB_SCL, h=(px*1.3+2*padY)*LAB_SCL;   /* +2px: 어림 오차 여유 */
  return {x0:x-ax*w,y0:y-ay*h,x1:x-ax*w+w,y1:y-ay*h+h}; }
/* 후보 자리를 지도 틀(0…MW × 0…MH) 안으로 민다 — 이름표가 틀 밖으로 나가 잘리거나 옆 칸(소리 5축)에 얹히지 않게. 상자와 자리를 같이 옮긴다 */
function fitIn(c){ const b=c.b, dx=b.x0<0?-b.x0:b.x1>MW?MW-b.x1:0, dy=b.y0<0?-b.y0:b.y1>MH?MH-b.y1:0;
  if(dx||dy){ c.x+=dx; c.y+=dy; b.x0+=dx; b.x1+=dx; b.y0+=dy; b.y1+=dy; } return c; }
/* 겹침 점수 = 겹치는 상자마다 무게(이름표 · 별 3, 견본 점 · 마름모 · 화살표 2, 기준 점 1) + 지도 밖으로 크게 나가면 3.
   점은 무게 × 덮인 비율로 센다 — 모든 후보가 무언가를 덮을 때 덜 덮는 자리를 고르게. 가장자리를 1.5 단위쯤 스치는 것은 세지 않는다. */
function mkPlacer(){
  const B=[];
  const hits=b=>{ let n=0;
    for(const o of B){ const ix=Math.min(b.x1,o.x1)-Math.max(b.x0,o.x0)-1.5, iy=Math.min(b.y1,o.y1)-Math.max(b.y0,o.y0)-1.5;
      if(ix>0&&iy>0) n+=o.frac?o.w*Math.min(1,(ix*iy)/Math.max(1,(o.x1-o.x0)*(o.y1-o.y0))):o.w; }
    if(b.x0<-12||b.x1>MW+12||b.y0<-6||b.y1>MH+8) n+=3;
    return n; };
  const add=(b,w,opt)=>{ b.w=w==null?3:w; if(opt) Object.assign(b,opt); B.push(b); return b; };
  /* 선은 짧은 상자들로 — 이름표가 선 위에 얹히지 않게 */
  const line=(a,b,w)=>{ const n=Math.max(1,Math.round(Math.hypot(b[0]-a[0],b[1]-a[1])/9)); for(let i=0;i<=n;i++){ const x=a[0]+(b[0]-a[0])*i/n, y=a[1]+(b[1]-a[1])*i/n; add({x0:x-2.5,y0:y-2.5,x1:x+2.5,y1:y+2.5},w==null?0.4:w); } };
  return {add, line, dot:(x,y,r,w)=>add({x0:x-r,y0:y-r,x1:x+r,y1:y+r},w==null?1:w,{frac:true}), hits,
    pick:(cands,w)=>{ let best=null, bn=1e9; for(const c of cands){ const n=hits(c.b)+(c.pen||0); if(n<bn-1e-9){ bn=n; best=c; } } add(best.b,w==null?3:w); return best; }};
}
/* 지도 그림 + 이름표 + 범례. 이름표 자리는 지도가 그려지는 크기에 따라 고르므로, 지도 칸 크기가 바뀌면 이것만 다시 부른다(watchMap). */
let MAP_W=0, MAP_RO=null, MAP_PEND=false;
function paintMap(st,mp){
  const fr=$("mapFrame"), fw=fr?fr.getBoundingClientRect().width:0;
  MAP_W=fw; LAB_SCL=fw>=40?MW/fw:1/0.68;
  if(fw>=40) measureLabPx();
  let out={svg:"",labs:"",leg:[]};
  MAP_POS={}; MAP_MODE=mp&&mp.mode||null;
  if(mp&&mp.mode==="polar") out=polarMap(st,mp);
  else if(mp&&mp.mode==="mds"&&((mp.points&&mp.points.length)||mp.self)) out=mdsMap(st,mp);
  else out=emptyMap(st);
  setHtml($("mapSvg"),out.svg); setHtml($("mapLabs"),out.labs);
  setAttr($("mapSvg"),"aria-label",out.aria||L("tMap"));
  setHtml($("mapLegend"),out.leg.join(""));
  NP_DIRTY=true;                  /* 쌍 듣기 도중이면 다음 프레임에 두 점의 표시를 새 그림 위에 다시 얹는다 */
  watchMap();
  return out;
}
function watchMap(){
  if(MAP_RO||typeof ResizeObserver==="undefined") return;
  const fr=$("mapFrame"); if(!fr) return;
  MAP_RO=new ResizeObserver(()=>{
    if(MAP_PEND) return; MAP_PEND=true;
    requestAnimationFrame(()=>{ MAP_PEND=false;
      const w=fr.getBoundingClientRect().width; if(w<40||Math.abs(w-MAP_W)<2) return;
      try{ const st=demoState(); paintMap(st,curMap(st)); }catch(e){ console.error("[page] map redraw failed",e); }
    });
  });
  MAP_RO.observe(fr);
}
const f1=v=>(+v).toFixed(1);
const ptTip=(name,r,inn)=>`<title>${esc(L("ptTip")(name,scoreTx(r,inn)))}</title>`;
function polarMap(st,mp){
  const pos=S.dial.pos, m=marginOf(pos), lv=liveView(), base=st==="base", r=S.result;
  const P=(rr,deg,dq)=>{ const a=(fin(deg)?+deg:0)*Math.PI/180, q=mapR(rr)+(dq||0); return [CX+q*Math.cos(a),CY+q*Math.sin(a)]; };
  let svg="", labs=[];
  const PL=mkPlacer(), TH=d=>d*Math.PI/180;
  /* 10배 자리의 옅은 원과 가장 먼 자리 — 바깥 원 밖은 눌러 그린 자리라는 것이 보이게 */
  svg+=`<circle cx="${CX}" cy="${CY}" r="${f1(mapR(R_TEN))}" fill="none" stroke="#e0dddf" stroke-width="1.2" stroke-dasharray="1 5" stroke-linecap="round"/>`;
  /* 5축 눈금: 바깥의 짧은 선 + 이름(그 축 색의 점과 함께). '점선 밖' 인 축의 이름은 테두리와 '밖'. 이름은 점 · 별을 그린 뒤에 놓는다 */
  const deg=mapAxisDeg(), outs={}; if(S.purpose==="inspect"||!lv) for(const a of axesView(st)) if(a.out) outs[a.key]=1;
  for(const key of AXES){ const c=Math.cos(TH(deg[key])), s=Math.sin(TH(deg[key]));
    svg+=`<line x1="${f1(CX+(MAP_RMAX+3)*c)}" y1="${f1(CY+(MAP_RMAX+3)*s)}" x2="${f1(CX+(MAP_RMAX+10)*c)}" y2="${f1(CY+(MAP_RMAX+10)*s)}" stroke="#8a8789" stroke-width="2.6" stroke-linecap="round"/>`; }
  /* 원: 지금 선은 청록 실선, 다른 두 자리는 회색 점선 */
  const rings=[-1,0,1].map(p=>({p,v:marginOf(p)})).filter(q=>q.v!=null);
  for(const q of rings) if(q.p!==pos) svg+=`<circle cx="${CX}" cy="${CY}" r="${f1(mapR(q.v))}" fill="none" stroke="#c9c7c8" stroke-width="1.4" stroke-dasharray="4 5"/>`;
  if(m!=null) svg+=`<circle cx="${CX}" cy="${CY}" r="${f1(mapR(m))}" fill="#00a884" fill-opacity="0.07" stroke="#00a884" stroke-width="2.5"/>`;
  svg+=`<path d="M${CX-4},${CY}h8M${CX},${CY-4}v8" stroke="#b9b6b8" stroke-width="1.4"/>`;
  /* 기준 점 · 견본 점 */
  const pts=(mp.points||[]).filter(p=>fin(p.r)), refs=pts.filter(p=>p.role==="normal"), far=refs.length?refs.reduce((x,y)=>+y.r>+x.r?y:x):null;
  const named=[]; let anyS=false;
  for(const p of pts){ const [x,y]=P(p.r,p.deg), nm=p.role==="normal"?unitName(p):p.label;
    if(p.id!=null) MAP_POS[p.id]=[x,y];
    if(p.role==="normal"){ const R=p.kind==="block"?4.4:5.4;
      svg+=`<circle cx="${f1(x)}" cy="${f1(y)}" r="${R}" fill="${p.kind==="block"?"#7d7a7c":"#5f5c5e"}">${ptTip(nm,p.r)}</circle>`; PL.dot(x,y,R+0.6);
      if(p===far) named.push([x,y,"n",nm]);
      /* 쌍 듣기는 녹음(take) 단위다 — 블록으로 그린 기준에서는 가장 닮은 10초의 점을 그 녹음의 자리로 쓴다 */
      if(p.kind==="block"&&p.take_id!=null){ const nt=r&&r.nearest&&String(r.nearest.normal)===String(p.take_id)&&fin(r.nearest.t_s)?Math.abs(r.nearest.t_s-p.t_s):1e3+(+p.t_s||0), o=MAP_POS["#"+p.take_id];
        if(o===undefined||nt<o){ MAP_POS["#"+p.take_id]=nt; MAP_POS[p.take_id]=[x,y]; } }
    }else{ anyS=true; PL.dot(x,y,6.5,2);
      svg+=`<circle cx="${f1(x)}" cy="${f1(y)}" r="6.5" fill="#c2570c">${ptTip(nm,p.r,varIn(p,pos))}</circle>`; named.push([x,y,"f",nm]); }
  }
  /* 별과 그 10초 단위들(시간 순서로 조금씩 비켜 놓은 옅은 점) */
  const self=mp.self&&fin(mp.self.r)?mp.self:null, v=curVariant(); let sx=null, sy=null, trail=false;
  if(self){
    [sx,sy]=P(self.r,self.deg); if(self.id!=null) MAP_POS[self.id]=[sx,sy];
    PL.add({x0:sx-15,y0:sy-15,x1:sx+15,y1:sy+15},3);
    svg+=`<circle cx="${f1(sx)}" cy="${f1(sy)}" r="18" fill="#1f1d1e" fill-opacity="0.08"/>`;
    const tr=(self.trail||[]).map(x=>fin(x)?+x:null), n=tr.length, q0=Math.max(20,mapR(self.r)), step=Math.min(Math.max(3.2,7*180/Math.PI/q0),Math.max(3.2,64/Math.max(1,n)));
    if(n>1) tr.forEach((x,i)=>{ if(x==null) return; trail=true; const [a,b]=P(x,(+self.deg||0)+(i-(n-1)/2)*step), w=(r&&!lv&&r.windows||S.wins)[i], t=w&&fin(w.t_s)?+w.t_s:i*ANA().hop_s;
      svg+=`<circle cx="${f1(a)}" cy="${f1(b)}" r="3" fill="#1f1d1e" fill-opacity="0.34">${ptTip(L("spanS")(ns(t),ns(t+ANA().win_s)),x,w?varIn(w,pos):undefined)}</circle>`; });
  }
  /* 감도 시연: 이 녹음에 변화를 섞으면 가는 세 자리. 지금 선 안 = 청록, 밖 = 주황, 고른 것은 채움. 원래 녹음이 이미 선 밖이면
     세 자리가 별에 몰려 읽히지 않으므로 고른 것만 그린다 */
  const full=!lv&&self?(curLadder()||[]):[], lad=verdictNow()==="out"?full.filter((q,i)=>S.sel===i+1):full; let anyIn=false, anyOut=false, lp=[];
  if(lad.length){
    lp=lad.map(q=>fin(q.r)?P(q.r,q.deg):null);
    svg+=`<path d="M${f1(sx)},${f1(sy)}${lp.filter(Boolean).map(p=>"L"+f1(p[0])+","+f1(p[1])).join("")}" fill="none" stroke="#8a8789" stroke-width="1.4" stroke-dasharray="2 5"/>`;
    lad.forEach((q,i)=>{ const p=lp[i]; if(!p) return; const inn=varIn(q,pos), col=inn===true?"#00796b":inn===false?"#b24a05":"#8a8789";
      if(inn===true) anyIn=true; else if(inn===false) anyOut=true;
      svg+=`<path d="${diamond(p[0],p[1])}" fill="${full[S.sel-1]===q?col:"#fff"}" stroke="${col}" stroke-width="2.6">${ptTip(sg(q.db,0)+" dB",q.r,inn)}</path>`; PL.dot(p[0],p[1],7,2); });
  }
  /* 원의 숫자: 지금 선은 이름과 함께, 다른 두 자리와 10배 자리는 숫자만. 점 · 별 · 다른 이름표를 피해 원 둘레에서 빈 자리를 고른다 */
  const ringLab=(val,t,cls,angs,px)=>{ const c=PL.pick(angs.map((d,i)=>{ const q=mapR(val), x=CX+q*Math.cos(TH(d)), y=CY+q*Math.sin(TH(d)); return {x,y,pen:i*0.02,b:labBox(x,y,t,px,3,0,0.5,0.5)}; }));
    labs.push(`<span class="lab ring${cls}" style="${pct(c.x,c.y)}">${esc(t)}</span>`); };
  /* 5축 이름: 눈금 바깥을 첫 후보로, 겹치면 원 둘레 방향으로 비켜 놓는다 */
  for(const key of AXES){ const ct=Math.cos(TH(deg[key])), sn=Math.sin(TH(deg[key])), t=L("axMap_"+key), tw=t+(outs[key]?" "+L("outK"):""), cand=[];
    for(const [dt,dr] of [[0,0],[14,0],[-14,0],[0,8],[26,0],[-26,0],[14,8],[-14,8],[38,0],[-38,0]]){ const x=CX+(MAP_AX+dr)*ct-dt*sn, y=CY+(MAP_AX+dr)*sn+dt*ct; cand.push(fitIn({x,y,b:labBox(x,y,tw,LAB_PX.ax,14,2.5,0.5,0.5)})); }
    const c=PL.pick(cand); labs.push(`<span class="lab ax${outs[key]?" on":""}" style="${pct(c.x,c.y)}"><i style="background:var(--ax-${key})"></i>${esc(t)}${outs[key]?`<em>${esc(L("outK"))}</em>`:""}</span>`); }
  if(m!=null) ringLab(m,L("dialT")," on",[-90,90,-75,-105,60,120,-60,-120,75,105,40,140],LAB_PX.n);      /* 선의 값(1.25)은 판정 상자 한 곳에만 */
  if(self){
    svg+=`<path d="${starPath(sx,sy)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.5">${ptTip(self.label||(r&&r.rec&&!lv?r.rec.label:L("starLive")),self.r,({in:true,out:false})[verdictNow()])}</path>`;
    const lt=L("starLab")(self.label||(r&&r.rec&&!lv?r.rec.label:""),lv);
    const l0=lp.find(Boolean), left=l0?l0[0]>=sx:sx>MW-95;      /* 마름모 길과 반대쪽에 이름을 단다 */
    const S1=(lf,dy,ay)=>{ const x=lf?sx-17:sx+17; return fitIn({x,y:sy+dy,ax:lf?1:0,ay,b:labBox(x,sy+dy,lt,LAB_PX.star,9,3,lf?1:0,ay)}); };
    const S2=(dy,ay)=>fitIn({x:sx,y:sy+dy,ax:0.5,ay,b:labBox(sx,sy+dy,lt,LAB_PX.star,9,3,0.5,ay)});
    const c=PL.pick([S1(left,-12,0),S1(!left,-12,0),S1(left,-14,1),S1(!left,-14,1),S1(left,14,0),S1(!left,14,0),S2(-22,1),S2(22,0),S1(left,-30,1),S1(!left,-30,1),S1(left,30,0),S1(!left,30,0),S2(-40,1),S2(40,0)]);
    labs.push(`<span class="lab star" style="${pct(c.x,c.y)};transform:translate(${-c.ax*100}%,${-c.ay*100}%)">${esc(lt)}</span>`);
  }
  /* 마름모의 이름. 붙어 있는 것들은 이름 하나로 묶는다(+3·6·10) — 겹친 마름모 옆에 숫자가 흩어지면 어느 것이 어느 것인지 알 수 없다 */
  const groups=[]; lad.forEach((q,i)=>{ const p=lp[i]; if(!p) return; const g=groups[groups.length-1], l=g&&g.at[g.at.length-1];
    if(l&&Math.hypot(p[0]-l[0],p[1]-l[1])<14*LAB_SCL){ g.t+="·"+nf(Math.abs(q.db),0); g.at.push(p); } else groups.push({t:sg(q.db,0),at:[p]}); });
  groups.forEach(({t,at})=>{ const xs=at.map(p=>p[0]), ys=at.map(p=>p[1]), x0=Math.min(...xs), x1=Math.max(...xs), y0=Math.min(...ys), y1=Math.max(...ys), hx=(x1-x0)/2, hy=(y1-y0)/2, gx=(x0+x1)/2, gy=(y0+y1)/2;
    const C=(dx,dy,ax,ay)=>({x:gx+dx,y:gy+dy,tf:`translate(${-ax*100}%,${-ay*100}%)`,b:labBox(gx+dx,gy+dy,t,13,0.5,0,ax,ay)});
    const c=PL.pick([C(0,hy+16,0.5,0.5),C(0,-hy-16,0.5,0.5),C(hx+11,0,0,0.5),C(-hx-11,0,1,0.5),C(hx+8,hy+12,0,0),C(hx+8,-hy-12,0,1),C(-hx-8,hy+12,1,0),C(-hx-8,-hy-12,1,1),C(0,hy+30,0.5,0.5),C(0,-hy-30,0.5,0.5),C(hx+24,0,0,0.5),C(-hx-24,0,1,0.5)]);
    labs.push(`<span class="lab mono" style="${pct(c.x,c.y)};transform:${c.tf};font-size:13px;font-weight:500;color:#333132">${esc(t)}</span>`); });
  /* 견본 · 기준에서 가장 벗어난 것의 이름 */
  for(const [x,y,kind,t] of named){
    const rgt=kind==="f"?!(x>CX+150):true, dx=kind==="f"?10:8, yy=kind==="f"?y:y-9;
    const N=(nx,ny,ax,ay)=>fitIn({x:nx,y:ny,tf:`translate(${-ax*100}%,${-ay*100}%)`,b:labBox(nx,ny,t,LAB_PX.n,1,0,ax,ay)});
    const c=PL.pick([N(rgt?x+dx:x-dx,yy,rgt?0:1,0.5),N(rgt?x-dx:x+dx,yy,rgt?1:0,0.5),N(x,y+15,0.5,0.5),N(x,y-17,0.5,0.5),N(x+dx-2,y-9,0,1),N(x+dx-2,y+9,0,0),N(x-dx+2,y-9,1,1),N(x-dx+2,y+9,1,0),
                     N(rgt?x+dx+12:x-dx-12,yy,rgt?0:1,0.5),N(x,y-28,0.5,0.5),N(x,y+26,0.5,0.5),N(rgt?x-dx-12:x+dx+12,yy,rgt?1:0,0.5)]);
    labs.push(`<span class="lab${kind==="f"?" f":""}" style="${pct(c.x,c.y)};transform:${c.tf}${kind==="f"?"":";color:#333132"}">${esc(t)}</span>`);
  }
  for(const q of rings) if(q.p!==pos) ringLab(q.v,nf(q.v,q.v%0.5?2:1),"",[90,-90,105,75,-105,-75,120,60,-120,-60,140,40,-140,-40,160,20,180,0],11);
  ringLab(R_TEN,L("times")(R_TEN)," far",[-90,-18,54,126,198,-70,-110,0,36,144,180],11);
  /* 범례 */
  const leg=[legItem(base?MK.block:MK.normal,base?L("lgMapBlock")(refs.length):L("lgMapNormal")(refs.length))];
  if(anyS) leg.push(legItem(MK.fault,L("lgMapFault")));
  if(self||lv) leg.push(legItem(MK.star,L(lv?"lgMapStarLive":"lgMapStar")),legItem(MK.trail,L("lgMapTrail")));
  leg.push(legItem(MK.ring,L("lgMapLine")));
  if(lad.length){ if(anyIn) leg.push(legItem(MK.diaIn,L("lgDiaIn"))); if(anyOut) leg.push(legItem(MK.diaOut,L("lgDiaOut"))); }
  return {svg,labs:labs.join(""),leg,aria:L("ariaPolar"),dia:lp.some(Boolean)};
}
const pairOk=ids=>Array.isArray(ids)&&ids.length===2&&ids[0]!=null&&ids[1]!=null&&String(ids[0])!==String(ids[1]);
const pairUrl=ids=>`/rec/${encodeURIComponent(ids[0])}/ab.wav?ref=${encodeURIComponent(ids[1])}`;
/* 쌍 단추가 다시 만들어졌으면(고른 쌍이 바뀌어 .sel 이 옮겨 갔다) 재생 중인 소리의 단추를 새 요소로 잇는다 */
function bindPairBtn(el,url){ if(AEL_URL===url&&AEL_BTN&&!AEL_BTN.isConnected&&AEL_BTN.dataset&&AEL_BTN.dataset.v===el.dataset.v) bindPlayBtn(el,url); }
/* 쌍 듣기 도중 지도 위 표시: 두 점에 고리, 지금 소리가 나는 점은 굵은 고리와 이름표. 극좌표 지도는 두 점을 잇는 선도 긋는다.
   지도를 다시 그리면 지워지므로 paintMap 끝에서 다시 부르게 한다(NP_DIRTY). */
let MAP_POS={}, MAP_MODE=null;
function paintMapNow(k){
  const svg=$("mapSvg"), labs=$("mapLabs"); if(!svg||!labs) return;
  const old=document.getElementById("mapNow"), ol=labs.querySelector(".nowlab");
  const on=k>=0&&!!NP&&NP.kind==="pair"&&Array.isArray(NP.ids)&&S.view==="demo";
  const a=on?MAP_POS[NP.ids[0]]:null, b=on?MAP_POS[NP.ids[1]]:null;
  if(old) old.remove(); if(ol) ol.remove();
  if(!a||!b) return;
  const cur=k===0?a:b, oth=k===0?b:a;
  const g=document.createElementNS("http://www.w3.org/2000/svg","g"); g.id="mapNow";
  g.innerHTML=(MAP_MODE==="polar"?`<line x1="${f1(a[0])}" y1="${f1(a[1])}" x2="${f1(b[0])}" y2="${f1(b[1])}" stroke="#00796b" stroke-width="2" stroke-dasharray="2 4"/>`:"")+
    `<circle cx="${f1(oth[0])}" cy="${f1(oth[1])}" r="11" fill="none" stroke="#00796b" stroke-width="1.6" stroke-dasharray="3 3"/>`+
    `<circle cx="${f1(cur[0])}" cy="${f1(cur[1])}" r="12" fill="#00a884" fill-opacity="0.22" stroke="#00796b" stroke-width="3"/>`;
  svg.appendChild(g);
  const up=cur[1]>34, sp=document.createElement("span");
  sp.className="lab nowlab"; sp.style.cssText=pct(cur[0],cur[1]+(up?-22:22));
  sp.textContent="♪ "+(NP.labs&&NP.labs[k]!=null?NP.labs[k]:"");
  labs.appendChild(sp);
}
function mdsMap(st,mp){
  const XY=(x,y)=>[230+(fin(x)?+x:0)*165, 188+(fin(y)?+y:0)*128];
  const pts=mp.points||[], self=mp.self&&fin(mp.self.x)?mp.self:null, byId={};
  for(const p of pts) byId[p.id]=p; if(self) byId[self.id]=self;
  let svg="", labs=[];
  const pr=mp.pairs||{}, one=pr.near&&pr.far&&samePair(pr);
  const pair=(ids,kind)=>{ if(!pairOk(ids)||!byId[ids[0]]||!byId[ids[1]]) return null;
    const a=XY(byId[ids[0]].x,byId[ids[0]].y), b=XY(byId[ids[1]].x,byId[ids[1]].y), on=!one&&S.pair===kind;
    svg+=`<line x1="${f1(a[0])}" y1="${f1(a[1])}" x2="${f1(b[0])}" y2="${f1(b[1])}" stroke="${on?"#00796b":"#b9b6b8"}" stroke-width="${on?3.2:1.6}"${kind==="far"?' stroke-dasharray="5 6"':""}/>`;
    return [a,b]; };
  const ef=one?null:pair(pr.far,"far"), en=pair(pr.near,"near");
  const PL=mkPlacer();
  let sx=null, sy=null; if(self) [sx,sy]=XY(self.x,self.y);
  if(self&&self.id!=null) MAP_POS[self.id]=[sx,sy];
  let anyF=false, nN=0;
  for(const p of pts){ const [x,y]=XY(p.x,p.y), flt=p.role!=="normal";
    if(p.id!=null) MAP_POS[p.id]=[x,y];
    if(flt) anyF=true; else nN++;
    svg+=flt?`<circle cx="${f1(x)}" cy="${f1(y)}" r="7" fill="#c2570c"/>`:`<circle cx="${f1(x)}" cy="${f1(y)}" r="5.5" fill="#5f5c5e"/>`;
    PL.dot(x,y,flt?7:5.5,flt?2:1);
  }
  if(self){
    svg+=`<circle cx="${f1(sx)}" cy="${f1(sy)}" r="19" fill="#1f1d1e" fill-opacity="0.09"/><path d="${starPath(sx,sy)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.5"/>`;
    const left=sx>MW-150, slab=L("starLab")(self.label||"");
    labs.push(`<span class="lab star" style="${pct(left?sx-17:sx+17,sy+6)};${left?"transform:translateX(-100%)":""}">${esc(slab)}</span>`);
    PL.add({x0:sx-16,y0:sy-16,x1:sx+16,y1:sy+16},3); PL.add(labBox(left?sx-17:sx+17,sy+6,slab,LAB_PX.star,9,3,left?1:0,0),3);
  }
  for(const e of [ef,en]) if(e) PL.line(e[0],e[1]);
  /* 점의 이름: 오른쪽이 원래 자리. 별 · 다른 이름 · 선과 겹치면 왼쪽 → 위 → 아래 */
  for(const p of pts){ const [x,y]=XY(p.x,p.y), flt=p.role!=="normal", px=flt?13:LAB_PX.n, t=String(p.label);
    const at=(dx,dy,ax,ay,pen)=>({x:x+dx,y:y+dy,ax,ay,pen,b:labBox(x+dx,y+dy,t,px,0,0,ax,ay)});
    const c=PL.pick([at(12,0,0,0.5,0),at(-12,0,1,0.5,0.1),at(0,-9,0.5,1,0.2),at(0,9,0.5,0,0.2)]);
    labs.push(`<span class="lab" style="${pct(c.x,c.y)};transform:translate(${-100*c.ax}%,${-100*c.ay}%);${flt?"color:#8f3f06;font-weight:700;font-size:13px":"color:#625f62;font-weight:700"}">${esc(t)}</span>`); }
  /* 쌍 이름: 선 가운데에서 수직으로 비켜 다른 쌍의 선과 반대쪽이 원래 자리. 겹치면 반대쪽 → 선을 따라 앞 · 뒤로 옮긴다 */
  const mid=e=>[(e[0][0]+e[1][0])/2,(e[0][1]+e[1][1])/2];
  const pairLab=(e,away,t,css)=>{
    let nx=-(e[1][1]-e[0][1]), ny=e[1][0]-e[0][0]; const l=Math.hypot(nx,ny)||1; nx/=l; ny/=l;
    const q=mid(e); if(away&&nx*(away[0]-q[0])+ny*(away[1]-q[1])>0){ nx=-nx; ny=-ny; }
    const w=labW(t,LAB_PX.n)*LAB_SCL, cand=[];
    for(const [dx,dy] of [[10,16],[30,34]]) for(const f of [0.5,0.32,0.68]) for(const s of [1,-1]){
      const px=e[0][0]+(e[1][0]-e[0][0])*f, py=e[0][1]+(e[1][1]-e[0][1])*f, x=px+s*nx*(w/2+dx), y=py+s*ny*dy;
      cand.push({x,y,b:labBox(x,y,t,LAB_PX.n,1,0,0.5,0.5)}); }
    const c=PL.pick(cand);
    labs.push(`<span class="lab c" style="${pct(c.x,c.y)};${css}">${esc(t)}</span>`);
  };
  if(en&&!one) pairLab(en,ef?mid(ef):null,L("nearPair"),"font-weight:700;color:#00695c");
  if(ef) pairLab(ef,en?mid(en):null,L("farPair"),"color:#625f62");
  const leg=[];
  if(nN) leg.push(legItem(MK.normal,L("lgMapNormal")(nN)));
  if(anyF) leg.push(legItem(MK.fault,L("lgMapFault")));
  if(self) leg.push(legItem(MK.star,L("lgMapStar")));
  return {svg,labs:labs.join(""),leg,aria:L("ariaMds")};
}
function emptyMap(st){
  const r=S.result, lv=liveView();
  let svg=[42,62,84].map(q=>`<circle cx="200" cy="205" r="${q*1.25}" fill="none" stroke="#dddbdc" stroke-width="1.4" stroke-dasharray="3 6"/>`).join("");
  const labs=[`<span class="lab c" style="${pct(200,205)};color:#625f62;font-weight:700">${esc(L("emptyCenter"))}</span>`];
  if(!lv&&r&&r.rec){ svg+=`<circle cx="388" cy="84" r="19" fill="#1f1d1e" fill-opacity="0.09"/><path d="${starPath(388,84)}" fill="#1f1d1e" stroke="#fff" stroke-width="1.5"/>`;
    labs.push(`<span class="lab star" style="${pct(406,108)};transform:translateX(-100%)">${esc(L("starNoPlace")(r.rec.label))}</span>`); }
  return {svg,labs:labs.join(""),leg:[],aria:L("ariaEmpty")};
}
ACT.pair=el=>{
  S.pair=el.dataset.v;
  const mp=curMap(demoState()), ids=mp&&mp.pairs?mp.pairs[S.pair]:null;
  if(pairOk(ids)) playUrl(pairUrl(ids),el,{kind:"pair",labs:[labelOf(ids[0]),labelOf(ids[1])],ids:[ids[0],ids[1]]});
  renderMapCard(demoState());
  const nb=document.querySelector(`#pairBtns [data-v="${S.pair}"]`); if(nb) bindPlayBtn(nb,AEL_URL);
};
/* 감도 시연에서 다른 소리를 고르면 듣고 있던 것(앞서 고른 섞은 소리 · 원래 녹음 · A/B)을 멈춘다 — 파형 · 점수 · 지금 자리 선은 이제
   새로 고른 소리의 것이라, 앞의 소리가 계속 나면 귀와 화면이 다른 것을 말한다 */
function setSel(k){ if(k===S.sel) return; S.sel=k; stopResultAudio(); renderAll(); markStatic(); }
ACT.sel=el=>setSel(+el.dataset.v||0);

/* ── 판정 상자의 선(dial) 단추 · 그 아래 한 줄(기준이 얼마나 되는지 · 예시 기준 · 감도 시연 또는 견본 · 알아 둘 것) ── */
/* 세 자리 단추만 — 선의 값은 점수 옆('선 1.25')에 한 번, 뜻은 올리면 뜬다 */
function dialHtml(pos){
  const pills=[-1,0,1].map(p=>`<button class="${p===pos?"on":""}" aria-pressed="${p===pos}" data-act="dial" data-v="${p}" title="${esc(LF("dialTip")(nf(marginOf(p),2)))}">${esc(L(LVLKEY[String(p)]))}</button>`).join("");
  return `<div class="lvls" role="group" aria-label="${esc(L("dialAria"))}" title="${esc(L("dialLong")+" — "+LF("dialNote"))}">${pills}</div>`;
}
/* 서버가 dial 로 확정한다 (click). 답을 기다리는 동안 다시 누르면 그 자리도 보낸다 — 견주는 것은 확정된 자리가 아니라 마지막으로 보낸 자리다:
   보통 → 엄격 → 보통을 첫 답 전에 누르면 엄격만 가고 화면이 엄격에 남았다. 답은 보낸 순서대로 오므로 마지막 답이 마지막으로 누른 자리다 */
const DIAL_WAIT=3000;
const dialWant=()=>S.dialWant!=null&&Date.now()-S.dialAt<DIAL_WAIT?S.dialWant:S.dial.pos;
ACT.dial=el=>{ const p=+el.dataset.v; if(p===dialWant()) return; if(send({cmd:"dial",pos:p})){ S.dialWant=p; S.dialAt=Date.now(); } };
H.dial=function(m){ if(m.pos!=null) S.dial.pos=+m.pos; if(m.margins) S.dial.margins=m.margins;
  if(S.dialWant!=null&&(+m.pos===S.dialWant||Date.now()-S.dialAt>=DIAL_WAIT)) S.dialWant=null;
  S.lastToggle=0; renderAll(); };
/* 알림 칩 하나: 짧은 말(k) + 올리면 뜨는 풀이(tip) */
const nchip=(c,k,tip,ic)=>`<span class="kchip${c?" "+c:""}" title="${esc(tip)}">${ic||""}${esc(k)}</span>`;
/* 나머지와 많이 다른 기준 하나(엔진 applied.outlier {label, take_id, t_s, ratio}) — 그 하나가 선의 높이를 정해 버린다.
   한 대 기준이면 그 녹음의 어느 10초(t_s = 그 시작. 이름에 이미 시각이 들어 있어 이름은 쓰지 않는다), 여러 대 기준이면 그 모터(t_s 없음) */
function outlierTx(){
  const a=appl(), o=a&&a.outlier; if(!o) return "";
  const x=fin(o.ratio)?nf(o.ratio,1):"?";
  if(fin(o.t_s)) return L("outlierB")((appliedLists().normals||[]).length>1?labelOf(o.take_id):null,nf(o.t_s,0),x);
  return L("outlierM")(o.label||labelOf(o.take_id)||"",x);
}
/* 감도 시연 고르기: 원래 · +3 · +6 · +10 dB. 듣는 동안 · 계산하는 동안에도 같은 자리를 둔다(칸이 뛰지 않게) */
function tryHtml(){
  const r=S.result, lv=liveView(), want=!lv&&variantsExpected(r), lad=want?curLadder():null, have=!!(lad&&lad.length), dbs=(S.hello&&S.hello.inject&&S.hello.inject.db)||[3,6,10];
  if(!lv&&r&&r.rec&&(!want||(lad&&!lad.length))&&!isHeld(r)&&r.rec.role!=="test"&&r.rec.role!=null) return "";
  /* 빈 사다리는 까닭(reason)과 같이 온다: short = 겹치지 않는 10초가 둘이 안 됨(한 줄만 남긴다) · samples · state = 이 상태에는 없는 것 ·
     hold = 보류한 녹음(단추는 꺼진 채 그 말만) · error = 계산하지 못했다 · skipped = 계산 전에 다음 녹음이 시작돼 서버가 건너뛰었다(끝난 상태다 —
     그 녹음이 취소돼 이 결과로 돌아오면 서버가 다시 계산해 보내고, 그 사다리가 이것을 바꾼다). '계산하는 중' 은 아무 답도 아직 없을 때만이다 */
  const why=lad&&!lad.length?S.variants.reason:null; if(why==="samples"||why==="state") return "";
  if(why==="short") return `<div class="cg try" title="${esc(L("tryShort"))}"><b>${esc(L("tryHead"))}</b><span class="cgs">${esc(L("tryShortK"))}</span></div>`;
  const ins=have?lad.map(v=>varIn(v,S.dial.pos)):[], first=ins.indexOf(false), B=injBand(), from=have?ladderStart():null, r0=have?S.variants.r0:null;
  const head=have?(from.out?L("ladderAlready"):first>=0?L("ladderFrom")(sg(lad[first].db,0)+" dB"):ins.every(x=>x===true)?L("ladderAllIn"):L("ladderHold"))
                 :lv||!r?L("tryAfter"):isHeld(r)||why==="hold"?L("tryHeld"):why==="skipped"?L("trySkip"):lad&&!lad.length?L("tryFail"):L("tryWait");
  const chips=[`<button class="uchip pick${S.sel===0?" on":""}"${have?` data-act="sel" data-v="0" aria-pressed="${S.sel===0}"${fin(r0)?` title="${esc(L("selTip")(scoreTx(r0,!from.out)))}"`:""}`:" disabled"}>${esc(L("selOrig"))}</button>`]
    .concat((have?lad:dbs.map(d=>({db:d}))).map((v,i)=>`<button class="uchip pick${S.sel===i+1?" on":""}${ins[i]===false?" out":ins[i]===null?" hold":""}"${have?` data-act="sel" data-v="${i+1}" aria-pressed="${S.sel===i+1}" title="${esc(mixHold(v)||L("selTip")(scoreTx(v.r,ins[i])))}"`:" disabled"} aria-label="${esc(sg(v.db,0)+" dB")}">${esc(sg(v.db,0))}</button>`));
  /* 풀이(무엇을 키우는가 · 섞은 변화는 실제 불량 소리와 다르다)는 이름에 올리면 뜬다 */
  const tip=(from&&from.only?L("tryOnlyNote")(scoreTx(r0,!from.out)):L("tryNote")(fmtBand(B[0],B[1])))+"\n"+L("fixedInject");
  return `<div class="cg try"><b title="${esc(tip)}">${esc(L("tryHead"))}</b><div class="uchips"><span class="seg2" role="group" aria-label="${esc(L("tryHead"))}">${chips.join("")}</span><small>dB</small></div>`+
    `<span class="cgs" title="${esc(head+"\n"+tip)}">${esc(head)}</span></div>`;
}
/* 선을 가장 엄격하게 두어도 안에 남는 견본인가 — 세 자리 모두에서 안(엔진이 반올림 전 값으로 정한 것) */
const alwaysInside=x=>[-1,0,1].every(p=>varIn(x,p)===true);
function samplesHtml(){
  const sp=S.setup||{}, l=appliedLists().samples, isOut=x=>varIn(x,S.dial.pos)===false;
  let h=`<div class="cg smp"><b title="${esc(L("fixedSamples"))}">${esc(L("cgFaults")(l.length))}</b><span class="cgs" title="${esc(L("fixedSamples"))}">${esc(L("outCount")(l.filter(isOut).length))}</span><div class="uchips">`+
    l.map(x=>`<span class="uchip${isOut(x)?" out":""}" title="${fin(x.r)?esc(L("scoreTip")(scoreTx(x.r,!isOut(x)))):""}">${esc(x.label)}</span>`).join("")+`</div>`;
  /* 제안은 'ok'(자리 있음)와 'none'(기준을 모두 안에 두며 견본을 가르는 자리 없음)에만. 가르지 못한 자리를 '가장 많이 가른다' 고 하지 않는다 */
  const pr=sp.proposal||{}, ch=[];
  if(pr.reason==="ok"&&pr.pos!=null) ch.push(nchip("",L("propOkK")(L(LVLKEY[String(pr.pos)])),L("propOk")(L(LVLKEY[String(pr.pos)]),l.length)));
  else if(pr.reason==="none"||pr.reason==="no_split") ch.push(nchip("warn",L("propNoneK"),L("propNone")(l.length),ICON.warn));
  const always=l.filter(alwaysInside).map(x=>x.label);
  if(always.length) ch.push(nchip("warn",L("alwaysInK")(always.length),L("alwaysIn")(joinAnd(always)),ICON.warn));
  return h+ch.join("")+`</div>`;
}
function renderBottom(st){
  const el=$("mapBottom"), a=appl()||{}, n=nMotor(), nb=nBlock(), nf1=nSample();
  if(isRefState(st)){
    /* 기준이 얼마나 되는지 — 한 가지 사실만: '정상 6대' / '한 대 60초'. 10초 단위 수와 알아 둘 것은 올리면 뜬다 */
    const base=st==="base", many=appliedLists().normals.length>1, ot=outlierTx();
    const tip=L("refCount")(n,nWinRef(),nb)+(base?"\n"+L(many?"noteOneMany":"noteOne"):"");
    let h=`<div class="fact" title="${esc(tip)}"><span>${esc(L("refK"))}</span><b>${esc(base?L("refOne")(nf(nb*ANA().win_s,0)):L("refMany")(n))}</b>`+
      (a.floored?nchip("",L("floored"),L("flooredTip")):"")+(ot?nchip("warn",L("outlierK"),ot,ICON.warn):"")+
      (S.dial.example!==false?nchip("ex",L("exChipDial"),L("exTitle")):"")+`</div>`;      /* '예시 기준' 은 화면에 이 한 곳 */
    h+=nf1?samplesHtml():tryHtml();
    setCls(el,"bottom"); setHtml(el,h); fitBottom(); return;
  }
  /* 기준이 없는 상태: 셋업에서 무엇을 녹음하면 무엇이 열리는지 — 키워드 줄 넷까지. 풀이는 줄에 올리면 뜬다 */
  const row=(k,to,on,tip)=>`<div class="steprow${on?" on":""}"${tip?` title="${esc(tip)}"`:""}><span class="num">${on?ICON.check:""}${esc(k)}</span>${to?`<span class="to">→ ${esc(to)}</span>`:""}</div>`, T=TK(), s=nf(T.ref_s,0), m5=5;
  const one=row(L("stOne")(s),L("stOneTx")), many=row(L("stMany")(m5),L("stManyTx")), flt=row(L("stFault"),L("stFaultTx"));
  let h;
  if(st==="s0") h=`<span class="grp"><b>${esc(L("setup"))}</b></span>`+one+many+flt+row(L("stNoise")(nf(T.noise_s,0)),"",!!a.noise,L("stNoiseTx"));
  else{
    h=`<span class="grp" title="${esc(L("dialLock"))}"><b>${esc(L("dialT"))}</b><span class="kchip lock">${ICON.lock}${esc(L("lockK"))}</span></span>`;
    if(st==="diff") h+=n===1?row(L("stOneHave")(nb),"",true,L("stOneHaveTx")(Math.max(0,6-nb)))+one+many
                            :row(L("stFewHave")(n),L("stFewTx"),true)+row(L("stMany")(m5),L("stManyTx"),false,L("stManyMore")(Math.max(0,m5-n)));
    else h+=row(L("cgFaults")(nf1),"",true,L("savedAsSamples")(nf1))+one+many;
  }
  setCls(el,"bottom col"); setHtml(el,h);
}
/* 판정 상자 아래 한 줄이 넘치면 덜 중요한 것부터 뺀다(b1 · b2 — index.html). 그래도 넘치면 칩 · 글이 '…' 로 준다. 칸 폭이 바뀌면 다시 잰다 */
let BOT_RO=null, BOT_W=0;
function fitBottom(){
  const el=$("mapBottom"); if(!el) return;
  el.classList.remove("b1","b2"); BOT_W=el.clientWidth;
  if(el.classList.contains("col")) return;
  const over=()=>el.scrollWidth>el.clientWidth||[...el.querySelectorAll(".kchip,.cgs")].some(e=>e.scrollWidth>e.clientWidth);
  for(const k of ["b1","b2"]){ if(!over()) break; el.classList.add(k); }
  if(!BOT_RO&&typeof ResizeObserver!=="undefined"){
    BOT_RO=new ResizeObserver(()=>{ if(Math.abs(el.clientWidth-BOT_W)>=1) requestAnimationFrame(fitBottom); }); BOT_RO.observe(el); }
}

"use strict";
/* setup — 셋업 화면(같은 문서의 두 번째 화면). 방 소음 · 정상 모터 · 불량 모터를 한 대씩 녹음하고
   '데모 화면에 적용' 으로 데모 화면의 기준을 바꾼다. 무엇이 켜지는지(unlocked)는 서버가 정한다.
   메모는 현장에서 들은 말 그대로 — 서버로만 보내고 저장소 파일에는 남지 않는다.
   녹음은 마이크로만 한다: 입력이 파일(예시 · 외부 녹음)이면 녹음 단추 대신 '골라서 추가'(어느 파일을 넣을지 고른다)가 카드의
   주된 동작이다 — 예전에는 '한 대 더' 가 데모용으로 골라 둔 예시 파일을 말없이 다시 녹음했다.
   기다림은 늘 보인다: 적용 · 예시 시나리오 · 파일 넣기(서버 busy)와 녹음 중에는 그 일을 적고, 그동안 못 누르는 단추는 누르면 까닭을 알린다. */
const SU={edit:null, pending:false};

function acceptSetup(m,force){
  if(!m) return false;
  if(!force&&m.setup_rev!=null&&S.setupRev!=null&&m.setup_rev<S.setupRev&&(m.applied_rev==null||m.applied_rev<=S.appliedRev)) return false;
  S.setup=m;
  /* 셋업 작업 중 표시: busy 가 실려 오면 그대로, 끝났으면(busy 없음) 방금 누른 요청의 표시(S.wait)도 내린다 */
  if(m.busy!==undefined){ S.busy=m.busy||null; if(!m.busy) S.wait=null; }
  if(m.setup_rev!=null) S.setupRev=m.setup_rev;
  if(m.applied_rev!=null) S.appliedRev=m.applied_rev;
  if(SU.edit&&!(m.normals||[]).concat(m.faults||[]).some(x=>x.id===SU.edit)) SU.edit=null;
  return true;
}
H.setup=function(m){ if(!acceptSetup(m,false)) return; dropStaleResult(); renderAll(); markStatic(); };

const noiseS=()=>(S.hello&&S.hello.rec&&S.hello.rec.noise_s)||10;
function capFor(role){ return S.purpose===role&&isLivePhase()&&!S.paused?S.phase:null; }
function busyText(role){
  const ph=capFor(role); if(!ph) return null;
  const cap=capInfo();
  if(ph==="armed") return role==="noise"?L("busyNoise"):L("busyArmed");
  if(ph==="capturing") return L("busyCap")(nf(cap&&fin(cap.t_s)?cap.t_s:0,1),nf(cap&&fin(cap.dur_s)?cap.dur_s:(role==="noise"?noiseS():recDur()),0));
  return L("busyAna");
}
const micOn=()=>!!(S.device&&S.device.kind==="mic");
/* 지금 셋업 동작을 걸 수 없는 까닭(없으면 null): 셋업 작업이 돌고 있다 · 다른 녹음이 끝나지 않았다 */
function setupWhy(){
  const bk=busyKind(); if(bk) return L("whyBusy")(busyTx(bk));
  return setupRecOn()?L("whyRec"):null;
}
const whyAttr=why=>why?` aria-disabled="true" data-why="${esc(why)}"`:"";
/* 녹음 단추 — 입력이 마이크일 때만. 이 카드가 녹음 중이면 그 진행을, 아니면 단추를 낸다(지금 안 되면 누를 때 까닭을 알린다) */
function recBtn(role,label,primary,wide){
  const bt=busyText(role);
  if(bt) return `<span class="addbtn busy">${ICON.rec}<span id="busyTx">${esc(bt)}</span></span><button class="linkbtn" data-act="cancel">${esc(L("cancel"))}</button>`;
  if(!micOn()) return "";
  return `<button class="addbtn${primary?" primary":""}"${wide?' style="width:100%;justify-content:center"':""} data-act="rec" data-role="${role}"${whyAttr(setupWhy())}>${wide?"":ICON.plus}${esc(label)}</button>`;
}
/* 이 카드의 녹음이 어느 입력으로 되는지 한 줄(E1). 자세한 안내는 마우스를 올리면. */
function srcLine(){
  const d=S.device||{}, mics=(S.inputs||[]).some(x=>x&&x.index>=0);
  let ico, tx, tip;
  if(d.kind==="mic"){ ico=ICON.mic; tx=L("srcMic")(d.label||d.name||L("mic")); tip=L("srcMicTip"); }
  else if(d.kind==="file"){ ico=ICON.file; tx=L("srcFile")(srcLabel(devSrc(d)||S.curSrc)||d.label||L("fileSrc")); tip=mics?L("srcPickMic"):L("srcNoMic"); }
  else{ ico=ICON.info; tx=L("srcNone"); tip=mics?L("srcPickMic"):L("srcNoMic"); }
  return `<div class="srcline" title="${esc(tip)}">${ico}<span>${esc(tx)}</span></div>`;
}
/* stream 10Hz 마다 — 녹음 중인 카드의 진행 글자만 바꾼다 */
function paintSetupBusy(){
  const el=document.getElementById("busyTx"); if(!el) return;
  for(const role of ["noise","normal","fault"]){ const t=busyText(role); if(t){ el.textContent=t; return; } }
}
/* 파일을 골라 셋업에 넣는 칸(예시 · 외부 녹음 · --file 로 준 파일). 입력이 마이크가 아니면 이것이 카드의 주된 동작이다(primary).
   흘려서 녹음하지 않고 그 파일을 바로 넣는다(서버 import). */
function importSel(role){
  const ex=(S.sources.examples||[]).filter(x=>x&&x.role===role), lib=role==="noise"?[]:(S.sources.library||[]);
  const ds=fileDev()?devSrc(S.device):null, cli=role!=="noise"&&ds&&ds.kind==="file"?ds:null;      /* --file 로 준 파일이 지금 입력 */
  if(!ex.length&&!lib.length&&!cli) return "";
  const primary=!micOn()&&!busyText(role), why=setupWhy(), imp=busyKind()==="import";
  const ph=imp?busyTx("import"):L(primary?"impPick":"impPh")(lib.length>0||!!cli);
  let h=`<select class="imp${primary?" primary":""}" data-role="${role}" aria-label="${esc(ph)}" title="${esc(why||L("impTip"))}"${whyAttr(why)}><option value="">${esc(ph)}</option>`;
  if(cli) h+=`<option value="file:${esc(cli.id!=null?cli.id:"0")}">${esc(L("impCli")(S.device.label||L("fileSrc")))}</option>`;
  /* 예시 이름은 입력 메뉴와 같게 파일 id + 설명(exTitle) — examples.json 의 F 번호는 셋업 칩의 F 번호와 다를 수 있다 */
  if(ex.length) h+=`<optgroup label="${esc(L("mEx"))}">`+ex.map(x=>`<option value="example:${esc(x.id)}">${esc(exTitle(x))}</option>`).join("")+`</optgroup>`;
  if(lib.length) h+=`<optgroup label="${esc(L("mLib"))}">`+lib.map(x=>`<option value="library:${esc(x.id)}">${esc(x.label||x.name||x.id)}</option>`).join("")+`</optgroup>`;
  return h+`</select>`;
}
function card(num,title,badge,lead,inner,cls){
  return `<section class="scard ${cls||""}" aria-label="${esc(title)}"><div class="top"><h2><span class="n">${num}</span>${esc(title)}</h2>${badge}</div>`+
         `<p class="lead">${esc(lead)}</p>${inner}</section>`;
}
const badgeH=(tx,tone)=>`<span class="badge ${tone}">${esc(tx)}</span>`;

/* 1 방 소음 — 그림은 340×116(소음 곡선 칸 96 + 아래 눈금 글자). 한 화면 배치에서 셋업 화면이 낮아지게 예전(140)보다 납작하다.
   글자 크기(viewBox 단위)는 그대로라 화면에서 작아지지 않는다. */
const NZ_W=340, NZ_H=96, NZ_VB=116;
function noiseAxis(){ return `<text x="0" y="${NZ_VB-4}" font-size="12" fill="#625f62">${esc(L("lowF"))}</text><text x="${NZ_W}" y="${NZ_VB-4}" font-size="12" fill="#625f62" text-anchor="end">${esc(L("highF"))}</text>`; }
function noiseSvg(n){
  const p=(n.profile||[]).map(Number).filter(fin);
  const ax=noiseAxis();
  if(p.length<2) return `<svg viewBox="0 0 ${NZ_W} ${NZ_VB}" role="img" aria-label="${esc(L("noiseAria"))}" style="width:100%;height:auto"><rect x="0.5" y="0.5" width="${NZ_W-1}" height="${NZ_H-1}" rx="8" fill="#f7f6f7" stroke="#d6d4d5"/>`+
    `<text x="${NZ_W/2}" y="${NZ_H/2+4}" font-size="13" fill="#625f62" text-anchor="middle">${esc(L("noiseLevel")(nf(n.level_db,0)))}</text>${ax}</svg>`;
  const W=NZ_W, H=NZ_H, mn=Math.min(...p), mx=Math.max(...p), lo=mn-3, hi=mx+3;
  const X=i=>i/(p.length-1)*W, Y=v=>H-4-(v-lo)/(hi-lo)*(H-22);
  const srt=[...p].sort((a,b)=>a-b), med=srt[srt.length>>1];
  let wEnd=-1; for(let i=0;i<p.length/2;i++) if(p[i]>=med+6) wEnd=i;
  let bStart=p.length; for(let i=p.length-1;i>=p.length/2;i--){ if(p[i]<=med-3) bStart=i; else break; }
  let h=`<svg viewBox="0 0 ${NZ_W} ${NZ_VB}" role="img" aria-label="${esc(L("noiseAria"))}" style="width:100%;height:auto">`;
  if(wEnd>=0) h+=`<rect x="0" y="0" width="${X(wEnd+0.5).toFixed(1)}" height="${H}" fill="#f6f1ea"/>`;
  if(bStart<p.length) h+=`<rect x="${X(bStart-0.5).toFixed(1)}" y="0" width="${(W-X(bStart-0.5)).toFixed(1)}" height="${H}" fill="#eef3f9"/>`;
  const line=p.map((v,i)=>(i?"L":"M")+X(i).toFixed(1)+","+Y(v).toFixed(1)).join("");
  h+=`<path d="${line}L${W},${H}L0,${H}Z" fill="#dcd9db"/><path d="${line}" fill="none" stroke="#333132" stroke-width="1.6"/>`;
  const flo=50, fhi=12000, lx=f=>Math.log(Math.max(flo,Math.min(fhi,f))/flo)/Math.log(fhi/flo)*W;
  for(const pk of (n.peaks||[]).filter(x=>x&&fin(x.hz)).slice(0,3)){
    const x=lx(+pk.hz), y=fin(pk.db)?Math.max(12,Y(+pk.db)-6):14;
    const anc=x<28?"start":x>W-28?"end":"middle", tx=x<28?Math.max(2,x-4):x>W-28?Math.min(W-2,x+4):x;
    h+=`<text x="${tx.toFixed(1)}" y="${y.toFixed(1)}" font-size="11" font-weight="700" fill="#333132" text-anchor="${anc}">${esc(fmtHz(+pk.hz))}</text>`;
  }
  if(wEnd>=0) h+=`<text x="8" y="${H-8}" font-size="11" fill="#7a5a2a">${esc(L("zoneLess"))}</text>`;
  if(bStart<p.length) h+=`<text x="332" y="16" font-size="11" fill="#2a527a" text-anchor="end">${esc(L("zoneGood"))}</text>`;
  return h+ax+`</svg>`;
}
function noiseLines(n){
  const out=[], p=(n.profile||[]).map(Number).filter(fin);
  if(n.ok===false) out.push(`<span style="color:#7a4f00;font-weight:700">${esc(L("nNotOk"))}</span>`);
  const pk=(n.peaks||[]).filter(x=>x&&fin(x.hz));
  const low=pk.filter(x=>x.hz<300).sort((a,b)=>(b.db||0)-(a.db||0))[0];
  if(low) out.push(`<span style="color:#7a5a2a;font-weight:700">${esc(L("nLow")(fmtHz(low.hz)))}</span>`);
  const oth=pk.filter(x=>x.hz>=300).slice(0,2);
  if(oth.length) out.push(`<span>${esc(L("nPeaks")(oth.map(x=>fmtHz(x.hz)).join(" · ")))}</span>`);
  if(p.length>=8){ const srt=[...p].sort((a,b)=>a-b), med=srt[srt.length>>1], q=p.slice(Math.floor(p.length*0.75));
    if(q.reduce((a,b)=>a+b,0)/q.length<=med-6) out.push(`<span style="color:#2a527a;font-weight:700">${esc(L("nHighQuiet"))}</span>`); }
  /* 지금 결과가 이 카드의 소음으로 잰 값이면 그 값, 입력을 바꿔 결과가 내려갔으면 같은 소음으로 잰 마지막 값(result.js H.result 가 기억).
     결과가 다른 소음(초안에 새로 녹음하기 전의 적용본)으로 쟀으면 쓰지 않는다 — 소음 B 카드에 A 로 잰 차이가 떴다(r86 F20 · K1).
     체크에 실패한 소음은 기준이 아니다(K6) — 차이를 쓰지 않는다. */
  const nid=n.id!=null?String(n.id):null, lv=S.result&&S.result.level;
  let ov=null;
  if(nid!=null&&n.ok!==false){
    if(lv&&fin(lv.over_noise_db)&&overNoiseId(lv)===nid) ov=+lv.over_noise_db;
    else if(S.lastOver&&S.lastOver.noise===nid&&fin(S.lastOver.v)) ov=+S.lastOver.v;
  }
  if(fin(ov)) out.push(`<span>${esc(L("nOver")(nf(ov,0),ov>=10?"ok":ov>=6?"tight":"low"))}</span>`);
  if(!out.length&&fin(n.level_db)) out.push(`<span>${esc(L("noiseLevel")(nf(n.level_db,0)))}</span>`);
  return `<div class="nlines">${out.join("")}</div>`;      /* 크기 · 간격은 index.html .nlines (한 화면 배치에서 좁힌다) */
}
function noiseCard(sp){
  const n=sp.noise||{}, done=!!n.done;
  let inner;
  if(!done) inner=`<svg viewBox="0 0 ${NZ_W} ${NZ_VB}" role="img" aria-label="${esc(L("noiseAriaNone"))}" style="width:100%;height:auto"><rect x="0.5" y="0.5" width="${NZ_W-1}" height="${NZ_H-1}" rx="8" fill="#f7f6f7" stroke="#d6d4d5" stroke-dasharray="5 5"/>`+
    `<text x="${NZ_W/2}" y="${NZ_H/2+4}" font-size="13" fill="#625f62" text-anchor="middle">${esc(L("notMeasured"))}</text>${noiseAxis()}</svg>`+
    `<span style="font-size:14px">${esc(L("noiseWhy"))}</span><div class="wrap6" style="margin-top:auto">${recBtn("noise",L("recNoise")(nf(noiseS(),0)),true)}${importSel("noise")}</div>${srcLine()}`;
  else inner=noiseSvg(n)+noiseLines(n)+`<div class="wrap6" style="margin-top:auto">${recBtn("noise",L("reNoise")(nf(noiseS(),0)),false,!capFor("noise"))}${micOn()?"":importSel("noise")}</div>${srcLine()}`;
  return card(1,L("cNoise"),done?badgeH(L("bDone"),"done"):badgeH(L("bNotYet"),"amber"),L("leadNoise")(nf(noiseS(),0)),inner,"");
}

/* 2 정상 모터 */
/* 적용본에서 엔진이 낸 이 정상의 줄(used · check · dup_of). 엔진은 마지막 정렬 뒤 공통 구간이 모자란 정상을 빼고
   (check.flags 'segments', r86 K4), 같은 모터의 둘째 녹음부터는 기준에 한 번만 넣는다(used=false · dup_of, K3 — 체크 실패가 아니다). */
function appliedNormalRow(id){
  const a=S.setup&&S.setup.applied, l=a&&Array.isArray(a.normals)?a.normals:null;
  if(l) for(const x of l) if(x&&x.id===id) return x;
  return null;
}
/* 칩에 보일 체크 — 녹음 체크는 통과했어도 적용 때 엔진이 뺐으면(segments) 그 체크 */
function normalCheck(x){
  if(x.check&&x.check.ok===false) return x.check;
  const ar=appliedNormalRow(x.id);
  return ar&&ar.used===false&&ar.check&&ar.check.ok===false?ar.check:(x.check||null);
}
/* 같은 모터의 복사본이면 대표 녹음의 id(모르면 true), 아니면 null. dup_of 가 없는 서버여도 '쓰지 않았는데 체크는 통과' 면 복사본이다. */
function dupOf(x){
  if(x.dup_of) return x.dup_of;
  const ar=appliedNormalRow(x.id);
  if(!ar||ar.used!==false) return null;
  if(ar.dup_of) return ar.dup_of;
  return ar.check&&ar.check.ok===false?null:true;
}
function chipBtn(x,role,mark){
  const chk=role==="fault"?x.check:normalCheck(x), bad=!!(chk&&chk.ok===false);
  const dup=role==="fault"||bad?null:dupOf(x);
  const dot=`<span class="dn" style="background:${role==="fault"?"#c2570c":"#2f5d8a"}"></span>`;
  const tail=role==="fault"?(x.memo?`<span class="memo">${esc(x.memo)}</span>`:""):(bad?`<span class="memo">${esc(L("chkFail"))}</span>`:"");
  const tip=bad?checkTx(chk):dup?L("dupTip")(dup===true?"":labelOf(dup))+" · "+L("chipTip"):L("chipTip");
  return `<button class="ubtn${mark?" mark":""}${bad?" bad":""}${SU.edit===x.id?" sel":""}" data-act="chip" data-id="${esc(x.id)}" title="${esc(tip)}">${dot}${esc(x.label)}${tail}</button>`;
}
function editorHtml(x,role){
  const id=esc(x.id);
  if(role==="fault") return `<div class="editor"><b>${esc(x.label)}</b>`+
    `<input type="text" maxlength="40" placeholder="${esc(L("memoPh"))}" value="${esc(x.memo||"")}" data-meta="memo" data-id="${id}">`+
    `<button data-act="memoSave" data-id="${id}">${esc(L("save"))}</button><button data-act="playRec" data-id="${id}">${esc(L("listen"))}</button>`+
    `<button class="del" data-act="delRec" data-id="${id}">${esc(L("delete"))}</button></div>`;
  const chk=normalCheck(x), dup=chk&&chk.ok===false?null:dupOf(x);
  return `<div class="editor"><b>${esc(x.label)}</b><span>${esc(dup?L("dupTip")(dup===true?"":labelOf(dup)):checkTx(chk))}</span><button data-act="playRec" data-id="${id}">${esc(L("listen"))}</button>`+
    `<button class="del" data-act="delRec" data-id="${id}">${esc(L("delete"))}</button></div>`;
}
function spreadStrip(list){
  const pts=list.filter(x=>fin(x.s)); if(pts.length<2) return "";
  const w=360, x0=16, x1=344, mn=Math.min(...pts.map(x=>+x.s)), mx=Math.max(...pts.map(x=>+x.s)), span=Math.max(0.2,mx-mn);
  const far=pts.reduce((a,b)=>+b.s>+a.s?b:a);
  /* 점수가 거의 같은 녹음은 점 하나로 묶고(이름은 ' · ' 로), 이름이 붙으면 아래 줄로 비킨다 */
  const groups=[];
  for(const x of [...pts].sort((a,b)=>+a.s-+b.s)){ const px=x0+(+x.s-mn)/span*(x1-x0), g=groups[groups.length-1];
    if(g&&px-g.px<6){ g.items.push(x); } else groups.push({px,items:[x]}); }
  let dots="", lastX=[-99,-99], rowOf=0;
  for(const g of groups){ const on=g.items.indexOf(far)>=0, name=g.items.map(x=>x.label).join(" · ");
    const half=name.length*3.4+4; rowOf=g.px-half<lastX[0]?(g.px-half<lastX[1]?0:1):0; lastX[rowOf]=g.px+half;
    dots+=`<circle cx="${g.px.toFixed(1)}" cy="14" r="5.5" fill="${on?"#00796b":"#2f5d8a"}"/>`+
          `<text x="${Math.max(half+2,Math.min(w-half-2,g.px)).toFixed(1)}" y="${36+rowOf*13}" font-size="11" font-weight="${on?700:400}" fill="${on?"#00695c":"#625f62"}" text-anchor="middle">${esc(name)}</text>`; }
  return `<svg viewBox="0 0 ${w} 68" role="img" aria-label="${esc(L("spreadAria"))}" style="width:100%;height:auto"><line x1="${x0}" y1="14" x2="${x1}" y2="14" stroke="#d6d4d5" stroke-width="2"/>${dots}`+
    `<text x="${x0-10}" y="65" font-size="11" fill="#625f62">${esc(L("spreadL"))}</text><text x="${x1+10}" y="65" font-size="11" fill="#625f62" text-anchor="end">${esc(L("spreadR"))}</text></svg>`;
}
/* 셋업 카드의 대수 = 모터 수 — 같은 파일에서 온 녹음은 한 대(서버 draft_n_motor · draft_n_fault, 엔진 n_motor 와 같은 약속).
   그 값이 없는 옛 서버면 녹음 수. nRec = 녹음 체크를 통과한 정상 녹음 수(칩 개수). */
function draftMotors(sp){
  const nRec=(sp.normals||[]).filter(x=>!(x.check&&x.check.ok===false)).length;
  return {nN:fin(sp.draft_n_motor)?+sp.draft_n_motor:nRec, nRec,
          nF:fin(sp.draft_n_fault)?+sp.draft_n_fault:(sp.faults||[]).length};
}
function normalCard(sp){
  const list=sp.normals||[], n=list.length, dm=draftMotors(sp);
  const thr=`<div class="thr"><span><span class="mono">${esc(L("n1"))}</span><span>${esc(L("unl1"))}</span></span><span><span class="mono">${esc(L("n5"))}</span><span>${esc(L("thr5"))}</span></span></div>`;
  if(!n){
    const inner=`<div class="empty amber"><b>${esc(L("noNormalT"))}</b><span>${esc(L("noNormalTx"))}</span>`+
      `<div class="wrap6">${recBtn("normal",L("recNormal"),true)}${micOn()?`<span class="note">${esc(L("normalHint"))}</span>`:""}${importSel("normal")}</div>${srcLine()}</div>${thr}`;
    return card(2,L("cNormal"),badgeH(L("b0"),"amber"),L("leadNormal"),inner,"dashed");
  }
  const isBad=x=>{ const c=normalCheck(x); return !!(c&&c.ok===false); };
  const okList=list.filter(x=>!isBad(x)), bad=list.filter(isBad);
  const refList=okList.filter(x=>!dupOf(x));          /* 기준 계산에 들어간 모터 — 같은 모터의 복사본은 점 · 대수에 한 번만(K3) */
  const open=dm.nN>=5;                                 /* 판정이 열리는 것은 모터 5대부터 */
  let far=null; if(open) for(const x of refList) if(fin(x.s)&&(!far||+x.s>+far.s)) far=x;
  let inner=`<div class="wrap6">${list.map(x=>chipBtn(x,"normal",far&&x.id===far.id)).join("")}${recBtn("normal",L("recMore"),false)}${importSel("normal")}</div>${srcLine()}`;
  const ed=list.find(x=>x.id===SU.edit); if(ed) inner+=editorHtml(ed,"normal");
  inner+=spreadStrip(refList);
  /* 녹음 n개 · 모터 m대 — 적용본이 복사본을 알려 줬으면 그것으로, 아니면 서버가 센 초안의 모터 수로 */
  if(refList.length<okList.length) inner+=`<span class="note">${esc(L("dupMotor")(okList.length,refList.length))}</span>`;
  else if(dm.nN<okList.length) inner+=`<span class="note">${esc(L("dupMotor")(okList.length,dm.nN))}</span>`;
  if(open){
    const strict=ringOf(1), withS=refList.filter(x=>fin(x.s));
    let tx;
    if(!withS.length) tx=L("nrNeedApply");
    else if(far&&strict!=null&&+far.s>strict) tx=L("nrSpreadFar")(withS.filter(x=>+x.s<=strict).length,far.label);
    else tx=L("nrSpreadTight")(withS.length);
    inner+=`<div class="rbox blue"><b>${esc(L("nrHead"))}</b><span>${esc(tx)}</span></div>`;
  }
  const foot=bad.length?L("chkSome")(bad.length,bad.map(x=>x.label).join(" · ")):(open?L("chkAll5")(okList.length):L("chkAllFew")(okList.length,Math.max(0,5-dm.nN)));
  inner+=`<span class="note" style="margin-top:auto">${esc(foot)}</span>`;
  return card(2,L("cNormal"),badgeH(open?L("bNormals")(dm.nN):L("bNormalsFew")(dm.nN),"blue"),L("leadNormal"),inner,"blue");
}

/* 3 불량 모터 */
function faultCard(sp){
  const list=sp.faults||[], m=list.length, nN=draftMotors(sp).nN;
  if(!m){
    const inner=`<div class="empty"><b>${esc(nN>=5?L("noFaultT2"):L("noFaultT"))}</b><span>${esc(nN>=5?L("fEmptyS1n"):L("fEmpty"))}</span>`+
      `<div class="wrap6">${recBtn("fault",L("recFault"),false)}${micOn()?`<span class="note">${esc(L("faultHint"))}</span>`:""}${importSel("fault")}</div>${srcLine()}</div>`;
    return card(3,L("cFault"),badgeH(L("bNone"),"gray"),L("leadFault"),inner,"");
  }
  let inner=`<div class="wrap6">${list.map(x=>chipBtn(x,"fault",false)).join("")}${recBtn("fault",L("recMore"),false)}${importSel("fault")}</div>${srcLine()}`;
  const ed=list.find(x=>x.id===SU.edit); if(ed) inner+=editorHtml(ed,"fault");
  if(nN>=5){
    const pos=S.dial.pos, ring=ringOf(pos), withS=list.filter(x=>fin(x.s));
    let tx;
    if(!withS.length||ring==null) tx=L("frS2pending")(nN);
    else{ const strict=Math.min(+(S.dial.rings["-1"]||9),+(S.dial.rings["0"]||9),+(S.dial.rings["1"]||9));
      const always=withS.filter(x=>+x.s<=strict).map(x=>x.label);
      tx=L("frS2")(nN,L(LVLKEY[String(pos)]),m,withS.filter(x=>+x.s>ring).length,always.join(" · ")); }
    inner+=`<div class="rbox orange"><b>${esc(L("frHeadS2"))}</b><span>${esc(tx)}</span></div>`;
  }else if(nN===0){
    const mp=S.result&&S.result.state==="s1f"&&S.result.map, pr=mp&&mp.pairs;
    let tx=L("frF")(m);
    if(pr&&pr.near&&pr.far&&pr.near.length===2&&pr.far.length===2){
      const a=labelOf(pr.near[0]), b=labelOf(pr.near[1]);
      tx=L("sentPairs")(a,b,labelOf(pr.far[0]),labelOf(pr.far[1]))+" "+L("frFnote");
    }
    inner+=`<div class="rbox orange"><b>${esc(L("frHeadF"))}</b><span>${esc(tx)}</span></div>`;
  }
  const bad=list.filter(x=>x.check&&x.check.ok===false);
  inner+=`<span class="note" style="margin-top:auto">${esc(bad.length?L("fChkSome")(bad.length):L("fChk")(m))}</span>`;
  return card(3,L("cFault"),badgeH(L("bFaults")(m),"orange"),L("leadFault"),inner,"orange");
}

/* 데모 화면에 적용되는 것 */
function tile(on,title,cond,why){
  return `<div class="tile${on?" on":""}"><span class="s">${on?ICON.check:ICON.lock}${esc(on?L("t_on"):L("t_off"))}</span><b>${esc(title)}</b>`+
         `<span class="c">${esc(cond)}</span><span class="w">${esc(why)}</span></div>`;
}
function orderStrip(sp){
  const ord=Array.isArray(sp.order)?sp.order:[], nN=(sp.normals||[]).length, nF=(sp.faults||[]).length;
  if(!ord.length||!nN||!nF) return "";
  /* 서버의 order 는 역할 이름(normal · fault)이다. 옛 서버가 주던 'stored' 도 불량으로 그린다(따로 가르지 않는다) */
  const roles=ord.map(o=>{ const role=typeof o==="string"?o:(o&&o.role); return {role:role==="stored"?"fault":role}; })
    .filter(o=>o.role==="normal"||o.role==="fault");
  const sq=roles.map(o=>o.role==="normal"?'<i style="background:#2f5d8a"></i>':'<i style="background:#c2570c"></i>').join("");
  const fi=roles.map(o=>o.role!=="normal");
  const firstF=fi.indexOf(true), lastF=fi.lastIndexOf(true);
  const alt=roles.some((o,i)=>o.role==="normal"&&i<lastF)&&roles.some((o,i)=>o.role==="normal"&&i>firstF);
  const leg=`<span style="display:inline-flex;align-items:center;gap:10px;font-size:12px;color:#625f62">`+
    `<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:10px;height:10px;border-radius:2px;background:#2f5d8a;display:inline-block"></i>${esc(L("legN"))}</span>`+
    `<span style="display:inline-flex;align-items:center;gap:5px"><i style="width:10px;height:10px;border-radius:2px;background:#c2570c;display:inline-block"></i>${esc(L("legF"))}</span></span>`;
  return `<div class="order"><b>${esc(L("orderT"))}</b><span class="sq">${sq}</span>${leg}`+
    (alt?`<span class="ok">${ICON.check}${esc(L("orderAlt"))}</span>`:`<span class="bad">${ICON.warn}${esc(L("orderBlock"))}</span>`)+
    `<span class="note">${esc(L("orderNote"))}</span></div>`;
}
function applyCard(sp){
  const U=sp.unlocked||{}, dm=draftMotors(sp), nN=dm.nN, nF=dm.nF;
  const tiles=[
    tile(U.axes!==false,L("t_axes"),L("t_axesC"),L("t_axesW")),
    tile(!!U.compare,L("t_compare"),L("t_compareC"),U.compare?L("t_compareOn"):L("t_needRec")),
    tile(!!U.diff_ab,L("t_diff"),L("t_diffC"),U.diff_ab?L("t_nN")(nN):L("t_needN")),
    tile(!!U.range,L("t_range"),L("t_rangeC"),U.range?(nF&&U.sensitivity===false?L("t_rangeOnS2")(nN):L("t_nN")(nN)):(nN?L("t_moreN")(Math.max(0,5-nN)):L("t_needN"))),
    tile(!!U.samples,L("t_samples"),L("t_samplesC"),U.samples?L("t_samplesOn")(nN,nF):(nN>=5?L("t_samplesWait"):L("t_needN"))),
  ].join("");
  const dirty=sp.dirty!==undefined?!!sp.dirty:(nN+nF>0);
  let t, tx;
  if(!nN&&!nF){ t=L("sumNone"); tx=L("sumNoneTx"); }
  else if(!nN){ t=L("sumF")(nF); tx=L("sumFTx"); }
  else if(nN<5){ t=L("sumFew")(nN,nF); tx=L("sumFewTx")(5-nN); }
  else if(!nF){ t=L("sumN")(nN); tx=L("sumNTx")(nN); }
  else{ t=L("sumNF")(nN,nF); tx=L("sumNFTx")(nN); }
  /* 적용 · 예시 시나리오가 도는 동안은 단추 자리에 그 일을 적는다. 녹음이 끝나지 않았으면 적용 단추를 누를 때 까닭을 알린다
     (서버는 그동안 적용을 받지 않는다 — 예전에는 화면만 데모로 넘어가고 아무 일도 없었다) */
  const bk=busyKind(), why=setupWhy();
  const btn=bk==="apply"||bk==="preset"?`<span class="bigbtn busy">${ICON.spin}${esc(busyTx(bk))}</span>`
    :dirty?`<button class="bigbtn" data-act="apply"${whyAttr(why)}>${esc(L("btnApply"))}${ICON.arrow}</button>`
          :`<button class="bigbtn" data-act="closeSetup">${esc(L("btnBack"))}${ICON.arrow}</button>`;
  return `<section class="card wide" aria-label="${esc(L("tilesT"))}"><div class="ch"><h2>${esc(L("tilesT"))}</h2><span class="sub">${esc(L("tilesSub"))}</span></div>`+
    `<div class="tiles">${tiles}</div>${orderStrip(sp)}`+
    `<div class="applyrow"><div class="sum"><b>${esc(t)}</b><span>${esc(tx)}${dirty&&S.setup&&S.setup.applied?" "+esc(L("notApplied")):""}</span></div>`+
    `<button class="linkbtn" data-act="setupReset"${whyAttr(why)}>${esc(L("setupReset"))}</button>${btn}</div></section>`;
}
function renderSetup(){
  const el=$("viewSetup"); if(!el||S.view!=="setup") return;
  /* 메모를 치는 중이면 다시 그리지 않는다(글자가 사라진다) — 칸을 벗어나면 그린다 */
  const ae=document.activeElement;
  if(ae&&el.contains(ae)&&ae.matches('input[type="text"]')){ SU.pending=true; return; }
  SU.pending=false;
  const sp=S.setup||{normals:[],faults:[],noise:{done:false},unlocked:{axes:true},order:[]};
  el.innerHTML=`<div class="shead"><h1>${esc(L("sHead"))} <span>${esc(L("sTime"))}</span></h1>`+
    `<div class="presets">${busyKind()?`<span class="sbusy">${ICON.spinSm}${esc(busyTx(busyKind()))}</span>`:""}<span>${esc(L("presetsK"))}</span>${presetBtns()}</div>`+
    `<p>${esc(L("sLead"))}</p></div>`+
    `<div class="scards">${noiseCard(sp)}${normalCard(sp)}${faultCard(sp)}</div>${applyCard(sp)}`;
}
document.addEventListener("focusout",e=>{ if(SU.pending&&e.target&&e.target.matches&&e.target.matches('#viewSetup input[type="text"]')) setTimeout(renderSetup,0); });

/* 셋업 녹음 — 서버가 그 역할로 녹음을 건다. 마이크로만: 입력이 파일이면 단추가 없고(카드의 '골라서 추가'), 그사이 입력이
   바뀌었으면 알리고 그만둔다. 눌렀다는 것이 바로 보이게 화면을 먼저 '기다리는 중' 으로 바꾼다(서버 답은 0.1 s 안에 온다 —
   서버가 받지 않으면 오류와 다음 status 가 되돌린다). */
ACT.rec=el=>{ SU.edit=null; const role=el.dataset.role;
  if(!micOn()){ toast(L("whyNoMic")); renderSetup(); return; }
  if(!send({cmd:"setup",action:"record",role})) return;
  S.lastToggle=Date.now(); S.paused=false; S.phase="armed"; S.purpose=role; liveReset();
  renderAll(); markStatic(); };
ACT.chip=el=>{ SU.edit=SU.edit===el.dataset.id?null:el.dataset.id; renderSetup(); };
ACT.delRec=el=>{ const id=el.dataset.id; if(!confirm(L("cfDelete")(labelOf(id)))) return; SU.edit=null; send({cmd:"setup",action:"delete",id}); };
ACT.memoSave=el=>{ const id=el.dataset.id;
  const inp=[...document.querySelectorAll('#viewSetup input[data-meta="memo"]')].find(x=>x.dataset.id===id);
  send({cmd:"setup",action:"meta",id,memo:(inp?inp.value:"").slice(0,40)}); toast(L("saved")); };
ACT.playRec=el=>playUrl(`/rec/${encodeURIComponent(el.dataset.id)}.wav`,el);
/* '데모 화면에 적용' — 서버가 적용하고 setup 스냅숏으로 답한다. 화면은 바로 데모로 돌아가고, 서버가 기준을 계산하는 동안
   머리의 셋업 버튼과 지도 카드 머리에 '적용하는 중…' 이 뜬다. */
ACT.apply=()=>{ if(!send({cmd:"setup",action:"apply"})) return; setWait("apply"); setView("demo"); };
ACT.setupReset=()=>{ if(confirm(L("cfSetupReset"))){ SU.edit=null; send({cmd:"setup",action:"reset"}); } };
document.addEventListener("change",e=>{
  const t=e.target; if(!t||!t.matches) return;
  if(t.matches("#viewSetup select.imp")&&t.value){
    const i=t.value.indexOf(":"), kind=t.value.slice(0,i), id=t.value.slice(i+1), why=t.dataset.why;
    t.value="";
    if(t.getAttribute("aria-disabled")==="true"){ if(why) toast(why); return; }     /* 지금은 못 넣는다 — 까닭을 알린다 */
    if(send({cmd:"setup",action:"import",role:t.dataset.role,kind,id})){ setWait("import"); renderAll(); }
  }
});
document.addEventListener("keydown",e=>{
  const t=e.target;
  if(e.key==="Enter"&&t&&t.matches&&t.matches('#viewSetup input[data-meta="memo"]')){
    send({cmd:"setup",action:"meta",id:t.dataset.id,memo:t.value.slice(0,40)}); toast(L("saved")); t.blur(); }
});

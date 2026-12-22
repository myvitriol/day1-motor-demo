"use strict";
/* setup — 셋업 화면(같은 문서의 두 번째 화면). 방 소음 · 기준(정상) 모터 · 불량 견본을 하나씩 녹음하고 '데모 화면에 적용' 으로
   데모 화면의 기준을 바꾼다. 무엇이 켜지는지(unlocked)는 서버가 정한다.
   길은 둘이다: 한 대를 60초 녹음하면 그 모터의 기준 녹음이 되고(겹치지 않는 10초 여섯 개), 서로 다른 모터 5대면 정상 범위가 된다.
   녹음은 마이크로만 한다: 입력이 파일(예시 · 외부 녹음)이면 녹음 단추 대신 '골라서 추가'(어느 파일을 넣을지 고른다)가 카드의
   주된 동작이다. 단추를 누르는 순간부터 녹음이고, 쓸모 있는 길이(core.js keepMin)가 되면 '여기까지 저장' 으로 끝낼 수 있다.
   메모는 현장에서 들은 말 그대로 — 서버로만 보내고 저장소 파일에는 남지 않는다.
   기다림은 늘 보인다: 적용 · 예시 시나리오 · 파일 넣기(서버 busy)와 녹음 중에는 그 일을 적고, 그동안 못 누르는 단추는 누르면 까닭을 알린다. */
const SU={edit:null, pending:false, memo:{}, down:false};      /* memo = 서버가 아직 확인하지 않은 메모 {녹음 id: {label, text, sent}} */
const BLOCKS_NEED=()=>{ const e=S.hello&&S.hello.engine; return e&&fin(e.base_min_blocks)?+e.base_min_blocks:6; };
const MOTORS_NEED=()=>{ const e=S.hello&&S.hello.engine; return e&&fin(e.n_for_verdict)?+e.n_for_verdict:5; };

function acceptSetup(m,force){
  if(!m) return false;
  if(!force&&m.setup_rev!=null&&S.setupRev!=null&&m.setup_rev<S.setupRev&&(m.applied_rev==null||m.applied_rev<=S.appliedRev)) return false;
  S.setup=m;
  /* 셋업 작업 중 표시: busy 가 실려 오면 그대로, 끝났으면(busy 없음) 방금 누른 요청의 표시(S.wait)도 내린다 */
  if(m.busy!==undefined){ S.busy=m.busy||null; if(!m.busy) S.wait=null; }
  if(m.setup_rev!=null) S.setupRev=m.setup_rev;
  if(m.applied_rev!=null&&m.applied_rev!==S.appliedRev){ S.appliedRev=m.applied_rev; if(S.wins.some(w=>+w.applied_rev!==S.appliedRev)) dropWins(); }
  /* 메모는 서버가 받아 적은 것을 보고서야 '저장했다' 고 한다. 그 전에는 친 글을 그대로 들고 있다(다시 그려도 · 연결이 끊겨도 사라지지 않는다).
     초안은 서버 실행(S.run) · 녹음 번호 · 이름 · 길이가 모두 같은 줄에만 남는다 — 서버가 다시 뜨면 같은 R0020/F1 이 다른 녹음일 수 있다 */
  const gone=new Set();
  for(const id of Object.keys(SU.memo)){ const d=SU.memo[id], x=(m.faults||[]).find(q=>q.id===id&&q.label===d.label&&(d.dur==null||q.dur_s===d.dur));
    if(!x||d.run!==(S.run|0)){ delete SU.memo[id]; gone.add(id); } else if(d.sent&&memoOf(x)===d.text){ delete SU.memo[id]; toast(L("saved")); } }
  /* 버린 초안의 글자는 메모 칸에 남는다 — 그 줄의 HTML 이 같으면(같은 번호 · 같은 저장된 메모) 다시 그리지 않으니. 칸을 지금 줄의 메모로
     되돌리고 '저장 안 됨' 표시를 내린다. 치는 중이어도 그렇다: 그 글은 다른 녹음(다시 뜨기 전 서버의 것)의 초안이고, 남겨 두면 다음 글자가
     그것을 새 녹음의 초안으로 만든다 */
  if(gone.size){ const v=$("viewSetup"); if(v) PAINTED.delete(v);
    for(const t of document.querySelectorAll('#viewSetup input[data-meta="memo"]')){ if(!gone.has(t.dataset.id)) continue;
      const row=(m.faults||[]).find(q=>q.id===t.dataset.id); t.value=row?String(row.memo||""):"";
      const b=t.parentElement&&t.parentElement.querySelector('[data-act="memoSave"]'); if(b){ b.classList.remove("unsaved"); b.removeAttribute("title"); } } }
  if(SU.edit&&!(m.normals||[]).concat(m.faults||[]).some(x=>x.id===SU.edit)) SU.edit=null;
  return true;
}
H.setup=function(m){ if(!acceptSetup(m,false)) return; dropStaleResult(); renderAll(); markStatic(); };

const memoOf=x=>String(x.memo||"").trim();
/* 이 카드(role)의 녹음이 지금 돌고 있는가: "listening" · "finishing" · null */
function capFor(role){ return liveView()&&S.purpose===role?S.phase:null; }
/* 세 조각: 하는 일('녹음 중' · '정리 중…') · 지난 초(큰 숫자) · 끝나는 초 */
function busyParts(role){
  const ph=capFor(role); if(!ph) return null;
  if(ph==="finishing") return [L("busyAna"),"",""];
  const tk=takeNow();
  return [L("busyRec"),nf(tk&&fin(tk.t_s)?tk.t_s:0,1),L("busyOf")(nf(tk&&fin(tk.target_s)?tk.target_s:targetOf(role),0))];
}
function busyText(role){ const p=busyParts(role); return p?p.join(" ").trim():null; }
/* 지금 셋업 동작을 걸 수 없는 까닭(없으면 null): 셋업 작업이 돌고 있다 · 다른 녹음이 끝나지 않았다 */
function setupWhy(){
  const bk=busyKind(); if(bk) return L("whyBusy")(busyTx(bk));
  return liveView()?L("whyRec"):null;
}
const whyAttr=why=>why?` aria-disabled="true" data-why="${esc(why)}"`:"";
/* 녹음 단추 — 입력이 마이크일 때만. 이 카드가 녹음 중이면 진행 · '여기까지 저장' · 취소를, 아니면 단추를 낸다.
   진행 숫자와 '여기까지 저장' 의 막힘은 10 Hz 로 바뀌므로 여기서는 자리만 두고 paintSetupBusy 가 채운다(단추가 새로 만들어지지 않게). */
function recBtn(role,label,primary,wide,tip){
  if(busyText(role)) return `<span class="recnow">${ICON.rec}<span id="busyTx"></span><b id="busyNum"></b><span id="busyOf"></span></span>`+
    (S.phase==="listening"?`<button class="addbtn" id="busyKeep" data-act="recKeep">${ICON.stopSm}${esc(L("recKeep"))}</button><button class="addbtn quiet" data-act="cancel">${esc(L("cancel"))}</button>`:"");
  if(!micOn()) return "";
  const why=setupWhy(), d=S.device||{};
  return `<button class="addbtn${primary?" primary":""}"${wide?' style="width:100%;justify-content:center"':""} data-act="rec" data-role="${role}" title="${esc(why||joinTip(tip,L("srcMic")(d.label||d.name||L("mic")),L("srcMicTip")))}"${whyAttr(why)}>${ICON.plus}${esc(label)}</button>`;
}
/* 화면에서 내린 설명들을 tooltip 한 줄로 */
const joinTip=(...a)=>a.filter(Boolean).join(" · ");
/* 이 카드의 녹음이 어느 입력으로 되는지 — 화면에는 '입력 없음' 만 남기고, 마이크 · 파일일 때의 안내는 단추의 tooltip 으로 간다 */
function srcTip(){
  const d=S.device||{}, mics=(S.inputs||[]).some(x=>x&&x.index>=0), pick=mics?L("srcPickMic"):L("srcNoMic");
  if(d.kind==="mic") return "";
  if(d.kind==="file") return joinTip(L("srcFile")(srcLabel(devSrc(d)||S.curSrc)||d.label||L("fileSrc")),pick);
  return joinTip(L("srcNoneTip"),pick);
}
function srcLine(){
  const d=S.device||{}; if(d.kind==="mic"||d.kind==="file") return "";
  return `<div class="srcline" title="${esc(srcTip())}">${ICON.info}<span>${esc(L("srcNone"))}</span></div>`;
}
/* stream 10Hz 마다 — 녹음 중인 카드의 진행 글자와 '여기까지 저장' 의 막힘만 바꾼다 */
function paintSetupBusy(){
  const el=document.getElementById("busyTx"); if(!el) return;
  for(const role of ["noise","normal","fault"]){ const p=busyParts(role); if(!p) continue;
    setText(el,p[0]); setText(document.getElementById("busyNum"),p[1]); setText(document.getElementById("busyOf"),p[2]); break; }
  const k=document.getElementById("busyKeep"); if(!k) return;
  const ok=keepable(takeNow()), why=ok?"":L("whyShort")(ns(keepMin(S.purpose)));
  setAttr(k,"aria-disabled",ok?"":"true"); setAttr(k,"data-why",why); setAttr(k,"title",ok?L("recKeepTip"):why);
}
/* 파일을 골라 셋업에 넣는 칸(예시 · 외부 녹음 · --file 로 준 파일). 입력이 마이크가 아니면 이것이 카드의 주된 동작이다(primary).
   흘려서 녹음하지 않고 그 파일을 바로 넣는다(서버 import). 예시는 한 대 기준용 · 여러 대 기준용으로 갈라 보인다. */
function importSel(role){
  if(capFor(role)) return "";                /* 이 카드가 녹음하는 동안에는 진행 · 저장 · 취소만 둔다 */
  const ex=(S.sources.examples||[]).filter(x=>x&&x.role===role), lib=role==="noise"?[]:(S.sources.library||[]);
  const ds=fileDev()?devSrc(S.device):null, cli=role!=="noise"&&ds&&ds.kind==="file"?ds:null;      /* --file 로 준 파일이 지금 입력 */
  if(!ex.length&&!lib.length&&!cli) return "";
  const primary=!micOn()&&!busyText(role), why=setupWhy(), imp=busyKind()==="import";
  const ph=imp?busyTx("import"):L("impPick")(lib.length>0||!!cli);
  let h=`<select class="imp${primary?" primary":""}" data-role="${role}" aria-label="${esc(ph)}" title="${esc(why||joinTip(L("impTip"),srcTip()))}"${whyAttr(why)}><option value="">${esc(ph)}</option>`;
  if(cli) h+=`<option value="file:${esc(cli.id!=null?cli.id:"0")}">${esc(L("impCli")(S.device.label||L("fileSrc")))}</option>`;
  for(const [sc,key] of EX_GROUPS){
    const l=ex.filter(x=>sc===null?!(x.scene==="S"||x.scene==="M"):x.scene===sc); if(!l.length) continue;
    h+=`<optgroup label="${esc(L(key))}">`+l.map(x=>`<option value="example:${esc(x.id)}">${esc(exTitle(x))}</option>`).join("")+`</optgroup>`; }
  if(lib.length) h+=`<optgroup label="${esc(L("mLib"))}">`+lib.map(x=>`<option value="library:${esc(x.id)}"${x.too_short?" disabled":""}>${esc(x.label||x.name||x.id)}${x.too_short?` (${esc(L("tooShort")(nf(TK().min_s,0)))})`:""}</option>`).join("")+`</optgroup>`;
  return h+`</select>`;
}
/* 카드 머리: 번호 · 제목 · 상태 칩. 설명 문장(lead)은 제목의 tooltip */
function card(num,title,badge,lead,inner,cls){
  return `<section class="scard ${cls||""}" aria-label="${esc(title)}"><div class="top"><h2 title="${esc(lead)}"><span class="n">${num}</span>${esc(title)}</h2>${badge}</div>`+
         `${inner}</section>`;
}
const badgeH=(tx,tone,tip)=>`<span class="badge ${tone}"${tip?` title="${esc(tip)}"`:""}>${esc(tx)}</span>`;
/* 키워드 칩(문장 대신) — 문장은 tooltip 으로 */
const kchip=(tx,tone,tip,ico)=>`<span class="schip ${tone||""}"${tip?` title="${esc(tip)}"`:""}>${ico||""}${esc(tx)}</span>`;
/* 키워드 한 줄(굵게) + 모자란 것 하나(작게). 문장은 tooltip 으로 */
const kline=(tone,head,need,tip)=>`<div class="rbox ${tone}"${tip?` title="${esc(tip)}"`:""}><b>${esc(head)}</b>${need?`<span class="need">${esc(need)}</span>`:""}</div>`;

/* ── 1 방 소음 ── 그림은 340×116(소음 곡선 칸 96 + 아래 눈금 글자) */
const NZ_W=340, NZ_H=96, NZ_VB=116;
function noiseAxis(){ return `<text x="0" y="${NZ_VB-4}" font-size="12" fill="#625f62">${esc(L("lowF"))}</text><text x="${NZ_W}" y="${NZ_VB-4}" font-size="12" fill="#625f62" text-anchor="end">${esc(L("highF"))}</text>`; }
function noiseSvg(n){
  const p=(n.profile||[]).map(Number).filter(fin), ax=noiseAxis();
  if(p.length<2) return `<svg viewBox="0 0 ${NZ_W} ${NZ_VB}" role="img" aria-label="${esc(L("noiseAria"))}" style="width:100%;height:auto"><rect x="0.5" y="0.5" width="${NZ_W-1}" height="${NZ_H-1}" rx="8" fill="#f7f6f7" stroke="#d6d4d5"/>`+
    `<text x="${NZ_W/2}" y="${NZ_H/2+5}" font-size="15" font-weight="700" fill="#625f62" text-anchor="middle">${esc(L("noiseLevel")(nf(n.level_db,0)))}</text>${ax}</svg>`;
  const W=NZ_W, H=NZ_H, mn=Math.min(...p), mx=Math.max(...p), lo=mn-3, hi=mx+3;
  const X=i=>i/(p.length-1)*W, Y=v=>H-4-(v-lo)/(hi-lo)*(H-22), md=med(p);
  let wEnd=-1; for(let i=0;i<p.length/2;i++) if(p[i]>=md+6) wEnd=i;
  let bStart=p.length; for(let i=p.length-1;i>=p.length/2;i--){ if(p[i]<=md-3) bStart=i; else break; }
  let h=`<svg viewBox="0 0 ${NZ_W} ${NZ_VB}" role="img" aria-label="${esc(L("noiseAria"))}" style="width:100%;height:auto">`;
  if(wEnd>=0) h+=`<rect x="0" y="0" width="${X(wEnd+0.5).toFixed(1)}" height="${H}" fill="#f6f1ea"/>`;
  if(bStart<p.length) h+=`<rect x="${X(bStart-0.5).toFixed(1)}" y="0" width="${(W-X(bStart-0.5)).toFixed(1)}" height="${H}" fill="#eef3f9"/>`;
  const line=p.map((v,i)=>(i?"L":"M")+X(i).toFixed(1)+","+Y(v).toFixed(1)).join("");
  h+=`<path d="${line}L${W},${H}L0,${H}Z" fill="#dcd9db"/><path d="${line}" fill="none" stroke="#333132" stroke-width="1.6"/>`;
  const flo=50, fhi=12000, lx=f=>Math.log(clamp(f,flo,fhi)/flo)/Math.log(fhi/flo)*W;
  for(const pk of (n.peaks||[]).filter(x=>x&&fin(x.hz)).slice(0,3)){
    const x=lx(+pk.hz), y=fin(pk.db)?Math.max(12,Y(+pk.db)-6):14;
    const anc=x<28?"start":x>W-28?"end":"middle", tx=x<28?Math.max(2,x-4):x>W-28?Math.min(W-2,x+4):x;
    h+=`<text x="${tx.toFixed(1)}" y="${y.toFixed(1)}" font-size="12" font-weight="700" fill="#333132" text-anchor="${anc}">${esc(fmtHz(+pk.hz))}</text>`;
  }
  if(wEnd>=0) h+=`<text x="8" y="${H-8}" font-size="12" fill="#7a5a2a">${esc(L("zoneLess"))}</text>`;
  if(bStart<p.length) h+=`<text x="332" y="16" font-size="12" fill="#2a527a" text-anchor="end">${esc(L("zoneGood"))}</text>`;
  return h+ax+`</svg>`;
}
/* 방 소음에서 본 것 — 화면에는 키워드 칩 둘까지(체크 실패 → 모터와의 차이 → 저음 웅 → 삐 → 고음 조용 순), 문장은 칩과 그림의 tooltip.
   돌려주는 것: {chips: HTML, tip: 본 것 전부의 문장} */
const NOISE_FAIL={silent:["flag_silent","fix_silent","hold_silent"],clip:["flag_clip","fix_clip","hold_clip"],
                  short:["flag_short","nfix_short","nhold_short"],unsteady:["nflag_unsteady","nfix_unsteady","nhold_unsteady"]};
function noiseLines(n){
  const out=[], p=(n.profile||[]).map(Number).filter(fin);       /* out = [순서, 칩 글자, 색, 문장, 아이콘] */
  /* 체크 실패 — 까닭 → 고치는 법(서버가 준 첫 flag). flag 를 모르면 예전처럼 '체크 실패' */
  if(n.ok===false){ const k=NOISE_FAIL[(n.flags||[])[0]];
    out.push(k?[0,L("failK")(L(k[0]),L(k[1])),"amber",L(k[2]),ICON.warn]:[0,L("chkFail"),"amber",L("nNotOk"),ICON.warn]); }
  const pk=(n.peaks||[]).filter(x=>x&&fin(x.hz));
  const low=pk.filter(x=>x.hz<300).sort((a,b)=>(b.db||0)-(a.db||0))[0];
  if(low) out.push([2,L("ncLow")(fmtHz(low.hz)),"brown",L("nLow")(fmtHz(low.hz))]);
  const oth=pk.filter(x=>x.hz>=300).slice(0,2);
  if(oth.length) out.push([3,L("ncPeaks")(oth.map(x=>fmtHz(x.hz)).join(" · ")),"",L("nPeaks")(oth.map(x=>fmtHz(x.hz)).join(" · "))]);
  if(p.length>=8){ const md=med(p), q=p.slice(Math.floor(p.length*0.75));
    if(q.reduce((a,b)=>a+b,0)/q.length<=md-6) out.push([4,L("ncHighQuiet"),"blue",L("nHighQuiet")]); }
  /* 지금 결과가 이 카드의 소음으로 잰 값이면 그 값, 입력을 바꿔 결과가 내려갔으면 같은 소음으로 잰 마지막 값(result.js H.result 가 기억).
     결과가 다른 소음으로 쟀으면 쓰지 않는다. 체크에 실패한 소음은 기준이 아니다 — 차이를 쓰지 않는다. */
  const nid=n.id!=null?String(n.id):null, lv=S.result&&S.result.level;
  let ov=null;
  if(nid!=null&&n.ok!==false){
    if(lv&&fin(lv.over_noise_db)&&overNoiseId(lv)===nid) ov=+lv.over_noise_db;
    else if(S.lastOver&&S.lastOver.noise===nid&&fin(S.lastOver.v)) ov=+S.lastOver.v;
  }
  if(fin(ov)){ const a=[nf(Math.abs(ov),0),+nf(ov,0)<0,ov>=10?"ok":ov>=6?"tight":"low"]; out.push([1,L("ncOver")(...a),a[2]==="ok"?"":"amber",L("nOver")(...a)]); }
  if(!out.length&&fin(n.level_db)) out.push([5,L("noiseLevel")(nf(n.level_db,0)),"",""]);
  out.sort((a,b)=>a[0]-b[0]);
  return {chips:`<div class="nlines">${out.slice(0,2).map(o=>kchip(o[1],o[2],o[3],o[4])).join("")}</div>`, tip:out.map(o=>o[3]).filter(Boolean).join(" ")};
}
function noiseCard(sp){
  const n=sp.noise||{}, done=!!n.done, s=nf(TK().noise_s,0);
  let inner;
  if(!done) inner=`<div class="nplot" title="${esc(L("noiseWhy"))}"><svg viewBox="0 0 ${NZ_W} ${NZ_VB}" role="img" aria-label="${esc(L("noiseAriaNone"))}" style="width:100%;height:auto"><rect x="0.5" y="0.5" width="${NZ_W-1}" height="${NZ_H-1}" rx="8" fill="#f7f6f7" stroke="#d6d4d5" stroke-dasharray="5 5"/>`+
    `<text x="${NZ_W/2}" y="${NZ_H/2+6}" font-size="17" font-weight="700" fill="#625f62" text-anchor="middle">${esc(L("notMeasured")(s))}</text>${noiseAxis()}</svg></div>`+
    `<div class="wrap6" style="margin-top:auto">${recBtn("noise",L("recNoise"),true,false,L("leadNoise")(s))}${importSel("noise")}</div>${srcLine()}`;
  else{ const nl=noiseLines(n);
    inner=`<div class="nplot" title="${esc(joinTip(nl.tip,L("zoneTip")))}">${noiseSvg(n)}</div>`+nl.chips+`<div class="wrap6" style="margin-top:auto">${recBtn("noise",L("reNoise"),false,!capFor("noise"),L("leadNoise")(s))}${micOn()?"":importSel("noise")}</div>${srcLine()}`; }
  return card(1,L("cNoise"),done?badgeH(L("bDone"),"done"):badgeH(L("bNotYet"),"amber"),L("leadNoise")(s),inner,"");
}

/* ── 2 기준(정상) 모터 ── */
/* 기준 · 견본에서 빠지는 녹음: 녹음 체크에 실패했거나, 적용할 때 엔진이 처리하지 못했다(used false · reason error) */
const rowCheck=x=>x&&x.used===false&&x.reason==="error"&&!(x.check&&x.check.ok===false)?{ok:false,flags:["error"]}:x&&x.check;
const badCheck=x=>{ const c=rowCheck(x); return !!(c&&c.ok===false); };
/* 체크에 실패한 까닭 하나 — 'few'(쓸 수 있는 10초가 모자람)는 다른 까닭의 결과라 혼자일 때만 적는다(result.js checkInfo 와 같은 규칙) */
const failFlag=x=>{ const fl=(rowCheck(x)||{}).flags||[], w=fl.find(f=>f!=="few")||fl[0]; return STR.ko["fix_"+w]!==undefined?w:"error"; };
const failTx=x=>L("hold_"+failFlag(x));      /* 풀어 쓴 문장(까닭 + 고치는 법) — tooltip */
/* 체크 실패 줄 — 까닭마다 한 줄: 녹음 이름 · 까닭 → 고치는 법. 왜 빠졌고 무엇을 고쳐 다시 녹음하면 되는지를 칩 바로 아래에서 읽는다 */
function failLines(list,role){
  const by=new Map();
  for(const x of list) if(badCheck(x)){ const f=failFlag(x); by.set(f,(by.get(f)||[]).concat(x.label)); }
  return [...by].map(([f,names])=>`<div class="rbox amber fail" title="${esc(joinTip(L("hold_"+f),L(role==="fault"?"fChkOut":"chkOut")))}">${ICON.warn}`+
    `<span class="who">${esc(names.join(" · "))}</span><b>${esc(L("flag_"+f))}</b><span class="need">→ ${esc(L("fix_"+f))}</span></div>`).join("");
}
const dupTx=x=>L("dupTip")(x.dup_of&&x.dup_of!==true?labelOf(x.dup_of):"");
function chipBtn(x,role,mark){
  const bad=badCheck(x), dup=role==="normal"&&!bad&&!!x.dup_of;
  const dot=`<span class="dn" style="background:${role==="fault"?"#c2570c":"#2f5d8a"}"></span>`;
  const tail=`<span class="memo">${esc(bad?L("chkFail"):role==="fault"&&x.memo?x.memo:L("sec")(nf(x.dur_s,0)))}</span>`;
  const tip=bad?joinTip(failTx(x),L(role==="fault"?"fChkOut":"chkOut"),L("chipTip")):dup?dupTx(x)+" · "+L("chipTip"):L("chipTip");
  return `<button class="ubtn${mark?" mark":""}${bad?" bad":""}${SU.edit===x.id?" sel":""}" data-act="chip" data-id="${esc(x.id)}" aria-expanded="${SU.edit===x.id}" title="${esc(tip)}">${dot}${esc(x.label)}${tail}</button>`;
}
function editorHtml(x,role){
  const id=esc(x.id), why=setupWhy(), dt=`data-id="${id}"`;
  const del=`<button class="del" data-act="delRec" ${dt}${whyAttr(why)}>${esc(L("delete"))}</button>`, play=`<button data-act="playRec" ${dt}>${PICO}${esc(L("listen"))}</button>`;
  if(role==="fault") return `<div class="editor"><b>${esc(x.label)}</b>`+
    `<input type="text" maxlength="40" placeholder="${esc(L("memoPh"))}" aria-label="${esc(L("memoAria"))}" title="${esc(L("memoAria"))}" value="${esc(SU.memo[x.id]?SU.memo[x.id].text:x.memo||"")}" data-meta="memo" ${dt}>`+
    `<button data-act="memoSave" ${dt}${SU.memo[x.id]?` class="unsaved" title="${esc(L("unsaved"))}"`:""}>${esc(L("save"))}</button>${play}${del}</div>`;
  const ok=fin(x.n_block_valid)?x.n_block_valid:x.n_block, bad=badCheck(x), dupL=x.dup_of&&x.dup_of!==true?labelOf(x.dup_of):"";
  const info=bad?L("chkFail"):x.dup_of?L("dupK")(dupL):L("edInfo")(nf(x.dur_s,0),x.n_win|0,ok|0);
  const tip=bad?joinTip(failTx(x),L("chkOut")):x.dup_of?dupTx(x):L("edTip")(ok|0);
  /* 같은 모터를 마이크를 다시 대고 한 번 더 — 마이크 입력일 때만 */
  const again=micOn()?`<button class="again" data-act="rec" data-role="normal" data-id="${id}" title="${esc(L("sameTip")(nf(TK().normal_s,0)))}"${whyAttr(why)}>${ICON.again}${esc(L("recSame"))}</button>`:"";
  return `<div class="editor"><b>${esc(x.label)}</b><span${bad?' class="warn"':""} title="${esc(tip)}">${esc(info)}</span>${play}${again}${del}</div>`;
}
/* 여러 대 기준: 모터마다의 점수(나머지로 잰 거리 ÷ 기준에서 가장 벗어난 것). 1.0 이 가장 벗어난 모터다 — 기준이 아주 고르면 미리 정한
   가장 작은 폭으로 나누므로 모두 1.0 아래다. 그림은 360px 를 넘게 늘이지 않는다 — 글자(13 단위)가 화면에서 13px 그대로다 */
function spreadStrip(list){
  const pts=list.filter(x=>fin(x.r)); if(pts.length<2) return "";
  const w=360, x0=16, x1=344, mn=Math.min(...pts.map(x=>+x.r)), mx=Math.max(...pts.map(x=>+x.r)), span=Math.max(0.2,mx-mn);
  const far=pts.reduce((a,b)=>+b.r>+a.r?b:a), groups=[];
  /* 점수가 거의 같은 녹음은 점 하나로 묶고(이름은 ' · ' 로), 이름이 붙으면 아래 줄로 비킨다 */
  for(const x of [...pts].sort((a,b)=>+a.r-+b.r)){ const px=x0+(+x.r-mn)/span*(x1-x0), g=groups[groups.length-1];
    if(g&&px-g.px<6) g.items.push(x); else groups.push({px,items:[x]}); }
  let dots="", lastX=[-99,-99], rowOf=0, two=0;
  for(const g of groups){ const on=g.items.indexOf(far)>=0, name=g.items.map(x=>x.label).join(" · ")+(on?" "+nf(far.r,+far.r%1?2:1):"");
    const half=name.length*4.1+4; rowOf=g.px-half<lastX[0]?(g.px-half<lastX[1]?0:1):0; lastX[rowOf]=g.px+half; two=Math.max(two,rowOf);
    dots+=`<circle cx="${g.px.toFixed(1)}" cy="12" r="5.5" fill="${on?"#00796b":"#2f5d8a"}"/>`+
          `<text x="${clamp(g.px,half+2,w-half-2).toFixed(1)}" y="${35+rowOf*15}" font-size="13" font-weight="${on?700:400}" fill="${on?"#00695c":"#625f62"}" text-anchor="middle">${esc(name)}</text>`; }
  const yb=51+two*15;
  return `<svg viewBox="0 0 ${w} ${yb+4}" role="img" aria-label="${esc(L("spreadAria"))}" style="display:block;width:100%;max-width:${w}px;height:auto;margin:0 auto"><line x1="${x0}" y1="12" x2="${x1}" y2="12" stroke="#d6d4d5" stroke-width="2"/>${dots}`+
    `<text x="${x0-10}" y="${yb}" font-size="13" fill="#625f62">${esc(L("spreadL"))}</text><text x="${x1+10}" y="${yb}" font-size="13" fill="#625f62" text-anchor="end">${esc(L("spreadR"))}</text></svg>`;
}
/* 초안의 개수 — 서버가 센다(draft: 같은 파일 · 같은 모터를 여러 번 넣어도 한 대, 쓸 수 있는 겹치지 않는 10초만) */
function draftN(sp){
  const d=sp.draft||{}, l=(sp.normals||[]).filter(x=>!badCheck(x));
  return {nN:fin(d.n_motor)?+d.n_motor:l.length, nB:fin(d.n_block)?+d.n_block:l.reduce((s,x)=>s+(fin(x.n_block_valid)?x.n_block_valid:x.n_block|0),0),
          nF:fin(d.n_fault)?+d.n_fault:(sp.faults||[]).filter(x=>!badCheck(x)).length, state:d.state||null};
}
function normalCard(sp){
  const list=sp.normals||[], dm=draftN(sp), need6=BLOCKS_NEED(), m5=MOTORS_NEED(), T=TK(), s60=nf(T.ref_s,0), s30=nf(T.normal_s,0);
  if(!list.length){
    const tip=joinTip(L("noNormalT")(s60),L("noNormalTx"));
    const inner=`<div class="thr" title="${esc(L("thrTip")(s30))}"><span><span class="mono">${esc(L("thrOneK")(s60))}</span><i>→</i><b>${esc(L("thrOne"))}</b></span><span><span class="mono">${esc(L("thrManyK")(m5))}</span><i>→</i><b>${esc(L("thrMany"))}</b></span></div>`+
      `<div class="wrap6" style="margin-top:auto" title="${esc(tip)}">${recBtn("normal",L("recFirst")(s60),true,false,joinTip(tip,L("fixMic")))}${importSel("normal")}</div>${srcLine()}`;
    return card(2,L("cNormal"),badgeH(L("b0"),"amber"),L("leadNormal"),inner,"dashed");
  }
  const bad=list.filter(badCheck), ap=appl()||{}, st=dm.state||appliedState(), dirty=!!sp.dirty;
  const row=list.filter(x=>x.used!==false&&!x.dup_of&&fin(x.r)), far=st==="range"&&row.length>1?row.reduce((a,b)=>+b.r>+a.r?b:a):null;
  let inner=`<div class="wrap6">${list.map(x=>chipBtn(x,"normal",!dirty&&far&&x.id===far.id)).join("")}</div>`+failLines(list,"normal")+
    `<div class="wrap6">${recBtn("normal",L("recOther")(s30),false,false,joinTip(L("recOtherTip"),L("fixMic")))}${importSel("normal")}</div>${srcLine()}`;
  const ed=list.find(x=>x.id===SU.edit); if(ed) inner+=editorHtml(ed,"normal");
  if(st==="range"&&!dirty) inner+=spreadStrip(row);
  /* 지금 이 기준으로 무엇이 되는지(굵은 한 줄) · 무엇이 모자라는지(작은 칩). 문장은 tooltip */
  let head, need="", tx, tone="blue";
  if(st==="base"){ head=L("nrBaseT"); tx=L("nrBase"); }
  else if(st==="range"){ head=L("nrRangeT")(dm.nN); tx=L("nrRange"); }
  else if(dm.nN===1){ head=L("nrShortT")(dm.nB); need=L("nrShortNeed")(need6); tx=joinTip(L("nrShortTip")(dm.nB),L("nrShort")); tone="amber"; }
  else if(dm.nN>1){ head=L("nrFewT")(dm.nN); need=L("nrFewNeed")(m5); tx=L("nrFew")(Math.max(0,m5-dm.nN)); }
  else{ head=L("nrBadT"); tx=L("nrBad"); tone="amber"; }
  if(bad.length) tx=joinTip(tx,L("chkSome")(bad.length,bad.map(x=>x.label).join(" · ")));
  inner+=`<div class="kfoot">`+kline(tone,head,need,joinTip(tx,L("fixMic")));
  /* 나머지와 많이 다른 기준 하나 — 이름과 배수만 칩으로, 문장은 tooltip */
  const ot=!dirty?outlierTx():"", oo=ot&&ap.outlier;
  if(ot) inner+=kchip(L("nrOut")(fin(oo.t_s)?L("sec")(nf(oo.t_s,0)):oo.label||labelOf(oo.take_id)||"",fin(oo.ratio)?nf(oo.ratio,1):"?",fin(oo.t_s)),"amber",ot,ICON.warn);
  inner+=`</div>`;
  return card(2,L("cNormal"),badgeH(dm.nN===1?L("bOne")(dm.nB):L("bMany")(dm.nN),"blue"),L("leadNormal"),inner,"blue");
}

/* ── 3 불량 견본(있으면) ── */
function faultCard(sp){
  const list=sp.faults||[], dm=draftN(sp), s30=nf(TK().sample_s,0);
  if(!list.length){
    const inner=`<div class="empty" title="${esc(L("fEmpty"))}"><b>${esc(L("noFaultT"))}</b></div>`+
      `<div class="wrap6" style="margin-top:auto">${recBtn("fault",L("recFault")(s30),false,false,L("leadFault"))}${importSel("fault")}</div>${srcLine()}`;
    return card(3,L("cFault"),badgeH(L("bNone"),"gray",L("fEmpty")),L("leadFault"),inner,"");
  }
  let inner=`<div class="wrap6">${list.map(x=>chipBtn(x,"fault",false)).join("")}</div>${failLines(list,"fault")}<div class="wrap6">${recBtn("fault",L("recFault")(s30),false,false,L("leadFault"))}${importSel("fault")}</div>${srcLine()}`;
  const ed=list.find(x=>x.id===SU.edit); if(ed) inner+=editorHtml(ed,"fault");
  const withS=list.filter(x=>fin(x.r)), st=appliedState(), bad=list.filter(badCheck);
  const foot=bad.length?L("fChkSome")(bad.length,bad.map(x=>x.label).join(" · ")):L("fixedSamples");
  inner+=`<div class="kfoot">`;
  if(isRefState(st)&&!sp.dirty&&withS.length){
    const always=withS.filter(alwaysInside).map(x=>x.label), n=withS.length, k=withS.filter(x=>varIn(x,S.dial.pos)===false).length;
    inner+=kline("orange",L("frHead")(n,k),always.length?L("frAlways")(always.join(" · ")):"",joinTip(L("frHeadTip")(n,k),always.length?L("alwaysIn")(joinAnd(always)):L("frAllSeen"),foot));
  }else if(!dm.nF) inner+=kline("amber",L("frBadT"),"",joinTip(L("nrBad"),foot));
  else inner+=kline("orange",L(dm.nN?"frWaitT":"frOnlyT")(dm.nF),"",joinTip(L(dm.nN?"frWait":"frOnly"),foot));
  inner+=`</div>`;
  return card(3,L("cFault"),badgeH(L("bFaults")(dm.nF),"orange"),L("leadFault"),inner,"orange");
}

/* ── 데모 화면에 적용되는 것 ── state: on = 열림 · off = 아직(무엇이 모자란지) · na = 지금 셋업에서는 쓰지 않는다 */
function tile(state,title,cond,why){
  return `<div class="tile${state==="on"?" on":state==="na"?" na":""}" title="${esc(joinTip(cond,why))}"><span class="s">${state==="on"?ICON.check:state==="na"?"":ICON.lock}${esc(L("t_"+state))}</span><b>${esc(title)}</b></div>`;
}
function orderStrip(sp){
  const roles=(Array.isArray(sp.order)?sp.order:[]).map(o=>typeof o==="string"?o:o&&o.role).filter(r=>r==="normal"||r==="fault");
  if(roles.indexOf("normal")<0||roles.indexOf("fault")<0) return "";
  const sq=roles.map(r=>`<i style="background:${r==="normal"?"#2f5d8a":"#c2570c"}"></i>`).join(""), first=roles.indexOf("fault"), last=roles.lastIndexOf("fault");
  const alt=roles.some((r,i)=>r==="normal"&&i<last)&&roles.some((r,i)=>r==="normal"&&i>first);
  const lg=(c,t)=>`<span class="lg"><i style="background:${c}"></i>${esc(t)}</span>`;
  return `<div class="order" title="${esc(L("orderNote"))}"><b>${esc(L("orderT"))}</b><span class="sq">${sq}</span>${lg("#2f5d8a",L("legN"))}${lg("#c2570c",L("legF"))}`+
    (alt?`<span class="ok">${ICON.check}${esc(L("orderAlt"))}</span>`:`<span class="bad">${ICON.warn}${esc(L("orderBlock"))}</span>`)+`</div>`;
}
function applyCard(sp){
  const U=sp.unlocked||{}, dm=draftN(sp), need=BLOCKS_NEED(), m5=MOTORS_NEED(), s60=nf(TK().ref_s,0), {nN,nB,nF}=dm, ref=!!(U.base||U.range);
  const st=(on,na)=>on?"on":na?"na":"off";
  const tiles=[
    tile("on",L("t_observe"),L("t_observeC"),L("t_observeW")),
    tile(st(U.base,nN>1),L("t_base"),L("t_baseC")(s60),U.base?L("t_baseOn"):nN>1?L("t_baseNa"):nN===1?L("t_baseShort")(nB):L("t_needOne")),
    tile(st(U.diff,ref),L("t_diff"),L("t_diffC")(m5-1),U.diff?(nN===1?L("t_diffOne"):L("t_diffOn")(nN)):ref?L("t_diffNa"):L("t_needOne")),
    tile(st(U.range),L("t_range"),L("t_rangeC")(m5),U.range?L("t_rangeOn")(nN):nN?L("t_moreN")(m5-nN):L("t_needMany")),
    tile(st(U.samples),L("t_samples"),L("t_samplesC"),U.samples?(ref?L("t_samplesOn")(nF):L("t_samplesOnly")(nF)):L("t_needF")),
    tile(st(U.sensitivity,ref&&nF>0),L("t_sens"),L("t_sensC"),U.sensitivity?L("t_sensOn"):ref&&nF>0?L("t_sensNa"):L("t_needRef")),
  ].join("");
  const dirty=sp.dirty!==undefined?!!sp.dirty:(nN+nF>0);
  let t, tx, lack="";
  if(!nN&&!nF){ t=L("sumNone"); tx=L("sumNoneTx"); }
  else if(!nN){ t=L("sumF")(nF); tx=L("sumFTx"); }
  else if(U.base){ t=L("sumBase")(nB*ANA().win_s,nF); tx=L("sumBaseTx"); }
  else if(U.range){ t=L("sumRange")(nN,nF); tx=L("sumRangeTx")(nN); }
  else if(nN===1){ t=L("sumShort")(nB,nF); lack=L("nrShortNeed")(need); tx=L("sumShortTx")(need-nB); }
  else{ t=L("sumFew")(nN,nF); lack=L("nrFewNeed")(m5); tx=L("sumFewTx")(m5-nN); }
  /* 적용 · 예시 시나리오가 도는 동안은 단추 자리에 그 일을 적는다. 녹음이 끝나지 않았으면 적용 단추를 누를 때 까닭을 알린다 */
  const bk=busyKind(), why=setupWhy();
  const btn=bk==="apply"||bk==="preset"?`<span class="bigbtn busy">${ICON.spin}${esc(busyTx(bk))}</span>`
    :dirty?`<button class="bigbtn" data-act="apply"${whyAttr(why)}>${esc(L("btnApply"))}${ICON.arrow}</button>`
          :`<button class="bigbtn" data-act="closeSetup">${esc(L("btnBack"))}${ICON.arrow}</button>`;
  return `<section class="card wide" aria-label="${esc(L("tilesAria"))}"><div class="ch"><h2 title="${esc(joinTip(L("tilesAria"),L("tilesSub")))}">${esc(L("tilesT"))}</h2></div>`+
    `<div class="tiles">${tiles}</div>${orderStrip(sp)}</section>`+
    `<div class="applyrow" id="applyRow"><div class="sum" title="${esc(tx)}"><b>${esc(t)}</b>${lack?badgeH(lack,"gray"):""}${dirty?badgeH(L("notApplied"),"amber"):""}</div>`+
    `<button class="linkbtn" data-act="setupReset"${whyAttr(why)}>${esc(L("setupReset"))}</button>${btn}</div>`;
}
/* 셋업이 창보다 길면 맨 아래 줄(비우기 · 적용)은 창 아래 끝에 붙어 있다(CSS sticky). 아래에 가려진 내용이 있는 동안만 그림자를 둔다 */
function paintFloat(){
  const el=document.getElementById("applyRow"), d=document.scrollingElement; if(!el||S.view!=="setup"||!d) return;
  el.classList.toggle("float",d.scrollHeight-innerHeight-d.scrollTop>14);
}
addEventListener("scroll",paintFloat,{passive:true}); addEventListener("resize",()=>{ fitSetup(); paintFloat(); });
function renderSetup(){
  const el=$("viewSetup"); if(!el||S.view!=="setup") return;
  /* 메모를 치는 중이면 다시 그리지 않는다(글자가 사라진다) — 칸을 벗어나면 그린다 */
  const ae=document.activeElement;
  if(ae&&el.contains(ae)&&ae.matches('input[type="text"]')){ SU.pending=true; return; }
  SU.pending=false;
  const sp=S.setup||{normals:[],faults:[],noise:{done:false},unlocked:{observe:true},order:[]};
  setHtml(el,`<div class="shead"><h1 title="${esc(L("sLead"))}">${esc(L("sHead"))} <span>${esc(L("sTime"))}</span></h1>`+
    `<div class="presets">${busyKind()?`<span class="sbusy">${ICON.spinSm}${esc(busyTx(busyKind()))}</span>`:""}<span>${esc(L("presetsK"))}</span>${presetBtns()}</div></div>`+
    `<div class="scards">${noiseCard(sp)}${normalCard(sp)}${faultCard(sp)}</div>${applyCard(sp)}`);
  paintSetupBusy(); fitSetup(); paintFloat();
  for(const b of el.querySelectorAll('[data-act="playRec"]')) bindPlayBtn(b,recUrl(b.dataset.id));      /* 다시 그려도 재생 표시가 남게 */
}
/* 셋업이 창보다 길면(기준 10대 · 편집 줄 · 낮은 창) 간격 · 단추 높이를 촘촘하게(.tight — index.html). 그래도 길면 맨 아래 줄이
   창 아래 끝에 붙는다(paintFloat) */
function fitSetup(){
  const el=$("viewSetup"), d=document.scrollingElement; if(!el||S.view!=="setup"||!d) return;
  el.classList.remove("tight");
  if(d.scrollHeight>innerHeight+1) el.classList.add("tight");
}
const recUrl=id=>`/rec/${encodeURIComponent(id)}.wav`;
/* 메모 칸을 벗어나면 미뤄 둔 그리기를 한다. 단추를 누르느라 벗어났으면 손을 뗀 뒤에 — 누르고 떼는 사이에 그 단추가 새 요소로 바뀌면
   click 이 사라진다(다른 창이 셋업을 바꾼 뒤 '저장' 을 눌러도 저장되지 않았다) */
const drawPending=()=>setTimeout(()=>{ if(SU.pending) renderSetup(); },0);
document.addEventListener("focusout",e=>{ if(SU.pending&&!SU.down&&e.target&&e.target.matches&&e.target.matches('#viewSetup input[type="text"]')) drawPending(); });
document.addEventListener("pointerdown",()=>{ SU.down=true; },true);
for(const ev of ["pointerup","pointercancel"]) document.addEventListener(ev,()=>{ SU.down=false; if(SU.pending) drawPending(); },true);
document.addEventListener("input",e=>{ const t=e.target; if(!t||!t.matches||!t.matches('#viewSetup input[data-meta="memo"]')) return;
  const x=((S.setup||{}).faults||[]).find(q=>q.id===t.dataset.id);
  SU.memo[t.dataset.id]={label:x?x.label:labelOf(t.dataset.id),dur:x?x.dur_s:null,run:S.run|0,text:t.value,sent:false};
  const b=t.parentElement.querySelector('[data-act="memoSave"]'); if(b){ b.classList.add("unsaved"); b.title=L("unsaved"); } });
function memoSave(id){
  const x=((S.setup||{}).faults||[]).find(q=>q.id===id), d=SU.memo[id]; if(!x) return;
  const text=(d?d.text:memoOf(x)).trim().slice(0,40);
  SU.memo[id]={label:x.label,dur:x.dur_s,run:S.run|0,text,sent:send({cmd:"setup",action:"meta",id,memo:text})};      /* 연결이 없으면 send 가 알리고, 친 글은 남는다 */
}

/* 셋업 녹음 — 누르는 순간부터 담는다(서버가 바로 시작하고 길이가 차면 저절로 끝난다). 마이크로만: 입력이 파일이면 단추가 없고,
   그사이 입력이 바뀌었으면 알리고 그만둔다. data-id 가 있으면 '같은 모터 한 번 더'(그 녹음과 같은 모터로 묶는다). */
ACT.rec=el=>{ const role=el.dataset.role, same=el.dataset.id||null;
  if(!micOn()){ toast(L("whyNoMic")); renderSetup(); return; }
  const o={cmd:"setup",action:"record",role,source_rev:S.srcRev}; if(same) o.same_as=same;      /* source_rev = 이 화면이 본 입력 번호 — 그 사이 다른 창이 입력을 바꿨으면 서버가 시작하지 않는다 */
  if(!send(o)) return;
  SU.edit=null; stopResultAudio(); beginListening(role);
  renderAll(); markStatic(); };
/* 여기까지 저장 — 쓸모 있는 길이가 된 녹음을 지금 끝내고 남긴다(모자라면 aria-disabled 라 누를 때 까닭을 알린다) */
ACT.recKeep=()=>{ if(!liveView()||S.phase!=="listening") return; stopTake(); renderAll(); markStatic(); };
ACT.chip=el=>{ SU.edit=SU.edit===el.dataset.id?null:el.dataset.id; renderSetup(); };
ACT.delRec=el=>{ const id=el.dataset.id; if(!confirm(L("cfDelete")(labelOf(id)))) return; SU.edit=null; send({cmd:"setup",action:"delete",id}); };
ACT.memoSave=el=>memoSave(el.dataset.id);
ACT.playRec=el=>{ if(liveView()){ toast(L("whyRec")); return; } playUrl(recUrl(el.dataset.id),el); };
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
  /* 한글을 조합하는 중의 Enter 는 글자를 확정할 뿐이다(isComposing) */
  if(e.key==="Enter"&&!e.isComposing&&t&&t.matches&&t.matches('#viewSetup input[data-meta="memo"]')){ memoSave(t.dataset.id); t.blur(); }
});

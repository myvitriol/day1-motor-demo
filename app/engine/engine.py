"""Motor sound engine — the one object the backend talks to (ARCH §4). Pure numpy / scipy.

판정 = 점수 하나(s = D / U, 지도의 반지름). 소리 5축 · 차이 지도 · 지도 방향은 설명이다.
학습 없음: 셋업에서 적용한 정상 녹음들이 그대로 그날의 기준이 된다. 불량 녹음은 견본으로만 쓴다.

click 엔진(app/engine.py)에서 가져온 규칙:
  · 시작할 때 검사하고(어긋나면 여기서 죽는다 — 조용히 틀린 화면보다 낫다) 속도를 재서 알린다.
  · 설명 층(5축 · 지도 · 차이 지도)은 실패해도 꺼질 뿐, analyse() 는 예외를 밖으로 던지지 않는다.
  · 모든 호출은 엔진 worker 스레드 하나에서 온다(backend 가 보장) — 잠금이 없다.
  · dial 은 비교값만 바꾼다(다시 계산하지 않는다): ring_in 에 세 자리 결과를 다 넣어 준다.
"""
import hashlib
import math
import time
from collections import OrderedDict
from types import SimpleNamespace

import numpy as np

from .. import config as _config
from .. import display as _display
from . import dsp, scoring
from .features import (AXES, Tables, axis_segments, check_flags, clip_runs, find_t0, frame_tables, rep_hz,
                       seg_table, summarise, t0_levels, tone_hz)
from .reference import (HOLD_ORDER, NoiseCtx, Rec, Reference, align_to_reference, axis_value, build_reference,
                        distance_to_normals, map_rings, noise_profile, pair_matrix, point, prepare, q_recs,
                        same_motor, same_motor_matrix, set_origin, strict_ring)


def _log(msg: str):
    print(f"[engine] {msg}", flush=True)


def _unpack(item):
    """Rec = (id, label, audio, meta) — also accepts a dict with the same keys."""
    if isinstance(item, dict):
        return (str(item.get("id")), item.get("label"), item.get("audio"), dict(item.get("meta") or {}))
    rid, label, audio = item[0], item[1], item[2]
    meta = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
    return str(rid), label, audio, dict(meta)


class Engine:
    name = "motor-dsp"
    version = "v1"

    def __init__(self, cfg=_config, bench: bool = True):
        self.C = cfg
        self.T = Tables(cfg)
        self.dial_pos = int(cfg.DIAL_DEFAULT)      # backend may set it; only verdict.kind reads it
        self.provisional = True                    # every number is an example threshold (page: 예시 기준)
        self._cache = OrderedDict()                # rec id -> FrameTables (with a content key)
        self.ref = Reference()
        self.ref.nctx = NoiseCtx(None, cfg)
        self._layout_last = {}
        self._last = {}                            # rec id -> {"deg", "dir", "origin", ...} of the last analysis
        self.warnings = self.validate()
        for w in self.warnings:
            _log(f"WARN spec: {w}")
        self.bench = self._bench() if bench else {"live_ms": None, "analyse_ms": None}
        b = self.bench
        _log(f"{self.name} {self.version} · {cfg.SR} Hz · {cfg.ENG_NBANDS} bands + impact row · "
             f"segment {cfg.ENG_SEG_S:g} s · live p95 {self._fmt_ms(b['live_ms'])} · "
             f"features of a {cfg.REC_S + cfg.REC_PRE_S:g} s take {self._fmt_ms(b['analyse_ms'])} · "
             f"thresholds are examples (provisional)")
        if b["live_ms"] is not None and b["live_ms"] > cfg.LIVE_BUDGET_MS:
            _log(f"WARN live() p95 {b['live_ms']:.0f} ms > budget {cfg.LIVE_BUDGET_MS} ms - live bars may lag")

    @staticmethod
    def _fmt_ms(v):
        return "n/a" if v is None else f"{v:.0f} ms"

    # ════════════════════════════════════════════════════════════
    # 기준 (적용된 셋업)
    # ════════════════════════════════════════════════════════════
    def apply(self, noise, normals, faults) -> dict:
        """Build the APPLIED reference from the setup draft. Features are cached per recording id."""
        C = self.C
        try:
            x_noise = dsp.as_mono(noise) if noise is not None else None
            npf = noise_profile(x_noise, self.T, C) if x_noise is not None and len(x_noise) > 0 else None
            if npf is not None and not npf.ok:
                # 체크에 실패한 방 소음(무음 · 끊김 · 짧음 · 들쭉날쭉)은 기준으로 쓰지 않는다 — 소음을 안 잰 것과
                # 같다(r86 round 2 K6: 디지털 무음 −197 dBFS 가 기준이 되어 '방 소음보다 +176.9 dB' 가 떴다).
                # 셋업 카드에는 noise_info() 의 ok = false 로 그대로 보인다.
                _log(f"WARN room noise not used as the reference (check: {', '.join(npf.flags)}) - "
                     f"t0 and levels use each take's pre-roll")
                npf = None
            nctx = NoiseCtx(npf, C)
            nrecs = [r for r in (self._rec(it, "normal") for it in (normals or [])) if r is not None]
            frecs = [r for r in (self._rec(it, "fault") for it in (faults or [])) if r is not None]
            ref = build_reference(nctx, nrecs, frecs, self._layout_last, self.T, C)
            self.ref = ref
            if ref.layout:
                self._layout_last = dict(ref.layout)
            self._prune(keep={r.id for r in nrecs + frecs})
            return self._applied_info(nrecs)
        except Exception as e:                       # never let a bad recording kill the worker
            _log(f"WARN apply failed ({type(e).__name__}: {e}) - reference cleared")
            self.ref = Reference()
            self.ref.nctx = NoiseCtx(None, C)
            info = self._applied_info([])
            info["error"] = "apply_failed"
            return info

    def noise_info(self, noise) -> dict:
        try:
            return noise_profile(dsp.as_mono(noise), self.T, self.C).info()
        except Exception as e:
            _log(f"WARN noise_info failed ({type(e).__name__}: {e})")
            return {"level_db": None, "profile": [None] * int(self.C.ENG_NBANDS), "peaks": [], "ok": False}

    def check(self, audio) -> dict:
        """Recording checks only (cheap): {"ok", "flags"} — a normal that fails is not registered."""
        C = self.C
        try:
            x = dsp.as_mono(audio)
            fl = t0_levels(x, self.T, C)
            lite = SimpleNamespace(fl_db=fl, peak=float(np.max(np.abs(x))) if len(x) else 0.0,
                                   clip_runs=clip_runs(x, C.CHECK_CLIP_LEVEL, C.CHECK_CLIP_RUN))
            fs = self.T.fl_n / self.T.sr
            t0, mode, ref_db = find_t0(fl, fs, C.REC_PRE_S, self.ref.nctx.frame_db, C)
            nseg = max(0, int(math.floor((len(x) / self.T.sr - t0) / C.ENG_SEG_S + 1e-9)))
            flags = check_flags(lite, t0, mode, ref_db, nseg, fs, C)
            return {"ok": not flags, "flags": flags}
        except Exception as e:
            _log(f"WARN check failed ({type(e).__name__}: {e})")
            return {"ok": False, "flags": ["silent"]}

    # ════════════════════════════════════════════════════════════
    # 녹음 한 건 분석
    # ════════════════════════════════════════════════════════════
    def analyse(self, rec_id, label, audio, pre_s, role: str = "test", exclude_ids: tuple = ()) -> dict:
        """Result (ARCH §5). Never raises: an internal failure comes back as verdict hold 'error'."""
        try:
            return self._analyse(str(rec_id), label, audio, float(pre_s), role, tuple(exclude_ids or ()))
        except Exception as e:
            _log(f"WARN analyse failed for {rec_id} ({type(e).__name__}: {e}) - verdict held")
            return self._error_result(str(rec_id), label, audio, pre_s, role)

    def _analyse(self, rec_id, label, audio, pre_s, role, exclude_ids, variant=None, cache=True):
        C, T, ref = self.C, self.T, self.ref
        x = dsp.as_mono(audio)
        ft = self._frames(rec_id, x) if cache else frame_tables(x, T, C)
        rec = Rec(rec_id, label, role, ft, pre_s)
        if variant is None:
            prepare(rec, ref.nctx, T, C)
            align_to_reference(rec, ref, T, C)
        else:                                       # 감도 시연: 원래 녹음의 t0 · 정렬을 그대로 쓴다
            prepare(rec, ref.nctx, T, C)
            rec.t0, rec.mode, rec.align, rec.shift = variant["t0"], variant["mode"], variant["align"], \
                variant["shift"]
            rec.flags = list(variant["flags"])
            set_origin(rec, variant["origin"], ref.nctx, T, C)
        state = ref.state
        excl = set(str(e) for e in exclude_ids) | {rec_id}
        # 같은 모터의 사본을 빼라고 하면 그 모터를 대표하는 녹음도 뺀다(사본은 기준에 없고 대표만 있다, K3)
        excl |= {ref.dup_of[e] for e in list(excl) if e in ref.dup_of}
        n = ref.n_normal

        # ── 거리 · 점수 ────────────────────────────────────────
        D = istar = None
        S = 0
        elig = []
        if n >= 1 and ref.S:
            D, istar, S, elig = distance_to_normals(rec, ref, C, exclude=excl)
        S_common = int(min(rec.nseg, ref.S)) if ref.S else int(rec.nseg)

        # ── 판정 ──────────────────────────────────────────────
        verdict = self._verdict(rec, state, D, S, ref)
        s_val = verdict.pop("_s")

        # ── 5축 ───────────────────────────────────────────────
        summ = summarise(rec.seg, S_common)
        axes, z_self = self._axes(rec, summ, S_common, state, ref, elig)

        # ── 지도 ──────────────────────────────────────────────
        smap, self_deg, self_dir = self._map(rec, state, s_val, z_self, ref, variant, excl)

        # ── 차이 지도 · 상자 · 가장 닮은 것 ─────────────────────
        diff = box = None
        nearest = {"normal": None, "fault": None}
        if istar is not None:
            nearest["normal"] = ref.normals[istar].id
            Lrefs = [ref.normals[i].L for i in elig]
            diff, box = scoring.diff_map(rec.L, Lrefs, ref.normals[istar].L, T.edges, C.DIFF_MARGIN_DB,
                                         skip_first=(rec.mode != "quiet"))
        nearest["fault"] = self._nearest_fault(rec, ref, excl)

        # ── level ─────────────────────────────────────────────
        motor_db = self._motor_level(rec)
        over = (motor_db - ref.nctx.level_db) if (ref.nctx.level_db is not None and motor_db is not None) else None

        dur_total = len(x) / T.sr
        result = {
            "rec": {"id": rec_id, "label": rec.label, "role": role,
                    "dur_s": round(max(0.0, dur_total - pre_s), 2), "pre_s": round(pre_s, 3),
                    "t0_s": round(rec.origin, 3), "t0_mode": rec.mode, "align": rec.align,
                    "segs": int(rec.nseg), "check": rec.check()},
            "state": state,
            "verdict": verdict,
            "axes": axes,
            "map": smap,
            "diff": diff,
            "box": box,
            "nearest": nearest,
            "level": {"dbfs": scoring.rnd(motor_db, 1), "over_noise_db": scoring.rnd(over, 1)},
            "disp": self.display(x, pre_s),
        }
        if variant is None:
            el = set(elig)
            self._last[rec_id] = {"deg": self_deg, "dir": self_dir, "origin": rec.origin, "t0": rec.t0,
                                  "mode": rec.mode, "align": rec.align, "shift": rec.shift,
                                  "flags": list(rec.flags), "label": rec.label,
                                  # 이 녹음과 견주지 않은 정상(exclude_ids · 같은 모터) — 감도 시연 변형은
                                  # 소리가 바뀌어 '똑같은 녹음' 검사에 안 걸리므로 이 목록을 그대로 물려받는다
                                  "excl": sorted((excl - {rec_id}) | {nrm.id for i, nrm in enumerate(ref.normals)
                                                                     if i not in el})}
            while len(self._last) > 64:
                self._last.pop(next(iter(self._last)))
        return result

    def _verdict(self, rec, state, D, S, ref) -> dict:
        C = self.C
        hold = next((f for f in HOLD_ORDER if f in rec.flags), None)
        v = {"kind": "none", "hold": None, "s": None, "D": None, "U": None, "p": None,
             "far_ref": None, "far_ratio": None,
             "ring_in": {str(p): None for p in C.DIAL_POS}, "_s": None}
        if state in ("s1n", "s2"):
            # s1n · s2 는 U 가 있을 때만 열린다(build_reference) — 기준이 없는 경우는 여기 오지 않고
            # 'segments'(겹치는 구간이 짧다)로 잘못 보고되지 않는다. ref.U 검사는 방어용으로만 남긴다.
            if hold is None and (D is None or not ref.U or S < C.ENG_MIN_SEGS):
                hold = "segments"
            if hold is None and rec.align == "weak" and ref.align_ok_frac >= C.ALIGN_HOLD_OK_FRAC:
                hold = "align"
            if hold is not None:
                v.update(kind="hold", hold=hold)
                return v
            U = ref.U
            s = D / U
            dfin = [d for d in ref.d if d is not None]
            p = (1 + sum(1 for d in dfin if d >= D)) / (len(dfin) + 1)
            imax = int(np.argmax([d if d is not None else -1.0 for d in ref.d]))
            dmax = ref.d[imax]
            ring_in = {str(pos): bool(s <= float(C.DIAL_RINGS[pos])) for pos in C.DIAL_POS}
            pos = self.dial_pos if str(self.dial_pos) in ring_in else C.DIAL_DEFAULT
            v.update(kind="in" if ring_in[str(pos)] else "out", s=scoring.rnd(s, 3), D=scoring.rnd(D, 3),
                     U=scoring.rnd(U, 4), p=scoring.rnd(p, 3), far_ref=ref.normals[imax].label,
                     far_ratio=scoring.rnd(D / dmax, 2) if dmax else None, ring_in=ring_in, _s=s)
            return v
        v["kind"] = "locked" if state == "s1f" else "none"
        v["hold"] = hold
        return v

    # ── 5축 ───────────────────────────────────────────────────
    def _axes(self, rec, summ, S, state, ref, elig):
        C = self.C
        if state == "s1f":
            # 불량만: 가운데 · 퍼짐 · 띠를 오늘 녹음 전체(견본 + 이 녹음)로, 점선 밖 없음
            others = [f for f in ref.faults if f.id != rec.id]
            base_summ = [ref.summ[f.id] for f in others] + [summ]
            louds = [b["loud"] for b in base_summ if b["loud"] is not None]
            loud_c = float(np.median(louds)) if louds else None
            stats = {k: scoring.axis_stat([axis_value(b, k, loud_c) for b in base_summ], C.AXIS_FLOOR[k],
                                          C.AXIS_SIDE[k], C.AXIS_MARGIN_K, False) for k in AXES}
            ref_recs = others
            allow_out = False
        elif state in ("diff", "s1n", "s2"):
            loud_c = ref.loud_c
            stats = ref.stats
            ref_recs = ref.normals
            allow_out = state in ("s1n", "s2")       # 판정 상태 = 서로 다른 정상 모터 N_FOR_VERDICT 대 + U
        else:
            loud_c, stats, ref_recs, allow_out = None, {}, [], False
        aux = {"wobble": {"basis": "pitch"},
               "tone": {"hz": scoring.rnd(tone_hz(rec.st, rec.seg, S), 1)},
               "loud": {"mode": "delta" if loud_c is not None else "dbfs"},
               "sharp": self._sharp_aux(rec, ref, elig, S) if state in ("diff", "s1n", "s2")
               else {"band_hz": None, "delta_db": None},
               "perc": {"rep_hz": scoring.rnd(rep_hz(rec.st, S, self.T, C), 1)}}
        axes, z_self = [], []
        for k in AXES:
            val = axis_value(summ, k, loud_c)
            tr = rec.seg[k][:rec.nseg]
            if k == "loud" and loud_c is not None:
                tr = tr - loud_c
            refv = [axis_value(ref.summ.get(r.id, {}), k, loud_c) for r in ref_recs]
            st = stats.get(k) if stats else None
            obj = scoring.axis_object(k, val, aux[k], st, refv, list(tr), C.AXIS_SIDE[k], allow_out)
            axes.append(obj)
            z_self.append(scoring.axis_z(val, st) if val is not None else None)
        return axes, z_self

    def _sharp_aux(self, rec, ref, elig, S):
        """Band (Hz) that rose most against the normals above SHARP_SPLIT_HZ, and its mean ΔdB."""
        C, T = self.C, self.T
        if not elig or S <= 0:
            return {"band_hz": None, "delta_db": None}
        nb = T.nb
        R = np.median(np.stack([ref.normals[i].L[:S, :nb] for i in elig]), axis=0)
        dlt = np.median(rec.L[:S, :nb] - R, axis=0)
        centres = np.sqrt(T.edges[:-1] * T.edges[1:])
        hi = np.nonzero(centres >= C.SHARP_SPLIT_HZ)[0]
        if hi.size == 0:
            return {"band_hz": None, "delta_db": None}
        b = int(hi[np.argmax(dlt[hi])])
        if dlt[b] < C.SHARP_AUX_MIN_DB:
            return {"band_hz": None, "delta_db": None}
        lo_b = hi_b = b
        thr = C.SHARP_AUX_FRAC * dlt[b]
        while lo_b - 1 >= hi[0] and dlt[lo_b - 1] >= thr:
            lo_b -= 1
        while hi_b + 1 < nb and dlt[hi_b + 1] >= thr:
            hi_b += 1
        return {"band_hz": [int(round(T.edges[lo_b])), int(round(T.edges[hi_b + 1]))],
                "delta_db": round(float(np.mean(dlt[lo_b:hi_b + 1])), 1)}

    # ── 지도 ───────────────────────────────────────────────────
    def _map(self, rec, state, s, z_self, ref, variant, excl=()):
        C = self.C
        me = {"id": rec.id, "label": rec.label, "r": None, "deg": None, "dir": False, "x": None, "y": None}
        if state == "s0" or not (ref.normals or ref.faults):
            return {"mode": "empty", "rings": None, "points": [], "self": me, "pairs": None}, None, False
        if state in ("s1n", "s2"):
            deg, has = None, False
            if s is not None:
                if s > strict_ring(C):
                    nbr = scoring.neighbours(C.AXES, C.MAP_AXIS_DEG)
                    deg, has = scoring.polar_dir(z_self, ref.margin_z, C.AXES, C.MAP_AXIS_DEG, nbr,
                                                 C.MAP_TILT_MAX_DEG)
                if not has:
                    if variant is not None and variant.get("deg") is not None:
                        deg = variant["deg"]
                    else:
                        fixed = [p["deg"] for p in ref.points if not p["dir"] and p["deg"] is not None]
                        deg = scoring.gap_angle(fixed, C.MAP_SPREAD_START_DEG)
                me.update(r=scoring.rnd(s, 3), deg=scoring.rnd(deg, 1), dir=bool(has))
            # 닮은 쌍 · 다른 쌍은 범위 판정(정상 5대 이상)에서도 낸다 — 듣기 단추가 판정 상태로 넘어가며 사라지지 않게.
            # mds 와 같은 녹음(적용된 정상 · 견본 + 이 녹음) · 같은 거리(고정 척도 a0) · 같은 제외 규칙이다. 설명 층이라
            # 실패해도 판정은 그대로 나간다(쌍만 null). 감도 시연 변형은 쌍을 쓰지 않는다.
            pairs = None
            if variant is None:
                try:
                    recs = ref.normals + ref.faults
                    allr = recs if any(r.id == rec.id for r in recs) else recs + [rec]
                    pairs = self._pairs(allr, pair_matrix(allr, ref.a0, C), rec.id, excl)
                except Exception as e:
                    _log(f"WARN map pairs failed for {rec.id} ({type(e).__name__}: {e})")
            return ({"mode": "polar", "rings": map_rings(C), "points": [dict(p) for p in ref.points],
                     "self": me, "pairs": pairs}, deg, has)
        # mds (정상 1–4 · 불량만): 오늘 녹음끼리
        recs = ref.normals + ref.faults
        roles = ["normal"] * ref.n_normal + ["fault"] * ref.n_fault
        if any(r.id == rec.id for r in recs):
            lay = dict(ref.layout)
            allr = recs
        else:
            allr = recs + [rec]
        D = pair_matrix(allr, ref.a0, C)
        ids = [r.id for r in allr]
        if allr is not recs:
            lay = scoring.mds_layout(D, ids, [r.label for r in allr], ref.layout or self._layout_last)
        pts = [point(r, roles[i], x=lay[r.id][0], y=lay[r.id][1]) for i, r in enumerate(recs)]
        if rec.id in lay:
            me.update(x=scoring.rnd(lay[rec.id][0], 4), y=scoring.rnd(lay[rec.id][1], 4))
        return ({"mode": "mds", "rings": None, "points": pts, "self": me,
                 "pairs": self._pairs(allr, D, rec.id, excl)}, None, False)

    def _pairs(self, allr, D, rec_id, excl):
        """Most similar / most different pair among `allr` (applied recordings + this take) on the pairwise
        distance D. 같은 모터끼리는 짝짓지 않고, 이 녹음과 견주지 않은 녹음(exclude_ids · 같은 출처의 셋업 사본)도
        이 녹음과는 짝짓지 않는다 — 가장 닮은 견본(nearest)과 같은 약속(r86 round 2 P1-2b). mds · polar 공통."""
        ids = [r.id for r in allr]
        skip = same_motor_matrix(allr, self.C)
        if rec_id in ids:
            me_i = ids.index(rec_id)
            for j, rid in enumerate(ids):
                if j != me_i and rid in excl:
                    skip[me_i, j] = skip[j, me_i] = True
        return scoring.extreme_pairs(D, ids, skip)

    def _nearest_fault(self, rec, ref, excl):
        C = self.C
        cands = [f for f in ref.faults if f.id not in excl and not same_motor(rec, f, C)]
        if not cands:
            return None
        a = ref.a if ref.n_normal >= 1 else ref.a0
        qs = [q_recs(rec, f, a, C) for f in cands]
        qs = [q if math.isfinite(q) else math.inf for q in qs]
        if not qs or not math.isfinite(min(qs)):
            return None
        return cands[int(np.argmin(qs))].id

    def _motor_level(self, rec):
        """Energy level of the motor part (t0 onward), dBFS."""
        fl = rec.ft.fl_db
        i0 = int(rec.t0 / (self.T.fl_n / self.T.sr))
        seg = fl[i0:] if i0 < len(fl) else fl[-1:]
        if seg.size == 0:
            return None
        return float(10 * np.log10(np.mean(10.0 ** (seg / 10.0)) + dsp.EPS))

    # ════════════════════════════════════════════════════════════
    # 감도 시연 · 실시간 · 표시 · 듣기
    # ════════════════════════════════════════════════════════════
    def variants(self, rec_id, audio, pre_s) -> dict:
        """Sensitivity ladder (+3 / +6 / +10 dB into 3–7 kHz from segment 4) of the just-analysed recording."""
        C = self.C
        rec_id = str(rec_id)
        out = {"rec_id": rec_id, "ladder": []}
        try:
            if self.ref.state not in ("s1n", "s2"):
                return out
            last = self._last.get(rec_id)
            if last is None:
                self._analyse(rec_id, rec_id, audio, float(pre_s), "test", ())
                last = self._last[rec_id]
            # 원래 분석이 견주지 않은 정상(같은 파일의 기준 사본 등)은 변형에서도 뺀다 — 안 그러면 변형이
            # 자기 사본을 '가장 닮은 정상' 으로 골라 점수가 작아진다
            skip = (rec_id,) + tuple(last.get("excl") or ())
            for g in C.INJECT_DB:
                y = self.inject(audio, g, C.INJECT_BAND, C.INJECT_FROM_SEG, pre_s, origin_s=last["origin"])
                var = dict(last)
                r = self._analyse(f"{rec_id}+{g:g}dB", last["label"], y, float(pre_s), "test", skip,
                                  variant=var, cache=False)
                v = r["verdict"]
                me = r["map"]["self"]
                out["ladder"].append({"db": float(g), "s": v["s"], "deg": me["deg"], "dir": me["dir"],
                                      "in": v["ring_in"], "axes": r["axes"], "diff": r["diff"],
                                      "box": r["box"], "disp": r["disp"]})
        except Exception as e:
            _log(f"WARN variants failed for {rec_id} ({type(e).__name__}: {e})")
        return out

    def live(self, x_1s) -> dict:
        """Five axis values of the last second (no map point, no 'out'). Target < 30 ms."""
        C = self.C
        out = {"values": [None] * 5, "valid": [False] * 5, "z": [None] * 5}
        try:
            x = dsp.as_mono(x_1s)
            if len(x) < self.T.n5 or float(np.max(np.abs(x))) < C.CHECK_SILENT:
                return out
            ft = frame_tables(x, self.T, C, use_hpss=False)
            st = seg_table(ft, 0.0, self.T, C, nseg=1)
            seg = axis_segments(st, self.ref.nctx.pa, C)
            ref = self.ref
            stats = ref.live_stats if ref.state != "s0" else {}
            for i, k in enumerate(AXES):
                v = float(seg[k][0]) if np.isfinite(seg[k][0]) else None
                if v is not None and k == "loud" and ref.loud_c is not None:
                    v -= ref.loud_c
                out["values"][i] = scoring.rnd(v, scoring.ROUND[k])
                out["valid"][i] = v is not None
                out["z"][i] = scoring.rnd(scoring.axis_z(v, stats.get(k)) if v is not None else None, 2)
        except Exception as e:
            _log(f"WARN live failed ({type(e).__name__}: {e})")
        return out

    def display(self, audio, pre_s) -> dict:
        return _display.disp_bundle(dsp.as_mono(audio), float(pre_s))

    def ab_audio(self, a, b, band=None, start_s=None) -> np.ndarray:
        """A 1.5 s · B 1.5 s · A · B — same stretch after each recording's own t0, optionally band-passed."""
        C, T = self.C, self.T
        sr = T.sr
        a = dsp.as_mono(a)
        b = dsp.as_mono(b)
        part = int(round(C.AB_PART_S * sr))
        fs = T.fl_n / sr
        nf = self.ref.nctx.frame_db
        t0a = find_t0(t0_levels(a, T, C), fs, C.REC_PRE_S, nf, C)[0]
        t0b = find_t0(t0_levels(b, T, C), fs, C.REC_PRE_S, nf, C)[0]
        ia, ib = int(t0a * sr), int(t0b * sr)
        common = max(0, min(len(a) - ia, len(b) - ib))
        off = int(round(start_s * sr)) if start_s is not None else max(0, (common - part) // 2)
        pad = int(round(C.AB_PAD_S * sr))

        def cut(x, i0):
            s0 = i0 + off
            lo, hi = max(0, s0 - pad), min(len(x), s0 + part + pad)
            seg = x[lo:hi]
            if band is not None and len(seg) > 64:
                seg = dsp.bandpass_zero_phase(seg, band[0], band[1], sr, C.AB_BP_ORDER)
            seg = seg[s0 - lo:s0 - lo + part] if s0 >= lo else seg[:part]
            if len(seg) < part:
                seg = np.pad(seg, (0, part - len(seg)))
            return dsp.fade(seg, int(round(C.AB_FADE_S * sr)))

        pa, pb = cut(a, ia), cut(b, ib)
        return np.concatenate([pa, pb] * int(C.AB_REPEAT)).astype(np.float32)

    def inject(self, audio, gain_db, band=None, from_seg=None, pre_s=None, origin_s=None,
               rec_id=None) -> np.ndarray:
        """Raise `band` by gain_db from segment `from_seg` on (FFT band gain, raised-cosine crossfade).
        Samples before that point are returned unchanged (bit-exact).
        Origin: origin_s if given; else, with rec_id, the origin its last analysis scored with (t0 + the
        fine-alignment shift — the WAV then matches the scored variant); else t0 found again."""
        C, T = self.C, self.T
        band = tuple(band) if band is not None else tuple(C.INJECT_BAND)
        from_seg = int(from_seg) if from_seg is not None else int(C.INJECT_FROM_SEG)
        pre_s = float(pre_s) if pre_s is not None else float(C.REC_PRE_S)
        x = dsp.as_mono(audio)
        if origin_s is None and rec_id is not None:
            last = self._last.get(str(rec_id))
            if last is not None and last.get("origin") is not None:
                origin_s = float(last["origin"])
        if origin_s is None:
            origin_s = find_t0(t0_levels(x, T, C), T.fl_n / T.sr, pre_s, self.ref.nctx.frame_db, C)[0]
        i0 = int(round((origin_s + (from_seg - 1) * C.ENG_SEG_S) * T.sr))
        return dsp.band_gain(x, T.sr, gain_db, band, i0, int(round(C.INJECT_XFADE_S * T.sr)),
                             C.INJECT_TAPER_HZ)

    # ════════════════════════════════════════════════════════════
    # 내부
    # ════════════════════════════════════════════════════════════
    def _rec(self, item, role):
        try:
            rid, label, audio, meta = _unpack(item)
            x = dsp.as_mono(audio)
            if len(x) == 0:
                raise ValueError("empty audio")
            ft = self._frames(rid, x)
            pre_s = float(meta.get("pre_s", self.C.REC_PRE_S))
            return Rec(rid, label, role, ft, pre_s, meta)
        except Exception as e:
            _log(f"WARN skipped a {role} recording ({type(e).__name__}: {e})")
            return None

    def _frames(self, rid, x):
        """Frame tables cached by recording id (+ a cheap content key, so a reused id is recomputed)."""
        step = max(1, len(x) // 4096)
        key = (len(x), hashlib.blake2b(np.ascontiguousarray(x[::step]).tobytes(), digest_size=8).hexdigest())
        hit = self._cache.get(rid)
        if hit is not None and hit.key == key:
            self._cache.move_to_end(rid)
            return hit
        ft = frame_tables(x, self.T, self.C)
        ft.key = key
        self._cache[rid] = ft
        self._cache.move_to_end(rid)
        while len(self._cache) > int(self.C.ENG_CACHE_MAX):
            self._cache.popitem(last=False)
        return ft

    def _prune(self, keep: set):
        """Drop cached tables of recordings that left the setup, beyond the recent-use window."""
        extra = [k for k in self._cache if k not in keep]
        for k in extra[:-int(self.C.ENG_CACHE_RECENT)] if len(extra) > self.C.ENG_CACHE_RECENT else []:
            self._cache.pop(k, None)

    def _applied_info(self, nrecs) -> dict:
        C, ref = self.C, self.ref
        idx = {r.id: i for i, r in enumerate(ref.normals)}
        normals = []
        for r in nrecs:
            # used = 기준 계산에 들어간 정상. 안 쓴 정상: 녹음 체크 실패(정렬 뒤 구간 부족 = 'segments' 포함)는
            # check.ok = false, 같은 모터의 사본은 체크는 그대로 · dup_of = 그 모터를 대표하는 녹음 id
            if r.id in idx:
                i = idx[r.id]
                normals.append({"id": r.id, "label": r.label, "s": scoring.rnd(ref.s_norm[i], 3),
                                "check": r.check(), "used": True, "box": ref.boxes.get(r.id), "dup_of": None})
            else:
                normals.append({"id": r.id, "label": r.label, "s": None, "check": r.check(),
                                "used": False, "box": None, "dup_of": ref.dup_of.get(r.id)})
        # used = 점수를 매긴 견본. 검사였다면 보류됐을 견본은 s = null · used = false · reason = 그 보류 이름
        # (silent · clip · short · quiet · segments · align) — 듣기용으로만 남는다
        s_use = {f.id: s for f, s in zip(ref.faults, ref.s_fault)}
        faults = []
        for f in ref.faults_all:
            why = ref.fault_reason.get(f.id)
            faults.append({"id": f.id, "label": f.label, "s": scoring.rnd(s_use.get(f.id), 3) if why is None else None,
                           "stored": bool(f.stored), "check": f.check(), "used": why is None, "reason": why})
        noise = None
        if ref.nctx is not None and ref.nctx.npf is not None:
            noise = ref.nctx.npf.info()
            lv = [self._motor_level(r) for r in ref.normals]
            overs = [v - ref.nctx.level_db for v in lv if v is not None and ref.nctx.level_db is not None]
            noise["over_db"] = scoring.rnd(float(np.median(overs)), 1) if overs else None
        mode = "empty"
        if ref.state in ("s1n", "s2"):
            mode = "polar"
        elif ref.state in ("diff", "s1f"):
            mode = "mds"
        # 닮은 쌍 · 다른 쌍 — 적용된 녹음끼리. 범위 판정(polar)에서도 낸다(analyse 의 지도와 같은 규칙).
        # 설명 층이다: 여기서 실패해도 적용(기준 · 판정)은 그대로 두고 쌍만 비운다.
        pairs = None
        if mode in ("mds", "polar"):
            try:
                recs = ref.normals + ref.faults
                pairs = scoring.extreme_pairs(pair_matrix(recs, ref.a0, C), [r.id for r in recs],
                                              same_motor_matrix(recs, C))
            except Exception as e:
                _log(f"WARN applied map pairs failed ({type(e).__name__}: {e})")
        # n_normal = 기준에 쓴 정상 녹음 수(모터마다 하나), n_motor = 그중 서로 다른 모터 수(판정 문턱은 n_motor 로
        # 연다), n_fault = 쓸 수 있는 견본 수(상태 s1f · s2 를 이것으로 정한다)
        return {"state": ref.state, "n_normal": ref.n_normal, "n_motor": int(ref.n_motor),
                "n_fault": ref.n_fault, "noise": noise,
                "normals": normals, "faults": faults, "proposal": dict(ref.proposal),
                "map": {"mode": mode, "rings": map_rings(C) if mode == "polar" else None,
                        "points": [dict(p) for p in ref.points], "pairs": pairs}}

    def _error_result(self, rec_id, label, audio, pre_s, role) -> dict:
        C = self.C
        try:
            disp = self.display(audio, pre_s)
        except Exception:
            disp = None
        try:
            dur = round(max(0.0, len(dsp.as_mono(audio)) / C.SR - float(pre_s)), 2)
        except Exception:
            dur = None
        axes = [scoring.axis_object(k, None, {}, None, [], [], C.AXIS_SIDE[k], False) for k in AXES]
        return {"rec": {"id": rec_id, "label": str(label) if label is not None else rec_id, "role": role,
                        "dur_s": dur, "pre_s": scoring.rnd(pre_s, 3), "t0_s": None, "t0_mode": "head",
                        "align": "none", "segs": 0, "check": {"ok": False, "flags": []}},
                "state": self.ref.state,
                "verdict": {"kind": "hold", "hold": "error", "s": None, "D": None, "U": None, "p": None,
                            "far_ref": None, "far_ratio": None,
                            "ring_in": {str(p): None for p in C.DIAL_POS}},
                "axes": axes,
                "map": {"mode": "empty", "rings": None, "points": [],
                        "self": {"id": rec_id, "label": str(label) if label is not None else rec_id,
                                 "r": None, "deg": None, "dir": False, "x": None, "y": None},
                        "pairs": None},
                "diff": None, "box": None, "nearest": {"normal": None, "fault": None},
                "level": {"dbfs": None, "over_noise_db": None}, "disp": disp}

    # ════════════════════════════════════════════════════════════
    # 시작 검사 · 속도
    # ════════════════════════════════════════════════════════════
    def validate(self) -> list:
        """Fatal mismatches raise (the consequence is in the message); minor ones come back as warnings."""
        C, T = self.C, self.T
        warn = []
        if tuple(C.AXES) != AXES:
            raise RuntimeError(f"config AXES {tuple(C.AXES)} != engine order {AXES} - the page draws axes by position")
        for name in ("AXIS_FLOOR", "AXIS_SIDE", "MAP_AXIS_DEG"):
            d = getattr(C, name)
            miss = [k for k in AXES if k not in d]
            if miss:
                raise RuntimeError(f"config {name} lacks {miss} - axis statistics / map direction undefined")
        if C.ENG_FMAX > C.SR / 2:
            raise RuntimeError("ENG_FMAX above Nyquist - band table would read empty bins")
        seg_n = C.ENG_SEG_S * C.SR
        if C.ENG_NFFT > seg_n or C.F0_NFFT > seg_n:
            raise RuntimeError("an analysis FFT is longer than one segment - segments would share frames")
        r = C.DIAL_RINGS
        if not (r[1] < r[0] < r[-1]):
            raise RuntimeError("DIAL_RINGS must grow strict < normal < loose - verdict direction would flip")
        if not (C.ENG_FMIN <= C.INJECT_BAND[0] < C.INJECT_BAND[1] <= C.ENG_FMAX):
            warn.append("INJECT_BAND outside the band table")
        if hasattr(C, "TRIG_WEIGHTING") and str(C.TRIG_WEIGHTING).upper() != str(C.T0_WEIGHTING).upper():
            warn.append("T0_WEIGHTING differs from TRIG_WEIGHTING - capture head and analysis t0 may disagree")
        if hasattr(C, "TRIG_FRAME_S") and abs(C.TRIG_FRAME_S - C.T0_FRAME_S) > 1e-9:
            warn.append("T0_FRAME_S differs from TRIG_FRAME_S - capture head and analysis t0 may disagree")
        if int(getattr(C, "TONE_NFFT", C.F0_NFFT)) != int(C.F0_NFFT):
            warn.append("TONE_NFFT differs from F0_NFFT - the tone axis uses the F0 STFT (F0_NFFT)")
        empty = T.empty_bands()
        if empty:
            warn.append(f"bands {empty} hold no FFT bin (nearest bin used)")
        # known answers on generated signals
        sr = C.SR
        t = np.arange(int(2 * sr)) / sr
        sine = (10 ** (-20 / 20) * np.sin(2 * np.pi * 1000.0 * t)).astype(np.float32)
        X = dsp.stft(sine, T.n4, T.h4, T.w4)
        pb = np.mean(((X.real ** 2 + X.imag ** 2) * T.ps4) @ T.M4, axis=0)
        b = int(np.searchsorted(T.edges, 1000.0) - 1)
        lvl = float(dsp.db(pb[b]))
        if abs(lvl + 20.0) > 1.5:
            raise RuntimeError(f"band level self-check: a -20 dBFS 1 kHz tone reads {lvl:.1f} dB - levels mis-scaled")
        rng = np.random.default_rng(0)
        wn = (0.05 * rng.standard_normal(int(6 * sr))).astype(np.float32)
        inj = dsp.band_gain(wn, sr, 6.0, C.INJECT_BAND, 0, 1, C.INJECT_TAPER_HZ)
        X0 = dsp.stft(wn, T.n4, T.h4, T.w4)
        X1 = dsp.stft(inj, T.n4, T.h4, T.w4)
        p0 = np.mean(((X0.real ** 2 + X0.imag ** 2) * T.ps4) @ T.M4, axis=0)
        p1 = np.mean(((X1.real ** 2 + X1.imag ** 2) * T.ps4) @ T.M4, axis=0)
        cen = np.sqrt(T.edges[:-1] * T.edges[1:])
        inb = (T.edges[:-1] >= C.INJECT_BAND[0]) & (T.edges[1:] <= C.INJECT_BAND[1])
        if inb.any():
            g = float(np.mean(dsp.db(p1[inb]) - dsp.db(p0[inb])))
            if abs(g - 6.0) > 1.0:
                raise RuntimeError(f"injection self-check: +6 dB reads {g:+.1f} dB - sensitivity demo would lie")
        L = np.zeros((6, T.nb + 1))
        if scoring.q_pair(L, L, scoring.fixed_scale(T.nb + 1, 1, 1), 0.5, 3, 5) != 0.0:
            raise RuntimeError("distance self-check: identical tables are not at distance 0")
        del cen
        return warn

    def _bench(self) -> dict:
        """Startup timing on a generated motor-like buffer (also warms numpy / scipy)."""
        C = self.C
        sr = C.SR
        rng = np.random.default_rng(1)
        n = int((C.REC_S + C.REC_PRE_S) * sr)
        t = np.arange(n) / sr
        f0 = 30.0 + 2.0 * np.floor(t)
        ph = 2 * np.pi * np.cumsum(f0) / sr
        x = sum(0.1 / h * np.sin(h * ph) for h in range(1, 9)) + 0.01 * rng.standard_normal(n)
        x[: int(C.REC_PRE_S * sr)] *= 0.01
        x = x.astype(np.float32)
        t0 = time.perf_counter()
        frame_tables(x, self.T, C)
        t_an = (time.perf_counter() - t0) * 1e3
        x1 = x[-sr:]
        ts = []
        for i in range(6):
            t0 = time.perf_counter()
            self.live(x1)
            if i:
                ts.append((time.perf_counter() - t0) * 1e3)
        return {"live_ms": float(np.percentile(ts, 95)), "analyse_ms": float(t_an)}

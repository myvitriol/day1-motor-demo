"""Motor sound engine v2 — the one object the backend talks to (V2_SPEC §9 · §17).

정속으로 도는 모터. 녹음(take)을 10초 단위(window, 2.5초 간격)로 자르고, 단위마다 band-61 · 5축 · ECHO embedding 을
낸다. 판정 통계량은 하나다: T = rms(G_emb, G_band) (embedding 이 없으면 G_band). threshold = 여유 m × (기준 단위들의
nested LOO 값 중 최댓값) — 기준 단위는 한 대 기준(scene S)이면 그 모터의 겹치지 않는 10초들, 여러 대 기준(scene M)이면
모터들이다. 소리 5축 · 차이 지도 · 지도 방향은 설명이다(판정에 들어가지 않는다).
화면에 내는 값은 전부 같은 뜻의 배수다: r = T ÷ '기준에서 가장 벗어난 단위'의 T, r_emb · r_band 도 부분마다 같은 방식.
학습 없음: 셋업에서 적용한 정상 녹음이 그대로 그날의 기준이다. 불량 녹음은 견본으로만 쓴다.

지키는 규칙(v1 에서 이어 온 것):
  · 시작할 때 검사하고(어긋나면 여기서 죽는다 — 조용히 틀린 화면보다 낫다) 속도를 재서 알린다.
  · apply() · window() · finish() · analyse() 는 예외를 밖으로 던지지 않는다(보류 또는 error 모양의 결과).
  · 모든 호출은 엔진 worker 스레드 하나에서 온다(backend 가 보장) — 잠금이 없다.
  · dial 은 비교값만 바꾼다(다시 계산하지 않는다): ring_in 에 세 자리 결과를 다 넣어 준다.
  · 돌려주는 것은 전부 strict JSON 으로 쓸 수 있다(NaN · inf → null, numpy 값 → python 값).
"""
import math
import time
from collections import OrderedDict

import numpy as np

from .. import config as _config
from .. import display as _display
from . import dsp, scoring
from .embed import Embedder
from .features import AXES, Tables, axis_segments, frame_tables, seg_table
from .reference import (NoiseCtx, Reference, TakeScore, axis_value, make_take, noise_profile, pair_distance,
                        point, take_axes, _nanmedian)
from .windows import (WinStore, audio_ids, block_every, compute_window, holds, hop_n, n_blocks, n_windows, no_sound, same_sound,
                      sha_of, win_n)


def _log(msg: str):
    print(f"[engine] {msg}", flush=True)


def _unpack(item):
    """Take = (id, label, audio, meta) — also accepts a dict with the same keys."""
    if isinstance(item, dict):
        return (str(item.get("id")), item.get("label"), item.get("audio"), dict(item.get("meta") or {}))
    tid, label, audio = item[0], item[1], item[2]
    meta = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
    return str(tid), label, audio, dict(meta)


def _clean(o):
    """Strict-JSON types only: numpy scalars / arrays -> python, NaN / inf -> None, tuples -> lists."""
    if o is None or isinstance(o, (str, bool)):
        return o
    if isinstance(o, (int, np.integer)) and not isinstance(o, (bool, np.bool_)):
        return int(o)
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (float, np.floating)):
        v = float(o)
        return v if math.isfinite(v) else None
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return [_clean(v) for v in o.tolist()]
    return str(o)


class Engine:
    name = "motor-win"

    def __init__(self, cfg=_config, bench: bool = True):
        self.C = cfg
        self.version = str(getattr(cfg, "ENGINE_VERSION", "v2"))
        self.T = Tables(cfg)
        self.dial_pos = int(cfg.DIAL_DEFAULT)      # backend may set it; only verdict.kind / n_in / n_out read it
        self.provisional = True                    # every number is an example threshold (page: 예시 기준)
        self.warnings = self.validate()
        for w in self.warnings:
            _log(f"WARN spec: {w}")
        if str(cfg.COMBINE) == "band":
            self.emb = None
            self.embedding = False
            self.embedding_note = "COMBINE = band (the embedding is not part of the statistic)"
            _log(f"embedding off: {self.embedding_note}")
        else:
            self.emb = Embedder(cfg, _log)
            self.embedding = bool(self.emb.ok)     # False -> T = G_band, everything else identical
            self.embedding_note = self.emb.note
        self.store = WinStore(cfg, self.T, _log)
        self.ref = Reference(cfg, self.T, NoiseCtx(None, cfg), self.embedding, _log)
        self._noise_info = None
        self._layout_last = {}
        self._live = OrderedDict()                 # take id -> {window idx: Win} (live windows, reused by finish)
        self._last = OrderedDict()                 # take id -> how it was last analysed (variants reuse it)
        self.bench = self._bench() if bench else {"live_ms": None, "window_ms": None, "embed_ms": None}
        b = self.bench
        emb = (f"{cfg.EMB_MODEL} {cfg.EMB_VARIANT} @ {cfg.EMB_SR} Hz ({self.emb.dim} dims, "
               f"{self._fmt_ms(b['embed_ms'])} per window)") if self.embedding else "off"
        _log(f"{self.name} {self.version} · {cfg.SR} Hz · window {cfg.ANA_WIN_S:g} s every {cfg.ANA_HOP_S:g} s · "
             f"band-61 + five axes {self._fmt_ms(b['window_ms'])} per window · embedding {emb} · "
             f"live p95 {self._fmt_ms(b['live_ms'])} · statistic {cfg.COMBINE if self.embedding else 'band'} · "
             f"margins are examples (provisional)")
        if b["live_ms"] is not None and b["live_ms"] > cfg.LIVE_BUDGET_MS:
            _log(f"WARN live() p95 {b['live_ms']:.0f} ms > budget {cfg.LIVE_BUDGET_MS} ms - live bars may lag")
        if b["window_ms"] is not None:
            tot = (b["window_ms"] + (b["embed_ms"] or 0.0)) / 1e3
            if tot > cfg.WINDOW_BUDGET_S:
                _log(f"WARN one window takes {tot:.2f} s > budget {cfg.WINDOW_BUDGET_S} s - the live verdict may lag")

    @staticmethod
    def _fmt_ms(v):
        return "n/a" if v is None else f"{v:.0f} ms"

    def info(self) -> dict:
        """What the hello message says about the engine."""
        C = self.C
        return _clean({
            "name": self.name, "version": self.version,
            "embedding": bool(self.embedding), "embedding_note": self.embedding_note,
            "emb_model": f"{C.EMB_MODEL}/{C.EMB_VARIANT}" if self.embedding else None,
            "combine": str(C.COMBINE) if self.embedding else "band",
            "parts": list(scoring.parts_in_use(C.COMBINE, self.embedding)),
            "window_s": float(C.ANA_WIN_S), "hop_s": float(C.ANA_HOP_S), "block_every": block_every(C),
            "base_min_blocks": int(C.BASE_MIN_BLOCKS), "n_for_verdict": int(C.N_FOR_VERDICT),
            "verdict_from_s": float(C.ANA_WIN_S) + block_every(C) * float(C.ANA_HOP_S),   # first two windows apart
            "max_s": float(C.ANA_MAX_S), "take_min_valid": int(C.TAKE_MIN_VALID),
            "margins": {str(p): float(C.RANK_MARGIN[p]) for p in C.DIAL_POS},
            "inject": {"band": list(C.INJECT_BAND), "db": list(C.INJECT_DB)},
            "provisional": bool(self.provisional), "bench": dict(self.bench),
        })

    # ════════════════════════════════════════════════════════════
    # 단위 · 녹음
    # ════════════════════════════════════════════════════════════
    def _window(self, xw: np.ndarray, need_emb: bool, cached=None, disk: bool = True):
        """Window record of exactly one window of samples: memory -> disk -> compute (+ embedding when needed)."""
        sha = sha_of(xw)
        w = cached if (cached is not None and cached.sha == sha) else self.store.get(sha)
        new = False
        if w is None:
            held = holds(xw)
            w = compute_window(xw, self.T, self.C, held)
            w.sha = sha
            w.ids, w.ids_n = audio_ids(xw, sha, held)
            new = True
        if need_emb and (w.emb is None or w.emb_sig != self.emb.sig or w.emb.size != self.emb.dim):
            w.emb = w.emb_sig = w._unit = None       # another model's vector must not stay when the new one fails
            v = self.emb.embed(xw)
            if v is not None:
                w.emb, w.emb_sig = v, self.emb.sig
                new = True
        if new:
            self.store.put(w, disk=disk)
        return w

    def _take(self, tid, label, x, meta, role, nctx, need_emb=None, live=None, disk: bool = True):
        """Take object of a whole recording: window k = samples [k·HOP, k·HOP + WIN)."""
        C = self.C
        need_emb = self.embedding if need_emb is None else bool(need_emb)
        n = min(len(x), self._max_n())
        if n < len(x):
            _log(f"WARN take {tid}: only the first {C.ANA_MAX_S:g} s are analysed ({len(x) / C.SR:.0f} s given)")
        W, H = win_n(C), hop_n(C)
        nw = n_windows(n, C)
        wins = [self._window(x[k * H:k * H + W], need_emb, (live or {}).get(k), disk) for k in range(nw)]
        return make_take(tid, label, role, meta, n, wins, range(nw), nctx, self.T, C, need_emb)

    def _max_n(self) -> int:
        """Samples of a take the engine looks at — the same limit live, at the end, in the setup and on the display."""
        return int(float(self.C.ANA_MAX_S) * int(self.C.SR))

    def _take_item(self, item, role, nctx):
        """One recording of the setup. A recording that cannot be processed is not used, and it says so: it stays in the
        applied info as a row with the flag "error" (like one that fails its check), so nobody has to count motors."""
        tid, label, audio, meta = _unpack(item)
        meta.setdefault("role", role)
        try:
            return self._take(tid, label, dsp.as_mono(audio), meta, role, nctx)
        except Exception as e:
            _log(f"WARN {role} recording {tid} cannot be processed ({type(e).__name__}: {e}) - it is not used")
            tk = make_take(tid, label, role, {"role": role}, 0, [], [], nctx, self.T, self.C, False)
            tk.check = {"ok": False, "flags": ["error"], "n_win": 0, "n_valid": 0, "counts": {}}
            return tk

    def _live_take(self, take_id: str, idx: int) -> dict:
        d = self._live.get(take_id)
        if d is None or idx == 0:
            d = {}
            self._live[take_id] = d
        self._live.move_to_end(take_id)
        while len(self._live) > int(self.C.TAKE_MEM_MAX):
            self._live.popitem(last=False)
        return d

    def _meta_of(self, take_id: str, meta):
        """meta given by the caller, else the meta the take was applied with (motor · original sample rate)."""
        if meta:
            return dict(meta)
        for tk in list(self.ref.normals) + list(self.ref.samples):
            if tk.id == take_id:
                return dict(tk.meta)
        return {}

    # ════════════════════════════════════════════════════════════
    # 기준 (적용된 셋업)
    # ════════════════════════════════════════════════════════════
    def apply(self, noise, normals, samples) -> dict:
        """Build the APPLIED reference. takes = (id, label, audio, meta{motor, role, sr_orig, dur_s}).
        A single recording that cannot be processed is left out and marked (row with reason "error"). When building the
        reference itself fails, the previous one stays in force and the returned info describes that one, with
        "error": "apply_failed"."""
        C = self.C
        before = (self.ref, self._noise_info)
        try:
            x_noise = dsp.as_mono(noise) if noise is not None else None
            npf = noise_profile(x_noise, self.T, C) if x_noise is not None and len(x_noise) > 0 else None
            ninfo = None
            if npf is not None:
                ninfo = dict(npf.info(), used=bool(npf.ok))
                if not npf.ok:
                    # 체크에 실패한 방 소음(무음 · 끊김 · 짧음 · 들쭉날쭉)은 기준으로 쓰지 않는다 — 소음을 안 잰 것과 같다
                    _log(f"WARN room noise not used as the reference (check: {', '.join(npf.flags)})")
                    npf = None
            nctx = NoiseCtx(npf, C)
            nt = [self._take_item(it, "normal", nctx) for it in (normals or [])]
            st = [self._take_item(it, "sample", nctx) for it in (samples or [])]
            self.ref = Reference(C, self.T, nctx, self.embedding, _log).build(nt, st, self._layout_last)
            self._noise_info = ninfo
            info = _clean(self._applied_info())
            if self.ref.layout:
                self._layout_last = dict(self.ref.layout)
            return info
        except Exception as e:                       # never let a bad recording kill the worker
            _log(f"WARN apply failed ({type(e).__name__}: {e}) - the previous reference stays in force")
            self.ref, self._noise_info = before
            info = self._applied_info()
            info["error"] = "apply_failed"
            return _clean(info)

    def _take_row(self, tk, used: bool, T=None, r=None) -> dict:
        nbv = self._n_block_valid(tk)
        return {"id": tk.id, "label": tk.label, "motor": None if tk.motor is None else str(tk.motor),
                "dur_s": round(tk.dur_s, 2), "n_win": int(tk.n_win), "n_block": int(tk.n_block),
                "n_valid": int(tk.ok.sum()), "n_block_valid": nbv,
                "used": bool(used), "check": self._pub_check(tk), "reason": self.ref.reason.get(tk.id),
                "T": scoring.rnd(T, 4), "r": scoring.rnd(r, 3)}

    @staticmethod
    def _n_block_valid(tk) -> int:
        """Usable windows of the take that share no sound (as many as fit)."""
        return len(tk.apart())

    @staticmethod
    def _pub_check(tk) -> dict:
        c = tk.check
        return {"ok": bool(c["ok"]), "flags": list(c["flags"]), "n_win": int(c["n_win"]),
                "n_valid": int(c["n_valid"]), "counts": dict(c["counts"])}

    def _applied_info(self) -> dict:
        C, ref = self.C, self.ref
        pos_of = {t.id: i for i, t in enumerate(ref.used)}
        normals = []
        for tk in ref.normals:
            used = tk.id in pos_of
            T_take = r = None
            if used and ref.verdict:
                sc = ref.score_take(tk)              # a reference take gets its unit's nested LOO value
                T_take, r = sc.T_take, sc.r_take
            row = self._take_row(tk, used, T_take, r)
            row["motor_no"] = int(ref.take_motor[pos_of[tk.id]]) + 1 if used else None
            row["dup_of"] = ref.dup_of.get(tk.id)
            normals.append(row)
        usable = {t.id for t in ref.usable}
        samples = []
        for tk in ref.samples:
            sc = ref.sample_score.get(tk.id)
            row = self._take_row(tk, tk.id in usable, sc.T_take if sc else None, sc.r_take if sc else None)
            row["ring_in"] = ({str(p): bool(sc.r_take <= float(C.RANK_MARGIN[p])) for p in C.DIAL_POS}
                              if sc is not None else {str(p): None for p in C.DIAL_POS})
            samples.append(row)
        noise = None
        if self._noise_info is not None:
            noise = dict(self._noise_info)
            lv = [t.level_db for t in ref.used if t.level_db is not None]
            noise["over_db"] = (scoring.rnd(float(np.median(lv)) - ref.nctx.level_db, 1)
                                if (lv and ref.nctx.level_db is not None) else None)
        mode = "polar" if ref.verdict else ("mds" if ref.points else "empty")
        nest = ref.nest if ref.verdict else None
        return {"state": ref.state, "scene": ref.scene, "has_samples": bool(ref.usable),
                "embedding": bool(self.embedding),
                "n_motor": int(ref.n_motor), "n_take": len(ref.used), "n_win": int(ref.N),
                "n_block": int(ref.n_block), "n_sample": len(ref.usable),
                "unit": ("block" if ref.scene == "S" else "motor") if ref.verdict else None,
                "n_unit": int(ref.K) if ref.verdict else None,
                "thr": scoring.rnd(nest.thr, 4) if nest else None,
                "U": {p: scoring.rnd(nest.U0.get(p), 6) for p in ("emb", "band")} if nest else None,
                "floored": bool(nest.floored) if nest else False,
                "outlier": dict(ref.outlier) if ref.outlier else None,
                "margins": ref.rings(), "axes": self._reference_axes(),
                "noise": noise, "normals": normals, "samples": samples, "proposal": dict(ref.proposal),
                "map": {"mode": mode, "rings": ref.rings() if mode == "polar" else None,
                        "points": [dict(p) for p in ref.points], "pairs": ref.pairs}}

    def _reference_axes(self):
        """The five axes of the applied reference alone (centre, spread, band, edge, reference values; no test value),
        so a page can draw them before the first take. None without a reference."""
        C, ref = self.C, self.ref
        if not ref.stats:
            return None
        refv = self._axis_refs()
        out = []
        for i, k in enumerate(AXES):
            refs = [axis_value(v, k, ref.loud_c) for v in refv[:, i]]
            aux = {"mode": "delta" if ref.loud_c is not None else "dbfs"} if k == "loud" else {}
            out.append(scoring.axis_object(k, None, aux, ref.stats.get(k), refs, [], C.AXIS_SIDE[k], False))
        return out

    def _axis_refs(self, skip: str = None) -> np.ndarray:
        """Raw axis values of the units the bands are made of: blocks or motors, or (faults only) the samples
        (skip = id of the sample that is being looked at)."""
        ref = self.ref
        if ref.N:
            return ref.unit_axes
        rows = [take_axes(t) for t in ref.usable if t.id != skip]
        return np.stack(rows) if rows else np.zeros((0, len(AXES)))

    def noise_info(self, noise) -> dict:
        try:
            return _clean(noise_profile(dsp.as_mono(noise), self.T, self.C).info())
        except Exception as e:
            _log(f"WARN noise_info failed ({type(e).__name__}: {e})")
            return {"level_db": None, "profile": [None] * int(self.C.ENG_NBANDS), "peaks": [], "ok": False,
                    "flags": ["error"], "dur_s": None}

    def check(self, audio) -> dict:
        """Take-level check without scoring (no embedding is computed): ok · flags · counts.
        flags[0] is the hold code: short · few · silent · clip · quiet · unsteady."""
        try:
            x = dsp.as_mono(audio)
            tk = self._take("_check", None, x, {}, "check", self.ref.nctx, need_emb=False)
            out = self._pub_check(tk)
            out.update(dur_s=round(tk.dur_s, 2), n_block=int(tk.n_block), n_block_valid=self._n_block_valid(tk))
            return _clean(out)
        except Exception as e:
            _log(f"WARN check failed ({type(e).__name__}: {e})")
            return {"ok": False, "flags": ["error"], "n_win": 0, "n_valid": 0, "counts": {}, "dur_s": None,
                    "n_block": 0, "n_block_valid": 0}

    # ════════════════════════════════════════════════════════════
    # 단위 하나 (실시간)
    # ════════════════════════════════════════════════════════════
    def window(self, take_id, x_10s, idx, t_s=None, role: str = "test", meta=None) -> dict:
        """Live path: one completed window (exactly ANA_WIN_S of samples, window number idx of its take).
        Caches it under (take_id, idx) and returns this window's numbers + the take's running summary."""
        take_id = str(take_id)
        try:
            C = self.C
            x = dsp.as_mono(x_10s)
            W = win_n(C)
            if len(x) < W:
                raise ValueError(f"window holds {len(x)} samples, {W} needed")
            idx = int(idx)
            if idx < 0 or idx * hop_n(C) + W > self._max_n():
                raise ValueError(f"window {idx} is outside the first {C.ANA_MAX_S:g} s of a take")
            live = self._live_take(take_id, idx)
            live[idx] = self._window(x[:W], self.embedding, live.get(idx))
            return _clean(self._window_info(take_id, idx, t_s, role, meta))
        except Exception as e:
            _log(f"WARN window failed for {take_id}#{idx} ({type(e).__name__}: {e})")
            return _clean(self._error_window(take_id, idx, t_s, role))

    def _window_info(self, take_id, idx, t_s, role, meta) -> dict:
        C, ref = self.C, self.ref
        live = self._live[take_id]
        idxs = sorted(k for k in live if k <= idx)
        take = make_take(take_id, None, role, self._meta_of(take_id, meta), idxs[-1] * hop_n(C) + win_n(C),
                         [live[k] for k in idxs], idxs, ref.nctx, self.T, C, self.embedding)
        sc = ref.score_take(take) if ref.N else TakeScore(take.n_win)
        j = len(idxs) - 1
        f = take.feats[j]
        has_stats = bool(ref.stats)
        z = ref.axis_z(take.axes[j]) if has_stats else [None] * len(AXES)
        axes = {k: {"value": scoring.rnd(axis_value(take.axes[j, i], k, ref.loud_c), scoring.ROUND[k]),
                    "z": scoring.rnd(z[i], 2)} for i, k in enumerate(AXES)}
        tk_key, tk_dev = scoring.top_axis(z, C.AXIS_SIDE, AXES)
        Tj, rj = float(sc.T[j]), float(sc.r[j])
        votes = bool(sc.vote[j]) and ref.verdict
        ring_in = self._ring_in(rj if votes else None)
        pos = self._pos()
        if ref.verdict:
            kind = ("in" if ring_in[str(pos)] else "out") if votes else "hold"
        else:
            kind = "locked" if ref.state == "faults" else "none"
        re, rb = sc.part_r("emb", j), sc.part_r("band", j)
        over = ref.nctx.level_db is not None
        return {
            "take_id": take_id, "idx": int(idx), "t_s": scoring.rnd(idx * float(C.ANA_HOP_S) if t_s is None else t_s, 2),
            "role": role, "state": ref.state, "scene": ref.scene, "embedding": bool(self.embedding),
            "check": {"ok": bool(take.ok[j]), "flags": list(take.flags[j])},
            "steady": {"f0_hz": scoring.rnd(live[idx].f0_med, 2), "f0_rel": scoring.rnd(f.f0_rel, 4),
                       "level_db": scoring.rnd(f.lvl_delta, 2)},
            "axes": axes,
            "scores": {"emb": scoring.rnd(sc.G["emb"][j], 3), "band": scoring.rnd(sc.G["band"][j], 3),
                       "r_emb": scoring.rnd(re, 3), "r_band": scoring.rnd(rb, 3), "axes": scoring.rnd(tk_dev, 2),
                       "T": scoring.rnd(Tj, 4), "r": scoring.rnd(rj, 3), "thr": scoring.rnd(sc.thr, 4),
                       "top": self._top(re, rb) if votes else None, "top_axis": tk_key if has_stats else None},
            "ring_in": ring_in, "kind": kind,
            "provisional": self._early(take, sc),
            "take": self._running(take, sc),
            "level": {"dbfs": scoring.rnd(live[idx].lvl_db, 1),
                      "over_noise_db": scoring.rnd(live[idx].lvl_db - ref.nctx.level_db, 1) if over else None},
        }

    def _pos(self) -> int:
        return self.dial_pos if self.dial_pos in self.C.RANK_MARGIN else self.C.DIAL_DEFAULT

    def _ring_in(self, r) -> dict:
        """{dial position: inside its margin}; null for all three without a value. Compared before anything is rounded."""
        ok = r is not None and math.isfinite(r)
        return {str(p): (bool(r <= float(self.C.RANK_MARGIN[p])) if ok else None) for p in self.C.DIAL_POS}

    @staticmethod
    def _fixed(sc) -> dict:
        """Part -> True when its ratio is measured against the smallest width set in advance (a very even reference), False
        when it is measured against the farthest reference unit, None when that part is not measured."""
        return {p: sc.nest.fixed.get(p) for p in ("emb", "band")}

    @staticmethod
    def _top(re, rb):
        """Which of the two parts is farther out, on the shown scale ("band" when there is no embedding)."""
        return "emb" if (math.isfinite(re) and (not math.isfinite(rb) or re > rb)) else "band"

    def _early(self, take, sc) -> bool:
        """True while the windows that count do not hold two that share no sound (the first such pair is there after
        20 s; a sound that only repeats itself never gets there): the verdict is shown as provisional. False without a
        verdict state — there is nothing that could be provisional."""
        return bool(self.ref.verdict) and len(take.apart(sc.vote)) < 2

    def _running(self, take, sc) -> dict:
        """The take so far (live verdict from the first window on; 'few' · 'short' are end-of-take checks).
        On hold while more than half of the windows so far are flagged, like the finished take."""
        C, ref = self.C, self.ref
        pos = self._pos()
        out = {"n_win": int(take.n_win), "n_valid": int(take.ok.sum()), "n_block_valid": self._n_block_valid(take),
               "kind": "none", "hold": None,
               "T": None, "r": None, "G_emb": None, "G_band": None, "r_emb": None, "r_band": None,
               "fixed": {"emb": None, "band": None},
               "top": None, "top_axis": None, "n_in": None, "n_out": None, "provisional": self._early(take, sc),
               "ring_in": self._ring_in(None)}
        flags = [c for c in take.check["flags"] if c not in ("few", "short")]
        if ref.stats:
            out["top_axis"] = scoring.top_axis(ref.axis_z(take_axes(take)), C.AXIS_SIDE, AXES)[0]
        if not ref.verdict:
            out["kind"] = "locked" if ref.state == "faults" else "none"
            out["hold"] = flags[0] if flags else None
            return out
        if sc.T_take is None or flags:
            out["kind"] = "hold"
            out["hold"] = flags[0] if flags else "no_ref"
            return out
        r = sc.r_take
        m = float(C.RANK_MARGIN[pos])
        rw = sc.r[sc.vote]
        re, rb = sc.part_r("emb"), sc.part_r("band")
        out.update(kind="in" if r <= m else "out", T=scoring.rnd(sc.T_take, 4), r=scoring.rnd(r, 3),
                   G_emb=scoring.rnd(sc.G_take["emb"], 3), G_band=scoring.rnd(sc.G_take["band"], 3),
                   r_emb=scoring.rnd(re, 3), r_band=scoring.rnd(rb, 3), fixed=self._fixed(sc), top=self._top(re, rb),
                   n_in=int((rw <= m).sum()), n_out=int((rw > m).sum()), ring_in=self._ring_in(r))
        return out

    def _so_far(self, take) -> list:
        """What the live window messages said about the take after each of its windows (the curve of the running value)."""
        C, ref = self.C, self.ref
        out = []
        for j in range(take.n_win):
            part = make_take(take.id, take.label, take.role, take.meta, int(take.idx[j]) * hop_n(C) + win_n(C), take.wins[:j + 1],
                             take.idx[:j + 1], ref.nctx, self.T, C, self.embedding)
            r = self._running(part, ref.score_take(part) if ref.N else TakeScore(part.n_win))
            out.append({k: r[k] for k in ("n_valid", "n_block_valid", "kind", "hold", "r", "provisional", "ring_in")})
        return out

    def _error_window(self, take_id, idx, t_s, role) -> dict:
        none3 = self._ring_in(None)
        try:
            idx = int(idx)
        except (TypeError, ValueError, OverflowError):
            idx = -1
        return {"take_id": take_id, "idx": idx, "t_s": scoring.rnd(t_s, 2), "role": role,
                "state": self.ref.state, "scene": self.ref.scene, "embedding": bool(self.embedding),
                "check": {"ok": False, "flags": ["error"]},
                "steady": {"f0_hz": None, "f0_rel": None, "level_db": None},
                "axes": {k: {"value": None, "z": None} for k in AXES},
                "scores": {"emb": None, "band": None, "r_emb": None, "r_band": None, "axes": None, "T": None,
                           "r": None, "thr": None, "top": None, "top_axis": None},
                "ring_in": dict(none3), "kind": "hold", "provisional": True,
                "take": {"n_win": 0, "n_valid": 0, "n_block_valid": 0, "kind": "hold", "hold": "error", "T": None, "r": None,
                         "G_emb": None, "G_band": None, "r_emb": None, "r_band": None,
                         "fixed": {"emb": None, "band": None}, "top": None,
                         "top_axis": None, "n_in": None, "n_out": None, "provisional": True,
                         "ring_in": dict(none3)},
                "level": {"dbfs": None, "over_noise_db": None}}

    # ════════════════════════════════════════════════════════════
    # 녹음 한 건
    # ════════════════════════════════════════════════════════════
    def finish(self, take_id, label, audio, role: str = "test", meta=None) -> dict:
        """Take summary: reuses the windows cached by window() for this take_id (checked by content) and
        computes the missing ones. Never raises: an internal failure comes back as verdict hold 'error'."""
        take_id = str(take_id)
        try:
            return self._finish(take_id, label, audio, role, meta)
        except Exception as e:
            _log(f"WARN analysis failed for {take_id} ({type(e).__name__}: {e}) - verdict held")
            return _clean(self._error_result(take_id, label, audio, role))

    def analyse(self, take_id, label, audio, role: str = "test", meta=None) -> dict:
        """All windows + finish (imports, re-judging after an apply)."""
        return self.finish(take_id, label, audio, role, meta)

    def _finish(self, take_id, label, audio, role, meta) -> dict:
        x = dsp.as_mono(audio)
        if len(x) > self._max_n():
            _log(f"WARN take {take_id}: only the first {self.C.ANA_MAX_S:g} s are analysed "
                 f"({len(x) / self.C.SR:.0f} s given)")
            x = x[:self._max_n()]
        meta = self._meta_of(take_id, meta)
        take = self._take(take_id, label, x, meta, role, self.ref.nctx, live=self._live.get(take_id))
        res = self._result(take)
        res["disp"] = self.display(x)
        self._last[take_id] = {"label": take.label, "meta": meta}
        self._last.move_to_end(take_id)
        while len(self._last) > int(self.C.TAKE_MEM_MAX):
            self._last.popitem(last=False)
        return _clean(res)

    def _result(self, take, sc=None) -> dict:
        """sc = given for a step of the sensitivity ladder (its windows are not listed)."""
        C, ref = self.C, self.ref
        step = sc is not None
        if not step:
            sc = ref.score_take(take) if ref.N else TakeScore(take.n_win)
        verdict = self._verdict(take, sc)
        axes, z_self, loud_c = self._axes(take, sc)
        tk_key, tk_dev = scoring.top_axis(z_self, C.AXIS_SIDE, AXES)
        verdict["top_axis"] = tk_key
        verdict["A"] = scoring.rnd(tk_dev, 2)          # its distance from the centre in spread units (explanation)
        try:                                           # explanation layers may fail; the verdict still goes out
            smap = self._map(take, sc, z_self)
        except Exception as e:
            _log(f"WARN map failed for {take.id} ({type(e).__name__}: {e})")
            smap = self._empty_map(take)
        try:
            diff, box = self._diff(take, sc)
        except Exception as e:
            _log(f"WARN difference view failed for {take.id} ({type(e).__name__}: {e})")
            diff, box = None, None
        try:
            nearest = self._nearest(take, sc)
        except Exception as e:
            _log(f"WARN nearest failed for {take.id} ({type(e).__name__}: {e})")
            nearest = {"normal": None, "t_s": None, "sample": None}
        lvl = take.level_db
        over = (lvl - ref.nctx.level_db) if (lvl is not None and ref.nctx.level_db is not None) else None
        return {
            "rec": {"id": take.id, "label": take.label, "role": take.role, "dur_s": round(take.dur_s, 2),
                    "n_win": int(take.n_win), "n_block": int(take.n_block), "n_valid": int(take.ok.sum()),
                    "n_block_valid": self._n_block_valid(take), "check": self._pub_check(take)},
            "state": ref.state, "scene": ref.scene, "embedding": bool(self.embedding),
            "verdict": verdict,
            "axes": axes,
            "windows": [] if step else self._windows(take, sc, loud_c),
            "map": smap,
            "diff": diff,
            "box": box,
            "nearest": nearest,
            "level": {"dbfs": scoring.rnd(lvl, 1), "over_noise_db": scoring.rnd(over, 1)},
            "disp": None,
        }

    def _verdict(self, take, sc) -> dict:
        C, ref = self.C, self.ref
        v = {"kind": "none", "hold": None, "r": None, "T": None, "thr": None, "G_emb": None, "G_band": None,
             "r_emb": None, "r_band": None, "fixed": {"emb": None, "band": None}, "A": None, "top": None, "top_axis": None,
             "n_in": None, "n_out": None, "ring_in": self._ring_in(None), "margin": None, "far_ref": None, "far_ratio": None,
             "provisional": False, "unit_based": False}
        hold = take.check["flags"][0] if take.check["flags"] else None
        if not ref.verdict:
            v["kind"] = "locked" if ref.state == "faults" else "none"
            v["hold"] = hold
            return v
        v["provisional"] = self._early(take, sc)
        if hold is None and sc.T_take is None:
            hold = "no_ref"                              # nothing left to compare with after the exclusions
        if hold is not None:
            v.update(kind="hold", hold=hold)
            return v
        r = sc.r_take
        ring_in, pos = self._ring_in(r), self._pos()
        m = float(C.RANK_MARGIN[pos])
        rw = sc.r[sc.vote]
        re, rb = sc.part_r("emb"), sc.part_r("band")
        # r = T ÷ the value of the farthest reference unit (named here, under the bands used for this take); with a very
        # even reference the fixed minimum THR_FLOOR takes its place and nothing is named
        far = None if sc.nest.thr_fixed else ref.unit_label[int(np.argmax(sc.nest.T_unit))]
        v.update(kind="in" if ring_in[str(pos)] else "out", r=scoring.rnd(r, 3), T=scoring.rnd(sc.T_take, 4),
                 thr=scoring.rnd(sc.thr, 4), G_emb=scoring.rnd(sc.G_take["emb"], 3),
                 G_band=scoring.rnd(sc.G_take["band"], 3), r_emb=scoring.rnd(re, 3), r_band=scoring.rnd(rb, 3),
                 fixed=self._fixed(sc), top=self._top(re, rb), n_in=int((rw <= m).sum()), n_out=int((rw > m).sum()), ring_in=ring_in,
                 margin=m, far_ref=far, far_ratio=scoring.rnd(r, 2),
                 unit_based=bool(sc.unit_based))
        return v

    # ── 5축 ───────────────────────────────────────────────────
    def _axes(self, take, sc):
        """-> (axes[5], z of the take per axis, loud centre). 설명 층: 값 = 쓸 수 있는 단위들의 median(쓸 수 있는 단위가
        없으면 값도 없다), dist = 단위마다의 값, 띠 · 점선은 기준 단위(block · 모터 median)에서."""
        C, ref = self.C, self.ref
        state = ref.state
        raw = take_axes(take)
        if state in ("faults", "diff", "base", "range"):
            # 불량만(faults)일 때는 오늘 견본들이 기준 자리에 선다(점선 밖 없음) — 실시간과 사후가 같은 통계를 쓴다
            loud_c, stats = ref.loud_c, ref.stats
            refv = self._axis_refs(skip=take.id)
            allow_out = ref.verdict
        else:
            loud_c, stats, refv, allow_out = None, {}, np.zeros((0, len(AXES))), False
        aux = self._aux(take, loud_c)
        axes, z = [], []
        for i, k in enumerate(AXES):
            val = axis_value(raw[i], k, loud_c)
            dist = [axis_value(take.axes[j, i], k, loud_c) for j in range(take.n_win)]
            refs = [axis_value(v, k, loud_c) for v in refv[:, i]]
            st = stats.get(k) if stats else None
            axes.append(scoring.axis_object(k, val, aux[k], st, refs, dist, C.AXIS_SIDE[k], allow_out))
            z.append(scoring.axis_z(val, st) if val is not None else None)
        return axes, z, loud_c

    def _aux(self, take, loud_c) -> dict:
        C, T, ref = self.C, self.T, self.ref
        use = [j for j in range(take.n_win) if take.ok[j]]
        f0 = _nanmedian([take.wins[j].f0_med for j in use])
        hz = None
        best = -math.inf
        for j in use:
            f = take.feats[j]
            if f.tone_hz is not None and np.isfinite(take.axes[j, 1]) and take.axes[j, 1] > best:
                best, hz = float(take.axes[j, 1]), f.tone_hz
        reps = [take.wins[j].rep_hz for j in use if np.isfinite(take.wins[j].rep_hz)]
        rep = float(np.median(reps)) if (reps and 2 * len(reps) >= len(use)) else None
        sharp = {"band_hz": None, "delta_db": None}
        if ref.N and take.vec is not None:
            nb = T.nb
            R = np.median(ref.unit_vec[:, :nb], axis=0)
            dlt = take.vec[:nb] - R
            ok = (ref.mask & take.bmask)[:nb]
            centres = np.sqrt(T.edges[:-1] * T.edges[1:])
            hi = np.nonzero((centres >= C.SHARP_SPLIT_HZ) & ok)[0]
            if hi.size:
                b = int(hi[np.argmax(dlt[hi])])
                if dlt[b] >= C.SHARP_AUX_MIN_DB:
                    lo_b = hi_b = b
                    thr = C.SHARP_AUX_FRAC * dlt[b]
                    while lo_b - 1 >= hi[0] and dlt[lo_b - 1] >= thr:
                        lo_b -= 1
                    while hi_b + 1 <= hi[-1] and dlt[hi_b + 1] >= thr:
                        hi_b += 1
                    sharp = {"band_hz": [int(round(T.edges[lo_b])), int(round(T.edges[hi_b + 1]))],
                             "delta_db": round(float(np.mean(dlt[lo_b:hi_b + 1])), 1)}
        return {"wobble": {"basis": "pitch", "f0_hz": scoring.rnd(f0, 2)},
                "tone": {"hz": scoring.rnd(hz, 1)},
                "loud": {"mode": "delta" if loud_c is not None else "dbfs"},
                "sharp": sharp,
                "perc": {"rep_hz": scoring.rnd(rep, 1)}}

    # ── 지도 ───────────────────────────────────────────────────
    def _empty_map(self, take) -> dict:
        return {"mode": "empty", "rings": None, "points": [],
                "self": {"id": take.id, "label": take.label, "r": None, "deg": None, "dir": False,
                         "x": None, "y": None, "trail": None},
                "pairs": None}

    def _map(self, take, sc, z_self) -> dict:
        C, ref = self.C, self.ref
        out = self._empty_map(take)
        me = out["self"]
        if ref.state == "s0" or not ref.pair_takes:
            return out
        pairs = self._pairs(take)
        if ref.verdict:
            if sc.r_take is not None and not take.check["flags"]:
                r = sc.r_take
                deg, has = None, False
                if r > ref.strict():
                    nbr = scoring.neighbours(C.AXES, C.MAP_AXIS_DEG)
                    deg, has = scoring.polar_dir(z_self, ref.mz, C.AXES, C.MAP_AXIS_DEG, nbr, C.MAP_TILT_MAX_DEG)
                if not has:
                    deg = self._own_angle(take)
                    if deg is None:
                        fixed = [p["deg"] for p in ref.points if not p["dir"] and p["deg"] is not None]
                        deg = scoring.gap_angle(fixed, C.MAP_SPREAD_START_DEG)
                me.update(r=scoring.rnd(r, 3), deg=scoring.rnd(deg, 1), dir=bool(has),
                          trail=[scoring.rnd(v, 3) if (ok and np.isfinite(v)) else None
                                 for v, ok in zip(sc.r, sc.vote)])
            pts = ref.points                             # a take that uses fewer bands: every point under those bands
            if sc.nest is not None and sc.nest is not ref.nest and sc.nest.ok:
                pts = ref.points_for(sc.nest)
            out.update(mode="polar", rings=ref.rings(), points=[dict(p) for p in pts], pairs=pairs)
            return out
        # mds (정상 1–4대 · 한 대인데 block 이 모자람 · 불량만): 오늘 녹음끼리
        takes = ref.pair_takes
        ids = [t.id for t in takes]
        nn = len(ref.used)
        if take.id in ids or take.vec is None:
            lay = dict(ref.layout)
        else:
            n = len(takes)
            D = np.zeros((n + 1, n + 1))
            D[:n, :n] = ref.pair_D
            row = [pair_distance(take, t, ref.floor, self.T, C, ref.top_for) for t in takes]
            D[n, :n] = D[:n, n] = row
            lay = scoring.mds_layout(D, ids + [take.id], [t.label for t in takes] + [take.label],
                                     ref.layout or self._layout_last)
        pts = [point(t.id, t.label, "normal" if i < nn else "sample", "take", t.id, None,
                     x=lay[t.id][0], y=lay[t.id][1]) for i, t in enumerate(takes) if t.id in lay]
        if take.vec is not None and take.id in lay:      # a take without a usable window has no place of its own
            me.update(x=scoring.rnd(lay[take.id][0], 4), y=scoring.rnd(lay[take.id][1], 4))
        out.update(mode="mds", points=pts, pairs=pairs)
        return out

    def _own_angle(self, take):
        """Fixed angle of the applied point this take belongs to (its motor in scene M, itself as a sample)."""
        ref = self.ref
        if take.id in ref.fixed_angles:
            return ref.fixed_angles[take.id]
        for pos, tk in enumerate(ref.used):
            if tk.id == take.id and ref.struct == "M":
                first = ref.used[ref.motor_takes[ref.take_motor[pos]][0]].id
                return ref.fixed_angles.get(first)
        return None

    def _same_as(self, take) -> set:
        """Applied take ids this take must not be paired with: the takes that hold (a part of) the same sound, and every
        take of the motors it belongs to - directly, or through a take with the same sound."""
        ref = self.ref
        both = same_sound([take.ids()], [t.ids() for t in ref.pair_takes])[0]
        mine = set(ref.take_motors(take))
        for s, motors in zip(both, ref.pair_motors):
            if s:
                mine |= motors
        n = len(ref.used)
        for i in n + np.flatnonzero(both[n:]):     # the samples that are one recording with a sample of the same sound
            both = both | np.concatenate([np.zeros(n, dtype=bool), ref.pair_skip[i, n:]])
        return {t.id for t, s, motors in zip(ref.pair_takes, both, ref.pair_motors) if s or motors & mine}

    def _pairs(self, take):
        """Most similar / most different pair among the applied takes + this take (take-level band distance,
        fixed scale), never within one motor, never this take with a copy of itself."""
        ref = self.ref
        takes = ref.pair_takes
        ids = [t.id for t in takes]
        if take.id in ids or take.vec is None:
            return ref.pairs
        n = len(takes)
        if n < 1:
            return None
        D = np.zeros((n + 1, n + 1))
        D[:n, :n] = ref.pair_D
        D[n, :n] = D[:n, n] = [pair_distance(take, t, ref.floor, self.T, self.C, ref.top_for) for t in takes]
        same = self._same_as(take)
        skip = np.ones((n + 1, n + 1), dtype=bool)
        skip[:n, :n] = ref.pair_skip
        skip[n, :n] = skip[:n, n] = [tid in same for tid in ids]
        return scoring.extreme_pairs(D, ids + [take.id], skip)

    # ── 차이 지도 · 가장 닮은 것 ──────────────────────────────
    def _diff(self, take, sc):
        C, T, ref = self.C, self.T, self.ref
        if ref.N == 0 or take.n_win == 0 or sc.allowed is None:
            return None, None
        nb = T.nb
        m = take.n_win
        X = take.band[:, :nb]
        near = np.full((m, nb), np.nan)
        has = sc.near >= 0
        near[has] = ref.band[sc.near[has], :nb]
        R = ref.band[:, :nb]
        al = sc.allowed
        hi = np.where(al[:, :, None], R[None, :, :], -np.inf).max(axis=1)
        lo = np.where(al[:, :, None], R[None, :, :], np.inf).min(axis=1)
        hi[~np.isfinite(hi)] = np.nan
        lo[~np.isfinite(lo)] = np.nan
        bad = ~(ref.mask & take.bmask)[:nb]              # bands not valid for this comparison are never flagged
        hi[:, bad] = np.nan
        lo[:, bad] = np.nan
        return scoring.diff_view(X, near, hi, lo, sc.vote, take.idx, T.edges, C.DIFF_MARGIN_DB,
                                 C.ANA_HOP_S, C.ANA_WIN_S)

    def _nearest(self, take, sc) -> dict:
        """nearest.normal = the reference take that holds the nearest window for most of the take's windows
        (t_s = where that window starts); nearest.sample = the most similar usable sample. Both stay empty when the
        take has no usable window."""
        C, ref = self.C, self.ref
        out = {"normal": None, "t_s": None, "sample": None}
        if ref.N and take.n_win:
            v = sc.vote & (sc.near >= 0)
            if not v.any():
                v = take.ok & (sc.near >= 0)
            rows = sc.near[v]
            if rows.size:
                tks = ref.w_take[rows]
                ti = int(np.bincount(tks).argmax())
                rr = rows[tks == ti]
                row = int(np.bincount(rr).argmax())
                out["normal"] = ref.used[ti].id
                out["t_s"] = scoring.rnd(ref.w_t[row], 2)
        if ref.usable and take.vec is not None:
            same = self._same_as(take) | {take.id}
            cands = [t for t in ref.usable if t.id not in same]
            if cands:
                d = [pair_distance(take, t, ref.floor, self.T, C, ref.top_for) for t in cands]
                d = [q if math.isfinite(q) else math.inf for q in d]
                if math.isfinite(min(d)):
                    out["sample"] = cands[int(np.argmin(d))].id
        return out

    def _windows(self, take, sc, loud_c) -> list:
        ref = self.ref
        so_far = self._so_far(take)
        out = []
        for j in range(take.n_win):
            near = None
            if sc.near[j] >= 0:
                i = int(sc.near[j])
                near = {"id": ref.used[int(ref.w_take[i])].id, "t_s": scoring.rnd(ref.w_t[i], 2)}
            f = take.feats[j]
            out.append({"idx": int(take.idx[j]), "t_s": scoring.rnd(take.t[j], 2),
                        "check": {"ok": bool(take.ok[j]), "flags": list(take.flags[j])},
                        "vote": bool(sc.vote[j]),
                        "T": scoring.rnd(sc.T[j], 4), "r": scoring.rnd(sc.r[j], 3),
                        "emb": scoring.rnd(sc.G["emb"][j], 3), "band": scoring.rnd(sc.G["band"][j], 3),
                        "r_emb": scoring.rnd(sc.part_r("emb", j), 3), "r_band": scoring.rnd(sc.part_r("band", j), 3),
                        "ring_in": self._ring_in(float(sc.r[j]) if sc.vote[j] and ref.verdict else None),
                        "take": so_far[j],
                        "axes": [scoring.rnd(axis_value(take.axes[j, i], k, loud_c), scoring.ROUND[k])
                                 for i, k in enumerate(AXES)],
                        "steady": {"f0_rel": scoring.rnd(f.f0_rel, 4), "level_db": scoring.rnd(f.lvl_delta, 2)},
                        "near": near, "ref": bool(sc.rows[j] >= 0)})
        return out

    def _error_result(self, take_id, label, audio, role) -> dict:
        C = self.C
        try:
            x = dsp.as_mono(audio)[:self._max_n()]
            disp = self.display(x)
            dur = round(len(x) / C.SR, 2)
            nw, nbk = n_windows(len(x), C), n_blocks(len(x), C)
        except Exception:
            disp, dur, nw, nbk = None, None, 0, 0
        lab = str(label) if label is not None else take_id
        axes = [scoring.axis_object(k, None, {}, None, [], [], C.AXIS_SIDE[k], False) for k in AXES]
        return {"rec": {"id": take_id, "label": lab, "role": role, "dur_s": dur, "n_win": nw, "n_block": nbk,
                        "n_valid": 0, "n_block_valid": 0,
                        "check": {"ok": False, "flags": ["error"], "n_win": nw, "n_valid": 0, "counts": {}}},
                "state": self.ref.state, "scene": self.ref.scene, "embedding": bool(self.embedding),
                "verdict": {"kind": "hold", "hold": "error", "r": None, "T": None, "thr": None, "G_emb": None,
                            "G_band": None, "r_emb": None, "r_band": None, "fixed": {"emb": None, "band": None},
                            "A": None, "top": None, "top_axis": None, "n_in": None,
                            "n_out": None, "ring_in": self._ring_in(None), "margin": None,
                            "far_ref": None, "far_ratio": None, "provisional": False, "unit_based": False},
                "axes": axes, "windows": [],
                "map": {"mode": "empty", "rings": None, "points": [],
                        "self": {"id": take_id, "label": lab, "r": None, "deg": None, "dir": False,
                                 "x": None, "y": None, "trail": None},
                        "pairs": None},
                "diff": None, "box": None, "nearest": {"normal": None, "t_s": None, "sample": None},
                "level": {"dbfs": None, "over_noise_db": None}, "disp": disp}

    # ════════════════════════════════════════════════════════════
    # 감도 시연 · 실시간 5축 · 표시 · 듣기
    # ════════════════════════════════════════════════════════════
    def variants(self, take_id, audio) -> dict:
        """Sensitivity ladder: +3 / +6 / +10 dB into 3–7 kHz over the whole take, scored like the take itself (the same
        comparable sets; a window of the reference keeps the scale without its own unit). VARIANT_BLOCKS_ONLY: only the
        windows that share no sound are recomputed, so a step can differ a little from analysing that audio in full; r0
        is the unchanged take on the same windows (r0_ring_in: inside at each dial position, from r0 before rounding - 1.2502
        is outside 1.25 although it is sent as 1.25). Empty ladder + reason: state (no verdict state) · samples (fault
        samples are registered: they show the sensitivity) · hold (the take itself is on hold) · short (fewer than
        TAKE_MIN_VALID such windows — a step would rest on one 10 s piece)."""
        C, ref = self.C, self.ref
        take_id = str(take_id)
        out = {"take_id": take_id, "band": [float(C.INJECT_BAND[0]), float(C.INJECT_BAND[1])],
               "windows": None, "r0": None, "r0_ring_in": None, "ladder": [], "reason": None}
        try:
            if not ref.verdict or ref.usable:
                out["reason"] = "samples" if ref.verdict else "state"
                return out
            x = dsp.as_mono(audio)[:self._max_n()]
            last = self._last.get(take_id) or {}
            meta = self._meta_of(take_id, last.get("meta"))
            take = self._take(take_id, last.get("label"), x, meta, "test", ref.nctx, live=self._live.get(take_id))
            if [c for c in take.check["flags"] if c not in ("few", "short")]:
                out["reason"] = "hold"
                return out
            sc0 = ref.score_take(take)
            blocks = take.apart(sc0.vote)
            if take.check["flags"] or len(blocks) < int(C.TAKE_MIN_VALID):
                out["reason"] = "hold" if (not take.check["flags"] and sc0.T_take is None) else "short"
                return out
            only = bool(C.VARIANT_BLOCKS_ONLY)
            sel = blocks if only else [int(j) for j in np.nonzero(sc0.vote)[0]]
            out["windows"] = "blocks" if only else "all"
            idxs = [int(take.idx[j]) for j in sel]
            given = (sc0.allowed[sel], sc0.rows[sel], [sc0.Z[j] for j in sel])
            base = make_take(take_id, take.label, "test", meta, take.n, [take.wins[j] for j in sel], idxs,
                             ref.nctx, self.T, C, self.embedding)
            top = ref.top_for(take)             # the steps change the sound, not how far up the recording reaches
            base.imp_hi, base._top = top, (ref.serial, top)
            s0 = ref.score_take(base, given)
            out["r0"] = scoring.rnd(s0.r_take, 3)
            out["r0_ring_in"] = self._ring_in(s0.r_take)
            W, H = win_n(C), hop_n(C)
            for g in C.INJECT_DB:
                y = self.inject(x, g)
                wins = [self._window(y[k * H:k * H + W], self.embedding, disk=False) for k in idxs]
                vt = make_take(f"{take_id}+{float(g):g}dB", take.label, "test", meta, take.n, wins, idxs,
                               ref.nctx, self.T, C, self.embedding)
                vt.imp_hi, vt._top = top, (ref.serial, top)
                sv = ref.score_take(vt, given)
                res = self._result(vt, sc=sv)
                v, me = res["verdict"], res["map"]["self"]
                out["ladder"].append({"db": float(g), "r": v["r"], "T": v["T"], "kind": v["kind"],
                                      "hold": v["hold"], "ring_in": v["ring_in"], "G_emb": v["G_emb"],
                                      "G_band": v["G_band"], "top": v["top"], "top_axis": v["top_axis"],
                                      "deg": me["deg"], "dir": me["dir"], "axes": res["axes"],
                                      "diff": res["diff"], "box": res["box"], "disp": self.display(y)})
        except Exception as e:
            _log(f"WARN variants failed for {take_id} ({type(e).__name__}: {e})")
            out.update(windows=None, r0=None, r0_ring_in=None, ladder=[], reason="error")
        return _clean(out)

    def live(self, x_1s) -> dict:
        """Five axis values of the last second for the live bars (no score, no 'out'). Target < 30 ms."""
        C = self.C
        out = {"values": [None] * 5, "valid": [False] * 5, "z": [None] * 5}
        try:
            x = dsp.as_mono(x_1s)
            if len(x) < self.T.n5 or no_sound(x, C).all() or np.var(x, dtype=np.float64) < 10 ** (C.CHECK_SILENT_DB / 10):
                return out                       # nothing, or only the own noise of an input nothing is connected to
            ft = frame_tables(x, self.T, C, use_hpss=False)
            st = seg_table(ft, 0.0, self.T, C, nseg=1)
            seg = axis_segments(st, self.ref.nctx.pa, C)
            ref = self.ref
            for i, k in enumerate(AXES):
                v = float(seg[k][0]) if np.isfinite(seg[k][0]) else None
                v = axis_value(v, k, ref.loud_c)
                out["values"][i] = scoring.rnd(v, scoring.ROUND[k])
                out["valid"][i] = v is not None
                out["z"][i] = scoring.rnd(scoring.axis_z(v, ref.live_stats.get(k)) if v is not None else None, 2)
        except Exception as e:
            _log(f"WARN live failed ({type(e).__name__}: {e})")
        return out

    def display(self, audio) -> dict:
        """Result-view display bundle (spec §17.11): the 10 ms grid becomes 0.01 × ceil(dur / 15) s, so a take
        never sends more than about 1500 columns. Waveform frame i and spectrogram column i start together."""
        x = dsp.as_mono(audio)[:self._max_n()]
        C = self.C
        dur = len(x) / C.SR
        k = max(1, int(math.ceil(dur / 15.0 - 1e-9)))
        hop = int(C.DISP_HOP) * k
        spec = _display.pack_spec(_display.spec_rows(x, hop))
        nf = min(int(spec["cols"]), len(x) // hop)
        env = []
        if nf > 0:
            blk = x[:nf * hop].reshape(nf, hop)
            env = [[round(float(a), 4), round(float(b), 4)] for a, b in zip(blk.min(axis=1), blk.max(axis=1))]
        return {"env": env, "spec": spec["b64"], "cols": int(spec["cols"]), "rows": int(spec["rows"]),
                "hop_s": round(float(C.DISP_HOP_S) * k, 4), "dur_s": round(dur, 3),
                "f_lo": float(C.DISP_FMIN), "f_hi": float(C.DISP_FMAX)}

    def ab_audio(self, a, b, band=None, start_a=None, start_b=None) -> np.ndarray:
        """A · B · A · B (AB_PART_S each, AB_REPEAT rounds): the excerpt comes from the middle of each take
        (or from start_a / start_b seconds) — of the part the engine judges, its first ANA_MAX_S — optionally
        band-passed. float32 at SR."""
        C, sr = self.C, self.T.sr
        part = int(round(C.AB_PART_S * sr))
        pad = int(round(C.AB_PAD_S * sr))
        start_a = self._num(start_a, 0.0, float(C.ANA_MAX_S))
        start_b = self._num(start_b, 0.0, float(C.ANA_MAX_S))
        band = self._band(band)

        def cut(x, start_s):
            x = dsp.as_mono(x)[:self._max_n()]
            s0 = int(round(float(start_s) * sr)) if start_s is not None else max(0, (len(x) - part) // 2)
            s0 = max(0, min(s0, max(0, len(x) - part)))
            lo, hi = max(0, s0 - pad), min(len(x), s0 + part + pad)
            seg = x[lo:hi]
            if band is not None and len(seg) > 64:
                seg = dsp.bandpass_zero_phase(seg, float(band[0]), float(band[1]), sr, C.AB_BP_ORDER)
            seg = seg[s0 - lo:s0 - lo + part]
            if len(seg) < part:
                seg = np.pad(seg, (0, part - len(seg)))
            return dsp.fade(seg, int(round(C.AB_FADE_S * sr)))

        pa, pb = cut(a, start_a), cut(b, start_b)
        return np.concatenate([pa, pb] * int(C.AB_REPEAT)).astype(np.float32)

    @staticmethod
    def _num(v, lo=None, hi=None, default=None):
        """A finite float (clamped to lo … hi), or `default`."""
        try:
            v = float(v)
        except (TypeError, ValueError, OverflowError):
            return default
        if not math.isfinite(v):
            return default
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return v

    def _band(self, band):
        """(lo, hi) in Hz inside 20 Hz … 98 % of Nyquist (where the band filter still works), or None when that is not
        a usable band (nothing is filtered then)."""
        try:
            lo, hi = band
        except (TypeError, ValueError):
            return None
        top = 0.49 * self.T.sr
        lo, hi = self._num(lo, 20.0, top), self._num(hi, 20.0, top)
        return (lo, hi) if (lo is not None and hi is not None and hi - lo >= max(1.0, 0.02 * lo)) else None

    def inject(self, audio, gain_db, band=None) -> np.ndarray:
        """Raise `band` (default INJECT_BAND) by gain_db (held within ±INJECT_MAX_DB) over the whole take (FFT band
        gain, edges tapered inside the band). The same audio the sensitivity ladder is scored on."""
        C = self.C
        g = self._num(gain_db, -float(C.INJECT_MAX_DB), float(C.INJECT_MAX_DB), 0.0)
        return dsp.band_gain(dsp.as_mono(audio), self.T.sr, g, self._band(band) or tuple(C.INJECT_BAND), 0, 1,
                             C.INJECT_TAPER_HZ)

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
        ratio = float(C.ANA_WIN_S) / float(C.ANA_HOP_S)
        if abs(ratio - round(ratio)) > 1e-9 or round(ratio) < 1:
            raise RuntimeError("ANA_WIN_S must be a whole multiple of ANA_HOP_S - blocks would share audio")
        nseg = float(C.ANA_WIN_S) / float(C.ENG_SEG_S)
        if abs(nseg - round(nseg)) > 1e-9 or round(nseg) < 4:
            raise RuntimeError("ANA_WIN_S must hold a whole number (>= 4) of ENG_SEG_S segments - "
                               "band medians / IQRs would be undefined")
        mg = C.RANK_MARGIN
        if sorted(mg) != sorted(C.DIAL_POS):
            raise RuntimeError("RANK_MARGIN must have one margin per DIAL_POS - a dial position would have no ring")
        if not (0 < mg[1] <= mg[0] <= mg[-1]):
            raise RuntimeError("RANK_MARGIN must grow strict <= normal <= loose - verdict direction would flip")
        if str(C.COMBINE) not in ("rms_emb_band", "max_emb_band", "emb", "band"):
            raise RuntimeError(f"COMBINE '{C.COMBINE}' unknown - the thresholded statistic is undefined")
        if int(C.BASE_MIN_BLOCKS) < 4 or int(C.N_FOR_VERDICT) < 4:
            raise RuntimeError("BASE_MIN_BLOCKS and N_FOR_VERDICT must be >= 4 - nested LOO needs four units")
        if min(float(C.EMB_U_FLOOR), float(C.BAND_U_FLOOR), float(C.THR_FLOOR)) <= 0:
            raise RuntimeError("EMB_U_FLOOR, BAND_U_FLOOR and THR_FLOOR must be > 0 - a perfectly even reference "
                               "would divide by zero")
        if mg[1] < 1.0:
            warn.append("strict margin below 1 - reference units can fall outside their own range")
        if not (C.ENG_FMIN <= C.INJECT_BAND[0] < C.INJECT_BAND[1] <= C.ENG_FMAX):
            warn.append("INJECT_BAND outside the band table")
        if int(getattr(C, "EMB_BATCH", 1)) != 1:
            warn.append("EMB_BATCH is not 1 - windows are embedded one at a time (live = offline numbers)")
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
        inb = (T.edges[:-1] >= C.INJECT_BAND[0]) & (T.edges[1:] <= C.INJECT_BAND[1])
        if inb.any():
            g = float(np.mean(dsp.db(p1[inb]) - dsp.db(p0[inb])))
            if abs(g - 6.0) > 1.0:
                raise RuntimeError(f"injection self-check: +6 dB reads {g:+.1f} dB - sensitivity demo would lie")
        nent = 2 * T.nb + 1
        v = np.zeros((1, nent))
        w = scoring.scale_w(None, scoring.entry_floor(T.nb, 1, 1, 1), np.ones(nent, dtype=bool))
        if float(scoring.band_q(v, v, w, T.nb, C.BLOCK_LAMBDA, C.BLOCK_BANDS)[0, 0]) != 0.0:
            raise RuntimeError("distance self-check: identical band vectors are not at distance 0")
        return warn

    def _bench(self) -> dict:
        """Startup timing on a generated motor-like window (also warms numpy / scipy / torch)."""
        C = self.C
        sr = C.SR
        rng = np.random.default_rng(1)
        n = win_n(C)
        t = np.arange(n) / sr
        f0 = 30.0 * (1.0 + 0.002 * np.sin(2 * np.pi * 0.7 * t))
        ph = 2 * np.pi * np.cumsum(f0) / sr
        x = (sum(0.1 / h * np.sin(h * ph) for h in range(1, 9)) + 0.01 * rng.standard_normal(n)).astype(np.float32)
        compute_window(x, self.T, C)
        t0 = time.perf_counter()
        compute_window(x, self.T, C)
        t_win = (time.perf_counter() - t0) * 1e3
        x1 = x[-sr:]
        ts = []
        for i in range(6):
            t0 = time.perf_counter()
            self.live(x1)
            if i:
                ts.append((time.perf_counter() - t0) * 1e3)
        t_emb = self.emb.bench(x) if self.embedding else None
        return {"live_ms": float(np.percentile(ts, 95)), "window_ms": float(t_win),
                "embed_ms": float(t_emb * 1e3) if t_emb is not None else None}

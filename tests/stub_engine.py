"""Stub engine for backend tests only — never imported by app/.

Follows the shapes of ARCH section 4 (API) and section 5 (Result) exactly, with a crude but
deterministic band-energy distance so that verdict-level logic can be exercised:
  table  = 30 log bands (50 Hz - 12 kHz) x 1 s segments after pre_s, dB
  q(x,i) = RMS((T_x - T_i) / 1 dB) over the common segments
  D      = min_i q(x, n_i);  d_i = leave-one-out (other motors only);  U = median(d_i);  s = D / U
  state  = from the distinct motors (meta 'motor', else id) and a finite U, like the engine;
           one normal per motor enters the reference (the first one); copies get used = false, dup_of;
           a fault sample that fails check() (or, with a verdict reference, has too few segments) gets
           s = null, used = false, reason, and is not counted for the state (n_fault = usable samples);
           a room-noise take that is silent or shorter than NOISE_MIN_S is not used (noise_info ok = false);
           box seg_lo / seg_hi = 1-based inclusive segments from rec.t0_s (= pre_s);
           map.pairs (most similar / most different pair of the applied recordings) on both maps, MDS and polar;
           "stored" stays in the fault list and the map points and is always false (meta 'stored' is not read)

Knobs (class attributes, set by the test harness):
  ANALYSE_SLEEP_S  sleep inside analyse() (checks that the 10 Hz stream does not depend on analysis)
  BUSY_PY_S        pure-Python busy loop inside analyse() (holds the GIL in 5 ms slices)
Every call records the calling thread name in StubEngine.THREADS (backend must use one engine thread).
"""
import threading
import time

import numpy as np

from app import config as C
from app.display import disp_bundle

AXES = ("wobble", "tone", "loud", "sharp", "perc")
UNITS = {"wobble": "%", "tone": "dB", "loud": "dB", "sharp": "dB", "perc": "%"}
FLOOR = {"wobble": 0.03, "tone": 0.8, "loud": 0.5, "sharp": 0.5, "perc": 0.8}
SIDE = {"wobble": "up", "tone": "up", "loud": "both", "sharp": "both", "perc": "up"}
MAP_DEG = {"wobble": -126.0, "perc": -54.0, "sharp": 18.0, "loud": 90.0, "tone": 162.0}
SR = C.SR
_EDGES = np.geomspace(50.0, 12000.0, 31)
_FREQS = np.fft.rfftfreq(SR, 1.0 / SR)
_IDX = [np.nonzero((_FREQS >= _EDGES[i]) & (_FREQS < _EDGES[i + 1]))[0] for i in range(30)]
_HANN = np.hanning(SR).astype(np.float32)


def _f(v):
    return None if v is None or not np.isfinite(v) else float(v)


class StubEngine:
    name = "motor-stub"
    version = "test"
    ANALYSE_SLEEP_S = 0.0
    BUSY_PY_S = 0.0
    THREADS = set()

    def __init__(self, cfg=C):
        self.cfg = cfg
        self._cache = {}                        # id -> (table, axes dict)
        self.noise_p = None
        self.normals = []                       # [(id, label, table, axes)]
        self.faults = []
        self.d = {}                             # id -> LOO distance
        self.U = 1.0
        self.n_motor = 0                        # distinct motors among the normals (meta 'motor', else id)
        self.dup_of = {}                        # copy id -> id of the normal that stands for the same motor
        self.state = "s0"
        self.axis_stats = None
        self._fault_s = {}                      # fault id -> score (None for a sample that failed its check)
        self._last = {}                         # rec id -> {"origin", "excl"} of its last analysis (origin = pre_s)

    # ── helpers ─────────────────────────────────────────────────
    def _mark(self):
        StubEngine.THREADS.add(threading.current_thread().name)

    def _table(self, audio, pre_s):
        x = np.asarray(audio, np.float32)[int(round(pre_s * SR)):]
        nseg = len(x) // SR
        T = np.zeros((max(nseg, 0), 30))
        for s in range(nseg):
            X = np.abs(np.fft.rfft(x[s * SR:(s + 1) * SR] * _HANN)) ** 2
            T[s] = [10 * np.log10(X[i].mean() + 1e-12) for i in _IDX]
        if self.noise_p is not None and len(T):
            T = 10 * np.log10(10 ** (T / 10) + 10 ** (self.noise_p / 10))
        return T

    def _axes_raw(self, audio, pre_s):
        x = np.asarray(audio, np.float64)[int(round(pre_s * SR)):]
        if len(x) < SR // 2:
            return {k: None for k in AXES}
        X = np.abs(np.fft.rfft(x[: min(len(x), 4 * SR)])) ** 2
        fr = np.fft.rfftfreq(min(len(x), 4 * SR), 1.0 / SR)
        tot = X[(fr > 50) & (fr < 12000)].sum() + 1e-20
        hi = X[(fr > 2000) & (fr < 12000)].sum() + 1e-20
        band = 10 * np.log10(X[(fr > 100) & (fr < 6000)] + 1e-20)
        k = 25
        med = np.convolve(band, np.ones(k) / k, mode="same")
        prom = float(np.max(band[k:-k] - med[k:-k])) if len(band) > 3 * k else 0.0
        fn = int(0.0025 * SR)
        nfr = len(x) // fn
        e = (x[:nfr * fn].reshape(nfr, fn) ** 2).mean(1) + 1e-20
        crest = 10 * np.log10(np.percentile(e, 99) / np.median(e))
        return {"wobble": 0.3 + 0.01 * (crest % 3), "tone": prom,
                "loud": 10 * np.log10(np.mean(x * x) + 1e-20), "sharp": 10 * np.log10(hi / tot),
                "perc": float(np.clip(crest, 0, 60))}

    def _feat(self, rid, audio, pre_s):
        if rid in self._cache:
            return self._cache[rid]
        f = (self._table(audio, pre_s), self._axes_raw(audio, pre_s))
        self._cache[rid] = f
        return f

    @staticmethod
    def _q(a, b):
        n = min(len(a), len(b))
        if n == 0:
            return None
        return float(np.sqrt(np.mean((a[:n] - b[:n]) ** 2)))

    def _state_of(self, nn, nf):
        if nn >= C.N_FOR_VERDICT:
            return "s2" if nf else "s1n"
        if nn >= 1:
            return "diff"
        return "s1f" if nf else "s0"

    @staticmethod
    def _noise_ok(x):
        """The engine's simplest room-noise checks: not digital silence, at least NOISE_MIN_S long."""
        x = np.asarray(x, np.float64)
        return bool(x.size and float(np.max(np.abs(x))) >= C.CHECK_SILENT and len(x) >= C.NOISE_MIN_S * SR)

    # ── API (ARCH §4) ──────────────────────────────────────────
    def noise_info(self, noise):
        self._mark()
        x = np.asarray(noise, np.float64)
        T = self._table(np.concatenate([np.zeros(0), x]), 0.0) if len(x) >= SR else np.zeros((0, 30))
        prof = T.mean(0) if len(T) else np.full(30, -120.0)
        top = np.argsort(prof)[-2:][::-1]
        centers = np.sqrt(_EDGES[:-1] * _EDGES[1:])
        return {"level_db": _f(10 * np.log10(np.mean(x * x) + 1e-20)), "profile": [_f(v) for v in prof],
                "peaks": [{"hz": _f(centers[i]), "db": _f(prof[i])} for i in top], "ok": self._noise_ok(x)}

    def check(self, audio):
        self._mark()
        x = np.abs(np.asarray(audio, np.float32))
        flags = []
        if x.size == 0 or float(x.max()) < C.CHECK_SILENT:
            flags.append("silent")
        else:
            hot = x >= C.CHECK_CLIP_LEVEL
            if hot.any():
                d = np.diff(np.concatenate([[0], hot.astype(np.int8), [0]]))
                runs = np.nonzero(d == -1)[0] - np.nonzero(d == 1)[0]
                if int(np.sum(runs >= C.CHECK_CLIP_RUN)) >= C.CHECK_CLIP_COUNT:
                    flags.append("clip")
        if len(audio) < int((C.REC_PRE_S + C.ENG_MIN_SEGS) * SR):
            flags.append("short")
        return {"ok": not flags, "flags": flags}

    def apply(self, noise, normals, faults):
        self._mark()
        self._cache.clear()
        # 체크에 실패한 방 소음(무음 · 너무 짧음)은 기준으로 쓰지 않는다 — 엔진과 같은 약속(소음을 안 잰 것과 같다).
        # 소음 표는 이전 적용의 바닥을 더하지 않고 잰다(_table 이 noise_p 를 더한다 — 같은 입력이면 같은 결과)
        self.noise_p = None
        if noise is not None and len(noise) >= SR and self._noise_ok(noise):
            self.noise_p = self._table(noise, 0.0).mean(0)
        # 같은 모터(meta 'motor' 가 같은 녹음)는 먼저 넣은 한 녹음만 기준에 들어간다 — 나머지는 dup_of
        motor = {r[0]: (r[3].get("motor") if r[3].get("motor") is not None else ("id", r[0])) for r in normals}
        first, reps, self.dup_of = {}, [], {}
        for r in normals:
            if motor[r[0]] in first:
                self.dup_of[r[0]] = first[motor[r[0]]]
            else:
                first[motor[r[0]]] = r[0]
                reps.append(r)
        self.normals = [(r[0], r[1]) + self._feat(r[0], r[2], r[3].get("pre_s", C.REC_PRE_S)) for r in reps]
        self.n_motor = len(reps)
        self.d = {}
        for i, (rid, lab, T, _a) in enumerate(self.normals):
            ds = [self._q(T, T2) for j, (r2, _l, T2, _a2) in enumerate(self.normals) if j != i]
            ds = [v for v in ds if v is not None]
            self.d[rid] = min(ds) if ds else None
        vals = [v for v in self.d.values() if v is not None]
        self.U = max(float(np.median(vals)), 1e-6) if vals else None
        n_gate = self.n_motor if self.U is not None else min(self.n_motor, C.N_FOR_VERDICT - 1)
        # 견본: 녹음 체크 실패(판정 기준이 있으면 구간 부족도)는 듣기용 — 점수 · 상태 대수 · 지도 · 제안에서 뺀다
        verdict_ref = n_gate >= C.N_FOR_VERDICT
        self.faults, s_f = [], []
        for r in faults:
            T, a = self._feat(r[0], r[2], r[3].get("pre_s", C.REC_PRE_S))
            chk = self.check(r[2])
            why = chk["flags"][0] if chk["flags"] else None
            D = self._D(T) if why is None else None
            if why is None and verdict_ref and (len(T) < C.ENG_MIN_SEGS or D is None):
                why = "segments"
            st = False                          # 칸만 남아 있다 — 엔진과 같이 늘 False(meta 의 값은 읽지 않는다)
            s_f.append({"id": r[0], "label": r[1],
                        "s": _f(D / self.U) if (why is None and D is not None and self.U) else None,
                        "stored": st, "check": chk, "used": why is None, "reason": why})
            if why is None:
                self.faults.append((r[0], r[1], T, a, st))
        self.state = self._state_of(n_gate, len(self.faults))
        self.axis_stats = self._axis_stats([a for *_x, a in self.normals]) if self.state in ("s1n", "s2") else None
        s_n = []
        for r in normals:
            if r[0] in self.dup_of:
                s_n.append({"id": r[0], "label": r[1], "s": None, "check": {"ok": True, "flags": []},
                            "used": False, "dup_of": self.dup_of[r[0]]})
            else:
                d = self.d.get(r[0])
                s_n.append({"id": r[0], "label": r[1], "s": _f(d / self.U) if (d is not None and self.U) else None,
                            "check": {"ok": True, "flags": []}, "used": True, "dup_of": None})
        self._fault_s = {f["id"]: f["s"] for f in s_f if f["used"]}
        if self.state not in ("s1n", "s2"):
            prop = {"pos": None, "reason": "few_normals"}
        elif not any(f["s"] is not None for f in s_f):
            prop = {"pos": None, "reason": "no_faults"}
        else:
            best = None
            for pos in (-1, 0, 1):
                ring = C.DIAL_RINGS[pos]
                if any(n["s"] is not None and n["s"] > ring for n in s_n):
                    continue
                cut = sum(1 for f in s_f if f["s"] is not None and f["s"] > ring)
                if best is None or cut > best[1]:
                    best = (pos, cut)
            if best is None:
                prop = {"pos": None, "reason": "none"}
            elif best[1] == 0:
                prop = {"pos": None, "reason": "no_split"}
            else:
                prop = {"pos": best[0], "reason": "ok"}
        return {"state": self.state, "n_normal": len(self.normals), "n_motor": self.n_motor,
                "n_fault": len(self.faults),
                "noise": None if self.noise_p is None else {"level_db": None},
                "normals": s_n, "faults": s_f, "proposal": prop, "map": self._map(None, None)}

    def _D(self, T, exclude=()):
        ds = [(self._q(T, T2), r) for r, _l, T2, _a in self.normals if r not in exclude]
        ds = [x for x in ds if x[0] is not None]
        return min(ds)[0] if ds else None

    def _axis_stats(self, axes_list):
        n = len(axes_list)
        out = {}
        for k in AXES:
            v = np.array([a[k] for a in axes_list if a[k] is not None], float)
            if not len(v):
                out[k] = None
                continue
            med = float(np.median(v))
            spread = max(1.4826 * float(np.median(np.abs(v - med))), FLOOR[k]) * np.sqrt(1 + 1 / n)
            margin = max(C.AXIS_MARGIN_K * spread, FLOOR[k])
            lo, hi = float(v.min()), float(v.max())
            out[k] = {"center": med, "spread": float(spread), "band": [lo, hi], "ref": [float(x) for x in v],
                      "edge": [None if SIDE[k] == "up" else lo - margin, hi + margin]}
        return out

    @staticmethod
    def _pairs(ids):
        """Crude but deterministic: first two = most similar, first and last = most different (the engine reads
        them on the distance matrix). Reported on both maps — the pair listening does not stop at 5 normals."""
        return {"near": [ids[0], ids[1]], "far": [ids[0], ids[-1]]} if len(ids) >= 2 else None

    def _map(self, self_pt, s_self):
        if self.state in ("s1n", "s2"):
            pts = []
            for i, (r, l, _T, _a) in enumerate(self.normals):
                s = self.d.get(r)
                pts.append({"id": r, "label": l, "role": "normal", "stored": False,
                            "r": _f(s / self.U) if (s is not None and self.U) else None, "deg": -95.0 + 40 * i,
                            "dir": False, "x": None, "y": None})
            for r, l, _T, _a, st in self.faults:
                pts.append({"id": r, "label": l, "role": "fault", "stored": st,
                            "r": self._fault_s.get(r), "deg": 18.0, "dir": True,
                            "x": None, "y": None})
            m = {"mode": "polar", "rings": {str(k): v for k, v in C.DIAL_RINGS.items()},
                 "points": pts, "pairs": self._pairs([p["id"] for p in pts])}
        else:
            recs = [(r, l, "normal", False, T) for r, l, T, _a in self.normals] + \
                   [(r, l, "fault", st, T) for r, l, T, _a, st in self.faults]
            pts = []
            for i, (r, l, role, st, T) in enumerate(recs):
                ang = 2 * np.pi * i / max(1, len(recs))
                pts.append({"id": r, "label": l, "role": role, "stored": st, "r": None, "deg": None,
                            "dir": False, "x": _f(0.8 * np.cos(ang)), "y": _f(0.8 * np.sin(ang))})
            m = {"mode": "mds" if recs else "empty", "points": pts, "pairs": self._pairs([r[0] for r in recs])}
        if self_pt is not None:
            m["self"] = self_pt
        return m

    def analyse(self, rec_id, label, audio, pre_s, role="test", exclude_ids=()):
        self._mark()
        if self.ANALYSE_SLEEP_S:
            time.sleep(self.ANALYSE_SLEEP_S)
        if self.BUSY_PY_S:
            t_end = time.perf_counter() + self.BUSY_PY_S
            acc = 0
            while time.perf_counter() < t_end:
                acc += 1
        try:
            r = self._analyse(rec_id, label, audio, pre_s, role, exclude_ids)
            self._last[str(rec_id)] = {"origin": r["rec"]["t0_s"], "excl": tuple(exclude_ids or ())}
            while len(self._last) > 64:
                self._last.pop(next(iter(self._last)))
            return r
        except Exception as e:                  # never raises: errors -> hold
            r = self._analyse_empty(rec_id, label, audio, pre_s, role)
            r["verdict"]["hold"] = "segments"
            r["error"] = str(e)
            return r

    def _analyse_empty(self, rec_id, label, audio, pre_s, role):
        return {"rec": {"id": rec_id, "label": label, "role": role, "dur_s": round(len(audio) / SR - pre_s, 3),
                        "pre_s": pre_s, "t0_s": pre_s, "t0_mode": "quiet", "align": "none", "segs": 0,
                        "check": self.check(audio)},
                "state": self.state,
                "verdict": {"kind": "hold", "hold": None, "s": None, "D": None, "U": None, "p": None,
                            "far_ref": None, "far_ratio": None, "ring_in": {"-1": None, "0": None, "1": None}},
                "axes": [{"key": k, "value": None, "valid": False, "unit": UNITS[k], "aux": {}, "z": None,
                          "center": None, "spread": None, "band": None, "edge": [None, None],
                          "side": SIDE[k], "out": False, "ref": [], "trace": []} for k in AXES],
                "map": {"mode": "empty", "points": []}, "diff": None, "box": None,
                "nearest": {"normal": None, "fault": None}, "level": {"dbfs": None, "over_noise_db": None},
                "disp": disp_bundle(audio, pre_s)}

    def _analyse(self, rec_id, label, audio, pre_s, role, exclude_ids):
        chk = self.check(audio)
        excl = set(exclude_ids) | {rec_id}
        excl |= {self.dup_of[e] for e in list(excl) if e in self.dup_of}     # 사본을 빼면 그 모터의 대표도 뺀다
        T = self._table(audio, pre_s)
        ax = self._axes_raw(audio, pre_s)
        refs = [(r, l, T2) for r, l, T2, _a in self.normals if r not in excl]
        D, near = None, None
        if refs and len(T):
            ds = sorted((self._q(T, T2), r, l) for r, l, T2 in refs)
            D, near = ds[0][0], ds[0][1]
        fnear = None
        fds = [(self._q(T, T2), r) for r, l, T2, _a, _st in self.faults if r not in excl]
        fds = [x for x in fds if x[0] is not None]
        if fds:
            fnear = min(fds)[1]
        nn = len(self.normals)
        s = (D / self.U) if (D is not None and nn >= 2 and self.U) else None
        ring_in = {str(k): (None if s is None else bool(s <= v)) for k, v in C.DIAL_RINGS.items()}
        hold = None
        if "silent" in chk["flags"]:
            hold = "silent"
        elif "clip" in chk["flags"]:
            hold = "clip"
        elif len(T) < C.ENG_MIN_SEGS:
            hold = "segments"
        if hold:
            kind = "hold"
        elif self.state in ("s0", "diff"):
            kind = "none"
        elif self.state == "s1f":
            kind = "locked"
        else:
            kind = "in" if ring_in["0"] else "out"
        dmax = max([v for v in self.d.values() if v is not None], default=None)
        far_ref = None
        if dmax:
            far_ref = next((l for r, l, _T, _a in self.normals if self.d.get(r) == dmax), None)
        p = None
        if D is not None and self.d:
            p = (1 + sum(1 for v in self.d.values() if v is not None and v >= D)) / (len(self.d) + 1)
        stats = self.axis_stats
        if stats is None and self.state == "s1f" and self.faults:
            stats = self._axis_stats([a for *_x, a, _st in self.faults])
        axes = []
        for k in AXES:
            v = ax[k]
            st = (stats or {}).get(k)
            z = out = None
            if st and v is not None:
                z = (v - st["center"]) / st["spread"]
                hi_edge = st["edge"][1]
                lo_edge = st["edge"][0]
                out = bool(v > hi_edge or (lo_edge is not None and v < lo_edge)) if self.state in ("s1n", "s2") else False
            axes.append({"key": k, "value": _f(v), "valid": v is not None, "unit": UNITS[k],
                         "aux": {"basis": "pitch"} if k == "wobble" else {},
                         "z": _f(z), "center": _f(st["center"]) if st else None,
                         "spread": _f(st["spread"]) if st else None,
                         "band": st["band"] if st else None, "edge": st["edge"] if st else [None, None],
                         "side": SIDE[k], "out": bool(out), "ref": st["ref"] if st else [],
                         "trace": [_f(v)] * max(len(T), 0)})
        up = [(a["z"], a["key"]) for a in axes if a["z"] is not None and a["z"] > 1.0]
        deg = MAP_DEG[max(up)[1]] if up else 0.0
        self_pt = {"id": rec_id, "label": label, "r": _f(s), "deg": deg if s is not None else None,
                   "dir": bool(up), "x": None if s is not None else 0.0, "y": None if s is not None else 0.0}
        diff = box = None
        if near is not None and len(T):
            Ti = next(T2 for r, l, T2 in refs if r == near)
            S = min(len(T), len(Ti))
            val = (T[:S] - Ti[:S]).T
            allT = np.stack([T2[:S] for _r, _l, T2 in refs if len(T2) >= S])
            flag = np.where(T[:S].T > allT.max(0).T + C.DIFF_MARGIN_DB, 1,
                            np.where(T[:S].T < allT.min(0).T - C.DIFF_MARGIN_DB, -1, 0))
            diff = {"rows": 30, "cols": int(S), "f_edges": [float(e) for e in _EDGES],
                    "val": [[_f(x) for x in row] for row in val], "flag": flag.astype(int).tolist()}
            if np.any(flag != 0):
                rows_hit = np.nonzero(np.any(flag != 0, axis=1))[0]
                cols_hit = np.nonzero(np.any(flag != 0, axis=0))[0]
                # seg_lo · seg_hi = 1-based inclusive 1 s segments counted from rec.t0_s (= pre_s here),
                # the engine's convention (scoring._box)
                box = {"f_lo": float(_EDGES[rows_hit.min()]), "f_hi": float(_EDGES[rows_hit.max() + 1]),
                       "seg_lo": int(cols_hit.min()) + 1, "seg_hi": int(cols_hit.max()) + 1,
                       "mean_db": _f(float(np.mean(val[flag != 0]))), "sign": int(np.sign(np.sum(flag)) or 1)}
        x = np.asarray(audio, np.float64)[int(round(pre_s * SR)):]
        dbfs = 10 * np.log10(np.mean(x * x) + 1e-20) if len(x) else None
        nl = None
        if self.noise_p is not None and dbfs is not None:
            nl = dbfs - 10 * np.log10(np.mean(10 ** (self.noise_p / 10)) * 30 + 1e-20)
        return {"rec": {"id": rec_id, "label": label, "role": role, "dur_s": round(len(audio) / SR - pre_s, 3),
                        "pre_s": float(pre_s), "t0_s": float(pre_s), "t0_mode": "quiet", "align": "ok",
                        "segs": int(len(T)), "check": chk},
                "state": self.state,
                "verdict": {"kind": kind, "hold": hold, "s": _f(s), "D": _f(D), "U": _f(self.U) if nn else None,
                            "p": _f(p), "far_ref": far_ref,
                            "far_ratio": _f(D / dmax) if (D is not None and dmax) else None,
                            "ring_in": ring_in},
                "axes": axes,
                "map": self._map(self_pt, s),
                "diff": diff, "box": box,
                "nearest": {"normal": near, "fault": fnear},
                "level": {"dbfs": _f(dbfs), "over_noise_db": _f(nl)},
                "disp": disp_bundle(audio, pre_s)}

    def variants(self, rec_id, audio, pre_s):
        self._mark()
        ladder = []
        last = self._last.get(str(rec_id)) or {}
        skip = (rec_id,) + tuple(last.get("excl") or ())       # the ids the original analysis skipped
        for db in C.INJECT_DB:
            y = self.inject(audio, db, tuple(C.INJECT_BAND), C.INJECT_FROM_SEG, pre_s, origin_s=last.get("origin"))
            r = self._analyse(f"{rec_id}+{db}", "v", y, pre_s, "test", skip)
            ladder.append({"db": db, "s": r["verdict"]["s"], "deg": r["map"]["self"]["deg"],
                           "dir": r["map"]["self"]["dir"],
                           "in": r["verdict"]["ring_in"], "axes": r["axes"], "diff": r["diff"],
                           "box": r["box"], "disp": r["disp"]})
        return {"rec_id": rec_id, "ladder": ladder}

    def live(self, x_1s):
        self._mark()
        a = self._axes_raw(x_1s, 0.0)
        st = self.axis_stats
        z = [(_f((a[k] - st[k]["center"]) / st[k]["spread"]) if (st and st.get(k) and a[k] is not None) else None)
             for k in AXES]
        return {"values": [_f(a[k]) for k in AXES], "valid": [a[k] is not None for k in AXES], "z": z}

    def display(self, audio, pre_s):
        self._mark()
        return disp_bundle(audio, pre_s)

    def ab_audio(self, a, b, band):
        self._mark()
        n = int(C.AB_PART_S * SR)
        o = min(int(2 * SR), max(0, min(len(a), len(b)) - n))
        A, B = np.asarray(a[o:o + n], np.float32), np.asarray(b[o:o + n], np.float32)
        if band is not None:
            from scipy.signal import butter, sosfiltfilt
            sos = butter(4, [band[0], min(band[1], SR / 2 - 100)], btype="bandpass", fs=SR, output="sos")
            A, B = sosfiltfilt(sos, A).astype(np.float32), sosfiltfilt(sos, B).astype(np.float32)
        return np.concatenate([A, B] * C.AB_REPEAT).astype(np.float32)

    def inject(self, audio, gain_db, band=(3000, 7000), from_seg=C.INJECT_FROM_SEG, pre_s=C.REC_PRE_S,
               origin_s=None, rec_id=None):
        """Band gain from segment `from_seg` (1-based, counted from the origin) on. Origin: origin_s, else the
        origin of rec_id's last analysis, else pre_s (the stub's t0)."""
        self._mark()
        x = np.asarray(audio, np.float32).copy()
        band = tuple(band) if band is not None else tuple(C.INJECT_BAND)
        from_seg = int(from_seg) if from_seg is not None else int(C.INJECT_FROM_SEG)
        pre_s = float(pre_s) if pre_s is not None else float(C.REC_PRE_S)
        if origin_s is None and rec_id is not None:
            origin_s = (self._last.get(str(rec_id)) or {}).get("origin")
        if origin_s is None:
            origin_s = pre_s
        s0 = max(0, int(round((float(origin_s) + (from_seg - 1) * C.ENG_SEG_S) * SR)))
        if s0 >= len(x):
            return x
        seg = x[s0:]
        X = np.fft.rfft(seg)
        f = np.fft.rfftfreq(len(seg), 1.0 / SR)
        g = np.ones_like(f)
        g[(f >= band[0]) & (f <= band[1])] = 10 ** (gain_db / 20)
        x[s0:] = np.fft.irfft(X * g, n=len(seg)).astype(np.float32)
        return x

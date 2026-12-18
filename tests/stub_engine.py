"""Instant fake engine (v2 API and schemas) for the pipeline tests — never imported by app/.

Same calls and the same result fields as app/engine/engine.py (ENGINE_v2), but the only thing it hears is the loudness
of each 10 s window, so a test decides the verdict with the level of the sound it feeds in:
  T(window) = |level - median level of the reference units| in dB   (units: blocks of the one motor, or one per motor)
  thr       = max(1, the largest T among the reference units themselves)
  r         = T / thr, inside when r <= margin (the dial) - the same rule as the real engine
Windows are flagged "silent" (peak < 1e-5) or "clip" (peak >= 0.999), a take is held like the real one
(short < 10 s, the flag when most windows are flagged, few < 2 valid).

Knobs (per instance, changed by the tests while it runs):
  delay      {"window" | "finish" | "analyse" | "apply" | "variants" | "check" | "live": seconds}
  hold       {the same names: threading.Event}: that call waits for the event
  fail       {the same names}: that call raises
  bad_apply  True: apply() fails like the real one - the previous reference stays, its info comes back with "error"
  v24        False: leave out the fields that came with engine v2.4 (windows[].ring_in · .take, take.n_block_valid, fixed)
  calls      [(name, take id or None, thread name, dial position)] - the backend must use one engine thread only
"""
import base64
import hashlib
import math
import threading
import time

import numpy as np

from app import config as C

AXES = ("wobble", "tone", "loud", "sharp", "perc")
UNITS = {"wobble": "%", "tone": "dB", "loud": "dB", "sharp": "dB", "perc": "%"}
SIDES = {"wobble": "up", "tone": "up", "loud": "both", "sharp": "both", "perc": "up"}
WIN_N, HOP_N = int(C.ANA_WIN_S * C.SR), int(C.ANA_HOP_S * C.SR)
EVERY = int(round(C.ANA_WIN_S / C.ANA_HOP_S))          # blocks = windows 0, 4, 8, ...
NO_RING = {str(p): None for p in C.DIAL_POS}
MARGINS = {str(p): float(C.RANK_MARGIN[p]) for p in C.DIAL_POS}


def _r3(v):
    return None if v is None or not math.isfinite(v) else round(float(v), 3)


def _db(x):
    return 20.0 * math.log10(float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) + 1e-9) if len(x) else -180.0


class StubEngine:
    name, version = "motor-stub", "test"
    embedding, embedding_note = True, None
    provisional = True

    def __init__(self, delay=None, fail=()):
        self.dial_pos = C.DIAL_DEFAULT
        self.delay, self.hold, self.fail, self.calls = dict(delay or {}), {}, set(fail), []
        self.bad_apply, self.v24 = False, True
        self.live_windows = {}                          # take id -> {idx: window record}
        self._set([], [], None)

    # -- helpers ---------------------------------------------------------------------------------------------------
    def _enter(self, name, take_id=None):
        self.calls.append((name, take_id, threading.current_thread().name, self.dial_pos))
        if self.delay.get(name):
            time.sleep(self.delay[name])
        if name in self.hold:
            self.hold[name].wait(20)
        if name in self.fail:
            raise RuntimeError(f"stub {name} failed on purpose")

    def _win(self, x, k):
        peak = float(np.abs(x).max()) if len(x) else 0.0
        flags = ["silent"] if peak < 1e-5 else (["clip"] if peak >= 0.999 else [])
        return {"idx": k, "t_s": k * C.ANA_HOP_S, "lev": _db(x), "ok": not flags, "flags": flags}

    def _wins(self, audio):
        n = (len(audio) - WIN_N) // HOP_N + 1 if len(audio) >= WIN_N else 0
        return [self._win(audio[k * HOP_N:k * HOP_N + WIN_N], k) for k in range(n)]

    def _take_check(self, wins):
        valid = [w for w in wins if w["ok"]]
        counts = {}
        for w in wins:
            for f in w["flags"]:
                counts[f] = counts.get(f, 0) + 1
        hold = None
        if not wins:
            hold = "short"
        elif counts and len(valid) * 2 < len(wins):
            hold = max(counts, key=counts.get)
        elif len(valid) < C.TAKE_MIN_VALID:
            hold = "few"
        return {"ok": hold is None, "flags": [hold] if hold else [], "n_win": len(wins), "n_valid": len(valid),
                "counts": counts}

    def _rows(self, takes):
        rows, seen = [], {}
        for rid, label, audio, meta in takes:
            wins = self._wins(audio)
            chk = self._take_check(wins)
            blocks = [w for w in wins if w["idx"] % EVERY == 0]
            sha = hashlib.sha1(np.asarray(audio, np.float32).tobytes()).hexdigest()
            dup = seen.get(sha)
            seen.setdefault(sha, rid)
            good = [w for w in blocks if w["ok"]]
            why = chk["flags"][0] if chk["flags"] else ("dup" if dup else None)
            rows.append({"id": rid, "label": label, "motor": (meta or {}).get("motor") or rid, "dur_s": round(len(audio) / C.SR, 3),
                         "n_win": len(wins), "n_block": len(blocks), "n_valid": chk["n_valid"], "n_block_valid": len(good),
                         "used": why is None, "check": chk, "reason": why, "dup_of": dup, "T": None, "r": None,
                         "_lev": float(np.median([w["lev"] for w in good])) if good else None,
                         "_blocks": good, "_sha": sha})
        return rows

    def _set(self, normals, samples, noise):
        """units, centre and threshold of the applied reference."""
        self.normals, self.samples, self.noise = normals, samples, noise
        used = [r for r in normals if r["used"]]
        motors = list(dict.fromkeys(r["motor"] for r in used))
        n_block = sum(r["n_block_valid"] for r in used)
        self.state, self.scene = ("s0", None) if not any(r["used"] for r in samples) else ("faults", None)
        if used:
            self.state, self.scene = "diff", None
            if len(motors) >= C.N_FOR_VERDICT:
                self.state, self.scene = "range", "M"
            elif len(motors) == 1 and n_block >= C.BASE_MIN_BLOCKS:
                self.state, self.scene = "base", "S"
        if self.scene == "S":
            self.units = [(f"{r['id']}@{b['idx']}", f"{r['label']} {b['t_s']:g}s", "block", r["id"], b["t_s"], b["lev"])
                          for r in used for b in r["_blocks"]]
        elif self.scene == "M":
            self.units = [(rs[0]["id"], rs[0]["label"], "motor", rs[0]["id"], None, float(np.median([r["_lev"] for r in rs])))
                          for rs in ([r for r in used if r["motor"] == m] for m in motors)]
        else:
            self.units = []
        self.motors, self.n_block = motors, n_block
        levs = [u[5] for u in self.units]
        self.centre = float(np.median(levs)) if levs else None
        self.thr = max([1.0] + [abs(v - self.centre) for v in levs]) if levs else None
        for r in used + [r for r in samples if r["used"]]:
            if self.thr:
                r["T"] = _r3(abs(r["_lev"] - self.centre)); r["r"] = _r3(abs(r["_lev"] - self.centre) / self.thr)

    def _rec_win(self, w):
        r = abs(w["lev"] - self.centre) / self.thr if self.thr and w["ok"] else None
        return dict(w, T=None if r is None else r * self.thr, r=r)

    def _kind(self, r, hold):
        if self.state == "faults":
            return "locked"
        if self.thr is None:
            return "none"
        if hold or r is None:
            return "hold"
        return "in" if r <= C.RANK_MARGIN[self.dial_pos] else "out"

    def _rings(self, r):
        return dict(NO_RING) if r is None else {str(p): bool(r <= C.RANK_MARGIN[p]) for p in C.DIAL_POS}

    def _sum(self, wins):
        """(kind, hold, r, T, votes) of a take so far: the median over its valid windows."""
        hold = (self._take_check(wins)["flags"] or [None])[0]
        rs = [w["r"] for w in wins if w["r"] is not None]
        r = float(np.median(rs)) if rs and not hold else None
        return self._kind(r, hold), hold, r, None if r is None else r * self.thr, rs

    def _so_far(self, wins):
        """The take after these windows - what the live window.take and the result's windows[].take both say."""
        kind, hold, r, _, rs = self._sum(wins)
        out = {"n_valid": len(rs), "n_block_valid": sum(1 for w in wins if w["ok"] and w["idx"] % EVERY == 0), "kind": kind, "hold": hold,
               "r": _r3(r), "provisional": sum(1 for w in wins if w["idx"] % EVERY == 0) < 2, "ring_in": self._rings(r)}
        if not self.v24:
            del out["n_block_valid"]
        return out

    def _fixed(self):
        """Is the denominator the smallest width set in advance? (v2.4)"""
        f = None if self.thr is None else self.thr == 1.0
        return {"fixed": {"emb": f, "band": f}} if self.v24 else {}

    def _level(self, db):
        return {"dbfs": round(db, 1), "over_noise_db": round(db - self.noise["level_db"], 1) if self.noise else None}

    def _axes(self, n):
        ref = [0.0] * len(self.units)
        return [{"key": k, "value": 0.0, "valid": True, "unit": UNITS[k], "aux": {"mode": "dbfs"} if k == "loud" else {},
                 "z": 0.0 if ref else None, "center": 0.0 if ref else None, "spread": 1.0 if ref else None,
                 "band": [-1.0, 1.0] if ref else None, "edge": [None if SIDES[k] == "up" else -2.0, 2.0] if ref else [None, None],
                 "side": SIDES[k], "out": False, "ref": ref, "dist": [0.0] * n} for k in AXES]

    def _map(self):
        pts = [{"id": u[0], "label": u[1], "role": "normal", "kind": u[2], "take_id": u[3], "t_s": u[4],
                "r": _r3(abs(u[5] - self.centre) / self.thr), "deg": 0.0, "dir": False, "x": None, "y": None}
               for u in self.units]
        return {"mode": "polar" if pts else "empty", "rings": dict(MARGINS) if pts else None, "points": pts, "pairs": None}

    # -- the engine API ----------------------------------------------------------------------------------------------
    def info(self):
        return {"name": self.name, "version": self.version, "embedding": self.embedding, "embedding_note": self.embedding_note,
                "window_s": C.ANA_WIN_S, "hop_s": C.ANA_HOP_S, "block_every": EVERY, "margins": dict(MARGINS), "provisional": True}

    def apply(self, noise, normals, samples):
        self._enter("apply")
        if self.bad_apply:
            return dict(self._applied_info(), error="apply_failed")
        self._set(self._rows(normals), self._rows(samples), self.noise_info(noise) if noise is not None else None)
        return self._applied_info()

    def _applied_info(self):
        pub = [{k: v for k, v in r.items() if not k.startswith("_")} for r in self.normals]
        for r in pub:
            r["motor_no"] = self.motors.index(r["motor"]) + 1 if r["used"] else None
        smp = [dict({k: v for k, v in r.items() if not k.startswith("_")}, ring_in=self._rings(r["r"])) for r in self.samples]
        used = [r for r in self.normals if r["used"]]
        has = any(r["used"] for r in self.samples)
        reason = "no_faults" if not has else ("ok" if self.thr else "few_normals")
        return {"state": self.state, "scene": self.scene, "has_samples": has, "embedding": self.embedding,
                "n_motor": len(self.motors), "n_take": len(used), "n_win": sum(r["n_win"] for r in used), "n_block": self.n_block,
                "n_sample": sum(1 for r in self.samples if r["used"]), "unit": {"S": "block", "M": "motor"}.get(self.scene),
                "n_unit": len(self.units) or None, "thr": _r3(self.thr) if self.thr else None, "U": {"emb": 1.0, "band": 1.0},
                "margins": dict(MARGINS), "floored": bool(self.thr == 1.0), "outlier": None,
                "noise": dict(self.noise, used=True, over_db=None) if self.noise else None,
                "normals": pub, "samples": smp, "proposal": {"pos": 0 if reason == "ok" else None, "reason": reason},
                "axes": self._axes(0) if self.state != "s0" else None, "map": self._map()}

    def noise_info(self, noise):
        self._enter("noise_info")
        ok = noise is not None and len(noise) >= C.NOISE_MIN_S * C.SR
        return {"level_db": round(_db(noise), 1) if ok else None, "profile": [-60.0] * C.ENG_NBANDS if ok else None, "peaks": [],
                "ok": bool(ok), "flags": [] if ok else ["short"], "dur_s": 0.0 if noise is None else round(len(noise) / C.SR, 3)}

    def check(self, audio):
        self._enter("check")
        wins = self._wins(audio)
        blocks = [w for w in wins if w["idx"] % EVERY == 0]
        return dict(self._take_check(wins), dur_s=round(len(audio) / C.SR, 3), n_block=len(blocks),
                    n_block_valid=sum(1 for w in blocks if w["ok"]))

    def window(self, take_id, x_10s, idx, t_s=None, role="test", meta=None):
        self._enter("window", take_id)
        w = self._win(x_10s, int(idx))
        if int(idx) == 0:                               # a new take, or the same one again under a new reference
            self.live_windows[take_id] = {}
        wins = self.live_windows.setdefault(take_id, {})
        wins[int(idx)] = w
        w, far = self._rec_win(w), [self._rec_win(wins[k]) for k in sorted(wins)]
        (_, _, r, T, rs), so_far, m = self._sum(far), self._so_far(far), C.RANK_MARGIN[self.dial_pos]
        return {"take_id": take_id, "idx": int(idx), "t_s": float(w["t_s"] if t_s is None else t_s), "role": role,
                "state": self.state, "scene": self.scene, "embedding": self.embedding,
                "check": {"ok": w["ok"], "flags": w["flags"]}, "steady": {"f0_hz": None, "f0_rel": None, "level_db": 0.0},
                "axes": {k: {"value": 0.0, "z": None} for k in AXES},
                "scores": {"emb": _r3(w["r"]), "band": _r3(w["r"]), "r_emb": _r3(w["r"]), "r_band": _r3(w["r"]), "axes": 0.0,
                           "T": _r3(w["T"]), "r": _r3(w["r"]), "thr": _r3(self.thr) if self.thr else None, "top": "band",
                           "top_axis": "loud"},
                "ring_in": self._rings(w["r"]), "kind": self._kind(w["r"], None if w["ok"] else w["flags"][0]),
                "provisional": so_far["provisional"],
                "take": dict(so_far, n_win=len(wins), T=_r3(T), G_emb=_r3(r), G_band=_r3(r), r_emb=_r3(r), r_band=_r3(r), top="band",
                             top_axis="loud", n_in=sum(1 for v in rs if v <= m), n_out=sum(1 for v in rs if v > m), **self._fixed()),
                "level": self._level(w["lev"])}

    def _result(self, take_id, label, audio, role):
        wins = [self._rec_win(w) for w in self._wins(audio)]
        kind, hold, r, T, rs = self._sum(wins)
        chk, judged = self._take_check(wins), kind in ("in", "out")
        m = C.RANK_MARGIN[self.dial_pos]
        used = [x for x in self.normals if x["used"] and x["_lev"] is not None]
        lev = float(np.median([w["lev"] for w in wins])) if wins else _db(audio)
        near = min(used, key=lambda x: abs(x["_lev"] - lev))["id"] if used else None
        smp = [x for x in self.samples if x["used"] and x["_lev"] is not None and x["id"] != take_id]
        sha = hashlib.sha1(np.asarray(audio, np.float32).tobytes()).hexdigest()
        return {"rec": {"id": take_id, "label": label, "role": role, "dur_s": round(len(audio) / C.SR, 3), "n_win": len(wins),
                        "n_block": sum(1 for w in wins if w["idx"] % EVERY == 0), "n_valid": chk["n_valid"],
                        "n_block_valid": sum(1 for w in wins if w["idx"] % EVERY == 0 and w["ok"]), "check": chk},
                "state": self.state, "scene": self.scene, "embedding": self.embedding,
                "verdict": {"kind": kind, "hold": hold if kind == "hold" else None, "r": _r3(r), "T": _r3(T),
                            "thr": _r3(self.thr) if self.thr else None, "G_emb": _r3(r), "G_band": _r3(r), "r_emb": _r3(r),
                            "r_band": _r3(r), "A": 0.0, "top": "band" if judged else None, "top_axis": "loud" if judged else None,
                            "n_in": sum(1 for v in rs if v <= m) if judged else None,
                            "n_out": sum(1 for v in rs if v > m) if judged else None, "ring_in": self._rings(r),
                            "margin": m if judged else None, "far_ref": self.units[0][1] if judged else None, "far_ratio": _r3(r),
                            "provisional": False, "unit_based": any(x["_sha"] == sha for x in used), **self._fixed()},
                "axes": self._axes(len(wins)),
                "windows": [{"idx": w["idx"], "t_s": w["t_s"], "check": {"ok": w["ok"], "flags": w["flags"]}, "vote": w["r"] is not None,
                             "T": _r3(w["T"]), "r": _r3(w["r"]), "emb": _r3(w["r"]), "band": _r3(w["r"]), "r_emb": _r3(w["r"]),
                             "r_band": _r3(w["r"]), "axes": [0.0] * 5, "steady": {"f0_rel": None, "level_db": 0.0},
                             "near": {"id": near, "t_s": 0.0} if near else None, "ref": False,
                             **({"ring_in": self._rings(w["r"]), "take": self._so_far(wins[:i + 1])} if self.v24 else {})}
                            for i, w in enumerate(wins)],
                "map": dict(self._map(), self={"id": take_id, "label": label, "r": _r3(r), "deg": 90.0, "dir": True, "x": None,
                                               "y": None, "trail": [_r3(w["r"]) for w in wins]}),
                "diff": None, "box": None, "nearest": {"normal": near, "t_s": 0.0 if near else None, "sample": smp[0]["id"] if smp else None},
                "level": self._level(lev), "disp": self.display(audio)}

    def finish(self, take_id, label, audio, role="test", meta=None):
        self._enter("finish", take_id)
        self.live_windows.pop(take_id, None)
        return self._result(take_id, label, audio, role)

    def analyse(self, take_id, label, audio, role="test", meta=None):
        self._enter("analyse", take_id)
        return self._result(take_id, label, audio, role)

    def variants(self, take_id, audio):
        self._enter("variants", take_id)
        res = self._result(take_id, "", audio, "test")
        base, why = res["verdict"], None
        if not self.thr:
            why = "state"
        elif any(x["used"] for x in self.samples):
            why = "samples"
        elif base["kind"] == "hold":
            why = "hold"
        elif res["rec"]["n_block_valid"] < C.TAKE_MIN_VALID:
            why = "short"                               # no two 10 s pieces that share no sound
        rows = []
        for db in C.INJECT_DB if why is None else ():
            r = (base["r"] or 0.0) + db
            rows.append({"db": db, "r": _r3(r), "T": _r3(r * self.thr), "kind": self._kind(r, None), "hold": None, "ring_in": self._rings(r),
                         "G_emb": r, "G_band": r, "r_emb": r, "r_band": r, "top": "band", "top_axis": "sharp", "deg": 18.0, "dir": True,
                         "axes": self._axes(1), "diff": None, "box": None, "disp": self.display(audio)})
        return {"take_id": take_id, "band": list(C.INJECT_BAND), "windows": None if why else "blocks", "r0": None if why else base["r"],
                "ladder": rows, "reason": why}

    def live(self, x_1s):
        self._enter("live")
        return {"values": [_db(x_1s)] * 5, "valid": [True] * 5, "z": [None] * 5}

    def display(self, audio):
        cols = 10
        return {"env": [[-0.1, 0.1]] * cols, "spec": base64.b64encode(bytes(C.DISP_ROWS * cols)).decode(), "cols": cols,
                "rows": C.DISP_ROWS, "hop_s": round(len(audio) / C.SR / cols, 4), "dur_s": round(len(audio) / C.SR, 3),
                "f_lo": C.DISP_FMIN, "f_hi": C.DISP_FMAX}

    def ab_audio(self, a, b, band=None, start_a=None, start_b=None):
        self._enter("ab_audio")
        n = int(C.AB_PART_S * C.SR)
        return np.concatenate([np.asarray(a[:n]), np.asarray(b[:n])] * C.AB_REPEAT).astype(np.float32)

    def inject(self, audio, gain_db, band=None):
        self._enter("inject")
        return np.clip(np.asarray(audio, np.float32) * 10 ** (gain_db / 20.0), -1.0, 1.0)

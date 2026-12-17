"""Dev fixtures for the web page: synthetic WebSocket messages (ARCH sections 5-6) for every demo state.

    python tests/web_fixtures/make_fixtures.py          (run from the repo root)

Writes s0.json, diff.json, s1n.json, s1f.json, s2.json next to this file. Each file holds
{"messages": [...], "recs": {id: GET /rec/{id} body}, "live": {...}} and is replayed by
fixture.js when the page is opened with ?fixture=<name> (no server needed).

모든 소리는 이 스크립트가 만든 합성 모터 소리다(실제 녹음 없음). 숫자(점수 · 5축 값)는 화면을 시험하려고 넣은 예시다 —
엔진이 낸 값이 아니다. 표시 묶음(disp)만은 실제 app/display.py 로 만든다(실시간 화면과 같은 격자 · 색).

'다른 부분' 상자(box)의 seg_lo / seg_hi 는 엔진과 같이 1부터 센 1초 구간, 양 끝 포함이다(구간 k = 모터 시작 뒤
k−1 … k 초). 합성 소리 · 차이 지도는 0부터 센 칸(from_s · from_col)으로 만들므로 상자는 seg_lo = from_col + 1 이다.
감도 시연의 섞은 변화도 엔진 inject 처럼 모터 시작 뒤 (INJECT_FROM_SEG − 1) 초부터 넣는다.
"""
import base64
import importlib
import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def load_app():
    """Import app.config / app.display by file location (no sys.path change)."""
    spec = importlib.util.spec_from_file_location("app", REPO / "app" / "__init__.py",
                                                  submodule_search_locations=[str(REPO / "app")])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["app"] = mod
    spec.loader.exec_module(mod)
    return importlib.import_module("app.config"), importlib.import_module("app.display")


C, D = load_app()
SR = C.SR
PRE, DUR = C.REC_PRE_S, C.REC_S
AXES = ("wobble", "tone", "loud", "sharp", "perc")
AX_DEG = {"wobble": -126.0, "tone": 162.0, "loud": 90.0, "sharp": 18.0, "perc": -54.0}
ADJ = {"wobble": ("perc", "tone"), "tone": ("loud", "wobble"), "loud": ("sharp", "tone"),
       "sharp": ("perc", "loud"), "perc": ("wobble", "sharp")}
RINGS = {"-1": 2.4, "0": 1.8, "1": 1.4}
INJ_COL = int(C.INJECT_FROM_SEG) - 1          # 섞은 변화가 시작하는 0부터 센 칸(엔진: origin + (from_seg-1)·seg_s)


# ── synthetic motor runs ───────────────────────────────────────────
def room_noise(n, rng, level_db=-62.0):
    w = rng.standard_normal(n)
    X = np.fft.rfft(w)
    f = np.fft.rfftfreq(n, 1 / SR)
    f[0] = 1.0
    X /= np.sqrt(f / 100.0)
    x = np.fft.irfft(X, n)
    x *= 10 ** (level_db / 20) / (np.std(x) + 1e-12)
    t = np.arange(n) / SR
    x += 10 ** (-50 / 20) * 1.414 * np.sin(2 * np.pi * 60 * t)          # 방의 웅 소리
    x += 10 ** (-66 / 20) * 1.414 * np.sin(2 * np.pi * 1200 * t + 0.3)  # 다른 장비의 삐 소리
    return x


def band_gain(x, lo, hi, gain_db):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    g = np.ones_like(f)
    g[(f >= lo) & (f <= hi)] = 10 ** (gain_db / 20)
    return np.fft.irfft(X * g, len(x))


def motor(seed, level_db=0.0, boost=None, impacts=None, tone=None, head_quiet=True):
    """One run: 1 s room-noise head, then 11 speed steps of 0.9-1.3 s (off the 1 s analysis grid)."""
    rng = np.random.default_rng(seed)
    n = int((PRE + DUR + 0.2) * SR)
    x = room_noise(n, rng)
    t0 = int((PRE + rng.uniform(0.0, 0.04)) * SR) if head_quiet else 0
    dwell = rng.uniform(0.9, 1.3, 11)
    dwell *= DUR / dwell.sum()
    edges = t0 + np.concatenate([[0], np.cumsum(dwell)]) * SR
    f0 = np.zeros(n)
    amp = np.zeros(n)
    for k in range(11):
        a, b = int(edges[k]), int(min(n, edges[k + 1]))
        f0[a:b] = 70.0 + 13.0 * k + rng.normal(0, 0.4)
        amp[a:b] = 10 ** ((-40.0 + 1.3 * k + level_db) / 20)
    f0[int(edges[-1]):] = f0[int(edges[-1]) - 1]
    amp[int(edges[-1]):] = amp[int(edges[-1]) - 1]
    sm = np.ones(int(0.03 * SR)) / int(0.03 * SR)
    f0 = np.convolve(f0, sm, mode="same")
    amp = np.convolve(amp, sm, mode="same")
    amp[:t0] = 0.0
    phi = 2 * np.pi * np.cumsum(f0) / SR
    m = np.zeros(n)
    for h in range(1, 61):
        m += (1.0 / h ** 0.85) * np.sin(h * phi + rng.uniform(0, 2 * np.pi))
    m *= amp
    hiss = band_gain(rng.standard_normal(n), 1000, 9000, 0.0)
    m += hiss / (np.std(hiss) + 1e-12) * amp * 0.06
    kick = np.zeros(n)
    kick[t0:t0 + int(0.09 * SR)] = np.hanning(int(0.18 * SR))[int(0.09 * SR):][:len(kick[t0:t0 + int(0.09 * SR)])]
    m *= 1.0 + 1.5 * kick                                                    # 기동 순간
    if boost:
        lo, hi, db, from_s = boost                    # 모터 시작 from_s 초 뒤부터 (0부터 센 칸 = 엔진 구간 번호 - 1)
        b = band_gain(m, lo, hi, db) - m
        w = np.zeros(n)
        s0 = int(t0 + from_s * SR)
        w[s0:] = 1.0
        ramp = int(0.05 * SR)
        w[s0:s0 + ramp] = np.linspace(0, 1, ramp)
        m += b * w
    if impacts:
        rate, db = impacts
        hit = np.zeros(n)
        for p in np.arange(t0 + 0.5 * SR, n - 0.01 * SR, SR / rate):
            hit[int(p)] = 1.0
        ring = np.exp(-np.arange(int(0.004 * SR)) / (0.0008 * SR)) * np.sin(2 * np.pi * 4500 * np.arange(int(0.004 * SR)) / SR)
        m += np.convolve(hit, ring, mode="same") * 10 ** (db / 20)
    if tone:
        hz, db = tone
        tt = np.arange(n) / SR
        m += (amp > 0) * 10 ** (db / 20) * np.sin(2 * np.pi * hz * tt)
    return np.clip(x + m, -1, 1).astype(np.float32)


def disp(audio):
    return D.disp_bundle(audio, PRE)


# ── example numbers (illustrative, same spirit as the agreed mock) ───
AX_C = {"wobble": 0.35, "tone": 8.0, "loud": 0.0, "sharp": -14.0, "perc": 12.0}
AX_S = {"wobble": 0.08, "tone": 1.5, "loud": 0.9, "sharp": 0.7, "perc": 1.5}
UNIT = {"wobble": "%", "tone": "dB", "loud": "dB", "sharp": "dB", "perc": "%"}
SIDE = {"wobble": "up", "tone": "up", "loud": "both", "sharp": "both", "perc": "up"}
NZ = [[-0.8, 0.4, -0.9, -0.5, 0.6], [0.3, -1.0, 0.2, -1.1, -0.7], [1.1, 0.9, 0.6, 0.2, 1.2],
      [-1.2, 1.3, 1.2, 1.6, 0.3], [0.5, -0.6, -0.3, 0.4, -1.0], [0.2, 0.8, 0.5, 1.1, 0.9]]
N_S = [0.7, 0.8, 0.9, 1.6, 1.0, 1.2]
N_ANG = [-95.0, 160.0, -150.0, 60.0, 105.0, -20.0]


def r3(v):
    return None if v is None else round(float(v), 3)


def aux_of(key, extra=None):
    a = {"wobble": {"basis": "pitch"}, "tone": {"hz": 4200.0}, "loud": {"mode": "delta"},
         "sharp": {"band_hz": [3000.0, 7000.0], "delta_db": 5.8}, "perc": {"rep_hz": 115.0}}[key]
    a = dict(a)
    if extra:
        a.update(extra.get(key, {}))
    return a


def axes_ref(z, ref_z, center=AX_C, spread=AX_S, margin=True, seed=0, aux=None, judge=True, trace=True):
    """Axis objects with a reference band (normals or today's faults). z = this recording."""
    rng = np.random.default_rng(seed)
    out = []
    for k, key in enumerate(AXES):
        c, s = center[key], spread[key]
        rz = [r[k] for r in ref_z]
        lo, hi = min(rz), max(rz)
        mg = max(0.6, 0.0)
        edge = [None, None]
        if margin:
            edge[1] = c + (hi + mg) * s
            if SIDE[key] == "both":
                edge[0] = c + (lo - mg) * s
        is_out = bool(judge and margin and (z[k] > hi + mg or (SIDE[key] == "both" and z[k] < lo - mg)))
        val = c + z[k] * s
        out.append({"key": key, "value": r3(val), "valid": True, "unit": UNIT[key], "aux": aux_of(key, aux),
                    "z": r3(z[k]), "center": r3(c), "spread": r3(s), "band": [r3(c + lo * s), r3(c + hi * s)],
                    "edge": [r3(edge[0]), r3(edge[1])], "side": SIDE[key], "out": is_out,
                    "ref": [r3(c + v * s) for v in rz],
                    "trace": [r3(val + rng.normal(0, 0.25 * s)) for _ in range(11)] if trace else []})
    return out


def axes_free(values, seed=0, ref=None, loud_mode="dbfs"):
    """No reference: value + per-segment trace only (s0, diff)."""
    rng = np.random.default_rng(seed)
    out = []
    for k, key in enumerate(AXES):
        v = values[k]
        sd = {"wobble": 0.05, "tone": 0.8, "loud": 1.2, "sharp": 0.5, "perc": 1.0}[key]
        out.append({"key": key, "value": r3(v), "valid": True, "unit": UNIT[key],
                    "aux": aux_of(key, {"loud": {"mode": loud_mode}}),
                    "z": None, "center": None, "spread": None, "band": None, "edge": [None, None],
                    "side": SIDE[key], "out": False, "ref": [r3(x) for x in (ref[k] if ref else [])],
                    "trace": [r3(v + rng.normal(0, sd) + (1.2 * i / 10 if key == "loud" else 0)) for i in range(11)]})
    return out


def zdir(zd):
    """Direction rule of ENGINE_v1 6: spoke of the largest raised axis, tilted <= 20 deg to a raised neighbour."""
    k = max(AXES, key=lambda a: abs(zd[a]))
    a = AX_DEG[k]
    best = None
    for nb in ADJ[k]:
        if zd[nb] > 0 and (best is None or zd[nb] > zd[best]):
            best = nb
    if best is not None:
        tilt = 20.0 * min(1.0, zd[best] / abs(zd[k]))
        d = (AX_DEG[best] - a + 540.0) % 360.0 - 180.0
        a += tilt if d > 0 else -tilt
    return round(a, 1)


def zd(z):
    return dict(zip(AXES, z))


def diff_grid(seed, band=None, peak=0.0, from_col=3, cold=False, cols=11):
    """30 bands x cols segments; flag = +1 / -1 outside the normals by 3 dB (row 0 = lowest band)."""
    rng = np.random.default_rng(seed)
    edges = np.geomspace(50.0, 12000.0, 31)
    centers = np.sqrt(edges[:-1] * edges[1:])
    val = rng.normal(0.0, 0.9, (30, cols))
    if band:
        for r, fc in enumerate(centers):
            if band[0] <= fc <= band[1]:
                w = 1.0 - 0.35 * abs(math.log10(fc) - math.log10(math.sqrt(band[0] * band[1]))) / 0.19
                for c in range(from_col, cols):
                    val[r, c] += peak * w * (0.78 + 0.22 * (c - from_col) / max(1, cols - 1 - from_col))
    if cold:
        for r, fc in enumerate(centers):
            if 250 <= fc <= 420:
                val[r, 7:10] -= 3.6
    flag = np.where(val >= 3.0, 1, np.where(val <= -3.0, -1, 0))
    return {"rows": 30, "cols": cols, "f_edges": [round(float(e), 2) for e in edges],
            "val": [[round(float(v), 2) for v in row] for row in val], "flag": flag.astype(int).tolist()}


APPLIED_REV = 4
NOISE_ID = "R0000"                            # 셋업 · 적용본의 방 소음 녹음 id — 결과의 level.noise_id 와 같다(r86 K1)


def setup_msg(state, noise=True, normals=(), faults=(), unlocked=None, proposal=None, order=None, rev=12, applied_rev=APPLIED_REV,
              applied_map=None):
    prof = None
    if noise:
        fb = np.geomspace(50, 12000, 30)
        prof = [round(float(-52 - 18 * math.log10(f / 50) / math.log10(240) - (0 if f > 80 else -8 if f < 70 else 0)), 1) for f in fb]
        prof[2] = -44.0
        prof[17] = -60.5
    peaks = [{"hz": 60.0, "db": -44.0}, {"hz": 1200.0, "db": -60.5}] if noise else []
    # 적용본 목록(엔진이 실제로 쓴 것, used) · 서로 다른 모터 수(n_motor) — 서버 setup 스냅숏과 같은 모양
    a_norm = [{"id": x["id"], "label": x["label"], "s": x.get("s"), "used": True, "check": x.get("check") or ok(),
               "stored": False} for x in normals]
    a_fault = [{"id": x["id"], "label": x["label"], "s": x.get("s"), "used": True, "check": x.get("check") or ok(),
                "stored": False} for x in faults]
    return {"type": "setup", "setup_rev": rev, "applied_rev": applied_rev, "dirty": False, "busy": None,
            "noise": {"done": bool(noise), "id": NOISE_ID if noise else None, "level_db": -58.0 if noise else None,
                      "profile": prof, "peaks": peaks, "ok": True if noise else None},
            "normals": list(normals), "faults": list(faults), "order": order or [],
            "unlocked": unlocked or {"axes": True, "compare": False, "diff_ab": False, "range": False, "sensitivity": False, "samples": False},
            "proposal": proposal or {"pos": None, "reason": "few_normals"},
            # 적용된 방 소음 = 서버처럼 객체(level_db · profile · peaks · ok) 또는 null
            "applied": {"n_normal": len(normals), "n_motor": len(normals), "n_fault": len(faults),
                        "noise": {"level_db": -58.0, "profile": prof, "peaks": peaks, "ok": True} if noise else None,
                        "normals": a_norm, "faults": a_fault,
                        # 적용본의 지도(첫 검사 전에도 그린다) — 별(self) 없이, 쌍은 적용본의 녹음끼리
                        "map": applied_map}, "state": state}


def ok():
    return {"ok": True, "flags": []}


# 예시 목록(hello.sources.examples) — 서버가 주는 모양: kind(소리 종류) · quiet_head(모터 앞의 조용한 머리가 있는가; 없으면
# 페이지가 파일 처음부터 녹음한다). 실제 예시처럼 normal_05 · normal_08 은 머리 없이 모터와 같이 시작한다.
EXAMPLES = ([{"id": "room_noise", "file": "room_noise.wav", "role": "noise", "kind": "room", "label": "room", "stored": False,
              "quiet_head": None, "note": ""}]
            + [{"id": "normal_%02d" % i, "file": "normal_%02d.wav" % i, "role": "normal", "kind": "normal", "label": "N%d" % i,
                "stored": False, "quiet_head": i not in (5, 8), "note": ""} for i in range(1, 9)]
            + [{"id": f, "file": f + ".wav", "role": "fault", "kind": kind, "label": lab, "stored": False, "quiet_head": True,
                "note": ""}
               for f, kind, lab in (("fault_tick", "tick", "F2"), ("fault_tone", "tone", "F1"), ("fault_hiss", "hiss", "F3"),
                                    ("fault_loud", "loud", "F5"), ("fault_faint", "faint", "F4"))])


def hello(state_setup, phase="result", paused=True, rev=3, session_rev=10, counts=None):
    return {"type": "hello", "build": "fixture", "sr": SR,
            "device": {"kind": "mic", "name": "USB Audio Interface", "sr": SR, "channels": 2, "index": 3},
            "inputs": [{"index": 3, "name": "USB Audio Interface", "channels": 2, "default": True, "hint": True},
                       {"index": 0, "name": "Built-in Microphone", "channels": 1, "default": False, "hint": False}],
            "sources": {"examples": EXAMPLES, "library": []},
            "engine": {"name": "motor-dsp", "version": "v1"},
            "rec": {"dur_s": DUR, "pre_s": PRE, "noise_s": C.NOISE_S, "min_s": C.REC_MIN_S},
            # 번갈아 듣기 파일의 짜임(A part_s 초 → B part_s 초, repeat 번) — 페이지가 지금 나는 쪽을 표시하는 데 쓴다
            "ab": {"part_s": C.AB_PART_S, "repeat": C.AB_REPEAT},
            "disp": {"span_s": C.DISP_SPAN_S, "hop_s": C.DISP_HOP_S, "f_lo": C.DISP_FMIN, "f_hi": C.DISP_FMAX,
                     "rows": C.DISP_ROWS, "db_lo": C.DISP_DB_LO, "db_hi": C.DISP_DB_HI},
            "dial": {"pos": 0, "rings": RINGS, "example": True},
            "paused": paused, "rev": rev, "phase": phase, "purpose": "inspect",
            "setup": state_setup,
            "session": {"recs": [], "counts": counts or {"setup": 0, "inspect": 0, "total": 0}, "session_rev": session_rev},
            "last_result": None, "last_variants": None}


def result(rec_id, label, role, state, verdict, axes, mp, diffg, box, nearest, over, audio_disp, rev=4, ab=None, check=None):
    ab_band = ("%s&lo=%s&hi=%s" % (ab, box["f_lo"], box["f_hi"])) if (ab and box) else None
    return {"type": "result", "rev": rev, "setup_rev": 12, "applied_rev": APPLIED_REV, "session_rev": 11,
            "audio": "/rec/%s.wav" % rec_id, "ab": ab, "ab_band": ab_band,
            "rec": {"id": rec_id, "label": label, "role": role, "dur_s": DUR, "pre_s": PRE, "t0_s": 1.02, "t0_mode": "quiet",
                    "align": "ok", "segs": 11, "check": check or ok()},
            "state": state, "verdict": verdict, "axes": axes, "map": mp, "diff": diffg, "box": box, "nearest": nearest,
            # noise_id = 그 차이를 잰 방 소음 녹음(r86 K1) — 셋업 카드는 자기 소음과 같을 때만 그 값을 쓴다
            "level": {"dbfs": -17.6, "over_noise_db": over, "noise_id": NOISE_ID if over is not None else None},
            "disp": audio_disp}


def rec_body(rec_id, label, audio, axes):
    return {"id": rec_id, "label": label, "disp": disp(audio), "axes": axes}


def none_verdict(kind="none"):
    return {"kind": kind, "hold": None, "s": None, "D": None, "U": None, "p": None, "far_ref": None, "far_ratio": None, "ring_in": None}


def normals_list(ids, with_s=True):
    return [{"id": i, "label": "N%d" % (k + 1), "check": ok(), "s": N_S[k] if with_s else None} for k, i in enumerate(ids)]


def write(name, obj):
    p = HERE / (name + ".json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    print("wrote %s (%d kB)" % (p.relative_to(REPO), p.stat().st_size // 1024))


NOTE = "synthetic fixture for the web page only - sounds are generated, numbers are illustrative"


def build_s0():
    a = motor(11, head_quiet=True)
    sp = setup_msg("s0", noise=False)
    r = result("R0001", "M01", "test", "s0", none_verdict(), axes_free([0.36, 9.0, -18.0, -13.8, 11.6], seed=1),
               {"mode": "empty", "rings": None, "points": [], "self": {"id": "R0001", "label": "M01", "r": None, "deg": None,
                                                                         "dir": False, "x": None, "y": None}, "pairs": None},
               None, None, {"normal": None, "fault": None}, None, disp(a), ab=None)
    h = hello(sp, counts={"setup": 0, "inspect": 1, "total": 1})
    write("s0", {"name": "s0", "note": NOTE, "messages": [h, sp, r], "recs": {}, "live": {"source": "R0001", "cycle": True}})


def build_diff():
    ids = ["R0002", "R0003", "R0004"]
    a = motor(23, boost=(1200, 2400, 4.5, 5))
    n2 = motor(31)
    sp = setup_msg("diff", normals=normals_list(ids, with_s=False),
                   unlocked={"axes": True, "compare": True, "diff_ab": True, "range": False, "sensitivity": False, "samples": False},
                   order=["normal", "normal", "normal"])
    ref = [[0.33, 0.37, 0.31], [8.1, 7.6, 8.4], [-17.9, -18.4, -17.2], [-14.2, -13.9, -14.4], [11.8, 12.6, 12.1]]
    pts = [{"id": "R0002", "label": "N1", "role": "normal", "stored": False, "r": None, "deg": None, "dir": False, "x": -0.6, "y": 0.1},
           {"id": "R0003", "label": "N2", "role": "normal", "stored": False, "r": None, "deg": None, "dir": False, "x": -0.1, "y": -0.5},
           {"id": "R0004", "label": "N3", "role": "normal", "stored": False, "r": None, "deg": None, "dir": False, "x": -0.45, "y": 0.55}]
    mp = {"mode": "mds", "rings": None, "points": pts,
          "self": {"id": "R0005", "label": "M04", "r": None, "deg": None, "dir": False, "x": 0.62, "y": -0.2},
          "pairs": {"near": ["R0002", "R0004"], "far": ["R0004", "R0005"]}}
    box = {"f_lo": 1200.0, "f_hi": 2400.0, "seg_lo": 5 + 1, "seg_hi": 11, "mean_db": 4.1, "sign": 1}   # 칸 5..10 = 구간 6..11
    r = result("R0005", "M04", "test", "diff", none_verdict(), axes_free([0.39, 8.7, -17.0, -13.1, 12.4], seed=4, ref=ref),
               mp, diff_grid(4, band=(1200, 2400), peak=4.6, from_col=5), box, {"normal": "R0003", "fault": None}, 19.0, disp(a),
               ab="/rec/R0005/ab.wav?ref=R0003")
    h = hello(sp, counts={"setup": 3, "inspect": 1, "total": 4})
    recs = {"R0003": rec_body("R0003", "N2", n2, axes_free([0.37, 7.6, -18.4, -13.9, 12.6], seed=5))}
    write("diff", {"name": "diff", "note": NOTE, "messages": [h, sp, r], "recs": recs, "live": {"source": "R0005", "cycle": True}})


def polar_points(normal_ids, faults):
    pts = [{"id": i, "label": "N%d" % (k + 1), "role": "normal", "stored": False, "r": N_S[k], "deg": N_ANG[k], "dir": False,
            "x": None, "y": None} for k, i in enumerate(normal_ids)]
    for fid, lab, s, deg in faults:
        pts.append({"id": fid, "label": lab, "role": "fault", "stored": False, "r": s, "deg": deg, "dir": s > 1.4, "x": None, "y": None})
    return pts


def build_s2():
    nids = ["R0001", "R0003", "R0005", "R0007", "R0009", "R0010"]
    z_f = {"F1": [0.5, 0.3, 3.4, 1.2, 2.2], "F2": [0.2, 0.6, 2.6, 3.4, 2.0], "F3": [0.3, 3.1, 0.2, 0.9, 0.4], "F4": [1.4, -0.2, 0.3, 0.6, -0.3]}
    faults = [("R0002", "F1", 3.3, zdir(zd(z_f["F1"]))), ("R0004", "F2", 2.7, zdir(zd(z_f["F2"]))),
              ("R0006", "F3", 2.1, zdir(zd(z_f["F3"]))), ("R0008", "F4", 1.05, -60.0)]
    z = [0.4, 1.0, 0.7, 2.7, 2.4]
    a = motor(37, boost=(3000, 7000, 5.8, 3), impacts=(12.0, -38.0), tone=(4200, -52.0))
    n6 = motor(53)
    f2 = motor(61, level_db=1.0, boost=(2800, 6500, 6.5, 3), impacts=(12.0, -36.0))
    normals = normals_list(nids)
    flist = [{"id": fid, "label": lab, "check": ok(), "stored": False, "memo": "", "s": s} for fid, lab, s, _ in faults]
    order = [{"id": "R0001", "role": "normal"}, {"id": "R0002", "role": "fault"}, {"id": "R0003", "role": "normal"},
             {"id": "R0004", "role": "fault"}, {"id": "R0005", "role": "normal"}, {"id": "R0006", "role": "fault"},
             {"id": "R0007", "role": "normal"}, {"id": "R0008", "role": "fault"}, {"id": "R0009", "role": "normal"},
             {"id": "R0010", "role": "normal"}]
    # 극좌표 지도에도 쌍이 실린다(엔진: 적용본의 녹음 + 방금 녹음 사이에서, 같은 모터끼리는 짝짓지 않는다)
    amap = {"mode": "polar", "rings": RINGS, "points": polar_points(nids, faults), "self": None,
            "pairs": {"near": ["R0001", "R0009"], "far": ["R0002", "R0003"]}}
    sp = setup_msg("s2", normals=normals, faults=flist, order=order,
                   unlocked={"axes": True, "compare": True, "diff_ab": True, "range": True, "sensitivity": False, "samples": True},
                   proposal={"pos": 0, "reason": "ok"}, applied_map=amap)
    mp = {"mode": "polar", "rings": RINGS, "points": polar_points(nids, faults),
          "self": {"id": "R0011", "label": "M11", "r": 2.6, "deg": zdir(zd(z)), "dir": True, "x": None, "y": None},
          "pairs": {"near": ["R0011", "R0004"], "far": ["R0002", "R0003"]}}
    verdict = {"kind": "out", "hold": None, "s": 2.6, "D": 3.1, "U": 1.19, "p": 0.143, "far_ref": "N4", "far_ratio": 1.6,
               "ring_in": {"-1": False, "0": False, "1": False}}
    box = {"f_lo": 3000.0, "f_hi": 7000.0, "seg_lo": 3 + 1, "seg_hi": 11, "mean_db": 5.8, "sign": 1}   # 칸 3..10 = 구간 4..11
    r = result("R0011", "M11", "test", "s2", verdict, axes_ref(z, NZ, seed=11), mp, diff_grid(5, band=(3000, 7000), peak=5.8, cold=True),
               box, {"normal": "R0010", "fault": "R0004"}, 21.0, disp(a), ab="/rec/R0011/ab.wav?ref=R0010")
    h = hello(sp, counts={"setup": 10, "inspect": 1, "total": 11}, rev=3)
    recs = {"R0010": rec_body("R0010", "N6", n6, axes_ref(NZ[5], NZ, seed=6, judge=False)),
            "R0004": rec_body("R0004", "F2", f2, axes_ref(z_f["F2"], NZ, seed=7, judge=False))}
    write("s2", {"name": "s2", "note": NOTE, "messages": [h, sp, r], "recs": recs, "live": {"source": "R0011", "cycle": True}})


def build_s1n():
    nids = ["R0001", "R0002", "R0003", "R0004", "R0005", "R0006"]
    z0 = [0.6, 0.3, 0.1, 0.5, -0.3]
    ladder_z = [[0.6, 0.3, 0.4, 1.5, -0.3], [0.6, 0.3, 0.7, 2.6, -0.3], [0.6, 0.3, 1.2, 4.0, -0.3]]
    amap = {"mode": "polar", "rings": RINGS, "points": polar_points(nids, []), "self": None,
            "pairs": {"near": ["R0001", "R0002"], "far": ["R0004", "R0003"]}}
    sp = setup_msg("s1n", normals=normals_list(nids), order=["normal"] * 6,
                   unlocked={"axes": True, "compare": True, "diff_ab": True, "range": True, "sensitivity": True, "samples": False},
                   proposal={"pos": None, "reason": "no_faults"}, applied_map=amap)
    base = motor(7, level_db=-0.3)
    mp = {"mode": "polar", "rings": RINGS, "points": polar_points(nids, []),
          "self": {"id": "R0007", "label": "M07", "r": 0.9, "deg": 20.0, "dir": False, "x": None, "y": None},
          "pairs": {"near": ["R0007", "R0005"], "far": ["R0004", "R0003"]}}
    verdict = {"kind": "in", "hold": None, "s": 0.9, "D": 1.07, "U": 1.19, "p": 0.571, "far_ref": "N4", "far_ratio": 0.56,
               "ring_in": {"-1": True, "0": True, "1": True}}
    # 정상 녹음의 차이 지도 = 기준과 다른 칸이 하나도 없다('차이만' 탭의 '다른 곳이 없다' 안내를 보는 fixture)
    dg = diff_grid(9)
    dg["val"] = [[max(-2.9, min(2.9, v)) for v in row] for row in dg["val"]]
    dg["flag"] = [[0] * dg["cols"] for _ in range(dg["rows"])]
    r = result("R0007", "M07", "test", "s1n", verdict, axes_ref(z0, NZ, seed=17), mp, dg, None,
               {"normal": "R0005", "fault": None}, 20.0, disp(base), ab="/rec/R0007/ab.wav?ref=R0005")
    ladder = []
    for k, (db, s) in enumerate(((3.0, 1.5), (6.0, 2.3), (10.0, 3.4))):
        # 엔진 inject 처럼 모터 시작 뒤 INJ_COL 초(= 구간 INJECT_FROM_SEG)부터 3–7 kHz 를 키운다
        aud = motor(7, level_db=-0.3, boost=(3000, 7000, db, INJ_COL))
        ins = {key: s <= v for key, v in RINGS.items()}
        ladder.append({"db": db, "s": s, "deg": zdir(zd(ladder_z[k])), "in": ins, "axes": axes_ref(ladder_z[k], NZ, seed=20 + k),
                       "diff": diff_grid(9, band=(3000, 7000), peak=db * 0.95, from_col=INJ_COL),
                       "box": {"f_lo": 3000.0, "f_hi": 7000.0, "seg_lo": INJ_COL + 1, "seg_hi": 11,
                               "mean_db": round(db * 0.93, 1), "sign": 1} if db >= 6 else
                       {"f_lo": 3500.0, "f_hi": 6200.0, "seg_lo": 6, "seg_hi": 11, "mean_db": 3.1, "sign": 1}, "disp": disp(aud)})
    var = {"type": "variants", "rec_id": "R0007", "setup_rev": 12, "applied_rev": APPLIED_REV, "ladder": ladder}
    h = hello(sp, counts={"setup": 6, "inspect": 1, "total": 7})
    recs = {"R0005": rec_body("R0005", "N5", motor(19), axes_ref(NZ[4], NZ, seed=8, judge=False))}
    write("s1n", {"name": "s1n", "note": NOTE, "messages": [h, sp, r, var], "recs": recs, "live": {"source": "R0007", "cycle": True}})


def build_s1f():
    fz = {"F1": [0.9, -0.8, 1.4, -0.6, 0.2], "F2": [0.0, 0.5, 0.8, 1.1, 1.4], "F3": [-0.7, 1.5, -0.9, 0.3, -0.5],
          "F4": [-0.5, -1.2, -1.1, -1.0, -1.3], "F5": [0.1, 0.6, 0.5, 1.3, 1.1]}
    cf = {"wobble": 0.42, "tone": 10.5, "loud": 0.0, "sharp": -12.9, "perc": 15.0}
    sf = {"wobble": 0.09, "tone": 1.6, "loud": 1.2, "sharp": 0.8, "perc": 1.8}
    ids = {"F1": "R0001", "F2": "R0002", "F3": "R0003", "F4": "R0004", "F5": "R0005"}
    memo = {"F1": "저음 웅웅", "F2": "모름", "F3": "모름", "F4": "덜덜거림", "F5": "쇳소리"}
    flist = [{"id": ids[k], "label": k, "check": ok(), "stored": False, "memo": memo[k], "s": None} for k in ids]
    sp = setup_msg("s1f", faults=flist, order=["fault"] * 5,
                   unlocked={"axes": True, "compare": True, "diff_ab": False, "range": False, "sensitivity": False, "samples": False})
    others = ["F1", "F2", "F3", "F4"]
    ax = axes_ref(fz["F5"], [fz[k] for k in others], center=cf, spread=sf, margin=False, seed=25, judge=False,
                  aux={"loud": {"mode": "delta"}})
    xy = {"F1": (-0.885, -0.664), "F3": (-0.242, 0.008), "F2": (0.170, -0.523), "F4": (0.121, 0.852)}
    pts = [{"id": ids[k], "label": k, "role": "fault", "stored": False, "r": None, "deg": None, "dir": False,
            "x": xy[k][0], "y": xy[k][1]} for k in others]
    mp = {"mode": "mds", "rings": None, "points": pts,
          "self": {"id": ids["F5"], "label": "F5", "r": None, "deg": None, "dir": False, "x": 0.352, "y": -0.242},
          "pairs": {"near": [ids["F2"], ids["F5"]], "far": [ids["F1"], ids["F4"]]}}
    a = motor(41, level_db=1.0, boost=(3000, 7000, 7.5, 2), impacts=(12.0, -35.0), tone=(4200, -50.0))
    f2 = motor(61, level_db=1.0, boost=(2800, 6500, 6.5, 3), impacts=(12.0, -36.0))
    r = result(ids["F5"], "F5", "fault", "s1f", none_verdict("locked"), ax, mp, None, None, {"normal": None, "fault": ids["F2"]},
               22.0, disp(a), ab="/rec/%s/ab.wav?ref=%s" % (ids["F5"], ids["F2"]))
    h = hello(sp, counts={"setup": 5, "inspect": 0, "total": 5})
    recs = {ids["F2"]: rec_body(ids["F2"], "F2", f2, axes_ref(fz["F2"], [fz[k] for k in others], center=cf, spread=sf, margin=False,
                                                              seed=26, judge=False))}
    write("s1f", {"name": "s1f", "note": NOTE, "messages": [h, sp, r], "recs": recs, "live": {"source": ids["F5"], "cycle": True}})


def main():
    build_s0()
    build_diff()
    build_s1n()
    build_s1f()
    build_s2()
    print("done")


if __name__ == "__main__":
    main()

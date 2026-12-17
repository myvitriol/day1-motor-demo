"""Engine checks on self-made synthetic signals (no example files, no other builder's tools needed).

Run from the repo root:   python tests/test_engine.py        exit 0 = every check passed, 1 = something failed.
One English line per check. Signals are generated here with fixed seeds:
stepped-speed harmonic motor tones, room noise, impacts at constant loudness, an added non-harmonic tone,
a +6 dB 3–7 kHz boost, clipping, silence, a short take, a too-quiet take, a take without a quiet head and
a run cut in after its start (passes the check, too short once aligned).
Copies of one take stand for 'the same file imported again' (distinct-motor gate, one vote in the reference,
variants exclusion). Digital silence and a 2 s take stand for room-noise takes that fail their check.
The pair listening (most similar / most different pair) is checked on both maps: MDS (1-4 normals, faults only)
and polar (5 or more normals, the range verdict). No recording is ever marked 'stored': the field stays in the
result shape and is always false.
"""
import importlib
import importlib.util
import json
import math
import sys
import time
import traceback
from pathlib import Path

import numpy as np
from scipy import signal


def _load_app():
    """Import the app package without touching sys.path (script run puts tests/ first on the path)."""
    try:
        import app  # noqa: F401
        return
    except ImportError:
        pass
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "app", root / "app" / "__init__.py", submodule_search_locations=[str(root / "app")])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["app"] = pkg
    spec.loader.exec_module(pkg)


_load_app()
C = importlib.import_module("app.config")
eng_mod = importlib.import_module("app.engine")
dsp = importlib.import_module("app.engine.dsp")
scoring = importlib.import_module("app.engine.scoring")
features = importlib.import_module("app.engine.features")
reference = importlib.import_module("app.engine.reference")
Engine = eng_mod.Engine

SR = int(C.SR)
PRE = float(C.REC_PRE_S)
DUR = PRE + float(C.REC_S)
RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""), flush=True)
    return ok


def group(fn):
    """Run one group of checks; an exception counts as one failed check (never stops the run)."""
    try:
        fn()
    except Exception as e:
        check(f"{fn.__name__} raised no exception", False, f"{type(e).__name__}: {e}")
        traceback.print_exc()


# ════════════════════════════════════════════════════════════════
# synthetic signals
# ════════════════════════════════════════════════════════════════
DWELL = [1.10, 0.92, 1.18, 1.00, 1.27, 0.95, 1.13, 1.06, 1.22, 0.91, 1.20]     # fixed drive program (s)
F_STEPS = [20.0 + 2.5 * i for i in range(len(DWELL))]                           # rotation Hz per step


def room_noise(n, seed, level_db=-62.0):
    rng = np.random.default_rng(seed)
    w = rng.standard_normal(n)
    b, a = signal.butter(1, 200 / (SR / 2), "low")
    x = signal.lfilter(b, a, w) * 3 + w * 0.3
    x *= 10 ** (level_db / 20) / np.std(x)
    t = np.arange(n) / SR
    x += 0.0015 * np.sin(2 * np.pi * 60 * t + rng.uniform(0, 6.28))       # mains hum
    x += 0.0004 * np.sin(2 * np.pi * 1200 * t + rng.uniform(0, 6.28))     # other equipment
    return x


def _eq(x, rng, db=0.8):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    anchors = np.geomspace(30, 20000, 10)
    g = np.interp(np.log(np.maximum(f, 30)), np.log(anchors), rng.uniform(-db, db, len(anchors)))
    return np.fft.irfft(X * 10 ** (g / 20), len(x))


def motor(seed, dur=DUR, start=PRE, wobble=0.003, extra=None, gain_db=0.0, scale=1.0):
    """Stepped-speed motor-like run: harmonics of the rotation + broadband + one fixed tone + start burst."""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    t = np.arange(n) / SR
    tm = t - start
    edges = np.cumsum([0.0] + [d + j for d, j in zip(DWELL, rng.uniform(-0.03, 0.03, len(DWELL)))])
    frot = np.full(n, F_STEPS[0])
    for i in range(1, len(F_STEPS)):
        frot = frot + (F_STEPS[i] - F_STEPS[i - 1]) * np.clip((tm - edges[i]) / 0.08, 0, 1)
    fm = sum(np.sin(2 * np.pi * fr * t + rng.uniform(0, 6.28)) for fr in (0.8, 2.1, 3.7))
    frot = frot * (1 + fm / np.std(fm) * wobble)
    phase = 2 * np.pi * np.cumsum(frot) / SR
    x = np.zeros(n)
    for h in range(1, 17):
        a = 0.06 * h ** -0.7 * 10 ** (rng.uniform(-1, 1) / 20) * (2.0 if h == 6 else 1.0)
        x += a * np.sin(h * phase + rng.uniform(0, 6.28))
    bl, al = signal.butter(2, [300 / (SR / 2), 6000 / (SR / 2)], "band")
    x = (x + signal.lfilter(bl, al, rng.standard_normal(n)) * 0.012) * (frot / 20.0) ** 0.5
    x += 0.002 * np.sin(2 * np.pi * 2400 * t + rng.uniform(0, 6.28))
    if extra is not None:
        x = x + extra(t, phase, rng)
    on = (tm >= 0).astype(float)
    x = x * np.clip(tm / 0.05, 0, 1) * on
    x = x + rng.standard_normal(n) * np.exp(-np.clip(tm, 0, None) / 0.04) * 0.05 * on
    x = _eq(x, rng) * 10 ** ((gain_db + rng.uniform(-0.5, 0.5)) / 20) * scale
    return (x + room_noise(n, seed + 7)).astype(np.float32)


def impacts(order=3.3, amp=0.25):
    def f(t, phase, rng):
        n = len(t)
        out = np.zeros(n)
        k = np.arange(int(0.003 * SR))
        burst = np.sin(2 * np.pi * 5200 * k / SR) * np.exp(-k / (0.0006 * SR))
        for i in np.nonzero(np.diff(np.floor(phase * order / (2 * np.pi))) > 0)[0]:
            j = min(n, i + len(k))
            out[i:j] += amp * burst[:j - i]
        return out
    return f


def tone(order=83.3, amp=0.006):
    """Non-integer-order tone (moves with every speed step)."""
    return lambda t, phase, rng: amp * np.sin(order * phase)


def boost(x, db=6.0, start=PRE):
    X = np.fft.rfft(x.astype(np.float64))
    f = np.fft.rfftfreq(len(x), 1 / SR)
    comp = np.fft.irfft(X * ((f >= 3000) & (f <= 7000)), len(x))
    return (x + (10 ** (db / 20) - 1) * comp * (np.arange(len(x)) / SR >= start)).astype(np.float32)


def cut_in_take(seed=400, start=-0.6, head=1.04, run_s=5.0):
    """Room noise for `head` s, then `run_s` s of a run that had started `start` s before (already running).
    5 whole segments after t0, so check() passes, but its speed steps sit off the reference grid: the fine
    alignment moves its 1 s grid later and only 4 whole segments are left (r86 round 2 F7-adjacent case)."""
    run = motor(seed, dur=run_s + 0.2, start=start)
    return np.concatenate([room_noise(int(head * SR), seed + 50), run[:int(run_s * SR)]]).astype(np.float32)


def keep_level(y, ref, start=PRE):
    """Impacts 'at constant loudness': scale back to the motor-part RMS of the clean run."""
    i = int(start * SR)
    return (y * np.sqrt(np.mean(ref[i:] ** 2) / np.mean(y[i:] ** 2))).astype(np.float32)


def band_db(x, lo, hi):
    f, p = signal.welch(x.astype(np.float64), SR, nperseg=8192)
    return 10 * np.log10(p[(f >= lo) & (f < hi)].sum() + 1e-30)


def json_types_ok(o):
    if isinstance(o, dict):
        return all(isinstance(k, str) and json_types_ok(v) for k, v in o.items())
    if isinstance(o, list):
        return all(json_types_ok(v) for v in o)
    return o is None or type(o) in (str, int, float, bool)


def jsonable(o):
    try:
        json.dumps(o, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return json_types_ok(o)


# ── fixtures (generated once) ──────────────────────────────────
print("generating synthetic signals ...", flush=True)
NOISE = room_noise(int(C.NOISE_S * SR), 99).astype(np.float32)
N = {f"N{i}": motor(100 + i) for i in range(1, 11)}
_tick_clean = motor(201)
F = {"tick": keep_level(motor(201, extra=impacts()), _tick_clean),
     "tone": motor(202, extra=tone()),
     "hiss": boost(motor(203)),
     "loud": motor(204, gain_db=4.0, extra=impacts(amp=0.15)),          # a louder motor with rough impacts
     "faint": motor(205, extra=tone(amp=0.0008))}
LAB = {"tick": "F1", "tone": "F2", "hiss": "F3", "loud": "F4", "faint": "F5"}
INTENDED = {"tick": "perc", "tone": "tone", "hiss": "sharp", "loud": "loud"}


def nrecs(labels):
    return [(f"R_{lab}", lab, N[lab], {}) for lab in labels]


def frecs(kinds):
    return [(f"R_{LAB[k]}", LAB[k], F[k], {}) for k in kinds]


SIX = [f"N{i}" for i in range(1, 7)]
ENG = Engine(bench=False)
RING = {p: float(C.DIAL_RINGS[p]) for p in C.DIAL_POS}
RING_NORMAL = RING[int(C.DIAL_DEFAULT)]
STRICT = min(RING.values())


# ════════════════════════════════════════════════════════════════
# checks
# ════════════════════════════════════════════════════════════════
def t0_detection():
    fs = C.T0_FRAME_S
    tabs = features.Tables(C)
    lv = lambda x: features.t0_levels(x, tabs, C)              # same (A-weighted) levels the engine uses
    nf = float(np.median(lv(NOISE)))
    for st in (1.0, 1.37):
        x = motor(300 + int(st * 100), start=st)
        t0, mode, _ = features.find_t0(lv(x), fs, PRE if st <= PRE else st, nf, C)
        check(f"t0 quiet head found (motor start {st:.2f} s)", mode == "quiet" and abs(t0 - st) <= 0.03,
              f"t0 {t0:.3f} mode {mode}")
    x = motor(310, start=1.0)
    t0, mode, _ = features.find_t0(lv(x), fs, PRE, None, C)
    check("t0 without a measured room noise uses the pre-roll", mode == "quiet" and abs(t0 - 1.0) <= 0.03,
          f"t0 {t0:.3f}")
    x = motor(311, start=-0.4)
    t0, mode, _ = features.find_t0(lv(x), fs, PRE, nf, C)
    check("t0 head mode when the motor already runs at the first sample", mode == "head" and t0 == 0.0,
          f"t0 {t0:.3f} mode {mode}")
    ENG.apply(NOISE, nrecs(SIX), [])
    r = ENG.analyse("T_t0q", "M01", N["N7"], PRE)
    check("analyse reports t0_mode quiet and t0 near the motor start",
          r["rec"]["t0_mode"] == "quiet" and abs(r["rec"]["t0_s"] - PRE) <= 0.06, f"{r['rec']['t0_s']}")
    r = ENG.analyse("T_t0h", "M02", motor(312, start=0.0), PRE)
    check("analyse reports t0_mode head for a take that starts with the motor",
          r["rec"]["t0_mode"] == "head" and r["verdict"]["kind"] in ("in", "out"),
          f"mode {r['rec']['t0_mode']} align {r['rec']['align']} kind {r['verdict']['kind']}")


def checks_and_holds():
    ENG.apply(NOISE, nrecs(SIX), [])
    cases = {
        "clip": np.clip(N["N8"] * 30, -1, 1).astype(np.float32),
        "silent": np.zeros(int(DUR * SR), np.float32),
        "short": N["N8"][:int(4.5 * SR)],
        "quiet": motor(320, scale=10 ** (-45 / 20)),
    }
    for flag, x in cases.items():
        r = ENG.analyse(f"T_{flag}", flag, x, PRE)
        c = ENG.check(x)
        check(f"check flags '{flag}' and the verdict is held with that reason",
              flag in r["rec"]["check"]["flags"] and not r["rec"]["check"]["ok"]
              and r["verdict"]["kind"] == "hold" and r["verdict"]["hold"] == flag and flag in c["flags"]
              and r["verdict"]["s"] is None,
              f"flags {r['rec']['check']['flags']} hold {r['verdict']['hold']} check() {c['flags']}")
    r = ENG.analyse("T_clipaxes", "clip", cases["clip"], PRE)
    check("a held verdict still shows the five axes", sum(a["value"] is not None for a in r["axes"]) >= 4)
    r = ENG.analyse("T_early", "early", motor(321, start=-0.3), PRE)
    check("a take whose motor started 0.3 s before the recording is aligned (grid moved back) and judged",
          r["rec"]["align"] == "ok" and r["rec"]["t0_mode"] == "head" and r["rec"]["t0_s"] <= -0.15
          and r["verdict"]["kind"] == "in", f"t0_s {r['rec']['t0_s']} align {r['rec']['align']} "
                                            f"kind {r['verdict']['kind']} s {r['verdict']['s']}")
    r = ENG.analyse("T_late", "late", motor(322, start=-3.0), PRE)
    check("a take whose motor ran long before the recording cannot be aligned and is held",
          r["verdict"]["kind"] == "hold" and r["verdict"]["hold"] == "align" and r["rec"]["align"] == "weak",
          f"hold {r['verdict']['hold']} align {r['rec']['align']}")
    c = ENG.check(N["N9"])
    check("a clean take passes check()", c == {"ok": True, "flags": []}, str(c))
    fresh = Engine(bench=False)                       # no room noise measured yet
    c = fresh.check(motor(323, start=-0.5))
    check("without a room-noise profile a take with no quiet head is not called 'quiet'",
          c == {"ok": True, "flags": []}, str(c))
    info = ENG.apply(NOISE, nrecs(SIX) + [("R_bad", "N9", cases["silent"], {})], [])
    bad = [n for n in info["normals"] if n["id"] == "R_bad"][0]
    check("a normal that fails its check is listed but never enters the reference",
          info["n_normal"] == 6 and bad["used"] is False and bad["s"] is None and not bad["check"]["ok"])


def self_exclusion():
    info = ENG.apply(NOISE, nrecs(SIX), [])
    loo = {n["label"]: n["s"] for n in info["normals"]}
    target = loo["N3"]
    tries = {"same recording id": ENG.analyse("R_N3", "N3", N["N3"], PRE),
             "same motor label": ENG.analyse("T_x1", "N3", N["N3"], PRE),
             "identical audio under a new id and label": ENG.analyse("T_x2", "M20", N["N3"], PRE),
             "exclude_ids": ENG.analyse("T_x3", "M21", N["N3"], PRE, exclude_ids=("R_N3",))}
    for name, r in tries.items():
        s = r["verdict"]["s"]
        check(f"re-testing a registered normal excludes itself ({name})",
              s is not None and s > 0.3 and abs(s - target) < 0.02 and r["nearest"]["normal"] != "R_N3",
              f"s {s} vs its self-excluded score {target}")


def states_and_proposal():
    info = ENG.apply(None, [], [])
    r = ENG.analyse("T_s0", "M01", N["N7"], PRE)
    check("state s0: nothing applied -> verdict none, empty map, dBFS loudness, no diff",
          info["state"] == "s0" and r["state"] == "s0" and r["verdict"]["kind"] == "none"
          and r["map"]["mode"] == "empty" and r["map"]["self"]["r"] is None and r["diff"] is None
          and r["axes"][2]["aux"]["mode"] == "dbfs" and info["proposal"]["reason"] == "few_normals"
          and r["axes"][0]["z"] is None and all(len(a["trace"]) == r["rec"]["segs"] for a in r["axes"]))
    info = ENG.apply(NOISE, nrecs(["N1", "N2", "N3"]), [])
    r = ENG.analyse("T_d", "M02", F["hiss"], PRE)
    check("state diff (1-4 normals): MDS map with pairs, difference map + box, no verdict",
          info["state"] == "diff" and info["map"]["mode"] == "mds" and info["map"]["pairs"] is not None
          and r["verdict"]["kind"] == "none" and r["diff"] is not None and r["box"] is not None
          and r["map"]["self"]["x"] is not None and r["nearest"]["normal"] is not None
          and info["proposal"]["reason"] == "few_normals")
    info4 = ENG.apply(NOISE, nrecs(SIX[:4]), [])
    info5 = ENG.apply(NOISE, nrecs(SIX[:5]), [])
    check("normals 4 -> 5 crosses into the verdict state", info4["state"] == "diff" and info5["state"] == "s1n")
    info = ENG.apply(NOISE, [], frecs(["tick", "tone", "hiss", "faint"]))
    r = ENG.analyse("R_F4", "F4", F["loud"], PRE, role="fault")
    check("state s1f (faults only): verdict locked, MDS map, axes against today's takes without dashed lines",
          info["state"] == "s1f" and r["verdict"]["kind"] == "locked" and r["map"]["mode"] == "mds"
          and r["map"]["pairs"] is not None and r["nearest"]["normal"] is None
          and r["nearest"]["fault"] is not None and all(a["edge"] == [None, None] and not a["out"]
                                                         for a in r["axes"])
          and all(len(a["ref"]) == 4 for a in r["axes"]))
    info = ENG.apply(NOISE, nrecs(SIX), [])
    r = ENG.analyse("T_n7", "M07", N["N7"], PRE)
    check("state s1n: verdict in for a held-out normal, proposal no_faults",
          info["state"] == "s1n" and info["proposal"] == {"pos": None, "reason": "no_faults"}
          and r["verdict"]["kind"] == "in", f"s {r['verdict']['s']}")
    info = ENG.apply(NOISE, nrecs(SIX), frecs(["tick", "tone", "loud", "faint"]))
    s_n = [n["s"] for n in info["normals"]]
    s_f = [f["s"] for f in info["faults"]]
    pos = info["proposal"]["pos"]
    ok_rule = False
    if pos is not None:
        valid = [p for p in C.DIAL_POS if all(s <= RING[p] for s in s_n)]
        best = max(valid, key=lambda p: (sum(s > RING[p] for s in s_f), RING[p]))
        ok_rule = pos == best and info["proposal"]["reason"] == "ok"
    check("state s2: proposal keeps every normal inside and splits the most samples (tie -> looser)",
          info["state"] == "s2" and ok_rule, f"proposal {info['proposal']} normals {s_n} faults {s_f}")
    marked = [(rid, lab, a, {"stored": True}) for rid, lab, a, _m in frecs(["tick", "tone", "loud", "faint"])]
    info_m = ENG.apply(NOISE, nrecs(SIX), marked)
    r_m = ENG.analyse("T_mark", "M07", N["N7"], PRE)
    check("nothing marks a recording 'stored': the field stays in the fault list and on the map, always false "
          "(even when a caller passes meta stored)",
          [f["stored"] for f in info["faults"]] == [False] * 4 and [f["stored"] for f in info_m["faults"]] == [False] * 4
          and len(info_m["map"]["points"]) == 10 and all(p["stored"] is False for p in info_m["map"]["points"])
          and all(p["stored"] is False for p in r_m["map"]["points"])
          and [f["s"] for f in info_m["faults"]] == s_f and info_m["proposal"] == info["proposal"],
          f"faults {[f['stored'] for f in info_m['faults']]} points {sorted({p['stored'] for p in info_m['map']['points']})}")
    info = ENG.apply(NOISE, nrecs(SIX[:5]) + [("R_out", "N6", F["hiss"], {})], frecs(["tick"]))
    check("proposal 'none' when no dial position keeps every normal inside",
          info["proposal"] == {"pos": None, "reason": "none"}, f"{info['proposal']} {[n['s'] for n in info['normals']]}")


def distinct_motor_gate():
    """The 5-normal gate counts distinct motors: copies of one file (identical audio) or recordings with the
    same motor meta are one motor. Only the first recording of a motor enters the reference (used); the
    copies are listed with used = false and dup_of. Without a usable U there is no verdict state at all."""
    dup = [(f"R_D{i}", f"D{i}", N["N1"], {}) for i in range(4)] + nrecs(["N2"])
    info = ENG.apply(NOISE, dup, frecs(["tick"]))
    r = ENG.analyse("T_dup", "M07", N["N7"], PRE)
    cps = [n for n in info["normals"] if n["id"] in ("R_D1", "R_D2", "R_D3")]
    check("4 copies of one file + 1 other motor stay below the verdict (diff, 2 used, n_motor 2, proposal few_normals)",
          info["state"] == "diff" and info["n_normal"] == 2 and info["n_motor"] == 2
          and len(cps) == 3 and all(c["used"] is False and c["dup_of"] == "R_D0" and c["check"]["ok"] for c in cps)
          and info["proposal"] == {"pos": None, "reason": "few_normals"} and info["map"]["mode"] == "mds"
          and r["state"] == "diff" and r["verdict"]["kind"] == "none",
          f"state {info['state']} n_normal {info['n_normal']} n_motor {info.get('n_motor')} "
          f"copies {[(c['id'], c['used'], c.get('dup_of')) for c in cps]} proposal {info['proposal']} "
          f"kind {r['verdict']['kind']}")
    cp5 = [(f"R_C{i}", f"C{i}", N["N1"], {}) for i in range(5)]
    info = ENG.apply(NOISE, cp5, frecs(["tick"]))
    r = ENG.analyse("T_cp5", "M07", N["N7"], PRE)
    v = ENG.variants("T_cp5", N["N7"], PRE)
    check("5 copies of one file: no U -> diff, proposal few_normals, verdict none (not hold 'segments'), no ladder",
          info["state"] == "diff" and info["n_motor"] == 1 and info["proposal"]["reason"] == "few_normals"
          and r["verdict"]["kind"] == "none" and r["verdict"]["hold"] is None and not v["ladder"]
          and not any(a["out"] for a in r["axes"]),
          f"state {info['state']} n_motor {info.get('n_motor')} kind {r['verdict']['kind']} "
          f"hold {r['verdict']['hold']} ladder {len(v['ladder'])}")
    mm = [(f"R_M{i}", f"M{i}", N[f"N{i}"], {"motor": "file:same" if i >= 4 else None}) for i in range(1, 6)]
    info = ENG.apply(NOISE, mm, [])
    m5 = [n for n in info["normals"] if n["id"] == "R_M5"][0]
    check("normals with the same motor meta count as one motor (5 recordings, 4 used, n_motor 4 -> diff)",
          info["state"] == "diff" and info["n_normal"] == 4 and info["n_motor"] == 4
          and m5["used"] is False and m5["dup_of"] == "R_M4",
          f"state {info['state']} n_normal {info['n_normal']} n_motor {info.get('n_motor')} M5 {m5}")
    info = ENG.apply(NOISE, nrecs(SIX[:5]) + [("R_D9", "D9", N["N1"], {})], [])
    d9 = [n for n in info["normals"] if n["id"] == "R_D9"][0]
    check("a copy next to 5 distinct motors keeps the verdict open (5 used, n_motor 5 -> s1n, copy dup_of N1)",
          info["state"] == "s1n" and info["n_normal"] == 5 and info["n_motor"] == 5
          and d9["used"] is False and d9["dup_of"] == "R_N1" and d9["s"] is None,
          f"state {info['state']} n_normal {info['n_normal']} n_motor {info.get('n_motor')} D9 {d9}")


def proposal_reasons():
    """A fault sample that fails its recording check is kept for listening only (no score, not used, not
    counted for the state, off the map); a proposal that would separate nothing says so (no_split)."""
    bad = {"silent": np.zeros(int(DUR * SR), np.float32), "quiet": motor(320, scale=10 ** (-45 / 20))}
    for flag, x in bad.items():
        info = ENG.apply(NOISE, nrecs(SIX), [("R_badf", "F9", x, {})])
        f = info["faults"][0]
        pt = [p for p in info["map"]["points"] if p["id"] == "R_badf"]
        check(f"a fault sample that fails its check ('{flag}') is listed for listening only (unscored, unused, "
              f"reason '{flag}', not counted -> s1n, off the map); proposal no_faults",
              info["state"] == "s1n" and info["n_fault"] == 0 and f["s"] is None and f["used"] is False
              and f["reason"] == flag and flag in f["check"]["flags"] and not pt
              and info["proposal"] == {"pos": None, "reason": "no_faults"},
              f"state {info['state']} n_fault {info['n_fault']} s {f['s']} used {f.get('used')} "
              f"reason {f.get('reason')} check {f['check']} points {len(pt)} proposal {info['proposal']}")
    info = ENG.apply(NOISE, nrecs(SIX), [("R_badf", "F9", bad["silent"], {})] + frecs(["tick"]))
    s_n = [n["s"] for n in info["normals"]]
    fb, ft = info["faults"]
    valid = [p for p in C.DIAL_POS if all(s <= RING[p] for s in s_n)]
    best = max(valid, key=lambda p: (int(ft["s"] is not None and ft["s"] > RING[p]), RING[p])) if valid else None
    check("next to a valid sample only the valid one is scored, counted (s2, n_fault 1) and the proposal follows it",
          fb["s"] is None and fb["used"] is False and ft["s"] is not None and ft["used"] is True
          and ft["reason"] is None and info["state"] == "s2" and info["n_fault"] == 1
          and info["proposal"] == {"pos": best, "reason": "ok"},
          f"faults {[(f['label'], f['s'], f.get('used'), f.get('reason')) for f in info['faults']]} "
          f"state {info['state']} n_fault {info['n_fault']} proposal {info['proposal']}")
    info = ENG.apply(NOISE, nrecs(SIX), frecs(["faint"]))
    check("proposal no_split when no position that keeps the normals inside puts a valid sample outside",
          info["state"] == "s2" and info["faults"][0]["s"] is not None and info["faults"][0]["used"] is True
          and info["proposal"] == {"pos": None, "reason": "no_split"},
          f"fault s {info['faults'][0]['s']} normals {[n['s'] for n in info['normals']]} proposal {info['proposal']}")


def duplicate_normals_once():
    """Copies of one motor (same motor meta, identical audio) enter the reference math once: the first
    recording stands for the motor; the copies are listed (used = false, dup_of, check still ok) and change
    no number (r86 round 2: five extra copies of one normal moved U and turned three 'out' into hold 'align')."""
    info6 = ENG.apply(NOISE, nrecs(SIX), [])
    base = {k: ENG.analyse(f"T_k3a_{k}", k, F[k], PRE)["verdict"] for k in ("tick", "hiss", "loud")}
    six = [(rid, lab, a, {"motor": "file:n2"} if lab == "N2" else m) for rid, lab, a, m in nrecs(SIX)]
    copies = [(f"R_N2c{i}", f"C{i}", N["N2"], {"motor": "file:n2"}) for i in range(4)] + [("R_N2d", "C9", N["N2"], {})]
    info = ENG.apply(NOISE, six + copies, [])
    used = [n for n in info["normals"] if n["used"]]
    cps = [n for n in info["normals"] if n["id"].startswith("R_N2c") or n["id"] == "R_N2d"]
    check("copies of one motor (same motor meta or identical audio) are listed but enter the reference once",
          info["state"] == "s1n" and info["n_normal"] == 6 and info["n_motor"] == 6
          and [n["s"] for n in used] == [n["s"] for n in info6["normals"]]
          and len(cps) == 5 and all(c["used"] is False and c["dup_of"] == "R_N2" and c["s"] is None
                                    and c["check"]["ok"] for c in cps)
          and sum(p["role"] == "normal" for p in info["map"]["points"]) == 6,
          f"state {info['state']} n_normal {info['n_normal']} n_motor {info['n_motor']} "
          f"used s {[n['s'] for n in used]} vs {[n['s'] for n in info6['normals']]} "
          f"copies {[(c['id'], c['used'], c['dup_of'], c['check']['ok']) for c in cps]}")
    now = {k: ENG.analyse(f"T_k3b_{k}", k, F[k], PRE)["verdict"] for k in ("tick", "hiss", "loud")}
    check("repeated copies of one normal change no verdict, score or unit U",
          all(now[k]["kind"] == base[k]["kind"] == "out" and now[k]["s"] == base[k]["s"]
              and now[k]["U"] == base[k]["U"] for k in now),
          str({k: (base[k]["kind"], base[k]["s"], base[k]["U"], now[k]["kind"], now[k]["s"], now[k]["U"]) for k in now}))
    x = (N["N2"] * 1.02).astype(np.float32)                 # same file at +0.17 dB: not identical audio
    r_rep = ENG.analyse("T_k3x", "M41", x, PRE, exclude_ids=("R_N2",))
    r_cp = ENG.analyse("T_k3y", "M41", x, PRE, exclude_ids=("R_N2c3",))
    check("excluding one copy excludes the motor it stands for (same result as excluding the representative)",
          r_cp["nearest"]["normal"] not in (None, "R_N2") and r_cp["verdict"]["s"] is not None
          and r_cp["verdict"]["s"] > 0.5 and r_cp["verdict"]["s"] == r_rep["verdict"]["s"]
          and r_cp["nearest"]["normal"] == r_rep["nearest"]["normal"],
          f"copy excluded: s {r_cp['verdict']['s']} nearest {r_cp['nearest']['normal']}; "
          f"representative excluded: s {r_rep['verdict']['s']} nearest {r_rep['nearest']['normal']}")


def short_normal_after_alignment():
    """A normal that passes check() (5 whole segments after t0) but keeps fewer than ENG_MIN_SEGS after the
    final alignment is excluded (check 'segments') and the reference is rebuilt without it, so one short take
    cannot hold every verdict (r86 round 2: a held-out normal went to hold 'segments')."""
    x = cut_in_take()
    c = ENG.check(x)
    info5 = ENG.apply(NOISE, nrecs(SIX[:5]), [])
    r5 = ENG.analyse("T_k4a", "M07", N["N7"], PRE)
    info = ENG.apply(NOISE, nrecs(SIX[:5]) + [("R_short", "N6", x, {})], [])
    sh = [n for n in info["normals"] if n["id"] == "R_short"][0]
    rej = [r for r in ENG.ref.rejected if r.id == "R_short"]
    check("a normal that passes check() but keeps < ENG_MIN_SEGS segments after the alignment is excluded "
          "(used false, check 'segments')",
          c["ok"] and sh["used"] is False and sh["s"] is None and sh["check"]["ok"] is False
          and "segments" in sh["check"]["flags"] and sh["dup_of"] is None
          and len(rej) == 1 and rej[0].nseg < C.ENG_MIN_SEGS and ENG.ref.S >= C.ENG_MIN_SEGS,
          f"check() {c} entry {sh} segments after alignment {[r.nseg for r in rej]} S {ENG.ref.S}")
    r = ENG.analyse("T_k4b", "M07", N["N7"], PRE)
    check("the reference is rebuilt without it: same state, scores and verdict as without that take",
          info["state"] == info5["state"] == "s1n" and info["n_normal"] == 5 and info["n_motor"] == 5
          and [n["s"] for n in info["normals"] if n["used"]] == [n["s"] for n in info5["normals"]]
          and r["verdict"]["kind"] == r5["verdict"]["kind"] == "in" and r["verdict"]["s"] == r5["verdict"]["s"],
          f"state {info['state']} n_normal {info['n_normal']} N7 {r['verdict']['kind']}/{r['verdict']['hold']} "
          f"s {r['verdict']['s']} vs {r5['verdict']['kind']} s {r5['verdict']['s']}")


def unusable_fault_samples():
    """A fault sample that an inspection of the same audio would hold (failed check; with a verdict reference
    also too few common segments or a weak alignment) is unusable: s null, used false, reason = that hold.
    It is not counted for the state, never the nearest fault, not in the proposal and not on the map."""
    cands = {"silent": np.zeros(int(DUR * SR), np.float32),
             "align": motor(322, start=-3.0),          # ran long before the recording: cannot be aligned
             "segments": cut_in_take()}                 # passes check(), 4 segments after the alignment
    for want, x in cands.items():
        info = ENG.apply(NOISE, nrecs(SIX), [("R_uf", "F9", x, {})])
        f = info["faults"][0]
        held = ENG.analyse("T_uf", "M", x, PRE)["verdict"]
        r = ENG.analyse("T_uf7", "M07", N["N7"], PRE)
        check(f"a fault sample an inspection would hold ('{want}') is unusable: unscored, not counted, "
              f"not the nearest fault, off the map, proposal no_faults",
              held["kind"] == "hold" and held["hold"] == want and f["reason"] == want and f["used"] is False
              and f["s"] is None and info["state"] == "s1n" and info["n_fault"] == 0
              and info["proposal"] == {"pos": None, "reason": "no_faults"}
              and not any(p["id"] == "R_uf" for p in info["map"]["points"]) and r["nearest"]["fault"] is None,
              f"inspection {held['kind']}/{held['hold']} sample {f} state {info['state']} n_fault {info['n_fault']} "
              f"proposal {info['proposal']} nearest fault {r['nearest']['fault']}")
    mix = [("R_uf1", "F8", cands["silent"], {}), ("R_uf2", "F9", cands["align"], {})] + frecs(["tick"])
    info = ENG.apply(NOISE, nrecs(SIX), mix)
    r = ENG.analyse("T_uf8", "M07", N["N7"], PRE)
    check("next to unusable samples only the usable one counts (s2, n_fault 1), is on the map and is the nearest fault",
          info["state"] == "s2" and info["n_fault"] == 1
          and [f["used"] for f in info["faults"]] == [False, False, True]
          and [f["reason"] for f in info["faults"]] == ["silent", "align", None]
          and [p["id"] for p in info["map"]["points"] if p["role"] == "fault"] == ["R_F1"]
          and r["nearest"]["fault"] == "R_F1",
          f"faults {[(f['id'], f['used'], f['reason']) for f in info['faults']]} state {info['state']} "
          f"nearest {r['nearest']['fault']}")
    info = ENG.apply(NOISE, [], [("R_uf1", "F8", cands["silent"], {}), ("R_uf2", "F9", cands["align"], {})]
                     + frecs(["tick", "tone"]))
    check("faults only (no reference to align to): only the failed check makes a sample unusable; it stays off the map",
          info["state"] == "s1f" and info["n_fault"] == 3
          and [f["reason"] for f in info["faults"]] == ["silent", None, None, None]
          and sorted(p["id"] for p in info["map"]["points"]) == ["R_F1", "R_F2", "R_uf2"],
          f"state {info['state']} n_fault {info['n_fault']} faults {[(f['id'], f['reason']) for f in info['faults']]} "
          f"points {[p['id'] for p in info['map']['points']]}")
    info = ENG.apply(NOISE, [], [("R_uf1", "F8", cands["silent"], {})])
    r = ENG.analyse("T_uf9", "M07", N["N7"], PRE)
    check("faults only, every sample unusable: state s0, empty map, nothing to compare with",
          info["state"] == "s0" and info["n_fault"] == 0 and info["map"]["mode"] == "empty"
          and len(info["faults"]) == 1 and r["state"] == "s0" and r["nearest"]["fault"] is None,
          f"state {info['state']} n_fault {info['n_fault']} map {info['map']['mode']}")


def failed_noise_not_used():
    """A room-noise take whose check fails (digital silence, too short) is not used as the noise reference:
    everything is as if no noise was measured and the 'over room noise' level is null (r86 round 2: digital
    silence became a -197 dBFS reference and the result read +176.9 dB over the room)."""
    sil = np.zeros(int(C.NOISE_S * SR), np.float32)
    short = NOISE[:int(2.0 * SR)]
    info0 = ENG.apply(None, nrecs(SIX), [])
    r0 = ENG.analyse("T_k6_0", "M07", N["N7"], PRE)
    for name, x in (("silent", sil), ("short", short)):
        ni = ENG.noise_info(x)
        info = ENG.apply(x, nrecs(SIX), [])
        r = ENG.analyse(f"T_k6_{name}", "M07", N["N7"], PRE)
        check(f"a failed room-noise take ({name}) is not the noise reference: same as no noise, no 'over noise' level",
              ni["ok"] is False and info["noise"] is None and info["state"] == info0["state"]
              and [n["s"] for n in info["normals"]] == [n["s"] for n in info0["normals"]]
              and r["verdict"]["s"] == r0["verdict"]["s"] and r["level"]["over_noise_db"] is None
              and r["level"]["dbfs"] == r0["level"]["dbfs"],
              f"noise_info ok {ni['ok']} applied noise {info['noise']} s {r['verdict']['s']} vs {r0['verdict']['s']} "
              f"level {r['level']}")
    info = ENG.apply(NOISE, nrecs(SIX), [])
    r = ENG.analyse("T_k6_ok", "M07", N["N7"], PRE)
    check("a valid room-noise take is used (applied noise and the 'over noise' level are present)",
          info["noise"] is not None and info["noise"]["ok"] and r["level"]["over_noise_db"] is not None
          and r["level"]["over_noise_db"] > 10, f"noise {info['noise'] and info['noise']['level_db']} level {r['level']}")


def mds_pairs_exclusion():
    """On the MDS map the take is never paired with a recording it was not compared with: exclude_ids (a setup
    copy of the same source that is not identical audio) are skipped like same-motor pairs (r86 round 2: the
    excluded copy of fault_hiss was named the most similar pair with the take)."""
    ENG.apply(NOISE, [], frecs(["tick", "tone", "hiss", "faint", "loud"]))
    cut = 0.27
    y = F["hiss"][int(cut * SR):]
    r0 = ENG.analyse("T_pp", "M50", y, PRE - cut)
    r1 = ENG.analyse("T_px", "M50", y, PRE - cut, exclude_ids=("R_F3",))
    p0, p1 = r0["map"]["pairs"], r1["map"]["pairs"]
    check("without exclude_ids the shifted copy of a sample is the most similar pair (the case is real)",
          p0 is not None and set(p0["near"]) == {"T_pp", "R_F3"}, str(p0))
    check("with exclude_ids the excluded sample is never paired with the take (near or far) nor its nearest fault",
          p1 is not None and all(set(p1[k]) != {"T_px", "R_F3"} for k in ("near", "far"))
          and r1["nearest"]["fault"] not in (None, "R_F3"), f"{p1} nearest {r1['nearest']['fault']}")


def polar_pairs():
    """Pair listening survives the step into the range verdict (5 or more normals, polar map): map.pairs names the
    most similar and the most different pair among the applied recordings and the take — the same recordings,
    distance (fixed scale a0) and exclusions as on the MDS map: never the same motor, never a recording the take
    was not compared with. apply() reports the pairs of the applied set, analyse() adds the take."""
    kinds = ["tick", "tone", "loud", "faint"]
    info4 = ENG.apply(NOISE, nrecs(SIX[:4]), frecs(kinds))                # 4 normals: MDS map
    info = ENG.apply(NOISE, nrecs(SIX), frecs(kinds))                     # 6 normals: polar map
    applied = [f"R_{lab}" for lab in SIX] + [f"R_{LAB[k]}" for k in kinds]
    pa = info["map"]["pairs"]

    def two(pr, allowed):
        return pr is not None and all(len(pr[k]) == 2 and len(set(pr[k])) == 2 and set(pr[k]) <= set(allowed)
                                      for k in ("near", "far"))

    # the same pairs computed here from the applied tables: plain q with the fixed scale over the common segments
    recs = ENG.ref.normals + ENG.ref.faults
    a0 = scoring.fixed_scale(int(C.ENG_NBANDS) + 1, C.SCALE_FLOOR_DB, C.SCALE_FLOOR_IMPACT_DB)
    dist = {}
    for i in range(len(recs)):
        for j in range(i + 1, len(recs)):
            S = min(len(recs[i].L), len(recs[j].L))
            r0 = 0 if (recs[i].mode == "quiet" and recs[j].mode == "quiet") else 1
            dist[(recs[i].id, recs[j].id)] = scoring.q_pair(recs[i].L[r0:S], recs[j].L[r0:S], a0, C.BLOCK_LAMBDA,
                                                           C.BLOCK_SEGS, C.BLOCK_BANDS)
    want_near, want_far = set(min(dist, key=dist.get)), set(max(dist, key=dist.get))
    check("apply() in the verdict state (polar map) reports the most similar / most different pair of the applied set",
          info4["map"]["mode"] == "mds" and info4["map"]["pairs"] is not None
          and info["state"] == "s2" and info["map"]["mode"] == "polar" and two(pa, applied)
          and [r.id for r in recs] == applied and set(pa["near"]) == want_near and set(pa["far"]) == want_far,
          f"pairs {pa} expected near {sorted(want_near)} far {sorted(want_far)}")
    r = ENG.analyse("T_pp1", "M07", N["N7"], PRE)
    check("analyse() in the verdict state reports pairs over the applied recordings and the take, next to the verdict",
          r["map"]["mode"] == "polar" and r["verdict"]["kind"] == "in" and two(r["map"]["pairs"], applied + ["T_pp1"])
          and set(r["map"]) == {"mode", "rings", "points", "self", "pairs"} and jsonable(r["map"]),
          f"{r['map']['pairs']}")
    r = ENG.analyse("R_N3", "N3", N["N3"], PRE, role="normal")
    check("re-analysing an applied recording under its own id gives the pairs of the applied set",
          r["map"]["pairs"] == pa, f"{r['map']['pairs']} vs {pa}")
    r = ENG.analyse("T_pp2", "M11", motor(331, scale=10 ** (-10 / 20)), PRE)      # further than any applied pair
    pr = r["map"]["pairs"]
    check("a take that is far from everything (10 dB quieter) is one end of the most different pair",
          r["verdict"]["kind"] == "out" and two(pr, applied + ["T_pp2"]) and "T_pp2" in pr["far"]
          and set(pr["near"]) == want_near, f"kind {r['verdict']['kind']}/{r['verdict']['hold']} {pr}")
    x = (N["N3"] * 1.02).astype(np.float32)                   # an applied normal at +0.17 dB: not identical audio
    p0 = ENG.analyse("T_pp3", "M12", x, PRE)["map"]["pairs"]
    p1 = ENG.analyse("T_pp4", "M12", x, PRE, exclude_ids=("R_N3",))["map"]["pairs"]
    p2 = ENG.analyse("T_pp5", "M13", N["N3"], PRE)["map"]["pairs"]          # identical audio = the same motor
    check("polar map: without exclude_ids the near-copy of an applied normal is the most similar pair (the case is real)",
          p0 is not None and set(p0["near"]) == {"T_pp3", "R_N3"}, str(p0))
    check("polar map: with exclude_ids the excluded recording is never paired with the take (near or far)",
          two(p1, applied + ["T_pp4"]) and all(set(p1[k]) != {"T_pp4", "R_N3"} for k in ("near", "far")), str(p1))
    check("polar map: the same motor (identical audio under a new id and label) is never paired with its applied copy",
          two(p2, applied + ["T_pp5"]) and all(set(p2[k]) != {"T_pp5", "R_N3"} for k in ("near", "far")), str(p2))
    r = ENG.analyse("T_pp6", "sil", np.zeros(int(DUR * SR), np.float32), PRE)
    pr = r["map"]["pairs"]
    check("a held take (silence) keeps the pair listening: the pairs are still reported, the take takes part as on "
          "the MDS map",
          r["verdict"]["kind"] == "hold" and r["map"]["mode"] == "polar" and r["map"]["self"]["r"] is None
          and two(pr, applied + ["T_pp6"]) and set(pr["near"]) == want_near,
          f"hold {r['verdict']['hold']} pairs {pr}")
    v = ENG.variants("T_pp1", N["N7"], PRE)
    check("the sensitivity ladder is unchanged by the pairs (3 steps, JSON-safe)",
          len(v["ladder"]) == len(C.INJECT_DB) and jsonable(v))
    info5 = ENG.apply(NOISE, nrecs(SIX[:5]), [])
    six = [(rid, lab, a, {"motor": "file:n2"} if lab == "N2" else m) for rid, lab, a, m in nrecs(SIX)]
    copies = [(f"R_N2c{i}", f"C{i}", N["N2"], {"motor": "file:n2"}) for i in range(3)]
    info_c = ENG.apply(NOISE, six + copies, frecs(["tick"]) + [("R_badf", "F9", np.zeros(int(DUR * SR), np.float32), {})])
    pc = info_c["map"]["pairs"]
    check("normals only (s1n) has pairs too; copies of a motor and unusable samples are never part of a pair",
          info5["state"] == "s1n" and two(info5["map"]["pairs"], [f"R_{lab}" for lab in SIX[:5]])
          and info_c["state"] == "s2" and two(pc, [f"R_{lab}" for lab in SIX] + ["R_F1"]),
          f"s1n {info5['map']['pairs']} with copies {pc}")


def faults_raise_axes():
    ENG.apply(NOISE, nrecs(SIX), [])
    for lab in ("N7", "N8"):
        r = ENG.analyse(f"T_{lab}", lab.replace("N", "M"), N[lab], PRE)
        check(f"held-out normal {lab} is inside at the normal ring", r["verdict"]["kind"] == "in"
              and r["verdict"]["s"] <= RING_NORMAL, f"s {r['verdict']['s']}")
    for kind, axis in INTENDED.items():
        r = ENG.analyse(f"T_{kind}", kind, F[kind], PRE)
        ax = {a["key"]: a for a in r["axes"]}[axis]
        check(f"fault '{kind}' is out and raises its intended axis '{axis}' past the dashed line",
              r["verdict"]["kind"] == "out" and r["verdict"]["s"] > RING_NORMAL and ax["out"]
              and ax["z"] is not None and ax["z"] > 2.0,
              f"s {r['verdict']['s']} z {ax['z']} out {[a['key'] for a in r['axes'] if a['out']]}")
    r = ENG.analyse("T_faint", "faint", F["faint"], PRE)
    check("faint fault stays inside the normal range", r["verdict"]["kind"] == "in", f"s {r['verdict']['s']}")
    r = ENG.analyse("T_hissbox", "hiss", F["hiss"], PRE)
    b = r["box"]
    check("the difference box of the 3-7 kHz boost sits on 3-7 kHz with a positive excess",
          b is not None and b["sign"] == 1 and 2500 <= b["f_lo"] <= 3500 and 6000 <= b["f_hi"] <= 8500
          and b["mean_db"] > 3.0, str(b))
    check("sharp side value names the raised band",
          r["axes"][3]["aux"]["band_hz"] is not None and r["axes"][3]["aux"]["delta_db"] > 3.0,
          str(r["axes"][3]["aux"]))
    r = ENG.analyse("T_w", "wob", motor(330, wobble=0.012), PRE)
    w = r["axes"][0]
    check("a larger speed wobble raises the rotation-wobble axis", w["valid"] and w["z"] is not None and w["z"] > 2.0,
          f"value {w['value']} z {w['z']}")
    r = ENG.analyse("T_tk", "tick", F["tick"], PRE)
    check("percussive repetition rate is found for periodic impacts", r["axes"][4]["aux"]["rep_hz"] is not None,
          str(r["axes"][4]["aux"]))


def one_sided_margins():
    ENG.apply(NOISE, nrecs(SIX), [])
    r = ENG.analyse("T_m", "M07", N["N7"], PRE)
    ax = {a["key"]: a for a in r["axes"]}
    check("symptom axes (wobble, tone, perc) have only an upper dashed line",
          all(ax[k]["side"] == "up" and ax[k]["edge"][0] is None and ax[k]["edge"][1] is not None
              for k in ("wobble", "tone", "perc")))
    check("loudness and sharpness have dashed lines on both sides",
          all(ax[k]["side"] == "both" and None not in ax[k]["edge"] for k in ("loud", "sharp")))
    up = scoring.axis_stat([10.0, 11.0, 12.0, 10.5, 11.5], 0.8, "up", C.AXIS_MARGIN_K, True)
    both = scoring.axis_stat([10.0, 11.0, 12.0, 10.5, 11.5], 0.8, "both", C.AXIS_MARGIN_K, True)
    check("an up-only axis never flags a value below the band; a both-sided one does",
          not scoring.axis_out(2.0, up) and scoring.axis_out(20.0, up) and scoring.axis_out(2.0, both))
    lv = ENG.live(N["N7"][-SR:])
    check("live() gives five values / valid / z and no 'out'", set(lv) == {"values", "valid", "z"}
          and len(lv["values"]) == 5 and all(isinstance(v, bool) for v in lv["valid"]) and jsonable(lv))
    zl = [abs(z) for z in lv["z"] if z is not None]
    check("live z of a normal motor stays moderate against the pooled normal segments",
          len(zl) >= 4 and max(zl) < 4.0, f"z {lv['z']}")
    lv0 = ENG.live(np.zeros(SR, np.float32))
    check("live() of silence is all null / invalid", lv0["values"] == [None] * 5 and lv0["valid"] == [False] * 5)


def map_placement():
    axes = tuple(C.AXES)
    nbr = scoring.neighbours(axes, C.MAP_AXIS_DEG)
    mz = [1.0] * 5
    deg, d = scoring.polar_dir([0.2, 0.0, 0.1, 4.0, 2.0], mz, axes, C.MAP_AXIS_DEG, nbr, C.MAP_TILT_MAX_DEG)
    exp = C.MAP_AXIS_DEG["sharp"] - C.MAP_TILT_MAX_DEG * 0.5          # tilted half way toward 'perc'
    check("direction = largest raised axis, tilted toward the raised neighbour", d and abs(deg - exp) < 1e-6,
          f"deg {deg} expected {exp}")
    deg, d = scoring.polar_dir([0.5, 0.2, 0.9, 0.3, 0.1], mz, axes, C.MAP_AXIS_DEG, nbr, C.MAP_TILT_MAX_DEG)
    check("no raised axis -> no direction", deg is None and d is False)
    deg, d = scoring.polar_dir([0.0, 0.0, -6.0, 0.0, 0.0], mz, axes, C.MAP_AXIS_DEG, nbr, C.MAP_TILT_MAX_DEG)
    check("a large negative z does not give a direction (raised = upward only)", deg is None and d is False)
    info = ENG.apply(NOISE, nrecs(SIX), frecs(["tick", "tone", "loud", "faint"]))
    pts = info["map"]["points"]
    inside = [p for p in pts if p["r"] is not None and p["r"] <= STRICT]
    angs = sorted(p["deg"] % 360 for p in inside)
    sep = min(((angs[(i + 1) % len(angs)] - angs[i]) % 360 for i in range(len(angs))), default=360)
    check("points inside the strict ring carry no direction and are spread on distinct angles",
          len(inside) >= 5 and all(not p["dir"] for p in inside) and sep >= 360.0 / len(pts) - 0.5,
          f"{len(inside)} inside, min separation {sep:.1f} deg")
    outside = [p for p in pts if p["r"] is not None and p["r"] > STRICT]
    check("points outside the strict ring with a raised axis carry a direction",
          len(outside) >= 3 and all(p["dir"] for p in outside), str([(p["label"], p["r"], p["dir"]) for p in outside]))
    r = ENG.analyse("T_mp", "M11", F["hiss"], PRE)
    me = r["map"]["self"]
    check("the boosted take is placed on the sharpness spoke (within the tilt)",
          me["dir"] and abs(dsp.ang_diff(me["deg"], C.MAP_AXIS_DEG["sharp"])) <= C.MAP_TILT_MAX_DEG + 1e-6
          and me["r"] == r["verdict"]["s"], str(me))
    r = ENG.analyse("T_mi", "M07", N["N7"], PRE)
    me = r["map"]["self"]
    check("a take inside the strict ring gets a fixed spread angle without direction",
          me["r"] is not None and (me["r"] > STRICT or (me["dir"] is False and me["deg"] is not None)), str(me))
    check("polar map carries the three rings", r["map"]["rings"] == {str(p): RING[p] for p in C.DIAL_POS})


def mds_stability():
    kinds = ["tick", "tone", "hiss", "faint"]
    i4 = ENG.apply(NOISE, [], frecs(kinds))
    i5 = ENG.apply(NOISE, [], frecs(kinds + ["loud"]))
    L4 = {p["id"]: np.array([p["x"], p["y"]]) for p in i4["map"]["points"]}
    L5 = {p["id"]: np.array([p["x"], p["y"]]) for p in i5["map"]["points"]}
    ids = list(L4)
    A = np.stack([L5[k] for k in ids]) - np.mean([L5[k] for k in ids], axis=0)
    B = np.stack([L4[k] for k in ids]) - np.mean([L4[k] for k in ids], axis=0)
    R = dsp.procrustes_rotation(A, B)
    ang = math.degrees(math.atan2(R[0, 1], R[0, 0]))
    disp = float(np.mean([np.linalg.norm(L5[k] - L4[k]) for k in ids]))
    check("MDS + Procrustes: adding a recording neither flips nor turns the map",
          np.linalg.det(R) > 0 and abs(ang) < 25.0 and disp < 0.4, f"det {np.linalg.det(R):+.0f} turn {ang:.1f} deg, "
                                                                   f"mean move {disp:.2f}")
    check("MDS coordinates stay inside [-1, 1]",
          all(-1.0001 <= p["x"] <= 1.0001 and -1.0001 <= p["y"] <= 1.0001 for p in i5["map"]["points"]))
    r = ENG.analyse("T_mds", "M30", N["N7"], PRE)
    pr = r["map"]["pairs"]
    check("pairs (most similar / most different) come from the distance matrix and include the new take",
          pr is not None and len(pr["near"]) == 2 and len(pr["far"]) == 2 and r["map"]["self"]["x"] is not None)


def variants_ladder():
    ENG.apply(NOISE, nrecs(SIX), [])
    ENG.analyse("T_var", "M07", N["N7"], PRE)
    t = time.perf_counter()
    v = ENG.variants("T_var", N["N7"], PRE)
    dt = time.perf_counter() - t
    lad = v["ladder"]
    ss = [e["s"] for e in lad]
    check("variants: +3 / +6 / +10 dB ladder", [e["db"] for e in lad] == [float(g) for g in C.INJECT_DB],
          f"{[e['db'] for e in lad]}")
    check("variants ladder is monotone in score", len(ss) == 3 and all(s is not None for s in ss)
          and ss[0] < ss[1] < ss[2], f"s {ss} in {dt:.2f} s")
    check("the +10 dB variant is out and its box starts at segment 4 or later in 3-7 kHz",
          lad[-1]["in"][str(C.DIAL_DEFAULT)] is False and lad[-1]["box"] is not None
          and lad[-1]["box"]["seg_lo"] >= C.INJECT_FROM_SEG and lad[-1]["box"]["f_hi"] > 3000,
          str(lad[-1]["box"]))
    check("each variant carries axes, diff and display", all(len(e["axes"]) == 5 and e["disp"] is not None
                                                              for e in lad) and jsonable(v))


def variants_exclusion():
    """The variants skip the normals the original analysis skipped. Otherwise a copy of a reference file,
    once boosted (no longer identical audio), picks its own reference copy as the nearest normal."""
    ENG.apply(NOISE, nrecs(SIX), [])
    cases = {"identical audio under a new id and label": ("T_vx_dup", N["N3"], ()),
             "exclude_ids, copy at +0.17 dB": ("T_vx_excl", (N["N3"] * 1.02).astype(np.float32), ("R_N3",))}
    for name, (rid, x, ex) in cases.items():
        r = ENG.analyse(rid, "M40", x, PRE, exclude_ids=ex)
        v = ENG.variants(rid, x, PRE)
        # segments 1-2 come before the boost: against its own copy every cell would read about 0 dB
        pre_boost = [max(abs(val) for row in e["diff"]["val"] for val in row[:2]) if e["diff"] else 0.0
                     for e in v["ladder"]]
        check(f"variants skip the reference copy the analysis skipped ({name})",
              r["nearest"]["normal"] not in (None, "R_N3") and len(pre_boost) == len(C.INJECT_DB)
              and min(pre_boost) > 0.6,
              f"nearest {r['nearest']['normal']}, max |diff| before the boost per step {pre_boost}")


def ab_audio_pattern():
    n = int(DUR * SR)
    t = np.arange(n) / SR
    on = (t >= PRE).astype(np.float32)
    a = (0.3 * np.sin(2 * np.pi * 440 * t) * on + room_noise(n, 1)).astype(np.float32)
    b = (0.3 * np.sin(2 * np.pi * 880 * t) * on + room_noise(n, 2)).astype(np.float32)
    out = ENG.ab_audio(a, b, None)
    part = int(round(C.AB_PART_S * SR))
    check("A/B file length = 2 x repeats x part", len(out) == 2 * C.AB_REPEAT * part and out.dtype == np.float32,
          f"{len(out)} samples")
    peaks = []
    for i in range(2 * C.AB_REPEAT):
        seg = out[i * part:(i + 1) * part]
        f, p = signal.welch(seg, SR, nperseg=4096)
        peaks.append(float(f[np.argmax(p)]))
    check("A/B alternates A, B, A, B", all(abs(pk - (440 if i % 2 == 0 else 880)) < 15 for i, pk in enumerate(peaks)),
          f"peaks {[round(p) for p in peaks]}")
    outb = ENG.ab_audio(a, b, (300, 600))
    ra = float(np.sqrt(np.mean(outb[:part] ** 2)))
    rb = float(np.sqrt(np.mean(outb[part:2 * part] ** 2)))
    check("A/B band-pass keeps the box band only", rb < 0.2 * ra, f"rms A {ra:.3f} B {rb:.3f}")


def inject_band_only():
    ENG.apply(NOISE, nrecs(SIX), [])
    x = N["N7"]
    y = ENG.inject(x, 6.0)
    i0 = int((PRE + (C.INJECT_FROM_SEG - 1) * C.ENG_SEG_S - 0.03) * SR)
    check("inject leaves everything before segment 4 bit-exact", np.array_equal(x[:i0], y[:i0]))
    j0 = int((PRE + (C.INJECT_FROM_SEG - 1) * C.ENG_SEG_S + 0.2) * SR)
    gin = band_db(y[j0:], 3300, 6700) - band_db(x[j0:], 3300, 6700)
    glo = band_db(y[j0:], 300, 2500) - band_db(x[j0:], 300, 2500)
    ghi = band_db(y[j0:], 7600, 12000) - band_db(x[j0:], 7600, 12000)
    check("inject raises 3-7 kHz by the asked gain after segment 4", abs(gin - 6.0) < 0.5, f"{gin:+.2f} dB")
    check("inject leaves the other bands unchanged", abs(glo) < 0.3 and abs(ghi) < 0.3,
          f"below {glo:+.2f} dB, above {ghi:+.2f} dB")


def inject_origin():
    """inject(rec_id=...) (the sensitivity WAV) boosts from the origin the analysis scored with
    (t0 + fine-alignment shift), so what plays is what the ladder scored."""
    ENG.apply(NOISE, nrecs(SIX), [])
    x = motor(321, start=-0.3)                  # started before the recording: the 1 s grid moves back from t0
    r = ENG.analyse("T_inj", "early", x, PRE)
    v = ENG.variants("T_inj", x, PRE)
    t_scored = r["rec"]["t0_s"] + (C.INJECT_FROM_SEG - 1) * C.ENG_SEG_S

    def first(y):
        d = np.nonzero(y != x)[0]
        return d[0] / SR if len(d) else math.nan
    y_id = ENG.inject(x, 6.0, rec_id="T_inj")
    same = len(v["ladder"]) == len(C.INJECT_DB) and all(
        json.dumps(ENG.display(ENG.inject(x, e["db"], rec_id="T_inj"), PRE), allow_nan=False)
        == json.dumps(e["disp"], allow_nan=False) for e in v["ladder"])
    check("inject(rec_id) boosts from the scored origin (t0 + alignment) = the signal each ladder step scored",
          r["rec"]["align"] == "ok" and r["rec"]["t0_s"] <= -0.15 and abs(first(y_id) - t_scored) <= 0.002 and same,
          f"t0_s {r['rec']['t0_s']} first change {first(y_id):.3f} s vs scored {t_scored:.3f} s, "
          f"ladder display identical {same}")
    check("inject with an unknown rec_id falls back to the t0 search",
          np.array_equal(ENG.inject(x, 6.0, rec_id="T_unknown"), ENG.inject(x, 6.0)))


def schema_and_json():
    info = ENG.apply(NOISE, nrecs(SIX), frecs(["tick", "loud"]))
    r = ENG.analyse("T_js", "M11", F["hiss"], PRE)
    check("analyse result has exactly the ARCH section 5 top-level fields",
          list(r) == ["rec", "state", "verdict", "axes", "map", "diff", "box", "nearest", "level", "disp"])
    check("rec block fields", list(r["rec"]) == ["id", "label", "role", "dur_s", "pre_s", "t0_s", "t0_mode", "align",
                                                 "segs", "check"])
    check("verdict block fields", list(r["verdict"]) == ["kind", "hold", "s", "D", "U", "p", "far_ref", "far_ratio",
                                                         "ring_in"])
    check("axes in the fixed order wobble, tone, loud, sharp, perc",
          [a["key"] for a in r["axes"]] == ["wobble", "tone", "loud", "sharp", "perc"])
    keys = ["key", "value", "valid", "unit", "aux", "z", "center", "spread", "band", "edge", "side", "out", "ref",
            "trace"]
    check("each axis object has the ARCH fields", all(list(a) == keys for a in r["axes"]))
    check("units and side values", [a["unit"] for a in r["axes"]] == ["%", "dB", "dB", "dB", "%"]
          and r["axes"][2]["aux"]["mode"] == "delta" and r["axes"][0]["aux"]["basis"] == "pitch")
    check("map / diff / disp fields", set(r["map"]) == {"mode", "rings", "points", "self", "pairs"}
          and r["diff"]["rows"] == C.ENG_NBANDS and len(r["diff"]["f_edges"]) == C.ENG_NBANDS + 1
          and len(r["diff"]["val"]) == C.ENG_NBANDS and len(r["diff"]["val"][0]) == r["diff"]["cols"]
          and r["disp"]["rows"] == C.DISP_ROWS and r["level"]["over_noise_db"] is not None)
    check("verdict far_ref names a normal and ring_in has the three dial keys",
          r["verdict"]["far_ref"] in SIX and set(r["verdict"]["ring_in"]) == {str(p) for p in C.DIAL_POS})
    v = ENG.variants("T_js", F["hiss"], PRE)
    ni = ENG.noise_info(NOISE)
    check("noise_info: level, 30-band profile, tonal peaks (mains hum and the 1.2 kHz tone), ok",
          ni["ok"] and len(ni["profile"]) == C.ENG_NBANDS and any(abs(p["hz"] - 60) < 8 for p in ni["peaks"])
          and any(abs(p["hz"] - 1200) < 10 for p in ni["peaks"]), str(ni["peaks"]))
    outs = {"apply": info, "analyse": r, "variants": v, "live": ENG.live(N["N7"][-SR:]), "noise_info": ni,
            "check": ENG.check(N["N7"])}
    for st, args in (("s0", (None, [], [])), ("diff", (NOISE, nrecs(SIX[:2]), [])),
                     ("s1f", (NOISE, [], frecs(["tick", "tone"])))):
        outs[f"apply {st}"] = ENG.apply(*args)
        outs[f"analyse {st}"] = ENG.analyse(f"T_js_{st}", "M", F["hiss"], PRE)
    bad = [k for k, o in outs.items() if not jsonable(o)]
    check("every output is JSON-serialisable with allow_nan=False and plain Python types", not bad, str(bad))


def never_raises():
    ENG.apply(NOISE, nrecs(SIX), [])
    trials = {"None audio": None, "NaN audio": np.full(int(DUR * SR), np.nan, np.float32),
              "2-channel audio": np.stack([N["N7"], N["N7"]], axis=1), "tiny audio": np.zeros(10, np.float32)}
    for name, x in trials.items():
        try:
            r = ENG.analyse(f"T_bad_{name}", "bad", x, PRE)
            ok = isinstance(r, dict) and r["verdict"]["kind"] in ("in", "out", "hold", "locked", "none") and jsonable(r)
            detail = f"kind {r['verdict']['kind']} hold {r['verdict']['hold']}"
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        check(f"analyse never raises ({name})", ok, detail)
    r = ENG.analyse("T_2ch", "M", np.stack([N["N7"], N["N7"]], axis=1), PRE)
    check("2-channel input is averaged to mono and analysed", r["verdict"]["kind"] == "in", f"{r['verdict']}")


def performance():
    eng = Engine(bench=False)
    recs = nrecs([f"N{i}" for i in range(1, 9)]) + frecs(["tick", "tone"])
    t = time.perf_counter()
    eng.apply(NOISE, recs[:8], recs[8:])
    ta = time.perf_counter() - t
    check("apply() with 10 recordings (cold cache) < 5 s", ta < 5.0, f"{ta:.2f} s")
    eng.apply(NOISE, recs[:6], [])
    ts = []
    for i in range(3):
        t = time.perf_counter()
        eng.analyse(f"T_perf{i}", "M", N["N9"] if i % 2 else N["N10"], PRE)
        ts.append(time.perf_counter() - t)
    check("analyse() of a 13 s take with 6 normals < 1.5 s", max(ts) < 1.5, f"{[round(v, 3) for v in ts]} s")
    x1 = N["N7"][-SR:]
    tl = []
    for i in range(12):
        t = time.perf_counter()
        eng.live(x1)
        tl.append((time.perf_counter() - t) * 1e3)
    p95 = float(np.percentile(tl[2:], 95))
    check("live() on 1 s < 30 ms (p95)", p95 < 30.0, f"{p95:.1f} ms")


def main():
    t = time.perf_counter()
    for fn in (t0_detection, checks_and_holds, self_exclusion, states_and_proposal, distinct_motor_gate,
               proposal_reasons, duplicate_normals_once, short_normal_after_alignment, unusable_fault_samples,
               failed_noise_not_used, mds_pairs_exclusion, polar_pairs, faults_raise_axes, one_sided_margins,
               map_placement,
               mds_stability, variants_ladder, variants_exclusion, ab_audio_pattern, inject_band_only,
               inject_origin, schema_and_json, never_raises, performance):
        group(fn)
    n_fail = sum(1 for _, ok in RESULTS if not ok)
    print(f"{len(RESULTS) - n_fail}/{len(RESULTS)} checks passed in {time.perf_counter() - t:.1f} s", flush=True)
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

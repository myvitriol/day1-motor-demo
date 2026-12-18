"""Engine v2 checks on self-made synthetic steady motors (no example files, no other builder's tools needed).

Run from the repo root:   python tests/test_engine.py            exit 0 = every check passed, 1 = something failed.
                          python tests/test_engine.py --samples DIR   also writes real JSON samples of every result kind.
One English line per check. Signals are generated here with fixed seeds: constant-speed motors (harmonics of a
rotation frequency with small jitter + tilted broadband noise + room noise). A motor seed is a motor (unit), a take
seed is one recording of it: two takes of one motor share the motor seed. Faults: periodic ticks at constant
loudness, an added non-harmonic tone, +6 dB hiss in 3–7 kHz, +4 dB level, a 2.5 Hz speed wobble, and a faint tone
that must stay inside. Check takes: clipping, digital silence, a too-quiet take, a 6 % speed ramp and a 6 dB level
ramp inside one window, a level step in the middle of a take, a take shorter than one window, a speed that doubles
at constant level, a take with lost samples (NaN), a full-scale square wave. Reference traps: looped audio, the same
10 s twice in one take, the same silence in every motor, a piece of a reference recording, a wrong cache file.

Two engines run the same checks: with the ECHO embedding (T = rms(G_emb, G_band)) and with the embedding switched
off (T = G_band). On a machine without DAL / torch / weights the first engine has no embedding either; the checks
still run and say so. The disk cache of this run lives in a temporary folder (cold timings are real) and is removed
at the end.
"""
import importlib
import importlib.util
import json
import math
import os
import shutil
import sys
import tempfile
import time
import traceback
import types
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
scoring = importlib.import_module("app.engine.scoring")
reference = importlib.import_module("app.engine.reference")
windows = importlib.import_module("app.engine.windows")
Engine = eng_mod.Engine

SR = int(C.SR)
W, H = windows.win_n(C), windows.hop_n(C)
EVERY = windows.block_every(C)
POS = [str(p) for p in C.DIAL_POS]
MARGIN = {str(p): float(C.RANK_MARGIN[p]) for p in C.DIAL_POS}
M_NORMAL = MARGIN[str(C.DIAL_DEFAULT)]
RESULTS = []
TIMES = {}
T_START = time.time()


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


def cfg(**kw):
    """A copy of the config with some values changed (the engine reads only attributes)."""
    ns = types.SimpleNamespace(**{k: v for k, v in vars(C).items() if k.isupper()})
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


def cfg_mem(**kw):
    """Config for an engine without the disk cache (its folder still lies inside this run's temporary folder)."""
    return cfg(CACHE_DIR=CACHE / "mem", CACHE_DISK=False, **kw)


def timed(fn, *a, **k):
    t0 = time.perf_counter()
    out = fn(*a, **k)
    return out, time.perf_counter() - t0


# ════════════════════════════════════════════════════════════════
# synthetic signals
# ════════════════════════════════════════════════════════════════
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


def _slow(rng, n, f_lo, f_hi, std):
    """Slow random modulation: noise band-limited to f_lo..f_hi Hz, scaled to the given std."""
    X = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    X[(f < f_lo) | (f > f_hi)] = 0
    y = np.fft.irfft(X, n)
    return y / (np.std(y) + 1e-12) * std


_TYPE_PHASE = np.random.default_rng(424242).uniform(0, 6.28, 24)      # harmonic phases of the motor design


def motor(mseed, tseed=0, dur=30.0, kind=None, f_base=30.0, speed_ramp=0.0, level_ramp_db=0.0,
          level_step_db=0.0, step_at_s=None, gain_db=0.0, scale=1.0):
    """Steady motor: 24 harmonics of the rotation (small jitter, slow drift) + tilted broadband + room noise.
    mseed = the motor (unit): speed ±1 %, harmonic levels ±1 dB, tilt, EQ ±0.8 dB, level ±0.5 dB, phases a
    little off the design. tseed = one take of it: the jitter, the slow level drift and the noise are new.
    speed_ramp / level_ramp_db are per 10 s (one window)."""
    mr = np.random.default_rng(7000 + mseed)
    tr = np.random.default_rng(900000 + 1000 * mseed + tseed)
    n = int(round(dur * SR))
    t = np.arange(n) / SR
    f_rot = f_base * (1 + 0.01 * mr.uniform(-1, 1))
    amp_db = mr.uniform(-1.0, 1.0, 24)
    tilt = mr.uniform(-0.1, 0.1)
    eq_db = mr.uniform(-0.8, 0.8, 10)
    lvl = mr.uniform(-0.5, 0.5)
    ph_h = _TYPE_PHASE + mr.normal(0, 0.3, 24)
    jit = _slow(tr, n, 0.2, 3.0, 0.0015) + _slow(tr, n, 0.02, 0.2, 0.001)
    wob = 0.012 * np.sin(2 * np.pi * 2.5 * t + tr.uniform(0, 6.28)) if kind == "wobble" else 0.0
    frot = f_rot * (1 + jit + wob) * (1 + speed_ramp * t / 10.0)
    phase = 2 * np.pi * np.cumsum(frot) / SR
    x = np.zeros(n)
    for h in range(1, 25):
        a = 0.05 * h ** -0.8 * 10 ** (amp_db[h - 1] / 20) * (3.0 if h == 7 else 1.0)    # one clear slot harmonic
        x += a * np.sin(h * phase + ph_h[h - 1])
    x *= 10 ** (_slow(tr, n, 0.03, 0.3, 0.25) / 20)
    Wn = np.fft.rfft(tr.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    shape = np.where((f >= 80) & (f <= 14000), (np.maximum(f, 80) / 1000.0) ** (-0.5 + tilt), 0.0)
    bb = np.fft.irfft(Wn * shape, n)
    x += bb * (0.012 / np.std(bb)) * 10 ** (_slow(tr, n, 0.03, 0.3, 0.25) / 20)
    if kind == "tick":
        k = np.arange(int(0.003 * SR))
        burst = np.sin(2 * np.pi * 5200 * k / SR) * np.exp(-k / (0.0006 * SR))
        y = np.zeros(n)
        for i in np.nonzero(np.diff(np.floor(phase * 3.3 / (2 * np.pi))) > 0)[0]:
            j = min(n, i + len(k))
            y[i:j] += 0.2 * burst[:j - i]
        x = (x + y) * np.sqrt(np.mean(x ** 2) / np.mean((x + y) ** 2))       # impacts at constant loudness
    elif kind in ("tone", "faint"):
        x += (0.012 if kind == "tone" else 0.0006) * np.sin(83.3 * phase)    # between two harmonics
    elif kind == "hiss":
        x = np.fft.irfft(np.fft.rfft(x) * np.where((f >= 3000) & (f <= 7000), 10 ** (6.0 / 20), 1.0), n)
    elif kind == "loud":
        gain_db = gain_db + 4.0
    anchors = np.geomspace(30, 20000, 10)
    g = np.interp(np.log(np.maximum(f, 30)), np.log(anchors), eq_db)
    x = np.fft.irfft(np.fft.rfft(x) * 10 ** (g / 20), n)
    gain = lvl + gain_db + level_ramp_db * t / 10.0
    if step_at_s is not None:
        gain = gain + level_step_db * (t >= step_at_s)
    x = x * 10 ** (gain / 20) * scale
    return (x + room_noise(n, 31 * mseed + tseed + 7)).astype(np.float32)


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
KINDS = ("tick", "tone", "hiss", "loud", "wobble", "faint")
INTENDED = {"tick": "perc", "tone": "tone", "hiss": "sharp", "loud": "loud", "wobble": "wobble"}
MUST_OUT = ("tick", "tone", "hiss", "loud")
A_REF = motor(1, 0, 60.0)                                   # scene S: the reference minute of motor A
A_OK = motor(1, 5, 30.0)                                    # the same motor, another take
A_F = {k: motor(1, 5, 30.0, kind=k) for k in KINDS}         # the same motor with a fault
EVEN = (np.tile(A_REF[:7 * SR + 17], 9)[:60 * SR]           # a 7 s loop + a trace of new noise: perfectly even sound
        + 1e-5 * np.random.default_rng(77).standard_normal(60 * SR)).astype(np.float32)
N = {f"N{i}": motor(10 + i, 0, 30.0) for i in range(1, 9)}  # scene M: eight motors (N7 · N8 stay outside)
N1B = motor(11, 1, 30.0)                                    # motor N1 recorded again
M_F = {k: motor(21, 0, 30.0, kind=k) for k in KINDS}        # another motor with a fault
SIX = [f"N{i}" for i in range(1, 7)]


def take_a(tid="A_ref", x=None):
    return (tid, "A", A_REF if x is None else x, {"motor": "A"})


def takes_n(names):
    return [(f"R_{n}", n, N[n], {"motor": f"motor_{n}"}) for n in names]


def takes_f(src, kinds, prefix="S"):
    return [(f"{prefix}_{k}", f"F-{k}", src[k], {}) for k in kinds]


CACHE = Path(tempfile.mkdtemp(prefix="day1_engine_test_"))
print("starting engines ...", flush=True)
ENG = Engine(cfg(CACHE_DIR=CACHE / "main"), bench=True)                       # with the embedding (if it loads)
ENB = Engine(cfg(CACHE_DIR=CACHE / "main", EMB_ENABLE=False), bench=False)    # T = G_band
if not ENG.embedding:
    print(f"NOTE  no embedding on this machine ({ENG.embedding_note}) - both engines run T = G_band", flush=True)
ENGINES = (("emb" if ENG.embedding else "band*", ENG), ("band", ENB))


# ════════════════════════════════════════════════════════════════
# independent recomputation of the nested LOO threshold (plain loops, spec §17.4–17.5)
# ════════════════════════════════════════════════════════════════
def naive_threshold(ref, use_emb):
    """thr, unit LOO values and whether a floor was needed, straight from the definitions — shares no scoring code
    with the engine."""
    nb = int(C.ENG_NBANDS)
    band, K, n_rows = ref.band, ref.K, ref.N
    emb = ref.emb if use_emb else None
    floor = np.array([C.SCALE_FLOOR_DB] * nb + [C.SCALE_FLOOR_IQR_DB] * nb + [C.SCALE_FLOOR_IMPACT_DB])
    valid = ref.mask
    rows = [list(map(int, r)) for r in ref.unit_rows]
    scene_m = ref.struct == "M"

    def shares(j, u):                       # reference window j shares audio with unit u
        if scene_m:
            return ref.w_motor[j] == u
        i = rows[u][0]
        return ref.w_take[j] == ref.w_take[i] and abs(ref.w_t[j] - ref.w_t[i]) < C.ANA_WIN_S - 1e-9

    def meets(i, j):                        # window i may be compared with window j
        if ref.w_take[i] == ref.w_take[j] and abs(ref.w_t[i] - ref.w_t[j]) < C.ANA_WIN_S - 1e-9:
            return False
        return not (scene_m and ref.w_motor[i] == ref.w_motor[j])

    def scale(units):
        V = ref.unit_vec[units]
        n = len(units)
        mad = 1.4826 * np.median(np.abs(V - np.median(V, axis=0)), axis=0) if n >= 2 else np.zeros(V.shape[1])
        return np.maximum(mad, floor) * math.sqrt(1 + 1 / n)

    def q(x, r, a):
        e = ((x - r) / a)[valid]
        e2m = (((x - r) / a) ** 2)[:nb]
        vm = valid[:nb]
        blk = [math.sqrt(e2m[c:c + C.BLOCK_BANDS].mean()) for c in range(nb - C.BLOCK_BANDS + 1)
               if vm[c:c + C.BLOCK_BANDS].all()]
        return math.sqrt(np.mean(e * e)) + C.BLOCK_LAMBDA * (max(blk) if blk else 0.0)

    def d(v, removed):                      # d_p(v | Units − removed): v's rows against what is left, v left out too
        out = set(removed) | {v}
        a = scale([u for u in range(K) if u not in out])
        cols = [j for j in range(n_rows) if not any(shares(j, u) for u in out)]
        db, de = [], []
        for i in rows[v]:
            cs = [j for j in cols if meets(i, j)]
            db.append(min(q(band[i], band[j], a) for j in cs))
            if emb is not None:
                de.append(min(1.0 - float(emb[i] @ emb[j]) for j in cs))
        return {"band": float(np.median(db)), "emb": float(np.median(de)) if de else None}

    parts = ("emb", "band") if emb is not None else ("band",)
    low = {"emb": C.EMB_U_FLOOR, "band": C.BAND_U_FLOOR}
    T, G, floored = [], {p: [] for p in parts}, False
    for u in range(K):
        du = d(u, ())
        others = [d(v, (u,)) for v in range(K) if v != u]
        g = []
        for p in parts:
            med = float(np.median([o[p] for o in others]))
            floored |= med < low[p]
            g.append(du[p] / max(med, low[p]))
            G[p].append(g[-1])
        T.append(math.sqrt(np.mean(np.square(g))))
    floored |= any(np.median([d(v, ())[p] for v in range(K)]) < low[p] for p in parts) or max(T) < C.THR_FLOOR
    return max(max(T), C.THR_FLOOR), T, bool(floored), {p: max(max(G[p]), C.THR_FLOOR) for p in parts}


# ════════════════════════════════════════════════════════════════
# checks
# ════════════════════════════════════════════════════════════════
def timing_and_disk_cache():
    """First use of the fresh cache: cold timings, then warm, then a second engine on the same folder."""
    six = takes_n(SIX)
    info, t_cold = timed(ENG.apply, NOISE, six, [])
    TIMES["apply 6 motors x 30 s, cold"] = t_cold
    check("apply of six motors gives the range state (scene M)", info["state"] == "range" and info["scene"] == "M"
          and info["n_motor"] == 6 and info["n_take"] == 6 and info["n_win"] == 54 and info["n_block"] == 18,
          f"state {info['state']} n_win {info['n_win']} n_block {info['n_block']} in {t_cold:.1f} s")
    info2, t_warm = timed(ENG.apply, NOISE, six, [])
    TIMES["apply 6 motors x 30 s, warm (memory)"] = t_warm
    check("applying the same setup again gives the same numbers", info2 == info, f"{t_warm:.2f} s")
    r1, t_an = timed(ENG.analyse, "T_n7", "N7", N["N7"])
    TIMES["analyse a 30 s take, cold"] = t_an
    r1w, t_anw = timed(ENG.analyse, "T_n7", "N7", N["N7"])
    TIMES["analyse a 30 s take, warm"] = t_anw
    check("analysing the same take twice gives the same result", r1 == r1w, f"{t_an:.2f} s then {t_anw:.2f} s")
    # a second engine: nothing in memory, everything on disk
    E2 = Engine(cfg(CACHE_DIR=CACHE / "main"), bench=False)
    info3, t_disk = timed(E2.apply, NOISE, six, [])
    TIMES["apply 6 motors x 30 s, second engine (disk)"] = t_disk
    r2 = E2.analyse("T_n7", "N7", N["N7"])
    check("a second engine on the same cache folder reproduces the applied info and the result exactly",
          info3 == info and r2 == r1, f"thr {info3['thr']} vs {info['thr']}, r {r2['verdict']['r']} vs {r1['verdict']['r']}")
    check("... and is faster than the cold run", t_disk < 0.5 * t_cold and E2.store.hits["disk"] >= 54
          and E2.store.hits["miss"] == 0, f"{t_disk:.2f} s vs {t_cold:.2f} s, hits {E2.store.hits}")
    # a corrupt entry is ignored and written again
    files = sorted((CACHE / "main" / "win").glob("*/*.npz"))
    size0 = files[0].stat().st_size
    files[0].write_bytes(files[0].read_bytes()[:200])
    files[1].write_bytes(b"not a cache file")
    E3 = Engine(cfg(CACHE_DIR=CACHE / "main"), bench=False)
    info4 = E3.apply(NOISE, six, [])
    r3 = E3.analyse("T_n7", "N7", N["N7"])
    check("corrupt cache entries are ignored, recomputed and written again", info4 == info and r3 == r1
          and E3.store.hits["miss"] >= 1 and files[0].stat().st_size == size0,
          f"misses {E3.store.hits['miss']}, file {files[0].stat().st_size} B (was {size0})")
    names = [f.name for f in files[:3]]
    check("cache files are named by the sha1 of the int16 samples and the feature signature",
          all(len(n.split("_")[0]) == 40 and n.endswith(f"_{ENG.store.sig}.npz") for n in names), names[0])
    if ENG.embedding:
        dal = Path(importlib.import_module("DAL").__file__).resolve().parent
        fresh = [p for p in dal.rglob("*.pyc") if p.stat().st_mtime >= T_START - 1]
        check("nothing was written inside the DAL folder (bytecode goes to the cache folder)",
              not fresh and sys.pycache_prefix == str(CACHE / "main" / "pyc"), f"pycache_prefix {sys.pycache_prefix}")


def live_equals_offline():
    """A window computed live (window()) equals the same window computed offline (analyse()) — exactly.
    Two engines without any disk cache, so nothing is shared between the two computations."""
    x = A_OK[:int(15 * SR)]
    E1 = Engine(cfg_mem(), bench=False)
    E2 = Engine(cfg_mem(), bench=False)
    live = []
    ts = []
    for k in range(3):
        wi, dt = timed(E1.window, "L", x[k * H:k * H + W], k, k * C.ANA_HOP_S)
        live.append(wi)
        ts.append(dt)
    TIMES[f"window() {'with' if E1.embedding else 'without'} embedding, cold (median of 3)"] = float(np.median(ts))
    off = E2.analyse("L", "x", x)
    same_axes = all(off["windows"][k]["axes"] == [live[k]["axes"][a]["value"] for a in C.AXES] for k in range(3))
    same_check = all(off["windows"][k]["check"] == live[k]["check"] for k in range(3))
    check("live window() and offline analyse() report the same axis values and checks", same_axes and same_check,
          f"window 2 axes {off['windows'][2]['axes']}")
    exact = True
    for k in range(3):
        a = E1._live["L"][k]
        b = E2.store.mem[a.sha]
        for name in ("pb", "imp", "pa", "pah", "eh", "ep", "wob", "tone", "tone_hz"):
            exact &= np.array_equal(getattr(a, name), getattr(b, name), equal_nan=True)
        for name in ("peak", "clip_runs", "lvl_db", "lvl_med", "lvl_first", "lvl_last"):
            exact &= getattr(a, name) == getattr(b, name)
        if E1.embedding:
            exact &= a.emb is not None and b.emb is not None and np.array_equal(a.emb, b.emb)
    check("the window records (segment sums, check material, embedding) are bit-identical live and offline", exact)
    fin = E1.finish("L", "x", x)
    check("finish() reuses the live windows of its take (no window is computed twice)",
          E1.store.hits["miss"] == 3 and fin["windows"] == off["windows"], f"hits {E1.store.hits}")
    a = E1._live["L"][0]
    f = windows.derive(a, E1.ref.nctx, E1.T, E1.C)
    check("band-61 and the five axis values of a window are finite", f.band.shape == (61,) and np.isfinite(f.band).all()
          and np.isfinite(f.axes).all(), f"axes {np.round(f.axes, 3).tolist()}")
    if E1.embedding:
        v = a.unit_emb()
        check("the embedding is a finite unit vector", v.shape == (E1.emb.dim,) and np.isfinite(v).all()
              and abs(float(v @ v) - 1.0) < 1e-9, f"dim {v.size}")
    # without the embedding: its own timing, no torch call
    E4 = Engine(cfg_mem(EMB_ENABLE=False), bench=False)
    ts = [timed(E4.window, "L", x[k * H:k * H + W], k)[1] for k in range(3)]
    TIMES["window() without embedding, cold (median of 3)"] = float(np.median(ts))
    check("an engine with the embedding switched off says so and still gives window results",
          E4.embedding is False and E4.info()["embedding"] is False and E4.info()["parts"] == ["band"]
          and E4._live["L"][0].emb is None)
    short = E1.window("L2", x[:W - 10], 0)
    check("a window with too few samples comes back error-shaped (never raises)",
          short["check"] == {"ok": False, "flags": ["error"]} and short["kind"] == "hold" and jsonable(short))


def features_differ_between_motors():
    T, CC = ENG.T, ENG.C
    nctx = ENG.ref.nctx
    a0 = ENG._take("a0", None, A_REF[:30 * SR], {}, "x", nctx)
    a1 = ENG._take("a1", None, A_OK, {}, "x", nctx)
    n1 = ENG._take("n1", None, N["N1"], {}, "x", nctx)
    n2 = ENG._take("n2", None, N["N2"], {}, "x", nctx)
    floor = ENG.ref.floor
    d_same = reference.pair_distance(a0, a1, floor, T, CC)
    d_diff = [reference.pair_distance(a0, n1, floor, T, CC), reference.pair_distance(n1, n2, floor, T, CC),
              reference.pair_distance(a1, n2, floor, T, CC)]
    check("band-61 differs between motors and less between two takes of one motor",
          d_same > 0 and min(d_diff) > 2 * d_same, f"same motor {d_same:.3f}, other motors {np.round(d_diff, 3).tolist()}")
    if ENG.embedding:
        c = lambda p, q: float(1 - np.median(p.emb, axis=0) @ np.median(q.emb, axis=0)
                               / (np.linalg.norm(np.median(p.emb, axis=0)) * np.linalg.norm(np.median(q.emb, axis=0))))
        e_same, e_diff = c(a0, a1), [c(a0, n1), c(n1, n2), c(a1, n2)]
        check("the embedding differs between motors and less between two takes of one motor",
              e_same >= 0 and min(e_diff) > 2 * e_same, f"same motor {e_same:.2e}, other motors {[f'{v:.2e}' for v in e_diff]}")
    f0 = [w.f0_med for w in a0.wins]
    check("the rotation frequency is tracked in every window of a steady take",
          np.isfinite(f0).all() and abs(np.median(f0) / 30.0 - 1) < 0.02, f"{np.median(f0):.2f} Hz")


def window_and_take_checks():
    ENG.apply(NOISE, [], [])                         # room noise only: the quiet check has its reference
    d = 12.5                                         # two windows
    cases = {
        "clip": np.clip(motor(2, 1, d) * 30, -1, 1).astype(np.float32),
        "silent": np.zeros(int(d * SR), np.float32),
        "quiet": motor(2, 2, d, scale=10 ** (-28 / 20)),
        "unsteady": motor(2, 3, d, speed_ramp=0.06),                 # 6 % faster over one window
    }
    for flag, x in cases.items():
        c = ENG.check(x)
        r = ENG.analyse(f"T_{flag}", flag, x)
        wf = [w["check"]["flags"] for w in r["windows"]]
        check(f"window check '{flag}': every window carries the flag and the take is held with that code",
              c["flags"] == [flag, "few"] and not c["ok"] and all(flag in f for f in wf)
              and r["rec"]["check"]["flags"][0] == flag and r["verdict"]["hold"] == flag
              and r["rec"]["n_valid"] == 0, f"check() {c['flags']} windows {wf}")
    x = motor(2, 4, d, level_ramp_db=6.0)
    r = ENG.analyse("T_lramp", "ramp", x)
    check("a 6 dB level ramp inside a window is unsteady as well",
          all(w["check"]["flags"] == ["unsteady"] for w in r["windows"]) and r["verdict"]["hold"] == "unsteady"
          and all(abs(w["steady"]["level_db"]) > C.STEADY_LEVEL_DB for w in r["windows"]),
          f"level change {[w['steady']['level_db'] for w in r['windows']]} dB")
    r = ENG.analyse("T_sramp", "ramp", cases["unsteady"])
    check("the speed ramp is reported as a relative F0 change above the limit",
          all(abs(w["steady"]["f0_rel"]) > C.STEADY_F0_REL for w in r["windows"]),
          f"f0 change {[w['steady']['f0_rel'] for w in r['windows']]}")
    c = ENG.check(A_OK)
    check("a steady take passes: every window valid", c["ok"] and c["flags"] == [] and c["n_win"] == 9
          and c["n_valid"] == 9 and c["n_block"] == 3, str(c))
    c8, c10 = ENG.check(A_OK[:8 * SR]), ENG.check(A_OK[:10 * SR])
    check("shorter than one window = 'short'; one valid window only = 'few'",
          c8["flags"] == ["short"] and c8["n_win"] == 0 and c10["flags"] == ["few"] and c10["n_win"] == 1, f"{c8} {c10}")
    n_ok = [windows.n_windows(int(s * SR), C) for s in (9.99, 10, 12.4, 12.5, 30, 60)]
    check("window and block counts follow n_win = floor((dur − 10) / 2.5) + 1 and n_block = floor(dur / 10)",
          n_ok == [0, 1, 1, 2, 9, 21] and windows.n_blocks(60 * SR, C) == 6 and EVERY == 4, str(n_ok))
    # a level step in the middle: the windows across it are flagged, the rest still decide
    ENG.apply(NOISE, [take_a()], [])
    x = motor(1, 8, 30.0, level_step_db=6.0, step_at_s=15.0)
    r = ENG.analyse("T_step", "step", x)
    flagged = [w["idx"] for w in r["windows"] if not w["check"]["ok"]]
    votes = [w["idx"] for w in r["windows"] if w["vote"]]
    check("a flagged window does not vote, the take is still judged on the others",
          flagged and votes and not set(flagged) & set(votes) and r["verdict"]["kind"] in ("in", "out")
          and r["verdict"]["n_in"] + r["verdict"]["n_out"] == len(votes) and r["rec"]["n_valid"] == len(votes),
          f"flagged {flagged} voting {votes} kind {r['verdict']['kind']}")
    for flag, x in cases.items():
        r = ENG.analyse(f"T_{flag}", flag, x)
        check(f"with a reference applied a '{flag}' take is held, not judged",
              r["verdict"]["kind"] == "hold" and r["verdict"]["hold"] == flag and r["verdict"]["r"] is None)
    r = ENG.analyse("T_clip", "clip", cases["clip"])
    r1 = ENG.analyse("T_one", "one window", A_OK[:10 * SR])
    check("a held take explains only what it heard: no axis value and no nearest normal without a usable window, "
          "both with one",
          r["verdict"]["kind"] == "hold" and all(a["value"] is None and not a["out"] for a in r["axes"])
          and r["verdict"]["top_axis"] is None and r["nearest"] == {"normal": None, "t_s": None, "sample": None}
          and r["level"]["dbfs"] is not None and r1["verdict"]["hold"] == "few"
          and sum(a["value"] is not None for a in r1["axes"]) >= 4 and r1["nearest"]["normal"] == "A_ref")
    fresh = Engine(cfg_mem(EMB_ENABLE=False), bench=False)                        # no room noise measured
    c = fresh.check(cases["quiet"])
    check("without a room-noise profile no take is called 'quiet'", c["ok"] and c["flags"] == [], str(c))
    info = ENG.apply(NOISE, takes_n(SIX) + [("R_bad", "bad", cases["silent"], {})], [])
    bad = [n for n in info["normals"] if n["id"] == "R_bad"][0]
    check("a normal that fails its check is listed but never enters the reference",
          info["n_motor"] == 6 and bad["used"] is False and bad["reason"] == "silent" and bad["r"] is None
          and not bad["check"]["ok"])
    info = ENG.apply(np.zeros(5 * SR, np.float32), [take_a()], [])
    check("a room-noise take that fails its check is reported and not used",
          info["noise"] is not None and info["noise"]["ok"] is False and info["noise"]["used"] is False
          and "silent" in info["noise"]["flags"] and info["state"] == "base", str(info["noise"]["flags"]))


def states_and_gates():
    E = ENG
    info = E.apply(None, [], [])
    r = E.analyse("T_s0", "x", A_OK)
    check("state s0: nothing applied -> observation only (no verdict, empty map, no difference view)",
          info["state"] == "s0" and info["scene"] is None and info["has_samples"] is False
          and r["state"] == "s0" and r["verdict"]["kind"] == "none" and r["verdict"]["r"] is None
          and r["map"]["mode"] == "empty" and r["diff"] is None and r["box"] is None
          and r["axes"][2]["aux"]["mode"] == "dbfs" and all(a["z"] is None and a["band"] is None for a in r["axes"])
          and all(len(a["dist"]) == r["rec"]["n_win"] and a["value"] is not None for a in r["axes"])
          and info["proposal"]["reason"] == "few_normals" and info["thr"] is None)
    info = E.apply(NOISE, [], takes_f(M_F, ("tick", "tone", "hiss", "faint")))
    r = E.analyse("S_loud", "F-loud", M_F["loud"], role="sample")
    check("state faults: samples only -> verdict locked, samples against each other on an MDS map",
          info["state"] == "faults" and info["scene"] is None and info["has_samples"] and info["n_sample"] == 4
          and r["verdict"]["kind"] == "locked" and r["map"]["mode"] == "mds" and r["map"]["pairs"] is not None
          and len(r["map"]["points"]) == 4 and r["map"]["self"]["x"] is not None
          and r["nearest"]["normal"] is None and r["nearest"]["sample"] is not None and r["diff"] is None
          and all(a["edge"] == [None, None] and not a["out"] and len(a["ref"]) == 4 for a in r["axes"]),
          f"nearest sample {r['nearest']['sample']}")
    info = E.apply(NOISE, [take_a("A_30", A_OK)], [])
    r = E.analyse("T_d1", "x", A_F["hiss"])
    check("one motor with 30 s (3 blocks) -> diff: differences only, no verdict, no band on the axes",
          info["state"] == "diff" and info["scene"] is None and info["n_motor"] == 1 and info["n_block"] == 3
          and info["n_win"] == 9 and info["thr"] is None and r["verdict"]["kind"] == "none"
          and r["diff"] is not None and r["box"] is not None and r["nearest"]["normal"] == "A_30"
          and r["map"]["mode"] == "mds" and all(a["band"] is None and len(a["ref"]) == 3 for a in r["axes"]),
          f"box {r['box']}")
    info = E.apply(NOISE, [take_a("A_50", A_REF[:50 * SR])], [])
    check("one motor with 50 s (5 blocks) is still diff", info["state"] == "diff" and info["n_block"] == 5)
    info = E.apply(NOISE, [take_a()], [])
    check("one motor with 60 s (6 blocks) -> base (scene S, unit = block)",
          info["state"] == "base" and info["scene"] == "S" and info["unit"] == "block" and info["n_unit"] == 6
          and info["n_motor"] == 1 and info["n_win"] == 21 and info["n_block"] == 6 and info["thr"] is not None)
    info = E.apply(NOISE, [take_a("A_1", A_REF[:30 * SR]), take_a("A_2", A_REF[30 * SR:])], [])
    check("two takes of one motor add up: 3 + 3 blocks -> base", info["state"] == "base" and info["n_take"] == 2
          and info["n_motor"] == 1 and info["n_block"] == 6 and info["n_win"] == 18)
    info = E.apply(NOISE, [take_a()] + takes_n(["N1"]), [])
    check("a second motor next to the 60 s reference -> diff (base needs exactly one motor)",
          info["state"] == "diff" and info["n_motor"] == 2)
    for k in (2, 4):
        info = E.apply(NOISE, takes_n(SIX[:k]), [])
        check(f"{k} motors -> diff", info["state"] == "diff" and info["n_motor"] == k and info["map"]["mode"] == "mds"
              and info["map"]["pairs"] is not None)
    info = E.apply(NOISE, takes_n(SIX[:5]), [])
    check("5 motors -> range (scene M, unit = motor)", info["state"] == "range" and info["scene"] == "M"
          and info["unit"] == "motor" and info["n_unit"] == 5 and info["map"]["mode"] == "polar")
    again = ("R_N1b", "N1 again", N1B, {"motor": "motor_N1"})
    info = E.apply(NOISE, takes_n(SIX[:4]) + [again], [])
    check("the same motor recorded twice counts once: 5 takes of 4 motors -> diff",
          info["state"] == "diff" and info["n_motor"] == 4 and info["n_take"] == 5
          and [n["motor_no"] for n in info["normals"]] == [1, 2, 3, 4, 1])
    info = E.apply(NOISE, takes_n(SIX[:5]) + [again], [])
    check("... and 6 takes of 5 motors -> range with 5 units", info["state"] == "range" and info["n_motor"] == 5
          and info["n_take"] == 6 and info["n_unit"] == 5 and info["n_win"] == 54)
    copy = ("R_copy", "copy of N1", N["N1"], {"motor": "another_name"})
    info = E.apply(NOISE, takes_n(SIX[:5]) + [copy], [])
    row = [n for n in info["normals"] if n["id"] == "R_copy"][0]
    check("the same audio applied twice is used once (dup), whatever it is called",
          info["n_motor"] == 5 and info["n_take"] == 5 and info["n_win"] == 45 and row["used"] is False
          and row["reason"] == "dup" and row["dup_of"] == "R_N1", f"{row['reason']} of {row['dup_of']}")
    info = E.apply(NOISE, [(f"R{i}", f"M{i}", N[f"N{i}"], {}) for i in range(1, 6)], [])
    check("takes without a motor mark are separate motors", info["state"] == "range" and info["n_motor"] == 5)
    info = E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tick", "tone")))
    check("samples never enter the reference; has_samples is a flag on the state",
          info["state"] == "range" and info["has_samples"] and info["n_sample"] == 2 and info["n_motor"] == 6
          and info["n_win"] == 54)


def thresholds_and_units():
    for scene, normals in (("S", [take_a()]), ("M", takes_n(SIX))):
        for tag, E in ENGINES:
            info = E.apply(NOISE, normals, [])
            ref = E.ref
            thr, Tn, low, gmax = naive_threshold(ref, E.embedding)
            Te = [float(v) for v in ref.nest.T_unit]
            check(f"[{scene} {tag}] thr equals the largest nested LOO value of the units (independent recomputation)",
                  abs(ref.nest.thr - thr) < 1e-9 * max(1.0, thr) and np.allclose(Te, Tn, rtol=1e-9, atol=1e-12)
                  and abs(info["thr"] - round(thr, 4)) < 1e-9, f"thr {thr:.4f}, unit T {np.round(Tn, 3).tolist()}")
            check(f"[{scene} {tag}] the floors (divisors, threshold) are reported when they were needed; the largest "
                  "value per part is the denominator of the part ratios",
                  info["floored"] == low and all(abs(ref.nest.gmax[p] - gmax[p]) < 1e-9 * gmax[p] for p in gmax),
                  f"floored {info['floored']}, U {info['U']}, part maxima {({p: round(v, 3) for p, v in gmax.items()})}")
            rs = [p["r"] for p in info["map"]["points"] if p["role"] == "normal"]
            check(f"[{scene} {tag}] every reference unit has r <= 1; the largest sits at 1 unless the threshold is at its floor",
                  len(rs) == info["n_unit"] and (max(rs) == 1.0 or (low and thr == C.THR_FLOOR and max(rs) < 1.0))
                  and min(rs) > 0 and all(n["r"] is not None and n["r"] <= 1.0 for n in info["normals"] if n["used"]),
                  f"unit r {rs}")
            tid, lab, x, _m = normals[0]
            r = E.analyse(tid, lab, x)
            v = r["verdict"]
            row = [n for n in info["normals"] if n["id"] == tid][0]
            check(f"[{scene} {tag}] a reference recording re-scored gets its unit's LOO r (<= 1, inside at every dial)",
                  v["unit_based"] and v["r"] == row["r"] and v["r"] <= 1.0 and v["kind"] == "in"
                  and all(v["ring_in"][p] for p in POS) and all(w["ref"] for w in r["windows"]),
                  f"r {v['r']} (applied info {row['r']})")
            U = info["U"]
            check(f"[{scene} {tag}] divisors: one per part in use",
                  U["band"] is not None and U["band"] > 0 and (U["emb"] is not None) == E.embedding, str(U))


def verdicts():
    for scene, normals, okx, faults in (("S", [take_a()], A_OK, A_F), ("M", takes_n(SIX), N["N7"], M_F)):
        for tag, E in ENGINES:
            info = E.apply(NOISE, normals, [])
            E.dial_pos = int(C.DIAL_DEFAULT)
            r = E.analyse("T_ok", "ok", okx)
            v = r["verdict"]
            line = {"ok": v["r"]}
            check(f"[{scene} {tag}] a held-out normal take is inside at the normal dial",
                  v["kind"] == "in" and v["r"] <= M_NORMAL and v["ring_in"][str(C.DIAL_DEFAULT)]
                  and v["n_in"] + v["n_out"] == sum(w["vote"] for w in r["windows"]) == 9,
                  f"r {v['r']} G_emb {v['G_emb']} G_band {v['G_band']} n_out {v['n_out']}")
            wins = [w for w in r["windows"] if w["vote"]]
            mg = {p: float(np.median([w[p] for w in wins])) for p in (("emb", "band") if E.embedding else ("band",))}
            med = math.sqrt(np.mean([g * g for g in mg.values()]))
            check(f"[{scene} {tag}] take T = the combination of the median part ratios, r = T / thr",
                  abs(v["T"] - med) < 2e-3 * max(1, med) and abs(v["r"] - v["T"] / v["thr"]) < 2e-3
                  and v["thr"] == info["thr"] and r["map"]["self"]["trail"] == [w["r"] for w in r["windows"]],
                  f"T {v['T']} from the parts {med:.4f} thr {v['thr']}")
            gm = E.ref.nest.gmax
            check(f"[{scene} {tag}] part ratios on the scale of r: G / the largest value of that part in the reference",
                  abs(v["r_band"] - v["G_band"] / gm["band"]) < 2e-3 and all(
                      abs(w["r_band"] - w["band"] / gm["band"]) < 2e-3 for w in wins)
                  and ((v["r_emb"] is None) if not E.embedding else abs(v["r_emb"] - v["G_emb"] / gm["emb"]) < 2e-3),
                  f"r {v['r']} r_emb {v['r_emb']} r_band {v['r_band']}")
            if E.embedding:
                ok = all(abs(w["T"] - math.sqrt((w["emb"] ** 2 + w["band"] ** 2) / 2)) < 2e-3 * max(1, w["T"]) for w in wins)
                check(f"[{scene} {tag}] window T = rms(G_emb, G_band); the part that is farther out is named",
                      ok and v["top"] == ("emb" if v["r_emb"] > v["r_band"] else "band"), f"top {v['top']}")
            else:
                check(f"[{scene} {tag}] without the embedding window T = G_band",
                      all(abs(w["T"] - w["band"]) < 1e-3 * max(1, w["T"]) and w["emb"] is None for w in wins)
                      and v["G_emb"] is None and v["top"] == "band")
            for kind in KINDS:
                rk = E.analyse(f"T_{kind}", kind, faults[kind])
                vk = rk["verdict"]
                line[kind] = vk["r"]
                if kind in MUST_OUT:
                    check(f"[{scene} {tag}] a '{kind}' take is outside at the normal dial",
                          vk["kind"] == "out" and vk["r"] > M_NORMAL and vk["n_out"] >= 5,
                          f"r {vk['r']} G_emb {vk['G_emb']} G_band {vk['G_band']} top {vk['top']} axis {vk['top_axis']}")
                elif kind == "faint":
                    check(f"[{scene} {tag}] a faint change stays inside", vk["kind"] == "in" and vk["r"] <= M_NORMAL,
                          f"r {vk['r']}")
            TIMES[f"r [{scene} {tag}] thr {info['thr']}"] = line
            # the dial only changes the comparison
            rk = E.analyse("T_tone", "tone", faults["tone"])
            ring = rk["verdict"]["ring_in"]
            mono = (ring["-1"] or not ring["0"]) and (ring["0"] or not ring["1"])
            kinds = []
            for p in C.DIAL_POS:
                E.dial_pos = int(p)
                vv = E.analyse("T_ok", "ok", okx)["verdict"]
                kinds.append(vv["kind"] == ("in" if vv["ring_in"][str(p)] else "out") and vv["margin"] == MARGIN[str(p)]
                             and vv["r"] == v["r"])
            E.dial_pos = int(C.DIAL_DEFAULT)
            check(f"[{scene} {tag}] ring_in holds all three dial positions; the dial changes only kind",
                  mono and all(kinds) and set(ring) == set(POS))


def comparable_sets():
    E = ENG
    # scene S
    info = E.apply(NOISE, [take_a()], [])
    r = E.analyse("A_ref", "A", A_REF)
    far = all(w["near"]["id"] == "A_ref" and abs(w["near"]["t_s"] - w["t_s"]) >= C.ANA_WIN_S - 1e-9 for w in r["windows"])
    check("[S] a reference window never meets a window that shares its audio (nearest is >= 10 s away)", far,
          f"|dt| min {min(abs(w['near']['t_s'] - w['t_s']) for w in r['windows'])} s")
    blocks = {p["id"]: p["r"] for p in info["map"]["points"]}
    wr = {w["idx"]: w["r"] for w in r["windows"]}
    check("[S] the block windows of the reference take carry their unit LOO r",
          all(abs(wr[int(pid.split("@")[1])] - rr) < 1e-9 for pid, rr in blocks.items()), str(blocks))
    r2 = E.analyse("T_copy", "copy", A_REF)
    check("[S] the same audio under another id is recognised (same numbers, never compared with itself)",
          r2["verdict"]["r"] == r["verdict"]["r"] and [w["r"] for w in r2["windows"]] == [w["r"] for w in r["windows"]]
          and all(w["ref"] for w in r2["windows"]) and r2["map"]["pairs"] is None)
    off = SR + 12345                                 # the same recording cut 1.26 s later: no window is identical
    shifted = A_REF[off:off + 30 * SR]
    r3 = E.analyse("T_shift", "shift", shifted)
    apart = [abs(w["near"]["t_s"] - (w["t_s"] + off / SR)) for w in r3["windows"]]
    check("[S] a piece of the reference recording cut at any place never meets its own sound (nearest is >= 10 s away)",
          r3["verdict"]["kind"] == "in" and r3["verdict"]["r"] > 0.6 and not any(w["ref"] for w in r3["windows"])
          and min(apart) >= C.ANA_WIN_S - 0.2, f"r {r3['verdict']['r']}, nearest {min(apart):.2f} s away")
    # scene M
    E.apply(NOISE, takes_n(SIX) + [("R_N1b", "N1 again", N1B, {"motor": "motor_N1"})], [])
    own = {"R_N1": {"R_N1", "R_N1b"}, "R_N1b": {"R_N1", "R_N1b"}, "R_N3": {"R_N3"}}
    ok, rr = True, {}
    for tid, x in (("R_N1", N["N1"]), ("R_N1b", N1B), ("R_N3", N["N3"])):
        r = E.analyse(tid, tid, x)
        ok &= all(w["near"]["id"] not in own[tid] for w in r["windows"]) and r["verdict"]["unit_based"]
        rr[tid] = r["verdict"]["r"]
    check("[M] a reference take never meets its own motor (not even the motor's other take)",
          ok and rr["R_N1"] == rr["R_N1b"] and rr["R_N1"] <= 1.0, str(rr))
    E.apply(NOISE, takes_n(SIX), [])
    r5 = E.analyse("T_n1b", "N1 again", N1B)
    r6 = E.analyse("T_n1b", "N1 again", N1B, meta={"motor": "motor_N1"})
    check("[M] a new take of a reference motor: marked as that motor (meta) it never meets it",
          r5["nearest"]["normal"] == "R_N1" and all(w["near"]["id"] != "R_N1" for w in r6["windows"])
          and r6["verdict"]["r"] > r5["verdict"]["r"],
          f"unmarked r {r5['verdict']['r']} (nearest {r5['nearest']['normal']}), marked r {r6['verdict']['r']}")
    r8 = E.analyse("T_n3copy", "N3 copy", N["N3"])
    r9 = E.analyse("R_N3", "N3", N["N3"])
    check("[M] the same audio under another id gets the motor's LOO value, like the reference take itself",
          r8["verdict"]["r"] == r9["verdict"]["r"] and r8["verdict"]["unit_based"]
          and all(w["near"]["id"] != "R_N3" for w in r8["windows"]))
    pr = r8["map"]["pairs"]
    check("[M] pairs never join a take with the reference copy of itself",
          pr is not None and sorted(pr["near"]) != ["R_N3", "T_n3copy"], str(pr))


def axes_layer():
    for scene, normals, okx, faults in (("S", [take_a()], A_OK, A_F), ("M", takes_n(SIX), N["N7"], M_F)):
        E = ENG
        info = E.apply(NOISE, normals, [])
        r = E.analyse("T_ok", "ok", okx)
        ax = r["axes"]
        check(f"[{scene}] axes: the take's distribution (one value per window) and the reference units are there",
              [a["key"] for a in ax] == list(C.AXES) and all(len(a["dist"]) == 9 and len(a["ref"]) == info["n_unit"]
                                                             and a["value"] is not None for a in ax)
              and all(a["band"] is not None and a["edge"][1] is not None and a["z"] is not None for a in ax)
              and ax[2]["aux"]["mode"] == "delta" and ax[0]["aux"]["f0_hz"] is not None,
              f"values {[a['value'] for a in ax]}")
        check(f"[{scene}] axes: lower dashed edge only on the two-sided axes (loud, sharp)",
              all((a["edge"][0] is not None) == (C.AXIS_SIDE[a["key"]] == "both") for a in ax))
        check(f"[{scene}] axes: the value is the median of the window values",
              all(abs(a["value"] - float(np.median(a["dist"]))) < 6e-3 for a in ax))
        check(f"[{scene}] axes: a held-out normal take crosses no dashed edge", not any(a["out"] for a in ax),
              str([a["key"] for a in ax if a["out"]]))
        for kind, key in INTENDED.items():
            rk = E.analyse(f"T_{kind}", kind, faults[kind])
            a = rk["axes"][list(C.AXES).index(key)]
            check(f"[{scene}] axes: a '{kind}' take is flagged on '{key}'",
                  a["out"] and a["value"] > a["edge"][1], f"value {a['value']} edge {a['edge'][1]} z {a['z']}")
        rk = E.analyse("T_tone", "tone", faults["tone"])
        check(f"[{scene}] axes: the verdict names the most deviating axis; the tone frequency is reported",
              rk["verdict"]["top_axis"] == "tone" and rk["verdict"]["A"] > 3
              and abs(rk["axes"][1]["aux"]["hz"] / (83.3 * 30.0) - 1) < 0.03, f"{rk['axes'][1]['aux']}")
        rk = E.analyse("T_hiss", "hiss", faults["hiss"])
        bh = rk["axes"][3]["aux"]["band_hz"]
        check(f"[{scene}] axes: the hiss take reports the band that rose", bh is not None and 2000 <= bh[0] < bh[1] <= 9000,
              str(rk["axes"][3]["aux"]))
    E = ENG
    E.apply(NOISE, [take_a("A_30", A_OK)], [])
    r3 = E.analyse("T_x", "x", A_F["tone"])
    E.apply(NOISE, [take_a("A_40", A_REF[:40 * SR])], [])
    r4 = E.analyse("T_x", "x", A_F["tone"])
    check("axes: a band needs at least 4 finite unit values (3 blocks: none, 4 blocks: band without dashed edges)",
          all(a["band"] is None and a["z"] is None and len(a["ref"]) == 3 for a in r3["axes"])
          and all(a["band"] is not None and a["edge"] == [None, None] and not a["out"] and len(a["ref"]) == 4
                  for a in r4["axes"]))
    E.apply(NOISE, takes_n(SIX[:4]), [])
    r = E.analyse("T_x", "x", M_F["tone"])
    check("axes: 4 motors (diff) show the band of the four motor medians, no 'out'",
          all(a["band"] is not None and len(a["ref"]) == 4 and not a["out"] for a in r["axes"]))


def proposal_and_samples():
    E = ENG
    info = E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tick", "tone", "hiss", "faint")))
    rs = {s["id"]: s["r"] for s in info["samples"]}
    outs = {p: sum(1 for r in rs.values() if r > MARGIN[p]) for p in POS}
    best = max(outs.values())
    want = max((p for p in POS if outs[p] == best), key=lambda p: MARGIN[p])
    check("proposal: the loosest dial position among those that put the most samples outside",
          info["has_samples"] and info["proposal"] == {"pos": int(want), "reason": "ok"} and best == 3
          and all(s["used"] and s["reason"] is None for s in info["samples"]),
          f"sample r {rs}, outside per position {outs}, proposal {info['proposal']}")
    pts = {p["id"]: p for p in info["map"]["points"]}
    check("samples sit on the map at their r, pointing at their largest raised axis",
          all(pts[s["id"]]["role"] == "sample" and pts[s["id"]]["r"] == s["r"] for s in info["samples"])
          and pts["S_tone"]["dir"] and abs(scoring_wrap(pts["S_tone"]["deg"] - C.MAP_AXIS_DEG["tone"])) <= C.MAP_TILT_MAX_DEG
          and len(pts) == 6 + 4, f"tone sample at {pts['S_tone']['deg']} deg")
    s = [x for x in info["samples"] if x["id"] == "S_tone"][0]
    check("samples carry in/out for the three dial positions", s["ring_in"] == {p: s["r"] <= MARGIN[p] for p in POS})
    r = E.analyse("T_n7", "N7", N["N7"])
    check("the most similar sample is named", r["nearest"]["sample"] in rs and r["nearest"]["normal"] is not None,
          f"{r['nearest']}")
    info = E.apply(NOISE, takes_n(SIX), [])
    check("proposal without samples: no_faults", info["proposal"] == {"pos": None, "reason": "no_faults"}
          and not info["has_samples"])
    info = E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("faint",)))
    check("proposal when no position puts a sample outside: no_split",
          info["proposal"] == {"pos": None, "reason": "no_split"}, f"faint sample r {info['samples'][0]['r']}")
    info = E.apply(NOISE, takes_n(SIX[:3]), takes_f(M_F, ("tick",)))
    check("proposal outside the verdict states: few_normals", info["proposal"] == {"pos": None, "reason": "few_normals"}
          and info["samples"][0]["r"] is None and info["samples"][0]["used"])
    bad = ("S_bad", "F-bad", np.zeros(15 * SR, np.float32), {})
    info = E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tick",)) + [bad])
    row = [x for x in info["samples"] if x["id"] == "S_bad"][0]
    check("a sample that fails its check is listed, not used and not on the map",
          row["used"] is False and row["reason"] == "silent" and row["r"] is None and info["n_sample"] == 1
          and "S_bad" not in {p["id"] for p in info["map"]["points"]})
    info = E.apply(NOISE, [take_a()], takes_f(A_F, ("tick", "faint")))
    check("scene S with samples: scored against the one motor's reference",
          info["state"] == "base" and info["has_samples"] and info["samples"][0]["r"] > M_NORMAL
          and info["samples"][1]["r"] <= M_NORMAL and info["proposal"]["reason"] == "ok",
          f"r {[s['r'] for s in info['samples']]} proposal {info['proposal']}")


def scoring_wrap(d):
    d = (float(d) + 180.0) % 360.0 - 180.0
    return 180.0 if d == -180.0 else d


def map_layer():
    E = ENG
    info = E.apply(NOISE, takes_n(SIX), [])
    pts = info["map"]["points"]
    check("[M] map: one point per reference motor at its LOO r, rings at the three margins",
          info["map"]["mode"] == "polar" and info["map"]["rings"] == MARGIN and len(pts) == 6
          and all(p["kind"] == "motor" and p["role"] == "normal" and p["r"] <= 1.0 and p["id"] == p["take_id"]
                  and p["x"] is None for p in pts) and len({p["deg"] for p in pts}) == 6
          and info["map"]["pairs"] is not None)
    r = E.analyse("T_hiss", "hiss", M_F["hiss"])
    me = r["map"]["self"]
    check("[M] map: the take sits at its r, a take outside the strict ring points at its largest raised axis",
          me["r"] == r["verdict"]["r"] and me["dir"] and len(me["trail"]) == 9 and r["map"]["mode"] == "polar"
          and len(r["map"]["points"]) == 6, f"deg {me['deg']}")
    r = E.analyse("T_n7", "N7", N["N7"])
    pr = r["map"]["pairs"]
    check("[M] map: pairs (most similar / most different) among the applied takes and this take",
          pr is not None and len(pr["near"]) == 2 and len(pr["far"]) == 2 and pr["near"] != pr["far"], str(pr))
    info = E.apply(NOISE, [take_a()], [])
    pts = info["map"]["points"]
    check("[S] map: one point per reference block (take id + start time)",
          len(pts) == 6 and all(p["kind"] == "block" and p["take_id"] == "A_ref" and p["id"] == f"A_ref@{4 * i}"
                                and p["t_s"] == 10.0 * i for i, p in enumerate(pts)), str([p["id"] for p in pts]))
    info = E.apply(NOISE, takes_n(SIX[:3]), takes_f(M_F, ("tick",)))
    r = E.analyse("T_n7", "N7", N["N7"])
    ids = [p["id"] for p in r["map"]["points"]]
    check("[diff] map: MDS of the applied takes and this take, stable ids, pairs",
          r["map"]["mode"] == "mds" and ids == ["R_N1", "R_N2", "R_N3", "S_tick"] and r["map"]["self"]["x"] is not None
          and r["map"]["rings"] is None and r["map"]["pairs"] is not None
          and all(p["x"] is not None and p["r"] is None for p in r["map"]["points"]))
    E.apply(NOISE, takes_n(SIX[:4]) + [("R_N1b", "N1 again", N1B, {"motor": "motor_N1"})], [])
    pr = E.ref.pairs
    check("[diff] map: pairs are never two takes of one motor", pr is not None and sorted(pr["near"]) != ["R_N1", "R_N1b"],
          str(pr))


def difference_view():
    E = ENG
    E.apply(NOISE, takes_n(SIX), [])
    r = E.analyse("T_hiss", "hiss", M_F["hiss"])
    d, box = r["diff"], r["box"]
    edges = np.array(d["f_edges"])
    cen = np.sqrt(edges[:-1] * edges[1:])
    inband = (cen > 3300) & (cen < 6400)
    flags = np.array(d["flag"])
    check("[M] difference view: 30 band rows x the take's windows, value = level minus the nearest reference window",
          d["rows"] == 30 and d["cols"] == 9 and d["idx"] == list(range(9)) and len(d["f_edges"]) == 31
          and np.array(d["val"]).shape == (30, 9) and flags.shape == (30, 9) and set(np.unique(flags)) <= {-1, 0, 1})
    check("[M] difference view: the +6 dB hiss band is flagged in every window and boxed",
          (flags[inband] == 1).all() and box is not None and box["sign"] == 1 and box["win_lo"] == 0
          and box["win_hi"] == 8 and 2000 <= box["f_lo"] <= 3400 and 6000 <= box["f_hi"] <= 9000
          and box["t_lo_s"] == 0.0 and box["t_hi_s"] == 30.0 and 3.0 < box["mean_db"] < 9.0, str(box))
    r = E.analyse("T_n7", "N7", N["N7"])
    check("[M] difference view: a held-out normal take has nothing flagged (box null)",
          r["box"] is None and not np.array(r["diff"]["flag"]).any())
    E.apply(NOISE, [take_a()], [])
    r = E.analyse("T_step", "step", motor(1, 8, 30.0, level_step_db=6.0, step_at_s=15.0))
    flags = np.array(r["diff"]["flag"])
    bad = [w["idx"] for w in r["windows"] if not w["check"]["ok"]]
    check("[S] difference view: a flagged window is never flagged in the view", bad and not flags[:, bad].any())
    r = E.analyse("A_ref", "A", A_REF)
    check("[S] difference view of the reference take itself: 21 columns, nothing flagged",
          r["diff"]["cols"] == 21 and r["box"] is None)
    r = E.analyse("T_tick", "tick", A_F["tick"])
    check("[S] difference view: the tick take is boxed above 2 kHz with a positive sign",
          r["box"] is not None and r["box"]["sign"] == 1 and r["box"]["f_lo"] >= 2000, str(r["box"]))


def variants_ab_inject():
    for scene, normals, okx in (("S", [take_a()], A_OK), ("M", takes_n(SIX), N["N7"])):
        for tag, E in ENGINES:
            E.apply(NOISE, normals, [])
            r = E.analyse("T_ok", "ok", okx)
            v, dt = timed(E.variants, "T_ok", okx)
            if scene == "M":
                TIMES[f"variants() of a 30 s take [{tag}]"] = dt
            rs = [v["r0"]] + [l["r"] for l in v["ladder"]]
            check(f"[{scene} {tag}] sensitivity ladder: +3 / +6 / +10 dB, r never decreases, the top rung is outside",
                  [l["db"] for l in v["ladder"]] == [float(g) for g in C.INJECT_DB] and v["windows"] == "blocks"
                  and all(b >= a for a, b in zip(rs, rs[1:])) and v["ladder"][-1]["kind"] == "out"
                  and abs(v["r0"] - r["verdict"]["r"]) < 0.5, f"r0 {rs[0]} ladder {rs[1:]} ({dt:.1f} s)")
            top = v["ladder"][-1]
            check(f"[{scene} {tag}] sensitivity ladder: each rung carries axes, the boxed band and a display bundle",
                  len(top["axes"]) == 5 and top["box"] is not None and top["box"]["sign"] == 1
                  and 2000 <= top["box"]["f_lo"] <= 3400 and top["disp"]["cols"] > 0 and set(top["ring_in"]) == set(POS)
                  and top["diff"]["idx"] == [0, 4, 8], str(top["box"]))
    E = ENG
    E.apply(NOISE, takes_n(SIX[:3]), [])
    check("sensitivity ladder is empty outside the verdict states", E.variants("T_ok", N["N7"])["ladder"] == [])
    y = E.inject(A_OK, 6.0)
    g_in = band_db(y, 3300, 6700) - band_db(A_OK, 3300, 6700)
    g_out = [band_db(y, 200, 2500) - band_db(A_OK, 200, 2500), band_db(y, 8000, 12000) - band_db(A_OK, 8000, 12000)]
    check("inject(): +6 dB inside 3-7 kHz over the whole take, nothing outside",
          y.dtype == np.float32 and len(y) == len(A_OK) and abs(g_in - 6.0) < 0.3 and max(abs(g) for g in g_out) < 0.1,
          f"in-band {g_in:+.2f} dB, outside {g_out[0]:+.3f} / {g_out[1]:+.3f} dB")
    y2 = E.inject(A_OK, 6.0, band=(500.0, 1000.0))
    check("inject(): another band can be given", abs(band_db(y2, 560, 940) - band_db(A_OK, 560, 940) - 6.0) < 0.3
          and abs(band_db(y2, 3300, 6700) - band_db(A_OK, 3300, 6700)) < 0.1)
    part = int(round(C.AB_PART_S * SR))
    ab = E.ab_audio(A_OK, A_F["hiss"])
    mid = (len(A_OK) - part) // 2
    fade = int(round(C.AB_FADE_S * SR))
    check("ab_audio(): A · B · A · B from the middle of each take",
          ab.dtype == np.float32 and len(ab) == 2 * int(C.AB_REPEAT) * part
          and np.array_equal(ab[fade:part - fade], A_OK[mid + fade:mid + part - fade])
          and np.array_equal(ab[part + fade:2 * part - fade], A_F["hiss"][mid + fade:mid + part - fade])
          and np.array_equal(ab[:2 * part], ab[2 * part:]) and abs(float(ab[0])) < 1e-4,
          f"{len(ab) / SR:.1f} s")
    abb = E.ab_audio(A_OK, A_F["hiss"], band=(3000.0, 7000.0))
    lo_a, lo_b = band_db(ab[:part], 100, 1500), band_db(abb[:part], 100, 1500)
    check("ab_audio(): a band keeps only that band", len(abb) == len(ab) and lo_b < lo_a - 30
          and abs(band_db(abb[:part], 3500, 6500) - band_db(ab[:part], 3500, 6500)) < 1.0,
          f"low band {lo_a:.1f} -> {lo_b:.1f} dB")
    short = E.ab_audio(A_OK[:SR], A_OK)
    check("ab_audio(): a take shorter than one part is padded", len(short) == len(ab))


def live_display_misc():
    E = ENG
    E.apply(NOISE, takes_n(SIX), [])
    ts = []
    for i in range(12):
        x1 = N["N7"][i * SR:(i + 1) * SR]
        t0 = time.perf_counter()
        lv = E.live(x1)
        ts.append((time.perf_counter() - t0) * 1e3)
    TIMES["live() p95 (ms)"] = float(np.percentile(ts[1:], 95))
    check("live(): five values with z against the reference, fast enough for the one-second stream",
          len(lv["values"]) == 5 and all(lv["valid"]) and all(z is not None and abs(z) < 6 for z in lv["z"])
          and float(np.median(ts[1:])) <= 100.0,
          f"median {np.median(ts[1:]):.1f} ms, p95 {TIMES['live() p95 (ms)']:.1f} ms, z {lv['z']}")
    lw = E.live(motor(21, 0, 1.5, kind="wobble")[:SR])
    lq = E.live(np.zeros(SR, np.float32))
    check("live(): silence gives no values; a loud second reads loud",
          lq["values"] == [None] * 5 and E.live(N["N7"][:SR] * 4)["z"][2] > 6 and lw["valid"][0])
    hops = {}
    for dur in (10, 15, 30, 60, 120):
        d = E.display(np.resize(N["N7"], dur * SR))
        hops[dur] = d["hop_s"]
        ok = d["cols"] <= 1500 and len(d["env"]) == d["cols"] and d["rows"] == C.DISP_ROWS and d["dur_s"] == float(dur)
        if not ok:
            hops[dur] = None
    check("display(): hop = 0.01 x ceil(dur / 15) s, never more than about 1500 columns",
          hops == {10: 0.01, 15: 0.01, 30: 0.02, 60: 0.04, 120: 0.08}, str(hops))
    ni = E.noise_info(NOISE)
    check("noise_info(): level, 30-band profile, tonal peaks", ni["ok"] and len(ni["profile"]) == 30
          and -70 < ni["level_db"] < -55 and any(abs(p["hz"] - 1200) < 20 for p in ni["peaks"]), str(ni["peaks"]))
    inf = E.info()
    check("info(): what the hello message needs", inf["embedding"] == E.embedding and inf["window_s"] == 10.0
          and inf["hop_s"] == 2.5 and inf["margins"] == MARGIN and inf["base_min_blocks"] == 6
          and inf["n_for_verdict"] == 5 and jsonable(inf), str({k: inf[k] for k in ("version", "combine", "parts")}))
    try:
        Engine(cfg_mem(RANK_MARGIN={-1: 1.0, 0: 1.25, 1: 1.5}, EMB_ENABLE=False), bench=False)
        bad = False
    except RuntimeError:
        bad = True
    check("a config whose margins grow the wrong way stops the engine at start", bad)
    Eb = Engine(cfg(COMBINE="band", CACHE_DIR=CACHE / "main"), bench=False)
    Eb.apply(NOISE, takes_n(SIX), [])
    ENB.apply(NOISE, takes_n(SIX), [])
    check("COMBINE = 'band' runs without loading the embedding and equals the embedding-off engine",
          Eb.embedding is False and Eb.analyse("T_n7", "N7", N["N7"])["verdict"] == ENB.analyse("T_n7", "N7", N["N7"])["verdict"])
    lo = ("R_lo", "low rate", N["N7"], {"sr_orig": 16000})
    E.apply(NOISE, takes_n(SIX), [])
    r = E.analyse("T_lo", "low rate", N["N8"], meta={"sr_orig": 16000})
    top = np.array(r["diff"]["f_edges"][:-1]) * np.array(r["diff"]["f_edges"][1:])
    dead = np.sqrt(top) > 0.45 * 16000
    check("a take from a 16 kHz file: bands above 0.45 x its rate are left out (never flagged, own threshold)",
          dead.sum() >= 3 and not np.array(r["diff"]["flag"])[dead].any() and r["verdict"]["kind"] in ("in", "out")
          and r["verdict"]["thr"] != round(E.ref.nest.thr, 4),
          f"{int(dead.sum())} bands out, thr {r['verdict']['thr']} (all bands {E.ref.nest.thr:.4f})")
    info = E.apply(NOISE, takes_n(SIX[:5]) + [lo], [])
    check("... and a reference with such a take uses only the bands valid in all of its takes (and not the impact crest)",
          info["state"] == "range" and int(E.ref.mask.sum()) == 60 - 2 * int(dead.sum()) and not E.ref.mask[-1])


def reference_traps():
    """Same sound recognised where it matters, and never where it means nothing."""
    E = ENG
    # a piece of a reference recording is a new take; only the whole recording gets the motor's own value
    E.apply(NOISE, takes_n(SIX), [])
    whole, piece = E.analyse("T_whole", "x", N["N2"]), E.analyse("T_piece", "x", N["N2"][:15 * SR])
    med = float(np.median([w["r"] for w in piece["windows"]]))
    check("[M] 15 s cut from a reference recording: scored on its own windows, not given the motor's value",
          whole["verdict"]["unit_based"] and not piece["verdict"]["unit_based"] and all(w["ref"] for w in piece["windows"])
          and abs(piece["verdict"]["r"] - med) < 0.15 and all(w["near"]["id"] != "R_N2" for w in piece["windows"]),
          f"whole r {whole['verdict']['r']}, piece r {piece['verdict']['r']} (windows {[w['r'] for w in piece['windows']]})")
    # the same 10 s twice in one take (0 s and 20 s)
    twice = motor(1, 0, 80.0)
    twice[20 * SR:30 * SR] = twice[:10 * SR]
    info = E.apply(NOISE, [take_a("A_twice", twice)], [])
    r = E.analyse("A_twice", "x", twice)
    nr = {w["idx"]: w["near"]["t_s"] for w in r["windows"] if w["near"]}
    check("[S] a stretch that occurs twice in one take counts once and is never compared with its other place",
          info["state"] == "base" and info["n_block"] == 7 and r["windows"][0]["ref"] and r["windows"][8]["ref"]
          and all(min(abs(nr[k] - 0.0), abs(nr[k] - 20.0)) >= C.ANA_WIN_S - 1e-9 for k in (0, 8)),
          f"blocks {info['n_block']}, nearest of 0 s: {nr[0]} s, of 20 s: {nr[8]} s")
    loop10 = np.tile(A_REF[:10 * SR], 6)
    info = E.apply(NOISE, [take_a("A_loop", loop10)], [])
    check("[S] ten seconds looped six times are one block, not a 60 s reference", info["state"] == "diff"
          and info["n_block"] == 1 and info["n_win"] == 1, f"{info['state']}, blocks {info['n_block']}, windows {info['n_win']}")
    # a loop that does not repeat on the 2.5 s grid: no two windows are the same samples, yet they are the same sound
    one = A_REF[:7 * SR + 17]
    loop7, again = np.tile(one, 9)[:60 * SR], np.tile(one, 5)[3 * SR // 2:][:30 * SR]
    info = E.apply(NOISE, [take_a("A_loop", loop7)], [])
    check("[S] ... and so is a 7 s loop that never repeats on the window grid", info["state"] == "diff"
          and info["n_block"] == 1, f"{info['state']}, blocks {info['n_block']}, windows {info['n_win']}")
    # the same loop with a trace of new noise (about -100 dBFS): every sample differs, the sound is perfectly even
    for tag, EE in ENGINES:
        info = EE.apply(NOISE, [take_a("A_even", EVEN)], [])
        a = EE.analyse("T_same", "x", again)
        b = EE.analyse("T_db", "x", (again * 10 ** (0.2 / 20)).astype(np.float32))
        c = EE.analyse("T_hiss", "x", A_F["hiss"])
        check(f"[S {tag}] a perfectly even reference (7 s loop) is judged with the floors: same sound and +0.2 dB inside, "
              "a fault outside, no division by zero",
              info["state"] == "base" and info["floored"] is True and C.THR_FLOOR <= info["thr"] < 2
              and a["verdict"]["kind"] == "in" and b["verdict"]["kind"] == "in" and c["verdict"]["kind"] == "out"
              and (info["U"]["emb"] == C.EMB_U_FLOOR if EE.embedding else True),
              f"thr {info['thr']} U {info['U']} r same {a['verdict']['r']} +0.2 dB {b['verdict']['r']} hiss {c['verdict']['r']}")
    # the same silence in every motor does not make them one motor
    z = np.zeros(10 * SR, np.float32)
    info = E.apply(NOISE, [(t, l, np.concatenate([x, z]), m) for t, l, x, m in takes_n(SIX[:5])], [])
    check("[M] five motors whose files all end in the same 10 s of silence stay five motors",
          info["state"] == "range" and info["n_motor"] == 5 and all(n["used"] and n["n_valid"] < n["n_win"] for n in info["normals"]),
          f"{info['state']}, motors {info['n_motor']}, valid {[n['n_valid'] for n in info['normals']]} of {info['normals'][0]['n_win']}")
    # one reference motor far from the others is pointed out; nothing else changes
    info = E.apply(NOISE, takes_n(SIX[:5]) + [("R_odd", "odd", M_F["tick"], {"motor": "odd"})], [])
    o = info["outlier"]
    check("a reference motor that stands far from the others is named with its ratio",
          o is not None and o["label"] == "odd" and o["take_id"] == "R_odd" and o["ratio"] > C.REF_OUTLIER_RATIO
          and info["state"] == "range" and E.analyse("T_n7", "x", N["N7"])["verdict"]["far_ref"] == "odd", str(o))
    burst = A_REF.copy()
    k = 34 * SR
    burst[k:k + SR] += (0.2 * np.random.default_rng(5).standard_normal(SR)).astype(np.float32)
    info = E.apply(NOISE, [take_a("A_burst", burst)], [])
    check("[S] ... and so is a block of the one-motor reference (with its start time)",
          info["outlier"] is None or (info["outlier"]["t_s"] == 30.0 and info["outlier"]["take_id"] == "A_burst"),
          str(info["outlier"]))
    check("[M] an ordinary reference has no such note", E.apply(NOISE, takes_n(SIX), [])["outlier"] is None)


def more_window_checks():
    E = ENG
    E.apply(NOISE, [take_a()], [])
    lost = A_OK[:15 * SR].copy()
    lost[SR // 2:int(14.5 * SR)] = np.nan
    square = (np.sign(np.sin(2 * np.pi * 120 * np.arange(15 * SR) / SR))).astype(np.float32)
    square[square == 0] = 1.0
    gap = A_OK[:12 * SR].copy()
    gap[5 * SR:int(5.6 * SR)] = 0.0
    for name, x, flag in (("lost samples (NaN)", lost, "silent"), ("a full-scale square wave", square, "clip"),
                          ("0.6 s of digital silence inside", gap[:W], "silent")):
        c = E.check(x)
        check(f"window check: {name} -> '{flag}'", not c["ok"] and c["counts"].get(flag, 0) == c["n_win"], str(c))
    t = np.arange(10 * SR) / SR
    f = np.where(t < 5, 25.0, 50.0)
    ph = 2 * np.pi * np.cumsum(f) / SR
    y = sum(np.sin(h * ph) / h for h in range(1, 13))
    lv = [E._window((y * g).astype(np.float32) * 0.03, False).lvl_med for g in (1.0,)][0]
    a, b = y[:5 * SR], y[5 * SR:]
    from_db = lambda v: 10 * math.log10(float(np.mean(np.square(signal.sosfilt(importlib.import_module("app.engine.dsp").a_weight_sos(SR), v)))))
    b = b * 10 ** ((from_db(a) - from_db(b)) / 20)
    jump = (np.concatenate([a, b]) * 0.03 + room_noise(10 * SR, 3)).astype(np.float32)
    w = E.window("T_jump", jump, 0)
    check("window check: a speed that doubles at constant level is 'unsteady'",
          "unsteady" in w["check"]["flags"] and abs(w["steady"]["level_db"]) < C.STEADY_LEVEL_DB
          and abs(w["steady"]["f0_rel"] - 1.0) < 0.01,
          f"f0 change {w['steady']['f0_rel']}, level change {w['steady']['level_db']} dB, level {lv:.1f}")
    # the change of speed is read from how far the spectrum lines moved, not from two guesses of the rotation speed
    two = lambda p: np.concatenate([motor(3, 1, 5.0), motor(3, 1, 5.0, f_base=30.0 * p)])
    got = {p: windows.compute_window(two(p), E.T, C).speed_rel for p in (1.0, 1.02, 0.95, 1.5, 0.5, 2.0)}
    hiss = (0.02 * np.random.default_rng(8).standard_normal(W)).astype(np.float32)
    flat = windows.compute_window(hiss, E.T, C).speed_rel
    check("a change of speed in the middle of a window is measured to 1 % (halved, -5 %, +2 %, x1.5, doubled); "
          "a steady motor, a wobbling one and plain noise are not called a change",
          all(abs((1 + v) / p - 1) < 0.01 for p, v in got.items()) and not (math.isfinite(flat) and abs(flat) > C.STEADY_F0_REL)
          and abs(windows.compute_window(A_F["wobble"][:W], E.T, C).speed_rel) <= C.STEADY_F0_REL,
          f"{ {p: round(v, 3) for p, v in got.items()} }, noise {flat:.3f}")
    # most windows flagged -> the take is held although some windows are fine
    x = np.concatenate([A_OK[:13 * SR], np.zeros(17 * SR, np.float32)])
    r = E.analyse("T_mostly", "x", x)
    for k in range(r["rec"]["n_win"]):
        wi = E.window("T_mostly2", x[k * H:k * H + W], k)
    check("a take with more than half of its windows flagged is held with that flag, live as well",
          r["rec"]["n_valid"] == 2 and r["verdict"]["kind"] == "hold" and r["verdict"]["hold"] == "silent"
          and r["verdict"]["r"] is None and wi["take"]["kind"] == "hold" and wi["take"]["hold"] == "silent",
          f"valid {r['rec']['n_valid']} of {r['rec']['n_win']}, flags {r['rec']['check']['flags']}")


def cache_is_verified():
    d = CACHE / "verify"
    E1 = Engine(cfg(CACHE_DIR=d), bench=False)
    E1.apply(NOISE, [take_a()], [])
    r = E1.analyse("T_loud", "x", A_F["loud"])
    # 1) a file of another window under this window's name
    sha = windows.sha_of(A_F["loud"][:W])
    mine, other = E1.store._path(sha), E1.store._path(windows.sha_of(A_REF[:W]))
    shutil.copyfile(other, mine)
    # 2) an embedding of another size in a second window
    p2 = E1.store._path(windows.sha_of(A_F["loud"][H:H + W]))
    with np.load(p2, allow_pickle=False) as z:
        d2 = {k: z[k] for k in z.files}
    if d2["emb"].size:
        d2["emb"] = d2["emb"][:-1]
    np.savez(p2, **d2)
    E2 = Engine(cfg(CACHE_DIR=d), bench=False)
    E2.apply(NOISE, [take_a()], [])
    r2 = E2.analyse("T_loud", "x", A_F["loud"])
    check("a wrong cache file (another window's numbers, an embedding of another size) is recomputed, not believed",
          r2["verdict"] == r["verdict"] and [w["r"] for w in r2["windows"]] == [w["r"] for w in r["windows"]],
          f"r {r['verdict']['r']} / {r2['verdict']['r']}, disk hits {E2.store.hits['disk']} misses {E2.store.hits['miss']}")
    # 3) two sounds less than one 16-bit step apart are two sounds
    a = np.full(W, 0.0, np.float32)
    a += A_OK[:W]
    b = a.copy()
    for k in range(6):
        a[1000 * (k + 1):1000 * (k + 1) + 4] = np.float32(0.998999)
        b[1000 * (k + 1):1000 * (k + 1) + 4] = np.float32(0.999001)
    fa, fb = E2.window("T_a", a, 0)["check"]["flags"], E2.window("T_b", b, 0)["check"]["flags"]
    check("samples just below and just above the clip level are told apart (the cache key is the float samples)",
          windows.sha_of(a) != windows.sha_of(b) and "clip" not in fa and "clip" in fb, f"{fa} / {fb}")
    # 4) a vector that does not fit and cannot be computed again costs one window, not the recording
    if E2.embedding:
        paths = [E2.store._path(windows.sha_of(N["N1"][k * H:k * H + W])) for k in range(9)]
        Engine(cfg(CACHE_DIR=d), bench=False).apply(NOISE, takes_n(SIX[:5]), [])
        for p, change in ((paths[2], "size"), (paths[5], "model")):
            with np.load(p, allow_pickle=False) as z:
                dd = {k: z[k] for k in z.files}
            if change == "size":
                dd["emb"] = dd["emb"][:-1]
            else:
                dd["emb_sig"] = np.array("another model")
                dd["emb"] = dd["emb"][::-1]
            np.savez(p, **dd)
        E3 = Engine(cfg(CACHE_DIR=d), bench=False)
        real, E3.emb.embed = E3.emb.embed, lambda x: None                            # the model fails now
        info = E3.apply(NOISE, takes_n(SIX[:5]), [])
        row = info["normals"][0]
        check("cached embeddings of another size or another model are never used: those windows are out, the motor stays",
              info["state"] == "range" and row["used"] and row["n_valid"] == 7 and row["n_win"] == 9
              and row["check"]["counts"] == {"error": 2}, f"{info['state']}, valid {row['n_valid']} of {row['n_win']}")
        E3.emb.embed = real
        again = E3.apply(NOISE, takes_n(SIX[:5]), [])
        check("... and they are computed again as soon as the model answers", again["normals"][0]["n_valid"] == 9)
    # 5) every config value the cached numbers depend on is part of the cache name
    class Spy:
        def __init__(self):
            self.seen = set()

        def __getattr__(self, k):
            self.seen.add(k)
            return getattr(C, k)

    spy = Spy()
    tables = importlib.import_module("app.engine.features").Tables(spy)
    windows.compute_window(A_OK[:W], tables, spy)
    loose = sorted(spy.seen - set(windows.FEATURE_KEYS) - {"ENG_NOISE_FLOOR_DBFS"})
    sigs = {windows.feature_sig(cfg(**{k: v})) for k, v in (("CHECK_SILENT", 1e-4), ("STEADY_LINE_MIN", 0.4), ("ENGINE_VERSION", "x"))}
    check("every config value read while a window is computed is part of its cache name",
          not loose and len(sigs | {windows.feature_sig(C)}) == 4, f"not covered: {loose}")


def same_sound_anywhere():
    """Content ids: the same sound is recognised wherever a file was cut, different recordings never are."""
    rng = np.random.default_rng(11)
    ids = lambda x: windows.audio_ids(x, windows.sha_of(x))[0]
    i16 = (np.round(A_REF * 32767) / 32768).astype(np.float32)                       # the recording as a 16-bit file
    worst = {}
    for tag, x in (("float", A_REF), ("16 bit", i16)):
        low = []
        for _ in range(40):
            a, shift = int(rng.integers(0, 30 * SR)), int(rng.integers(1, int(7.5 * SR)))
            n = int(windows.shared_pieces([ids(x[a:a + W])], [ids(x[a + shift:a + shift + W])])[0, 0])
            low.append(n / ((W - shift) / SR))                                       # pieces per shared second
        worst[tag] = min(low)
    check("two windows cut from one recording at any offset (2.5 s or more in common) share pieces of sound",
          min(worst.values()) > 2.0, f"fewest pieces per shared second {worst}")
    many = [ids(x[k * H:k * H + W]) for x in list(N.values()) + [N1B, A_OK] + list(M_F.values()) for k in (0, 4, 8)]
    own = np.arange(len(many)) // 3
    sh = windows.shared_pieces(many, many)
    faults_of_one = (own[:, None] >= 10) & (own[None, :] >= 10)                      # one take with different faults added
    check("different recordings share none, not even two takes of one motor",
          not sh[(own[:, None] != own[None, :]) & ~faults_of_one].any(), f"{len(many)} windows of {own[-1] + 1} recordings")
    quiet = [ids(z) for z in (np.zeros(W, np.float32), np.full(W, 1.0, np.float32))]
    check("silence and a full-scale stretch prove nothing (no piece besides the window itself)",
          [len(v) for v in quiet] == [1, 1] and not windows.shared_pieces(quiet[:1], quiet[1:]).any())
    _, dt = timed(ids, A_REF[:W])
    TIMES["content ids of one window (ms)"] = dt * 1e3
    ov = windows.overlap_matrix(np.arange(9) * 2.5, [ids(A_REF[k * H:k * H + W]) for k in range(9)], C.ANA_WIN_S)
    check("windows of one take share sound exactly when they start less than 10 s apart",
          all(ov[i, j] == (abs(i - j) < EVERY) for i in range(9) for j in range(9))
          and windows.pick_apart(ov, range(9)) == [0, 4, 8])


def review_round2():
    """The twelve findings of the second code review, each as the case that failed."""
    E = ENG
    a_part = lambda a, b: A_REF[int(a * SR):int(b * SR)]
    a_takes = lambda spans: [(f"a{k}", "A", a_part(*s), {"motor": "A"}) for k, s in enumerate(spans)]
    # 1) the reference recording itself, a part of it, two of them joined: the sound tells whose motor it is
    E.apply(NOISE, [take_a()], [])
    whole = E.analyse("T_all", "x", A_REF)
    live = [E.window("T_self", A_REF[k * H:k * H + W], k) for k in range(21)]
    fin = E.finish("T_self", "x", A_REF)
    check("[S] the reference recording played again, live: every window has its own LOO value from the first one on",
          [w["scores"]["r"] for w in live] == [w["r"] for w in fin["windows"]] == [w["r"] for w in whole["windows"]]
          and live[-1]["take"]["n_win"] == 21 and whole["verdict"]["unit_based"] and whole["verdict"]["kind"] == "in")
    E.apply(NOISE, takes_n(SIX), [])
    two = E.analyse("T_two", "x", np.concatenate([N["N1"], N["N2"]]))
    check("[M] two joined reference recordings meet only the other motors",
          two["verdict"]["kind"] in ("in", "out") and {w["near"]["id"] for w in two["windows"]} <= {f"R_N{k}" for k in (3, 4, 5, 6)})
    # 2) blocks share no sound, whatever the offset and whatever the order
    out = {}
    for name, spans in (("22.5 s later", [(0, 30), (22.5, 52.5)]), ("21 s later", [(0, 30), (21, 51)]),
                        ("3 s in common", [(0, 33), (30, 60)]), ("a piece of the other", [(0, 60), (7.5, 22.5)])):
        got = []
        for s in (spans, spans[::-1]):
            i = E.apply(NOISE, a_takes(s), [])
            got.append((i["state"], i["n_block"], i["n_win"], i["thr"]))
        out[name] = got
    i = E.apply(NOISE, a_takes([(7.5, 22.5), (0, 60)]), [])
    check("[S] blocks are 10 s pieces that share no sound, counted the same in any order of the recordings",
          all(g[0] == g[1] for g in out.values()) and out["22.5 s later"][0][:2] == ("diff", 5)
          and out["21 s later"][0][:2] == ("diff", 5) and out["3 s in common"][0][:2] == ("base", 6)
          and out["a piece of the other"][0][:2] == ("base", 6)
          and [(n["used"], n["reason"], n["dup_of"]) for n in i["normals"]] == [(False, "dup", "a1"), (True, None, None)], str(out))
    # 3) damaged sound is not judged
    E.apply(NOISE, [take_a()], [])
    holes = A_OK[:20 * SR].copy()
    holes[np.arange(len(holes)) % 10 != 0] = np.nan
    rng, t = np.random.default_rng(5), np.arange(int(12.5 * SR)) / SR
    def turning(f, noise):
        ph = 2 * np.pi * np.cumsum(np.broadcast_to(f, t.shape)) / SR
        return (sum(0.05 / h * np.sin(h * ph) for h in range(1, 6)) + noise * rng.standard_normal(len(t))).astype(np.float32)
    levels = (0.02, 0.05, 0.1)
    jump = [E.check(turning(np.where(t < 6.25, a, b), v))["flags"] for v in levels for a, b in ((150.0, 300.0), (300.0, 150.0))]
    even = [E.check(turning(f, v))["flags"] for v in levels for f in (150.0, 300.0)]
    hole = E.analyse("T_holes", "x", holes)["verdict"]
    check("nine samples of ten missing: the take is held as silent", hole["kind"] == "hold" and hole["hold"] == "silent")
    check("a speed that doubles or halves inside a window is unsteady even under noise; the steady speeds are not",
          all("unsteady" in f for f in jump) and not any(even), f"jump {jump} steady {even}")
    full = np.sign(rng.standard_normal(10 * SR)).astype(np.float32)
    i = E.apply(full, takes_n(SIX[:5]), [])
    check("a room-noise take at full scale is not used, and the normals stay usable",
          i["noise"]["used"] is False and "clip" in i["noise"]["flags"] and i["state"] == "range" and all(n["used"] for n in i["normals"]))
    # 4) the sensitivity ladder needs two windows that share no sound
    E.apply(NOISE, [take_a()], [])
    short, enough, held = (E.variants("T_v", x) for x in (A_OK[:15 * SR], A_OK[:20 * SR], np.zeros(20 * SR, np.float32)))
    E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tick",)))
    has_samples = E.variants("T_v", N["N7"])
    E.apply(NOISE, takes_n(SIX[:3]), [])
    check("the ladder says why it is empty: short (15 s) · hold · samples · state; 20 s is enough",
          [v["reason"] for v in (short, enough, held, has_samples, E.variants("T_v", N["N7"]))]
          == ["short", None, "hold", "samples", "state"] and len(enough["ladder"]) == 3 and not short["ladder"])
    # 5) a file mixed from two reference recordings changes nothing, wherever it stands in the list
    plain = E.apply(NOISE, takes_n(SIX[:5]), [])
    mix = ("R_mix", "mix", np.concatenate([N["N1"][:15 * SR], np.zeros(5 * SR, np.float32), N["N2"][:15 * SR]]), {})
    got = [E.apply(NOISE, L, []) for L in (takes_n(SIX[:5]) + [mix], [mix] + takes_n(SIX[:5]))]
    check("[M] a file joined from two reference recordings is a copy: five motors stay five, same threshold",
          all(i["state"] == "range" and i["n_motor"] == 5 and i["thr"] == plain["thr"]
              and [(n["used"], n["reason"]) for n in i["normals"] if n["id"] == "R_mix"] == [(False, "dup")] for i in got),
          f"thr {plain['thr']} / {[i['thr'] for i in got]}")
    # 6) listening: only the judged part is played, odd numbers never raise
    long = np.concatenate([np.tile(A_OK, 4), A_F["hiss"] * 2]).astype(np.float32)
    clip = E.ab_audio(long, A_REF)
    odd = [E.ab_audio(A_OK, A_OK, **kw) for kw in ({"band": (23900, 23999)}, {"start_a": 1e308}, {"band": (1e9, 2e9)},
                                                   {"start_b": -1e308}, {"band": (30, 20)}, {"band": (100, 100.5)})]
    check("A/B plays the part that is judged (first 120 s) and takes any band and start",
          np.array_equal(clip, E.ab_audio(long[:int(C.ANA_MAX_S) * SR], A_REF))
          and all(np.isfinite(o).all() and len(o) == len(clip) for o in odd))
    # 8) provisional = no two windows without shared sound yet (also for a take on hold), never without a verdict state
    E.apply(NOISE, [take_a()], [])
    ten = A_OK[:10 * SR]
    twice = E.analyse("T_twice", "x", np.concatenate([ten, ten]))["verdict"]
    gone = E.analyse("T_gone", "x", np.concatenate([ten, np.zeros(H, np.float32)]))["verdict"]
    ok30 = E.analyse("T_ok30", "x", A_OK)["verdict"]
    none = []
    for nn, ff in (([], []), (takes_n(SIX[:2]), []), ([], takes_f(M_F, ("tick",)))):
        E.apply(NOISE, nn, ff)
        none.append((E.window("T_p", ten, 0)["provisional"], E.analyse("T_p", "x", ten)["verdict"]["provisional"]))
    check("the same ten seconds twice stay provisional; a take held for lack of windows does too; 30 s are final; "
          "without a verdict state nothing is provisional",
          twice["kind"] == "in" and twice["provisional"] is True and (gone["hold"], gone["provisional"]) == ("few", True)
          and ok30["provisional"] is False and none == [(False, False)] * 3, f"{twice['provisional']} {gone['hold']} {none}")
    # 11) one scale per map, and no pair of a sound with itself
    S = M_F["tick"]
    i = E.apply(NOISE, takes_n(SIX[:5]), [("S1", "s1", S, {"sr_orig": SR})])
    r = E.analyse("T_low", "x", S, meta={"sr_orig": 24000})
    on_map = [p["r"] for p in r["map"]["points"] if p["id"] == "S1"]
    own = [p["r"] for p in i["map"]["points"] if p["id"] == "S1"]
    i2 = E.apply(NOISE, [], [("S1", "s1", S, {}), ("S2", "s2", S, {}), ("S3", "s3", S[5 * SR + 77:], {})])
    check("a sample on the map of a 24 kHz take is scored under the bands of that take",
          on_map == [r["verdict"]["r"]] and own != on_map, f"on the map {on_map}, take {r['verdict']['r']}, alone {own}")
    check("copies of one sample (whole or cut elsewhere) are never the most similar pair", i2["map"]["pairs"] is None)


def review_round3():
    """The findings of the third code review, each as the case that failed (the last one is in test_examples.py)."""
    E = ENG
    # 1) a change of speed under the steady hum of other equipment
    t = np.arange(W) / SR
    hum = sum(0.05 / k * np.sin(2 * np.pi * 120 * k * t) for k in (1, 2)) + 0.002 * np.random.default_rng(1).standard_normal(W)

    def turning(f1, f2, n):
        ph = 2 * np.pi * np.cumsum(np.where(t < 5, f1, f2)) / SR
        return sum(0.04 / k ** 0.7 * np.sin(k * ph) for k in range(1, n + 1))

    speed = lambda f1, f2, n: windows.compute_window((hum + turning(f1, f2, n)).astype(np.float32), E.T, C).speed_rel
    moved = {(a, b, n): speed(a, b, n) for a, b in ((145.0, 290.0), (290.0, 145.0), (100.0, 150.0)) for n in (12, 20)}
    still = {(f, n): speed(f, f, n) for f in (100.0, 145.0, 290.0) for n in (12, 20)}
    check("a change of speed is measured under a steady 120 Hz hum too; a steady motor under that hum is no change",
          all(abs((1 + v) / (b / a) - 1) < 0.01 for (a, b, _), v in moved.items())
          and all(abs(v) <= C.STEADY_F0_REL for v in still.values()),
          f"changed {[round(v, 3) for v in moved.values()]}, steady {[round(v, 3) for v in still.values()]}")
    # 2) a window of the reference keeps its own LOO scale in the ladder: r0 is made of the same window values
    for tag, normals, tid, x in (("S", [take_a()], "A_ref", A_REF), ("M", takes_n(SIX), "R_N2", N["N2"])):
        E.apply(NOISE, normals, [])
        r, v = E.analyse(tid, "x", x), E.variants(tid, x)
        rows = [w for w in r["windows"] if w["idx"] % EVERY == 0]
        g = [float(np.median([w[k] for w in rows])) for k in (("emb", "band") if E.embedding else ("band",))]
        want = math.sqrt(np.mean(np.square(g))) / r["verdict"]["thr"]
        check(f"[{tag}] the ladder of a reference take starts from that take's own window values",
              v["reason"] is None and abs(v["r0"] - want) < 2e-3, f"r0 {v['r0']}, from the windows {want:.4f}, verdict {r['verdict']['r']}")
    # 3) which recordings are one motor: a short common start says nothing, about two seconds in common do
    five = takes_n(SIX[:5])
    start = lambda sec: room_noise(int(sec * SR), 5).astype(np.float32) * 20
    front = lambda b, x: np.concatenate([b, x[len(b):]])
    i = E.apply(NOISE, [(a, b, front(start(1.0), x), m) for a, b, x, m in five], [])
    r = E.analyse("T_same_start", "x", front(start(1.0), N["N7"]))
    first = r["windows"][0]
    check("[M] five files that begin with the same second of sound stay five motors, and a test take that begins so is judged",
          i["state"] == "range" and i["n_motor"] == 5 and r["verdict"]["kind"] in ("in", "out") and first["near"]["t_s"] > 0,
          f"{i['state']}, motors {i['n_motor']}, r {r['verdict']['r']}, first window meets {first['near']}")
    i = E.apply(NOISE, [("c1", "c1", A_REF[:33 * SR], {"motor": "x"}), ("c2", "c2", A_REF[30 * SR:], {"motor": "y"})], [])
    check("two files cut from one recording with 3 s in common are one motor, whatever their labels say", i["n_motor"] == 1, str(i["n_motor"]))
    whole = [("W", "W", A_REF, {"motor": "w"})]
    parts = [(f"P{k}", f"P{k}", A_REF[k * 20 * SR:(k + 1) * 20 * SR], {"motor": f"p{k}"}) for k in range(3)]
    joined = [("J", "J", np.concatenate([N["N1"], N["N2"]]), {"motor": "j"})]
    key = lambda i: (i["state"], i["n_motor"], i["n_block"], i["thr"], sorted((n["id"], n["used"], n["dup_of"]) for n in i["normals"]))
    a, b = (key(E.apply(NOISE, L, [])) for L in (whole + parts, parts + whole))
    c, d = (key(E.apply(NOISE, L, [])) for L in (joined + five, five + joined))
    check("a recording and the pieces cut from it: the whole one stays, the pieces go, in any order",
          a == b and a[:3] == ("base", 1, 6) and [n[:2] for n in a[4]] == [("P0", False), ("P1", False), ("P2", False), ("W", True)],
          f"{a[:3]} / {b[:3]}")
    check("a file joined from two of five motors takes their place, in any order (four motors: no verdict rather than a wrong one)",
          c == d and c[:2] == ("diff", 4) and [n[0] for n in c[4] if not n[1]] == ["R_N1", "R_N2"], f"{c[:2]} / {d[:2]}")
    # 4) what the last live window says is what the finished take says
    E.apply(NOISE, [take_a()], [])
    for tag, x in (("the first 20 s of the reference", A_REF[:20 * SR]),
                   ("the reference with 2 s of another sound behind it", np.concatenate([A_REF, N["N3"][:2 * SR]]))):
        n = windows.n_windows(len(x), C)
        live = [E.window("T_live", x[k * H:k * H + W], k) for k in range(n)][-1]["take"]
        fin = E.finish("T_live", "x", x)["verdict"]
        check(f"[S] {tag}: the running verdict and the final one are the same",
              fin["kind"] in ("in", "out") and all(live[k] == fin[k] for k in ("kind", "hold", "r", "T", "r_emb", "r_band", "provisional")),
              f"live {live['kind']} {live['r']}, final {fin['kind']} {fin['r']}")
    # 5) windows that fail their check say nothing about whose sound the take is
    E.apply(NOISE, five, [])
    z = np.zeros(SR, np.float32)
    tail = np.concatenate([z] + [x[:SR] for _, _, x, _ in five] + [np.tile(z, 4)])
    a, b = E.analyse("T_5", "x", N["N7"]), E.analyse("T_5b", "x", np.concatenate([N["N7"], tail]))
    check("[M] a second of every reference recording behind a silence (flagged windows) takes no motor away from the good windows",
          b["rec"]["n_valid"] == a["rec"]["n_valid"] < b["rec"]["n_win"] and b["verdict"]["kind"] == a["verdict"]["kind"]
          and b["verdict"]["r"] == a["verdict"]["r"], f"r {a['verdict']['r']} / {b['verdict']['r']}, hold {b['verdict']['hold']}")
    # 6) a sound that gives no cut point: a loop of 20 ms
    loop = np.tile(A_REF[:997], 61 * SR // 997 + 2)
    got = [E.apply(None, L, []) for L in ([("L", "a", loop[:60 * SR], {"motor": "q"})],
                                          [("L1", "a", loop[:30 * SR], {"motor": "q"}), ("L2", "b", loop[333:30 * SR], {"motor": "r"})])]
    check("a loop of 20 ms counts as one 10 s piece, however long it is and wherever it is cut",
          [(g["state"], g["n_block"], g["n_motor"]) for g in got] == [("diff", 1, 1)] * 2,
          str([(g["state"], g["n_block"], g["n_motor"]) for g in got]))
    # 7) blocks behind a repeated stretch are found
    x = motor(1, 0, 70.0)
    y = x.copy()
    y[:5 * SR], y[5 * SR:10 * SR] = x[12 * SR:17 * SR], x[21 * SR:26 * SR]
    i = E.apply(NOISE, [("B", "B", y, {"motor": "B"})], [])
    E.apply(NOISE, [take_a()], [])
    r, v = E.analyse("T_7", "x", y[:30 * SR]), E.variants("T_7", y[:30 * SR])
    check("a stretch that occurs twice hides no block: 70 s give six, a 30 s take has two windows apart and a ladder",
          (i["state"], i["n_block"]) == ("base", 6) and r["verdict"]["provisional"] is False and r["rec"]["n_block_valid"] >= 2
          and v["reason"] is None and len(v["ladder"]) == 3, f"{i['state']} {i['n_block']}, apart {r['rec']['n_block_valid']}, ladder {v['reason']}")
    # 8) a recording that cannot be processed is a row that says so
    bad = five[:4] + [(five[4][0], five[4][1], {"not": "audio"}, five[4][3])]
    i = E.apply(NOISE, bad, [("S_bad", "F1", {"not": "audio"}, {})])
    n, f = i["normals"][-1], i["samples"][-1]
    check("a recording that cannot be processed stays in the list as not used, reason 'error' (normals and samples)",
          i["state"] == "diff" and i["n_motor"] == 4 and len(i["normals"]) == 5 and i["n_sample"] == 0 and jsonable(i)
          and all((q["used"], q["reason"], q["check"]["flags"]) == (False, "error", ["error"]) for q in (n, f))
          and (n["id"], n["label"]) == (five[4][0], five[4][1]), str((n["id"], n["reason"], f["id"], f["reason"])))
    # 9) another order of the model's output is another model
    if E.embedding:
        m, run = E.emb, E.emb._run
        own = m._fingerprint()
        try:
            m._run = lambda q: np.ascontiguousarray(run(q)[::-1])
            turned = m._fingerprint()
            keep = np.arange(m.dim)
            keep[1000:1002] = keep[1000:1002][::-1]
            m._run = lambda q: np.ascontiguousarray(run(q)[keep])
            two = m._fingerprint()
        finally:
            m._run = run
        check("the cache key of the embedding changes with the order of its numbers (all turned round; two of them swapped)",
              len({own, turned, two}) == 3 and m._fingerprint() == own, f"{own} {turned} {two}")
    # 10) with the fixed minimum as threshold no reference unit is named
    i = ENB.apply(NOISE, [take_a("A_even", EVEN)], [])
    v = ENB.analyse("T_10", "x", (EVEN[:30 * SR] * 10 ** (0.6 / 20)).astype(np.float32))["verdict"]
    E.apply(NOISE, takes_n(SIX), [])
    w = E.analyse("T_10", "x", N["N7"])["verdict"]
    check("the farthest reference unit is named only when the threshold is its value, not when it is the fixed minimum",
          i["thr"] == C.THR_FLOOR and i["floored"] and v["far_ref"] is None and v["r"] is not None
          and w["thr"] > C.THR_FLOOR and w["far_ref"] in SIX, f"thr {i['thr']} far {v['far_ref']} r {v['r']}; thr {w['thr']} far {w['far_ref']}")
    # 11) a take without a usable window has no place on the map, not even under the id of an applied recording
    E.apply(NOISE, takes_n(SIX[:3]), [])
    good, none = (E.analyse("R_N1", "x", q)["map"]["self"] for q in (N["N1"], np.zeros(15 * SR, np.float32)))
    check("silence under the id of an applied recording gets no point on the map", None not in (good["x"], good["y"])
          and (none["x"], none["y"]) == (None, None), f"{good['x']}, {none['x']}")


def review_round4():
    """The findings of the fourth code review, each as the case that failed, and the fields the page asked for."""
    E = ENG
    # 1) the sample rate a recording was stored at is not a property of the motor
    pcm = lambda x: (np.round(np.clip(x, -1, 1) * 32767) / 32768)
    stored = lambda x, up, dn: signal.resample_poly(pcm(signal.resample_poly(x, up, dn)), dn, up)[:len(x)].astype(np.float32)
    rates = {44100: (147, 160), 32000: (2, 3), 24000: (1, 2)}
    for tag, normals, x, bad in (("S", [take_a()], A_OK, A_F["tone"]), ("M", takes_n(SIX), N["N7"], M_F["tone"])):
        E.apply(NOISE, normals, [])
        r = {sr: E.analyse(f"T_{sr}", "x", stored(x, *q), meta={"sr_orig": sr})["verdict"] for sr, q in rates.items()}
        r[48000] = E.analyse("T_48", "x", x)["verdict"]
        out = E.analyse("T_bad", "x", stored(bad, 147, 160), meta={"sr_orig": 44100})["verdict"]
        check(f"[{tag}] a normal recording stored at 44.1, 32 or 24 kHz stays inside, a fault stays outside",
              all(v["kind"] == "in" for v in r.values()) and out["kind"] == "out",
              f"{ {sr: v['r'] for sr, v in sorted(r.items())} }, fault at 44.1 kHz {out['r']}")
    mixed = [(a, b, stored(x, 147, 160) if k % 2 else x, dict(m, sr_orig=44100 if k % 2 else SR)) for k, (a, b, x, m) in enumerate(takes_n(SIX))]
    i = E.apply(NOISE, mixed, [])
    r = E.analyse("T_48", "x", N["N7"])["verdict"]
    check("[M] a reference of files with different sample rates works the same way", i["state"] == "range" and r["kind"] == "in"
          and i["outlier"] is None, f"thr {i['thr']}, r {r['r']}")
    # 2) one recording under two names: the two names are one motor, in any order
    a, rest = [("a1", "A", N["N1"], {"motor": "A"})], takes_n(["N2", "N3", "N4"])
    b = [("b1", "B", N["N1"].copy(), {"motor": "B"}), ("b2", "B", N1B, {"motor": "B"})]
    got = [E.apply(NOISE, L, []) for L in (a + b + rest, b + a + rest, rest + b[::-1] + a)]
    check("[M] a recording registered under two names makes them one motor, in any order",
          [(g["state"], g["n_motor"]) for g in got] == [("diff", 4)] * 3, str([(g["state"], g["n_motor"]) for g in got]))
    # 3) sound of the reference outside its own list of windows is scored without its own motor / unit as well
    again = ("R_N2b", "N2", np.concatenate([0.98 * N["N2"][int(13.87 * SR):], N["N2"][:20 * SR]]), {"motor": "N2"})
    E.apply(NOISE, takes_n(SIX[:5]) + [again], [])
    for tag, x, unit in (("M", N["N2"][:20 * SR], {frozenset([1])}), ("S", A_REF[int(1.3 * SR):int(31.3 * SR)], None)):
        if tag == "S":
            E.apply(NOISE, [take_a()], [])
        tk = E._take("T_again", "x", x, {}, "test", E.ref.nctx)
        sc, nest = E.ref.score_take(tk), E.ref.nest
        left = [k for k in range(tk.n_win) if sc.rows[k] < 0]                                  # not in the list of windows
        by_hand = []
        for k in left:
            q = scoring.band_q(tk.band[k:k + 1], E.ref.band[sc.allowed[k]], nest.w(sc.Z[k]), E.T.nb, C.BLOCK_LAMBDA, C.BLOCK_BANDS)
            by_hand.append(q.min() / nest.U(sc.Z[k])["band"])
        apart = all(not (E.ref.share[sc.allowed[k]][:, sorted(sc.Z[k])]).any() for k in range(tk.n_win))
        check(f"[{tag}] a piece of the reference: its own {'motor' if tag == 'M' else 'ten seconds'} is in neither distance, scale nor divisor",
              left and all(sc.Z) and apart and np.allclose(by_hand, sc.G["band"][left]) and (unit is None or set(sc.Z) == unit)
              and sc.r_take <= 1.5, f"{len(left)} of {tk.n_win} windows outside the list, r {sc.r_take:.3f}")
    # 4) an input that gives no sound: one constant value, the noise of the last bit, a constant stretch inside
    dc = lambda v, sec=20: np.full(sec * SR, v / 32768, np.float32)
    bit = lambda seed, sec=20: (np.random.default_rng(seed).integers(-1, 2, sec * SR) / 32768).astype(np.float32)
    hole = np.concatenate([A_OK[:9 * SR], dc(40, 1), A_OK[9 * SR:19 * SR]])
    got = [ENB.check(x)["flags"] for x in (dc(0), dc(1), dc(-300), bit(1), dc(9) + bit(2), hole)]
    full, i = ENB.check(np.full(20 * SR, 1.0, np.float32))["flags"], ENB.apply(None, [(f"D{k}", f"D{k}", dc(k), {}) for k in range(1, 6)], [])
    lv = [E.live(x[:SR])["valid"] for x in (dc(0), dc(7))]
    check("a stuck or an open input is 'silent' (with or without DC offset), and never a reference",
          all(f[:1] == ["silent"] for f in got) and full[:1] == ["clip"] and i["state"] == "s0" and not np.any(lv), f"{got}, full scale {full}")
    # 5) the same few sample values are not the same sound
    tk = lambda x: [E._take("q", "q", x, {}, "test", E.ref.nctx, need_emb=False).ids()]
    tone = lambda f, sec=20: (np.round(3276 * np.sin(2 * np.pi * f * np.arange(sec * SR) / SR)) / 32768).astype(np.float32)
    coin = lambda seed, sec=20: (0.1 * np.random.default_rng(seed).choice([-1, 1], sec * SR)).astype(np.float32)     # no cut points
    same = [bool(windows.same_sound(tk(a), tk(b))[0, 0]) for a, b in ((tone(144.4), tone(192.6)), (tone(50.0), tone(60.0)), (coin(1), coin(2)),
                                                                     (tone(1000.0), tone(1000.0)[4321:]), (coin(1), coin(1)[777:]))]
    five = [(a, b, np.concatenate([bit(k, 10), x[10 * SR:]]), m) for k, (a, b, x, m) in enumerate(takes_n(SIX[:5]))]
    i = E.apply(None, five, [])
    check("two tones, or two noises, that run through the same sample values are two sounds; one of them cut elsewhere is one",
          same == [False, False, False, True, True] and (i["state"], i["n_motor"]) == ("range", 5), f"{same}, {i['state']} {i['n_motor']}")
    # 7) the time in common decides, not the number of pieces
    few = lambda n, each: (np.arange(1, n + 1, dtype=np.uint64), np.full(n, each, dtype=np.int64))
    check("thirty short pieces in common (0.6 s) are no common recording, two long ones (2.4 s) are",
          not windows.same_sound([few(30, 960)], [few(40, 960)]).any() and windows.same_sound([few(2, 57600)], [few(9, 57600)]).all())
    # 9) two takes of one motor are no pair, also when one of them is a sample without a mark
    i = E.apply(NOISE, [("a1", "A", N["N1"], {"motor": "A"}), ("a2", "A", N1B, {"motor": "A"})], [("F", "F", N["N1"].copy(), {})])
    r = E.analyse("T_F", "x", N["N1"][5 * SR + 11:])
    check("a sample that holds the sound of a reference recording is of that motor: no pair with its other takes",
          i["map"]["pairs"] is None and r["map"]["pairs"] is None and r["nearest"]["sample"] is None, f"{i['map']['pairs']} {r['map']['pairs']}")
    # fields the page draws from: the running value after every window = what the live message said; which width is fixed
    for tag, normals, x in (("S", [take_a()], A_F["wobble"]), ("M", takes_n(SIX), np.concatenate([N["N7"][:12 * SR], np.zeros(6 * SR, np.float32), N["N7"][12 * SR:]])),
                            ("diff", takes_n(SIX[:3]), A_OK), ("again", takes_n(SIX), N["N2"])):
        E.apply(NOISE, normals, [])
        n = windows.n_windows(len(x), C)
        live = [E.window("T_so_far", x[k * H:k * H + W], k) for k in range(n)]
        rows = E.finish("T_so_far", "x", x)["windows"]
        check(f"[{tag}] every row of the result says what the live message of that window said",
              all(w["take"] == {k: m["take"][k] for k in w["take"]} and w["ring_in"] == m["ring_in"] for w, m in zip(rows, live))
              and len(rows) == n, f"{sorted({w['take']['kind'] for w in rows})}, {n} windows")
    even, usual = [], []
    for out, normals, x in ((even, [take_a("A_even", EVEN)], A_OK), (usual, takes_n(SIX), N["N7"])):
        for EE in (E, ENB):
            i = EE.apply(NOISE, normals, [])
            v, w = EE.analyse("T_fix", "x", x)["verdict"], EE.window("T_fix2", x[:W], 0)["take"]
            g = EE.ref.nest.G_unit
            out.append(v["fixed"] == w["fixed"] == {p: (bool(np.max(g[p]) < C.THR_FLOOR) if p in g else None) for p in ("emb", "band")} and v["fixed"])
    check("the result says for each part whether its ratio stands on the width set in advance or on the farthest reference",
          all(even) and all(usual) and even[1] == {"emb": None, "band": True} and usual[1] == {"emb": None, "band": False}, f"even {even}, six motors {usual}")


def review_round5():
    """The findings of the fifth code review, each as the case that failed."""
    E = ENG
    half = lambda x: signal.resample_poly(signal.resample_poly(x.astype(np.float64), 1, 2), 2, 1)[:len(x)].astype(np.float32)
    # 2) one recording, two files: made at 24 kHz, and the same samples saved again at 48 kHz
    a24, a48 = ("a", "N6", half(N["N6"]), {"sr_orig": 24000}), ("b", "N6 again", half(N["N6"]), {"sr_orig": 48000})
    got = []
    for L in ([a24], [a24, a48], [a48, a24]):
        i = E.apply(NOISE, takes_n(SIX[:5]) + L, [])
        got.append((i["state"], i["n_motor"], i["thr"], E.analyse("T", "x", M_F["tone"])["verdict"]["r"], E.analyse("T", "x", N["N7"])["verdict"]["r"]))
    check("[M] a copy saved at another sample rate changes nothing, in any order: the lower rate tells what the sound holds",
          got[0] == got[1] == got[2] and got[0][:2] == ("range", 6) and got[0][3] > 1.5 and got[0][4] <= 1.25, str(got[0]))
    # 3) the impact crest is one number for 1-12 kHz: compared only when both recordings hold all of it (or the same part)
    k = np.arange(int(0.004 * SR))
    ring = np.zeros(int(0.31 * SR))
    ring[:len(k)] = 0.2 * np.sin(2 * np.pi * 13700 * k / SR) * np.exp(-k / (0.001 * SR))
    plus = lambda x: (0.25 * x + np.tile(ring, len(x) // len(ring) + 1)[:len(x)]).astype(np.float32)
    E.apply(None, [take_a(x=plus(A_REF))], [])
    v48 = E.analyse("T48", "x", plus(A_OK), meta={"sr_orig": 48000})["verdict"]
    v24 = E.analyse("T24", "x", half(plus(A_OK)), meta={"sr_orig": 24000})["verdict"]
    spans = []
    for ref_sr, sr in ((48000, 48000), (48000, 32000), (48000, 24000), (24000, 24000), (24000, 48000), (24000, 16000)):
        E.apply(None, [("A", "A", half(A_REF), {"sr_orig": ref_sr})], [])
        spans.append(bool(E.ref.span(E._take("q", "q", A_OK[:W], {"sr_orig": sr}, "test", E.ref.nctx))[0][-1]))
    check("something that rings above 12 kHz in both recordings does not make the 24 kHz one another motor",
          v48["kind"] == v24["kind"] == "in" and spans == [True, True, False, True, False, False], f"r {v48['r']} at 48 kHz, {v24['r']} at 24 kHz, {spans}")
    tick = E.analyse("T", "x", half(A_F["tick"]), meta={"sr_orig": 24000})["verdict"]
    check("ticks in a 24 kHz recording are still far outside", tick["kind"] == "out" and tick["r"] > 5, f"r {tick['r']}")
    # 4) + 5) time in common: piece by piece the smaller side; a short common start does not make loops one sound, a loop is one block
    rng = np.random.default_rng(55)
    noise = lambda n: (0.05 * rng.standard_normal(n)).astype(np.float32)
    ids = lambda x: [E._take("q", "q", x, {}, "test", E.ref.nctx, need_emb=False).ids()]
    p, q = noise(28800), noise(28800)
    t = float(windows.shared_time(ids(np.concatenate([np.tile(p, 6), q, noise(20 * SR)])), ids(np.concatenate([p, np.tile(q, 6), noise(20 * SR)])))[0, 0] / SR)
    start, five = noise(3840), []
    for m in range(5):
        x = np.tile(N[f"N{m + 1}"][:1000], 20 * SR // 1000 + 1)[:20 * SR].copy()                  # a loop of 20.8 ms
        x[:3840] = start
        five.append((f"L{m}", f"L{m}", x, {}))
    i = ENB.apply(None, five, [])
    check("two pieces that stand six times in one file and once in the other are 1.2 s in common, not more; the same 80 ms at the start of five loops do not join them",
          0.5 < t <= 1.2 and (i["state"], i["n_motor"]) == ("range", 5), f"{t:.2f} s, {i['state']} {i['n_motor']}")
    blocks = {}
    for name, y in (("pulse width 30 %", np.where(np.arange(60 * SR) % 331 < 99, 0.1, -0.1)), ("needles", np.where(np.arange(60 * SR) % 331 < 2, 0.5, 0.0)),
                    ("noise", np.tile(noise(331), 60 * SR // 331 + 1)[:60 * SR])):
        blocks[name] = ENB.check(y.astype(np.float32))["n_block_valid"]
    check("one minute of a loop of 6.9 ms is one block of sound, whatever its shape", max(blocks.values()) <= 1, str(blocks))
    # 6) the sound stops for a moment: the windows across it do not count, wherever it is
    E.apply(NOISE, [take_a()], [])
    x = motor(1, 8, 30.0)
    clean = E.analyse("T", "x", x)
    res = []
    for at, ms, v in ((9.240, 515, 71), (9.243, 515, 71), (14.0017, 20, 0), (14.0017, 100, 0), (27.3, 16, -3)):
        y = x.copy()
        y[int(at * SR):int(at * SR) + int(ms * SR / 1000)] = v / 32768
        r = E.analyse("T", "x", y)
        want = [idx for idx in range(9) if idx * 2.5 < at + ms / 1000 and at < idx * 2.5 + 10]
        res.append((r["verdict"]["kind"], [w["idx"] for w in r["windows"] if w["check"]["flags"] == ["silent"]] == want, r["verdict"]["r"]))
    check("a hole of 16 ms to half a second takes exactly its own windows out of the count, the rest decides",
          clean["verdict"]["kind"] == "in" and all(k == "in" and ok for k, ok, _r in res), f"r {clean['verdict']['r']} -> {[r for _k, _ok, r in res]}")
    y = x.copy()
    for at in rng.integers(0, len(x) // SR, 30):
        y[int(at) * SR + 5000:int(at) * SR + 5000 + 600] = 0
    z = x.copy()
    z[5 * SR:5 * SR + 480] = 0
    check("many short holes count together, one of 10 ms does not", "silent" in E.check(y)["flags"] and E.check(z)["ok"] and E.check(z)["n_valid"] == 9,
          f"{E.check(y)['counts']}, {E.check(z)['counts']}")
    room = NOISE.copy()
    room[SR:SR + 4800] = 0
    low = (np.random.default_rng(9).integers(-1, 2, 10 * SR) / 32768).astype(np.float32)
    check("room noise may be very quiet or have a short hole; the live bars stay empty when an input gives nothing but its own noise",
          E.noise_info(room)["ok"] and E.noise_info(low)["ok"] and not any(E.live(low[:SR])["valid"]) and all(E.live(A_OK[:SR])["valid"][1:]),
          f"{E.noise_info(low)['level_db']} dBFS")
    # 9) fault samples alone: a recording and its two halves are one sound
    whole = motor(40, 0, 40.0, kind="tick")
    S3 = [("W", "W", whole, {}), ("P1", "P1", whole[:20 * SR].copy(), {}), ("P2", "P2", whole[20 * SR:].copy(), {})]
    i = E.apply(NOISE, [], S3)
    r = E.analyse("T", "x", whole[:20 * SR])
    i2 = E.apply(NOISE, [], S3 + [("F", "F", M_F["hiss"], {})])
    r2 = E.analyse("T", "x", whole[:20 * SR])
    check("a sample and its two halves are no pair and not each other's nearest; another sample is",
          i["map"]["pairs"] is None and r["nearest"]["sample"] is None and "F" in i2["map"]["pairs"]["near"] and "F" in i2["map"]["pairs"]["far"]
          and r2["nearest"]["sample"] == "F", f"{i['map']['pairs']} {r['nearest']} {i2['map']['pairs']} {r2['nearest']}")


def review_round6():
    """The findings of the sixth code review, each as the case that failed."""
    E = ENG
    half = lambda x: signal.resample_poly(signal.resample_poly(x.astype(np.float64), 1, 2), 2, 1)[:len(x)].astype(np.float32)
    rng = np.random.default_rng(66)
    # 1) the same recording saved again at 48 kHz: the impact band it holds is the one of the 24 kHz file
    k = np.arange(int(0.004 * SR))
    ring = np.zeros(int(0.31 * SR))
    ring[:len(k)] = 0.2 * np.sin(2 * np.pi * 10500 * k / SR) * np.exp(-k / (0.001 * SR))
    burst = lambda x: (0.25 * x + np.tile(ring, len(x) // len(ring) + 1)[:len(x)]).astype(np.float32)
    ref24 = half(A_REF)
    a24, a48 = ("a", "A", ref24, {"sr_orig": 24000}), ("b", "A again", ref24.copy(), {"sr_orig": 48000})
    got = []
    for L in ([a24], [a24, a48], [a48, a24]):
        E.apply(None, L, [])
        v = E.analyse("T", "x", half(burst(A_OK)), meta={"sr_orig": 24000})["verdict"]
        got.append((v["kind"], v["r"], E.ref.imp_hi, bool(E.ref.mask[-1])))
    check("a 24 kHz reference and the same samples saved at 48 kHz still find a burst at 10.5 kHz, in any order",
          all(g[0] == "out" for g in got) and len({g[2:] for g in got}) == 1, str(got))
    # 2) + 3) a hole is found sample by sample, wherever it starts; the treads of a very quiet 16-bit wave are no holes
    x = motor(1, 8, 20.0)
    kinds = []
    for first_ms in (50, 51, 52.5):
        y = x.copy()
        for a in range(int(first_ms * SR / 1000), len(y), int(0.125 * SR)):
            y[a:a + int(0.008 * SR)] = 0
        r = E.analyse("T", "x", y)
        kinds.append((r["verdict"]["kind"], sum(w["check"]["flags"] == ["silent"] for w in r["windows"]), len(r["windows"])))
    check("8 ms holes every 125 ms hold the take, whether the first starts at 50, 51 or 52.5 ms",
          all(kd == "hold" and n == m for kd, n, m in kinds), str(kinds))
    lp = signal.butter(4, 100, fs=SR, output="sos")
    quiet = signal.sosfilt(lp, motor(3, 2, 80.0).astype(np.float64))
    quiet = (np.round(quiet / np.sqrt(np.mean(quiet ** 2)) * 10 ** (-80 / 20) * 32768) / 32768).astype(np.float32)
    i = E.apply(None, [("Q", "Q", quiet[:60 * SR], {})], [])
    r = E.analyse("T", "x", quiet[60 * SR:])
    flags = [w["check"]["flags"] for w in r["windows"]]
    check("a motor 100 Hz low-passed, at -80 dBFS in 16 bit: reference and check windows count (its flat treads are no holes)",
          i["state"] == "base" and r["verdict"]["kind"] == "in" and not any("silent" in f for f in flags),
          f"{i['state']} {r['verdict']['kind']} {r['verdict']['r']} {flags}")
    # 4) a held value in a file made at a lower rate is held after it is brought to 48 kHz
    audio = importlib.import_module("app.audio")
    import soundfile as sf
    E.apply(NOISE, [take_a()], [])
    src = motor(1, 8, 20.0)
    res = []
    for sr in (48000, 24000, 32000, 44100):
        y = signal.resample_poly(src.astype(np.float64), sr // math.gcd(sr, SR), SR // math.gcd(sr, SR)).astype(np.float32)
        a = int(9.201 * sr)
        y[a:a + int(0.515 * sr)] = y[a - 1]
        p = CACHE / f"held_{sr}.wav"
        sf.write(str(p), y, sr, subtype="FLOAT")
        z, _sr = audio.read_audio(p, "test")
        r = E.analyse("T", "x", z, meta={"sr_orig": sr})
        res.append((sr, r["verdict"]["kind"], [w["idx"] for w in r["windows"] if "silent" in w["check"]["flags"]]))
    check("a value held for 515 ms takes its windows out of the count at 48, 24, 32 and 44.1 kHz alike",
          all(kd != "out" and idx == res[0][2] and idx for _sr, kd, idx in res), str(res))
    # 5) the same 80 ms start in front of five different pulse trains does not make them one sound
    start, five = (0.05 * rng.standard_normal(int(0.08 * SR))).astype(np.float32), []
    for m in range(5):
        period = 317 + 3 * m                                                  # 6.6-6.9 ms
        y = np.where(np.arange(20 * SR) % period < period * 3 // 10, 0.1, -0.1).astype(np.float32)
        y[:len(start)] = start
        five.append((f"P{m}", f"P{m}", y, {}))
    i = ENB.apply(None, five, [])
    ids = lambda x: [ENB._take("q", "q", x, {}, "test", ENB.ref.nctx, need_emb=False).ids()]
    t = float(windows.shared_time(ids(five[0][2]), ids(five[1][2]))[0, 0] / SR)
    one = ENB.apply(None, [five[0], ("P0b", "P0b", five[0][2][len(start):].copy(), {})], [])
    check("five pulse trains of 6.6-6.9 ms with one 80 ms start are five motors (0.08 s in common), one train and its own copy one",
          i["n_motor"] == 5 and i["state"] != "base" and t < 0.5 and one["n_motor"] == 1, f"{i['state']} {i['n_motor']}, {t:.2f} s, {one['n_motor']}")



def review_round7():
    """The findings of the seventh code review, each as the case that failed."""
    E = ENG
    audio = importlib.import_module("app.audio")
    import soundfile as sf
    half = lambda x: signal.resample_poly(signal.resample_poly(x.astype(np.float64), 1, 2), 2, 1)[:len(x)].astype(np.float32)
    q16 = lambda y: (np.round(np.asarray(y, dtype=np.float64) * 32768) / 32768).astype(np.float32)
    rng = np.random.default_rng(77)

    def wav(name, y, sr, subtype="PCM_16"):
        path = CACHE / name
        sf.write(str(path), np.asarray(y, dtype=np.float32), sr, subtype=subtype)
        return path

    def silent_idx(r):
        return [w["idx"] for w in r["windows"] if "silent" in w["check"]["flags"]]

    # 1) a hole in a recording of normal level: also when it lies between a +1 and a -1 step, or when the sound fades into it
    E.apply(NOISE, [take_a()], [])
    x = q16(motor(1, 8, 30.0))
    res = []
    for at, ms, fade in ((14.0, 411, False), (14.0, 475, True)):
        y = x.copy()
        a, L = int(at * SR), int(ms * SR / 1000)
        if fade:
            f = int(0.01 * SR)
            ramp = 0.5 + 0.5 * np.cos(np.linspace(0.0, np.pi, f))
            y[a - f:a] = q16(y[a - f:a] * ramp)
            y[a + L:a + L + f] = q16(y[a + L:a + L + f] * ramp[::-1])
        y[a:a + L] = 0
        if not fade:
            y[a - 1], y[a + L] = 1 / 32768, -1 / 32768
        r = E.analyse("T", "x", y)
        want = [idx for idx in range(len(r["windows"])) if idx * 2.5 < at + ms / 1000 and at < idx * 2.5 + 10]
        res.append((r["verdict"]["kind"], silent_idx(r) == want, r["verdict"]["r"]))
    check("a hole of 411 ms between a +1 and a -1 step, and one of 475 ms the sound fades into, take exactly their windows out",
          all(k != "out" and ok for k, ok, _r in res), str(res))
    # 2) only the real end of a file is trimmed: a read that stops early keeps the zeros it stops in (a gap in the recording)
    sr = 24000
    src = signal.resample_poly(motor(2, 3, 50.0).astype(np.float64), 1, 2).astype(np.float32)
    mid = src.copy()
    mid[20 * sr:40 * sr] = 0
    tail = src[:30 * sr].copy()
    tail[20 * sr:] = 0
    pm, pt = wav("r7_mid.wav", mid, sr), wav("r7_tail.wav", tail, sr)
    lens = [round(len(audio.read_audio(pth, "test", max_s=m)[0]) / SR, 2) for pth, m in ((pm, 30.0), (pm, None), (pt, None), (pt, 25.0))]
    r = E.analyse("T", "x", audio.read_audio(pm, "test", max_s=30.0)[0], meta={"sr_orig": sr})
    check("zeros where a limited read stops are kept and counted as a gap; zeros at the real end of a file are cut off",
          lens == [30.0, 50.0, 20.0, 25.0] and silent_idx(r) == [5, 6, 7, 8], f"{lens} {silent_idx(r)}")
    # 3) a piece of a 24 kHz reference, also saved again at 48 kHz: it holds what the 24 kHz recording holds
    k = np.arange(int(0.004 * SR))
    ring = np.zeros(int(0.31 * SR))
    ring[:len(k)] = 0.2 * np.sin(2 * np.pi * 10500 * k / SR) * np.exp(-k / (0.001 * SR))
    burst = lambda z: (0.25 * z + np.tile(ring, len(z) // len(ring) + 1)[:len(z)]).astype(np.float32)
    r24 = half(A_REF)
    piece = r24[10 * SR:30 * SR].copy()
    ra, p1, p2 = ("a", "A", r24, {"sr_orig": 24000}), ("p", "A piece", piece, {"sr_orig": 24000}), ("q", "A piece again", piece.copy(), {"sr_orig": 48000})
    got = []
    for L in ([ra, p1], [ra, p1, p2], [ra, p2], [p2, ra, p1]):
        E.apply(None, L, [])
        v = E.analyse("T", "x", half(burst(A_OK)), meta={"sr_orig": 24000})["verdict"]
        got.append((v["kind"], v["r"], E.ref.imp_hi, bool(E.ref.mask[-1])))
    check("a piece of a 24 kHz reference saved again at 48 kHz holds no more than the 24 kHz recording: the 10.5 kHz burst stays outside",
          all(g[0] == "out" for g in got) and len({g[1:] for g in got}) == 1, str(got))
    # 4) only exact digital zeros are cut from the ends: a quiet 24-bit start and a start stuck at full scale are the recording
    lp = signal.butter(4, 100, fs=SR, output="sos")
    quiet = signal.sosfilt(lp, motor(3, 2, 30.0).astype(np.float64))
    quiet = (quiet / np.sqrt(np.mean(quiet ** 2)) * 10 ** (-70.2 / 20)).astype(np.float32)
    stuck = motor(1, 8, 30.0)
    stuck[:int(10.1 * SR)] = 1.0
    padded = np.concatenate([np.zeros(int(0.05 * SR)), motor(1, 8, 20.0), np.zeros(int(0.08 * SR))]).astype(np.float32)
    zq = audio.read_audio(wav("r7_quiet24.wav", quiet, SR, "PCM_24"), "test")[0]
    zs = audio.read_audio(wav("r7_stuck.wav", stuck, SR), "test")[0]
    zp = audio.read_audio(wav("r7_padded.wav", padded, SR), "test")[0]
    E.apply(None, [take_a()], [])
    rs = E.analyse("T", "x", zs)
    clip = [w["idx"] for w in rs["windows"] if "clip" in w["check"]["flags"]]
    check("a quiet 24-bit start and 10 s stuck at full scale stay in the file (and the stuck part is clipped); 50 ms and 80 ms of zeros go",
          len(zq) == len(quiet) and len(zs) == len(stuck) and clip == [0, 1, 2, 3, 4] and len(zp) == 20 * SR,
          f"{len(zq) - len(quiet)} {len(zs) - len(stuck)} clip windows {clip} {len(zp) - 20 * SR}")
    # 5) a very quiet 16-bit recording counts the same at 48, 24, 32 and 44.1 kHz (its treads are no holes after the change of rate)
    q78 = signal.sosfilt(lp, motor(3, 4, 30.0).astype(np.float64))
    q78 = q78 / np.sqrt(np.mean(q78 ** 2)) * 10 ** (-78.4 / 20)
    per = []
    for s in (48000, 24000, 32000, 44100):
        g = math.gcd(s, SR)
        z = audio.read_audio(wav(f"r7_q78_{s}.wav", signal.resample_poly(q78, s // g, SR // g), s), "test")[0]
        r = E.analyse("T", "x", z, meta={"sr_orig": s})
        per.append((s, len(silent_idx(r)), r["verdict"]["kind"]))
    check("a motor at -78.4 dBFS in 16 bit has no silent window at 48, 24, 32 or 44.1 kHz",
          all(n == 0 for _s, n, _k in per) and len({kd for _s, _n, kd in per}) == 1, str(per))
    # 6) the same 1.4 s of sound inside five different pulse trains is counted once: five motors stay five
    common = (0.05 * rng.standard_normal(int(1.4 * SR))).astype(np.float32)
    five = []
    for m in range(5):
        period = 317 + 3 * m
        y = np.where(np.arange(20 * SR) % period < period * 3 // 10, 0.1, -0.1).astype(np.float32)
        y[4 * SR:4 * SR + len(common)] = common
        five.append((f"P{m}", f"P{m}", y, {}))
    i = ENB.apply(None, five, [])
    ids = lambda z: [ENB._take("q", "q", z, {}, "test", ENB.ref.nctx, need_emb=False).ids()]
    t = float(windows.shared_time(ids(five[0][2]), ids(five[1][2]))[0, 0] / SR)
    check("five pulse trains with the same 1.4 s inside are five motors (about 1.4 s in common, not 2.4)",
          i["n_motor"] == 5 and i["state"] != "base" and 1.0 < t < 1.8, f"{i['state']} {i['n_motor']}, {t:.2f} s")
    # 7) 8-bit sound that clips on the positive side (127/128 is the top of 8 bits) is clipped, like one that clips below
    #    (8-bit files are refused since v2.8: the sound is put on the 8-bit scale inside a 16-bit file)
    E.apply(None, [take_a()], [])
    hot = np.clip(motor(1, 8, 30.0) * 12.0, -0.9, 1.0)
    cl = []
    for sign in (1.0, -1.0):
        y8 = (np.clip(np.round(sign * hot * 128.0), -128, 127) / 128.0).astype(np.float32)
        z = audio.read_audio(wav(f"r7_u8_{sign:+.0f}.wav", y8, SR), "test")[0]
        r = E.analyse("T", "x", z)
        cl.append(sum("clip" in w["check"]["flags"] for w in r["windows"]) == len(r["windows"]))
    check("8-bit sound that sticks at its top value is clipped on both sides", all(cl), str(cl))
    # 8) a pulse train made at 24 kHz keeps its two values at 48 kHz (and its flat parts of 8.3 ms count as held, as at 48 kHz)
    pulse = np.where(np.arange(20 * 24000) % 400 < 200, 0.25, -0.25).astype(np.float32)
    z = audio.read_audio(wav("r7_pulse.wav", pulse, 24000), "test")[0]
    r = E.analyse("T", "x", z, meta={"sr_orig": 24000})
    check("a 60 Hz pulse train of +-0.25 at 24 kHz is not flattened by the change of rate",
          abs(float(np.std(z)) - 0.25) < 0.01 and len(silent_idx(r)) == len(r["windows"]), f"AC {np.std(z):.4f}, {len(silent_idx(r))} of {len(r['windows'])} silent")
    # 9) the sensitivity ladder says inside / outside for the unchanged take from the value before rounding
    E.apply(NOISE, [take_a()], [])
    E.analyse("T9", "x", A_OK)
    v = E.variants("T9", A_OK)
    check("the ladder carries r0_ring_in next to r0 (inside per dial position)",
          v["r0"] is not None and v["r0_ring_in"] == {p: bool(v["r0"] <= MARGIN[p]) for p in POS} and jsonable(v),
          f"r0 {v['r0']} {v['r0_ring_in']}")

def review_round8():
    """The findings of the eighth code review, each as the case that failed."""
    E = ENG
    audio = importlib.import_module("app.audio")
    import soundfile as sf
    half = lambda x: signal.resample_poly(signal.resample_poly(x.astype(np.float64), 1, 2), 2, 1)[:len(x)].astype(np.float32)
    q16 = lambda y: (np.clip(np.round(np.asarray(y, dtype=np.float64) * 32768), -32768, 32767) / 32768).astype(np.float32)
    rng = np.random.default_rng(88)

    def wav(name, y, sr, subtype="PCM_16"):
        path = CACHE / name
        sf.write(str(path), np.asarray(y, dtype=np.float32), sr, subtype=subtype)
        return path

    def flagged(r, flag="silent"):
        return [w["idx"] for w in r["windows"] if flag in w["check"]["flags"]]

    def over(r, a_s, z_s):
        return [w["idx"] for w in r["windows"] if w["idx"] * 2.5 < z_s and a_s < w["idx"] * 2.5 + 10]

    # 1) a hole at normal level that the sound fades into and out of, also quieter and under TPDF dither (an editor that
    #    exports float sound to 16 bit): the windows over the hole are silent and the take stays inside (the reference has
    #    the level of the take)
    x = motor(1, 8, 30.0).astype(np.float64)
    at, res, ref_gain = 14.0, [], None
    for gain, ms, fade, dither in ((1.0, 25, 250, False), (0.5, 60, 600, False), (0.5, 100, 1000, False), (0.5, 515, 0, True)):
        if gain != ref_gain:
            E.apply(NOISE, [take_a(x=q16(A_REF * gain))], [])
            ref_gain = gain
        y = x * gain
        a, L, f = int(at * SR), int(ms * SR / 1000), int(fade * SR / 1000)
        y[a:a + L] = 0
        if f:
            env = (1 - np.cos(np.pi * np.arange(f) / f)) / 2
            y[a - f:a] *= env[::-1]
            y[a + L:a + L + f] *= env
        if dither:
            y = np.clip(np.round(y * 32768 + rng.random(len(y)) - rng.random(len(y))), -32768, 32767) / 32768
        r = E.analyse("T", "x", q16(y))
        res.append((gain, ms, r["verdict"]["kind"], flagged(r) == over(r, at, at + ms / 1000)))
    check("a hole the sound fades into (25-100 ms, fades of 0.25-1 s, -24 and -30 dBFS) or that is dithered takes exactly its windows out",
          all(k == "in" and ok for _g, _m, k, ok in res), str(res))
    # 2) a file decoded from mp3 starts with 20 ms of almost nothing (not digital zeros): the first window still counts, so a
    #    60 s reference keeps its 6 blocks; the same 20 ms in the middle of a recording is a dropout
    lead = (rng.uniform(-1.0, 1.0, 952) * 3e-6).astype(np.float32)
    ref60 = A_REF.copy()
    ref60[:952] = lead
    z = audio.read_audio(wav("r8_lead.wav", ref60, SR, "PCM_24"), "test")[0]
    i = E.apply(NOISE, [("L", "A", z, {"motor": "A"})], [])
    mid = A_OK.copy()
    mid[14 * SR:14 * SR + 952] = lead
    r = E.analyse("T", "x", mid)
    check("a reference that starts with 20 ms of almost nothing keeps its 6 blocks; the same 20 ms mid-recording is a dropout",
          len(z) == len(ref60) and i["state"] == "base" and i["n_block"] == 6 and flagged(r) == over(r, 14.0, 14.02),
          f"{len(z) - len(ref60)} {i['state']} {i['n_block']} {flagged(r)}")
    # 3) a 32 kHz tone that reaches full scale only at its peak samples stays clipped at 48 kHz (it was judged: 'out' at 63);
    #    a 44.1 kHz recording that peaks at 0.9985 does not become clipped
    E.apply(NOISE, [take_a()], [])
    s32 = signal.resample_poly(motor(2, 1, 20.0).astype(np.float64), 2, 3)
    n = np.arange(len(s32))
    zc = audio.read_audio(wav("r8_tone32.wav", q16(0.03 * s32 + 1.004 * np.cos(2 * np.pi * 2000 * (n - 1) / 32000)), 32000), "test")[0]
    rc = E.analyse("T", "x", zc, meta={"sr_orig": 32000})
    h44 = signal.resample_poly(motor(2, 1, 20.0).astype(np.float64), 147, 160)
    zh = audio.read_audio(wav("r8_hot44.wav", q16(h44 / np.max(np.abs(h44)) * 0.9985), 44100), "test")[0]
    rh = E.analyse("T", "x", zh, meta={"sr_orig": 44100})
    check("a 32 kHz tone clipped only at its peak samples is clipped at 48 kHz; a 44.1 kHz recording peaking at 0.9985 is not",
          rc["verdict"]["hold"] == "clip" and len(flagged(rc, "clip")) == len(rc["windows"]) and not flagged(rh, "clip"),
          f"{rc['verdict']['kind']}/{rc['verdict']['hold']} {len(flagged(rc, 'clip'))} of {len(rc['windows'])}, hot {flagged(rh, 'clip')}")
    # 4) the same sound under its registered name and under a new one: the same verdict and ladder (how far up the impact
    #    band a recording reaches follows its sound, not its name)
    k = np.arange(int(0.004 * SR))
    ring = np.zeros(int(0.1 * SR))
    ring[:len(k)] = 0.2 * np.sin(2 * np.pi * 10500 * k / SR) * np.exp(-k / (0.001 * SR))
    r24 = half(A_REF)
    full = np.concatenate([r24[:-20 * SR], half(r24[-20 * SR:] + np.tile(ring, 200)[:20 * SR].astype(np.float32))])
    piece = full[-20 * SR:].copy()
    others = [(f"o{j}", f"o{j}", half(N[f"N{j}"]), {"motor": f"N{j}", "sr_orig": 24000}) for j in range(1, 5)]
    E.apply(NOISE, [("a", "A", full, {"motor": "A", "sr_orig": 24000}), ("p48", "A piece", piece, {"motor": "A", "sr_orig": 48000})] + others, [])
    got = []
    for key in ("p48", "new48"):
        v = E.analyse(key, key, piece, meta={"motor": "A", "sr_orig": 48000})["verdict"]
        va = E.variants(key, piece)
        got.append((v["kind"], v["r"], va["r0"], [s["r"] for s in va["ladder"]]))
    check("one sound under its registered name and under a new name: same verdict, r and ladder", got[0] == got[1] and got[0][3], str(got))
    # 5) five recordings that hold the same 3.25 s loop of a 331-sample piece have that sound in common (one motor). This
    #    piece has no cut point inside its period (most pieces have none; the one at 1000 has one and was shared before too)
    common = np.resize(motor(7, 3, 1.0)[1700:2031], int(3.25 * SR)).astype(np.float32)
    five = []
    for m in range(5):
        y = motor(30 + m, 0, 30.0).copy()
        y[4 * SR:4 * SR + len(common)] = common
        five.append((f"L{m}", f"L{m}", y, {}))
    i = ENB.apply(None, five, [])
    ids = lambda zz: [ENB._take("q", "q", zz, {}, "test", ENB.ref.nctx, need_emb=False).ids()]
    t = float(windows.shared_time(ids(five[0][2]), ids(five[1][2]))[0, 0] / SR)
    check("five recordings with the same 3.25 s loop inside are one motor (about 3 s in common, not 0)",
          i["n_motor"] == 1 and t > 2.0, f"{i['state']} {i['n_motor']}, {t:.2f} s")
    # 6) 8 bits: an 8-bit file is refused with a reason; 8-bit sound from -127/128 to +126/128 has not clipped
    E.apply(NOISE, [take_a()], [])
    try:
        audio.read_audio(wav("r8_u8.wav", motor(1, 8, 20.0), SR, "PCM_U8"), "test")
        why = None
    except RuntimeError as e:
        why = str(e)
    y = motor(1, 8, 30.0).astype(np.float64)
    y = np.clip(np.round(y / np.max(np.abs(y)) * 126.4), -127, 126) / 128.0
    r = E.analyse("T", "x", audio.read_audio(wav("r8_8in16.wav", y, SR), "test")[0])
    check("an 8-bit file is refused (the reason says 8-bit); 8-bit sound that stays one step inside both ends is not clipped",
          why is not None and "8-bit" in why and not flagged(r, "clip"), f"{why!r} clip {flagged(r, 'clip')}")


def review_round9():
    """The findings of the ninth code review, each as the case that failed."""
    E = ENG
    audio = importlib.import_module("app.audio")
    features = importlib.import_module("app.engine.features")
    import soundfile as sf
    q16 = lambda y: (np.clip(np.round(np.asarray(y, dtype=np.float64) * 32768), -32768, 32767) / 32768).astype(np.float32)
    rng = np.random.default_rng(99)

    def wav(name, y, sr, subtype="PCM_16"):
        path = CACHE / name
        sf.write(str(path), np.asarray(y, dtype=np.float32), sr, subtype=subtype)
        return path

    def flagged(r, flag="silent"):
        return [w["idx"] for w in r["windows"] if flag in w["check"]["flags"]]

    def swing(x, f=2.5):                                       # the level swings f times a second down to nothing and up again
        t = np.arange(len(x)) / SR
        y = np.asarray(x, dtype=np.float64) * (1.0 + np.cos(2 * np.pi * f * t)) / 2.0
        return q16(y * (10 ** (-37 / 20) / y.std()))

    def rate(x, s):                                            # 48 kHz -> s
        g = int(np.gcd(SR, s))
        return signal.resample_poly(np.asarray(x, dtype=np.float64), s // g, SR // g)

    # 1) a continuous recording whose level swings 2.5 times a second down to almost nothing (16 bit, -37 dBFS): the wave goes
    #    on, nothing is a dropout (it was: no block in the reference, every window of the take silent)
    i = E.apply(NOISE, [take_a(x=swing(A_REF))], [])
    r = E.analyse("T", "x", swing(A_OK))
    check("a recording whose level swings down to almost nothing 2.5 times a second is sound, not dropouts (reference and take)",
          i["state"] == "base" and i["n_block"] == 6 and not flagged(r) and r["verdict"]["kind"] == "in",
          f"{i['state']} {i['n_block']} silent {flagged(r)} {r['verdict']['kind']}")
    # 2) the dithered 515 ms hole of round 8 with a DC offset of 8 steps in reference and take: still exactly its windows out
    off = np.float32(8 / 32768)
    dith = lambda y: (np.clip(np.round(np.asarray(y, dtype=np.float64) * 32768 + rng.random(len(y)) - rng.random(len(y))),
                              -32768, 32767) / 32768).astype(np.float32)
    E.apply(NOISE, [take_a(x=dith(A_REF) + off)], [])
    y = motor(1, 8, 30.0).astype(np.float64)
    a = int(14.0 * SR)
    y[a:a + int(0.515 * SR)] = 0
    r = E.analyse("T", "x", dith(y) + off)
    rc = E.analyse("T", "x", dith(motor(1, 8, 30.0)) + off)
    want = [w["idx"] for w in r["windows"] if w["idx"] * 2.5 < 14.515 and 14.0 < w["idx"] * 2.5 + 10]
    check("a dithered hole in a recording with a DC offset of 8 steps takes exactly its windows out; without the hole none",
          flagged(r) == want and not flagged(rc) and rc["verdict"]["kind"] == "in", f"{flagged(r)} vs {want}, clean {flagged(rc)}")
    # 3) below 48 kHz, peaks of two samples at full scale (47 of them) are no runs of clipping after the conversion (they
    #    became 47 runs: every window clipped); three samples at the file's own rate are, as at 48 kHz
    E.apply(NOISE, [take_a()], [])
    got = []
    for s in (16000, 24000, 32000, 44100):
        b = rate(motor(2, 1, 30.0), s)
        b = b / np.max(np.abs(b)) * 0.5
        for width in (2, 3):
            c = b.copy()
            for p in np.linspace(0.3 * s, len(c) - 0.3 * s, 47).astype(int):
                c[p:p + width] = 1.0
            z = audio.read_audio(wav(f"r9_peaks{s}_{width}.wav", q16(c), s), "test")[0]
            rr = E.analyse("T", "x", z, meta={"sr_orig": s})
            got.append((s, width, len(flagged(rr, "clip")), len(rr["windows"])))
    check("peaks of two samples at full scale in 16-44.1 kHz files are no clipping after the conversion; of three samples they are",
          all((n == 0) if w == 2 else (n == m) for _s, w, n, m in got), str(got))
    # 4) a 96 kHz file whose tone touches full scale only at single peak samples, all on one parity: the share of clipped
    #    samples survives the conversion (it fell to 0 % or doubled) and the windows of the tone are clipped
    s96 = 96000
    sig = rate(motor(2, 1, 30.0), s96)
    n = np.arange(len(sig))
    res = []
    for n0 in (0, 1):
        c = q16(0.03 * sig + 1.004 * np.cos(2 * np.pi * 4000 * (n - n0) / s96) * ((n >= 8 * s96) & (n < 20 * s96)))
        z = audio.read_audio(wav(f"r9_tone96_{n0}.wav", c, s96), "test")[0]
        src, dst = float(np.mean(features.clip_mask(c, C))), float(np.mean(features.clip_mask(z, C)))
        rr = E.analyse("T", "x", z, meta={"sr_orig": s96})
        inside = [w["idx"] for w in rr["windows"] if 8.0 <= w["idx"] * 2.5 and w["idx"] * 2.5 + 10 <= 20.0]
        res.append((n0, round(src, 4), round(dst, 4), bool(inside) and all(j in flagged(rr, "clip") for j in inside)))
    check("a 96 kHz tone clipped at single peak samples keeps its share of clipped samples at 48 kHz and its windows are clipped",
          all(abs(d - s_) <= 0.1 * s_ and ok for _n0, s_, d, ok in res), str(res))


def limits_and_odd_input():
    E = ENG
    E.apply(NOISE, [take_a()], [])
    n120 = motor(1, 6, float(C.ANA_MAX_S))
    long = np.concatenate([n120, A_F["loud"]])
    a, b = E.analyse("T_120", "x", n120), E.analyse("T_150", "x", long)
    check(f"only the first {C.ANA_MAX_S:g} s of a take count - windows, verdict and display alike",
          C.ANA_MAX_S == C.TAKE_MAX_S and b["verdict"] == a["verdict"] and b["rec"] == {**a["rec"], "id": "T_150"}
          and b["disp"]["dur_s"] == C.ANA_MAX_S and len(b["windows"]) == 45,
          f"r {a['verdict']['r']} / {b['verdict']['r']}, {len(b['windows'])} windows")
    late = E.window("T_120", long[45 * H:45 * H + W], 45)
    check("a live window beyond that limit comes back as an error, not as a verdict",
          late["kind"] == "hold" and late["check"]["flags"] == ["error"] and jsonable(late))
    outs, probs = [], []
    for name, fn in (("window(idx = inf)", lambda: E.window("w", [], float("inf"))),
                     ("window(idx = None)", lambda: E.window("w", A_OK[:W], None)),
                     ("window(t_s = nan)", lambda: E.window("w", A_OK[:W], 0, float("nan"))),
                     ("ab_audio(start = nan)", lambda: E.ab_audio(A_OK, A_OK, start_a=float("nan"), start_b=float("inf"))),
                     ("ab_audio(band = nan)", lambda: E.ab_audio(A_OK, A_OK, band=(float("nan"), 100.0))),
                     ("ab_audio(band outside)", lambda: E.ab_audio(A_OK, A_OK, band=(-5.0, 1e9))),
                     ("inject(99999 dB)", lambda: E.inject(A_OK[:SR], 99999)),
                     ("inject(nan)", lambda: E.inject(A_OK[:SR], float("nan"))),
                     ("display(empty)", lambda: E.display([])), ("live(nan)", lambda: E.live(np.full(SR, np.nan)))):
        try:
            o = fn()
            outs.append(o)
            if isinstance(o, np.ndarray) and not np.isfinite(o).all():
                probs.append(f"{name}: not finite")
            if isinstance(o, dict) and not jsonable(o):
                probs.append(f"{name}: not strict JSON")
        except Exception as e:
            probs.append(f"{name}: {type(e).__name__}")
    check("odd numbers from outside never raise and never leave the engine", not probs, "; ".join(probs) or f"{len(outs)} calls")
    # a take of a lower sample rate: its own threshold, and everything shown follows it
    E.apply(NOISE, takes_n(SIX), [])
    r = E.analyse("T_lo", "low rate", N["N8"], meta={"sr_orig": 24000})
    dims = reference.emb_dims(24000, E.emb.dim, E.C) if E.embedding else None
    m = E.ref.mask & reference.band_mask(24000, E.T, E.C)
    m[-1] = reference.impact_top(24000, E.C) == E.ref.imp_hi            # the crest looks only up to 10.8 kHz at this rate: not compared
    nest = E.ref.nest_for(m, dims)
    pr = [p["r"] for p in r["map"]["points"] if p["role"] == "normal"]
    edges = np.array(r["diff"]["f_edges"])
    dead = np.sqrt(edges[:-1] * edges[1:]) > 0.45 * 24000
    check("a 24 kHz take: the farthest reference motor, the map and the difference view follow the bands it has",
          r["verdict"]["thr"] == round(nest.thr, 4) and r["verdict"]["far_ref"] == E.ref.unit_label[int(np.argmax(nest.T_unit))]
          and max(pr) == 1.0 and dead.any() and all(v is None for row in np.array(r["diff"]["val"], dtype=object)[dead] for v in row),
          f"far_ref {r['verdict']['far_ref']}, unit r {pr}")
    E.apply(NOISE, [take_a("A_even", EVEN)], [])
    r = E.analyse("T_lo", "x", A_OK, meta={"sr_orig": 24000})
    check("... also with a perfectly even reference (no division by zero)", r["verdict"]["kind"] in ("in", "out")
          and r["verdict"]["hold"] is None, f"r {r['verdict']['r']}")


def samples_only():
    """The state with fault samples alone: live and finished values agree, copies are recognised."""
    E = ENG
    info = E.apply(NOISE, [], takes_f(M_F, ("tick", "tone", "hiss", "faint")))
    x = M_F["loud"]
    live = [E.window("T_l", x[k * H:k * H + W], k) for k in range(9)]
    r = E.finish("T_l", "x", x)
    i = list(C.AXES).index("loud")
    check("samples only: the loudness of a window is the same number live and in the result",
          all(abs(live[k]["axes"]["loud"]["value"] - r["windows"][k]["axes"][i]) < 1e-9 for k in range(9)),
          f"live {live[0]['axes']['loud']['value']} result {r['windows'][0]['axes'][i]}")
    c = E.analyse("T_copy", "x", M_F["tone"])
    pr = c["map"]["pairs"]
    check("samples only: a sample played again under another id is not its own 'most similar sample' or pair",
          c["nearest"]["sample"] not in (None, "S_tone") and sorted(pr["near"]) != ["S_tone", "T_copy"], f"{c['nearest']} {pr['near']}")
    check("the applied reference carries its five axes (bands and reference values, no value of a take)",
          [a["key"] for a in info["axes"]] == list(C.AXES) and all(a["value"] is None and a["dist"] == [] and len(a["ref"]) == 4
                                                                   and not a["out"] for a in info["axes"]))
    info = E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tone",)))
    r = E.analyse("T_n7", "x", N["N7"])
    keys = ("center", "spread", "band", "edge", "side", "unit", "ref")
    check("... and they equal the reference part of a result's axes",
          all(a[k] == b[k] for a, b in zip(info["axes"], r["axes"]) for k in keys)
          and E.apply(NOISE, [], [])["axes"] is None)
    E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tone",)))
    check("no sensitivity ladder while fault samples are registered", E.variants("T_n7", N["N7"])["ladder"] == [])


RESULT_KEYS = {"rec", "state", "scene", "embedding", "verdict", "axes", "windows", "map", "diff", "box", "nearest",
               "level", "disp"}
VERDICT_KEYS = {"kind", "hold", "r", "T", "thr", "G_emb", "G_band", "r_emb", "r_band", "A", "top", "top_axis", "n_in", "n_out",
                "ring_in", "margin", "far_ref", "far_ratio", "provisional", "unit_based", "fixed"}
AXIS_KEYS = {"key", "value", "valid", "unit", "aux", "z", "center", "spread", "band", "edge", "side", "out", "ref",
             "dist"}
WINDOW_KEYS = {"idx", "t_s", "check", "vote", "T", "r", "emb", "band", "r_emb", "r_band", "ring_in", "take", "axes", "steady",
               "near", "ref"}
SO_FAR_KEYS = {"n_valid", "n_block_valid", "kind", "hold", "r", "provisional", "ring_in"}       # windows[].take
APPLIED_KEYS = {"state", "scene", "has_samples", "embedding", "n_motor", "n_take", "n_win", "n_block", "n_sample",
                "unit", "n_unit", "thr", "U", "floored", "outlier", "margins", "axes", "noise", "normals", "samples",
                "proposal", "map"}
TAKE_ROW_KEYS = {"id", "label", "motor", "dur_s", "n_win", "n_block", "n_valid", "n_block_valid", "used", "check",
                 "reason", "T", "r"}
WININFO_KEYS = {"take_id", "idx", "t_s", "role", "state", "scene", "embedding", "check", "steady", "axes", "scores",
                "ring_in", "kind", "provisional", "take", "level"}
SAMPLES = {}


def result_ok(r):
    return (set(r) == RESULT_KEYS and set(r["verdict"]) == VERDICT_KEYS and len(r["axes"]) == 5
            and all(set(a) == AXIS_KEYS for a in r["axes"])
            and all(set(w) == WINDOW_KEYS and set(w["take"]) == SO_FAR_KEYS for w in r["windows"])
            and set(r["rec"]) == {"id", "label", "role", "dur_s", "n_win", "n_block", "n_valid", "n_block_valid", "check"}
            and set(r["map"]) == {"mode", "rings", "points", "self", "pairs"}
            and set(r["nearest"]) == {"normal", "t_s", "sample"} and set(r["level"]) == {"dbfs", "over_noise_db"}
            and r["verdict"]["kind"] in ("in", "out", "hold", "none", "locked") and jsonable(r))


def schema_and_json():
    E = ENG
    E.dial_pos = int(C.DIAL_DEFAULT)
    kinds = {}
    info = E.apply(None, [], [])
    SAMPLES["applied_s0"] = info
    kinds["s0"] = E.analyse("T_s0", "N7", N["N7"])
    info_f = E.apply(NOISE, [], takes_f(M_F, ("tick", "tone", "hiss", "loud", "faint")))
    SAMPLES["applied_faults"] = info_f
    kinds["faults"] = E.analyse("S_wobble", "F-wobble", M_F["wobble"], role="sample")
    info_d = E.apply(NOISE, takes_n(SIX[:3]), [])
    SAMPLES["applied_diff"] = info_d
    kinds["diff"] = E.analyse("T_hiss", "hiss", M_F["hiss"])
    info_b = E.apply(NOISE, [take_a()], [])
    SAMPLES["applied_base"] = info_b
    kinds["base_in"] = E.analyse("T_ok", "A later", A_OK)
    kinds["base_out"] = E.analyse("T_tick", "A tick", A_F["tick"])
    early = []
    for k in range(5):
        wi = E.window("T_live", A_F["hiss"][k * H:k * H + W], k, k * C.ANA_HOP_S)
        early.append((wi["provisional"], wi["take"]["provisional"]))
    SAMPLES["window"] = wi
    kinds["hold"] = E.analyse("T_short", "short", A_OK[:8 * SR])
    kinds["error"] = E.analyse("T_err", "broken", "this is not audio")
    info_r = E.apply(NOISE, takes_n(SIX), [])
    SAMPLES["applied_range"] = info_r
    kinds["range_in"] = E.analyse("T_n7", "N7", N["N7"])
    kinds["range_out"] = E.analyse("T_hiss", "hiss", M_F["hiss"])
    SAMPLES["variants"] = E.variants("T_n7", N["N7"])
    info_rs = E.apply(NOISE, takes_n(SIX), takes_f(M_F, ("tick", "loud", "tone", "faint")))
    SAMPLES["applied_range_samples"] = info_rs
    for name, r in kinds.items():
        SAMPLES[f"result_{name}"] = r
        check(f"schema + strict JSON: result '{name}' (verdict {r['verdict']['kind']})", result_ok(r),
              f"{len(json.dumps(r)) // 1024} kB")
    want = {"s0": "none", "faults": "locked", "diff": "none", "base_in": "in", "base_out": "out", "hold": "hold",
            "error": "hold", "range_in": "in", "range_out": "out"}
    check("every result kind has the verdict it stands for", {k: r["verdict"]["kind"] for k, r in kinds.items()} == want
          and kinds["hold"]["verdict"]["hold"] == "short" and kinds["error"]["verdict"]["hold"] == "error"
          and kinds["error"]["windows"] == [] and kinds["hold"]["rec"]["n_win"] == 0)
    for name in ("applied_s0", "applied_faults", "applied_diff", "applied_base", "applied_range", "applied_range_samples"):
        a = SAMPLES[name]
        check(f"schema + strict JSON: {name} (state {a['state']})",
              set(a) == APPLIED_KEYS and jsonable(a)
              and all(set(n) == TAKE_ROW_KEYS | {"motor_no", "dup_of"} for n in a["normals"])
              and all(set(s) == TAKE_ROW_KEYS | {"ring_in"} for s in a["samples"])
              and set(a["map"]) == {"mode", "rings", "points", "pairs"}
              and all(set(p) == {"id", "label", "role", "kind", "take_id", "t_s", "r", "deg", "dir", "x", "y"}
                      for p in a["map"]["points"]))
    check("schema + strict JSON: window info (live path)", set(wi) == WININFO_KEYS and jsonable(wi)
          and set(wi["scores"]) == {"emb", "band", "r_emb", "r_band", "axes", "T", "r", "thr", "top", "top_axis"}
          and set(wi["axes"]) == set(C.AXES) and all(set(v) == {"value", "z"} for v in wi["axes"].values())
          and set(wi["take"]) == {"n_win", "n_valid", "n_block_valid", "kind", "hold", "T", "r", "G_emb", "G_band", "r_emb",
                                  "r_band", "fixed", "top", "top_axis", "n_in", "n_out", "provisional", "ring_in"}
          and wi["kind"] == "out" and wi["take"]["kind"] == "out" and wi["take"]["n_win"] == 5
          and wi["idx"] == 4 and wi["t_s"] == 10.0)
    check("the live verdict is provisional until two windows without shared audio are in (20 s)",
          early == [(True, True)] * 4 + [(False, False)] and E.info()["verdict_from_s"] == 20.0, str(early))
    r15 = E.analyse("T_15", "15 s", A_OK[:15 * SR])
    check("... and so is the verdict of a finished take that is too short for that",
          r15["verdict"]["provisional"] is True and r15["rec"]["n_win"] == 3
          and kinds["base_in"]["verdict"]["provisional"] is False)
    E.apply(NOISE, [take_a()], [])
    w0 = E.window("T_live2", A_OK[:W], 0)
    check("live verdict from the first window on, marked provisional",
          w0["kind"] == "in" and w0["take"]["kind"] == "in" and w0["provisional"] is True and w0["take"]["n_win"] == 1
          and w0["scores"]["r"] == w0["take"]["r"])
    fin = E.finish("T_live2", "A later", A_OK[:W])
    check("... while the finished 10 s take is held ('few': one window is not enough)",
          fin["verdict"]["kind"] == "hold" and fin["verdict"]["hold"] == "few" and fin["windows"][0]["r"] == w0["scores"]["r"])
    v = SAMPLES["variants"]
    check("schema + strict JSON: variants", set(v) == {"take_id", "band", "windows", "r0", "r0_ring_in", "ladder", "reason"}
          and v["reason"] is None and jsonable(v)
          and all(set(l) == {"db", "r", "T", "kind", "hold", "ring_in", "G_emb", "G_band", "top", "top_axis", "deg",
                             "dir", "axes", "diff", "box", "disp"} for l in v["ladder"]))
    text = json.dumps(SAMPLES["result_range_out"]) + json.dumps(info_rs) + json.dumps(wi)
    check("no 'stored', 't0', 'seg_' or 'pre_s' field anywhere",
          not any(f'"{k}' in text for k in ("stored", "t0_", "seg_", "pre_s", "segs")))
    keep = E.apply(NOISE, takes_n(SIX), [])
    ref, r_old = E.ref, E.analyse("T_n7", "N7", N["N7"])["verdict"]["r"]
    bad = E.apply("noise?", [("x",)], None)
    check("apply() with broken input never raises: the previous reference stays in force and the info says so",
          bad["error"] == "apply_failed" and jsonable(bad) and {k: v for k, v in bad.items() if k != "error"} == keep
          and E.ref is ref and E.analyse("T_n7", "N7", N["N7"])["verdict"]["r"] == r_old, str(bad.get("error")))


def write_samples(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    names = ["applied_base", "applied_range", "applied_range_samples", "applied_faults", "window", "result_s0",
             "result_diff", "result_base_in", "result_base_out", "result_range_in", "result_range_out",
             "result_faults", "variants"]
    for n in names:
        (folder / f"{n}.json").write_text(json.dumps(SAMPLES[n], allow_nan=False, ensure_ascii=False, indent=1))
    print(f"wrote {len(names)} samples to {folder}", flush=True)


def main():
    try:
        for g in (timing_and_disk_cache, live_equals_offline, features_differ_between_motors, window_and_take_checks,
                  states_and_gates, thresholds_and_units, verdicts, comparable_sets, axes_layer, proposal_and_samples,
                  map_layer, difference_view, variants_ab_inject, live_display_misc, reference_traps, more_window_checks,
                  cache_is_verified, same_sound_anywhere, review_round2, review_round3, review_round4, review_round5, review_round6, review_round7,
                  review_round8, review_round9,
                  limits_and_odd_input,
                  samples_only, schema_and_json):
            print(f"── {g.__name__} ──", flush=True)
            group(g)
        if "--samples" in sys.argv:
            write_samples(sys.argv[sys.argv.index("--samples") + 1])
    finally:
        shutil.rmtree(CACHE, ignore_errors=True)
    print("── timing and key numbers ──")
    b = ENG.bench
    print(f"startup bench: band-61 + axes {b['window_ms']:.0f} ms per window, embedding "
          f"{'%.0f ms' % b['embed_ms'] if b['embed_ms'] is not None else 'off'}, live p95 {b['live_ms']:.1f} ms")
    for k, v in TIMES.items():
        if isinstance(v, dict):
            print(f"{k}: " + "  ".join(f"{a} {b}" for a, b in v.items()))
        else:
            print(f"{k}: {v:.3f}" + ("" if "ms" in k else " s"))
    n_fail = sum(1 for _n, ok in RESULTS if not ok)
    print(f"{len(RESULTS) - n_fail} of {len(RESULTS)} checks passed" + (f", {n_fail} FAILED" if n_fail else ""))
    for n, ok in RESULTS:
        if not ok:
            print(f"  FAILED: {n}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())

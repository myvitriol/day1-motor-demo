"""Dev fixtures for the web page: real engine outputs wrapped in the WebSocket messages of the v2 wire contract.

    python tests/web_fixtures/make_fixtures.py [name ...] [--out DIR]          (run from the repo root, in the venv)

Writes <name>.json next to this file (git-ignored). fixture.js replays one of them when the page is opened with
?fixture=<name>, so every screen state can be looked at without a server. Needs the generated examples
(web/assets/examples — tools/make_examples.py). With ECHO the numbers include the embedding; without it the engine
runs on the band distance alone and the files say so.

숫자는 전부 엔진(app/engine)이 합성 예시에서 낸 값이다 — 이 파일이 지어낸 값은 없다. 여기서 만드는 것은 그 값을 싣는
메시지 봉투(hello · setup · take · window · result · variants)뿐이고, 모양은 서버가 보내는 것과 같다.
녹음 하나마다 실시간 흐름도 같이 싣는다(live): 10 ms 표시 격자, 1초마다의 5축 값, 10초 단위마다의 window 메시지 —
fixture.js 가 실제처럼 흘려 '듣는 중 → 정리 → 결과' 를 되풀이해 볼 수 있다.
"""
import argparse
import importlib
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def load_app():
    """Import app.config / app.display / app.engine by file location (no sys.path change)."""
    spec = importlib.util.spec_from_file_location("app", REPO / "app" / "__init__.py",
                                                  submodule_search_locations=[str(REPO / "app")])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["app"] = mod
    spec.loader.exec_module(mod)
    return (importlib.import_module("app.config"), importlib.import_module("app.display"),
            importlib.import_module("app.engine"))


C, D, E_MOD = load_app()
SR = int(C.SR)
WIN = int(round(C.ANA_WIN_S * SR))
HOP = int(round(C.ANA_HOP_S * SR))
NOISE_ID = "R0001"
APPLIED_REV, SETUP_REV = 4, 12
NOTE = "page fixture: engine outputs on the synthetic examples, wrapped in the v2 messages"
MEMO = {"fault_tone": "삐 소리", "fault_tick": "탁탁거림", "fault_hiss": "", "fault_faint": "모름", "fault_loud": "크게 덜덜"}

_AUDIO, _MAN = {}, None


def manifest():
    global _MAN
    if _MAN is None:
        p = C.EXAMPLES_DIR / "examples.json"
        if not p.is_file():
            raise SystemExit("examples missing - run: python tools/make_examples.py")
        _MAN = json.loads(p.read_text(encoding="utf-8"))
    return _MAN


def item(ex):
    return next(it for it in manifest()["items"] if it["id"] == ex)


def audio(ex):
    if ex not in _AUDIO:
        import soundfile as sf
        x, sr = sf.read(str(C.EXAMPLES_DIR / (ex + ".wav")), dtype="float32")
        if sr != SR:
            raise SystemExit("example %s is not %d Hz" % (ex, SR))
        _AUDIO[ex] = x
    return _AUDIO[ex]


# ── takes ─────────────────────────────────────────────────────────
class Take:
    """One recording of the session: id · label · example it comes from · samples · motor key."""

    def __init__(self, rid, label, ex, role, x=None, motor="item"):
        self.id, self.label, self.ex, self.role = rid, label, ex, role
        self.x = audio(ex) if x is None else np.asarray(x, dtype=np.float32)
        m = item(ex).get("motor") if motor == "item" else motor
        self.motor = None if m is None else "ex:" + str(m)

    @property
    def dur_s(self):
        return round(len(self.x) / SR, 2)

    def tup(self):
        return (self.id, self.label, self.x, {"motor": self.motor, "role": self.role, "dur_s": self.dur_s})


def normals_of(*exs, start=2):
    """Reference takes with the server's labels: N1, N2, … per motor, N1-2 for another take of the same motor."""
    out, seen = [], {}
    for k, ex in enumerate(exs):
        ex, x = ex if isinstance(ex, tuple) else (ex, None)
        m = item(ex).get("motor")
        if m in seen:
            seen[m][1] += 1
            lab = "N%d-%d" % tuple(seen[m])
        else:
            seen[m] = [len(seen) + 1, 1]
            lab = "N%d" % seen[m][0]
        out.append(Take("R%04d" % (start + k), lab, ex, "normal", x=x))
    return out


def samples_of(*exs, start=20):
    return [Take("R%04d" % (start + k), "F%d" % (k + 1), ex, "fault") for k, ex in enumerate(exs)]


# ── message envelopes (as app/main.py and app/pipeline.py build them) ─────────────────────────────
def examples_payload():
    return [{"id": it["id"], "label": it["label"], "role": it["role"], "kind": it["kind"], "scene": it.get("scene"),
             "motor": it.get("motor"), "dur_s": it["dur_s"], "note": it.get("note")} for it in manifest()["items"]]


def hello_msg(eng, setup, counts):
    margins = {str(p): float(C.RANK_MARGIN[p]) for p in C.DIAL_POS}
    eng_info = {"name": eng.name, "version": eng.version}
    eng_info.update(eng.info() or {})
    return {"type": "hello", "build": "fixture", "sr": SR,
            "device": {"kind": "mic", "name": "USB Audio Interface", "sr": SR, "channels": 2, "index": 3},
            "inputs": [{"index": 3, "name": "USB Audio Interface", "channels": 2, "default": True, "hint": True},
                       {"index": 0, "name": "Built-in Microphone", "channels": 1, "default": False, "hint": False}],
            "sources": {"examples": examples_payload(), "library": []},
            "presets": list(C.PRESET_ORDER), "embedding": bool(eng.embedding), "engine": eng_info,
            "ana": {"win_s": float(C.ANA_WIN_S), "hop_s": float(C.ANA_HOP_S)},
            "takes": {"ref_s": C.REF_TAKE_S, "normal_s": C.NORMAL_TAKE_S, "inspect_s": C.INSPECT_TAKE_S,
                      "sample_s": C.SAMPLE_TAKE_S, "noise_s": C.NOISE_S, "min_s": C.TAKE_MIN_S, "max_s": C.TAKE_MAX_S},
            "disp": {"span_s": C.DISP_SPAN_S, "hop_s": C.DISP_HOP_S, "f_lo": C.DISP_FMIN, "f_hi": C.DISP_FMAX,
                     "rows": C.DISP_ROWS, "db_lo": C.DISP_DB_LO, "db_hi": C.DISP_DB_HI, "nfft": C.DISP_NFFT, "g": C.DISP_HOP},
            "dial": {"pos": 0, "margins": margins, "names": {str(k): v for k, v in C.DIAL_NAMES.items()}, "example": True},
            "ab": {"part_s": float(C.AB_PART_S), "repeat": int(C.AB_REPEAT)},
            "map_axis_deg": {k: float(v) for k, v in C.MAP_AXIS_DEG.items()},
            "paused": True, "rev": 3, "phase": "standby", "purpose": "inspect", "take": None,
            "setup": setup, "session": {"recs": [], "counts": counts, "session_rev": 10, "now_s": 600.0},
            "last_result": None, "last_variants": None}


def state_of(n_motor, n_block, n_fault):
    """The setup state from the counts (the same rule as app/session.py state_of)."""
    if n_motor <= 0:
        return "faults" if n_fault else "s0"
    if n_motor == 1:
        return "base" if n_block >= C.BASE_MIN_BLOCKS else "diff"
    return "range" if n_motor >= C.N_FOR_VERDICT else "diff"


def setup_msg(info, normals, faults, noise_info):
    """setup snapshot (app/session.py setup_snapshot): the draft equals the applied reference, nothing edited since."""
    rows = {r["id"]: r for r in list(info["normals"]) + list(info["samples"])}

    def row(t):
        d = rows[t.id]
        return {"id": t.id, "label": t.label, "motor": t.motor, "dur_s": t.dur_s, "n_win": d["n_win"], "n_valid": d["n_valid"],
                "n_block": d["n_block"], "n_block_valid": d["n_block_valid"], "check": d["check"], "applied": True,
                "used": d.get("used"), "dup_of": d.get("dup_of"), "reason": d.get("reason"), "r": d.get("r"),
                "memo": MEMO.get(t.ex, "") if t.role == "fault" else ""}
    nrows, frows = [row(t) for t in normals], [row(t) for t in faults]
    nz = {"done": noise_info is not None, "id": NOISE_ID if noise_info else None, "dur_s": C.NOISE_S if noise_info else None}
    for k in ("level_db", "profile", "peaks", "ok", "flags"):
        nz[k] = noise_info.get(k) if noise_info else None
    order = []
    for k in range(max(len(nrows), len(frows))):
        order += (["normal"] if k < len(nrows) else []) + (["fault"] if k < len(frows) else [])
    ok = [r for r in nrows if (r["check"] or {}).get("ok") is not False]
    nm, nb = len({r["motor"] or r["id"] for r in ok}), sum(r["n_block_valid"] for r in ok)
    nf = sum((r["check"] or {}).get("ok") is not False for r in frows)
    state = state_of(nm, nb, nf)
    scene = {"base": "S", "range": "M"}.get(state)
    ref = state in ("base", "range")
    applied = {k: v for k, v in info.items() if k not in ("samples", "proposal")}
    applied["faults"] = info["samples"]
    if isinstance(applied.get("noise"), dict):
        applied["noise"] = dict(applied["noise"], id=NOISE_ID)
    return {"type": "setup", "setup_rev": SETUP_REV, "applied_rev": APPLIED_REV, "dirty": False, "busy": None,
            "state": info["state"], "scene": info["scene"], "noise": nz, "normals": nrows, "faults": frows, "order": order,
            "unlocked": {"observe": True, "base": state == "base", "diff": state == "diff", "range": state == "range",
                         "samples": nf >= 1, "sensitivity": ref and nf == 0},
            "proposal": info["proposal"],
            "draft": {"state": state, "scene": scene, "n_motor": nm, "n_block": nb, "n_fault": nf},
            "applied": applied}


def result_msg(res, purpose="inspect"):
    rid = res["rec"]["id"]
    ref = res["nearest"]["normal"] or res["nearest"]["sample"]
    ab = "/rec/%s/ab.wav?ref=%s" % (rid, ref) if ref and ref != rid else None
    box = res["box"]
    out = {"type": "result", "rev": 4, "setup_rev": SETUP_REV, "applied_rev": APPLIED_REV, "session_rev": 11,
           "purpose": purpose, "audio": "/rec/%s.wav" % rid, "ab": ab,
           "ab_band": "%s&lo=%s&hi=%s" % (ab, box["f_lo"], box["f_hi"]) if (ab and box) else None}
    out.update(res)
    return out


def live_block(eng, tk):
    """What the server would have streamed while this take was recorded."""
    x = tk.x
    nf = max(1, (len(x) - C.DISP_NFFT) // C.DISP_HOP + 1)
    spec = D.pack_spec(D.spec_rows(x))
    n_win = max(0, (len(x) - WIN) // HOP + 1)
    meta = {"motor": tk.motor, "role": tk.role}
    wins = []
    for k in range(n_win):
        w = eng.window(tk.id + "_live", x[k * HOP:k * HOP + WIN], k, k * C.ANA_HOP_S, role=tk.role, meta=meta)
        w.update(type="window", take_id=tk.id, purpose="inspect", n_win=k + 1)
        wins.append(w)
    axes = []
    for s in range(1, int(len(x) / SR) + 1):
        a = eng.live(x[(s - 1) * SR:s * SR])
        axes.append({"type": "axes", "t_s": s, "values": a["values"], "valid": a["valid"], "z": a["z"]})
    return {"take_id": tk.id, "label": tk.label, "dur_s": tk.dur_s, "target_s": tk.dur_s,
            "disp": {"env": D.env_frames(x, nf), "spec": spec["b64"], "cols": spec["cols"], "rows": spec["rows"],
                     "hop_s": C.DISP_HOP_S},
            "windows": wins, "axes": axes}


def rec_body(eng, tk):
    """GET /rec/{id}: display bundle + the five axes of that recording against the applied reference."""
    r = eng.analyse(tk.id, tk.label, tk.x, role=tk.role, meta={"motor": tk.motor, "role": tk.role})
    return {"id": tk.id, "label": tk.label, "role": tk.role, "dur_s": tk.dur_s, "check": r["rec"]["check"],
            "disp": r["disp"], "axes": r["axes"], "verdict": r["verdict"], "state": r["state"], "applied_rev": APPLIED_REV,
            "pass": [(w.get("check") or {}).get("ok") is not False for w in r.get("windows") or []]}


# ── scenes ────────────────────────────────────────────────────────
def level_bump(x, t0, t1, db):
    """The same take with its level raised between t0 and t1 seconds (an unsteady stretch)."""
    g = np.ones(len(x), dtype=np.float32)
    g[int(t0 * SR):int(t1 * SR)] = 10 ** (db / 20)
    k = np.ones(int(0.05 * SR), dtype=np.float32)
    return x * np.convolve(g, k / k.sum(), mode="same").astype(np.float32)


def level_ramp(x, db):
    return x * (10 ** (np.linspace(-db, 0.0, len(x)) / 20)).astype(np.float32)


def gain(x, db):
    return (x * 10 ** (db / 20)).astype(np.float32)


def even(x, dur_s, seed=77):
    """A reference with no variation at all: a 7 s loop of the take plus a trace of new noise (a bare loop is one and the same
    sound to the engine and counts as a single 10 s unit)."""
    n, k = int(dur_s * SR), 7 * SR + 17
    return (np.tile(x[:k], n // k + 1)[:n] + 1e-5 * np.random.default_rng(seed).standard_normal(n)).astype(np.float32)


def other_sound(x, t0, t1, db):
    """The same take with a band of noise (2-6 kHz) added between t0 and t1 seconds: someone else's machine ran then."""
    y, a, b = np.array(x, dtype=np.float32), int(t0 * SR), int(t1 * SR)
    z = np.fft.rfft(np.random.default_rng(7).standard_normal(b - a))
    f = np.fft.rfftfreq(b - a, 1.0 / SR)
    z[(f < 2000) | (f > 6000)] = 0
    n = np.fft.irfft(z, b - a)
    y[a:b] += (n / np.sqrt(np.mean(n ** 2)) * np.sqrt(np.mean(y[a:b] ** 2)) * 10 ** (db / 20)).astype(np.float32)
    return y


def scenes():
    """name -> (embedding wanted, reference examples, sample examples, inspected take | None, variants wanted)."""
    six = ["normal_%02d" % i for i in range(1, 7)]
    later = audio("motorA_later")
    flat = even(audio("motorA_ref"), 60.0)
    flat30 = even(audio("normal_01"), 30.0, 100)
    four = ("fault_tick", "fault_loud", "fault_tone", "fault_faint")
    five = ("fault_tone", "fault_tick", "fault_hiss", "fault_faint", "fault_loud")

    def m(ex, x=None, n=1, motor="item"):
        return Take("R%04d" % (40 + n), "M%02d" % n, ex, "test", x=x, motor=motor)

    return {
        "s0": (True, [], (), m("normal_07"), False),
        "diff": (True, six[:3], (), m("fault_tone"), False),
        "diff_one": (True, six[:1], (), m("normal_07"), False),
        # four reference units are enough for a band on the five axes, but not yet for a verdict
        "diff_four": (True, six[:4], (), m("fault_tone"), False),
        "diff_45": (True, [("motorA_ref", audio("motorA_ref")[:int(45 * SR)])], (), m("motorA_wobble", motor=None), False),
        "base_in": (True, ["motorA_ref"], (), m("motorA_later", motor=None), True),
        "base_out": (True, ["motorA_ref"], (), m("motorA_tick", motor=None), True),
        "base_near": (True, ["motorA_ref"], (), m("motorA_wobble", motor=None), True),
        "base_two": (True, ["motorA_ref", "motorA_later"], (), m("motorA_tone", motor=None), True),
        "base_samples": (True, ["motorA_ref"], ("motorA_tick", "motorA_faint"), m("motorA_hiss", motor=None), False),
        "base_flagged": (True, ["motorA_ref"], (), m("motorA_later", level_bump(later, 12.0, 14.5, 9.0), motor=None), True),
        "base_hold": (True, ["motorA_ref"], (), m("motorA_later", level_ramp(later, 18.0), motor=None), False),
        # a hold in the other states: not one usable unit, so r, T, every axis value and the nearest reference are empty
        "range_hold": (True, six, (), m("normal_08", level_ramp(audio("normal_08"), 18.0)), False),
        "range_samples_hold": (True, six, four, m("fault_hiss", level_ramp(audio("fault_hiss"), 18.0)), False),
        "diff_hold": (True, six[:3], (), m("fault_tone", level_ramp(audio("fault_tone"), 18.0)), False),
        "faults_hold": (True, [], five, m("fault_wobble", level_ramp(audio("fault_wobble"), 18.0)), False),
        "s0_hold": (True, [], (), m("normal_07", level_ramp(audio("normal_07"), 18.0)), False),
        "base_long": (True, ["motorA_ref"], (), m("motorA_later", np.concatenate([later] * 4), motor=None), False),
        "base_noemb": (False, ["motorA_ref"], (), m("motorA_tone", motor=None), True),
        "base_outlier": (True, [("motorA_ref", other_sound(audio("motorA_ref"), 30.0, 40.0, 3.0))], (), m("motorA_later", motor=None), True),
        # a very even reference: no unit reaches the fixed minimum of the threshold, so r counts in that width and
        # verdict.far_ref is null (the page must not say "times the farthest reference")
        "base_even": (False, [("motorA_ref", flat)], (), m("motorA_later", gain(flat[:30 * SR], 0.6), motor=None), True),
        "base_even_in": (False, [("motorA_ref", flat)], (), m("motorA_later", gain(flat[:30 * SR], 0.33), motor=None), True),
        "base_even_emb": (True, [("motorA_ref", flat)], (), m("motorA_later", gain(flat[:30 * SR], 0.6), motor=None), True),
        "range_even": (False, [(ex, even(audio("normal_01"), 30.0, k)) for k, ex in enumerate(six)], (),
                       m("normal_07", gain(flat30, 0.6)), True),
        "base_short": (True, ["motorA_ref"], (), m("motorA_tone", audio("motorA_tone")[:int(15 * SR)], motor=None), True),
        "base_self": (True, ["motorA_ref"], (), m("motorA_ref", motor="item"), False),
        "range_in": (True, six, (), m("normal_07"), True),
        "range_out": (True, six, (), m("fault_tone"), True),
        "range_far": (True, six, (), m("fault_tick"), True),
        "range_axis": (True, six, (), m("fault_wobble"), True),
        "range_outlier": (True, six[:5] + ["fault_loud"], (), m("normal_07"), True),
        "range_samples": (True, six, four, m("fault_hiss"), False),
        "range_samples_in": (True, six, four, m("normal_08"), False),
        "faults": (True, [], five, m("fault_wobble"), False),
        "faults_two": (True, [], five[:2], m("fault_hiss"), False),
        "faults_one": (True, [], five[:1], m("fault_hiss"), False),
        # the record screen (?view=log): the session already holds earlier inspections - ledgers() - and the shown take is the newest
        "range_log": (True, six, (), m("fault_tick", n=7), True),
        "base_log": (True, ["motorA_ref"], (), m("motorA_tone", n=3, motor=None), True),
        "s0_log": (True, [], (), m("fault_tone", n=2), False),
    }


def ledgers():
    """name -> earlier inspections of the session, oldest first: (example, samples | None, measured under the applied reference).
    False = measured before the reference changed: the ledger row then carries no verdict, as session.summary() writes it
    (GET /rec/{id} measures it again under the applied reference when the row is opened)."""
    return {
        "range_log": [("normal_07", None, False), ("fault_tone", None, True), ("normal_08", None, True), ("fault_hiss", None, True),
                      ("normal_08", level_ramp(audio("normal_08"), 18.0), True),            # held: not one usable unit
                      ("normal_07", level_bump(audio("normal_07"), 12.0, 14.5, 9.0), True)],  # some units left out
        "base_log": [("motorA_later", None, True), ("motorA_tick", None, True)],
        "s0_log": [("normal_07", None, True)],
    }


def ledger_rows(eng, name, recs):
    """The session ledger of a record-screen fixture (hello.session.recs, as session.summary() writes a row) + the
    GET /rec/{id} body of each recording."""
    rows = []
    for k, (ex, x, cur) in enumerate(ledgers().get(name, [])):
        tk = Take("R%04d" % (30 + k), "M%02d" % (k + 1), ex, "test", x=x, motor=None if ex.startswith("motorA") else "item")
        body = rec_body(eng, tk)
        recs[tk.id] = body
        vd = body["verdict"] or {}
        rows.append({"id": tk.id, "label": tk.label, "role": "test", "motor": tk.motor, "dur_s": tk.dur_s,
                     "n_win": max(0, (len(tk.x) - WIN) // HOP + 1), "n_block": len(tk.x) // WIN, "trigger": "manual",
                     "check": body["check"], "memo": "", "t_s": 95.0 + 83.0 * k,
                     "applied_rev": APPLIED_REV if cur else APPLIED_REV - 1,
                     "verdict": vd.get("kind") if cur else None, "r": vd.get("r") if cur else None})
    return rows


def build(name, spec, engines, out):
    want_emb, ref_ex, smp_ex, tk, want_var = spec
    t0 = time.time()
    eng = engines(want_emb)
    noise = audio("room_noise")
    normals, faults = normals_of(*ref_ex), samples_of(*smp_ex)
    info = eng.apply(noise, [t.tup() for t in normals], [t.tup() for t in faults])
    if info.get("error"):
        raise SystemExit("%s: apply failed" % name)
    live = live_block(eng, tk)
    res = eng.finish(tk.id, tk.label, tk.x, role="test", meta={"motor": tk.motor, "role": "test"})
    sp = setup_msg(info, normals, faults, eng.noise_info(noise))
    n_setup = len(normals) + len(faults)
    msgs = [hello_msg(eng, sp, {"setup": n_setup, "inspect": 1, "total": n_setup + 1}), sp, result_msg(res)]
    if want_var:
        v = eng.variants(tk.id, tk.x)
        msgs.append(dict(v, type="variants", setup_rev=SETUP_REV, applied_rev=APPLIED_REV))
    recs = {}
    by_id = {t.id: t for t in normals + faults}
    for rid in (res["nearest"]["normal"], res["nearest"]["sample"]):
        if rid in by_id and rid not in recs:
            recs[rid] = rec_body(eng, by_id[rid])
    rows = ledger_rows(eng, name, recs)
    if rows:                                    # the record screen opens the shown take too
        recs[tk.id] = rec_body(eng, tk)
        msgs[0]["session"]["recs"] = rows
        msgs[0]["session"]["counts"] = {"setup": n_setup, "inspect": len(rows) + 1, "total": n_setup + len(rows) + 1}
    body = {"name": name, "note": NOTE, "messages": msgs, "recs": recs, "live": live}
    p = out / (name + ".json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    vd = res["verdict"]
    print("wrote %-22s %5d kB  state %-6s verdict %-6s r %-7s hold %-8s axes out %s  (%.1f s)" % (
        p.name, p.stat().st_size // 1024, res["state"], vd["kind"], vd["r"], vd["hold"],
        "+".join(a["key"] for a in res["axes"] if a["out"]) or "-", time.time() - t0), flush=True)


def main():
    ap = argparse.ArgumentParser("make_fixtures")
    ap.add_argument("names", nargs="*", help="fixtures to write (default: all)")
    ap.add_argument("--out", default=str(HERE), help="folder to write into (default: next to this script)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cache = {}

    def engines(want_emb):
        if want_emb not in cache:
            cfg = C
            if not want_emb:
                import types
                cfg = types.SimpleNamespace(**{k: getattr(C, k) for k in dir(C) if not k.startswith("__")})
                cfg.EMB_ENABLE = False
            cache[want_emb] = E_MOD.Engine(cfg, bench=False)
        return cache[want_emb]

    todo = scenes()
    bad = [n for n in a.names if n not in todo]
    if bad:
        raise SystemExit("unknown fixture %s - known: %s" % (", ".join(bad), ", ".join(todo)))
    for name, spec in todo.items():
        if not a.names or name in a.names:
            build(name, spec, engines, out)
    print("done")


if __name__ == "__main__":
    main()

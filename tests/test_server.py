"""Backend checks (v2).   Run from the repo root:   python tests/test_server.py      exit 0 = every check passed.

  (no option)      everything, under three minutes (one take runs in real time), a minute more with an empty .cache
  --fast           only the pipeline part: no server, no real engine, about half a minute
  --server         only the server part
  <group> ...      only these groups (the names after '--' in the output)

Pipeline part: Pipeline + Session + WindowSlicer with the instant stub engine (tests/stub_engine.py), fed by a fake
microphone the test pushes sound into, or by a file source that runs faster than real time.
Server part: the real server in its own process, driven over WebSocket and HTTP like the page does it. Server 1 is
`run.py` itself in real time with the real engine (one take, SIGTERM). Server 2 is the same app started by this file
(--serve, internal) with the file source running PACE times faster, so that many takes fit into a minute. Server 3
(--serve --stub) has a simulated microphone and the stub engine without an embedding: recording a setup, switching inputs.
Server 4 is server 3 with --save-dir on a slow disk. Server 5 is server 3 where two races always end the worst way (_worst_case).
Server 6 is server 3 with inputs that cannot start (FragileMic: after input 1 the old input cannot come back either, after input 2 it comes
back and takes 0.6 s to be in place) and input switches that take 0.4 s. Server 7 is server 5 with a memory limit of 95 s, where the details of a
recording wait up to 4 s for a new reference - and once more where that answer is an engine failure. The server of server_one_step (server 3
with a recordings folder) opens a file of that folder only after 1.5 s.
Ports: the first free one of 19300-19319. One English line per check.
"""
import contextlib
import importlib
import importlib.util
import io
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
PACE = 10.0                                     # server 2: file seconds per second


def _load(name, path, package=False):
    """Import by file path - sys.path stays as it is (a script run puts tests/ first on it)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=[str(path.parent)] if package else None)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_load("app", ROOT / "app" / "__init__.py", package=True)
C = importlib.import_module("app.config")
SR = int(C.SR)
W, H = int(C.ANA_WIN_S * SR), int(C.ANA_HOP_S * SR)
RESULTS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail != "" and (not ok or len(str(detail)) < 160) else ""),
          flush=True)
    return ok


def group(fn):
    print(f"-- {fn.__name__} --", flush=True)
    t = time.time()
    try:
        fn()
    except Exception as e:
        traceback.print_exc()
        check(f"{fn.__name__} ran to the end", False, f"{type(e).__name__}: {e}")
    print(f"   ({time.time() - t:.1f} s)", flush=True)


def is_(ty, **kw):
    return lambda m: m.get("type") == ty and all(m.get(k) == v for k, v in kw.items())


class Inbox:
    """Messages in arrival order. wait() looks from a mark on and returns (index, message) or (None, None)."""

    def __init__(self):
        self.msgs, self.cv = [], threading.Condition()

    def add(self, m):
        with self.cv:
            self.msgs.append(m)
            self.cv.notify_all()

    def mark(self):
        with self.cv:
            return len(self.msgs)

    def wait(self, pred, since=0, timeout=10.0):
        t_end, i = time.time() + timeout, since
        with self.cv:
            while True:
                while i < len(self.msgs):
                    if pred(self.msgs[i]):
                        return i, self.msgs[i]
                    i += 1
                left = t_end - time.time()
                if left <= 0:
                    return None, None
                self.cv.wait(min(left, 0.2))

    def since(self, i, *types):
        with self.cv:
            return [m for m in self.msgs[i:] if not types or m.get("type") in types]


def _no_const(x):
    raise ValueError(f"{x} is not JSON")


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# pipeline part (stub engine)
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
class FakeMic:
    """A microphone that hears exactly what the test pushes."""

    def __init__(self, ring):
        self.ring, self.eof, self.alive = ring, threading.Event(), True
        self.heard = []                          # every pushed sample, so a take can be compared with it

    def info(self):
        return {"kind": "mic", "name": "fake mic", "sr": SR, "channels": 1, "index": 0}

    def start(self):
        pass

    def stop(self):
        pass

    def is_alive(self):
        return self.alive

    def push(self, seconds, level_db=-20.0, seed=1, pause=0.001):
        x = (np.random.default_rng(seed).standard_normal(int(round(seconds * SR))) * 10 ** (level_db / 20)).astype(np.float32)
        x = np.clip(x, -0.99, 0.99)
        for i in range(0, len(x), SR // 10):
            self.ring.write(x[i:i + SR // 10])
            time.sleep(pause)
        self.heard.append(x)
        return x


class GateFile(FakeMic):
    """A file that writes only when the test plays it, and only while its gate is open (the pipeline closes the gate at a stop and at the end,
    and opens it again to let a stopped take reach its tenth second)."""
    sr_orig = end_abs = None

    def __init__(self, ring, data):
        super().__init__(ring)
        self.data, self.i, self.open = data, 0, False

    def info(self):
        return {"kind": "file", "src": "file", "id": "0", "label": "FILE"}

    def begin(self):
        self.i, self.open = 0, True
        return self.ring.write_idx

    def gate(self, run):
        self.open = bool(run)

    def play(self, seconds):
        for _ in range(round(seconds / 0.05)):
            if self.open:
                self.ring.write(self.data[self.i:self.i + 2400])
                self.i += 2400


class Rig(Inbox):
    """One pipeline without a server. Every message goes through the server's own strict JSON writer."""

    def __init__(self, engine=None, library=None):
        super().__init__()
        self.main, self.audio = importlib.import_module("app.main"), importlib.import_module("app.audio")
        stub = _load("stub_engine_v2", ROOT / "tests" / "stub_engine.py")
        self.eng = engine or stub.StubEngine()
        self.ring = importlib.import_module("app.pipeline").TimedRing(int(C.RING_S * SR))
        self.session = importlib.import_module("app.session").Session(library_dir=library)
        self.q = queue.Queue(maxsize=C.QUEUE_MAX)
        self.ctrl = importlib.import_module("app.pipeline").Pipeline(self.ring, self.q, self.eng, self.session, self._emit)
        self.mic = self.src = FakeMic(self.ring)
        self.ctrl.src = self.mic
        self.slicer = self.audio.WindowSlicer(self.ring, self.q, self.mic.eof, on_error=self.ctrl.fail)
        self.ctrl.slicer = self.slicer
        self.slicer.start()
        self.ctrl.start()

    def _emit(self, m, to=None):
        self.add(dict(json.loads(self.main.dumps(m), parse_constant=_no_const), **({} if to is None else {"_to": to})))

    def file(self, kind, sid, pace=60.0):
        """Select a file like the server does: the old input is dropped first, the new one waits for start_take()."""
        src = self.main.make_file_source(self.ring, self.session, (kind, sid), self.ctrl.fail)
        src.pace = pace
        self.slicer.src_eof = src.eof
        self.src.stop()
        self.ctrl.req_source_switch()
        src.start()
        self.ctrl.src = self.src = src
        self.ctrl.clear_result()
        return src

    def record(self, purpose, seconds, level_db=-20.0, seed=1, same_as=None, extra=0.6):
        """One microphone take to its end -> (take id, samples from its start, mark before it)."""
        n = self.mark()
        why = self.ctrl.start_take(purpose, same_as)
        if why:
            raise RuntimeError(f"take refused: {why}")
        _, m = self.wait(is_("take", event="start"), n)
        x = self.mic.push(seconds + extra, level_db, seed)
        done = is_("result") if purpose != "noise" else (lambda k: k["type"] == "paused")
        self.wait(done, n, 20)
        return m["take_id"], x, n

    def base(self, level_db=-20.0):
        """One 60 s reference take, applied."""
        rid, _, _ = self.record("normal", C.REF_TAKE_S, level_db, seed=11)
        self.apply()
        return rid

    def apply(self):
        n = self.mark()
        self.ctrl.req("setup", {"action": "apply"})
        i, m = self.wait(lambda k: k["type"] == "setup" and k["busy"] is None, n, 20)
        return m

    def setup(self, **m):
        n = self.mark()
        self.ctrl.req("setup", m)
        return self.wait(lambda k: k["type"] == "setup" and k["busy"] is None, n, 20)[1]

    def errors(self, since=0):
        return [m["code"] for m in self.since(since, "error") if m["code"] != "audio_warn"]

    def close(self):
        self.ctrl.stop()
        self.src.stop()
        self.slicer.stop()


def take_order_ok(msgs, tid):
    """Every window of the take in order, before its result, and n_win counting up."""
    wins = [(i, m) for i, m in enumerate(msgs) if m["type"] == "window" and m["take_id"] == tid]
    res = [i for i, m in enumerate(msgs) if m["type"] == "result" and m["rec"]["id"] == tid]
    return ([m["idx"] for _, m in wins] == list(range(len(wins))) and [m["n_win"] for _, m in wins] == list(range(1, len(wins) + 1))
            and (not res or not wins or wins[-1][0] < res[0])), len(wins), len(res)


def mic_reference_and_inspection():
    r = Rig()
    s0 = r.ctrl.hello_state()
    check("a microphone also starts paused in standby", s0["paused"] and s0["phase"] == "standby" and s0["take"] is None)
    rid, x, n = r.record("normal", 60, seed=3)
    _, start = r.wait(is_("take", event="start"), n)
    _, done = r.wait(is_("take", event="done"), n)
    _, res = r.wait(is_("result"), n)
    ok, n_w, n_r = take_order_ok(r.since(n), rid)
    check("first normal take runs to 60 s", start["target_s"] == 60.0 and start["label"] == "N1" and start["trigger"] == "button"
          and done["dur_s"] == 60.0 and done["reason"] == "end", done)
    check("21 windows in order, then the result", ok and n_w == 21 and n_r == 1, (n_w, n_r))
    check("the take holds the samples from its start", np.array_equal(r.session.get(rid).audio, x[:60 * SR]))
    check("result of a setup take", res["purpose"] == "normal" and res["state"] == "s0" and res["verdict"]["kind"] == "none"
          and res["ab"] is None and res["audio"] == f"/rec/{rid}.wav")
    check("paused in result after it", r.ctrl.paused and r.ctrl.phase == "result")
    st = r.ctrl.setup_msg()
    row = st["normals"][0]
    check("draft counts it, applied does not yet", st["draft"] == {"state": "base", "scene": "S", "n_motor": 1, "n_block": 6, "n_fault": 0}
          and st["dirty"] and st["state"] == "s0" and not row["applied"] and row["used"] is None, st["draft"])
    check("row carries the usable counts", (row["n_win"], row["n_valid"], row["n_block"], row["n_block_valid"]) == (21, 21, 6, 6), row)
    n = r.mark()
    st = r.apply()
    _, rj = r.wait(is_("result"), n)
    check("apply: base, clean, row used", st["state"] == "base" and st["scene"] == "S" and not st["dirty"] and st["applied_rev"] == 1
          and st["normals"][0]["used"] and st["normals"][0]["r"] is not None and st["applied"]["thr"] is not None)
    check("the shown take is judged again after an apply", rj and rj["rejudged"] and rj["applied_rev"] == 1
          and rj["verdict"]["unit_based"] and rj["verdict"]["kind"] == "in")
    tid, _, n = r.record("inspect", C.INSPECT_TAKE_S, -20.2, seed=5)
    _, res = r.wait(is_("result"), n)
    _, var = r.wait(is_("variants"), n, 5)
    check("same level -> in, label M01", res["verdict"]["kind"] == "in" and res["rec"]["label"] == "M01" and res["rec"]["role"] == "test", res["verdict"])
    check("compare with the reference take", res["ab"] == f"/rec/{tid}/ab.wav?ref={rid}&tb=4.00" and res["nearest"]["normal"] == rid, res["ab"])
    check("sensitivity ladder follows", var and var["take_id"] == tid and [d["db"] for d in var["ladder"]] == list(C.INJECT_DB)
          and [d["kind"] for d in var["ladder"]] == ["out"] * 3)
    _, w0 = r.wait(is_("window", take_id=tid), n)
    check("window message", w0["purpose"] == "inspect" and w0["label"] == "M01" and w0["applied_rev"] == 1 and w0["take"]["n_win"] == 1
          and "r_emb" in w0["scores"], sorted(w0))
    _, _, n = r.record("inspect", C.INSPECT_TAKE_S, -12.0, seed=6)
    check("8 dB louder -> out", r.wait(is_("result"), n)[1]["verdict"]["kind"] == "out")
    check("counts", r.ctrl.status()["counts"] == {"setup": 1, "inspect": 2, "total": 3}, r.ctrl.status()["counts"])
    names = {t for _, _, t, _ in r.eng.calls}
    check("one engine thread only", names == {"engine_0"}, names)
    check("no error message", r.errors() == [], r.errors())
    r.close()


def stop_and_cancel():
    r = Rig()
    r.base()
    n = r.mark()
    r.ctrl.start_take("inspect")
    _, m = r.wait(is_("take", event="start"), n)
    x = r.mic.push(13.3, seed=7)
    r.wait(is_("window", take_id=m["take_id"], idx=1), n)
    check("stop answers at once", r.ctrl.pause_now() and r.ctrl.paused and r.ctrl.phase in ("finishing", "result"))
    _, res = r.wait(is_("result"), n)
    rec = r.session.get(m["take_id"])
    check("stop after 13 s keeps the take", res and res["rec"]["n_win"] == 2 and np.array_equal(rec.audio, x)
          and r.wait(is_("take", event="done"), n)[1]["reason"] == "stop", res and res["rec"])
    check("a second stop changes nothing", r.ctrl.pause_now() is False)
    n, c0 = r.mark(), r.session.counts()
    r.ctrl.start_take("inspect")
    r.mic.push(8.0, seed=8)
    r.ctrl.pause_now()
    _, sh = r.wait(is_("take", event="short"), n)
    time.sleep(0.5)
    check("stop before 10 s drops it", sh and 7.9 <= sh["dur_s"] <= 8.1 and not r.since(n, "result", "window") and r.session.counts() == c0
          and r.ctrl.phase == "result" and r.ctrl.paused)                  # the result before it is on screen again
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.mic.push(16.0, seed=9)
    r.wait(is_("window", idx=1), n)
    check("cancel reports a take", r.ctrl.cancel_now("user") and not r.ctrl.cancel_now("user"))
    i, cm = r.wait(is_("take", event="cancel"), n)
    r.mic.push(20.0, seed=9)
    time.sleep(0.5)
    check("nothing of a cancelled take comes later", cm["reason"] == "user" and cm["stage"] == "listening"
          and not r.since(i, "window", "result") and r.ctrl.phase == "result", [m["type"] for m in r.since(i)])
    r.eng.delay["finish"] = 0.6
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.mic.push(30.5, seed=10)
    r.wait(is_("take", event="done"), n)
    check("finishing: a new start is refused", r.ctrl.phase == "finishing" and (r.ctrl.start_take("inspect") or [None])[0] == "busy")
    r.ctrl.cancel_now("user")
    i, cm = r.wait(is_("take", event="cancel"), n)
    time.sleep(0.9)
    check("cancel while finishing: no result", cm["stage"] == "finishing" and not r.since(i, "result"))
    r.eng.delay.clear()
    _, _, n = r.record("inspect", 30, seed=12)
    check("the next take works", r.wait(is_("result"), n)[1] is not None)
    check("no error message", r.errors() == [], r.errors())
    r.close()


def setup_recordings():
    r = Rig()
    _, x, n = r.record("noise", C.NOISE_S, -60.0, seed=20)
    st = r.ctrl.setup_msg()
    check("room noise take", st["noise"]["done"] and st["noise"]["ok"] and st["noise"]["dur_s"] == 10.0 and not r.since(n, "result", "window")
          and r.ctrl.phase == "standby" and r.ctrl.paused, st["noise"])
    a, _, n = r.record("normal", 60, seed=21)
    b, _, n = r.record("normal", 30, seed=22, same_as=a)
    _, s = r.wait(is_("take", event="start"), n)
    st = r.ctrl.setup_msg()
    check("one more take of the same motor", s["label"] == "N1-2" and s["target_s"] == 30.0 and st["draft"]["n_motor"] == 1
          and st["draft"]["n_block"] == 9 and st["normals"][0]["motor"] == st["normals"][1]["motor"], st["draft"])
    check("same_as of nothing is refused", (r.ctrl.start_take("normal", "R9999") or [None])[0] == "not_found" and r.ctrl.paused)
    ids = [a, b]
    for k in range(4):
        ids.append(r.record("normal", 30, -20.0 - 0.1 * k, seed=30 + k)[0])
    st = r.ctrl.setup_msg()
    check("five motors, six takes", [d["label"] for d in st["normals"]] == ["N1", "N1-2", "N2", "N3", "N4", "N5"]
          and st["draft"]["n_motor"] == 5 and st["draft"]["state"] == "range" and st["unlocked"]["range"], st["draft"])
    f, _, _ = r.record("fault", C.SAMPLE_TAKE_S, -10.0, seed=40)
    st = r.ctrl.setup_msg()
    check("a fault sample", st["faults"][0]["label"] == "F1" and st["unlocked"]["samples"] and not st["unlocked"]["sensitivity"])
    st = r.setup(action="meta", id=f, memo="  grinding at start  ")
    check("memo", st["faults"][0]["memo"].strip() == "grinding at start", st["faults"][0]["memo"])
    st = r.apply()
    ap = st["applied"]
    check("applied: several motors + samples", st["state"] == "range" and ap["scene"] == "M" and ap["n_motor"] == 5 and ap["n_take"] == 6
          and ap["has_samples"] and len(ap["faults"]) == 1 and st["proposal"]["pos"] == 0 and "outlier" in ap and ap["noise"]["id"], ap["n_motor"])
    r.eng.delay["apply"] = 0.5
    n = r.mark()
    r.ctrl.req("setup", {"action": "apply"})
    r.wait(lambda m: m["type"] == "setup" and m["busy"] == "apply", n)
    r.ctrl.req("setup", {"action": "delete", "id": f})
    r.wait(is_("error", code="busy"), n)
    check("no delete while applying", r.wait(is_("error", code="busy"), n)[1] is not None and r.session.get(f) is not None)
    r.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["applied_rev"] == st["applied_rev"] + 1, n)
    r.eng.delay.clear()
    st = r.setup(action="delete", id=ids[2])
    check("delete leaves the applied set alone", len(st["normals"]) == 5 and st["dirty"] and len(st["applied"]["normals"]) == 6 and st["state"] == "range"
          and st["draft"]["n_motor"] == 4 and st["draft"]["state"] == "diff", st["draft"])
    r.record("normal", 30, seed=50)
    check("a deleted number is not used again", r.ctrl.setup_msg()["normals"][-1]["label"] == "N6", r.ctrl.setup_msg()["normals"][-1]["label"])
    st = r.setup(action="reset")
    check("setup reset empties the draft only", not st["normals"] and not st["noise"]["done"] and st["state"] == "range")
    r.setup(action="nonsense")
    check("unknown action -> error", "bad_action" in r.errors())
    r.close()


def imports_and_presets():
    r = Rig()
    st = r.setup(action="import", role="normal", kind="example", id="normal_01")
    st = r.setup(action="import", role="normal", kind="example", id="normal_01")
    check("the same file twice counts once", len(st["normals"]) == 2 and st["draft"]["n_motor"] == 1 and st["draft"]["n_block"] == 3, st["draft"])
    check("import is checked at once", st["normals"][0]["n_valid"] == 9 and st["normals"][0]["n_block_valid"] == 3 and st["normals"][0]["check"]["ok"])
    r.setup(action="import", role="normal", kind="example", id="motorA_ref")
    st = r.setup(action="import", role="normal", kind="example", id="motorA_later")
    check("two files of one motor are one motor", [d["label"] for d in st["normals"]] == ["N1", "N1-2", "N2", "N2-2"] and st["draft"]["n_motor"] == 2,
          [d["label"] for d in st["normals"]])
    st = r.setup(action="import", role="noise", kind="example", id="room_noise")
    check("import room noise", st["noise"]["done"] and st["noise"]["dur_s"] == 10.0)
    n = r.mark()
    r.setup(action="import", role="normal", kind="example", id="no_such_example")
    r.setup(action="import", role="king", kind="example", id="normal_01")
    check("bad imports -> errors", r.errors(n) == ["not_found", "bad_import"], r.errors(n))
    n, was = r.mark(), [d["id"] for d in st["normals"]]
    r.ctrl.start_take("inspect")
    r.mic.push(3.0)
    r.ctrl.req("preset", "range_samples")
    i, st = r.wait(lambda m: m["type"] == "setup" and m["busy"] is None, n, 30)
    _, cm = r.wait(is_("take", event="cancel"), n)
    rows = [m for m in r.since(n, "setup") if m["busy"] == "preset"]
    check("preset cancels a running take", cm and cm["reason"] == "preset" and r.ctrl.paused)
    check("the old setup stays until the new one is applied, then everything changes at once", rows and all([d["id"] for d in m["normals"]] == was for m in rows)
          and st["state"] == "range" and st["applied"]["n_motor"] == 6 and not st["dirty"] and [d["label"] for d in st["normals"]] == [f"N{k}" for k in range(1, 7)]
          and [d["label"] for d in st["faults"]] == ["F1", "F2", "F3", "F4"], (len(rows), st["state"], st["applied"]["n_motor"]))
    n = r.mark()
    with r.ctrl._gen_lock:                           # the preset waits for its turn while the next take starts
        r.ctrl.req("preset", "base")
        r.ctrl.start_take("inspect")
    r.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["state"] == "base", n, 20)
    r.mic.push(30.5)
    _, res = r.wait(is_("result"), n, 10)
    check("a take started after the preset was asked for is kept", res and res["state"] == "base" and not [m for m in r.since(n, "take") if m["event"] == "cancel"])
    n = r.mark()
    r.ctrl.req("preset", "no_such")
    check("unknown preset -> error", r.wait(is_("error", code="unknown_preset"), n)[1] is not None)
    r.ctrl.req("preset", "clear")
    _, st = r.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["state"] == "s0", n)
    check("preset clear", st and not st["normals"] and not st["faults"] and st["applied"]["n_motor"] == 0)
    r.close()


def dial_and_rejudge():
    r = Rig()
    r.base(-20.0)                                    # the stub's threshold is 1 dB: 1.12 dB off = r 1.1
    r.record("inspect", 30, -18.88, seed=60)
    v = r.ctrl.last_result["verdict"]
    check("r 1.1 is in at the middle position", v["kind"] == "in" and 1.0 < v["r"] < 1.25 and v["margin"] == 1.25, v["r"])
    r.wait(is_("variants"), 0, 5)
    n = r.mark()
    check("dial", r.ctrl.set_dial(1) and not r.ctrl.set_dial(2) and not r.ctrl.set_dial(True) and not r.ctrl.set_dial(None))
    _, d = r.wait(is_("dial"), n)
    v = r.ctrl.last_result["verdict"]
    check("strict turns it out, the score stays", d["pos"] == 1 and d["margins"] == {"-1": 1.5, "0": 1.25, "1": 1.0} and v["kind"] == "out"
          and v["margin"] == 1.0 and v["n_out"] > v["n_in"] and r.ctrl.last_result["dial"] == 1, v)
    r.ctrl.set_dial(0)
    r.eng.delay["analyse"] = 0.5
    n = r.mark()
    st = r.apply()
    r.ctrl.start_take("inspect")                     # started before the re-judge is ready
    r.mic.push(12.0, seed=61)
    time.sleep(0.6)
    check("a new take drops the pending re-judge", not r.since(n, "result"))
    r.eng.delay.clear()
    r.ctrl.req("setup", {"action": "apply"})
    i, _ = r.wait(lambda m: m["type"] == "setup" and m["applied_rev"] == st["applied_rev"] + 1, n)
    check("apply while listening clears the old result", r.wait(is_("result_clear"), n)[1] is not None and r.ctrl.last_result is None)
    r.mic.push(19.0, seed=61)
    _, res = r.wait(is_("result"), n, 15)
    check("the running take is judged by the new reference", res and res["applied_rev"] == st["applied_rev"] + 1 and res["rec"]["n_win"] == 9)
    n = r.mark()
    r.ctrl.req("session", {"action": "reset"})
    _, st = r.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["state"] == "s0", n)
    hs = r.ctrl.hello_state()
    check("session reset", st and not st["normals"] and r.wait(is_("result_clear"), n)[1] and hs["last_result"] is None and hs["phase"] == "standby"
          and r.session.counts()["total"] == 0 and not r.session.session_snapshot()["recs"])
    check("no error message", r.errors() == [], r.errors())
    r.close()


def failures():
    stall, C.TAKE_STALL_S = C.TAKE_STALL_S, 1.0
    try:
        r = Rig()
        r.base()
        r.ctrl.start_take("inspect")
        x = r.mic.push(5.0, seed=70)
        n = r.mark()
        r.ctrl.fail("input overflow (capture)", r.ring.write_idx)
        r.mic.push(1.0, seed=71)
        _, cm = r.wait(is_("take", event="cancel"), n)
        check("overflow inside a take cancels it", cm and cm["reason"] == "audio" and r.errors(n) == ["capture_audio"], r.errors(n))
        n = r.mark()
        r.ctrl.fail("input overflow (capture)", r.ring.write_idx - SR)
        r.record("inspect", 30, seed=72)
        check("overflow before a take only warns", r.wait(is_("result"), n)[1] is not None and r.errors(n) == [], r.errors(n))
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.mic.push(2.0, seed=73)
        _, cm = r.wait(is_("take", event="cancel"), n, 5)
        check("an input that stops -> cancelled", cm and cm["reason"] == "timeout" and r.errors(n) == ["capture_timeout"] and r.ctrl.paused)
        r.mic.alive = False
        check("a dead input refuses to start", (r.ctrl.start_take("inspect") or [None])[0] == "input_lost")
        r.mic.alive = True
        r.eng.fail = {"finish"}
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.mic.push(30.5, seed=74)
        _, cm = r.wait(is_("take", event="cancel"), n)
        check("a failing analysis is reported", cm and cm["reason"] == "failed" and r.errors(n) == ["analysis_failed"] and r.ctrl.phase == "result")
        r.eng.fail = {"window", "live", "variants"}
        n = r.mark()
        r.record("inspect", 30, seed=75)
        _, er = r.wait(is_("error", code="variants_failed"), n, 5)
        check("failing windows leave the result intact", not r.since(n, "window") and r.wait(is_("result"), n)[1]["rec"]["n_win"] == 9 and er)
        r.eng.fail = {"apply"}
        rev = r.session.applied_rev
        st = r.apply()
        check("a failing apply keeps the old reference", st["busy"] is None and st["applied_rev"] == rev and st["state"] == "base"
              and "apply_failed" in r.errors())
        r.eng.fail = set()
        src = importlib.import_module("app.audio").NoSource("unplugged")
        r.ctrl.src = src
        check("no input -> the result is taken down", r.ctrl.last_result is None and (r.ctrl.start_take("inspect") or [None])[0] == "no_input")
        check("the pipeline thread is alive", r.ctrl.is_alive() and r.slicer.is_alive())
        r.close()
    finally:
        C.TAKE_STALL_S = stall


def file_takes():
    import soundfile as sf
    with tempfile.TemporaryDirectory() as d:
        lib = Path(d)
        rng = np.random.default_rng(1)
        sf.write(lib / "a_long.wav", (rng.standard_normal(125 * SR) * 0.05).astype(np.float32), SR, subtype="PCM_16")
        sf.write(lib / "b_short.wav", (rng.standard_normal(7 * SR) * 0.05).astype(np.float32), SR, subtype="PCM_16")
        sf.write(lib / "c_441.wav", (rng.standard_normal(12 * 44100) * 0.05).astype(np.float32), 44100, subtype="PCM_16")
        sf.write(lib / "d_low.wav", (rng.standard_normal(12 * 16000) * 0.05).astype(np.float32), 16000, subtype="PCM_16")
        (lib / "e_broken.wav").write_bytes(b"RIFF....not a wav")
        for name, kind in (("f_u8.wav", "PCM_U8"), ("g_ulaw.wav", "ULAW"), ("h_alaw.wav", "ALAW"), ("i_s8.flac", "PCM_S8")):
            sf.write(lib / name, (rng.standard_normal(12 * SR) * 0.05).astype(np.float32), SR, subtype=kind)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = Rig(library=str(lib))
        log = out.getvalue()
        print(log, end="", flush=True)
        items = r.session.library_payload()
        check("library: labels only, unusable files left out", [i["label"] for i in items] == ["L01", "L02", "L03"]
              and not any("long" in json.dumps(i) for i in items), items)
        check("8-bit files are not listed (they cannot be judged): one line says how many, without names", "[library] 4 file(s) stored as 8-bit "
              "audio not listed" in log and not any(k in log for k in ("f_u8", "g_ulaw", "h_alaw", "i_s8", d)), log)
        want, info = r.session.load_source("example", "motorA_later")
        r.file("example", "motorA_later")
        check("a setup recording needs a microphone", (r.ctrl.start_take("normal") or [None])[0] == "record_needs_mic")
        for turn in (1, 2):
            n = r.mark()
            r.ctrl.start_take("inspect")
            _, s = r.wait(is_("take", event="start"), n)
            _, res = r.wait(is_("result"), n, 15)
            rec = r.session.get(s["take_id"])
            check(f"file take {turn}: from sample 0 to the end, unchanged", res and np.array_equal(rec.audio, want) and s["target_s"] == 30.0
                  and s["trigger"] == "file" and res["rec"]["source"]["id"] == "motorA_later" and s["motor"] == info["motor"] == "ex:motorA", s)
        r.file("library", items[0]["id"])
        n = r.mark()
        r.ctrl.start_take("inspect")
        _, s = r.wait(is_("take", event="start"), n)
        _, res = r.wait(is_("result"), n, 25)
        check("a long file stops at 120 s", s["target_s"] == C.TAKE_MAX_S and res and res["rec"]["dur_s"] == C.TAKE_MAX_S and res["rec"]["n_win"] == 45,
              res and res["rec"]["n_win"])
        r.file("library", items[1]["id"])
        n = r.mark()
        r.ctrl.start_take("inspect")
        _, sh = r.wait(is_("take", event="short"), n, 10)
        check("a 7 s file ends as a short take", sh and sh["reason"] == "end" and sh["dur_s"] == 7.0 and r.ctrl.paused and not r.since(n, "result"), sh)
        r.file("library", items[2]["id"])
        n = r.mark()
        r.ctrl.start_take("inspect")
        _, res = r.wait(is_("result"), n, 10)
        check("a 44.1 kHz file is resampled once", res and res["rec"]["dur_s"] == 12.0 and r.session.get(res["rec"]["id"]).sr_orig == 44100)
        limit, C.SESSION_MAX_S = C.SESSION_MAX_S, 100.0
        try:
            r.setup(action="import", role="normal", kind="example", id="motorA_ref")
            for k in range(3):
                r.file("example", "normal_01")
                r.ctrl.start_take("inspect")
                r.wait(is_("result"), r.mark(), 15)
            recs = r.session.session_snapshot()["recs"]
            tot = sum(r.session.get(d["id"]).dur_s for d in recs)
            check("old inspections leave first, setup takes stay", tot <= 100.0 and any(d["role"] == "normal" for d in recs)
                  and r.session.get(res["rec"]["id"]) is None, [(d["label"], d["role"]) for d in recs])
        finally:
            C.SESSION_MAX_S = limit
        check("no error message", r.errors() == [], r.errors())
        r.close()


def small_parts():
    m = importlib.import_module("app.main")
    s = importlib.import_module("app.session")
    R = m.parse_byte_range
    check("byte ranges", [R("bytes=0-3", 10), R("bytes=4-", 10), R("bytes=-3", 10), R("bytes=20-", 10), R("bytes=3", 10), R(None, 10), R("bytes=5-2", 10)]
          == [(206, 0, 3), (206, 4, 9), (206, 7, 9), (416, None, None), (200, None, None), (200, None, None), (200, None, None)])
    import asyncio

    async def lanes():
        ln = m.SendLane(3)
        out = [ln.put("s1", True), ln.put("r1"), ln.put("s2", True), ln.put("r2"), ln.put("r3"), ln.put("s3", True), ln.put("r4")]
        return out, [await ln.get() for _ in range(ln.qsize())]
    res, left = asyncio.run(lanes())
    check("a full outbox gives up stream frames first", res == ["ok", "ok", "ok", "evicted", "evicted", "skipped", "full"] and left == ["r1", "r2", "r3"],
          (res, left))
    check("numbers that JSON does not know", json.loads(m.dumps({"a": float("nan"), "b": np.float32(1.5), "c": np.array([1, np.inf])}),
                                                         parse_constant=_no_const) == {"a": None, "b": 1.5, "c": [1.0, None]})
    check("states by what was collected", [s.state_of(*a)[0] for a in ((0, 0, 0), (0, 0, 2), (1, 5, 0), (1, 6, 0), (4, 12, 1), (5, 15, 0))]
          == ["s0", "faults", "diff", "base", "diff", "range"])
    check("windows of a take", [s.n_windows(int(t * SR)) for t in (9.99, 10, 12.4, 12.5, 30, 60, 120)] == [0, 1, 1, 2, 9, 21, 45])


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# pipeline part, step by step: races laid out by hand
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
class Hand(Inbox):
    """One pipeline whose own loop does not run: the test calls its steps, so that 'this arrives before that' is exact."""

    def __init__(self, examples="/no/examples/here", library=None, save_dir=None):
        super().__init__()
        self.main, self.audio = importlib.import_module("app.main"), importlib.import_module("app.audio")
        self.eng = _load("stub_engine_v2", ROOT / "tests" / "stub_engine.py").StubEngine()
        self.ring = importlib.import_module("app.pipeline").TimedRing(int(C.RING_S * SR))
        self.session = importlib.import_module("app.session").Session(examples_dir=examples, library_dir=library)
        self.ctrl = importlib.import_module("app.pipeline").Pipeline(self.ring, queue.Queue(), self.eng, self.session, self._emit,
                                                                     save_dir=save_dir)
        self.ctrl.src = self.mic = FakeMic(self.ring)

    def _emit(self, m, to=None):
        self.add(dict(json.loads(self.main.dumps(m), parse_constant=_no_const), **({} if to is None else {"_to": to})))

    def engine(self):
        """Wait until the engine thread has done everything it was given."""
        self.ctrl.pool.submit(lambda: None).result()

    def say(self, x, block=SR // 10):
        """Exactly these samples from the microphone, in blocks of this size."""
        for i in range(0, len(x), block):
            self.ring.write(x[i:i + block])
        self.ctrl._advance()

    def step(self, n=6):
        """Let everything in flight arrive: the engine's work and what follows from it."""
        for _ in range(n):
            self.engine()
            self.ctrl._handle_reqs()

    def hear(self, seconds, level_db=-20.0, seed=1):
        self.mic.push(seconds, level_db, seed, pause=0)
        self.ctrl._advance()

    def take(self, purpose="inspect", seconds=30.0, level_db=-20.0, seed=1, **kw):
        """One take to its end (stopped there when the target is longer) -> (take id, mark before it)."""
        n = self.mark()
        why = self.ctrl.start_take(purpose, **kw)
        if why:
            raise RuntimeError(f"take refused: {why}")
        tid = self.ctrl._take.id
        self.hear(seconds, level_db, seed)
        if self.ctrl._take is not None and self.ctrl._take.state == "listening":
            self.ctrl.pause_now()
            self.ctrl._advance()
        self.step()
        return tid, n

    def setup(self, **m):
        self.ctrl.req("setup", m)
        self.step()
        return self.ctrl.setup_msg()

    def base(self, level_db=-20.0):
        rid, _ = self.take("normal", C.REF_TAKE_S, level_db, 11)
        self.setup(action="apply")
        return rid

    def preset(self, name):
        n = self.mark()
        self.ctrl.req("preset", name)
        self.step(10)
        return n

    def play(self, kind, sid, pace=400.0):
        """Select a file like the server does (paced fast, so that a take of it is in the ring at once)."""
        src = self.main.make_file_source(self.ring, self.session, (kind, sid), self.ctrl.fail)
        src.pace = pace
        self.ctrl.req_source_switch()
        src.start()
        self.ctrl.src = src
        return src

    def codes(self, n=0):
        return [m["code"] for m in self.since(n, "error")]


def new_reference_old_result():
    """Never two references on one screen."""
    r = Hand()
    r.base()
    tid, _ = r.take("inspect", 30, -20.2, 5)
    check("before: a result with its ladder", r.ctrl.last_result["verdict"]["kind"] == "in" and r.ctrl.last_variants["reason"] is None)
    r.setup(action="reset")
    go = r.eng.hold["analyse"] = threading.Event()
    n = r.mark()
    r.ctrl.req("setup", {"action": "apply"})
    r.ctrl._handle_reqs()                            # handed to the engine
    t_end = time.time() + 5
    while not r.since(n, "result_clear") and time.time() < t_end:    # its answer arrives; the second look at the take waits for `go`
        r.ctrl._handle_reqs()
        time.sleep(0.005)
    h, seq = r.ctrl.hello_state(), [(m["type"], m.get("reason") or m.get("busy")) for m in r.since(n)]
    check("the old verdict leaves before the new setup is told", seq == [("setup", "apply"), ("result_clear", "reference"), ("setup", None)], seq)
    check("a tab that opens right then sees no old verdict", h["setup"]["applied_rev"] == 2 and h["setup"]["state"] == "s0"
          and h["last_result"] is None and h["last_variants"] is None and h["phase"] == "standby")
    go.set()
    r.step()
    res = r.since(n, "result")
    check("then the same take, judged by the new reference", len(res) == 1 and res[0]["rejudged"] and res[0]["applied_rev"] == 2
          and res[0]["rec"]["id"] == tid and res[0]["state"] == "s0" and r.ctrl.phase == "result", res and res[0]["applied_rev"])
    r.eng.hold.clear()

    r.base()
    r.ctrl.start_take("inspect")
    r.hear(20, seed=8)
    r.step()
    go = r.eng.hold["apply"] = threading.Event()
    n, rev = r.mark(), r.session.applied_rev
    r.ctrl.req("setup", {"action": "apply"})
    r.ctrl._handle_reqs()
    r.hear(5, seed=9)                                # two more windows stand in line behind the apply
    go.set()
    r.step()
    wins = r.since(n, "window")
    check("a running take is scored again from its first window", [(w["idx"], w["applied_rev"]) for w in wins] == [(k, rev + 1) for k in range(7)],
          [(w["idx"], w["applied_rev"]) for w in wins])
    told, held = [{k: v for k, v in w.items() if k != "ev"} for w in wins], json.loads(r.main.dumps(r.ctrl.hello_state()["take"]["windows"]))
    check("a tab that opens now sees exactly these windows", held == told, (len(held), len(told)))
    r.hear(5, seed=10)
    r.step()
    res = r.ctrl.last_result
    check("its result carries the same reference", res["applied_rev"] == rev + 1 and res["rec"]["n_win"] == 9, (res["applied_rev"], res["rec"]["n_win"]))
    check("no error message", r.codes() == [], r.codes())

    r.ctrl.start_take("inspect")
    r.hear(20, seed=8)
    r.step()
    real = r.eng.apply

    def apply(*x):
        info = real(*x)
        r.eng.fail.add("window")                     # the reference is in, then the engine stumbles over a window of the take
        return info
    r.eng.apply = apply
    n, rev = r.mark(), r.session.applied_rev
    st = r.setup(action="apply")
    r.eng.apply = real
    r.eng.fail.clear()
    check("windows that cannot be scored again just do not count", (st["applied_rev"], st["dirty"]) == (rev + 1, False) and not r.since(n, "take", "window", "error")
          and r.ctrl.hello_state()["take"]["windows"] == [], (st["applied_rev"], [m["type"] for m in r.since(n)]))
    r.hear(10, seed=9)
    r.step()
    wins, res = r.since(n, "window"), r.ctrl.last_result
    check("the take goes on under the new reference", [(w["idx"], w["applied_rev"]) for w in wins] == [(k, rev + 1) for k in (5, 6, 7, 8)]
          and res["applied_rev"] == rev + 1 and res["rec"]["n_win"] == 9, [(w["idx"], w["applied_rev"]) for w in wins])


def lost_sound_is_not_judged():
    """A take with a hole, or from an input that died, gives no verdict."""
    r = Hand()
    r.base()
    c0 = r.session.counts()

    def gone(name, n, code="capture_audio"):
        t = [(m["event"], m.get("reason")) for m in r.since(n, "take")][-1]
        check(name, not r.since(n, "result") and t == ("cancel", "audio") and r.codes(n) == [code] and r.session.counts() == c0
              and r.ctrl.phase == "result" and r.ctrl.paused, (t, r.codes(n), [m["type"] for m in r.since(n)][-4:]))     # N1's result again
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.ctrl.fail("input overflow (capture)", r.ring.write_idx + 25 * SR)     # the callback noted the loss, nobody looked at it yet
    r.hear(30)
    r.step()                                                                 # the finished analysis arrives first
    gone("a hole that is noticed together with the result", n)
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.hear(20)
    r.ctrl.fail("input overflow (capture)", r.ring.write_idx - SR)
    r.ctrl.pause_now()
    r.ctrl._advance()
    r.step()
    gone("a hole, then stop", n)
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.hear(20)
    r.mic.alive = False
    r.ctrl.pause_now()
    r.step()
    gone("the microphone died, then stop", n)
    r.mic.alive = True
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.hear(20)
    r.mic.alive = False
    r.ctrl._advance()
    gone("the microphone dies in the middle: cancelled at once", n)
    r.mic.alive = True
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.hear(20)
    r.ctrl._take.last_adv -= 2.0                                             # 'alive', but silent for two seconds
    r.ctrl.pause_now()
    r.ctrl._advance()
    r.step()
    check("the microphone stopped sending after 20 whole seconds, then stop: the 20 s are judged", len(r.since(n, "result")) == 1
          and r.codes(n) == [], (r.codes(n), [m["type"] for m in r.since(n)][-4:]))
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.mic.push(30, pause=0)                                                  # everything has arrived ...
    r.mic.alive = False                                                      # ... then it dies
    r.ctrl.fail("input overflow (capture)", r.ring.write_idx)                # and a loss right behind the last sample
    r.ctrl._advance()
    r.step()
    check("a complete take is judged although the input died after it", len(r.since(n, "result")) == 1 and r.codes(n) == ["audio_warn"], r.codes(n))


def start_names_its_input():
    """The number of the input goes along with a start, and an old device cannot write into a new take."""
    r = Hand()
    rev = r.ctrl.source_state()["source_rev"]
    r.session.set_cli_file("FILE", np.full(12 * SR, 0.25, np.float32), sr=SR)
    old = r.audio.MicSource.__new__(r.audio.MicSource)                       # a real MicSource on a device that refuses to stop

    class Stream:
        samplerate, channels, device, active, closed = SR, 1, 0, True, False

        def start(self):
            pass

        def stop(self):
            raise RuntimeError("device error")

        def close(self):
            self.closed = True
    old.ring, old.on_error, old.stream, old.eof, old._stopped, old.dev_info = r.ring, r.ctrl.fail, Stream(), threading.Event(), False, {"name": "x"}
    r.ctrl.src = old
    old.start()
    cb = lambda: old._cb(np.full((2400, 1), 0.5, np.float32), 2400, None, None)        # noqa: E731
    cb()
    check("the microphone writes while it is the input", r.ring.write_idx == 2400 and r.ctrl.source_state()["source_rev"] == rev + 1)
    r.ctrl.req_source_switch()
    check("no start in the middle of a switch", r.ctrl.start_take("inspect")[0] == "source_changed" and r.ctrl._take is None)
    cb()
    old.stop()
    check("the old device is closed although stopping it failed", old.stream.closed and not old.is_alive() and r.ring.write_idx == 2400)
    src = r.play("file", "0")
    st = r.ctrl.source_state()
    check("every change of input has a new number", st["source_rev"] == rev + 2 and st["device"]["rev"] == rev + 2 and st["source"] == st["device"], st["source_rev"])
    n = r.mark()
    why = r.ctrl.start_take("inspect", source_rev=rev + 1)
    check("a start for another input is refused", why and why[0] == "source_changed" and r.ctrl.paused and not r.since(n), why)
    check("the right number starts", r.ctrl.start_take("inspect", source_rev=rev + 2) is None)
    start = r.ctrl._take.start
    t_end = time.time() + 5
    while src.end_abs is None and time.time() < t_end:
        cb()                                                                 # the old device still calls back
        time.sleep(0.002)
    got = r.ring.read_at(start, 12 * SR)
    check("nothing of the old device is in the new take", src.end_abs is not None and not np.any(got == 0.5), int(np.sum(got == 0.5)))
    r.ctrl.cancel_now()
    check("without a number nothing is asked", r.ctrl.start_take("inspect") is None)
    r.ctrl.cancel_now()
    src.stop()


def all_or_nothing():
    """A preset with an unreadable file, or an apply the engine refuses, changes nothing."""
    r = Hand(examples=None)
    r.base()
    real = r.session.load_source
    for what, broken in (("one file", lambda sid: sid == "normal_03"), ("the room noise", lambda sid: sid == "room_noise"), ("every file", lambda sid: True)):
        r.session.load_source = lambda kind, sid: (None, None) if broken(sid) else real(kind, sid)
        was = (r.session.applied_rev, r.session.applied_state(), list(r.session.normals), r.session.setup_rev)
        n = r.preset("range")
        now = (r.session.applied_rev, r.session.applied_state(), list(r.session.normals), r.session.setup_rev)
        check(f"preset with {what} unreadable: nothing changes", now == was and r.codes(n) == ["preset_failed"] and r.since(n, "setup")[-1]["busy"] is None,
              (was, now, r.codes(n)))
    r.session.load_source = real
    n = r.preset("range")
    check("the same preset with all its files", r.session.applied_state() == "range" and len(r.session.normals) == 6 and r.codes(n) == [])
    r.take("inspect", 30, -20.1, 3)
    r.take("fault", 30, -10, 4)
    r.eng.bad_apply = True
    n, rev, app = r.mark(), r.session.applied_rev, r.session.applied
    st = r.setup(action="apply")
    check("an apply the engine refuses: the old reference stays", st["applied_rev"] == rev and st["dirty"] and r.codes(n) == ["apply_failed"]
          and r.session.applied is app and st["applied"]["faults"] == [] and st["busy"] is None and not r.since(n, "result_clear", "result"), r.codes(n))
    r.eng.bad_apply = False
    n = r.mark()
    r.ctrl.req("session", {"action": "reset"})
    r.eng.bad_apply = True
    r.step()
    check("also when the session is emptied", r.session.applied_rev == rev and r.session.applied_state() == "range" and r.codes(n) == ["apply_failed"]
          and r.session.get(app["normals"][0]["id"]) is not None, (r.session.applied_rev, r.codes(n)))
    r.eng.bad_apply = False
    st = r.setup(action="apply")
    check("the next apply empties it", st["state"] == "s0" and st["applied_rev"] == rev + 1 and not r.session.recs)


def one_dial_position():
    """After the dial moved, every place tells the same inside / outside and the same counts."""
    r = Hand()
    r.base(-20.0)
    tid, _ = r.take("inspect", 30, -18.88, 60)                               # r 1.1: in at 1.25, out at 1.0
    led = r.ctrl.hello_state()["session"]
    check("the ledger says its own clock", isinstance(led.get("now_s"), float) and led["now_s"] >= [x for x in led["recs"] if x["id"] == tid][0]["t_s"] >= 0, led.get("now_s"))

    def places():
        h, rec = r.ctrl.hello_state(), r.session.get(tid)
        v, a = h["last_result"]["verdict"], rec.judged(r.ctrl.dial)["verdict"]
        row = [x for x in h["session"]["recs"] if x["id"] == tid][0]
        return {(v["kind"], v["margin"], v["n_in"], v["n_out"]), (a["kind"], a["margin"], a["n_in"], a["n_out"])}, {v["kind"], row["verdict"]}, v
    for pos, kind, n_in in ((0, "in", 9), (1, "out", 0), (-1, "in", 9), (0, "in", 9)):
        r.ctrl.set_dial(pos)
        full, kinds, v = places()
        check(f"dial {pos:+d}: result, details and list agree", len(full) == 1 and kinds == {kind} and v["n_in"] == n_in and v["n_in"] + v["n_out"] == 9
              and v["margin"] == C.RANK_MARGIN[pos], (full, kinds))
    check("the ladder follows as well", [d["kind"] for d in r.ctrl.last_variants["ladder"]] == ["out"] * 3)
    r.ctrl.start_take("inspect")
    n = r.mark()
    r.hear(12.5, -18.88, 61)
    r.engine()                                                               # scored at position 0 ...
    r.ctrl.set_dial(1)                                                       # ... told after the dial moved
    r.step()
    wins = r.since(n, "window")
    check("a window that was scored before the dial moved", [w["kind"] for w in wins] == ["out", "out"] and wins[-1]["take"]["kind"] == "out"
          and (wins[-1]["take"]["n_in"], wins[-1]["take"]["n_out"]) == (0, 2), [(w["kind"], w["take"]["kind"], w["take"]["n_out"]) for w in wins])
    r.ctrl.set_dial(0)
    wins = r.ctrl.hello_state()["take"]["windows"]
    check("windows of a running take in hello", [w["kind"] for w in wins] == ["in", "in"] and wins[-1]["take"]["n_in"] == 2, wins[-1]["take"])
    r.ctrl.cancel_now()


def the_same_sound():
    """Import and playback give the same samples, shared sound is left to the engine, counts follow the sound."""
    import soundfile as sf
    with tempfile.TemporaryDirectory() as d:
        lib, rng = Path(d), np.random.default_rng(7)

        def put(name, seconds, sr, ch=1, sub="PCM_16", x=None):
            x = np.rint(rng.standard_normal((int(seconds * sr), ch)) * 3000).astype(np.int16) if x is None else x
            sf.write(lib / name, x, sr, subtype=sub)
            return x
        put("a_48.wav", 30, 48000)
        put("b_441.wav", 33.5, 44100)
        put("c_441_stereo.flac", 21.7, 44100, 2, "PCM_24")
        put("d_48_long.wav", 130, 48000)
        put("e_441_long.wav", 130, 44100)
        same = put("f_same1.wav", 30, 48000)
        put("g_same2.flac", 30, 48000, x=same)
        for k in (3, 4, 5):
            put(f"h_same{k}.wav", 30, 48000, x=same)
        put("i_room.wav", 30, 48000)
        put("j_room_long.wav", 130, 48000)
        r = Hand(library=str(lib))
        for i, what, sec in ((1, "48 kHz", 30), (2, "44.1 kHz", 33.5), (3, "44.1 kHz stereo", 21.7), (4, "48 kHz, 130 s", 120), (5, "44.1 kHz, 130 s", 120)):
            r.setup(action="import", role="normal", kind="library", id=f"L{i:02d}")
            one = r.session.get(r.session.normals[-1]).audio
            r.session._cache.clear()                                         # read and resampled a second time
            src = r.play("library", f"L{i:02d}")
            r.ctrl.start_take("inspect")
            t_end = time.time() + 20
            while (r.ctrl._take is None or r.ctrl._take.state == "listening") and time.time() < t_end:
                r.ctrl._advance()
                time.sleep(0.002)
            r.ctrl._advance()
            r.step()
            src.stop()
            two = r.session.get(r.ctrl.last_result["rec"]["id"]).audio
            check(f"{what}: imported and played are the same samples", np.array_equal(one, two) and len(one) == round(sec * SR), (len(one), len(two)))
        r.setup(action="reset")
        for i in range(6, 11):
            st = r.setup(action="import", role="normal", kind="library", id=f"L{i:02d}")
        check("one recording under five names counts once", len(st["normals"]) == 5 and (st["draft"]["state"], st["draft"]["n_motor"], st["draft"]["n_block"])
              == ("diff", 1, 3), st["draft"])
        st = r.setup(action="apply")
        check("and the apply agrees", (st["state"], st["applied"]["n_motor"], st["draft"]["n_motor"], st["draft"]["state"]) == ("diff", 1, 1, "diff"), st["state"])
        st = r.setup(action="import", role="noise", kind="library", id="L11")
        check("a room noise file is used whole", st["noise"]["dur_s"] == 30.0, st["noise"]["dur_s"])
        st = r.setup(action="import", role="noise", kind="library", id="L12")
        check("up to 120 s of it", st["noise"]["dur_s"] == C.TAKE_MAX_S, st["noise"]["dur_s"])
    r = Hand()                                                               # a piece of another take: only the engine can know
    a, _ = r.take("normal", 60, -20, 1)
    b, _ = r.take("normal", 30, -20, 2)
    real = r.eng.apply

    def apply(*x):
        info = real(*x)
        for row in info["normals"]:
            if row["id"] == b:
                row.update(used=False, reason="dup", dup_of=a, motor_no=1)
        return dict(info, n_motor=1, n_take=1, n_block=6, state="base", scene="S")
    r.eng.apply = apply
    st = r.setup(action="apply")
    check("clean draft = what the engine counted", st["draft"] == {"state": "base", "scene": "S", "n_motor": 1, "n_block": 6, "n_fault": 0}, st["draft"])
    st = r.setup(action="meta", id=a, memo="x")
    check("a piece of a take in the draft does not count", st["dirty"] and (st["draft"]["n_motor"], st["draft"]["n_block"]) == (1, 6), st["draft"])
    st = r.setup(action="delete", id=a)
    check("it counts once the other one is gone", (st["draft"]["n_motor"], st["draft"]["n_block"]) == (1, 3) and len(st["normals"]) == 1, st["draft"])


def silence_around_a_file():
    """Phone recorders and converters put exact zeros around a recording; they are cut off when the file is read, nothing else is."""
    import soundfile as sf
    read = importlib.import_module("app.audio").read_audio
    with tempfile.TemporaryDirectory() as d:
        rng = np.random.default_rng(3)

        def back(x, sr=48000, sub="PCM_16", **kw):
            f = Path(d) / "x.wav"
            sf.write(f, x, sr, subtype=sub)
            return read(f, **kw)[0]
        x = np.rint(rng.standard_normal(30 * 48000) * 3000).astype(np.int16) | 1
        want, z = back(x), (lambda ms, sr=48000: np.zeros(int(ms * sr / 1000), np.int16))
        cut = [back(np.concatenate([z(a), x, z(b)])) for a, b in ((50, 0), (0, 300), (2000, 90), (6, 6))]
        check("exact zeros before and after the sound are cut off", all(np.array_equal(c, want) for c in cut), [len(c) - len(want) for c in cut])
        hole = x.copy()
        hole[5 * 48000:5 * 48000 + 9600] = 0
        kept = [(x, "nothing to cut"), (np.concatenate([z(4), x, z(4)]), "4 ms"), (hole, "a hole inside")]
        check("a file without them stays as it is, also one with 4 ms of them or with a hole inside", all(len(back(y)) == len(y) for y, _ in kept),
              [(name, len(back(y)) - len(y)) for y, name in kept])
        check("a file of nothing but silence stays whole (it is put on hold, not refused)", len(back(np.zeros(12 * 48000, np.int16))) == 12 * 48000)
        y = np.rint(rng.standard_normal(20 * 44100) * 3000).astype(np.int16) | 1
        check("also at 44.1 kHz, before it is converted", np.array_equal(back(np.concatenate([z(80, 44100), y]), 44100), back(y, 44100)))
        stuck = np.concatenate([np.full(4800, 700, np.int16), x])
        check("a value that stands still before the sound but is not zero stays: it is part of the recording", len(back(stuck)) == len(stuck),
              len(back(stuck)) - len(stuck))


def labels_and_removal():
    """The name shown at the start is the name of the recording, and a removed recording leaves the screen."""
    r = Hand(examples=None)
    a, _ = r.take("normal", 60, -20, 1)
    n = r.mark()
    r.ctrl.start_take("normal", same_as=a)
    r.hear(15, seed=2)
    r.setup(action="delete", id=a)                                           # its first take goes while the second one runs
    r.setup(action="import", role="normal", kind="example", id="normal_01")  # and another motor comes in
    r.hear(15, seed=3)
    r.step()
    res, st = r.ctrl.last_result, r.ctrl.setup_msg()
    said = {m["label"] for m in r.since(n, "take", "window") if m["take_id"] == res["rec"]["id"]}
    check("one name from the start to the result", said == {"N1-2"} and res["rec"]["label"] == "N1-2" == res["map"]["self"]["label"]
          and [x["label"] for x in st["normals"]] == ["N2", "N1-2"], (said, [x["label"] for x in st["normals"]]))
    n = r.mark()
    r.setup(action="delete", id=res["rec"]["id"])
    h = r.ctrl.hello_state()
    check("deleting the recording on screen takes the result down", [m["reason"] for m in r.since(n, "result_clear")] == ["removed"]
          and h["last_result"] is None and h["phase"] == "standby")
    r.ctrl.start_take("inspect")
    check("a dropped take gives its name back", r.ctrl._take.label == "M01" and r.ctrl.cancel_now() and not r.ctrl.start_take("inspect")
          and r.ctrl._take.label == "M01")
    r.ctrl.cancel_now()
    for purpose, name in (("normal", "N3"), ("fault", "F1")):
        r.ctrl.start_take(purpose)
        first = r.ctrl._take.label
        r.ctrl.cancel_now()
        r.take(purpose, 30, -20, 5)
        check(f"the same for {purpose}", (first, r.ctrl.last_result["rec"]["label"]) == (name, name), (first, r.ctrl.last_result["rec"]["label"]))
    limit, C.SESSION_MAX_S = C.SESSION_MAX_S, 100.0
    try:
        for k in range(3):
            r.take("inspect", 30, -20, 20 + k)
        shown, n = r.ctrl.last_result["rec"]["id"], r.mark()
        r.setup(action="import", role="normal", kind="example", id="motorA_ref")     # makes room: the old inspections leave
        check("an inspection that had to make room leaves the screen too", r.session.get(shown) is None and r.ctrl.last_result is None
              and [m["reason"] for m in r.since(n, "result_clear")] == ["removed"], r.session.get(shown))
    finally:
        C.SESSION_MAX_S = limit


def setup_budget():
    """The setup takes have a total length they cannot pass."""
    keep, C.SETUP_MAX_TOTAL_S = C.SETUP_MAX_TOTAL_S, 100.0
    try:
        r = Hand(examples=None)
        r.take("normal", 60, -20, 1)                                         # 60 of 100 s
        st = r.setup(action="import", role="normal", kind="example", id="normal_01")             # 90
        check("inside the budget", len(st["normals"]) == 2 and r.session.setup_total_s() == 90.0)
        n = r.mark()
        why = r.ctrl.start_take("normal")
        check("a recording that would pass it does not start", why and why[0] == "setup_full" and r.ctrl._take is None and not r.since(n), why)
        st = r.setup(action="import", role="fault", kind="example", id="fault_tick")
        check("an import that would pass it is not registered", r.codes(n) == ["setup_full"] and not st["faults"] and len(st["normals"]) == 2
              and st["busy"] is None, r.codes(n))
        check("room noise still fits", r.ctrl.start_take("noise") is None)
        r.hear(10, -60, 3)
        r.step()
        why = r.ctrl.start_take("noise")                                     # replaces the one that is there
        check("and can be recorded again", why is None and r.session.setup_total_s() == 100.0, why)
        r.ctrl.cancel_now()
        check("an inspection is not a setup take", r.ctrl.start_take("inspect") is None and r.ctrl.cancel_now())
        st = r.setup(action="delete", id=st["normals"][1]["id"])
        check("removing one makes room", r.ctrl.start_take("normal") is None and r.ctrl.cancel_now())
        n, was = r.preset("range"), r.ctrl.setup_msg()
        check("a preset that is too long changes nothing", r.codes(n) == ["setup_full"] and len(was["normals"]) == 1 and was["state"] == "s0", r.codes(n))
    finally:
        C.SETUP_MAX_TOTAL_S = keep


def saved_files():
    """Files under --save-dir are whole, also when the demo is closed right after a take."""
    import soundfile as sf
    with tempfile.TemporaryDirectory() as d:
        d, real, names = Path(d), sf.write, []
        r = Hand(save_dir=d)

        def slow(path, *a, **k):
            time.sleep(0.3)
            real(path, *a, **k)
            names.append([p.name for p in d.iterdir()])                      # written, but not yet under its own name
            time.sleep(0.2)
        sf.write = slow
        try:
            tid, _ = r.take("inspect", 30, -20, 5)
            early = [p.name for p in d.iterdir() if p.suffix == ".wav"]
            t, left = time.time(), r.ctrl.wait_saves(5.0)
            files = [p for p in d.iterdir()]
            check("closing waits for the file", early == [] and left == 0 and 0.2 < time.time() - t < 3 and len(files) == 1, [f.name for f in files])
            check("a file has its name only when it is complete", names == [[files[0].name + ".part"]] and files[0].name.endswith(f"_M01_{tid}_test.wav"), names)
            y, sr = sf.read(files[0], dtype="float32")
            check("the whole take is in it", sr == SR and len(y) == 30 * SR and float(np.abs(y - r.session.get(tid).audio).max()) < 1e-4, len(y))

            def broken(path, *a, **k):
                Path(path).write_bytes(b"RIFF")
                raise RuntimeError("disk full")
            sf.write = broken
            r.take("inspect", 12, -20, 6)
            check("a failed write leaves nothing behind", r.ctrl.wait_saves(5.0) == 0 and len(list(d.iterdir())) == 1 and r.ctrl.last_result["rec"]["label"] == "M02",
                  [p.name for p in d.iterdir()])
            hang = threading.Event()
            sf.write = lambda *a, **k: hang.wait(5)
            r.take("inspect", 12, -20, 7)
            t, left = time.time(), r.ctrl.wait_saves(0.3)
            check("but never for longer than it is told", left == 1 and time.time() - t < 1.0, left)
            hang.set()
        finally:
            sf.write = real


def numbered_messages():
    """A tab gets exactly what its hello does not hold yet, and a lost message never goes unnoticed."""
    import asyncio
    m = importlib.import_module("app.main")
    r = Hand()
    r.base()
    r.take("inspect", 30, -20.2, 5)
    check("every message has the next number", [x["ev"] for x in r.msgs] == list(range(1, len(r.msgs) + 1)) and r.ctrl.hello_state()["ev"] == len(r.msgs))
    got = []
    r.ctrl._sink = lambda msg, to=None: got.append((msg["ev"], to))
    ts = [threading.Thread(target=lambda k=k: [r.ctrl.emit({"type": "x"}, k) for _ in range(300)]) for k in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    check("also when several threads talk at once", [ev for ev, _ in got] == list(range(len(r.msgs) + 1, len(r.msgs) + 1201)), len(got))

    async def go(width, shared=50):
        """A hub with tabs a and b (b opens after message 3)."""
        dropped, keep, C.WS_OUTBOX_MAX = [], C.WS_OUTBOX_MAX, width

        def drop(ws, why):
            if hub.tabs.pop(ws, None) is not None:
                dropped.append((ws, why))
        hub = m.Hub(shared, drop)
        lanes = {"a": hub.join("a", "hello a", 0)}

        def spread():
            while hub.lane.qsize():
                to, msg = hub.lane.items.popleft()[1]
                hub.fan_out(to, msg)

        async def read(ws):
            return [x if x.startswith("hello") else json.loads(x)["ev"] for x in [await lanes[ws].get() for _ in range(lanes[ws].qsize())]]
        return hub, lanes, dropped, spread, read, lambda: setattr(C, "WS_OUTBOX_MAX", keep)

    async def normal():
        hub, lanes, dropped, spread, read, back = await go(50)
        for ev, ty in ((1, "window"), (2, "stream"), (3, "window")):
            hub.push({"type": ty, "ev": ev})
        lanes["b"] = hub.join("b", "hello b", 3)                              # its hello holds 1-3, which are still in the shared queue
        hub.push({"type": "window", "ev": 4})
        hub.push({"type": "error", "ev": 5}, "b")
        spread()
        back()
        return await read("a"), await read("b"), dropped

    async def slow_tab():
        hub, lanes, dropped, spread, read, back = await go(4)
        hub.push({"type": "stream", "ev": 1}); hub.push({"type": "axes", "ev": 2})
        spread()
        lanes["b"] = hub.join("b", "hello b", 2)
        for ev in (3, 4, 5):
            hub.push({"type": "result", "ev": ev})
        spread()
        full = list(dropped)                                                 # both hold hello + 3: the live frames of a made room
        hub.push({"type": "stream", "ev": 6})
        spread()
        calm = list(dropped)
        await lanes["b"].get()
        hub.push({"type": "setup", "ev": 7})                                  # a has no room for it, b has
        spread()
        back()
        return full, calm, dropped, await read("b")

    async def stuck_loop():
        hub, lanes, dropped, spread, read, back = await go(50, shared=3)
        lanes["b"] = hub.join("b", "hello b", 0)
        for ev, ty in ((1, "stream"), (2, "result"), (3, "setup"), (4, "take")):
            hub.push({"type": ty, "ev": ev})
        before = list(dropped)
        hub.push({"type": "phase", "ev": 5})
        back()
        return before, dropped, hub.lane.qsize()
    a, b, dropped = asyncio.run(normal())
    check("a late tab is not told again what its hello holds", a == ["hello a", 1, 2, 3, 4] and b == ["hello b", 4, 5] and not dropped, (a, b))
    full, calm, dropped, b = asyncio.run(slow_tab())
    check("a tab that cannot take a must-have message is closed, the other one gets it", full == [] and calm == [] and dropped == [("a", "outbox full")]
          and b == [3, 4, 5, 7], (full, calm, dropped, b))
    before, dropped, left = asyncio.run(stuck_loop())
    check("a lost message in the shared queue closes every tab", before == [] and sorted(dropped) == [("a", "missed a message"), ("b", "missed a message")]
          and left == 0, (before, dropped, left))


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# pipeline part, step by step: lists, names, references and saved files
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
def the_list_follows_the_reference():
    """A row of the list carries the reference it was judged by, and no verdict when that is not the one in force."""
    r = Hand()
    r.base()
    one, two = r.take("inspect", 30, -20.2, 5)[0], r.take("inspect", 30, -20.3, 6)[0]

    def rows():
        x = {d["id"]: d for d in r.ctrl.hello_state()["session"]["recs"]}
        return [(x[k].get("applied_rev"), x[k]["verdict"], x[k]["r"] is None) for k in (one, two)]
    check("rows say what they were judged by", rows() == [(1, "in", False), (1, "in", False)], rows())
    r.setup(action="reset")
    r.setup(action="apply")                                                  # the empty setup; only the take on screen is judged again
    check("after a new reference no old verdict is left in the list", rows() == [(1, None, True), (2, "none", True)], rows())
    rec = r.session.get(one)
    res, rev = r.ctrl.analyse_rec(rec).result()
    late = r.eng._result(one, "M01", rec.audio, "test")
    rec.set_analysis(res, rev)
    rec.set_analysis(dict(late, state="base"), 1)                            # an older look at it that comes in last
    check("a late answer under an older reference changes nothing", rows()[0] == (2, "none", True), rows())


def a_preset_is_all_or_nothing():
    """The example setup is prepared aside; draft, reference and running take change only when the engine has accepted it."""
    r = Hand(examples=None)
    r.base()
    r.take("fault", 30, -10, 4)                                              # F1, not applied yet
    r.ctrl.start_take("inspect")
    r.hear(20, seed=8)
    r.step()
    tid, was = r.ctrl._take.id, r.ctrl.setup_msg()
    r.eng.bad_apply = True
    n = r.preset("clear")
    tk, now = r.ctrl._take, r.ctrl.setup_msg()
    check("refused by the engine: the draft and the running take stay", r.codes(n) == ["apply_failed"] and now == was and tk is not None and tk.id == tid
          and not r.since(n, "take", "result_clear", "window"), (r.codes(n), [x["label"] for x in now["faults"]], tk and tk.id))
    r.ctrl.cancel_now()
    r.eng.bad_apply = False
    r.setup(action="apply")
    r.eng.bad_apply = True
    r.preset("range")
    st = r.ctrl.setup_msg()
    check("a clean draft stays clean", not st["dirty"] and [x["label"] for x in st["normals"] + st["faults"]] == ["N1", "F1"], (st["dirty"], len(st["normals"])))
    r.eng.bad_apply = False
    r.ctrl.start_take("inspect")
    r.hear(20, seed=8)
    n = r.preset("range")
    seen = [(m["type"], m.get("event") or m.get("reason") or (m.get("applied_rev"), len(m["normals"]))) for m in r.since(n, "take", "setup", "result_clear")
            if m.get("trigger") != "import"]
    rev = r.session.applied_rev
    check("accepted: the take is cancelled, the result of F1 (not in the preset) goes down, and everything is new in one message",
          seen[-3:] == [("take", "cancel"), ("result_clear", "removed"), ("setup", (rev, 6))] and all(x == ("setup", (rev - 1, 1)) for x in seen[:-3])
          and r.ctrl._take is None and not r.ctrl.setup_msg()["dirty"], seen)


def a_hole_is_remembered():
    """A take remembers by itself that sound was lost inside it, however much is lost afterwards."""
    r = Hand()
    r.base()
    for inside in (True, False):
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.mic.push(30, pause=0)
        a0 = r.ctrl._take.start
        if inside:
            r.ctrl.fail("input overflow (capture)", a0 + 25 * SR)
        for k in range(300):
            r.ctrl.fail("input overflow (capture)", a0 + 30 * SR + k * 1024)
        r.ctrl._advance()
        r.step()
        t = [(m["event"], m.get("reason")) for m in r.since(n, "take")][-1]
        if inside:
            check("one loss inside the take and 300 after it: no verdict", not r.since(n, "result") and t == ("cancel", "audio") and r.codes(n) == ["capture_audio"],
                  (t, r.codes(n)))
        else:
            check("300 losses after the take: it is judged", len(r.since(n, "result")) == 1 and "capture_audio" not in r.codes(n), (t, r.codes(n)))


def stop_at_ten_seconds():
    """Whoever stops when the screen shows 10.0 s gets a take, although the last block of sound is still on its way."""
    r = Hand()
    r.base()
    B = 1024
    x = (np.random.default_rng(9).standard_normal(40 * SR) * 0.1).astype(np.float32)
    here = int(10.001 * SR) // B                                             # 468 whole blocks = 9.984 s have arrived at 10.001 s

    def stop_after(blocks):
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.say(x[:blocks * B], B)
        r.ctrl.pause_now()
        r.ctrl._advance()
        return n

    def ends(n):
        return [(m["event"], m.get("reason")) for m in r.since(n, "take")][1:]
    n = stop_after(here)
    early = (r.ctrl.phase, r.ctrl.paused, len(r.since(n, "result")))
    r.say(x[here * B:(here + 3) * B], B)
    r.step()
    res = r.since(n, "result")
    check("stopped at 10.001 s: a take of ten seconds", early == ("finishing", True, 0) and len(res) == 1 and res[0]["rec"]["dur_s"] == 10.0
          and np.array_equal(r.session.get(res[0]["rec"]["id"]).audio, x[:10 * SR]), (early, ends(n)))
    n = stop_after(int(9.7 * SR) // B)
    check("stopped at 9.7 s: too short, as before", ends(n) == [("short", "stop")] and r.ctrl.phase == "result", ends(n))
    for what in ("dies", "falls silent"):
        n = stop_after(here)
        r.mic.alive = what != "dies"
        if r.ctrl._take is not None:
            r.ctrl._take.last_adv -= 2.0
            if what != "dies":                                             # a device that died is cancelled at once, a silent one
                r.ctrl._take.wait_until -= 2.0                              # when the deadline after the stop has passed
        r.ctrl._advance()
        r.step()
        r.mic.alive = True
        check(f"the microphone {what} before the last block: cancelled", ends(n) == [("done", "stop"), ("cancel", "audio")] and r.codes(n) == ["capture_audio"]
              and r.ctrl.phase == "result" and not r.since(n, "result"), (ends(n), r.codes(n)))
    n = stop_after(here)
    r.ctrl.cancel_now()
    r.say(x[:4 * B], B)
    r.step()
    check("cancelled while it waits: nothing comes later", ends(n)[-1] == ("cancel", "user") and not r.since(n, "result", "window"), ends(n))

    class HandFile(FakeMic):
        """A file that plays only when the test lets it, and only while its gate is open."""
        sr_orig = end_abs = None

        def __init__(self, ring, data):
            super().__init__(ring)
            self.data, self.i, self.open = data, 0, False

        def info(self):
            return {"kind": "file", "src": "file", "id": "0", "label": "FILE"}

        def begin(self):
            self.i, self.open = 0, True
            return self.ring.write_idx

        def gate(self, run):
            self.open = bool(run)

        def play(self, seconds):
            for _ in range(round(seconds / 0.05)):
                if self.open:
                    self.ring.write(self.data[self.i:self.i + 2400])
                    self.i += 2400
            r.ctrl._advance()
    f = r.ctrl.src = HandFile(r.ring, x[:30 * SR])
    n = r.mark()
    r.ctrl.start_take("inspect")
    f.play(9.9)
    r.ctrl.pause_now()
    f.play(1.0)
    r.step()
    res = r.since(n, "result")
    check("a file goes on to the tenth second and stops there", len(res) == 1 and res[0]["rec"]["dur_s"] == 10.0 and not f.open and f.i < 12 * SR, (ends(n), f.i / SR))
    r.ctrl.src = HandFile(r.ring, x[:int(9.9 * SR)])
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.ctrl.src.play(9.85)
    r.ctrl.pause_now()
    check("a file that is shorter than that: too short", ends(n) == [("short", "stop")], ends(n))


def old_numbers_leave_a_running_take():
    """A new reference in the middle of a take takes down everything from the old one first, also when no result is on screen."""
    r = Hand()
    r.base()
    r.ctrl.clear_result("source")                                            # nothing on screen
    r.ctrl.start_take("inspect")
    r.hear(20, seed=8)
    r.step()
    real = r.eng.window

    def window(tid, x, k, *a, **kw):
        if k == 3:
            raise RuntimeError("stub window failed on purpose")
        return real(tid, x, k, *a, **kw)

    def told(n):
        return [(m["type"], m.get("reason", m.get("idx")), m.get("applied_rev")) for m in r.since(n, "result_clear", "window", "setup") if m.get("busy") is None]
    r.eng.window = window
    n, rev = r.mark(), r.session.applied_rev + 1
    r.setup(action="apply")
    check("first the old numbers go, then the setup, then the windows again", told(n) == [("result_clear", "reference", None), ("setup", None, rev)]
          + [("window", k, rev) for k in (0, 1, 2, 4)], told(n))
    wins = r.ctrl.hello_state()["take"]["windows"]
    check("a window that could not be scored again is not left over", [(w["idx"], w["applied_rev"]) for w in wins] == [(k, rev) for k in (0, 1, 2, 4)],
          [(w["idx"], w["applied_rev"]) for w in wins])
    r.eng.window = real
    r.hear(10, seed=9)
    r.step()
    check("the take is judged by the new reference", r.ctrl.last_result["applied_rev"] == rev and r.codes() == [], r.codes())
    r.ctrl.start_take("inspect")
    r.hear(12, seed=8)
    r.step()
    n = r.mark()
    r.setup(action="apply")
    check("also when the result before it is still held", told(n) == [("result_clear", "stale", None), ("result_clear", "reference", None), ("setup", None, rev + 1),
                                                                      ("window", 0, rev + 1)], told(n))


def saved_before_it_is_told():
    """The file of a recording is on its way before anybody hears of the recording - the demo may be closed at that moment."""
    with tempfile.TemporaryDirectory() as d:
        r = Hand(save_dir=Path(d))
        sink, seen = r.ctrl._sink, {}

        def closes(m, to=None):
            if m["type"] == "result" or (m["type"] == "setup" and m["noise"]["done"]):
                left = r.ctrl.wait_saves(5)
                seen.setdefault(m["type"], (left, len(list(Path(d).glob("*.wav")))))
            sink(m) if to is None else sink(m, to)
        r.ctrl._sink = closes
        r.take("inspect", 12, -20, 5)
        r.take("noise", 10, -60, 6)
        check("closed at the very moment the result goes out: the file is there", seen == {"result": (0, 1), "setup": (0, 2)}, seen)


def counts_follow_the_rings():
    """After any turn of the dial the counts are those of the engine - not counted again from rounded scores."""
    r = Hand()

    def flat(purpose, seconds, db):
        r.ctrl.start_take(purpose)
        r.say(np.full(int(seconds * SR), 0.1 * 10 ** (db / 20), np.float32))
        r.step()

    def turn(*positions):
        out = []
        for pos in positions:
            r.ctrl.set_dial(pos)
            v = r.ctrl.last_result["verdict"]
            out.append((v["kind"], v["n_in"], v["n_out"]))
        return out
    flat("normal", 60, 0.0)
    r.setup(action="apply")
    r.ctrl.set_dial(1)
    r.engine()
    flat("inspect", 30, 1.0002)                                              # r 1.0002: out at 1.0, and told as 1.0
    v = r.ctrl.last_result["verdict"]
    check("r 1.0002 at the strict position", (v["kind"], v["r"], v["n_in"], v["n_out"]) == ("out", 1.0, 0, 9), (v["kind"], v["r"], v["n_in"], v["n_out"]))
    seen = turn(0, 1, -1, 1)
    check("strict, normal, strict, loose, strict: the counts come back", seen == [("in", 9, 0), ("out", 0, 9)] * 2, seen)
    v = r.session.get(r.ctrl.last_result["rec"]["id"]).judged(1)["verdict"]
    check("the details of the recording count the same", (v["kind"], v["n_in"], v["n_out"]) == ("out", 0, 9), (v["kind"], v["n_in"], v["n_out"]))
    so_far = lambda: [w["take"]["kind"] for w in r.ctrl.last_result["windows"]]       # noqa: E731   (the stub needs two windows for a verdict)
    check("the take after each of its windows turns with the dial", so_far() == ["hold"] + ["out"] * 8 and turn(0) and so_far() == ["hold"] + ["in"] * 8, so_far())
    r.eng.v24 = False                                                        # an engine that does not give the rings of every window
    flat("inspect", 30, 1.1)
    seen = turn(1, 0, 1)
    check("an engine without the new fields: as before", seen == [("out", 0, 9), ("in", 9, 0), ("out", 0, 9)] and "take" not in r.ctrl.last_result["windows"][0], seen)


def one_name_per_recording():
    """A name that is given back was the giver's own."""
    r = Hand(examples=None)

    def put(role, sid):
        return [d["label"] for d in r.setup(action="import", role=role, kind="example", id=sid)["normals" if role == "normal" else "faults"]]
    put("normal", "normal_01")
    one = r.session.normals[0]
    r.ctrl.start_take("normal", same_as=one)                                 # N1-2 is being recorded ...
    r.setup(action="delete", id=one)
    put("normal", "normal_01"), put("normal", "normal_01")                   # ... while the same motor comes in again
    r.ctrl.cancel_now()
    names = put("normal", "normal_01")
    check("three recordings of one motor have three names", len(names) == len(set(names)) == 3, names)
    r.ctrl.start_take("fault")
    put("fault", "fault_tick")
    r.ctrl.cancel_now()
    names = put("fault", "fault_tone")
    check("the same for faults", len(names) == len(set(names)) == 2, names)


def the_limit_holds():
    """The length of the setup recordings is checked in the moment one is added."""
    keep, C.SETUP_MAX_TOTAL_S = C.SETUP_MAX_TOTAL_S, 100.0
    try:
        r = Hand(examples=None)
        r.take("normal", 60, -20, 1)                                         # 60 of 100 s
        real, why = r.ctrl._fits, []

        def fits(*a, **k):
            ok = real(*a, **k)                                               # 30 s more fit. Now somebody starts a recording of 30 s
            if not why:
                why.append(threading.Thread(target=lambda: why.append(r.ctrl.start_take("normal"))))
                why[0].start()
                why[0].join(0.3)
            return ok
        r.ctrl._fits = fits
        st = r.setup(action="import", role="normal", kind="example", id="normal_01")
        why[0].join(5)
        r.ctrl._fits = real
        total = r.session.setup_total_s() + (r.ctrl._take.target_n / SR if r.ctrl._take else 0)
        check("a recording that starts while an import is added: only one of them", total == 90.0 and (why[1] is None) == (len(st["normals"]) == 1), (total, why[1:]))
        r.ctrl.cancel_now()
        r.setup(action="delete", id=r.session.normals[-1])
        r.ctrl.start_take("fault")
        C.SETUP_MAX_TOTAL_S = 70.0
        n = r.mark()
        r.hear(30, -10, 3)
        r.step()
        C.SETUP_MAX_TOTAL_S = 100.0
        check("a recording that does not fit any more when it ends is not added", r.codes(n) == ["setup_full"] and not r.since(n, "result")
              and not r.ctrl.setup_msg()["faults"] and r.ctrl.phase == "result", r.codes(n))
        r = Hand(examples=None)
        r.take("normal", 60, -20, 1)
        r.setup(action="apply")
        r.eng.bad_apply = True
        n = r.preset("base")                                                 # 70 s
        check("a refused example setup does not stay in memory", r.session.setup_total_s() == 60.0 and r.codes(n) == ["apply_failed"], r.session.setup_total_s())
        r.eng.bad_apply = False
        r.preset("base")
        check("an accepted one replaces what was there", r.session.setup_total_s() == 70.0, r.session.setup_total_s())
    finally:
        C.SETUP_MAX_TOTAL_S = keep


def a_failed_ladder_is_final():
    """When the sensitivity steps cannot be computed, the page is told so for exactly this take and reference."""
    r = Hand()
    r.base()
    r.eng.fail = {"variants"}
    tid, n = r.take("inspect", 30, -20.2, 5)
    v, e = r.since(n, "variants"), [(m["code"], m.get("take_id"), m.get("applied_rev")) for m in r.since(n, "error")]
    check("an empty ladder with its reason", len(v) == 1 and (v[0]["reason"], v[0]["ladder"], v[0]["take_id"], v[0]["applied_rev"]) == ("error", [], tid, 1)
          and e == [("variants_failed", tid, 1)], (v, e))
    check("a tab that opens later does not wait for it either", (r.ctrl.hello_state()["last_variants"] or {}).get("reason") == "error")


def an_early_loss_is_not_hidden():
    """Sound lost right after the start, told before the take was in place, is not hidden by a loss told later at the take's end."""
    r = Hand()
    r.base()
    for early in (True, False):
        n, reserve, reset = r.mark(), r.session.reserve_label, r.ctrl.meter.reset

        def before(*a, **k):                                                # the first sample is chosen, the take is not in place yet
            r.ctrl.fail("input overflow (capture)", r.ring.write_idx + (SR // 10 if early else 0))
            return reserve(*a, **k)

        def after():                                                        # the take is in place, the pipeline has not looked yet
            reset()
            r.ctrl.fail("input overflow (capture)", r.ctrl._take.start + 30 * SR)
        r.session.reserve_label, r.ctrl.meter.reset = before, after
        r.ctrl.start_take("inspect")
        del r.session.reserve_label, r.ctrl.meter.reset
        r.mic.push(30.5, pause=0)
        r.ctrl._advance()
        r.step()
        t = [(m["event"], m.get("reason")) for m in r.since(n, "take")][-1]
        if early:
            check("lost 0.1 s after the start, and again at the end: no verdict", not r.since(n, "result") and t == ("cancel", "audio")
                  and "capture_audio" in r.codes(n), (t, r.codes(n)))
        else:
            check("lost right before the start, and at the end: it is judged", len(r.since(n, "result")) == 1 and "capture_audio" not in r.codes(n),
                  (t, r.codes(n)))


def a_preset_keeps_what_fits():
    """An example setup that replaces the reference removes old inspection takes only as far as the memory limit needs once the old
    reference is gone - not while both are counted."""
    keep = C.SESSION_MAX_S
    try:
        for limit, gone in ((220.0, []), (215.0, ["M01"])):
            C.SESSION_MAX_S = limit
            r = Hand(examples=None)
            r.take("normal", 60, -20, 1)
            r.setup(action="apply")                                         # the reference in force: 60 s
            for k in range(5):
                r.take("inspect", 30, -20, 20 + k)                          # M01-M05, 150 s: 210 s in all
            r.preset("base")                                                # 70 s in place of the 60 s: 220 s
            left = [t.label for t in r.session.recs.values() if t.role == "test"]
            total = sum(t.dur_s for t in r.session.recs.values())
            check(f"limit {limit:g} s: {'nothing' if not gone else ' '.join(gone)} removed for the example setup",
                  left == [f"M0{k}" for k in range(1, 6) if f"M0{k}" not in gone] and r.session.setup_total_s() == 70.0 and total <= limit,
                  (left, total))
    finally:
        C.SESSION_MAX_S = keep


def a_whole_take_survives_a_late_stop():
    """A stop after ten seconds keeps the take although the microphone paused for a moment; waiting for the tenth second ends in time
    with any input."""
    r = Hand()
    r.base()
    x = (np.random.default_rng(12).standard_normal(40 * SR) * 0.1).astype(np.float32)

    def ends(n):
        return [(m["event"], m.get("reason")) for m in r.since(n, "take")][1:]

    def stop_after_20(then=None):
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.say(x[:20 * SR], 1024)
        if then:
            then()
        r.ctrl.pause_now()
        r.mic.alive = True
        r.ctrl._advance()
        r.step()
        return n
    n = stop_after_20(lambda: setattr(r.ctrl._take, "last_adv", r.ctrl._take.last_adv - 1.12))
    res = r.since(n, "result")
    check("20 s without a loss, 1.12 s without a new block, then stop: the 20 s are judged", len(res) == 1 and ends(n) == [("done", "stop")]
          and res[0]["rec"]["dur_s"] == 20.0 and np.array_equal(r.session.get(res[0]["rec"]["id"]).audio, x[:20 * SR]), (ends(n), r.codes(n)))
    n = stop_after_20(lambda: setattr(r.mic, "alive", False))
    check("the same with a microphone that is gone at the stop: no verdict, as before", ends(n) == [("cancel", "audio")] and not r.since(n, "result"),
          ends(n))
    n = stop_after_20(lambda: r.ctrl.fail("input overflow (capture)", r.ctrl._take.start + 5 * SR))
    check("the same with sound lost inside: no verdict, as before", ends(n)[-1] == ("cancel", "audio") and not r.since(n, "result"), ends(n))

    class StuckFile(FakeMic):
        """A file that plays only when the test lets it - and after the stop never again."""
        sr_orig = end_abs = None

        def __init__(self, ring, data):
            super().__init__(ring)
            self.data, self.i, self.open = data, 0, False

        def info(self):
            return {"kind": "file", "src": "file", "id": "0", "label": "FILE"}

        def begin(self):
            self.i, self.open = 0, True
            return self.ring.write_idx

        def gate(self, run):
            self.open = bool(run)

        def play(self, seconds):
            for _ in range(round(seconds / 0.05)):
                if self.open:
                    self.ring.write(self.data[self.i:self.i + 2400])
                    self.i += 2400
            r.ctrl._advance()
    r.ctrl.src = StuckFile(r.ring, x[:30 * SR])
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.ctrl.src.play(9.9)
    r.ctrl.pause_now()                                                      # it waits for the tenth second, which does not come
    t0 = time.time()
    while r.ctrl._take is not None and time.time() - t0 < C.PAUSE_STALL_S + 1.5:
        r.ctrl._advance()
        time.sleep(0.02)
    took, why = time.time() - t0, r.ctrl.start_take("inspect")
    check("a file whose tenth second never comes: given up about a second after the stop, the next take starts",
          ends(n)[:2] == [("done", "stop"), ("cancel", "audio")] and took < C.PAUSE_STALL_S + 0.5 and why is None and "capture_audio" in r.codes(n),
          (ends(n), round(took, 2), why))


def a_save_that_cannot_start():
    """When the thread that writes a --save-dir file cannot be started, only that file is missing: the result goes out and the next take
    starts."""
    import contextlib
    import io
    with tempfile.TemporaryDirectory() as d:
        r = Hand(save_dir=Path(d))
        start, out = threading.Thread.start, io.StringIO()

        def no_saving(t):
            if t.name == "save":
                raise RuntimeError("can't start new thread")
            return start(t)
        threading.Thread.start = no_saving
        try:
            with contextlib.redirect_stdout(out):
                tid, n = r.take("inspect", 12, -20, 5)
        finally:
            threading.Thread.start = start
        res = r.since(n, "result")
        check("the result goes out, one line says the file is missing", len(res) == 1 and res[0]["rec"]["id"] == tid and r.ctrl.phase == "result"
              and r.ctrl._take is None and "cannot save" in out.getvalue() and not list(Path(d).glob("*.wav")), (r.ctrl.phase, r.codes(n), out.getvalue()[-160:]))
        check("the next take starts", r.ctrl.start_take("inspect") is None)


def a_reset_hands_out_each_name_once():
    """A normal take that another tab starts while the setup (or the session) is being cleared gets its name from the cleared setup or
    waits - two motors never get the same name."""
    for what in ("setup", "session"):
        r = Hand()
        real = "reset_setup" if what == "setup" else "reset_session"
        clear, other = getattr(r.session, real), []

        def cleared(*a, **k):                                               # the check is done, the clearing has not begun: another tab starts
            if not other:
                other.append(threading.Thread(target=lambda: other.append(r.ctrl.start_take("normal"))))
                other[0].start()
                other[0].join(0.3)
            return clear(*a, **k)
        setattr(r.session, real, cleared)
        r.ctrl.req(what, {"action": "reset"})
        r.step()
        other[0].join(5)
        delattr(r.session, real)
        if r.ctrl._take is not None:
            r.hear(r.ctrl._take.target_n / SR)
            r.step()
        r.step()
        for seed in (2, 3):
            r.take("normal", 60, -20, seed)
        names = [r.session.recs[i].label for i in r.session.normals]
        check(f"{what} cleared while another tab starts a normal take: every motor has its own name", len(names) >= 2 and len(set(names)) == len(names)
              and names[0] == "N1" and (other[1] is None or other[1][0] == "busy"), (names, other[1:]))


def a_loss_before_the_take_is_in_place():
    """A microphone take starts at the request, and every loss told after that moment is the take's own, however many come while the take is
    being put in place (the microphone writes on meanwhile, and the line of known losses is short): the take is cancelled, no verdict comes from
    lost sound."""
    r = Hand()
    r.base()
    n, reserve = r.mark(), r.session.reserve_label

    def callback(seconds, lost=False):                                      # like the microphone: a loss is told at the write position, then the block follows
        if lost:
            r.ctrl.fail("input overflow (capture)", r.ring.write_idx)
        r.mic.push(seconds, pause=0)

    def slow(*a, **k):                                                      # while the name is reserved: 0.1 s, a loss, 30 s on, then 256 losses
        callback(0.1)
        callback(29.9, lost=True)
        for _ in range(256):
            callback(0.01, lost=True)
        return reserve(*a, **k)
    r.session.reserve_label = slow
    r.ctrl.start_take("inspect")
    del r.session.reserve_label
    r.hear(30.5)
    r.step()
    t = [(m["event"], m.get("reason")) for m in r.since(n, "take")]
    check("257 losses told while a take was put in place are its own: it is cancelled, no verdict from lost sound", not r.since(n, "result")
          and t[-1:] == [("cancel", "audio")] and "capture_audio" in r.codes(n), (t, r.codes(n)))


def no_window_after_a_known_loss():
    """A 10 s window goes out only while no loss is known in the take up to its end: with sound lost at 19.9 s the window 10-20 s stays in, and
    the take ends without a verdict."""
    r = Hand()
    r.base()
    n = r.mark()
    r.ctrl.start_take("inspect")
    x = (np.random.default_rng(13).standard_normal(20 * SR) * 0.1).astype(np.float32)
    r.say(x[:int(19.9 * SR)], 480)                                          # windows 1-4 are cut ...
    r.step()                                                                # ... and go out
    r.ctrl.fail("input overflow (capture)", r.ring.write_idx)               # sound lost at 19.9 s
    r.say(x[int(19.9 * SR):], 480)                                          # the 20th second arrives: window 5 (10-20 s) is cut
    r.step()                                                                # the loop: what the engine finished first ...
    r.ctrl._check_audio()                                                   # ... then the audio check
    wins = [m["n_win"] for m in r.since(n, "window")]
    t = [(m["event"], m.get("reason")) for m in r.since(n, "take")]
    check("a loss at 19.9 s, then the 20th second: windows 1-4 only, then the take is cancelled", wins == [1, 2, 3, 4] and t[-1] == ("cancel", "audio")
          and not r.since(n, "result") and "capture_audio" in r.codes(n), (wins, t, r.codes(n)))


def the_rest_counts_when_it_was_written():
    """A stop short of the tenth second waits for the rest: the take is kept when the missing sound is written within PAUSE_STALL_S of the stop
    and dropped when it is written later - whenever the pipeline looks."""
    r = Hand()
    r.base()
    x = (np.random.default_rng(14).standard_normal(40 * SR) * 0.1).astype(np.float32)
    head, rest = x[:int(9.9 * SR)], x[int(9.9 * SR):10 * SR + 4800]

    def ends(n):
        return [(m["event"], m.get("reason")) for m in r.since(n, "take")][1:]

    class LateFile(FakeMic):
        """A file that writes only when the test plays it, and only while its gate is open."""
        sr_orig = end_abs = None

        def __init__(self, ring, data):
            super().__init__(ring)
            self.data, self.i, self.open = data, 0, False

        def info(self):
            return {"kind": "file", "src": "file", "id": "0", "label": "FILE"}

        def begin(self):
            self.i, self.open = 0, True
            return self.ring.write_idx

        def gate(self, run):
            self.open = bool(run)

        def play(self, seconds):
            for _ in range(round(seconds / 0.05)):
                if self.open:
                    self.ring.write(self.data[self.i:self.i + 2400])
                    self.i += 2400
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.say(head, 480)
    r.ctrl._take.last_adv -= 0.91                                           # the last block came 0.91 s before the stop
    r.ctrl.pause_now()
    time.sleep(0.12)
    r.ctrl._advance()                                                       # the pipeline looks while the rest is missing
    time.sleep(0.02)
    r.say(rest, 480)                                                        # the rest is written 0.14 s after the stop
    r.step()
    res = r.since(n, "result")
    check("microphone quiet for 0.91 s at the stop, the rest written 0.14 s after it: the take is kept, 10.0 s", len(res) == 1
          and res[0]["rec"]["dur_s"] == 10.0 and ends(n) == [("done", "stop")], (ends(n), r.codes(n)))
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.say(head, 480)
    r.ctrl.pause_now()
    time.sleep(0.14)
    for i in range(0, len(rest), 480):                                      # written 0.14 s after the stop ...
        r.ring.write(rest[i:i + 480])
    time.sleep(1.06)
    r.ctrl._advance()                                                       # ... looked at only 1.2 s after it
    r.step()
    res = r.since(n, "result")
    check("the rest written 0.14 s after the stop, looked at 1.2 s after it: kept", len(res) == 1 and res[0]["rec"]["dur_s"] == 10.0, (ends(n), r.codes(n)))
    for name in ("microphone", "file"):
        f = None
        if name == "file":
            f = r.ctrl.src = LateFile(r.ring, x[:30 * SR])
        n = r.mark()
        r.ctrl.start_take("inspect")
        f.play(9.9) if f else r.say(head, 480)
        r.ctrl._advance()
        r.ctrl.pause_now()
        time.sleep(1.03)
        f.play(0.15) if f else r.say(rest, 480)                             # written 1.03 s after the stop ...
        r.ctrl._advance()                                                   # ... and the pipeline looks at once
        r.step()
        check(f"{name}: the rest written 1.03 s after the stop is too late, although the pipeline had not looked yet",
              not r.since(n, "result") and ends(n) == [("done", "stop"), ("cancel", "audio")] and "capture_audio" in r.codes(n), (ends(n), r.codes(n)))
    r.ctrl.src = r.mic


def a_late_save_is_waited_for():
    """The file of a take that is in the ledger is written before the demo ends, also when the thread that writes it starts late: the wait counts
    it from the moment the take is registered, up to SAVE_WAIT_S."""
    with tempfile.TemporaryDirectory() as d:
        r = Hand(save_dir=Path(d))
        start, entered = threading.Thread.start, threading.Event()

        def late(t):
            if t.name == "save":
                entered.set()
                time.sleep(1.35)
            return start(t)
        threading.Thread.start = late
        try:
            r.ctrl.start_take("inspect")
            r.hear(12)
            r.ctrl.pause_now()
            r.ctrl._advance()
            th = threading.Thread(target=r.step)                            # the pipeline registers the take and hands it to the saver
            th.start()
            entered.wait(10)
            t0 = time.time()
            left = r.ctrl.wait_saves(C.SAVE_WAIT_S)
            took, files = time.time() - t0, list(Path(d).glob("*.wav"))
            th.join(10)
        finally:
            threading.Thread.start = start
        check("the save thread starts 1.35 s late: the wait covers it, the file is there", entered.is_set() and left == 0 and len(files) == 1,
              (left, round(took, 2), [p.name for p in files]))


def a_skipped_ladder_comes_back():
    """Every result on screen gets a last word on its sensitivity ladder: 'skipped' while a new take runs, and the ladder after all once that take
    ends without a result and the old result is on screen again."""
    r = Hand()
    r.base()
    for cancel_first in (False, True):
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.hear(30)
        r.engine()                                                          # the analysis is done ...
        gate = threading.Event()
        r.ctrl.pool.submit(gate.wait, 10)                                   # ... and the engine is busy for a moment
        r.ctrl._handle_reqs()                                               # the result goes out, its ladder waits behind
        res = r.since(n, "result")
        tid = res[-1]["rec"]["id"] if res else None
        r.ctrl.start_take("inspect")                                        # the next take starts at once
        gate.set()
        r.engine()                                                          # the ladder is skipped for it
        if cancel_first:
            r.ctrl.cancel_now("user")                                       # that take is cancelled before the skip is handled
        r.step()
        mine = [m.get("reason") for m in r.since(n, "variants") if m.get("take_id") == tid]
        if not cancel_first:
            check("a new take starts before the ladder of the result on screen: the ladder is told skipped", mine == ["skipped"]
                  and (r.ctrl.hello_state()["last_variants"] or {}).get("reason") == "skipped", mine)
            r.ctrl.cancel_now("user")                                       # that take ends without a result: the old one is on screen again
            r.step()
            mine = [m.get("reason") for m in r.since(n, "variants") if m.get("take_id") == tid]
        lv = r.ctrl.last_variants or {}
        check(f"{'cancelled before the skip was handled' if cancel_first else 'then the take is cancelled'}: the ladder comes after all",
              mine == ["skipped", None] and lv.get("take_id") == tid and lv.get("reason") is None and len(lv.get("ladder") or []) > 0, (mine, lv.get("reason")))


def a_take_starts_at_the_request():
    """A microphone take starts with the sound that arrives when it is asked for, also when putting it in place has to wait for the session
    (another thread holds its lock): what the microphone writes meanwhile is part of the take."""
    r = Hand()
    r.base()
    held = threading.Event()

    def busy():                                                             # someone else holds the session while the microphone goes on
        with r.session.lock:
            held.set()
            time.sleep(0.3)
            r.mic.push(0.4, pause=0)
    t = threading.Thread(target=busy)
    t.start()
    held.wait(5)
    n, w0 = r.mark(), r.ring.write_idx
    r.ctrl.start_take("inspect")
    t.join(5)
    start = r.ctrl._take.start if r.ctrl._take is not None else None
    r.hear(9.7)                                                             # 10.1 s after the request
    r.ctrl.pause_now()
    r.ctrl._advance()
    r.step()
    res = r.since(n, "result")
    check("the session is held 0.7 s when a take is asked for, 0.4 s of sound come meanwhile: the take starts at the request, a stop 10.1 s "
          "after it keeps it", start == w0 and len(res) == 1 and res[0]["rec"]["dur_s"] == 10.1,
          (None if start is None else (start - w0) / SR, [(m["event"], m.get("reason")) for m in r.since(n, "take")]))


def the_stop_is_fixed_when_it_is_pressed():
    """A stop short of the tenth second fixes, at the moment it is pressed, where the take ends and by when the rest must have come in
    (PAUSE_STALL_S): a device that answers late during the stop does not move that deadline, a writer that is slow to return after its block came
    in does not make the block late, and the pipeline, looking at that very moment, does not close the file before the rest has played."""
    r = Hand()
    r.base()
    P = importlib.import_module("app.pipeline")
    x = (np.random.default_rng(15).standard_normal(40 * SR) * 0.1).astype(np.float32)
    head, rest = x[:int(9.9 * SR)], x[int(9.9 * SR):10 * SR + 4800]

    def ends(n):
        return [(m["event"], m.get("reason")) for m in r.since(n, "take")][1:]
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.say(head, 480)
    r.ctrl.pause_now()
    time.sleep(0.85)
    write = r.audio.RingBuffer.write

    def held_up(self, block, gen=None):                                     # the block is in the ring; its writer is held up before it returns
        ok = write(self, block, gen)
        time.sleep(0.3)
        return ok
    r.audio.RingBuffer.write = held_up
    try:
        r.ring.write(rest)                                                  # the rest comes in 0.85 s after the stop ...
    finally:
        r.audio.RingBuffer.write = write
    r.ctrl._advance()                                                       # ... and the pipeline sees it 1.15 s after the stop
    r.step()
    res = r.since(n, "result")
    check("the rest came in 0.85 s after the stop and its writer was held up 0.3 s: kept, 10.0 s", len(res) == 1 and res[0]["rec"]["dur_s"] == 10.0
          and ends(n) == [("done", "stop")], (ends(n), r.codes(n)))
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.say(head, 480)
    asked, t0 = [], time.monotonic()

    def slow_alive():                                                       # the device takes 0.3 s to answer whether it is still there
        asked.append(1)
        time.sleep(0.3)
        return True
    r.mic.is_alive = slow_alive
    try:
        r.ctrl.pause_now()
    finally:
        del r.mic.is_alive
    time.sleep(max(0.0, t0 + 1.1 - time.monotonic()))
    r.say(rest, 480)                                                        # the rest comes 1.1 s after the stop was pressed
    r.step()
    check("the stop took 0.3 s (the device answered late), the rest came 1.1 s after it was pressed: too late", asked and not r.since(n, "result")
          and ends(n) == [("done", "stop"), ("cancel", "audio")] and "capture_audio" in r.codes(n), (ends(n), r.codes(n)))
    slot, looks = P.LiveTake.__dict__["state"], []

    class Look:
        """The state of a take - and the pipeline thread looking at the take the moment it becomes finishing."""

        def __get__(self, obj, cls=None):
            return self if obj is None else slot.__get__(obj, cls)

        def __set__(self, obj, v):
            slot.__set__(obj, v)
            if v == P.FINISHING:
                t = threading.Thread(target=r.ctrl._advance)
                t.start()
                t.join(0.2)                                                 # it runs on until it needs the lock that the stop holds
                looks.append(t)
    f = r.ctrl.src = GateFile(r.ring, x[:30 * SR])
    n = r.mark()
    r.ctrl.start_take("inspect")
    f.play(9.9)
    r.ctrl._advance()
    P.LiveTake.state = Look()
    try:
        r.ctrl.pause_now()
    finally:
        P.LiveTake.state = slot
    for t in looks:
        t.join(5)
    f.play(1.0)
    r.ctrl._advance()
    r.step()
    res = r.since(n, "result")
    check("a file stopped at 9.9 s while the pipeline looks at that very moment: it plays on to the tenth second", looks and len(res) == 1
          and res[0]["rec"]["dur_s"] == 10.0 and ends(n) == [("done", "stop")], (ends(n), r.codes(n), f.i / SR))
    r.ctrl.src = r.mic


def a_file_stops_when_another_is_picked():
    """Picking another input stops the file that plays at that moment and drops its take, also when the new input then fails to open: no result
    of the old file comes after the pick, and a tab that joins later is not shown one. A microphone take goes on until the new input is there."""
    r = Hand()
    x = (np.random.default_rng(16).standard_normal(30 * SR) * 0.1).astype(np.float32)
    f = r.ctrl.src = GateFile(r.ring, x)
    n = r.mark()
    r.ctrl.start_take("inspect")
    f.play(29.9)
    r.ctrl._advance()
    r.ctrl.begin_switch()                                                   # another file is picked; opening it takes long ...
    f.play(1.0)                                                             # ... while the old one would play to its end
    r.ctrl._advance()
    r.step()
    r.ctrl.switch_failed(None, [], "input switch failed: cannot open")      # ... and then it fails
    hs = r.ctrl.hello_state()
    t = [(m["event"], m.get("reason")) for m in r.since(n, "take")]
    check("a file plays at 29.9 s when another one is picked that cannot be opened: it stops at the pick, no result, none in hello",
          t == [("start", None), ("cancel", "source")] and not f.open and not r.since(n, "result") and hs["last_result"] is None
          and hs["phase"] == "standby" and r.codes(n) == ["input_switch_failed"], (t, r.codes(n), hs["phase"]))
    r.ctrl.src = r.mic
    n = r.mark()
    r.ctrl.start_take("inspect")
    r.hear(5)
    r.ctrl.begin_switch()
    r.hear(1)
    r.ctrl.switch_failed(None, [], "input switch failed: cannot open")
    dv = r.since(n, "device")
    check("the same with a microphone take: it goes on", r.ctrl._take is not None and r.ctrl._take.state == "listening" and dv
          and not dv[-1].get("standby") and [m["event"] for m in r.since(n, "take")] == ["start"], [m["type"] for m in r.since(n)])
    r.ctrl.cancel_now()


def the_result_on_screen_again():
    """A take that ends without a result (cancelled, too short) brings back the result shown before it, as the page shows it: the server is on
    the result screen again - in hello, for a tab that is refused, for the next reference (which judges it again) - and the ladder skipped for it
    comes then. A result kept behind a switch that ends in standby is not on screen: its ladder is not made."""
    r = Hand()
    r.base()

    def skipped(handle=True):                                               # a result whose ladder the next take skips; that take runs on
        n = r.mark()
        r.ctrl.start_take("inspect")
        r.hear(30)
        r.engine()
        gate = threading.Event()
        r.ctrl.pool.submit(gate.wait, 10)
        r.ctrl._handle_reqs()                                               # the result goes out, its ladder waits behind
        res = r.since(n, "result")
        r.ctrl.start_take("inspect")
        gate.set()
        r.engine()                                                          # the ladder is skipped for the next take ...
        if handle:
            r.step()                                                        # ... and that is told
        return (res[-1]["rec"]["id"] if res else None), n

    def ladder(tid, n):
        return [m.get("reason") for m in r.since(n, "variants") if m.get("take_id") == tid]
    for how in ("cancelled", "too short"):
        tid, n = skipped()
        if how == "cancelled":
            r.ctrl.cancel_now("user")
        else:
            r.hear(4)
            r.ctrl.pause_now()
        r.step()
        hs, m = r.ctrl.hello_state(), r.mark()
        r.ctrl.tell_source("tab", ("source_changed", "the input was changed"), [])
        told = [(x["type"], x.get("standby")) for x in r.since(m) if x.get("_to") == "tab"]
        shown = [x["rec"]["id"] for x in r.since(m, "result") if x.get("_to") == "tab"]
        check(f"the next take is {how}: the result is on screen again - in hello, for a refused tab - and its skipped ladder comes",
              hs["phase"] == "result" and ((hs["last_result"] or {}).get("rec") or {}).get("id") == tid
              and told == [("error", None), ("device", None), ("paused", None), ("result", None)] and shown == [tid]
              and ladder(tid, n) == ["skipped", None], (hs["phase"], told, ladder(tid, n)))
        m = r.mark()
        r.setup(action="apply")
        rj, cl = r.since(m, "result"), [x["reason"] for x in r.since(m, "result_clear")]
        check(f"the next take is {how}, then a new reference: that result is judged again", cl == ["reference"] and len(rj) == 1
              and rj[0]["rec"]["id"] == tid and rj[0].get("rejudged"), (cl, len(rj)))
    tid, n = skipped(handle=False)
    r.ctrl.req_source_switch()                                              # the input is switched before the skip is handled, and the result
    r.ctrl.set_source(r.mic, [], clear=False)                               # stays behind that switch, which ends in standby
    r.step()
    check("a result kept behind a switch that ends in standby: not on screen, its ladder is not made", r.ctrl.hello_state()["phase"] == "standby"
          and ladder(tid, n) == ["skipped"], ladder(tid, n))


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# scripts around the server (run.sh · setup.sh · doctor.py · --warm-cache), in throw-away folders
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
STAND_IN = """#!/bin/sh
# stands in for the venv python: writes down what it was asked to run, with the offline switch it got and whether .ready was there
case "$1" in
  -c) case "$2" in *sysconfig*) echo "$FAKE_HOME/site" ;; esac; exit 0 ;;
  -V) echo "Python 3.12.0"; exit 0 ;;
  -m) echo "pip $3 HF=${HF_HUB_OFFLINE-unset}" >> "$FAKE_HOME/log"; exit 0 ;;
  -) exit 0 ;;
esac
r=no; if [ -f "$FAKE_HOME/.ready" ]; then r=yes; fi
echo "$(basename "$1") ${2:-} HF=${HF_HUB_OFFLINE-unset} ready=$r" | tr -s ' ' >> "$FAKE_HOME/log"
case " $* " in *" $FAKE_FAILS "*) exit 1 ;; esac
exit 0
"""


def _bash(code, home, **env):
    """Run bash code in `home` -> (exit code, output). HF_HUB_OFFLINE is only set when the test sets it."""
    e = {k: v for k, v in os.environ.items() if k not in ("HF_HUB_OFFLINE", "SKIP_DOCTOR", "SKIP_SELFTEST", "SKIP_WARMUP", "SETUP_NO_MIC",
                                                          "MOTOR_LIBRARY", "PYTHON", "DAL_PATH")}
    e.update({"FAKE_HOME": str(home), "FAKE_FAILS": "nothing", **env})
    p = subprocess.run(["bash", "-c", code], cwd=str(home), env=e, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def _fake_repo(home):
    """run.sh, setup.sh and common.sh of this repo around a stand-in python."""
    for d in (".venv/bin", "tools", "site", "web/assets/examples", ".selftest_examples", "dal/DAL/models"):
        (home / d).mkdir(parents=True)
    for f in ("run.sh", "setup.sh", "common.sh"):
        (home / f).write_text((ROOT / f).read_text(encoding="utf-8"), encoding="utf-8")
    for f in ("tools/make_examples.py", "web/assets/examples/examples.json", ".selftest_examples/examples.json", "dal/DAL/models/echo_wrapper.py"):
        (home / f).write_text("")
    py = home / ".venv/bin/python"
    py.write_text(STAND_IN)
    py.chmod(0o755)
    return py


def running_demo_and_its_copy():
    """A folder that was copied while its demo runs does not stop that demo - neither with a lock of this version (it names its
    folder) nor with one of the version before (five lines: there the running process is asked)."""
    m, doctor = importlib.import_module("app.main"), _load("doctor_v2", ROOT / "doctor.py")
    import types
    with tempfile.TemporaryDirectory() as d:
        a, b, gap, old, link = (Path(d) / x for x in ("a", "b", "my demo/run it", "old place", "link"))
        for x in (a, gap, old):
            x.mkdir(parents=True)
            (x / "run.py").write_text("import time\ntime.sleep(120)\n")
        b.mkdir()
        os.link(a / "run.py", b / "run.py")                                  # a copy that shares its files with the original (cp -al)
        link.symlink_to(a)
        ps = []

        def demo(*cmd, cwd=None):
            ps.append(subprocess.Popen([sys.executable, *map(str, cmd)], cwd=cwd))
            time.sleep(0.2)
            return ps[-1]

        def lock(where, p, here=None):
            cmd, start = m._ps_identity(p.pid)
            (where / ".run.lock").write_text("\n".join([str(p.pid), "8766", sys.executable, cmd, start] + ([] if here is None else [str(here)])) + "\n")

        def stop(where):
            code, out = _bash(f'set -euo pipefail; . "{ROOT}/common.sh"; stop_demo "{where}"', d)
            return code, " ".join(out.split())

        def seen(where):
            return doctor._our_running_demo(types.SimpleNamespace(REPO=where.resolve()), 8766)

        def untouched(name, where, p):
            (code, out), gone = stop(where), not (where / ".run.lock").exists()
            time.sleep(0.2)
            check(name, code == 0 and p.poll() is None and gone and "left alone" in out and d not in out, out)

        def stopped(name, where, p):
            code, out = stop(where)
            check(name, code == 0 and p.wait(5) is not None and not (where / ".run.lock").exists() and d not in out, out)
        try:
            p = demo(a / "run.py", "--source", "file")
            lock(a, p, a.resolve())
            lock(b, p, a.resolve())                                          # the copy
            check("doctor: the copied lock is not our demo", seen(b) is None and seen(a) == p.pid, (seen(b), seen(a)))
            untouched("stop in the copy: no signal, only the copied lock goes", b, p)
            stopped("stop in the folder itself, by another path", link, p)
            p = demo(a / "run.py", "--source", "file", "--no-browser")
            lock(a, p)
            lock(b, p)
            check("doctor, older lock: the copied one is not our demo", seen(b) is None and seen(a) == p.pid, (seen(b), seen(a)))
            untouched("older lock, stop in the copy: no signal", b, p)
            check("its own lock is still there", (a / ".run.lock").exists() and seen(a) == p.pid)
            stopped("older lock, stop in the folder itself", link, p)
            p = demo(gap / "run.py", "--port", "8766")
            lock(gap, p)
            lock(b, p)
            untouched("older lock, a folder with blanks in its name: the copy", b, p)
            stopped("older lock, a folder with blanks in its name", gap, p)
            p = demo("run.py", cwd=a)
            lock(a, p)
            lock(b, p)
            untouched("older lock, started as 'python run.py': the copy", b, p)
            stopped("older lock, started as 'python run.py'", a, p)
            p = demo(old / "run.py")
            old.rename(Path(d) / "new place")
            lock(Path(d) / "new place", p)
            untouched("older lock, no proof where the demo runs: no signal", Path(d) / "new place", p)
            lock(b, p, "/a/folder/that/was/moved")
            untouched("a lock of a folder that is gone", b, p)
        finally:
            for p in ps:
                if p.poll() is None:
                    p.kill()
                p.wait()


def offline_and_warm_up():
    """Only the embedding step of setup may go online; the warm-up comes last and never fails the setup."""
    with tempfile.TemporaryDirectory() as d:
        h = Path(d)
        py = _fake_repo(h)
        env = {"PYTHON": str(py), "DAL_PATH": str(h / "dal")}

        def setup(**more):
            for f in ("log", ".ready"):
                (h / f).unlink(missing_ok=True)
            code, out = _bash("bash setup.sh", h, **{**env, **more})
            return code, out, [x for x in (h / "log").read_text().splitlines() if not x.startswith("pip")]
        code, out, log = setup()
        check("setup: eight steps, offline after the embedding, warm-up after .ready", code == 0 and "[8/8]" in out and log == [
            "warm_embedding.py HF=unset ready=no", "make_examples.py HF=1 ready=no", "make_examples.py --selftest-set HF=1 ready=no",
            "doctor.py HF=1 ready=no", "run.py --selftest HF=1 ready=no", "run.py --warm-cache HF=1 ready=yes"] and "Environment ready" in out, log)
        code, out, log = setup(HF_HUB_OFFLINE="1")
        check("an explicit HF_HUB_OFFLINE=1 reaches the embedding step", code == 0 and log[0] == "warm_embedding.py HF=1 ready=no", log[0])
        code, out, log = setup(FAKE_FAILS="--warm-cache")
        check("a warm-up that fails is a warning", code == 0 and (h / ".ready").exists() and "warm-up did not finish" in out and "Environment ready" in out, out[-300:])
        code, out, log = setup(FAKE_FAILS=str(h / "tools/warm_embedding.py"))
        check("no embedding: still offline afterwards", code == 0 and (h / ".lock/embedding").read_text() == "off\n" and log[-1] == "run.py --warm-cache HF=1 ready=yes", log[-1])
        code, out, log = setup(SKIP_WARMUP="1", SKIP_SELFTEST="1")
        check("skipping: no warm-up, and no .ready without the selftest", code == 0 and not any("warm-cache" in x for x in log) and not (h / ".ready").exists()
              and "not verified" in out, log)

        (h / "setup.sh").write_text('echo "setup HF=${HF_HUB_OFFLINE-unset}"\n')
        (h / ".lock/embedding").write_text("off\n")
        code, out = _bash('printf "%s\\n" "$(. ./common.sh; ready_key .)" > .ready; bash run.sh --source file', h, **env)
        check("run.sh starts the app offline, also without an embedding", code == 0 and (h / "log").read_text().splitlines()[-1] == "run.py --source HF=1 ready=yes",
              (code, out[-200:]))
        _bash("bash run.sh --source file", h, HF_HUB_OFFLINE="0", **env)
        check("unless the variable is set", (h / "log").read_text().splitlines()[-1] == "run.py --source HF=0 ready=yes")
        (h / ".ready").unlink()
        code, out = _bash("bash run.sh --source file", h, **env)
        check("run.sh does not switch setup offline", code == 0 and "setup HF=unset" in out and (h / "log").read_text().splitlines()[-1].startswith("run.py --source HF=1"), out[-200:])

    import contextlib
    import io
    import types
    warm = _load("warm_embedding_v2", ROOT / "tools" / "warm_embedding.py")
    asked, keep, argv, sub = [], os.environ.get("HF_HUB_OFFLINE"), sys.argv, warm.subprocess
    warm.subprocess = types.SimpleNamespace(PIPE=-1, DEVNULL=-3, STDOUT=-2, run=lambda *a, env=None, **k: (
        asked.append((env or {}).get("HF_HUB_OFFLINE")), types.SimpleNamespace(returncode=1, stdout="not here", stderr=""))[1])
    sys.argv = ["warm_embedding.py"]
    try:
        out = io.StringIO()
        for v in ("1", None):
            os.environ.pop("HF_HUB_OFFLINE", None)
            if v:
                os.environ["HF_HUB_OFFLINE"] = v
            with contextlib.redirect_stdout(out):
                code = warm.main()
            asked.append(code)
    finally:
        warm.subprocess, sys.argv = sub, argv
        os.environ.pop("HF_HUB_OFFLINE", None)
        if keep is not None:
            os.environ["HF_HUB_OFFLINE"] = keep
    check("the embedding step itself: no download when told to stay offline", asked[:2] == ["1", 1] and asked[2] == "1" and asked[3] != "1" and asked[-1] == 1
          and "nothing was downloaded" in out.getvalue(), asked)

    m = importlib.import_module("app.main")
    made = []

    def factory():
        made.append(_load("stub_engine_v2", ROOT / "tests" / "stub_engine.py").StubEngine())
        real = made[-1].apply
        made[-1].apply = lambda *a: (_ for _ in ()).throw(RuntimeError("one preset fails")) if len(a[1]) == 1 else real(*a)
        return made[-1]
    m.ENGINE_FACTORY, out = factory, io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = m.warm_cache()
    finally:
        m.ENGINE_FACTORY = None
    lines = out.getvalue().splitlines()
    names = [x for x in importlib.import_module("app.session").Session().preset_names() if x != "clear"]
    check("--warm-cache: one line per preset, a failing one does not stop the rest", code == 0 and [x for x in lines if "preset" in x and "WARN" in x] ==
          ["[warm] WARN preset 1/4 base: RuntimeError: one preset fails - skipped"] and all(any(f" {n} " in x and "ready" in x for x in lines) for n in names[1:])
          and any("22/22 ready" in x for x in lines), lines)
    check("and every example is analysed once", len([c for c in made[0].calls if c[0] == "analyse"]) == 22, len(made[0].calls))


def no_paths_in_the_output():
    """Where the recordings are stays out of the default output."""
    import types
    m = importlib.import_module("app.main")
    with tempfile.TemporaryDirectory(prefix="customer_") as d:
        p = Path(d) / "line7" / "motor.wav"
        p.parent.mkdir()

        def start(f):
            try:
                m.make_pipeline(types.SimpleNamespace(source="file", file=str(f), library=None, save_dir=None), lambda *a: None)
            except SystemExit as e:
                return str(e)
            return "started"
        text = start(p)
        quiet = lambda t: not any(x in t for x in ("motor.wav", "line7", "customer_"))        # noqa: E731
        check("a missing --file: no folder and no name", "audio file not found: the one given with --file" in text and quiet(text), text[:120])
        p.write_bytes(b"not a wav")
        text = start(p)
        check("an unreadable --file: only the reason", text.startswith("cannot open the audio file: ") and quiet(text) and len(text) > 35, text)
        text = start("motorA_nothing")
        check("a mistyped example id is not repeated either", "audio file not found" in text and "nothing" not in text, text[:120])
        (p.parent / "other.wav").write_bytes(b"also broken")
        for more, shown in ((), False), (("--list-bad",), True):
            q = subprocess.run([sys.executable, str(ROOT / "doctor.py"), "--skip-audio", "--skip-engine", "--library", str(p.parent), "--port", str(free_port()), *more],
                               capture_output=True, text=True, cwd=str(ROOT), timeout=90)
            text = q.stdout + q.stderr
            check(f"doctor {' '.join(more) or '(default)'}: the folder is {'shown' if shown else 'not shown'}", ("line7" in text) == shown and ("motor.wav" in text) == shown
                  and "recordings folder" in text and "Traceback" not in text, [x for x in text.splitlines() if "recordings" in x])
        gone = str(p.parent / "nowhere")
        q = subprocess.run([sys.executable, str(ROOT / "doctor.py"), "--skip-audio", "--skip-engine", "--library", gone], capture_output=True, text=True,
                           cwd=str(ROOT), timeout=90)
        check("doctor: a folder that is missing", "line7" not in q.stdout + q.stderr and "not found" in q.stdout, [x for x in q.stdout.splitlines() if "recordings" in x])


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# server part (real engine)
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════════
def free_port():
    for p in list(range(19300, 19320)) + [0]:
        with socket.socket() as k:
            try:
                k.bind(("127.0.0.1", p))
                return k.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


class Tab(Inbox):
    """One browser tab: a WebSocket with a reader thread."""

    def __init__(self, port):
        super().__init__()
        from websockets.sync.client import connect
        self.ws, self.closed = connect(f"ws://127.0.0.1:{port}/ws", max_size=None, open_timeout=10), False
        threading.Thread(target=self._read, daemon=True).start()
        self.hello = self.wait(is_("hello"), 0, 10)[1]

    def _read(self):
        try:
            for raw in self.ws:
                self.add(json.loads(raw, parse_constant=_no_const))
        except Exception as e:
            self.add({"type": "_reader_failed", "msg": f"{type(e).__name__}: {e}"})
        self.closed = True

    def send(self, cmd, **kw):
        self.ws.send(json.dumps(dict(kw, cmd=cmd)))

    def close(self):
        self.ws.close()

    def preset(self, name, timeout=90):
        n = self.mark()
        self.send("preset", name=name)
        return self.wait(lambda m: m["type"] == "setup" and m["busy"] is None, n, timeout)[1]

    def rev(self):
        """The number of the input this tab was told last."""
        return self.since(0, "hello", "device")[-1]["source_rev"]

    def resume(self):
        """What the page does for 'start': the number of the input it was told last goes along."""
        self.send("resume", source_rev=self.rev())

    def replay(self, start=True):
        """What the page does for 'listen again': the number of the input it was told last goes along."""
        self.send("replay", start=start, source_rev=self.rev())

    def record(self, role, **kw):
        """What the page does for 'record a setup take': the number of the input it was told last goes along, as with a start."""
        self.send("setup", action="record", role=role, source_rev=self.rev(), **kw)

    def inspect(self, sid, kind="example", timeout=60):
        """What the page does for 'pick a file': choose it and listen, in one step -> (result, take start message, mark)."""
        n = self.mark()
        self.send("source", kind=kind, id=sid, start=True)
        _, s = self.wait(is_("take", event="start"), n, 10)
        # its own result: right after a preset the recording on screen is judged again, and that result comes first
        _, res = self.wait(lambda m: m["type"] == "result" and s and m["rec"]["id"] == s["take_id"], n, timeout)
        return res, s, n


class SimMic(threading.Thread):
    """Server 3: a microphone without hardware - steady noise, PACE times faster than real time. Input 1 is 8 dB louder."""

    top = 1                                                                 # the highest input number

    def __init__(self, ring, on_error=None, device=None):
        super().__init__(daemon=True)
        self.ring, self.index = ring, int(device or 0)
        if self.index > self.top:
            raise RuntimeError("no such input")
        self.eof, self.halt = threading.Event(), threading.Event()

    def run(self):
        rng, gain, n, due = np.random.default_rng(self.index), 0.1 * (2.5 if self.index else 1.0), SR // 20, time.perf_counter()
        while not self.halt.is_set():
            self.ring.write(np.clip(rng.standard_normal(n) * gain, -0.99, 0.99).astype(np.float32))
            due += n / SR / PACE
            time.sleep(max(0.0, due - time.perf_counter()))

    def stop(self):
        self.halt.set()

    def info(self):
        return {"kind": "mic", "name": f"sim {self.index}", "sr": SR, "channels": 1, "index": self.index}

    @staticmethod
    def inputs():
        return [{"index": i, "name": f"sim {i}", "channels": 1, "default": i == 0, "hint": False} for i in (0, 1)]


class FragileMic(SimMic):
    """Server 6: an input that only one object can hold at a time (a device that is opened exclusively). Input 1 cannot start - and as it fails, the
    window cutter, which follows it since the switch began, ends with it and cannot be started again once (FragileSlicer). Input 2 cannot start
    either, but leaves the window cutter alone: the old input comes back, and putting it in place takes 0.6 s (_fragile_inputs)."""
    held, broken, back = set(), threading.Event(), threading.Event()
    top = 2

    def __init__(self, ring, on_error=None, device=None):
        super().__init__(ring, on_error, device)
        if self.index in FragileMic.held:
            raise RuntimeError("device busy")
        FragileMic.held.add(self.index)
        self.gen = None

    def start(self):
        if self.index == 1:
            self.eof.set()
            time.sleep(0.3)
            FragileMic.broken.set()
            raise RuntimeError("input 1 cannot start")
        if self.index == 2:
            time.sleep(0.3)
            FragileMic.back.set()
            raise RuntimeError("input 2 cannot start")
        self.gen = self.ring.claim()
        super().start()

    def run(self):
        rng, n, due = np.random.default_rng(self.index), SR // 20, time.perf_counter()
        while not self.halt.is_set():
            self.ring.write(np.clip(rng.standard_normal(n) * 0.1, -0.99, 0.99).astype(np.float32), self.gen)
            due += n / SR / PACE
            time.sleep(max(0.0, due - time.perf_counter()))

    def stop(self):
        super().stop()
        FragileMic.held.discard(self.index)


def _fragile_inputs():
    """Server 6 (--fragile-inputs): FragileMic as the microphone, a window cutter that cannot start right after input 1 failed, an old input that
    takes 0.6 s to be in place after input 2 failed, and the ring position and the input number in every status (ring_w, source_rev)."""
    app_main, audio = importlib.import_module("app.main"), importlib.import_module("app.audio")
    P = importlib.import_module("app.pipeline").Pipeline

    class FragileSlicer(audio.WindowSlicer):
        def start(self):
            if FragileMic.broken.is_set():
                FragileMic.broken.clear()
                raise RuntimeError("the window cutter cannot start")
            super().start()
    audio.MicSource, app_main.WindowSlicer = FragileMic, FragileSlicer
    status, src = P.status, P.src
    P.status = lambda self: dict(status(self), ring_w=self.ring.write_idx, source_rev=self.source_rev)

    def slow_back(self, v):
        src.fset(self, v)
        if isinstance(v, FragileMic) and FragileMic.back.is_set():         # the old input is in place again - the failure is not handled yet
            FragileMic.back.clear()
            time.sleep(0.6)
    P.src = property(src.fget, slow_back)


class Server:
    def __init__(self, args, wrap=False):
        self.port = free_port()
        self.log = tempfile.TemporaryFile("w+")
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        env.pop("MOTOR_LIBRARY", None)
        cmd = [sys.executable] + ([str(Path(__file__).resolve()), "--serve"] if wrap else [str(ROOT / "run.py")])
        self.t0 = time.time()
        self.p = subprocess.Popen(cmd + ["--port", str(self.port), "--no-browser"] + args, cwd=str(ROOT), env=env,
                                  stdout=self.log, stderr=subprocess.STDOUT)
        while time.time() - self.t0 < 90 and self.p.poll() is None:
            try:
                self.get("/")
                break
            except (urllib.error.HTTPError, OSError) as e:
                if isinstance(e, urllib.error.HTTPError):      # it answers (the page itself may be missing)
                    break
                time.sleep(0.2)
        self.start_s = time.time() - self.t0

    def get(self, path, headers=None):
        """(status, headers, body); an HTTP error status is returned, not raised."""
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=60) as f:
                return f.status, f.headers, f.read()
        except urllib.error.HTTPError as e:
            if path == "/":
                raise
            return e.code, e.headers, e.read()

    def text(self):
        self.log.flush()
        self.log.seek(0)
        return self.log.read()

    def stop(self, sig=signal.SIGTERM, timeout=15):
        if self.p.poll() is None:
            self.p.send_signal(sig)
            try:
                self.p.wait(timeout)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        return self.p.returncode


def server_real_time():
    lock = ROOT / ".run.lock"
    s = Server(["--source", "file", "--file", "normal_07"])
    try:
        check("run.py answers", s.p.poll() is None, f"{s.start_s:.1f} s" if s.p.poll() is None else s.text()[-600:])
        code, hd, page = s.get("/")
        srcs = re.findall(r'<script src="([^"]+)"', page.decode("utf-8"))
        got = [s.get("/" + u) for u in srcs]
        check("the page names each script by its version and nothing is kept without asking", code == 200 and hd.get("Cache-Control") == "no-cache"
              and len(srcs) >= 8 and all(re.fullmatch(r"js/[\w.-]+\.js\?v=[0-9a-f]+-[0-9a-f]+", u) for u in srcs)
              and all(c == 200 and h.get("Cache-Control") == "no-cache" and len(b) > 200 for c, h, b in got), srcs[:2])
        code, hd, _ = s.get("/" + srcs[0], headers={"If-None-Match": got[0][1].get("ETag") or ""}) if srcs else (0, {}, b"")
        check("an unchanged script is answered with 304", code == 304 and hd.get("Cache-Control") == "no-cache", code)
        mine = lock.read_text().split("\n") if lock.exists() else [""]
        check("lock file: pid, port, python, command, start time, folder", mine[0] == str(s.p.pid) and mine[1] == str(s.port) and len(mine) >= 6
              and all(mine[2:5]) and mine[5] == str(ROOT.resolve()), mine)
        a = Tab(s.port)
        h = a.hello
        want = ("build", "ev", "sr", "device", "source", "source_rev", "source_kind", "inputs", "sources", "presets", "embedding", "engine", "ana", "takes", "disp", "dial", "ab",
                "map_axis_deg", "diff_margin_db", "inject", "lead_s", "paused", "rev", "phase", "purpose", "take", "setup", "session", "last_result", "last_variants")
        check("hello has every field", all(k in h for k in want), [k for k in want if k not in h])
        check("hello values", h["ana"] == {"win_s": 10.0, "hop_s": 2.5} and h["takes"]["ref_s"] == 60.0 and h["takes"]["min_s"] == 10.0
              and h["paused"] and h["phase"] == "standby" and h["take"] is None and h["setup"]["state"] == "s0"
              and h["presets"] == ["base", "range", "faults", "range_samples", "clear"] and h["dial"]["margins"] == {"-1": 1.5, "0": 1.25, "1": 1.0}
              and h["device"]["id"] == "normal_07" and h["source"] == h["device"] and h["source_rev"] == h["device"]["rev"] >= 1,
              {k: h[k] for k in ("ana", "takes", "phase", "presets", "source_rev")})
        check("embedding state is told", isinstance(h["embedding"], bool) and (h["embedding"] or "embedding (ECHO) is OFF" in s.text()),
              f"embedding {h['embedding']}")
        t = time.time()
        st = a.preset("base")
        check("preset base -> one-motor reference", st and st["state"] == "base" and st["applied"]["n_motor"] == 1 and st["noise"]["done"]
              and st["applied"]["axes"] and len(st["applied"]["axes"]) == 5, f"{time.time() - t:.1f} s")
        n, t = a.mark(), time.time()
        a.send("source", kind="example", id="motorA_later", start=True)
        _, tk = a.wait(is_("take", event="start"), n, 5)
        check("picking a file starts listening at once", tk and time.time() - t < 1.5 and tk["purpose"] == "inspect" and tk["motor"], f"{time.time() - t:.2f} s")
        a.wait(is_("window", idx=1), n, 25)
        b = Tab(s.port)                                      # a second tab in the middle of the take
        ht = b.hello["take"] or {}
        check("a tab that joins late sees the take", b.hello["phase"] == "listening" and not b.hello["paused"] and ht.get("id") == tk["take_id"]
              and [w["idx"] for w in ht.get("windows") or []] == [0, 1], ht and [w["idx"] for w in ht["windows"]])
        _, res = a.wait(is_("result"), n, 40)
        dt = time.time() - t
        ok, n_w, _ = take_order_ok(a.since(n), tk["take_id"])
        wins = a.since(n, "window")
        check("nine windows in order in real time", ok and n_w == 9 and 29.5 < dt < 34, f"{dt:.1f} s")
        check("windows carry the take so far", [w["take"]["n_win"] for w in wins] == list(range(1, 10))
              and wins[0]["take"]["provisional"] and not wins[-1]["take"]["provisional"] and wins[-1]["take"]["r"] == res["verdict"]["r"])
        check("another take of the same motor is in", res and res["verdict"]["kind"] == "in" and res["state"] == "base", res and res["verdict"]["r"])
        _, rb = b.wait(is_("result"), 0, 5)
        check("both tabs got the same result", rb and rb["rec"]["id"] == res["rec"]["id"] and rb["rev"] == res["rev"])
        fr = [m for m in a.since(n, "stream") if m["env"]]
        cont = all(x["a0"] + len(x["env"]) * x["g"] == y["a0"] for x, y in zip(fr, fr[1:]))
        check("the stream starts at the take's first sample", fr and fr[0]["a0"] == tk["t0_abs"] and cont, (fr[0]["a0"], tk["t0_abs"], cont))
        lv = a.since(n, "axes")
        check("live axes about once a second", 25 <= len(lv) <= 31 and all(len(m["values"]) == 5 for m in lv), len(lv))
        for name in ("audio", "ab"):
            code, hd, body = s.get(res[name])
            check(f"{name} is a WAV", code == 200 and body[:4] == b"RIFF" and hd["Content-Type"] == "audio/wav", (code, len(body)))
        code, hd, body = s.get(res["audio"], {"Range": "bytes=1000-1999"})
        check("a take can be played from the middle", code == 206 and len(body) == 1000 and hd["Content-Range"].startswith("bytes 1000-1999/"), code)
        code, _, body = s.get(f"/rec/{res['rec']['id']}")
        info = json.loads(body, parse_constant=_no_const)
        check("take details", code == 200 and info["label"] == "M01" and len(info["axes"]) == 5 and info["disp"]["cols"] > 0
              and info["verdict"]["r"] == res["verdict"]["r"], sorted(info))
        check("take details say which 10 s units passed the check", info.get("pass") == [w["check"]["ok"] is not False for w in res["windows"]]
              and len(info["pass"]) == len(info["axes"][0]["dist"]) == info["n_win"], info.get("pass"))
        check("unknown recordings are 404", s.get("/rec/R9999.wav")[0] == 404 and s.get("/rec/R9999")[0] == 404 and s.get("/src/example/nope.wav")[0] == 404)
        c = Tab(s.port)
        check("a reconnecting tab gets the result back", c.hello["phase"] == "result" and c.hello["last_result"]["rec"]["id"] == res["rec"]["id"])
        for tab in (a, b, c):
            check("every message is strict JSON", not tab.since(0, "_reader_failed"), tab.since(0, "_reader_failed"))
            tab.close()
        t = time.time()
        code = s.stop()
        check("SIGTERM -> exit 143, lock file gone", code == 143 and not (lock.exists() and lock.read_text().split("\n")[0] == str(s.p.pid)),
              f"exit {code}, {time.time() - t:.1f} s")
        check("no traceback in the log", "Traceback" not in s.text(), s.text()[-800:])
    finally:
        s.stop()


def server_fast():
    import soundfile as sf
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "rec.wav"
        sf.write(bad, (np.random.default_rng(0).standard_normal(12 * SR) * 0.05).astype(np.float32), SR, subtype="PCM_16")
        s = Server(["--source", "file", "--library", d], wrap=True)
        try:
            check("server 2 answers", s.p.poll() is None, f"{s.start_s:.1f} s" if s.p.poll() is None else s.text()[-600:])
            a, b = Tab(s.port), Tab(s.port)
            st = a.preset("base")
            ref = st["normals"][0]["id"]
            res, _, _ = a.inspect("motorA_ref")
            v = res["verdict"]
            check("the reference recording is recognised", v["unit_based"] and v["kind"] == "in" and res["rec"]["n_win"] == 21, (v["unit_based"], v["r"]))
            res, tk, n = a.inspect("motorA_tick")
            check("an added tick is out", res["verdict"]["kind"] == "out" and res["verdict"]["r_emb"] is not None or
                  (res["verdict"]["kind"] == "out" and not res["embedding"]), res["verdict"]["r"])
            check("compare URLs", res["ab"].startswith(f"/rec/{tk['take_id']}/ab.wav?ref={ref}") and "&lo=" in (res["ab_band"] or ""), res["ab_band"])
            code, _, body = s.get(res["ab_band"])
            check("band-limited compare is a WAV", code == 200 and body[:4] == b"RIFF")
            code, _, body = s.get(f"/rec/{tk['take_id']}/inject.wav?db=6")
            check("inject is a WAV", code == 200 and body[:4] == b"RIFF")
            _, var = a.wait(is_("variants"), n, 30)
            check("ladder after a result without samples", var and var["take_id"] == tk["take_id"] and len(var["ladder"]) == 3)
            a.send("dial", pos=-1)
            _, m = b.wait(is_("dial"), 0, 5)
            h = Tab(s.port).hello
            check("dial reaches the other tab", m and m["pos"] == -1 and h["dial"]["pos"] == -1)
            v = json.loads(s.get(f"/rec/{tk['take_id']}")[2])["verdict"]
            check("the details of a take follow the dial", v["margin"] == 1.5 == h["last_result"]["verdict"]["margin"]
                  and all(v[k] == h["last_result"]["verdict"][k] for k in ("kind", "r", "n_in", "n_out")), v)
            a.send("dial", pos=0)

            n = a.mark()                                     # the same setup applied again in the middle of a take
            a.send("source", kind="example", id="motorA_later", start=True)
            a.wait(is_("window", idx=3), n, 10)
            n1 = a.mark()
            a.send("setup", action="apply")
            _, st = a.wait(lambda m: m["type"] == "setup" and m["busy"] is None, n1, 10)
            _, res = a.wait(is_("result"), n1, 20)
            wins = a.since(n, "window")
            old, new = [w for w in wins if w["applied_rev"] == 1], [w for w in wins if w["applied_rev"] == 2]
            check("a new reference in the middle of a take: every window again, then the rest", st["applied_rev"] == 2 and len(old) >= 4
                  and [w["idx"] for w in new] == list(range(9)) and res["applied_rev"] == 2, [(w["idx"], w["applied_rev"]) for w in wins])
            check("the same reference gives the same scores again", all(o["scores"] == w["scores"] and o["take"] == w["take"] for o, w in zip(old, new))
                  and new[-1]["take"]["r"] == res["verdict"]["r"], [(o["scores"]["r"], w["scores"]["r"]) for o, w in zip(old, new)])

            n = a.mark()                                     # stop · short · cancel
            a.send("source", kind="example", id="motorA_later", start=True)
            a.wait(lambda m: m["type"] == "stream" and (m["status"]["take"] or {}).get("t_s", 0) >= 14, n, 10)
            a.send("pause")
            _, res = a.wait(is_("result"), n, 20)
            check("stop after 10 s keeps a short take", res and 10 <= res["rec"]["dur_s"] < 30 and res["rec"]["n_win"] >= 2
                  and res["verdict"]["kind"] in ("in", "hold"), res and (res["rec"]["dur_s"], res["verdict"]["kind"]))
            n = a.mark()
            a.resume()
            a.wait(lambda m: m["type"] == "stream" and (m["status"]["take"] or {}).get("t_s", 0) >= 2, n, 10)
            a.send("pause")
            _, sh = a.wait(is_("take", event="short"), n, 5)
            time.sleep(0.5)
            check("stop before 10 s gives no result", sh and sh["dur_s"] < 10 and not a.since(n, "result"), sh and sh["dur_s"])
            n = a.mark()
            a.resume()
            a.wait(is_("window", idx=0), n, 10)
            a.send("cancel")
            _, cm = a.wait(is_("take", event="cancel"), n, 5)
            time.sleep(0.5)
            check("cancel", cm and cm["reason"] == "user" and not a.since(n, "result"))
            n = a.mark()
            a.resume()
            a.wait(is_("take", event="start"), n, 5)
            a.resume()                                       # already listening: just the state again
            a.replay(start=False)
            _, cm = a.wait(is_("take", event="cancel"), n, 5)
            _, dv = a.wait(is_("device", standby=True), n, 5)
            check("replay goes back to the start and waits", cm and cm["reason"] == "source" and dv and dv["device"]["pos_s"] == 0.0
                  and not a.since(n, "error"), a.since(n, "error"))

            bad.unlink()                                     # the file disappears after the list was made
            time.sleep(0.1)
            n = a.mark()
            lib = a.hello["sources"]["library"][0]["id"]
            a.send("source", kind="library", id=lib); a.resume()      # the two commands of a client that does not know start
            _, er = a.wait(is_("error", code="input_switch_failed"), n, 10)
            time.sleep(1.0)
            check("a failed switch does not start the old input", er and not a.since(n, "take", "result"), [m["type"] for m in a.since(n) if m["type"] != "stream"])
            time.sleep(0.3)
            a.resume()
            check("a later start works again", a.wait(is_("take", event="start"), n, 5)[1] is not None)
            a.send("cancel")

            st = a.preset("range")                           # several motors
            check("preset range -> six motors", st["state"] == "range" and st["applied"]["n_motor"] == 6, st["state"])
            res, _, n = a.inspect("normal_07")
            check("another normal motor is in", res["verdict"]["kind"] == "in" and res["scene"] == "M", res["verdict"]["r"])
            live = {w["idx"]: w for w in a.since(n, "window")}
            check("a finished take carries what its windows said live", len(live) == len(res["windows"]) == 9
                  and all(w["ring_in"] == live[w["idx"]]["ring_in"] and w["take"] and all(live[w["idx"]]["take"][k] == x for k, x in w["take"].items()) for w in res["windows"]),
                  [(w["take"] or {}).get("r") for w in res["windows"]])
            seen = []
            for pos in (1, -1, 0, 1, 0):                     # there and back: kind and counts are those of the rings, not of the rounded r
                n = a.mark()
                a.send("dial", pos=pos)
                a.wait(is_("dial", pos=pos), n, 5)
                t = Tab(s.port)
                lr, v = t.hello["last_result"], json.loads(s.get(f"/rec/{res['rec']['id']}")[2])["verdict"]
                t.close()
                n_in = sum(w["ring_in"][str(pos)] is True for w in lr["windows"])
                seen.append((pos, lr["verdict"]["kind"], lr["verdict"]["n_in"], lr["verdict"]["n_out"], (lr["verdict"]["n_in"], lr["verdict"]["n_out"]) == (n_in, 9 - n_in)
                             and (lr["verdict"]["kind"] == "in") == lr["verdict"]["ring_in"][str(pos)] and [v[k] for k in ("kind", "n_in", "n_out")] == [lr["verdict"][k] for k in ("kind", "n_in", "n_out")]
                             and all((w["take"]["kind"] == "in") == w["take"]["ring_in"][str(pos)] for w in lr["windows"] if w["take"]["kind"] in ("in", "out"))))
            check("its counts follow the dial, there and back", all(x[4] for x in seen) and seen[0] == seen[3] and seen[2] == seen[4]
                  and seen[2][1:4] == ("in", res["verdict"]["n_in"], res["verdict"]["n_out"]), [x[:4] for x in seen])
            res, _, _ = a.inspect("fault_tick")
            check("a faulty motor is out", res["verdict"]["kind"] == "out", res["verdict"]["r"])
            n = a.mark()
            a.send("setup", action="import", role="fault", kind="example", id="fault_tone")
            _, st = a.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["faults"], n, 20)
            check("import of a fault sample", st and st["dirty"] and st["faults"][0]["label"] == "F1" and st["faults"][0]["n_block_valid"] == 3)
            n = a.mark()
            a.send("setup", action="apply")
            _, rj = a.wait(is_("result"), n, 40)
            check("the shown result is judged again after the apply", rj and rj["rejudged"] and rj["has_samples"] and rj["verdict"]["kind"] == "out"
                  and rj["nearest"]["sample"] == st["faults"][0]["id"], rj and rj["nearest"])
            n = a.mark()
            a.send("setup", action="delete", id=st["normals"][0]["id"])
            _, st = a.wait(lambda m: m["type"] == "setup" and len(m["normals"]) == 5, n, 5)
            _, sb = b.wait(lambda m: m["type"] == "setup" and len(m["normals"]) == 5, 0, 5)
            check("delete, seen in both tabs", st and sb and st["setup_rev"] == sb["setup_rev"])
            n = a.mark()
            a.record("normal")
            check("recording a setup take from a file is refused", a.wait(is_("error", code="record_needs_mic"), n, 5)[1] is not None)
            for k, sid in ((6, "motorA_later"), (7, "motorA_ref")):     # one import at a time (the next one is refused as busy)
                a.send("setup", action="import", role="normal", kind="example", id=sid)
                _, st = a.wait(lambda m: m["type"] == "setup" and m["busy"] is None and len(m["normals"]) == k, n, 20)
            check("two takes of one motor count once", st and st["draft"]["n_motor"] == 6 and [r["label"] for r in st["normals"]][-2:] == ["N7", "N7-2"],
                  st and (st["draft"], [r["label"] for r in st["normals"]]))

            st = a.preset("faults")                          # samples only
            res, _, _ = a.inspect("fault_tick")
            check("samples only -> locked", st["state"] == "faults" and res["verdict"]["kind"] == "locked" and res["verdict"]["r"] is None, res["verdict"]["kind"])
            n = a.mark()
            a.ws.send("{not json")
            a.send("fly")
            a.send("source", kind="example", id="nope")
            a.send("device", index=0)
            a.send("dial", pos=7)
            a.send("setup", action="record", role="king")
            a.wait(is_("error", code="bad_role"), n, 5)
            codes = [m["code"] for m in a.since(n, "error")]
            check("bad commands get an error, the tab stays", codes == ["bad_json", "unknown_cmd", "unknown_source", "mic_needs_source_mic", "bad_dial", "bad_role"]
                  and not a.closed, codes)
            n = a.mark()
            a.send("session", action="reset")
            _, st = a.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["state"] == "s0", n, 10)
            c = Tab(s.port)
            check("session reset", st and c.hello["last_result"] is None and c.hello["session"]["counts"]["total"] == 0 and c.hello["phase"] == "standby")
            a.send("preset", name="range_samples")           # leave in the middle of a long engine job
            a.wait(lambda m: m["type"] == "setup" and m["busy"] == "preset", a.mark(), 5)
            for tab in (a, b, c):
                tab.close()
            t = time.time()
            code = s.stop(signal.SIGINT)
            check("Ctrl+C during a long job ends within 5 s", code == 130 and time.time() - t < 5 and "stopped (Ctrl+C)" in s.text(),
                  f"exit {code}, {time.time() - t:.1f} s")
            check("no traceback in the log", "Traceback" not in s.text(), s.text()[-800:])
        finally:
            s.stop()


def server_microphone():
    s = Server(["--source", "mic", "--stub"], wrap=True)
    try:
        check("server 3 answers", s.p.poll() is None, f"{s.start_s:.1f} s" if s.p.poll() is None else s.text()[-600:])
        a = Tab(s.port)
        h = a.hello
        check("hello of a microphone server", h["source_kind"] == "mic" and [i["index"] for i in h["inputs"]] == [0, 1] and h["paused"]
              and h["phase"] == "standby" and h["device"]["index"] == 0, h["device"])
        check("a missing embedding is told in hello and in the log", h["embedding"] is False and h["engine"]["embedding"] is False
              and h["engine"]["embedding_note"] and "embedding (ECHO) is OFF" in s.text(), h["engine"])

        def record(role, **kw):
            n = a.mark()
            a.record(role, **kw)
            _, tk = a.wait(is_("take", event="start"), n, 5)
            end = is_("result") if role != "noise" else (lambda m: m["type"] == "setup" and m["noise"]["done"])
            return tk, a.wait(end, n, 20)[1], n
        tk, st, _ = record("noise")
        check("room noise over the wire", tk["purpose"] == "noise" and tk["target_s"] == 10.0 and st and st["noise"]["ok"], st and st["noise"])
        tk, res, n = record("normal")
        _, st = a.wait(lambda m: m["type"] == "setup" and m["normals"], n, 5)
        now = [m["status"]["take"] for m in a.since(n, "stream") if m["status"]["take"]]
        check("first normal take: 60 s, shown while it runs", tk["target_s"] == 60.0 and tk["trigger"] == "button" and res["purpose"] == "normal"
              and st["draft"]["state"] == "base" and now and now[0]["purpose"] == "normal" and now[-1]["t_s"] > 50, now and now[-1])
        n1 = st["normals"][0]["id"]
        tk, res, _ = record("normal", same_as=n1)
        check("the same motor once more", tk["label"] == "N1-2" and tk["target_s"] == 30.0 and tk["motor"] == st["normals"][0]["motor"], tk)
        n = a.mark()
        a.record("fault")
        a.wait(is_("take", event="start"), n, 5)
        a.send("setup", action="apply")
        check("no apply while a setup take runs", a.wait(is_("error", code="busy"), n, 5)[1] is not None)
        a.send("cancel")
        a.wait(is_("take", event="cancel"), n, 5)
        n = a.mark()
        a.send("setup", action="apply")
        _, st = a.wait(lambda m: m["type"] == "setup" and m["busy"] is None and m["applied_rev"] == 1, n, 10)
        check("apply", st and st["state"] == "base" and st["applied"]["n_take"] == 2 and st["applied"]["n_motor"] == 1, st and st["state"])
        n = a.mark()
        a.resume()
        _, res = a.wait(is_("result"), n, 10)
        check("inspection from the microphone", res and res["verdict"]["kind"] == "in" and res["rec"]["trigger"] == "button" and res["rec"]["source"] is None)
        n, late = a.mark(), []
        a.resume()
        while a.wait(is_("result"), n, 0.2)[1] is None and len(late) < 40:      # a new tab every 2 seconds of the take
            late.append(Tab(s.port))
        tid, seen = a.since(n, "result")[0]["rec"]["id"], []
        for t in late:
            t.wait(is_("result"), 0, 5)
            took = [w["idx"] for w in (t.hello["take"] or {}).get("windows") or []] + [w["idx"] for w in t.since(1, "window")]
            res = [m["rec"]["id"] for m in t.since(1, "result")] + ([t.hello["last_result"]["rec"]["id"]] if t.hello["last_result"] else [])
            evs = [t.hello["ev"]] + [m["ev"] for m in t.since(1)]
            seen.append(took == list(range(9)) and res.count(tid) == 1 and evs == sorted(set(evs)))
            t.close()
        check("tabs that join at any moment miss nothing and get nothing twice", len(late) >= 8 and all(seen), (len(late), seen))

        b = Tab(s.port)                                      # another tab picks the other input, this one still means the old one
        n, nb, rev = a.mark(), b.mark(), a.hello["source_rev"]
        b.send("device", index=1)
        _, dv = b.wait(is_("device"), nb, 5)
        nb = b.mark()
        a.send("resume", source_rev=rev)
        i, er = a.wait(is_("error"), n, 5)
        _, d2 = a.wait(is_("device"), i or n, 5)
        a.send("setup", action="record", role="normal", source_rev=rev)
        a.wait(is_("error"), (i or n) + 1, 5)
        time.sleep(0.3)
        check("a start that means another input is refused, with the input as it is now", er and er["code"] == "source_changed" and d2 and d2["standby"]
              and d2["source_rev"] == dv["source_rev"] == rev + 1 == d2["device"]["rev"] == d2["source"]["rev"] and d2["device"]["index"] == 1
              and [m["code"] for m in a.since(n, "error")] == ["source_changed"] * 2 and not a.since(n, "take"), (er, d2 and d2["source_rev"], rev))
        check("the other tab is not bothered", not b.since(nb, "error", "device") and not b.closed, [m["type"] for m in b.since(nb) if m["type"] != "stream"])
        n = a.mark()
        for role, kw in (("noise", {}), ("normal", {"same_as": n1}), ("fault", {})):
            a.send("setup", action="record", role=role, **kw)                # without the number of its input: as with an old number
        a.wait(lambda m: m["type"] == "device" and len(a.since(n, "device")) == 3, n, 5)
        time.sleep(0.3)
        check("a setup recording without the number of its input is refused, whatever its role - the other input would be recorded under its name",
              [m["code"] for m in a.since(n, "error")] == ["source_changed"] * 3 and all(d.get("standby") for d in a.since(n, "device"))
              and not a.since(n, "take") and not b.since(nb, "error", "device"), steps(a, n))
        a.send("resume", source_rev=dv["source_rev"])
        _, tk = a.wait(is_("take", event="start"), n, 5)
        check("with the number it was given it starts", tk is not None)
        n = a.mark()
        b.send("resume", source_rev=rev)                     # the wrong number while a take runs: the take goes on
        _, er = b.wait(is_("error", code="source_changed"), nb, 5)
        _, d2 = b.wait(is_("device"), nb, 5)
        time.sleep(0.3)
        check("a running take is not touched", er and d2 and not d2.get("standby") and not a.since(n, "take"), d2 and d2.get("standby"))
        b.close()
        a.send("cancel")
        n = a.mark()
        a.send("device", index=0)
        a.wait(is_("device", standby=True), n, 5)
        n = a.mark()
        a.send("device", index=1)
        _, dv = a.wait(is_("device"), n, 5)
        a.resume()
        _, res = a.wait(is_("result"), n, 10)
        check("another input", dv["device"]["index"] == 1 and res and res["verdict"]["kind"] == "out", res and res["verdict"]["kind"])
        n = a.mark()
        a.send("device", index=9)
        a.resume()
        _, er = a.wait(is_("error", code="input_switch_failed"), n, 5)
        _, dv = a.wait(is_("device"), n, 5)
        time.sleep(0.5)
        check("an input that cannot be opened: the old one stays, nothing starts", er and dv["device"]["index"] == 1 and not a.since(n, "take"),
              [m["type"] for m in a.since(n) if m["type"] not in ("stream", "axes")])
        n = a.mark()
        a.send("source", kind="example", id="motorA_later", start=True)
        _, tk = a.wait(is_("take", event="start"), n, 5)
        check("from the microphone to a file", tk and tk["trigger"] == "file" and tk["target_s"] == 30.0)
        t = time.time()
        code = s.stop()                                      # with the tab still open
        check("SIGTERM in the middle of a take, tab open -> exit 143", code == 143 and time.time() - t < 5, f"exit {code}, {time.time() - t:.1f} s")
        check("no traceback in the log", "Traceback" not in s.text(), s.text()[-800:])
    finally:
        s.stop()


def steps(tab, n):
    """What a tab was told about takes and inputs since mark n."""
    return [(m["type"], m.get("event") or m.get("reason")) for m in tab.since(n, "take", "device", "resume", "paused", "result_clear", "error")]


def short_files(d):
    """Two recordings of 12 s in folder d."""
    import soundfile as sf
    for name in ("a.wav", "b.wav"):
        sf.write(Path(d) / name, (np.random.default_rng(3).standard_normal(12 * SR) * 0.05).astype(np.float32), SR, subtype="PCM_16")


def server_one_step():
    """Choosing a file and listening to it is one step."""
    with tempfile.TemporaryDirectory() as d:
        short_files(d)
        s = Server(["--source", "mic", "--stub", "--library", d, "--slow-library"], wrap=True)
        try:
            a, b = Tab(s.port), Tab(s.port)
            start, listens = is_("take", event="start"), [("device", None), ("resume", None), ("take", "start")]
            a.resume()
            a.wait(start, 0, 5)
            n, rev = a.mark(), a.hello["source_rev"]
            b.send("source", kind="example", id="motorA_later", start=True)
            _, tk = a.wait(start, n, 5)
            dv = a.since(n, "device")
            check("a file is chosen while the microphone listens: one step", steps(a, n) == [("take", "cancel"), ("result_clear", "source")] + listens
                  and tk and tk["trigger"] == "file" and dv[0]["source_rev"] == rev + 1 and dv[0]["device"]["id"] == "motorA_later" and not dv[0].get("standby"), steps(a, n))
            a.wait(lambda m: m["type"] == "stream" and (m["status"]["take"] or {}).get("t_s", 0) >= 5, n, 10)
            n = a.mark()
            a.replay()
            _, t2 = a.wait(start, n, 5)
            dv = a.since(n, "device")
            check("again from the start: one step as well", steps(a, n) == [("take", "cancel")] + listens and dv[0]["source_rev"] == rev + 2
                  and t2["take_id"] != tk["take_id"] and dv[0]["device"]["pos_s"] < 1, steps(a, n))
            n = a.mark()
            for sid in ("normal_01", "normal_02"):
                a.send("source", kind="example", id=sid, start=True)
            i, dv = a.wait(lambda m: m["type"] == "device" and m["device"]["id"] == "normal_02", n, 5)
            _, tk = a.wait(start, i or n, 5)
            time.sleep(0.3)
            t = a.since(n, "take")
            on = [m["status"]["take"] for m in a.since(n, "stream")][-1]
            check("two files are chosen quickly: the last one is heard", tk and t and t[-1] == tk and on and on["id"] == tk["take_id"] and tk["motor"] == "ex:normal_02"
                  and [m["take_id"] for m in t if m["event"] == "cancel"] == [t2["take_id"]] + [m["take_id"] for m in t if m["event"] == "start"][:-1], steps(a, n))
            n = a.mark()
            a.send("source", kind="example", id="normal_03", start=True)
            b.send("source", kind="example", id="normal_04", start=True)
            a.wait(lambda m: m["type"] == "device" and len(a.since(n, "device")) == 2, n, 5)
            time.sleep(0.5)
            dv, t = a.since(n, "device")[-1], a.since(n, "take")
            check("from two tabs: the take that runs is of the input they were told last", t and t[-1]["event"] == "start" and t[-1]["motor"] == "ex:" + dv["device"]["id"]
                  and [x[0] for x in steps(a, n)].count("resume") == 2, steps(a, n))
            a.wait(lambda m: m["type"] == "stream" and (m["status"]["take"] or {}).get("t_s", 0) >= 24, n, 10)    # the file plays its last seconds
            (Path(d) / "b.wav").unlink()                                     # gone after the list was made
            n, lib = a.mark(), [x["id"] for x in a.hello["sources"]["library"]]
            a.send("source", kind="library", id=lib[1], start=True)          # opening it takes 1.5 s, then it fails
            _, er = a.wait(is_("error"), n, 5)
            time.sleep(0.5)
            check("a file that cannot be read: an error, nothing starts", er and er["code"] == "input_switch_failed" and ("take", "start") not in steps(a, n)
                  and ("resume", None) not in steps(a, n) and a.since(n, "stream")[-1]["status"]["paused"], steps(a, n))
            c = Tab(s.port)
            check("the file that played stops when the other is picked, although that one fails only later: no result of it, none in hello",
                  steps(a, n)[:1] == [("take", "cancel")] and not a.since(n, "result") and c.hello["last_result"] is None
                  and c.hello["phase"] == "standby", (steps(a, n), c.hello["phase"]))
            c.close()
            a.resume()                                                       # the person presses start right after it
            check("the next start is taken", a.wait(start, n, 5)[1] is not None)
            n = a.mark()
            a.send("source", kind="example", id="nope", start=True)
            a.replay(start="yes")                                            # only true means true
            a.wait(is_("device"), n, 5)
            time.sleep(0.3)
            check("an unknown file, or a start that is not 'true': nothing starts", steps(a, n) == [("error", None), ("take", "cancel"), ("paused", None),
                  ("result_clear", "source"), ("paused", None), ("device", None)], steps(a, n))
            n = a.mark()
            a.resume()
            a.wait(is_("result"), n, 10)
            n = a.mark()
            a.replay(start=False)
            a.wait(is_("device"), n, 5)
            c = Tab(s.port)
            check("listen again without starting: the result goes down and it is standby, also for a tab that joins then",
                  steps(a, n) == [("result_clear", "source"), ("paused", None), ("device", None)] and c.hello["last_result"] is None
                  and c.hello["phase"] == "standby", (steps(a, n), c.hello["phase"]))
            c.close()
            for tab in (a, b):
                tab.close()
            code = s.stop()
            check("no traceback in the log", code == 143 and "Traceback" not in s.text(), s.text()[-800:])
        finally:
            s.stop()


def server_commands_name_what_was_seen():
    """A command acts only on what its tab has seen, and no answer is older than the reference in force."""
    with tempfile.TemporaryDirectory() as d:
        short_files(d)
        s = Server(["--source", "mic", "--stub", "--worst-case", "--library", d], wrap=True)
        try:
            a, b = Tab(s.port), Tab(s.port)
            start = is_("take", event="start")
            n, nb = a.mark(), b.mark()                                       # ── a start has to name its input
            a.send("resume")
            _, er = a.wait(is_("error"), n, 2)
            _, dv = a.wait(is_("device"), n, 2)
            time.sleep(0.3)
            check("a start without the number of its input is refused", er and er["code"] == "source_changed" and dv and dv["standby"]
                  and dv["source_rev"] == b.hello["source_rev"] and not a.since(n, "take"), steps(a, n))
            check("only that tab hears of it", not b.since(nb, "error", "device", "paused", "resume"), [m["type"] for m in b.since(nb) if m["type"] != "stream"])

            def new_take(sid=None):
                n = a.mark()
                if sid is not None:
                    a.send("source", kind="library", id=sid)
                    a.wait(is_("device", standby=True), n, 5)
                a.resume()
                return (a.wait(start, n, 5)[1] or {}).get("take_id")
            a.send("cancel")
            a.wait(is_("paused"), n, 5)
            lib = [x["id"] for x in a.hello["sources"]["library"]]
            new_take(lib[0])                                                 # 12 s: short enough to wait for its end
            a.send("cancel")
            a.wait(is_("take", event="cancel"), n, 5)
            time.sleep(0.1)
            first = new_take()                                               # ── stop and cancel name their take
            a.send("cancel", take_id=first)
            i, _ = a.wait(is_("take", event="cancel", take_id=first), n, 5)
            a.wait(is_("paused"), i or n, 5)
            n = a.mark()
            second = new_take()
            for cmd in ("cancel", "pause"):
                b.send(cmd, take_id=first)                                   # both come late
            time.sleep(0.5)
            check("a late cancel or stop leaves the next take alone", [m["event"] for m in a.since(n, "take")] == ["start"] and not a.since(n, "paused"), steps(a, n))
            check("its tab is told how things are", [m["type"] for m in b.since(nb, "paused", "resume")][-2:] == ["resume", "resume"])
            _, res = a.wait(is_("result"), n, 5)
            check("and that take gets its result", res and res["rec"]["id"] == second)
            n, nb = a.mark(), b.mark()
            b.send("pause", take_id=second)                                  # it has ended in the meantime
            _, rb = b.wait(is_("result"), nb, 5)
            check("a stop that comes after the end: the result once more, for that tab", rb and rb["rec"]["id"] == second and not a.since(n, "result", "paused"), steps(a, n))
            nb = b.mark()
            b.send("cancel", take_id=second)
            check("the same for a cancel", b.wait(is_("result"), nb, 5)[1] is not None and not a.since(n, "result", "paused", "take"), steps(a, n))
            third = new_take()
            n = a.mark()
            a.send("pause", take_id=third)
            check("the own take is stopped", a.wait(is_("take", event="short", take_id=third), n, 5)[1] is not None)
            new_take()
            n = a.mark()
            a.send("cancel")
            check("without a number the running take is meant", a.wait(is_("take", event="cancel"), n, 5)[1] is not None)

            n = a.mark()                                                     # ── a result whose recording is deleted at the same time
            a.send("device", index=0)
            a.wait(is_("device", standby=True), n, 5)
            a.record("fault")
            _, res = a.wait(is_("result"), n, 15)
            n, nb = a.mark(), b.mark()
            a.send("setup", action="delete", id=res["rec"]["id"])
            time.sleep(0.2)
            b.send("pause")
            b.wait(is_("result_clear"), nb, 3)
            time.sleep(0.5)
            seen = [m["type"] for m in b.since(nb, "result", "result_clear")]
            check("a deleted result does not come back", seen and seen[-1] == "result_clear", seen)

            a.preset("base")                                                 # ── details of a recording while the reference changes
            for k in range(2):
                n = a.mark()
                old = new_take(lib[0]) if k == 0 else (new_take() and old)
                a.wait(lambda m: m["type"] == "result" and not m.get("rejudged"), n, 5)

            def apply(**first):
                n = a.mark()
                if first:
                    a.send("setup", **first)
                    a.wait(lambda m: m["type"] == "setup" and m["busy"] is None, n, 5)
                n = a.mark()
                a.send("setup", action="apply")
                return a.wait(lambda m: m["type"] == "setup" and m["busy"] is None, n, 5)[1]["applied_rev"]

            def details(*during):
                out = []
                t = threading.Thread(target=lambda: out.append(s.get(f"/rec/{old}")))
                t.start()
                for kw in during:
                    time.sleep(0.25)
                    rev = apply(**kw)
                t.join(10)
                return out[0][0], json.loads(out[0][2], parse_constant=_no_const), rev
            apply()
            code, x, rev = details({"action": "reset"})
            check("details that were ready just before a new reference are made again", code == 200 and (x["applied_rev"], x["state"], x["verdict"]["kind"])
                  == (rev, "s0", "none"), (code, x.get("applied_rev"), x.get("state"), rev))
            apply()
            code, x, rev = details({}, {})
            check("twice in a row: 409, ask again", code == 409 and x["error"] == "reference_changed", (code, x.get("applied_rev"), rev))
            code, x, _ = details({})
            check("the next question is answered", code == 200 and x["state"] == "s0", code)
            for tab in (a, b):
                check("every message is strict JSON", not tab.since(0, "_reader_failed"), tab.since(0, "_reader_failed"))
                tab.close()
            code = s.stop()
            check("no traceback in the log", code == 143 and "Traceback" not in s.text(), s.text()[-800:])
        finally:
            s.stop()


def server_switch_races():
    """Server 6: an input that fails, with an old one that cannot come back, leaves nothing open; when the old one does come back, it is in place
    only together with the handling of the failure, so a take that another tab starts then is not cancelled; a tab that is refused is told the
    state as it is; a replay acts only on the input its tab has seen."""
    s = Server(["--source", "mic", "--stub", "--fragile-inputs", "--slow-switch"], wrap=True)
    try:
        a, b = Tab(s.port), Tab(s.port)
        n = a.mark()
        a.send("device", index=1)                                          # cannot start; bringing input 0 back fails as well
        _, er = a.wait(is_("error", code="input_switch_failed"), n, 10)
        _, dv = a.wait(lambda m: m["type"] == "device" and m["device"]["kind"] == "none", n, 10)
        time.sleep(0.3)
        i = a.mark()
        time.sleep(0.7)
        w = [m["status"]["ring_w"] for m in a.since(i, "stream")]
        check("an input fails and the old one cannot come back: no input, and nothing is written any more", er and dv and len(w) >= 3 and len(set(w)) == 1,
              (er and er["msg"], w[:1], w[-1:]))
        n = a.mark()
        a.send("device", index=0)
        _, dv = a.wait(is_("device"), n, 10)
        a.resume()
        _, res = a.wait(is_("result"), n, 15)
        check("the old input can be chosen again and heard", dv and dv["device"].get("index") == 0 and res is not None
              and "input_switch_failed" not in [m["code"] for m in a.since(n, "error")], [m["code"] for m in a.since(n, "error")])
        rev0 = a.since(0, "hello", "device")[-1]["source_rev"]
        n = a.mark()
        a.send("device", index=2)                                           # cannot start; input 0 comes back (and takes 0.6 s to be in place)
        a.wait(lambda m: m["type"] == "stream" and (m.get("status") or {}).get("source_rev", rev0) != rev0, n, 10)
        c = Tab(s.port)                                                     # a tab opened right then hears of the input that came back ...
        nc = c.mark()
        c.resume()                                                          # ... and starts
        _, cs = c.wait(is_("take", event="start"), nc, 10)
        time.sleep(1.0)
        gone = [m["reason"] for m in c.since(nc, "take") if cs and m["take_id"] == cs["take_id"] and m["event"] == "cancel"]
        check("an input fails and the old one comes back: a take another tab starts then is not cancelled by that failure", cs is not None and not gone
              and a.wait(is_("error", code="input_switch_failed"), n, 1)[1] is not None, (cs and cs["take_id"], gone, steps(c, nc)))
        _, cres = c.wait(is_("result"), nc, 15)                             # its result is on screen
        nb = b.mark()
        b.send("resume", source_rev=rev0)                                   # tab B starts with the number from before
        _, last = b.wait(is_("result"), nb, 5)
        seen = [(m["type"], m.get("standby")) for m in b.since(nb, "error", "device", "paused", "resume", "result")]
        check("a tab with an old number is told the result on screen, not standby", seen == [("error", None), ("device", None), ("paused", None),
              ("result", None)] and last and cres and last["rec"]["id"] == cres["rec"]["id"], seen)
        c.close()
        n, nb = a.mark(), b.mark()
        a.send("source", kind="example", id="normal_01", start=True)
        a.wait(is_("take", event="start"), n, 10)
        b.wait(is_("take", event="start"), nb, 5)
        old = b.since(0, "hello", "device")[-1]["source_rev"]               # what tab B has seen: normal_01
        n, nb = a.mark(), b.mark()
        a.send("source", kind="example", id="normal_02", start=True)
        a.wait(is_("take", event="cancel"), n, 10)                         # the switch has begun (here it takes 0.4 s)
        b.replay()                                                          # tab B still shows normal_01
        _, er = b.wait(is_("error"), nb, 10)
        time.sleep(1.0)
        t, dv = a.since(n, "take"), b.since(nb, "device")
        check("tab B replays while tab A picks another file: A's file goes on, B is told that the input changed",
              steps(a, n) == [("take", "cancel"), ("result_clear", "source"), ("device", None), ("resume", None), ("take", "start")]
              and t[-1]["motor"] == "ex:normal_02" and er and er["code"] == "source_changed" and dv and dv[-1]["device"]["id"] == "normal_02", (steps(a, n), er))
        n, nb = a.mark(), b.mark()
        b.send("replay", start=True, source_rev=old)                        # B's replay of normal_01 comes after A's switch to normal_02
        _, er = b.wait(is_("error"), nb, 5)
        time.sleep(1.0)
        check("a replay that names an input changed since: that tab is told, the other tab's take goes on", er and er["code"] == "source_changed"
              and not [m for m in a.since(n, "take") if m["event"] in ("cancel", "start")], (er, steps(a, n)))
        n, nb = a.mark(), b.mark()
        b.send("replay", start=True)
        _, er = b.wait(is_("error"), nb, 5)
        time.sleep(0.5)
        check("a replay without the number of its input is refused, like a start without one", er and er["code"] == "source_changed"
              and not [m for m in a.since(n, "take") if m["event"] in ("cancel", "start")], (er, steps(a, n)))
        n = a.mark()
        b.replay()                                                          # now B has seen normal_02
        _, t2 = a.wait(is_("take", event="start"), n, 10)
        check("a replay of what the tab has seen still starts over", t2 and t2["motor"] == "ex:normal_02" and t2["take_id"] != t[-1]["take_id"], steps(a, n))
        n, nb = a.mark(), b.mark()
        a.send("source", kind="example", id="normal_03")                    # A picks another file without starting it (the switch takes 0.4 s) ...
        a.wait(is_("take", event="cancel"), n, 10)
        b.replay(start=False)                                               # ... while B asks for its file from the start, without starting
        i, er = b.wait(is_("error"), nb, 10)
        j, _ = b.wait(is_("device"), i or nb, 5)
        b.resume()                                                          # B starts at once, with the number it was just told
        _, tk = b.wait(is_("take", event="start"), j or nb, 5)
        check("a replay refused because the input changed meanwhile does not swallow the start that follows it", er and er["code"] == "source_changed"
              and tk and tk["motor"] == "ex:normal_03", steps(b, nb))
        for tab in (a, b):
            tab.close()
        code = s.stop()
        check("no traceback in the log", code == 143 and "Traceback" not in s.text(), s.text()[-800:])
    finally:
        s.stop()


def server_details_of_a_removed_take():
    """Server 7: the details of a recording (/rec/<id>) are given only while it is in the ledger - asked while an example setup pushes it out of
    memory, the answer is 404 like the next question, never a verdict under the new reference, and never an engine failure: once more with an
    analysis that fails right then (--answer-fails)."""
    for fails in (False, True):
        s = Server(["--source", "mic", "--stub", "--worst-case", "--answer-wait", "4", "--session-max", "95"] + (["--answer-fails"] if fails else []),
                   wrap=True)
        try:
            a = Tab(s.port)
            a.preset("base")                                                # 70 s of setup
            n = a.mark()
            a.resume()
            _, res = a.wait(is_("result"), n, 15)                           # M01, 30 s: 100 s in all (the newest stays)
            n = a.mark()
            a.send("setup", action="apply")                                 # a new reference: the details of M01 are made again
            a.wait(lambda m: m["type"] == "setup" and m["busy"] is None, n, 10)
            rid, out = ((res or {}).get("rec") or {}).get("id"), []
            t = threading.Thread(target=lambda: out.append(s.get(f"/rec/{rid}")))
            t.start()
            time.sleep(0.25)
            a.preset("base")                                                # the same setup once more: 70 s + M01 > 95 s, so M01 goes
            t.join(20)
            code, later = (out[0][0] if out else None), s.get(f"/rec/{rid}")[0]
            check("details asked while an example setup pushes the recording out" + (", and the analysis fails then" if fails else "")
                  + ": 404, like the next question", rid and code == 404 and later == 404, (rid, code, later, out and out[0][2][:160]))
            a.close()
            code = s.stop()
            check("no traceback in the log", code == 143 and "Traceback" not in s.text(), s.text()[-800:])
        finally:
            s.stop()


def server_saves():
    """--save-dir on a slow disk, closed right after a result."""
    import soundfile as sf
    with tempfile.TemporaryDirectory() as d:
        s = Server(["--source", "mic", "--stub", "--slow-disk", "--save-dir", d], wrap=True)
        try:
            a = Tab(s.port)
            a.resume()
            _, res = a.wait(is_("result"), 0, 15)
            early, t = [p.suffix for p in Path(d).iterdir()], time.time()
            code = s.stop()
            files = list(Path(d).iterdir())
            info = sf.info(files[0]) if len(files) == 1 and files[0].suffix == ".wav" else None
            check("closed right after a result: the recording is whole", res and ".wav" not in early and code == 143 and info and info.frames == 30 * SR
                  and "not saved" not in s.text(), (code, early, [p.name for p in files], f"{time.time() - t:.1f} s"))
        finally:
            s.stop()


def warm_cache_command():
    """run.py --warm-cache with the real engine (quick when setup has been run; about a minute and a half with an empty cache)."""
    t = time.time()
    p = subprocess.run([sys.executable, str(ROOT / "run.py"), "--warm-cache"], cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    first, out = time.time() - t, p.stdout + p.stderr
    check("every preset and every example is ready", p.returncode == 0 and "WARN" not in out and all(f"preset {i}/4" in out for i in (1, 2, 3, 4))
          and "22/22 ready" in out, f"{first:.1f} s" if p.returncode == 0 else out[-400:])


def start_errors():
    """Wrong starts end with one line, not with a stack trace."""
    def run(*args):
        p = subprocess.run([sys.executable, str(ROOT / "run.py"), "--no-browser", *args], cwd=str(ROOT), capture_output=True, text=True, timeout=90)
        return p.returncode, (p.stdout + p.stderr)
    code, out = run("--source", "file", "--file", "/no/such/file.wav", "--port", str(free_port()))
    check("a missing file is one clear message", code == 1 and "audio file not found" in out and "Traceback" not in out, out[-300:])
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        k.listen(1)
        code, out = run("--source", "file", "--port", str(k.getsockname()[1]))
    check("a port in use is one clear message", code == 1 and "already in use" in out and "Traceback" not in out, out[-300:])


class DemoLock:
    """A demo that runs from this folder keeps its .run.lock: every test server writes its own into the same file and deletes it
    at the end - without this, run.sh could not find that demo any more."""

    def __enter__(self):
        self.path = ROOT / ".run.lock"
        self.text = self.path.read_text(encoding="utf-8") if self.path.is_file() else None

    def __exit__(self, *exc):
        if self.text is None or self.path.exists():
            return
        try:
            os.kill(int(self.text.split("\n")[0]), 0)          # still there?
        except (OSError, ValueError):
            return
        self.path.write_text(self.text, encoding="utf-8")


PIPELINE = (small_parts, mic_reference_and_inspection, stop_and_cancel, setup_recordings, imports_and_presets, dial_and_rejudge, failures, file_takes,
            new_reference_old_result, lost_sound_is_not_judged, start_names_its_input, all_or_nothing, one_dial_position, the_same_sound,
            silence_around_a_file, labels_and_removal, setup_budget, saved_files, numbered_messages,
            the_list_follows_the_reference, a_preset_is_all_or_nothing, a_hole_is_remembered, stop_at_ten_seconds, old_numbers_leave_a_running_take,
            saved_before_it_is_told, counts_follow_the_rings, one_name_per_recording, the_limit_holds, a_failed_ladder_is_final,
            an_early_loss_is_not_hidden, a_preset_keeps_what_fits, a_whole_take_survives_a_late_stop, a_save_that_cannot_start,
            a_reset_hands_out_each_name_once, a_loss_before_the_take_is_in_place, no_window_after_a_known_loss, the_rest_counts_when_it_was_written,
            a_late_save_is_waited_for, a_skipped_ladder_comes_back, a_take_starts_at_the_request, the_stop_is_fixed_when_it_is_pressed,
            a_file_stops_when_another_is_picked, the_result_on_screen_again, running_demo_and_its_copy, offline_and_warm_up, no_paths_in_the_output)
SERVER = (start_errors, warm_cache_command, server_microphone, server_one_step, server_commands_name_what_was_seen, server_switch_races,
          server_details_of_a_removed_take, server_saves, server_real_time, server_fast)


def main():
    t0 = time.time()
    named = [a for a in sys.argv[1:] if not a.startswith("-")]
    unknown = sorted(set(named) - {g.__name__ for g in PIPELINE + SERVER})
    if unknown:
        print(f"no such group: {', '.join(unknown)}")
        return 2
    for fns, skip in ((PIPELINE, "--server"), (SERVER, "--fast")):
        fns = [g for g in fns if (g.__name__ in named if named else skip not in sys.argv)]
        if fns:
            with DemoLock():
                for g in fns:
                    group(g)
    bad = [n for n, ok in RESULTS if not ok]
    print(f"{len(RESULTS) - len(bad)} of {len(RESULTS)} checks passed in {time.time() - t0:.0f} s" + (f", {len(bad)} FAILED" if bad else ""))
    for n in bad:
        print(f"  FAILED: {n}")
    return 1 if bad else 0


def _worst_case(answer_s=1.0, fails=False):
    """Server 5. A result that is sent again waits right before it goes out until its recording was deleted (0.3 s at most), and the details of a
    recording (/rec/<id>) are ready only after the reference has changed (answer_s at most) - with fails, they are an engine failure then."""
    from concurrent.futures import Future
    P = importlib.import_module("app.pipeline").Pipeline
    emit, shown, analyse, asked = P.emit, P._check_shown, P.analyse_rec, threading.Event()

    def until(cond, seconds):
        t_end = time.time() + seconds
        while not cond() and time.time() < t_end:
            time.sleep(0.005)

    def slow_emit(self, msg, to=None):
        if to is not None and msg.get("type") == "result":
            asked.set()
            until(lambda: self.last_result is None, 0.3)
        emit(self, msg, to)

    def late_check(self):
        if self.last_result is not None and self._listed(self.last_result["rec"]["id"]) is None:
            asked.clear()                                                    # the recording is gone, its result is about to be taken down
            asked.wait(1.0)
        shown(self)

    def late_answer(self, rec):
        out, rev = Future(), self.session.applied_rev

        def wait():
            got = analyse(self, rec).result()
            until(lambda: self.session.applied_rev != rev, answer_s)
            if fails:
                out.set_exception(RuntimeError("the engine could not analyse this recording"))
            else:
                out.set_result(got)
        threading.Thread(target=wait, daemon=True).start()
        return out
    P.emit, P._check_shown, P.analyse_rec = slow_emit, late_check, late_answer


def serve_for_test(argv):
    """--serve [--stub] [--slow-disk] [--worst-case [--answer-wait S] [--answer-fails]] [--session-max S] [--fragile-inputs] [--slow-switch]
    [--slow-library]: servers 2-7 (this process is the server)."""
    C.FILE_PACE = PACE
    app_main = importlib.import_module("app.main")
    opt = {}
    for k in ("--answer-wait", "--session-max"):
        if k in argv:
            i = argv.index(k)
            opt[k] = float(argv[i + 1])
            del argv[i:i + 2]
    if "--session-max" in opt:                                              # a small memory limit: old takes are pushed out soon
        C.SESSION_MAX_S = opt["--session-max"]
    if "--worst-case" in argv:
        argv.remove("--worst-case")
        fails = "--answer-fails" in argv
        if fails:
            argv.remove("--answer-fails")
        _worst_case(opt.get("--answer-wait", 1.0), fails)
    if "--slow-disk" in argv:
        argv.remove("--slow-disk")
        import soundfile as sf
        write = sf.write
        sf.write = lambda *a, **k: (time.sleep(1.5), write(*a, **k))[1]
    if "--stub" in argv:
        argv.remove("--stub")
        stub = _load("stub_engine_v2", ROOT / "tests" / "stub_engine.py").StubEngine
        stub.embedding, stub.embedding_note = False, "stub engine"
        app_main.ENGINE_FACTORY = stub
        audio = importlib.import_module("app.audio")
        audio.MicSource, audio.list_inputs = SimMic, SimMic.inputs
    if "--fragile-inputs" in argv:
        argv.remove("--fragile-inputs")
        _fragile_inputs()
    if "--slow-library" in argv:                                            # a file of the recordings folder takes 1.5 s to open
        argv.remove("--slow-library")
        make = app_main.make_file_source

        def slow_open(ring, session, spec, on_error):
            if spec[0] == "library":
                time.sleep(1.5)
            return make(ring, session, spec, on_error)
        app_main.make_file_source = slow_open
    if "--slow-switch" in argv:                                             # every input switch waits 0.4 s after it dropped the running take
        argv.remove("--slow-switch")
        P = importlib.import_module("app.pipeline").Pipeline
        boundary = P.req_source_switch
        P.req_source_switch = lambda self, quiet=False: (boundary(self, quiet), time.sleep(0.4))[0]
    app_main.main(argv)


if __name__ == "__main__":
    if "--serve" in sys.argv:
        sys.argv.remove("--serve")
        serve_for_test(sys.argv[1:])
    sys.exit(main())

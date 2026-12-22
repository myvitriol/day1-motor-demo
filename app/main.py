"""엔트리 로직. selftest(headless) 와 serve(uvicorn+WS) 두 모드.  (click app/main.py 이식)

fastapi/uvicorn import 는 serve 안에서만 한다 — selftest 는 엔진이 쓰는 것만으로 돈다.
듣기 시작/멈춤은 WS 핸들러가 ctrl 을 직접 뒤집는다(즉답). 중복 명령은
무시하지 않고 현재 상태를 재전송해 어긋난 클라이언트를 치유한다.
Python 은 **코드와 숫자만** 보낸다 — 화면 문장은 페이지가 사전에서 만든다.
"""
import argparse
import collections
import json
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np

from . import config as C
from .audio import FileSource, RingOverrun, WindowSlicer, read_audio
from .pipeline import Pipeline, TimedRing, jsonable, margins
from .session import ANA_HOP_N, ANA_WIN_N, Session, inside_repo

# 테스트 훅 — 테스트 스크립트가 import 한 뒤 엔진 클래스를 바꿔 끼운다(실행 플래그가 아니다).
# None 이면 app.engine.Engine 을 쓴다.
ENGINE_FACTORY = None

CLI_LABEL = "FILE"                             # --file 소스의 화면 이름(파일 이름은 보내지 않는다)


class SwitchFailed(RuntimeError):
    """입력 전환이 실패했다 + 그 자리에 놓을 입력(post: 되살린 옛 입력 · 입력 없음). 놓는 일은 실패 처리와 한 lock 안에서 한다
    (Pipeline.switch_failed) — 전환하던 스레드가 먼저 놓으면 그 번호를 받은 다른 탭의 녹음을 실패 처리가 뒤이어 버린다."""

    def __init__(self, msg, post):
        super().__init__(msg)
        self.post = post


def build_args():
    ap = argparse.ArgumentParser("day1-motor-demo")
    ap.add_argument("--source", choices=["mic", "file"], default="mic",
                    help="audio source (default: mic)")
    ap.add_argument("--file", default=None,
                    help="audio file for --source file; an example id (e.g. motorA_tick) also works "
                         f"(default: the generated example {C.DEFAULT_EXAMPLE})")
    ap.add_argument("--library", default=None,
                    help="folder of real motor recordings (WAV/FLAC), kept outside the repo; "
                         "overrides the MOTOR_LIBRARY environment variable")
    ap.add_argument("--port", type=int, default=C.PORT)
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser")
    ap.add_argument("--selftest", action="store_true",
                    help="headless: engine checks on the selftest example set (with and without the embedding) "
                         "plus one take through the real paced file path; exit 0/1")
    ap.add_argument("--warm-cache", action="store_true",
                    help="compute every example preset and example recording once so that the first use in the demo is "
                         "quick, then exit (setup.sh does this; always exit 0)")
    ap.add_argument("--save-dir", default=None,
                    help="also write every recording as a WAV file into this folder "
                         "(must be outside the repo; default: off)")
    return ap


def make_engine(embedding=True):
    """엔진 하나. embedding=False 는 selftest 가 'embedding 없는 컴퓨터'를 흉내 낼 때(config 사본에서 끈다)."""
    if ENGINE_FACTORY is not None:
        return ENGINE_FACTORY()
    try:
        from .engine import Engine
    except Exception as e:                     # 시작 단계 — 트레이스백 대신 한 줄
        raise SystemExit(f"engine not available (app/engine): {e}")
    if embedding:
        return Engine()
    import types
    cfg = types.SimpleNamespace(**{k: getattr(C, k) for k in dir(C) if k.isupper()})
    cfg.EMB_ENABLE = False
    return Engine(cfg, bench=False)


def resolve_file_arg(args, session):
    """--file → ("example", id) 또는 ("file", "0"). 엔진을 만들기 **전에** 실패해야 한다.

    없는 경로를 그대로 해독기에 넘기면 스택트레이스가 뜨는데, 문서를 따라온 사람에게 그건
    "설치가 깨졌다"로 읽힌다. 여기서 잡아 할 수 있는 명령으로 안내한다.
    올리는 것은 FileNotFoundError 다 — SystemExit(BaseException)로 올리면 실행 중 경로에서
    `except Exception` 을 뚫고 WS task/서버를 끝내 버린다.
    """
    raw = args.file or C.DEFAULT_EXAMPLE
    if session.find_source("example", raw) is not None:
        return ("example", raw)                # 예시 id (가장 흔한 리허설 사용)
    fp = Path(raw)
    if not fp.exists() and not fp.is_absolute() and (C.REPO / fp).exists():
        fp = C.REPO / fp                       # repo 기준 상대경로도 받아준다(어느 폴더에서 돌려도)
    if not fp.is_file():
        # 방금 실패한 명령(기본 예시로 리허설)을 다시 권하지 않는다. 예시를 다시 만드는 길은 setup 이다 —
        # system python 에는 numpy 가 없을 수 있고, make_examples 만으로는 selftest 세트가 안 생긴다.
        # 사람이 준 경로는 파일 이름까지도 찍지 않는다 — 고객 · 품번이 들어 있을 수 있다
        raise FileNotFoundError(
            f"audio file not found: {'the one given with --file' if args.file else 'example ' + raw}\n"
            f"  examples missing? rebuild them:  bash setup.sh\n"
            f"  or give a WAV/FLAC file:         bash run.sh --source file --file /path/to/run.wav")
    import soundfile as sf
    sr = int(sf.info(str(fp)).samplerate)
    min_sr = int(2 * C.ENG_FMAX)
    if sr < min_sr:
        # 낮은 rate 녹음은 48 kHz 로 올려도 위쪽 분석 대역(ENG_FMAX 까지)이 비어 있다 — 엔진이 그 빈 대역을
        # 소리 차이로 재서 정상 모터가 '범위 밖'으로 나온다.
        # make_pipeline 이 한 줄로 끝낸다(외부 녹음 폴더는 session 이 같은 기준으로 목록에서 뺀다).
        raise RuntimeError(f"recorded at {sr} Hz - below {min_sr} Hz the top analysis bands "
                           f"(up to {C.ENG_FMAX / 1000:g} kHz) are empty; use a 44.1 or 48 kHz recording")
    audio, sr = read_audio(fp, CLI_LABEL, max_s=C.TAKE_MAX_S)
    session.set_cli_file(CLI_LABEL, audio, sr=sr)
    return ("file", "0")


def _why(e, path=None) -> str:
    """파일 · 폴더 오류를 경로도 이름도 없이 한 줄로 — 해독기와 OS 의 오류 문자열에는 전체 경로가 들어 있다."""
    s = getattr(e, "error_string", None) or getattr(e, "strerror", None)
    if not s:
        s = type(e).__name__ if isinstance(e, OSError) else str(e)
    s = str(s)
    if path:
        fp = Path(path)
        for p in (str(fp.resolve()), str(fp.expanduser()), str(path), fp.name):      # 긴 것부터
            s = s.replace(p, "the file") if p else s
    return s.strip().rstrip(".")


def resolve_save_dir(arg):
    """--save-dir → Path 또는 None. 녹음은 고객 소리다 — repo 안에는 절대 쓰지 않는다."""
    if not arg:
        return None
    p = Path(arg).expanduser()
    if inside_repo(p):
        print("[save] refusing --save-dir inside the repo tree - recordings are not saved")
        return None
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"[save] cannot create the save folder ({_why(e)}) - recordings are not saved")
        return None
    return p.resolve()


def make_file_source(ring, session, spec, on_error):
    """예시 · 외부 녹음 · CLI 파일 하나 = 녹음 하나. 닫힌 채로 만든다 — 듣기를 시작해야(begin) 첫 sample 부터 흐른다."""
    kind, sid = spec
    audio, info = session.load_source(kind, sid)
    if audio is None:
        raise RuntimeError(f"cannot read {kind} source {sid}")
    src = FileSource(ring, audio, on_error=on_error, kind=kind, sid=str(sid), label=info.get("label") or str(sid),
                     url=session.source_url(kind, sid))
    src.sr_orig = info.get("sr_orig")          # 원래 sample rate — 엔진이 비어 있는 위쪽 대역을 견주지 않게
    return src


def make_pipeline(args, emit, examples_dir=None):
    session = Session(examples_dir=examples_dir, library_dir=getattr(args, "library", None))
    spec = None
    if args.source == "file":
        try:
            spec = resolve_file_arg(args, session)
        except FileNotFoundError as e:         # 시작 단계 = 여기서 끝낸다(트레이스백 없이)
            raise SystemExit(str(e))
        except Exception as e:                 # 해독 실패 · 손상 파일 — 이것도 한 줄로
            raise SystemExit(f"cannot open the audio file: {_why(e, args.file)}")
    save_dir = resolve_save_dir(getattr(args, "save_dir", None))
    ring = TimedRing(int(C.RING_S * C.SR))
    eng = make_engine()
    win_q = queue.Queue(maxsize=C.QUEUE_MAX)
    ctrl = Pipeline(ring, win_q, eng, session, emit, realtime=True, save_dir=save_dir)
    # 시작은 늘 대기(standby · 정지)다 — 듣기는 사람이 시작을 누를 때 시작한다(파일의 소리도 그 제스처 안에서 난다)
    if args.source == "file":
        try:
            src = make_file_source(ring, session, spec, ctrl.fail)
        except Exception as e:
            raise SystemExit(f"cannot open the audio file: {_why(e)}")
    else:
        from .audio import MicSource, NoSource
        try:                                   # 기본 장치가 48kHz 로 안 열려도 서버는 뜬다
            src = MicSource(ring, on_error=ctrl.fail)
        except Exception as e:
            print(f"[audio] mic not started: {e}")
            print("[audio] -> open the page and pick an input from the menu")
            src = NoSource(str(e))
    slicer = WindowSlicer(ring, win_q, src.eof, on_error=ctrl.fail)
    ctrl.src, ctrl.slicer = src, slicer        # status() 가 파이프라인 건강을 보고
    return ring, eng, session, ctrl, src, slicer


# ── selftest ────────────────────────────────────────────────────
AXIS_KEYS = ("wobble", "tone", "loud", "sharp", "perc")
CHANGES = ("tick", "tone", "hiss", "loud", "wobble", "faint")
# selftest 세트에 있어야 하는 예시(common.sh examples_present 와 같은 목록 — 바꾸면 같이)
SELFTEST_NEED = (["room_noise", "motorA_ref", "motorA_later"] + [f"motorA_{c}" for c in CHANGES]
                 + [f"normal_{i:02d}" for i in range(1, 9)] + [f"fault_{c}" for c in CHANGES])
RESULT_KEYS = {
    "": ("rec", "state", "scene", "embedding", "verdict", "axes", "windows", "map", "diff", "box", "nearest", "level",
         "disp"),
    "rec": ("id", "label", "role", "dur_s", "n_win", "n_block", "n_valid", "n_block_valid", "check"),
    "verdict": ("kind", "hold", "r", "T", "thr", "G_emb", "G_band", "r_emb", "r_band", "fixed", "A", "top", "top_axis",
                "n_in", "n_out", "ring_in", "margin", "far_ref", "far_ratio", "provisional", "unit_based"),
    "disp": ("env", "spec", "cols", "rows", "hop_s", "dur_s", "f_lo", "f_hi"),
}
AXIS_FIELDS = ("key", "value", "valid", "unit", "aux", "z", "center", "spread", "band", "edge", "side", "out", "ref", "dist")
ROW_KEYS = ("idx", "t_s", "check", "vote", "T", "r", "emb", "band", "r_emb", "r_band", "ring_in", "take", "axes", "steady", "near",
            "ref")
WINDOW_KEYS = ("take_id", "idx", "t_s", "role", "state", "scene", "embedding", "check", "steady", "axes", "scores",
               "ring_in", "kind", "provisional", "take", "level")
SO_FAR_KEYS = ("n_win", "n_valid", "n_block_valid", "kind", "hold", "T", "r", "G_emb", "G_band", "r_emb", "r_band", "fixed",
               "top", "top_axis", "n_in", "n_out", "provisional", "ring_in")
APPLIED_KEYS = ("state", "scene", "has_samples", "embedding", "n_motor", "n_take", "n_win", "n_block", "n_sample", "unit",
                "n_unit", "thr", "floored", "outlier", "margins", "axes", "noise", "normals", "samples", "proposal", "map")


def result_schema_problems(r) -> list:
    """Result(ENGINE_v2)의 모양 검사 — 빠진 키 · 틀린 타입 · strict JSON 이 아닌 값을 문장 목록으로."""
    bad = []
    if not isinstance(r, dict):
        return ["result is not an object"]
    for part, keys in RESULT_KEYS.items():
        o = r if part == "" else (r.get(part) or {})
        bad += [f"missing {part + '.' if part else ''}{k}" for k in keys if k not in o]
    if r.get("state") not in ("s0", "faults", "diff", "base", "range"):
        bad.append(f"bad state {r.get('state')!r}")
    if (r.get("verdict") or {}).get("kind") not in ("in", "out", "hold", "locked", "none"):
        bad.append(f"bad verdict.kind {(r.get('verdict') or {}).get('kind')!r}")
    ax = r.get("axes")
    n_win = len(r.get("windows") or [])
    if not isinstance(ax, list) or [a.get("key") for a in ax if isinstance(a, dict)] != list(AXIS_KEYS):
        bad.append("axes must be 5 objects in the order wobble,tone,loud,sharp,perc")
    else:
        bad += [f"missing axes[{a['key']}].{k}" for a in ax for k in AXIS_FIELDS if k not in a]
        if any(len(a.get("dist") or []) != n_win for a in ax):
            bad.append("axes[].dist must hold one value per window")
    bad += [f"missing windows[].{k}" for k in ROW_KEYS if n_win and k not in r["windows"][0]]
    if (r.get("map") or {}).get("mode") not in ("polar", "mds", "empty"):
        bad.append(f"bad map.mode {(r.get('map') or {}).get('mode')!r}")
    try:
        json.dumps(r, allow_nan=False)
    except Exception as e:
        bad.append(f"not strict JSON: {e}")
    return bad


def applied_schema_problems(info) -> list:
    """AppliedInfo 의 모양 검사 — 화면은 setup.applied 로 이 칸들을 그대로 받는다."""
    bad = [f"missing {k}" for k in APPLIED_KEYS if k not in info]
    ax = info.get("axes")
    if info.get("state") == "s0":
        if ax is not None:
            bad.append("axes must be null in s0")
    elif not isinstance(ax, list) or [a.get("key") for a in ax] != list(AXIS_KEYS):
        bad.append("axes must be 5 objects in the order wobble,tone,loud,sharp,perc")
    try:
        json.dumps(info, allow_nan=False)
    except Exception as e:
        bad.append(f"not strict JSON: {e}")
    return bad


def _ensure_selftest_set(d: Path) -> bool:
    if (d / "examples.json").is_file():
        return True
    gen = C.REPO / "tools" / "make_examples.py"
    if not gen.is_file():
        return False
    import subprocess
    print("SELFTEST generating the selftest example set (other seeds) ...", flush=True)
    try:
        subprocess.run([sys.executable, str(gen), "--selftest-set"], cwd=str(C.REPO),
                       timeout=300, check=False)
    except Exception as e:
        print(f"SELFTEST cannot run the example generator: {e}")
    return (d / "examples.json").is_file()


class _RealPath(threading.Thread):
    """selftest 의 실제 경로 1건: 파일 → ring → listening → 10초 단위 → finish → result (실시간 페이싱).

    **실시간으로 돈다.** 빨리 밀어 넣으면 machine 속도에 따라 다른 것을 시험하게 된다(click 이 새 설치에서 실측한 함정).
    30초짜리 1건이라 그만큼 걸리고, 그동안 엔진 확인을 다른 엔진 인스턴스로 같이 돌린다."""

    def __init__(self, d: Path):
        super().__init__(daemon=True, name="selftest-real-path")
        self.events, self.phases, self.err = [], [], None
        self.got_result, self.applied = threading.Event(), threading.Event()
        args = argparse.Namespace(source="file", file=C.SELFTEST_FILE, library=None, save_dir=None)
        self.ring, self.eng, self.session, self.ctrl, self.src, self.slicer = make_pipeline(args, self._emit, examples_dir=d)

    def _emit(self, msg):
        self.events.append(msg)
        if msg.get("type") == "result":
            self.got_result.set()
        elif msg.get("type") == "setup" and msg.get("busy") is None and msg.get("state") == "base":
            self.applied.set()

    def run(self):
        c = self.ctrl
        try:
            self.src.start(); self.slicer.start(); c.start()
            c.req("preset", "base")            # 한 대 기준(이 세트의 motorA_ref)을 적용
            if not self.applied.wait(90):
                self.err = "preset base was not applied"
                return
            why = c.start_take("inspect")      # 재생 = 파일이 첫 sample 부터 실시간으로 흐르기 시작
            if why:
                self.err = f"the take did not start: {why[1]}"
                return
            t_end = time.time() + C.SELFTEST_TIMEOUT_S
            while True:
                ph = c._phase_now()
                if not self.phases or self.phases[-1] != ph:
                    self.phases.append(ph)
                if self.got_result.is_set() or time.time() > t_end:
                    break
                time.sleep(0.005)
            if c._phase_now() != self.phases[-1]:
                self.phases.append(c._phase_now())
        except BaseException as e:             # SystemExit 포함 — 결과로만 남긴다
            self.err = f"{type(e).__name__}: {e}"
        finally:
            c.stop(); self.src.stop(); self.slicer.stop()

    def check(self):
        """(ok, 한 줄 설명)."""
        res = next((e for e in self.events if e.get("type") == "result"), None)
        if self.err or res is None:
            return False, self.err or f"no result within {C.SELFTEST_TIMEOUT_S:g} s (phases {self.phases})"
        wins = [e for e in self.events if e.get("type") == "window"]
        i_res = self.events.index(res)
        late = any(e.get("type") == "window" for e in self.events[i_res:])
        rec, v = res.get("rec") or {}, res.get("verdict") or {}
        want, _ = self.session.load_source("example", C.SELFTEST_FILE)
        got = self.session.get(rec.get("id"))
        same = got is not None and np.array_equal(got.audio, want)         # 파일의 sample 이 그대로 엔진까지 갔다
        n = rec.get("n_win")
        in_order = [w.get("idx") for w in wins] == list(range(n or 0)) and [w.get("n_win") for w in wins] == [
            i + 1 for i in range(n or 0)]
        live_r = ((wins[-1].get("take") or {}) if wins else {}).get("r")
        agree = live_r is not None and v.get("r") is not None and abs(live_r - v["r"]) <= 0.002
        probs = result_schema_problems({k: x for k, x in res.items()})
        done = any(e.get("type") == "take" and e.get("event") == "done" for e in self.events[:i_res])
        # finishing 은 수십 ms 일 수 있다 — 바쁜 컴퓨터에서 polling 이 그 사이를 못 봤다고 실패로 치지 않는다
        phases_ok = [p for p in self.phases if p != "finishing"] == ["listening", "result"] and done
        ok = phases_ok and same and in_order and not late and agree and v.get("kind") == "in" and not probs
        return ok, (f"phases {'>'.join(self.phases)}, {rec.get('dur_s')} s, {len(wins)} windows"
                    f"{'' if in_order and not late else ' OUT OF ORDER'}, samples {'unchanged' if same else 'CHANGED'}, "
                    f"r live {live_r} = result {v.get('r')} ({v.get('kind')})" + (f"; {probs[0]}" if probs else ""))


def _engine_checks(tag, eng, st, report):
    """두 장면(한 대 기준 · 여러 대 기준)을 selftest 세트로 확인한다. 한 줄에 하나."""
    schema_bad = []

    def load(sid):
        a, info = st.load_source("example", sid)
        if a is None:
            raise RuntimeError(f"cannot read {sid}")
        return a, info

    def take(sid, label, role):
        a, info = load(sid)
        return (f"ST_{sid}", label, a, {"motor": info["motor"], "role": role, "sr_orig": info["sr_orig"],
                                        "dur_s": round(len(a) / C.SR, 3)})

    def ana(sid, audio=None, rid=None, motor=None):
        a = load(sid)[0] if audio is None else audio
        r = eng.analyse(rid or f"ST_T_{sid}", "M01", a, role="test", meta={"motor": motor, "role": "test"})
        p = result_schema_problems(r)
        if p:
            schema_bad.append(f"{sid}: {p[0]}")
        return r

    def kind(r):
        return (r.get("verdict") or {}).get("kind")

    def rr(r):
        v = (r.get("verdict") or {}).get("r")
        return "-" if v is None else f"{v:.3g}"

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        report(f"{tag}: {name}", ok, detail)

    def intents(sids, motor_of=lambda sid: None):
        """예시마다 의도(manifest intent.range · axis)와 엔진을 맞대 본다. range 가 null 이면 축이 켜지는지만."""
        bad, seen = [], []
        for sid in sids:
            it = st.intent_of(sid) or {}
            r = ana(sid, motor=motor_of(sid))
            outs = [a["key"] for a in r["axes"] if a.get("out")]
            name = sid.split("_", 1)[1]
            seen.append(f"{name} {kind(r)} {rr(r)}" + (f" [{'+'.join(outs)}]" if outs else ""))
            if it.get("range") in ("in", "out") and kind(r) != it["range"]:
                bad.append(f"{name}: expected {it['range']}")
            if it.get("axis") and it["axis"] not in outs:
                bad.append(f"{name}: axis {it['axis']} not flagged")
        return not bad, "; ".join(bad + [", ".join(seen)])

    noise = load("room_noise")[0]
    ref = take("motorA_ref", "N1", "normal")
    six = [take(f"normal_{i:02d}", f"N{i}", "normal") for i in range(1, 7)]
    smp = [take(f"fault_{c}", f"F{i + 1}", "fault") for i, c in enumerate(("tick", "loud", "tone", "faint"))]

    def c_gates():
        got = []
        for what, norm, flt, want, knd in (
                ("nothing", [], [], "s0", "none"),
                ("one motor 50 s", [ref[:2] + (ref[2][:50 * C.SR],) + ref[3:]], [], "diff", "none"),
                ("one motor 60 s", [ref], [], "base", None),
                ("4 motors", six[:4], [], "diff", "none"),
                ("5 motors", six[:5], [], "range", None),
                ("3 samples", [], smp[:3], "faults", "locked")):
            info = eng.apply(noise, norm, flt)
            schema_bad.extend(f"applied ({what}): {p}" for p in applied_schema_problems(info)[:1])
            r = ana("normal_07")
            good = info.get("state") == want and r.get("state") == want and (knd is None or kind(r) == knd)
            got.append((good, f"{what} -> {info.get('state')}/{kind(r)}"))
        return all(g for g, _ in got), ", ".join(t for _, t in got)
    check("states and gates", c_gates)

    def c_base():
        info = eng.apply(noise, [ref], [])
        rs = [p.get("r") for p in (info.get("map") or {}).get("points") or []]
        ok = (info.get("state") == "base" and info.get("scene") == "S" and (info.get("n_unit") or 0) >= C.BASE_MIN_BLOCKS
              and (info.get("thr") or 0) > 0 and rs and all(x is not None and x <= 1.0 + 1e-6 for x in rs))
        return ok, f"{info.get('n_unit')} blocks of 10 s, thr {info.get('thr')}, own r max {max(rs) if rs else None}"
    check("one-motor reference", c_base)
    check("one motor: examples", lambda: intents(["motorA_later"] + [f"motorA_{c}" for c in CHANGES]))

    def c_self():
        r = ana("motorA_ref")                  # 엔진이 sample 로 알아본다 — id 를 넘기지 않는다(앱과 같다)
        v = r["verdict"]
        return bool(v.get("unit_based")) and v.get("kind") == "in", f"unit_based={v.get('unit_based')} {v.get('kind')} {rr(r)}"
    check("the reference itself", c_self)

    def c_live():
        x = load("motorA_tick")[0]
        ws = [eng.window("ST_LIVE", x[k * ANA_HOP_N:k * ANA_HOP_N + ANA_WIN_N], k, k * C.ANA_HOP_S) for k in range(9)]
        r = eng.finish("ST_LIVE", "M01", x)
        a = [w["scores"]["r"] for w in ws]
        b = [w["r"] for w in r["windows"]]
        miss = [k for k in WINDOW_KEYS if k not in ws[-1]] + [f"take.{k}" for k in SO_FAR_KEYS if k not in ws[-1]["take"]]
        ok = a == b and all(x is not None for x in a) and ws[-1]["take"]["r"] == r["verdict"]["r"] and not miss
        return ok, f"9 windows, r {a[0]}..{a[-1]}, live = offline {a == b}" + (f", missing {miss}" if miss else "")
    check("live windows = result", c_live)

    def c_var():
        x = load("motorA_later")[0]
        ana("motorA_later")
        v = eng.variants("ST_T_motorA_later", x)
        rs = [d.get("r") for d in v.get("ladder") or []]
        ok = [d.get("db") for d in v.get("ladder") or []] == list(C.INJECT_DB) and None not in rs and rs[-1] > (v.get("r0") or 0)
        return ok, f"r {v.get('r0')} -> " + " / ".join(f"+{d:g} dB {r}" for d, r in zip(C.INJECT_DB, rs))
    check("sensitivity ladder", c_var)

    def c_hold():
        x = load("motorA_later")[0]
        got = []
        for name, y in (("silent", np.zeros(30 * C.SR, np.float32)), ("clip", np.clip(x * 8.0, -1.0, 1.0)),
                        ("short", x[:6 * C.SR])):
            v = ana(name, audio=y, rid=f"ST_{name}")["verdict"]
            got.append((v.get("kind") == "hold" and v.get("hold") == name, f"{name} -> {v.get('kind')}/{v.get('hold')}"))
        return all(g for g, _ in got), ", ".join(t for _, t in got)
    check("holds", c_hold)

    def c_range():
        info = eng.apply(noise, six, [])
        rs = [n.get("r") for n in info.get("normals") or []]
        ok = (info.get("state") == "range" and info.get("scene") == "M" and info.get("n_unit") == 6
              and all(x is not None and x <= 1.0 + 1e-6 for x in rs))
        return ok, f"{info.get('n_motor')} motors, thr {info.get('thr')}, own r max {max(rs) if rs else None}"
    check("several-motors reference", c_range)
    motor = lambda sid: load(sid)[1]["motor"]                      # noqa: E731
    check("several motors: examples",
          lambda: intents(["normal_07", "normal_08"] + [f"fault_{c}" for c in CHANGES], motor))

    def c_samples():
        info = eng.apply(noise, six, smp)
        p = info.get("proposal") or {}
        r = ana("fault_tick", motor=motor("fault_tick"))
        near = (r.get("nearest") or {}).get("sample")
        ok = (bool(info.get("has_samples")) and info.get("state") == "range" and p.get("reason") == "ok"
              and p.get("pos") in C.DIAL_POS and kind(r) == "out" and near not in (None, "ST_fault_tick"))
        return ok, f"proposal {p.get('pos')}/{p.get('reason')}, nearest other sample {near}"
    check("with samples", c_samples)

    def c_live_axes():
        x = load("normal_07")[0][3 * C.SR:4 * C.SR]
        ts = []
        for _ in range(7):
            t = time.perf_counter()
            out = eng.live(x)
            ts.append((time.perf_counter() - t) * 1000)
        ms = float(np.median(ts))              # 느린 것만으로는 실패가 아니다 — 막대가 늦을 뿐 판정은 그대로다(doctor 도 경고만)
        return len(out.get("values") or []) == 5, f"median {ms:.0f} ms" + (
            f" - over the budget of {C.LIVE_BUDGET_MS:g} ms, the live bars may lag" if ms > C.LIVE_BUDGET_MS else "")
    check("live axes", c_live_axes)
    check("result schema", lambda: (not schema_bad, "; ".join(schema_bad[:3]) or "strict JSON, all fields"))


def selftest(args):
    """selftest 세트(데모 세트와 다른 seed)로: 두 장면 × (embedding 있음 · 없음) + 실제 경로 1건(실시간).
    한 줄에 하나씩 쓰고 끝에 SELFTEST PASS / FAIL. DAL 이 없는 컴퓨터에서는 embedding 쪽이 SKIP(실패 아님)."""
    t_start = time.time()
    rows = []

    def report(name, ok, detail=""):
        rows.append((name, ok))
        word = "SKIP" if ok is None else ("PASS" if ok else "FAIL")
        print(f"SELFTEST {name:<32} {word}  {detail}".rstrip(), flush=True)

    d = C.SELFTEST_DIR
    if not _ensure_selftest_set(d):
        print(f"SELFTEST FAIL: selftest example set missing ({d.name}) - "
              f"run: python tools/make_examples.py --selftest-set")
        return 1
    st = Session(examples_dir=d)
    missing = [i for i in SELFTEST_NEED if st.find_source("example", i) is None]
    if missing:
        print(f"SELFTEST FAIL: selftest set lacks {', '.join(missing)} - "
              f"run: python tools/make_examples.py --selftest-set")
        return 1

    real = None
    try:                                       # 엔진은 차례로 만든다(ECHO 를 두 스레드에서 한꺼번에 올리지 않게)
        real = _RealPath(d)
        real.start()
    except BaseException as e:
        report("real path", False, f"{type(e).__name__}: {e}")
    try:
        eng = make_engine()
    except BaseException as e:
        report("engine", False, f"{type(e).__name__}: {e}")
        eng = None
    if eng is not None:
        if getattr(eng, "embedding", False):
            _engine_checks("echo", eng, st, report)
            eng = make_engine(embedding=False)
        else:
            report("echo: embedding", None, f"not available here ({getattr(eng, 'embedding_note', None)}) - band score only")
        _engine_checks("band", eng, st, report)
    if real is not None:
        real.join(timeout=C.SELFTEST_TIMEOUT_S + 100)
        report("real path", *real.check())
    n_fail = sum(1 for _, ok in rows if ok is False)
    n_skip = sum(1 for _, ok in rows if ok is None)
    print(f"SELFTEST {len(rows) - n_fail - n_skip}/{len(rows) - n_skip} checks passed"
          + (f", {n_skip} skipped" if n_skip else "") + f" in {time.time() - t_start:.1f} s")
    print("SELFTEST", "PASS" if n_fail == 0 else "FAIL")
    return 0 if n_fail == 0 else 1


# ── 미리 계산 (setup.sh 마지막 단계) ────────────────────────────
def warm_cache():
    """예시 묶음마다 적용을 한 번, 예시 녹음마다 분석을 한 번 — 10초 단위의 특징 · embedding 이 .cache 에 남아, 첫 시연에서 묶음을
    골랐을 때 수십 초를 기다리지 않는다. 앱과 같은 길(Session.add_take → apply_inputs → Engine.apply)로 넣는다. 이미 있으면 읽기만
    한다. 하나가 실패해도 나머지를 잇고 늘 0 으로 끝난다 — 이게 없어도 데모는 돈다(처음 한 번 느릴 뿐이다)."""
    t_start = time.time()
    st = Session()
    names = [n for n in st.preset_names() if n != "clear"]
    takes = [e["id"] for e in st.examples if not e["role"].lower().startswith(("noise", "room"))]
    if not takes:
        print("[warm] no example recordings here - nothing to prepare")
        return 0
    try:
        eng = make_engine()
    except (Exception, SystemExit) as e:
        print(f"[warm] WARN engine not available ({type(e).__name__}) - the first use of a preset will be slow")
        return 0

    def add(role, sid):
        a, info = st.load_source("example", sid)
        if a is None:
            raise RuntimeError(f"cannot read {sid}")
        st.add_take(st.new_id(), role, a, "import", motor=info["motor"], sr_orig=info["sr_orig"])

    for i, name in enumerate(names, 1):
        t, p = time.time(), st.presets[name]
        try:
            st.reset_setup()
            for role, ids in (("noise", [p["noise"]] if p["noise"] else []), ("normal", p["normals"]), ("fault", p["faults"])):
                for sid in ids:
                    add(role, sid)
            inp = st.apply_inputs()
            info = eng.apply(inp["noise"], inp["normals"], inp["faults"])
            if info.get("error"):
                raise RuntimeError(info["error"])
            print(f"[warm] preset {i}/{len(names)} {name:<14} ready  ({len(p['normals'])} normal, {len(p['faults'])} fault "
                  f"recordings, {time.time() - t:.1f} s)", flush=True)
        except Exception as e:
            print(f"[warm] WARN preset {i}/{len(names)} {name}: {type(e).__name__}: {e} - skipped", flush=True)
    print(f"[warm] analysing {len(takes)} example recordings ...", flush=True)
    t, n_ok = time.time(), 0
    for sid in takes:
        try:
            a, info = st.load_source("example", sid)
            res = eng.analyse(f"WARM_{sid}", sid, a, meta={"motor": info["motor"], "role": "test", "sr_orig": info["sr_orig"]})
            n_ok += (res.get("verdict") or {}).get("hold") != "error"
        except Exception as e:
            print(f"[warm] WARN {sid}: {type(e).__name__}: {e} - skipped", flush=True)
    print(f"[warm] example recordings {n_ok}/{len(takes)} ready  ({time.time() - t:.1f} s)")
    print(f"[warm] done in {time.time() - t_start:.1f} s")
    return 0


# ── serve ───────────────────────────────────────────────────────
def _build_id():
    """코드 버전 식별자. 브라우저가 재연결할 때 이걸 비교해 **스스로 새로고침**한다.

    git pull 로 백엔드는 새 코드가 되지만, 이미 열려 있는 탭은 웹 파일을 다시 요청하지 않아
    옛 화면이 그대로 남는다. WS 는 자동 재연결되므로 화면과 백엔드가 어긋난 채로 계속 도는
    상황이 생긴다. 커밋 해시만 쓰면 개발 중(uncommitted)에는 안 바뀌므로, **페이지가 받는
    모든 웹 파일**(click 은 index.html 하나였다 — 이 페이지는 js 가 여러 개다)의 이름 · 크기 · mtime 을 섞는다.
    """
    import hashlib
    import subprocess
    h = ""
    try:
        h = subprocess.run(["git", "-C", str(C.REPO), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=2).stdout.strip()
    except Exception:
        pass
    dig = hashlib.sha1()
    try:
        for p in sorted(C.WEB_DIR.rglob("*")):
            if p.is_file():
                st = p.stat()
                dig.update(f"{p.relative_to(C.WEB_DIR)}:{st.st_size}:{st.st_mtime_ns}\n".encode())
    except Exception:
        pass
    return f"{h or 'nogit'}-{dig.hexdigest()[:10]}"


BUILD_ID = _build_id()


def _np_default(o):
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"not JSON serializable: {type(o).__name__}")


def dumps(msg) -> str:
    """빠른 길: 깨끗한 메시지는 그대로. NaN · numpy 가 섞였으면 정리해서 다시(JSON 에 NaN 금지)."""
    try:
        return json.dumps(msg, allow_nan=False, default=_np_default, separators=(",", ":"))
    except (ValueError, TypeError):
        return json.dumps(jsonable(msg), allow_nan=False, separators=(",", ":"))


SKIPPABLE = ("stream", "axes")                 # 밀리면 건너뛰어도 되는 것(다음 tick 이 덮는다). 나머지는 꼭 가야 한다


class SendLane:
    """보낼 메시지 줄 하나. 방송 큐(모든 탭 공용)와 탭마다 outbox 가 같은 규칙을 쓴다.

    줄이 차면 **가장 오래된 stream · axes 하나를 버리고** 새 메시지를 넣는다 — 결과 · 셋업 · 제어 메시지는
    밀린 실시간 프레임 때문에 버려지지 않는다. 줄이 전부 꼭 갈 메시지로 찼을 때만 새 stream · axes 는 건너뛰고
    (skipped), 꼭 갈 메시지는 넣지 못한다(full — 탭이면 끊어서 다시 붙게 한다, hello 가 상태를 되돌린다).
    예전에는 asyncio.Queue 라 넘치면 새 메시지를 버렸다: 방송 큐에 stream 1,000개가 쌓인 뒤의 결과가 사라졌고,
    빈 outbox 에 stream 200개 + 결과가 한 번에 들어오면 하나도 보내기 전에 멀쩡한 탭이 1013 으로 끊겼다.
    이벤트 루프 스레드에서만 쓴다(락 없음). 꺼내는 쪽은 하나(방송 task 또는 그 탭의 sender)다."""

    def __init__(self, maxsize):
        import asyncio
        self.maxsize = max(1, int(maxsize))
        self.items = collections.deque()       # (skippable, item) — 넣은 순서대로 나간다
        self._ev = asyncio.Event()

    def qsize(self) -> int:
        return len(self.items)

    def clear(self):
        self.items.clear()

    def put(self, item, skippable=False) -> str:
        """'ok' | 'evicted'(가장 오래된 stream · axes 하나를 버리고 넣었다) | 'skipped'(새 stream · axes 를 버렸다)
        | 'full'(꼭 갈 메시지인데 줄이 전부 꼭 갈 메시지라 넣지 못했다)."""
        res = "ok"
        if len(self.items) >= self.maxsize:
            idx = next((i for i, (sk, _) in enumerate(self.items) if sk), None)
            if idx is None:
                return "skipped" if skippable else "full"
            del self.items[idx]
            res = "evicted"
        self.items.append((bool(skippable), item))
        self._ev.set()
        return res

    async def get(self):
        while not self.items:
            self._ev.clear()
            await self._ev.wait()
        return self.items.popleft()[1]


class Tab:
    """붙어 있는 탭 하나: 보낼 줄(직렬화한 문자열)과, 그 탭의 hello 가 담은 마지막 메시지 번호."""
    __slots__ = ("lane", "seen")

    def __init__(self, lane, seen):
        self.lane, self.seen = lane, int(seen)


class Hub:
    """방송: 번호(ev)가 붙은 메시지를 공용 줄에 받아 탭마다의 줄로 나눠 넣는다. 이벤트 루프 스레드에서만 쓴다.

    - 탭은 자기 hello 에 담긴 번호(seen) **뒤의 것만** 받는다. 예전에는 줄에 남아 있던 window 0 이 그것을 이미 담은 hello 바로 뒤에
      다시 왔다.
    - 꼭 갈 메시지를 탭의 줄에 넣지 못하면 그 탭을 끊고, 공용 줄에 넣지 못하면 모든 탭을 끊는다(drop(ws, why)). 페이지는 곧 다시
      붙고 새 hello 가 그 일까지 담은 상태를 준다 — 결과 하나가 조용히 빠진 채 이어지는 연결은 없다."""

    def __init__(self, maxsize, drop):
        self.lane, self.drop = SendLane(maxsize), drop
        self.tabs = {}                         # ws -> Tab
        self._warned, self._lost = False, 0

    def push(self, msg, to=None):
        """메시지 하나를 공용 줄에. to = 그 탭에만 보내는 답(방송과 같은 줄을 지나 순서가 섞이지 않는다)."""
        res = self.lane.put((to, msg), msg.get("type") in SKIPPABLE)
        if res == "ok":
            # 절반까지 비면 되돌린다 — 다음 넘침도 다시 알린다(예전에는 첫 넘침 뒤로 영영 조용했다).
            # 바로 다음 put 에서 되돌리면 넘침이 이어지는 동안 경고 · 회복 줄이 tick 마다 번갈아 찍힌다.
            if self._warned and self.lane.qsize() <= self.lane.maxsize // 2:
                print(f"[ws] broadcast queue has room again ({self._lost} live frame(s) dropped)")
                self._warned, self._lost = False, 0
            return
        if res == "full":                      # 줄이 전부 꼭 갈 메시지다 — 루프가 오래 멈췄을 때뿐이다
            print(f"[ws] WARN broadcast queue full of must-have messages - {len(self.tabs)} connection(s) closed to resync")
            self.lane.clear()                  # 남은 것도 새 hello 가 담는다
            for ws in list(self.tabs):
                self.drop(ws, "missed a message")
            return
        self._lost += 1
        if not self._warned:
            print("[ws] WARN broadcast queue full - dropping the oldest stream frames")
            self._warned = True

    def join(self, ws, hello, seen):
        """탭을 붙인다 → 그 탭의 줄. hello(문자열)가 맨 앞이고, 그 뒤로는 seen 보다 큰 번호만 들어간다."""
        lane = SendLane(C.WS_OUTBOX_MAX)
        lane.put(hello, False)
        self.tabs[ws] = Tab(lane, seen)
        return lane

    def fan_out(self, to, msg):
        """공용 줄에서 꺼낸 하나를 탭들의 줄에 넣는다 — 탭을 기다리지 않으므로 느린 탭 하나가 나머지를 막지 못한다."""
        try:
            txt = dumps(msg)
        except Exception as e:
            print(f"[ws] dropped unserializable message type={msg.get('type')}: {e}")
            return
        skippable = msg.get("type") in SKIPPABLE
        for ws, tab in list(self.tabs.items()):
            if (to is not None and ws is not to) or msg.get("ev", tab.seen + 1) <= tab.seen:
                continue
            if tab.lane.put(txt, skippable) == "full":     # 오래된 stream · axes 를 비워도 자리가 없다
                self.drop(ws, "outbox full")


_RANGE_RE = re.compile(r"bytes=(?:([0-9]+)-([0-9]*)|-([0-9]+))")


def parse_byte_range(header, n):
    """Range 헤더 → (206, start, end)(양끝 포함) | (416, None, None) | (200, None, None)(무시하고 전체).

    단일 구간 세 꼴만 범위로 친다: bytes=<수>-<수> · bytes=<수>- · bytes=-<수>(끝에서 N byte). 그 밖은 전부 무시한다
    (RFC 9110 §14.2) — 하이픈 없는 'bytes=3', int() 가 받아 주는 '1_0' · '+3' · 공백, 여러 구간, 끝 < 시작.
    예전에는 int() 로 읽어서 'bytes=3' 이 206(3번째 byte 부터 끝까지), 'bytes=1_0-12' 가 10–12 로 처리됐다."""
    m = _RANGE_RE.fullmatch((header or "").strip())
    if m is None:
        return 200, None, None
    first, last, suffix = m.groups()
    try:
        if suffix is not None:
            k = int(suffix)
            if k <= 0 or n <= 0:
                return 416, None, None             # 끝에서 0 byte = 고를 것이 없다
            return 206, max(0, n - k), n - 1
        start = int(first)
        end = int(last) if last else n - 1
    except ValueError:                             # 수천 자리 숫자(int 자릿수 상한)
        return 200, None, None
    if last and end < start:
        return 200, None, None                     # 끝 < 시작 = 잘못된 구간 → 무시
    if start >= n:
        return 416, None, None
    return 206, start, min(end, n - 1)


def serve(args):
    import asyncio
    import webbrowser
    from contextlib import asynccontextmanager

    import uvicorn
    from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
    from fastapi.staticfiles import StaticFiles

    from .audio import MicSource, NoSource, list_inputs
    from .display import wav_bytes

    # 포트가 이미 잡혀 있으면 **아무것도 하기 전에** 끝낸다. 예전에는 엔진을 다 띄운 뒤
    # uvicorn 이 bind 에 실패했고, 그때 finally 가 "내 PID 니까" 하고 .run.lock 을 지웠다 —
    # 옛 서버는 그대로 도는데 lock 만 사라져서 그 뒤로는 아무도 그걸 정지시킬 수 없었다.
    lock = C.REPO / ".run.lock"
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind((C.HOST, args.port))
    except OSError as e:
        probe.close()
        who = ""
        try:
            pid = _lock_pid(lock) if lock.exists() else ""
            if pid:
                who = f" (a demo may already be running: pid {pid})"
        except OSError:
            pass
        raise SystemExit(f"port {args.port} is already in use{who}: {e}\n"
                         f"  restart cleanly:  bash run.sh          (stops a demo it can identify; otherwise stop that process first)\n"
                         f"  or use another :  bash run.sh --port {args.port + 1}")
    probe.listen(128)   # 이 소켓을 uvicorn 에 그대로 넘긴다 — 확인과 실제 bind 사이에
                        # 다른 실행이 끼어들어 포트를 채가는 틈이 남지 않는다.

    loop_holder = {}
    senders = {}                               # ws -> 그 탭의 sender task
    bg_tasks = set()                           # 끊는 task 들 — 참조를 쥐고 있어야 도중에 사라지지 않는다

    def sink(msg, to=None):
        """Pipeline.emit 이 번호를 붙여 부르는 곳(어느 스레드에서든) → 이벤트 루프의 방송 줄. 서버가 내는 메시지도 전부 ctrl.emit 을
        거친다 — 줄이 하나라 번호 순서 = 나가는 순서다. 아무도 기다리지 않는다(가득 차면 Hub 가 오래된 stream 부터 버린다)."""
        lp = loop_holder.get("loop")
        if lp is not None:                     # 루프가 아직 / 이미 없으면 들을 탭도 없다
            try:
                lp.call_soon_threadsafe(hub.push, msg, to)
            except RuntimeError:               # 루프가 닫히는 중
                pass

    def _drop_client(ws, why):
        """밀린 탭을 방송 대상에서 빼고 따로 닫는다(1013 = 나중에 다시). 페이지는 1.5초 뒤 다시 붙고
        hello 가 last_result · setup · session · phase 를 되돌린다."""
        if hub.tabs.pop(ws, None) is None:
            return                             # 이미 빠졌다
        print(f"[ws] dropping a slow connection ({why})")
        t = senders.pop(ws, None)
        if t is not None and t is not asyncio.current_task():
            t.cancel()

        async def _close():
            try:                               # 안 읽는 탭이면 close 도 못 나간다 — 1초만 기다린다
                await asyncio.wait_for(ws.close(code=1013), 1.0)
            except Exception:
                pass
        ct = asyncio.create_task(_close())
        bg_tasks.add(ct)
        ct.add_done_callback(bg_tasks.discard)

    # 탭마다 보낼 줄과 그걸 비우는 sender task 를 둔다. 방송은 줄에 넣기만 하고 소켓을 기다리지 않는다 — 예전에는 방송 task
    # 하나가 탭마다 차례로 send 를 기다려서, 안 읽는 탭 하나(멈춘 백그라운드 탭 · 열어 둔 confirm 창)가 다른 탭의 스트림 · 결과까지
    # 몇 분씩 막았다.
    hub = Hub(C.UI_QUEUE_MAX, _drop_client)

    async def sender(ws, ob):
        """그 탭의 outbox 를 순서대로 보낸다. 한 메시지를 WS_SEND_TIMEOUT_S 넘게 못 보내면 그 탭을 끊는다.

        시간 제한은 wait_for 대신 timer 로 건다 — wait_for 는 메시지마다 task 를 하나 만들어(Python 3.10) 한 통에
        루프가 몇 바퀴씩 돌았고, 그동안 방송이 outbox 를 채웠다. 소켓이 받을 수 있으면 send 는 기다리지
        않으므로 이제 깨어날 때마다 outbox 를 한 번에 비운다. 못 받으면(안 읽는 탭) send 가 멈추고 timer 가 끊는다."""
        loop = asyncio.get_running_loop()
        try:
            while True:
                txt = await ob.get()
                h = loop.call_later(C.WS_SEND_TIMEOUT_S, _drop_client, ws, "send timeout")
                try:
                    await ws.send_text(txt)    # _drop_client 가 이 task 를 취소하면 여기서 CancelledError
                finally:
                    h.cancel()
        except asyncio.CancelledError:
            raise
        except Exception:                      # 탭이 이미 끊겼다 — 방송 대상에서만 뺀다(정리는 ws_ep 가)
            if getattr(hub.tabs.get(ws), "lane", None) is ob:
                hub.tabs.pop(ws, None)
            senders.pop(ws, None)

    ring, eng, session, ctrl, _src, slicer = make_pipeline(args, sink)      # 지금 입력의 주인은 ctrl.src 하나다(번호도 거기서 오른다)
    dev_lock = asyncio.Lock()                  # 전환 직렬화 (PortAudio 호출은 스레드로)
    embedding = bool(getattr(eng, "embedding", False))
    eng_info = {"name": getattr(eng, "name", None), "version": getattr(eng, "version", None)}
    if callable(getattr(eng, "info", None)):
        eng_info.update(eng.info() or {})
    eng_info["embedding"] = embedding
    if not embedding:                          # 처음 설치한 사람이 놓치지 않게 한 줄로(화면에도 hello.embedding 으로 간다)
        print(f"[serve] sound embedding (ECHO) is OFF: {getattr(eng, 'embedding_note', None) or 'unknown reason'} - "
              "verdicts use the band score only; run 'bash setup.sh' to add it")

    def inputs_payload():
        """마이크 목록. --source file 서버(개발 · 리허설)에는 마이크를 내밀지 않는다(click 과 같음)."""
        return list_inputs() if args.source == "mic" else []

    def hello_payload():
        inputs = inputs_payload()              # 장치 목록 묻기는 느릴 수 있다 — 상태를 찍기 전에
        st = ctrl.hello_state()                # 한 순간의 상태와 그 번호(ev)
        return {"type": "hello", "build": BUILD_ID, "sr": C.SR, "ev": st["ev"],
                "device": st["device"], "source": st["source"], "source_rev": st["source_rev"],
                "source_kind": st["device"].get("kind"), "inputs": inputs,
                "sources": {"examples": session.examples_payload(),
                            "library": session.library_payload()},
                "presets": session.preset_names(),
                "embedding": embedding, "engine": eng_info,
                "ana": {"win_s": float(C.ANA_WIN_S), "hop_s": float(C.ANA_HOP_S)},
                "takes": {"ref_s": C.REF_TAKE_S, "normal_s": C.NORMAL_TAKE_S, "inspect_s": C.INSPECT_TAKE_S,
                          "sample_s": C.SAMPLE_TAKE_S, "noise_s": C.NOISE_S, "min_s": C.TAKE_MIN_S, "max_s": C.TAKE_MAX_S},
                "disp": {"span_s": C.DISP_SPAN_S, "hop_s": C.DISP_HOP_S, "f_lo": C.DISP_FMIN,
                         "f_hi": C.DISP_FMAX, "rows": C.DISP_ROWS, "db_lo": C.DISP_DB_LO,
                         "db_hi": C.DISP_DB_HI, "nfft": C.DISP_NFFT, "g": C.DISP_HOP},
                "dial": {"pos": st["dial"], "margins": margins(),
                         "names": {str(k): v for k, v in C.DIAL_NAMES.items()}, "example": True},
                # A/B · 쌍 듣기 파일(/rec/<id>/ab.wav)의 짜임: A part_s 초 → B part_s 초를 repeat 번(Engine.ab_audio).
                # 페이지가 재생 위치로 '지금 어느 쪽이 나는지'를 표시한다 — 숫자를 페이지에 따로 적어 두지 않게 여기서 준다.
                "ab": {"part_s": float(C.AB_PART_S), "repeat": int(C.AB_REPEAT)},
                "map_axis_deg": {k: float(v) for k, v in C.MAP_AXIS_DEG.items()},
                # 페이지가 문장 · 자리표시에 쓰는 엔진 숫자 둘(차이 그림의 기준 dB · 감도 시연의 대역과 단계) — 여기 없으면 페이지의 기본값이 쓰인다
                "diff_margin_db": float(C.DIFF_MARGIN_DB),
                "inject": {"band": [float(f) for f in C.INJECT_BAND], "db": [float(d) for d in C.INJECT_DB]},
                "paused": st["paused"], "rev": st["rev"], "phase": st["phase"],
                "purpose": st["purpose"], "take": st["take"], "lead_s": C.NOW_LEAD_S,
                "setup": st["setup"],
                "session": st["session"],
                "last_result": st["last_result"], "last_variants": st["last_variants"]}

    def _start_first_source():
        """첫 입력을 켠다. 마이크 스트림이 열렸는데 start() 에서 실패하면(그새 USB 장치가 빠짐 · 다른 앱이 잡음 등)
        그 스트림을 닫고 '입력 없음' 대기로 내려간다 — 예전에는 ASGI startup 이 깨져 예시를 고를 페이지조차 뜨지
        않았다. 열기 단계 실패는 make_pipeline 이 이미 같은 길(NoSource)로 보낸다."""
        cur = ctrl.src
        try:
            cur.start()
            return
        except Exception as e:
            try:
                cur.stop()                     # 열린 스트림을 물고 있지 않는다
            except Exception:
                pass
            what = "mic" if args.source == "mic" else "input"
            print(f"[audio] {what} not started: {e} - open the page and pick an input from the menu")
            ns = NoSource(str(e))
            ctrl.slicer.src_eof = ns.eof       # slicer 는 만들 때의 src.eof 를 본다(_swap 의 _rebind 와 같은 이유)
            ctrl.src = ns

    async def broadcaster():
        burst = 0                              # 기다리지 않고 연달아 꺼낸 메시지 수
        while True:
            try:
                if not hub.lane.qsize():
                    burst = 0                  # 줄이 비었다 — get 이 기다리는 동안 sender 들이 돈다
                elif burst >= C.WS_YIELD_EVERY:
                    # 밀린 메시지를 연달아 꺼내는 동안에도 탭마다 sender 가 보낼 기회를 얻게 한다 — 예전에는 방송이
                    # 한 번도 양보하지 않아 sender 가 하나도 못 보낸 채 outbox 가 찼다
                    burst = 0
                    await asyncio.sleep(0)
                to, msg = await hub.lane.get()
                burst += 1
                hub.fan_out(to, msg)
            except asyncio.CancelledError:
                raise
            except Exception as e:             # 이 task 는 절대 죽으면 안 된다
                print(f"[ws] broadcaster error: {e}")

    async def streamer():
        """10Hz 화면 스트림. 파형과 스펙트로그램을 **같은 시간 격자**로 만든다.

        예전에는 tick 마다 "그 사이 들어온 만큼"을 20 포인트로 눌러 담고(포인트당 5ms,
        지터에 따라 가변), 스펙트로그램은 격 tick 에서 그 tick 구간만 STFT 했다(컬럼당
        25ms, 구간 누락). 웹은 둘 다 1단위=1px 로 그리므로 같은 폭에서 파형이 5배 빠르게
        흘렀다(실측 196.9 pt/s vs 39.4 col/s). 이제 둘 다 절대 sample 격자(DISP_HOP=10ms)
        에서 같은 프레임을 떠 1:1 로 정렬한다 — 각 100/s.

        정지 중에도 status 는 10Hz — 상태가 늦게 도는 일이 없게.
        스펙트로그램은 click 과 달리 줄마다 바닥을 빼지 않는다 — 모터는 정상 성분(배음)이 곧 그림이다.
        분석은 엔진 스레드에서 따로 돌므로, 분석하는 동안에도 이 스트림은 그대로 흐른다.
        """
        from .display import env_frames, pack_spec, spec_rows
        seq = 0
        tick = 0
        nxt = None                             # 다음 프레임의 시작 sample (절대 인덱스)
        G, NF = C.DISP_HOP, C.DISP_NFFT
        MAXF = C.SR // G                       # 한 tick 에 만들 프레임 상한 = 1초분
        while True:
            try:
                await asyncio.sleep(1 / C.STREAM_HZ)
                tick += 1
                seq += 1
                w = ring.write_idx
                if ctrl.paused:
                    nxt = None                 # 다음 듣기는 그 녹음의 첫 sample 부터
                    ctrl.emit({"type": "stream", "seq": seq, "env": None,
                               "spec": None, "status": ctrl.status()})
                    continue
                if nxt is None:                # 막 듣기 시작했다 — 녹음의 첫 sample 부터 그린다(a0 = take.t0_abs)
                    nxt = ctrl.stream_from(max(0, w - NF))
                nf = (w - nxt - NF) // G + 1   # NFFT 를 채울 수 있는 프레임 수
                if nf <= 0:                    # 새 소리 없음(정리 중 · 입력 죽음) — 상태만 보낸다
                    if ctrl.phase == "finishing" or tick % C.STREAM_HZ == 0:
                        ctrl.emit({"type": "stream", "seq": seq, "env": None,
                                   "spec": None, "status": ctrl.status()})
                    continue
                if nf > MAXF:                  # 밀렸다 — 따라잡고 그만큼 화면은 건너뛴다
                    nxt += (nf - MAXF) * G
                    nf = MAXF
                try:
                    seg = ring.read_at(nxt, (nf - 1) * G + NF)
                except RingOverrun:
                    seg = None
                if seg is None:                # ring 이 이미 지나갔다 — live edge 로 재동기
                    nxt = None
                    continue
                nxt += nf * G
                env = env_frames(seg, nf)      # 프레임 i 의 시작 sample 이 spec 열 i 와 동일하다
                spec = pack_spec(spec_rows(seg))
                ctrl.emit({"type": "stream", "seq": seq, "env": env, "spec": spec,
                           # 이 메시지 첫 프레임의 **절대 sample** — 화면이 녹음의 시작(take.t0_abs)을
                           # 프레임 좌표로 정확히 환산하는 데 쓴다(상수 추정 금지).
                           "a0": int(nxt - nf * G), "g": G,
                           "status": ctrl.status()})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[ws] streamer error: {e}")

    @asynccontextmanager
    async def lifespan(_app):
        loop_holder["loop"] = asyncio.get_running_loop()
        _start_first_source(); slicer.start(); ctrl.start()
        tasks = [asyncio.create_task(broadcaster()), asyncio.create_task(streamer())]
        if not args.no_browser:
            webbrowser.open(f"http://{C.HOST}:{args.port}/")
        try:
            yield
        finally:
            for t in tasks + list(senders.values()):
                t.cancel()
            ctrl.stop()
            try:
                ctrl.src.stop()
            except Exception:
                pass
            left = await asyncio.to_thread(ctrl.wait_saves, C.SAVE_WAIT_S)      # 결과 직후에 꺼도 그 녹음의 WAV 는 다 쓴다
            if left:
                print(f"[save] WARN {left} recording(s) not saved in time")

    app = FastAPI(lifespan=lifespan)

    # ── HTTP ────────────────────────────────────────────────────
    script_src = re.compile(r'(<script src=")(js/[A-Za-z0-9_.-]+\.js)(")')

    def _stamped_index(p):
        """index.html 의 script 주소마다 그 파일의 크기 · mtime 을 붙인다(`js/core.js?v=...`).

        캐시 규칙이 안 적힌 script 를 브라우저는 몇 시간씩 다시 묻지 않고 쓴다 — git pull 뒤에 새로고침하면
        새 index.html 에 옛 script 가 붙어 화면이 깨진다. 파일이 바뀌면 주소가 바뀌므로 옛 사본이 쓰일 수 없다."""
        def stamp(m):
            try:
                st = (C.WEB_DIR / m.group(2)).stat()
            except OSError:
                return m.group(0)
            return f"{m.group(1)}{m.group(2)}?v={st.st_size:x}-{st.st_mtime_ns // 1_000_000:x}{m.group(3)}"
        return script_src.sub(stamp, p.read_text(encoding="utf-8"))

    @app.get("/")
    def index():
        try:
            html = _stamped_index(C.WEB_DIR / "index.html")
        except (OSError, ValueError):
            return PlainTextResponse("web/index.html is missing", status_code=503)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    def _wav(data: bytes):
        return Response(data, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    def _nf(what="not_found"):
        return JSONResponse({"error": what}, status_code=404)

    @app.get("/rec/{rid}.wav")
    async def rec_wav(rid: str, request: Request):
        """녹음 그대로. byte range 를 받는다 — 화면이 10초 단위를 누르면 그 자리부터 재생한다(seek)."""
        rec = session.get(rid)
        if rec is None:
            return _nf()
        data = await asyncio.to_thread(wav_bytes, rec.audio)
        return _ranged(data, request.headers.get("range"), "audio/wav", cache="no-store")

    @app.get("/rec/{rid}/ab.wav")
    async def rec_ab(rid: str, ref: str, lo: float = None, hi: float = None, ta: float = None, tb: float = None):
        """A · B 번갈아 듣기. lo · hi = 그 대역만, ta · tb = 각 녹음에서 들려줄 자리의 시작(초, 없으면 가운데)."""
        a, b = session.get(rid), session.get(ref)
        if a is None or b is None:
            return _nf()
        band = (float(lo), float(hi)) if (lo is not None and hi is not None and 0 < lo < hi) else None
        try:
            y = await asyncio.wrap_future(ctrl.eng_call(eng.ab_audio, a.audio, b.audio, band, ta, tb))
        except Exception as e:
            return JSONResponse({"error": "engine_failed", "msg": str(e)}, status_code=500)
        return _wav(await asyncio.to_thread(wav_bytes, np.asarray(y, np.float32)))

    @app.get("/rec/{rid}/inject.wav")
    async def rec_inject(rid: str, db: float = 6.0):
        """감도 시연에서 채점한 바로 그 소리(녹음 전체에 3–7 kHz 를 올린 것)."""
        rec = session.get(rid)
        if rec is None:
            return _nf()
        try:
            y = await asyncio.wrap_future(ctrl.eng_call(eng.inject, rec.audio, float(db)))
        except Exception as e:
            return JSONResponse({"error": "engine_failed", "msg": str(e)}, status_code=500)
        return _wav(await asyncio.to_thread(wav_bytes, np.asarray(y, np.float32)))

    @app.get("/rec/{rid}")
    async def rec_info(rid: str):
        """스펙트로그램 탭('닮은 정상 N6' · '닮은 견본 F2')용 표시 묶음 + 지금 기준의 5축 · 판정. 재는 사이에 새 기준이 적용되면 한 번 더 재고,
        그 사이에 또 바뀌면 409 다 — 내보낼 것을 만드는 순간에 기준의 번호를 다시 본다(비운 기준의 '안'이 나가지 않게).
        답(판정 · 엔진 실패 · 409)은 그 녹음이 장부에 있는 동안만 한다: 재기 전과 답하기 직전에 장부의 lock 안에서 본다 — 셋업 묶음 ·
        지우기가 녹음을 장부에서 빼는 것도 그 lock 안이다. 빠졌으면 404(다음 질문과 같은 답): 없는 녹음에 새 기준의 판정도, 엔진 실패도 내지
        않는다."""
        rec = session.get(rid)
        if rec is None:
            return _nf()
        noise = rec.role == "noise"
        try:
            for _ in range(2):
                with session.lock:
                    if session.get(rid) is not rec:
                        return _nf()
                if noise:
                    if rec.disp is None:
                        rec.disp = await asyncio.wrap_future(ctrl.eng_call(eng.display, rec.audio))
                elif rec.disp is None or not rec.judged(ctrl.dial, session.applied_rev):
                    res, rev = await asyncio.wrap_future(ctrl.analyse_rec(rec))
                    rec.set_analysis(res, rev)
                with session.lock:             # 적용본의 번호와 장부는 이 lock 안에서만 바뀐다
                    if session.get(rid) is not rec:
                        return _nf()
                    an = rec.judged(ctrl.dial, session.applied_rev)
                    if an or noise:
                        body = {"id": rec.id, "label": rec.label, "role": rec.role, "motor": rec.motor,
                                "dur_s": rec.dur_s, "n_win": rec.n_win, "n_block": rec.n_block, "check": rec.check,
                                "disp": rec.disp, "axes": an.get("axes"), "verdict": an.get("verdict"),
                                "state": an.get("state"), "scene": an.get("scene"), "applied_rev": an.get("applied_rev"),
                                "pass": an.get("passed"), "noise": rec.noise_info if noise else None}
                        return Response(dumps(body), media_type="application/json")
        except Exception as e:
            with session.lock:
                if session.get(rid) is not rec:
                    return _nf()
            print(f"[http] WARN analysis for {rid} failed: {type(e).__name__}: {e}")
            return JSONResponse({"error": "engine_failed", "msg": str(e)}, status_code=500)
        with session.lock:
            if session.get(rid) is not rec:
                return _nf()
        return JSONResponse({"error": "reference_changed", "msg": "the reference changed while this recording was analysed - ask again"},
                            status_code=409)

    # /src WAV 는 byte range 로 준다 — 브라우저는 seek 할 수 있는 소리만 서버 위치(src_pos)에 다시 맞출 수
    # 있다(range 없이 200 이면 seekable 이 비어 늦게 시작한 소리가 끝까지 밀린다).
    # 브라우저가 같은 파일을 여러 조각으로 받으므로 만든 WAV 를 몇 개 들고 있는다.
    src_cache, src_lock = {}, threading.Lock()

    def _src_bytes(kind, sid):
        key = (kind, sid)
        with src_lock:
            b = src_cache.pop(key, None)
            if b is not None:
                src_cache[key] = b               # 최근 사용으로 맨 뒤에
                return b
        audio, _ = session.load_source(kind, sid)
        if audio is None:
            return None
        b = wav_bytes(audio)
        with src_lock:
            src_cache[key] = b
            while len(src_cache) > 6:
                src_cache.pop(next(iter(src_cache)))
        return b

    def _ranged(data, rng, media_type, cache="no-cache"):
        """RFC 9110 single byte range(문법은 parse_byte_range). 여러 구간 요청 · 이상한 값은 무시하고 전체(200)를 준다."""
        n = len(data)
        base = {"Accept-Ranges": "bytes", "Cache-Control": cache}
        code, start, end = parse_byte_range(rng, n)
        if code == 206:
            return Response(data[start:end + 1], status_code=206, media_type=media_type,
                            headers=dict(base, **{"Content-Range": f"bytes {start}-{end}/{n}"}))
        if code == 416:
            return Response(b"", status_code=416, headers=dict(base, **{"Content-Range": f"bytes */{n}"}))
        return Response(data, media_type=media_type, headers=base)

    @app.get("/src/{kind}/{sid}.wav")
    async def src_wav(kind: str, sid: str, request: Request):
        """서버가 흘리고 있는 예시 · 외부 녹음과 같은 소리 — 페이지가 src_pos 에 맞춰 재생한다."""
        if kind not in ("example", "library", "file"):
            return _nf()
        data = await asyncio.to_thread(_src_bytes, kind, sid)
        if data is None:
            return _nf()
        return _ranged(data, request.headers.get("range"), "audio/wav")

    class WebFiles(StaticFiles):
        """웹 파일은 쓸 때마다 서버에 다시 묻게 한다 — 안 바뀌었으면 304 로 끝난다."""
        def file_response(self, *args, **kwargs):
            resp = super().file_response(*args, **kwargs)
            resp.headers.setdefault("Cache-Control", "no-cache")
            return resp

    app.mount("/js", WebFiles(directory=C.WEB_DIR / "js", check_dir=False), name="js")
    app.mount("/assets", WebFiles(directory=C.WEB_DIR / "assets", check_dir=False), name="assets")

    # ── 입력 전환 (마이크 · 예시 · 외부 녹음) ──────────────────
    def _swap(old, want, then_start=False):
        """생성 실패 → old 유지. old 정지 후 start 실패 → old 와 같은 종류로 복귀 시도. then_start = 이 입력으로 바로 이어 듣는다."""
        def _make(w):
            kind, ident = w
            if kind == "mic":
                if args.source != "mic":
                    raise RuntimeError("mic selection needs --source mic")
                return MicSource(ring, on_error=ctrl.fail, device=int(ident))
            # 파일은 닫힌 채로 만들어진다 — 고르자마자 흐르지 않는다(듣기를 시작해야)
            return make_file_source(ring, session, (kind, ident), ctrl.fail)

        def _rebind(src_new):
            # slicer 는 만들 때의 src.eof 에 묶여 있다 — 파일 소스를 stop 하면 그 eof 가 올라가
            # slicer 가 "진짜 끝"으로 알고 종료한다(전환 직후 slicer_alive=False).
            # 옛 소스를 멈추기 **전에** 새 소스의 eof 로 갈아끼운다.
            ctrl.slicer.src_eof = getattr(src_new, "eof", None) or threading.Event()

        def _close(src):
            # 켜 둔 채 남기지 않는다 — 실패한 입력이 장치를 물고 있으면 다시 고를 때 busy 이고, 그사이 ring 에도 계속 쓴다
            try:
                src.stop()
            except Exception:
                pass
            if isinstance(src, threading.Thread) and src.is_alive():
                src.join(timeout=1.0)

        def _revive_slicer(src_new):
            # 이미 죽은 slicer 나, 교체 직전 찰나에 옛 eof 를 읽고 종료한 race — 새로 만들어 잇는다.
            # 새 slicer 는 live edge 에서 시작한다 — k=0 에서 시작해 overrun 에 기대지 않는다.
            time.sleep(0.05)
            if ctrl.slicer.is_alive():
                return
            sl2 = WindowSlicer(ring, ctrl.q, getattr(src_new, "eof", None) or threading.Event(),
                               on_error=ctrl.fail, start_sample=ring.write_idx)
            sl2.start()
            ctrl.slicer = sl2

        new = _make(want)                      # 아직 start 하지 않는다
        old_info = old.info()
        old_kind = old_info.get("kind")
        ctrl.req_source_switch(then_start)     # ★ 경계 — 진행 중인 녹음을 버리고 멈춘다. 이 뒤로 옛 입력이 쓰는 것은 ring 이 버린다
        _rebind(new)
        old.stop()
        if isinstance(old, threading.Thread) and old.is_alive():
            old.join(timeout=1.0)
        try:
            new.start()
            _revive_slicer(new)
            return new
        except Exception:
            try:
                new.stop()
            except Exception:
                pass
            # 되돌릴 대상을 **원래 소스의 종류대로** 고른다(마이크만 되돌리던 옛 버그 — 예시나
            # 외부 녹음에서 마이크 전환이 실패하면 멀쩡한 소스를 잃고 "입력 없음"으로 떨어졌다).
            back = None
            try:
                if old_kind == "mic":
                    back = _make(("mic", old_info.get("index")))
                elif old_kind == "file":
                    back = _make((old_info.get("src"), old_info.get("id")))
            except Exception:
                back = None                    # 되돌릴 소스 자체를 못 만들었다 → 아래로
            restored = False
            if back is not None:
                _rebind(back)
                ctrl.req_source_switch()       # 복귀도 경계가 필요하다
                try:
                    back.start()
                    _revive_slicer(back)
                    restored = True
                except Exception:
                    restored = False           # 복귀도 실패 → 미선택 상태로. 켜진 복귀 입력은 닫는다(slicer 만 못 살렸을 수 있다)
                    _close(back)
            # 되살린 입력 · 입력 없음은 여기서 놓지 않는다 — 실패 처리와 한 lock 안에서 놓는다(SwitchFailed → ctrl.switch_failed)
            if restored:
                raise SwitchFailed("new input failed; previous input restored", back)
            ctrl.req_source_switch()           # 입력 없음으로 가기 전에도 경계 — 닫는 사이에 쓴 것까지 ring 이 버린다
            ns = NoSource("previous input could not be restored")   # 복귀할 소스도 없다
            _rebind(ns)
            raise SwitchFailed("new input failed; no input active", ns)

    async def _switch(want, clear=False, start=False, seen=None, ws=None):
        """입력 전환. clear=True(다른 입력을 골랐다 · 시작 없이 처음으로)면 이전 모터의 판정을 내린다 — 대기 화면의 새 입력 이름 옆에 앞
        모터의 '정상 범위 안'이 남지 않게. 같은 파일을 바로 다시 듣는 것(replay + start)만 그대로 둔다 — 새 녹음이 결과 없이 끝나면 그 결과가
        다시 뜬다. start=True 면 새 입력으로 바로 듣기 시작하고(한 단계로: ctrl.set_source), 아니면 늘 정지 · 대기로 끝난다. 겹친 전환은 온
        순서대로 하나씩 — 마지막에 고른 것이 남는다. 흐르던 파일은 전환을 시작하는 순간 세우고 그 녹음을 버린다(ctrl.begin_switch) — 새 입력을
        여는 데 오래 걸리거나 끝내 못 열어도 옛 파일의 판정이 그 뒤에 나오지 않는다.
        → True = 새 입력으로 바뀌었다 · False = 바꾸다 실패했다(오류를 알리고 이전 입력 · 입력 없음으로 남았다. 아무것도 시작하지 않는다) ·
        None = 바꾸지 않았다(아래 seen).
        seen = 부른 탭이 무엇을 바꿀지 정한 때의 입력 번호(replay — 그때의 파일을 처음부터). 전환 lock 을 얻었을 때 번호가 다르면 그 사이 다른
        탭이 입력을 바꾼 것이다 — 아무것도 바꾸지 않고 그 탭(ws)에만 source_changed 와 지금 입력을 알린다 → None. 다른 탭이 막 고른 파일의
        녹음을 버리고 옛 파일을 다시 듣지 않게."""
        async with dev_lock:
            if seen is not None and seen != ctrl.source_rev:
                ctrl.tell_source(ws, ("source_changed", "the input was changed - nothing was replayed; check the input and start again"),
                                 inputs_payload())
                return None
            old = ctrl.src
            ctrl.begin_switch(start)           # 흐르던 파일은 여기서 선다. 결과(새 입력 · 되살린 입력 · 실패 처리)를 놓을 때까지 녹음을 시작하지 않는다
            try:
                new = await asyncio.to_thread(_swap, old, want, start)
                ctrl.set_source(new, inputs_payload(), clear, start)
                return True
            except Exception as e:
                # 놓을 입력(되살린 옛 입력 · 입력 없음, 없으면 옛 입력이 그대로다)과 실패 처리를 한 번에. 생성(열기) 단계의 실패는 옛 입력이
                # 그대로다 — 흐르던 파일은 이미 섰고, 마이크 녹음은 이어진다.
                ctrl.switch_failed(getattr(e, "post", None), inputs_payload(), f"input switch failed: {e}")
                return False
            finally:
                ctrl.switching = False         # 전환이 어떻게 끝났든 지금 입력으로 다시 시작할 수 있다

    # 데모 화면에서 예시 · 외부 녹음을 고르는 클릭은 명령 하나다: 'source' · 'replay' 에 start: true(전환과 시작이 한 단계).
    # start 없이 'source' 뒤에 'resume' 을 따로 붙여 보내는 쪽을 위한 안전장치: 그 전환이 실패했는데 뒤따라온 resume 을 그대로 받으면
    # **이전 입력**(마이크 · 다른 파일)이 대신 녹음된다. 그래서 전환에 실패한 탭의 바로 다음 명령이 resume 이고 곧바로
    # (SWITCH_FAIL_GUARD_S 안) 왔으면 버린다. 사람이 오류를 보고 다시 누른 것은 그보다 늦어 그대로 받는다.
    sw_failed = {}                             # ws -> 그 탭의 입력 전환이 실패한 시각(time.monotonic)

    def error(code, msg, to=None):
        ctrl.emit({"type": "error", "code": code, "msg": msg}, to)

    def refuse(ws, why):
        """시작하지 못한 까닭을 알리고 지금 상태를 다시 보낸다. 입력이 바뀐 탓이면 그 탭에만 — 오류와, 지금 입력(새 번호)을 이어서."""
        if why[0] == "source_changed":
            ctrl.tell_source(ws, why, inputs_payload())
        else:
            error(*why)
            ctrl.ack()

    async def switch_for(ws, want, clear, start=False, seen=None):
        # 바꾸다 실패한 전환만 안전장치를 건다. 번호가 달라 거절한 것(None)은 그 탭이 새 번호를 방금 받았다 — 그 번호를 실은 다음 시작은 받는다
        if await _switch(want, clear, start, seen, ws) is False and not start:
            sw_failed[ws] = time.monotonic()

    async def handle(ws, m):
        cmd = m.get("cmd")
        failed_at = sw_failed.pop(ws, None)    # 바로 다음 명령 하나에만 쓴다
        if cmd == "resume" and failed_at is not None and time.monotonic() - failed_at < C.SWITCH_FAIL_GUARD_S:
            print("[ws] ignored 'resume' sent together with an input switch that failed")
            ctrl.ack()
            return
        # 멈춤 · 취소의 take_id = 그 화면이 본 녹음(없으면 지금 녹음). 그것이 지금 녹음이 아니거나 이미 정지면 아무것도 바꾸지 않고 그 탭에만
        # 지금 상태로 답한다 — 늦게 온 취소가 다른 탭의 다음 녹음을 버리지 않는다. 중복 명령은 이렇게 어긋난 탭을 치유한다.
        if cmd == "pause":                     # 듣기를 끝낸다(10초 이상이면 남긴다)
            if not ctrl.pause_now(m.get("take_id")):
                ctrl.tell_state(ws)
        elif cmd == "resume":                  # 검사 녹음을 지금 시작(대기 · 결과에서). source_rev = 그 탭이 본 입력 번호 — 없으면 틀린 번호로 본다
            rev = m.get("source_rev")
            why = ctrl.start_take("inspect", source_rev=-1 if rev is None else rev)
            if why and why[0] == "busy":       # 이미 듣는 중 · 정리 중 — 조용히 현재 상태로만 답한다
                ctrl.tell_state(ws)
            elif why:
                refuse(ws, why)
        elif cmd == "cancel":
            if not ctrl.cancel_now("user", m.get("take_id")):
                ctrl.tell_state(ws)
        elif cmd == "dial":
            try:
                pos = int(m.get("pos"))
            except (TypeError, ValueError):
                pos = None
            if not ctrl.set_dial(pos):
                error("bad_dial", f"unknown dial position {m.get('pos')!r}")
        elif cmd == "device":
            try:
                idx = int(m.get("index", -1))
            except (TypeError, ValueError):
                idx = -1
            if args.source != "mic":
                error("mic_needs_source_mic", "mic selection needs --source mic")
            elif idx < 0:
                error("unknown_input", f"unknown input {m.get('index')!r}")
            else:
                await switch_for(ws, ("mic", idx), True)
                return
            sw_failed[ws] = time.monotonic()
        elif cmd in ("source", "replay"):      # start: true = 그 입력으로 바로 듣는다. 아니면 정지 · 대기로 두고 시작 명령을 기다린다
            start = m.get("start") is True
            kind, sid = (m.get("kind"), str(m.get("id"))) if cmd == "source" else (None, None)
            if cmd == "source" and kind in ("example", "library", "file") and session.find_source(kind, sid) is not None:
                await switch_for(ws, (kind, sid), True, start)
                return
            if cmd == "replay":
                # 다시 듣기는 그 탭이 본 입력(source_rev)만 처음부터 — 번호가 없거나 지금 번호와 다르면(다른 탭이 그새 입력을 바꿨다) 아무것도
                # 바꾸지 않고 그 탭에만 지금 입력과 상태를 알린다. 전환 lock 을 얻은 뒤에도 같은 번호로 한 번 더 본다(_switch).
                rev = m.get("source_rev")
                seen = -1 if rev is None else rev
                cur, now = ctrl.current_source()
                if seen != now:
                    ctrl.tell_source(ws, ("source_changed", "the input was changed - nothing was replayed; check the input and start again"),
                                     inputs_payload())
                    return
                if isinstance(cur, FileSource):  # 같은 파일을 다시 고른 것과 같다 — 처음(sample 0)으로
                    # 바로 듣지 않으면 대기로 끝난다 — 보이던 결과도 내린다(대기 화면에 결과가 남으면 hello · 거절된 탭에 보내는 상태와 화면이
                    # 어긋난다). 바로 들으면 결과는 남는다 — 그 녹음이 결과 없이 끝나면 다시 뜬다
                    await switch_for(ws, (cur.src_kind, cur.sid), not start, start, seen)
                    return
            if cmd == "source":
                error("unknown_source", f"unknown source {kind}/{sid}")
            else:
                error("replay_unsupported", "this input cannot be replayed")
            if not start:
                sw_failed[ws] = time.monotonic()
        elif cmd == "setup":
            if m.get("action") == "record":    # 셋업 녹음도 요청한 순간 시작한다(마이크만)
                # source_rev 는 resume 과 같다 — 없으면 틀린 번호로 본다: 다른 탭이 그새 바꾼 입력(다른 모터)의 소리가 이 화면이 고른 이름
                # (N1-2 등)으로 셋업에 들어가지 않게
                role, rev = m.get("role"), m.get("source_rev")
                why = (ctrl.start_take(role, m.get("same_as"), -1 if rev is None else rev) if role in ("noise", "normal", "fault")
                       else ("bad_role", f"unknown role {role!r}"))
                if why:
                    refuse(ws, why)
                    ctrl.req("setup", {"action": "state"})
            else:
                ctrl.req("setup", m)
        elif cmd == "preset":
            ctrl.req("preset", m.get("name"))
        elif cmd == "session":
            ctrl.req("session", m)
        else:
            error("unknown_cmd", f"unknown command {cmd!r}")

    @app.websocket("/ws")
    async def ws_ep(ws: WebSocket):
        await ws.accept()
        ob = None
        try:
            hello = hello_payload()            # 여기서 join 까지 await 가 없다 — 그 사이의 메시지를 놓치지 않는다
            ob = hub.join(ws, dumps(hello), hello["ev"])
            senders[ws] = asyncio.create_task(sender(ws, ob))
            while ws in hub.tabs:              # 밀려서 끊긴 탭이면 더 읽지 않는다(닫기는 _drop_client 가)
                raw = await ws.receive_text()
                try:
                    m = json.loads(raw)
                    if not isinstance(m, dict):
                        raise ValueError("command must be a JSON object")
                except Exception as e:
                    error("bad_json", str(e))
                    continue
                try:                           # 명령 하나가 잘못돼도 연결은 산다(click 은 끊겼다)
                    await handle(ws, m)
                except Exception as e:
                    error("bad_command", f"{m.get('cmd')}: {type(e).__name__}: {e}")
        except WebSocketDisconnect:
            pass
        except Exception as e:
            print(f"[ws] connection error: {e}")
        finally:
            hub.tabs.pop(ws, None)
            sw_failed.pop(ws, None)
            t = senders.pop(ws, None)
            if t is not None:
                t.cancel()

    print(f"[serve] http://{C.HOST}:{args.port}/  (source={args.source})")
    try:
        # 정지 신호(SIGTERM · 터미널 닫기)에도 아래 finally 가 돌아 lock 을 지우게 한다.
        # lock 을 쓰기 **전에** 건다 — 쓴 뒤 handler 를 걸기 전에 SIGTERM 이 오면 lock 이 남는다.
        _exit_cleanly_on_signals()
        # 돌고 있는 데모를 뒤에서 정확히 찾을 수 있게 PID 를 남긴다. pgrep -f 패턴으로
        # 찾는 방식은 위험하다 — 그 문자열을 명령줄에 가진 **자기 셸까지 잡는다**.
        # 1 pid · 2 port · 3 이 python 실행 파일(예전과 같음) · 4 ps 명령줄 · 5 ps 시작 시각.
        # stop_demo(common.sh) · doctor 는 4 · 5 를 신호 직전에 다시 읽어 견준다 — 낡은 lock 의 PID 가
        # 같은 venv python 으로 띄운 남의 프로세스로 재사용됐어도 죽이지 않는다.
        # 6 이 서버의 실제 폴더(pwd -P) — 도는 중인 폴더를 통째로 복사하면 lock 도 따라가서, 사본의 stop_demo 가
        # 원본의 데모를 끌 수 있다 — 그래서 폴더도 견준다.
        try:
            ident_cmd, ident_start = _ps_identity(os.getpid())
            lock.write_text(f"{os.getpid()}\n{args.port}\n{sys.executable}\n{ident_cmd}\n{ident_start}\n"
                            f"{C.REPO}\n", encoding="utf-8")
        except OSError:
            pass
        cfg = uvicorn.Config(app, host=C.HOST, port=args.port, log_level="warning")
        uvicorn.Server(cfg).run(sockets=[probe])
    finally:
        try:
            probe.close()
        except OSError:
            pass
        try:
            if lock.exists() and _lock_pid(lock) == str(os.getpid()):
                lock.unlink()
        except OSError:
            pass


def _lock_pid(lock) -> str:
    """.run.lock 첫 줄(pid). 못 읽으면 빈 문자열 — 깨진 lock 이 시작 · 종료 경로를 트레이스백으로 끝내지 않게."""
    try:
        return lock.read_text(encoding="utf-8", errors="replace").split("\n")[0].strip()
    except (OSError, ValueError):
        return ""


def _ps_identity(pid):
    """(명령줄, 시작 시각) — ps 가 보여 주는 그대로(LC_ALL=C TZ=UTC, 앞뒤 공백 제거). stop_demo(common.sh)
    · doctor 가 같은 두 값을 다시 읽어 견준다. ps 가 실패하면 빈 문자열 — 그 lock 은 '확인할 수 없음'으로
    읽혀 아무 신호도 가지 않는다(안전한 쪽)."""
    import subprocess
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    out = []
    for cmd in (["ps", "-ww", "-p", str(pid), "-o", "command="],
                ["ps", "-p", str(pid), "-o", "lstart="]):
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=3, env=env)
            v = r.stdout.decode("utf-8").strip() if r.returncode == 0 else ""
        except Exception:                      # ps 없음 · 시간 초과 · 해독 실패
            v = ""
        out.append("" if "\n" in v else v)    # 한 줄이 아니면 lock 의 줄 구조가 깨진다 — 비운다
    return out[0], out[1]


def _exit_cleanly_on_signals():
    """정지 신호에도 serve() 의 finally(.run.lock 지우기)가 돌게 한다. 메인 스레드에서 부른다.

    uvicorn(0.29 이후)은 SIGTERM 으로 깔끔히 내려간 뒤 원래 handler 를 되돌리고 같은 신호를 다시 올린다 —
    그게 기본 동작(즉사)이면 finally 전에 죽어 lock 이 남았다. SystemExit 을 올리는 handler 를 걸어 두면
    그 신호가 보통의 종료(exit 143)로 풀린다. SIGHUP(터미널 창 닫기)은 uvicorn 이 받지 않으므로, 기본
    동작일 때만(nohup 은 무시로 바꿔 둔다) 같은 SIGTERM 길로 돌린다. SIGHUP handler 에서 SystemExit 을
    바로 올리면 이벤트 루프 한가운데서 anyio 가 멈춘다(실측) — 그래서 SIGTERM 을 다시 올리기만 한다."""
    import signal

    def _bye(signum, frame):
        raise SystemExit(128 + signum)

    def _hup_as_term(signum, frame):
        signal.raise_signal(signal.SIGTERM)

    try:
        signal.signal(signal.SIGTERM, _bye)
        hup = getattr(signal, "SIGHUP", None)
        if hup is not None and signal.getsignal(hup) is signal.SIG_DFL:
            signal.signal(hup, _hup_as_term)
    except (ValueError, OSError):              # 메인 스레드가 아님 · 그 신호가 없는 플랫폼
        pass


def _leave(code):
    """프로세스를 끝낸다. 엔진 계산이 아직 도는 중이면(예시 묶음을 처음 열 때는 수십 초) EXIT_WAIT_S 까지만 기다린다 —
    파이썬은 끝날 때 executor 스레드를 끝까지 기다려서, Ctrl+C 를 누른 사람의 셸이 그만큼 멈추고 run.sh 의
    stop_demo 는 5초 뒤 강제로 죽였다. 계산 중이던 것은 버려도 된다(단위 cache 파일은 다 쓴 뒤에야 제 이름을 얻는다)."""
    t_end = time.monotonic() + C.EXIT_WAIT_S
    while any(t.name.startswith("engine") and t.is_alive() for t in threading.enumerate()):
        if time.monotonic() > t_end:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code)
        time.sleep(0.05)
    raise SystemExit(code)


def main(argv=None):
    args = build_args().parse_args(argv)
    try:
        code = warm_cache() if args.warm_cache else (selftest(args) if args.selftest else serve(args))
    except KeyboardInterrupt:
        # Ctrl+C: uvicorn 이 정리를 마친 뒤 SIGINT 를 다시 올린다 — 발표자 터미널에 트레이스백 25줄 대신 한 줄.
        # lock 은 serve() 의 finally 가 이미 지웠다. 130 = 128 + SIGINT(셸 관례).
        print(f"\n{'SELFTEST interrupted' if args.selftest else '[warm] interrupted' if args.warm_cache else '[serve] stopped'} (Ctrl+C)")
        code = 130
    except SystemExit as e:
        if not isinstance(e.code, int):         # 시작 단계의 안내 문장(포트가 잡혀 있음 · 파일이 없음 …)
            raise
        code = e.code                           # 정지 신호(143 = 128 + SIGTERM)
    _leave(code or 0)

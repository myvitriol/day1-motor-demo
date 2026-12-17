"""엔트리 로직. selftest(headless) 와 serve(uvicorn+WS) 두 모드.  (click app/main.py 이식)

fastapi/uvicorn import 는 serve 안에서만 한다 — selftest 는 numpy/scipy/soundfile 만으로 돈다.
pause/resume 은 WS 핸들러가 ctrl 의 bool 을 직접 뒤집는다(즉답). 중복 명령은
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
from .audio import FileSource, RingBuffer, RingOverrun, WindowSlicer, load_audio
from .pipeline import Pipeline, jsonable
from .session import Session, inside_repo

# 테스트 훅 — 테스트 스크립트가 import 한 뒤 엔진 클래스를 바꿔 끼운다(실행 플래그가 아니다).
# None 이면 app.engine.Engine 을 쓴다.
ENGINE_FACTORY = None

CLI_LABEL = "FILE"                             # --file 소스의 화면 이름(파일 이름은 보내지 않는다)


def build_args():
    ap = argparse.ArgumentParser("day1-motor-demo")
    ap.add_argument("--source", choices=["mic", "file"], default="mic",
                    help="audio source (default: mic)")
    ap.add_argument("--file", default=None,
                    help="audio file for --source file; an example id (e.g. normal_07) also works "
                         f"(default: the generated example {C.DEFAULT_EXAMPLE})")
    ap.add_argument("--library", default=None,
                    help="folder of real motor recordings (WAV/FLAC), kept outside the repo; "
                         "overrides the MOTOR_LIBRARY environment variable")
    ap.add_argument("--port", type=int, default=C.PORT)
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser")
    ap.add_argument("--selftest", action="store_true",
                    help="headless: engine checks on the selftest example set plus one recording "
                         "through the real paced file path; exit 0/1")
    ap.add_argument("--save-dir", default=None,
                    help="also write every recording as a WAV file into this folder "
                         "(must be outside the repo; default: off)")
    return ap


def make_engine():
    if ENGINE_FACTORY is not None:
        return ENGINE_FACTORY()
    try:
        from .engine import Engine
    except Exception as e:                     # 시작 단계 — 트레이스백 대신 한 줄
        raise SystemExit(f"engine not available (app/engine): {e}")
    return Engine()


def _accepts_kw(fn, name) -> bool:
    """fn 이 이름 붙은 인자 name 을 받는가. 엔진(test stub 포함)이 새 인자를 아직 안 받는 판이어도
    HTTP 경로가 TypeError 로 깨지지 않게, 받을 때만 넘긴다."""
    import inspect
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in ps.values())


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
        # system python 에는 numpy 가 없을 수 있고, make_examples 만으로는 selftest 세트가 안 생긴다(r86 F22).
        raise FileNotFoundError(
            f"audio file not found: {raw}\n"
            f"  examples missing? rebuild them:  bash setup.sh\n"
            f"  or give a WAV/FLAC file:         bash run.sh --source file --file /path/to/run.wav")
    import soundfile as sf
    sr = int(sf.info(str(fp)).samplerate)
    min_sr = int(2 * C.ENG_FMAX)
    if sr < min_sr:
        # 낮은 rate 녹음은 48 kHz 로 올려도 위쪽 분석 대역(ENG_FMAX 까지)이 비어 있다 — 엔진이 그 빈 대역을
        # 소리 차이로 재서 정상 모터가 '범위 밖'으로 나온다(r86 F15: 16 kHz 로 저장한 정상 s 1.0 → 4.5).
        # make_pipeline 이 한 줄로 끝낸다(외부 녹음 폴더는 session 이 같은 기준으로 목록에서 뺀다).
        raise RuntimeError(f"recorded at {sr} Hz - below {min_sr} Hz the top analysis bands "
                           f"(up to {C.ENG_FMAX / 1000:g} kHz) are empty; use a 44.1 or 48 kHz recording")
    audio = load_audio(fp, label=CLI_LABEL)
    session.set_cli_file(CLI_LABEL, audio)
    return ("file", "0")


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
        print(f"[save] cannot create the save folder ({e}) - recordings are not saved")
        return None
    return p.resolve()


def make_file_source(ring, session, spec, on_error, gate_open=False):
    """예시 · 외부 녹음 · CLI 파일 하나 = 모터 한 번 구동: one-shot + hold."""
    kind, sid = spec
    audio, info = session.load_source(kind, sid)
    if audio is None:
        raise RuntimeError(f"cannot read {kind} source {sid}")
    return FileSource(ring, audio, fast=False, loop=False, on_error=on_error, hold=True,
                      kind=kind, sid=str(sid), label=info.get("label") or str(sid),
                      url=session.source_url(kind, sid), gate_open=gate_open)


def make_pipeline(args, emit, examples_dir=None, scan_library=False):
    # scan_library: 외부 녹음의 '재생하면 모터 시작이 저절로 잡히는가'를 미리 살핀다 — 서버(serve)만 켠다
    session = Session(examples_dir=examples_dir, library_dir=getattr(args, "library", None),
                      scan_library=scan_library)
    spec = None
    if args.source == "file":
        try:
            spec = resolve_file_arg(args, session)
        except FileNotFoundError as e:         # 시작 단계 = 여기서 끝낸다(트레이스백 없이)
            raise SystemExit(str(e))
        except Exception as e:                 # 해독 실패 · 손상 파일 — 이것도 한 줄로
            raise SystemExit(f"cannot open the audio file: {e}")
    save_dir = resolve_save_dir(getattr(args, "save_dir", None))
    ring = RingBuffer(int(C.RING_S * C.SR))
    eng = make_engine()
    win_q = queue.Queue(maxsize=C.QUEUE_MAX)
    ctrl = Pipeline(ring, win_q, eng, session, emit, realtime=True, save_dir=save_dir)
    if args.source == "file":
        try:
            src = make_file_source(ring, session, spec, ctrl.fail, gate_open=False)
        except Exception as e:
            raise SystemExit(f"cannot open the audio file: {e}")
        # 파일에는 "지금"이 없다 — 재생 제스처(소리와 판정이 같이 시작)를 기다린다
        ctrl.paused, ctrl.phase = True, "standby"
    else:
        from .audio import MicSource, NoSource
        try:                                   # 기본 장치가 48kHz 로 안 열려도 서버는 뜬다
            src = MicSource(ring, on_error=ctrl.fail)
        except Exception as e:
            print(f"[audio] mic not started: {e}")
            print("[audio] -> open the page and pick an input from the menu")
            src = NoSource(str(e))
            ctrl.paused, ctrl.phase = True, "standby"
    slicer = WindowSlicer(ring, win_q, src.eof, on_error=ctrl.fail)
    ctrl.src, ctrl.slicer = src, slicer        # status() 가 파이프라인 건강을 보고
    return ring, eng, session, ctrl, src, slicer


# ── selftest ────────────────────────────────────────────────────
AXIS_KEYS = ("wobble", "tone", "loud", "sharp", "perc")
# 의도한 축(ENGINE_v1 §9): 그 축이 '점선 밖'에 **포함**되면 된다(그 축만일 필요는 없음)
SELFTEST_EXPECT_AXES = {"fault_tick": ("perc",), "fault_tone": ("tone",), "fault_hiss": ("sharp",),
                        "fault_loud": ("loud", "perc")}
SELFTEST_NEED = (["room_noise"] + [f"normal_{i:02d}" for i in range(1, 9)]
                 + ["fault_tick", "fault_tone", "fault_hiss", "fault_loud", "fault_faint"])


def result_schema_problems(r) -> list:
    """ARCH §5 Result 의 모양 검사 — 빠진 키 · 틀린 타입을 문장 목록으로."""
    bad = []
    if not isinstance(r, dict):
        return ["result is not an object"]
    for k in ("rec", "state", "verdict", "axes", "map", "diff", "box", "nearest", "level", "disp"):
        if k not in r:
            bad.append(f"missing {k}")
    rec = r.get("rec") or {}
    for k in ("id", "label", "role", "dur_s", "pre_s", "t0_s", "t0_mode", "align", "segs", "check"):
        if k not in rec:
            bad.append(f"rec.{k} missing")
    if r.get("state") not in ("s0", "diff", "s1n", "s1f", "s2"):
        bad.append(f"bad state {r.get('state')!r}")
    v = r.get("verdict") or {}
    if v.get("kind") not in ("in", "out", "hold", "locked", "none"):
        bad.append(f"bad verdict.kind {v.get('kind')!r}")
    for k in ("hold", "s", "D", "U", "p", "far_ref", "far_ratio", "ring_in"):
        if k not in v:
            bad.append(f"verdict.{k} missing")
    ax = r.get("axes")
    if not isinstance(ax, list) or [a.get("key") for a in ax if isinstance(a, dict)] != list(AXIS_KEYS):
        bad.append("axes must be 5 objects in the order wobble,tone,loud,sharp,perc")
    else:
        for a in ax:
            for k in ("value", "valid", "unit", "aux", "z", "center", "spread", "band", "edge",
                      "side", "out", "ref", "trace"):
                if k not in a:
                    bad.append(f"axes[{a.get('key')}].{k} missing")
    m = r.get("map") or {}
    if m.get("mode") not in ("polar", "mds", "empty"):
        bad.append(f"bad map.mode {m.get('mode')!r}")
    pr = m.get("pairs")
    if pr is not None and not (isinstance(pr, dict) and all(
            isinstance(pr.get(k), list) and len(pr[k]) == 2 and all(isinstance(i, str) for i in pr[k])
            for k in ("near", "far"))):
        bad.append("map.pairs must be null or {near: [id, id], far: [id, id]}")
    d = r.get("disp") or {}
    for k in ("env", "spec", "cols", "rows", "hop_s", "t0_col", "f_lo", "f_hi"):
        if k not in d:
            bad.append(f"disp.{k} missing")
    try:
        json.dumps(jsonable(r), allow_nan=False)
    except Exception as e:
        bad.append(f"not JSON-safe: {e}")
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
                       timeout=180, check=False)
    except Exception as e:
        print(f"SELFTEST cannot run the example generator: {e}")
    return (d / "examples.json").is_file()


def selftest(args):
    """selftest 세트(데모 세트와 다른 seed)로 엔진 확인 + 실제 경로 1건(파일 → ring → trigger →
    capture → analyse, 실시간 페이싱). 한 줄에 하나씩 쓰고, 끝에 SELFTEST PASS / FAIL.

    **실제 경로는 실시간으로 돈다(fast 아님).** fast 로 밀어 넣으면 파일 쓰기가 슬라이서를 앞질러
    ring 이 덮어써지고 machine 속도에 따라 창이 통째로 사라진다(click 이 새 설치에서 실측한 함정).
    13초짜리 1건이라 그만큼 걸리고, 그동안 엔진 확인을 다른 엔진 인스턴스로 같이 돌린다.
    """
    t_start = time.time()
    rows = []

    def report(name, ok, detail=""):
        rows.append((name, bool(ok)))
        print(f"SELFTEST {name:<22} {'PASS' if ok else 'FAIL'}  {detail}".rstrip(), flush=True)

    d = C.SELFTEST_DIR
    if not _ensure_selftest_set(d):
        print(f"SELFTEST FAIL: selftest example set missing ({d.name}) - "
              f"run: python tools/make_examples.py --selftest-set")
        return 1
    st = Session(examples_dir=d)
    have = {e["id"] for e in st.examples}
    missing = [i for i in SELFTEST_NEED if i not in have]
    if missing:
        print(f"SELFTEST FAIL: selftest set lacks {', '.join(missing)}")
        return 1

    # ── 실제 경로: 뒤에서 돌린다 ──────────────────────────────
    rp = {"events": [], "phases": [], "result": threading.Event(), "setup": threading.Event(),
          "err": None}

    def emit(msg):
        rp["events"].append(msg)
        if msg.get("type") == "result":
            rp["result"].set()
        elif msg.get("type") == "setup" and msg.get("busy") is None and msg.get("state") == "s1n":
            rp["setup"].set()

    def real_path():
        try:
            a2 = argparse.Namespace(source="file", file=C.SELFTEST_FILE, library=None, save_dir=None)
            ring, eng_rp, sess_rp, ctrl, src, slicer = make_pipeline(a2, emit, examples_dir=d)
            rp["ctrl"] = ctrl
            src.start(); slicer.start(); ctrl.start()
            ctrl.req("preset", "s1n")          # 기준 정상 6대(같은 selftest 세트)를 적용
            if not rp["setup"].wait(60):
                rp["err"] = "preset s1n was not applied"
                return
            ctrl.resume_now("inspect")         # 재생 = 파일이 실시간으로 흐르기 시작
            t_end = time.time() + C.SELFTEST_TIMEOUT_S
            while time.time() < t_end and not rp["result"].is_set():
                ph = ctrl._phase_now()
                if not rp["phases"] or rp["phases"][-1] != ph:
                    rp["phases"].append(ph)
                time.sleep(0.02)
            ph = ctrl._phase_now()
            if not rp["phases"] or rp["phases"][-1] != ph:
                rp["phases"].append(ph)
            ctrl.stop()
            src.stop()
            slicer.stop()
        except BaseException as e:             # SystemExit 포함 — 결과로만 남긴다
            rp["err"] = f"{type(e).__name__}: {e}"

    th = threading.Thread(target=real_path, daemon=True, name="selftest-real-path")
    th.start()

    # ── 엔진 확인: 이 스레드에서 다른 인스턴스로 ──────────────
    def load(sid):
        a, _ = st.load_source("example", sid)
        return a

    def mk(ids, role, labels):
        out = []
        for sid, lab in zip(ids, labels):
            a = load(sid)
            out.append((f"ST_{sid}", lab, a, {"role": role, "pre_s": C.REC_PRE_S,
                                              "dur_s": round(len(a) / C.SR, 3), "trigger": "import"}))
        return out

    def run_check(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        report(name, ok, detail)

    try:
        eng = make_engine()
    except BaseException as e:
        report("engine", False, str(e))
        eng = None
    if eng is not None:
        noise = load("room_noise")
        n_ids = [f"normal_{i:02d}" for i in range(1, 7)]
        normals = mk(n_ids, "normal", [f"N{i}" for i in range(1, 7)])
        f_ids = ["fault_tick", "fault_tone", "fault_loud", "fault_faint"]
        faults = mk(f_ids, "fault", [f"F{i}" for i in range(1, 5)])
        pre = C.REC_PRE_S
        schema_bad = []

        def ana(sid, label, role="test", audio=None, rid=None):
            a = load(sid) if audio is None else audio
            r = eng.analyse(rid or f"ST_T_{sid}", label, a, pre, role=role)
            p = result_schema_problems(r)
            if p:
                schema_bad.append(f"{label}: {p[0]}")
            return r

        def kind(r):
            return (r.get("verdict") or {}).get("kind")

        def c_s0():
            info = eng.apply(None, [], [])
            r = ana("normal_07", "M07")
            return info.get("state") == "s0" and kind(r) == "none", f"state={info.get('state')} verdict={kind(r)}"
        run_check("state s0", c_s0)

        def c_diff():
            info = eng.apply(noise, normals[:4], [])
            r = ana("normal_07", "M07")
            return (info.get("state") == "diff" and kind(r) == "none" and r.get("diff") is not None,
                    f"state={info.get('state')} verdict={kind(r)} diff={'yes' if r.get('diff') else 'no'}")
        run_check("state diff (4 normals)", c_diff)

        def c_five():
            info = eng.apply(noise, normals[:5], [])
            r = ana("normal_07", "M07")
            return info.get("state") == "s1n" and kind(r) == "in", f"state={info.get('state')} verdict={kind(r)}"
        run_check("boundary 4->5 normals", c_five)

        def c_loo():
            info = eng.apply(noise, normals, [])
            ss = [n.get("s") for n in info.get("normals") or []]
            ok = info.get("state") == "s1n" and len(ss) == 6 and all(
                s is not None and s <= C.DIAL_RINGS[0] for s in ss)
            return ok, "s_i=" + ",".join("-" if s is None else f"{s:.2f}" for s in ss)
        run_check("normals LOO inside", c_loo)

        def c_test_normals():
            r7, r8 = ana("normal_07", "M07"), ana("normal_08", "M08")
            v = [(kind(r), (r.get("verdict") or {}).get("s")) for r in (r7, r8)]
            return all(k == "in" for k, _ in v), " ".join(f"{k}({s if s is None else round(s, 2)})" for k, s in v)
        run_check("test normals inside", c_test_normals)

        def c_faults():
            got = []
            for sid in ("fault_tick", "fault_tone", "fault_hiss", "fault_loud"):
                r = ana(sid, sid)
                got.append((sid, kind(r), (r.get("verdict") or {}).get("s")))
            return all(k == "out" for _, k, _ in got), " ".join(
                f"{sid[6:]}={k}({s if s is None else round(s, 2)})" for sid, k, s in got)
        run_check("clear faults outside", c_faults)

        def c_faint():
            r = ana("fault_faint", "faint")
            return kind(r) == "in", f"verdict={kind(r)} s={(r.get('verdict') or {}).get('s')}"
        run_check("faint fault inside", c_faint)

        def c_axes():
            bad, seen = [], []
            for sid, fallback in SELFTEST_EXPECT_AXES.items():
                it = st.intent_of(sid) or {}
                want = (it["axis"],) if it.get("axis") else fallback   # examples.json 의 intent 가 우선
                r = ana(sid, sid)
                outs = [a.get("key") for a in r.get("axes") or [] if a.get("out")]
                seen.append(f"{sid[6:]}={'+'.join(outs) or '-'}")
                if not any(w in outs for w in want):
                    bad.append(f"{sid[6:]}:{'/'.join(want)} not flagged")
            return not bad, "; ".join(bad + seen)
        run_check("intended axes flagged", c_axes)

        def c_hold():
            sil = np.zeros(int((pre + C.REC_S) * C.SR), np.float32)
            r1 = ana("normal_07", "SIL", audio=sil, rid="ST_SIL")
            clip = np.clip(load("normal_07") * 40.0, -1.0, 1.0).astype(np.float32)
            r2 = ana("normal_07", "CLIP", audio=clip, rid="ST_CLIP")
            v1, v2 = r1.get("verdict") or {}, r2.get("verdict") or {}
            ok = v1.get("kind") == "hold" and v2.get("kind") == "hold" and v2.get("hold") == "clip"
            return ok, f"silent={v1.get('kind')}/{v1.get('hold')} clip={v2.get('kind')}/{v2.get('hold')}"
        run_check("silence/clip -> hold", c_hold)

        def c_self():
            info = eng.apply(noise, normals, [])
            s_i = {n.get("id"): n.get("s") for n in info.get("normals") or []}
            rid, lab, a, _m = normals[0]
            r = eng.analyse(rid, lab, a, pre, role="normal")
            s = (r.get("verdict") or {}).get("s")
            ok = s is not None and s > 1e-3 and s_i.get(rid) is not None and abs(s - s_i[rid]) <= 0.05 * max(1.0, s_i[rid])
            return ok, f"re-test s={s} LOO s_i={s_i.get(rid)}"
        run_check("self-exclusion re-test", c_self)

        def c_s1f():
            info = eng.apply(noise, [], faults[:3])
            r = ana("fault_hiss", "F9", role="test")
            return (info.get("state") == "s1f" and kind(r) == "locked",
                    f"state={info.get('state')} verdict={kind(r)} map={(r.get('map') or {}).get('mode')}")
        run_check("faults only -> locked", c_s1f)

        def c_s2():
            info = eng.apply(noise, normals, faults)
            r = ana("fault_tick", "M11")
            prop = info.get("proposal") or {}
            ok = (info.get("state") == "s2" and kind(r) == "out"
                  and prop.get("reason") in ("ok", "none", "no_faults", "few_normals", "no_split")
                  and prop.get("pos") in (-1, 0, 1, None))
            return ok, f"state={info.get('state')} verdict={kind(r)} proposal={prop.get('pos')}/{prop.get('reason')}"
        run_check("normals + faults (s2)", c_s2)

        def c_pairs():
            # 닮은 쌍 · 다른 쌍은 범위 판정(지도 = polar)에서도 나온다 — 적용된 녹음 + 이 녹음, 같은 모터끼리는 짝 없음
            info = eng.apply(noise, normals, faults)
            ids = {x[0] for x in normals + faults}
            pa = (info.get("map") or {}).get("pairs") or {}
            r = ana("normal_07", "M07")
            pr = (r.get("map") or {}).get("pairs") or {}
            own = "ST_T_normal_07"

            def two(p, allowed):
                return all(len(set(p.get(k) or [])) == 2 and set(p[k]) <= allowed for k in ("near", "far"))
            ok = ((info.get("map") or {}).get("mode") == "polar" and (r.get("map") or {}).get("mode") == "polar"
                  and two(pa, ids) and two(pr, ids | {own}))
            return ok, f"applied near={pa.get('near')} far={pa.get('far')}; with the take near={pr.get('near')} far={pr.get('far')}"
        run_check("pairs in range verdict", c_pairs)

        def c_variants():
            eng.apply(noise, normals, [])
            v = eng.variants("ST_T_normal_07", load("normal_07"), pre)
            dbs = [x.get("db") for x in (v.get("ladder") or [])]
            return len(dbs) == 3, f"ladder dB={dbs}"
        run_check("sensitivity variants", c_variants)

        def c_heads():
            # 외부 녹음에 쓰는 '재생하면 모터 시작이 저절로 잡히는가'(실제 trigger 를 파일에 돌려 본다)가, 생성기가
            # 적어 둔 조용한 머리 여부와 예시 전부에서 같아야 한다 — 화면은 이 값으로 '고르면 바로 시작'을 정한다
            from .session import quiet_head_of
            want = {e["id"]: e.get("quiet_head") for e in st.examples if e["kind"] in ("normal", "fault")}
            got = {sid: quiet_head_of(load(sid)) for sid in want}
            bad = [f"{sid}: {got[sid]} (manifest {want[sid]})" for sid in want if got[sid] is not want[sid]]
            no_head = sorted(sid for sid, v in got.items() if v is False)
            return (not bad and len(want) == 13 and bool(no_head),
                    "; ".join(bad) or f"{len(want)} files agree with the manifest, no quiet head: {', '.join(no_head)}")
        run_check("file start check", c_heads)

        def c_live():
            x = load("normal_07")[int(3 * C.SR):int(4 * C.SR)]
            eng.live(x)                         # warm-up
            ts = []
            for _ in range(5):
                t = time.perf_counter()
                out = eng.live(x)
                ts.append((time.perf_counter() - t) * 1000)
            ms = float(np.median(ts))
            ok = len(out.get("values") or []) == 5 and len(out.get("valid") or []) == 5 and ms < 30.0
            return ok, f"median {ms:.1f} ms"
        run_check("live axes < 30 ms", c_live)

        run_check("result schema", lambda: (not schema_bad, "; ".join(schema_bad[:3]) or "ok"))

    # ── 실제 경로 결과 ────────────────────────────────────────
    th.join(timeout=C.SELFTEST_TIMEOUT_S + 70)
    res = next((e for e in rp["events"] if e.get("type") == "result"), None)
    caps = [e for e in rp["events"] if e.get("type") == "capture"]
    if rp["err"] or res is None:
        report("real path", False, rp["err"] or f"no result (phases {rp['phases']}, "
                                                 f"captures {[c.get('event') for c in caps]})")
    else:
        rec = res.get("rec") or {}
        want = ["armed", "capturing", "analysing", "result"]
        seq = [p for p in rp["phases"] if p in want]
        trig = rec.get("trigger")
        t0s, pre_s = rec.get("t0_s"), rec.get("pre_s")
        # dur_s = pre-roll 뒤 길이(ARCH §5). pre-roll 은 입력 경계(파일 첫 sample) 앞으로 넘어가지 않는다 —
        # 소리 시작이 0.85초면 pre 도 0.85초
        dur_ok = (isinstance(pre_s, (int, float)) and 0.0 <= pre_s <= C.REC_PRE_S + 1e-3
                  and abs(float(rec.get("dur_s") or 0) - C.REC_S) < 0.05)
        # trigger 가 잡은 시작(파일 안 시각) ↔ 예시를 만들 때 넣은 소리 시작(onset_s), 그리고 엔진이 녹음 안에서 찾은 t0
        onset = st.onset_of(C.SELFTEST_FILE)
        boundary = getattr(rp.get("ctrl"), "boundary", 0)
        t0_file = ((rec.get("t0_abs") or 0) - boundary) / C.SR
        onset_ok = onset is None or abs(t0_file - onset) < 0.1
        align_ok = (isinstance(t0s, (int, float)) and isinstance(pre_s, (int, float))
                    and abs(t0s - pre_s) < 0.3)
        ok = (seq == want and dur_ok and trig == "auto" and onset_ok and align_ok
              and (res.get("verdict") or {}).get("kind") == "in"
              and not result_schema_problems(res))
        report("real path", ok,
               f"phases={'>'.join(seq)} dur={rec.get('dur_s')} trigger={trig} "
               f"start={t0_file:.3f}s (file onset {onset}) engine t0_s={t0s} pre_s={pre_s} "
               f"verdict={(res.get('verdict') or {}).get('kind')}")
    n_fail = sum(1 for _, ok in rows if not ok)
    print(f"SELFTEST {len(rows) - n_fail}/{len(rows)} checks passed in {time.time() - t_start:.1f} s")
    print("SELFTEST", "PASS" if n_fail == 0 else "FAIL")
    return 0 if n_fail == 0 else 1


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
    빈 outbox 에 stream 200개 + 결과가 한 번에 들어오면 하나도 보내기 전에 멀쩡한 탭이 1013 으로 끊겼다(r86 round 2).
    이벤트 루프 스레드에서만 쓴다(락 없음). 꺼내는 쪽은 하나(방송 task 또는 그 탭의 sender)다."""

    def __init__(self, maxsize):
        import asyncio
        self.maxsize = max(1, int(maxsize))
        self.items = collections.deque()       # (skippable, item) — 넣은 순서대로 나간다
        self._ev = asyncio.Event()

    def qsize(self) -> int:
        return len(self.items)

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


_RANGE_RE = re.compile(r"bytes=(?:([0-9]+)-([0-9]*)|-([0-9]+))")


def parse_byte_range(header, n):
    """Range 헤더 → (206, start, end)(양끝 포함) | (416, None, None) | (200, None, None)(무시하고 전체).

    단일 구간 세 꼴만 범위로 친다: bytes=<수>-<수> · bytes=<수>- · bytes=-<수>(끝에서 N byte). 그 밖은 전부 무시한다
    (RFC 9110 §14.2) — 하이픈 없는 'bytes=3', int() 가 받아 주는 '1_0' · '+3' · 공백, 여러 구간, 끝 < 시작.
    예전에는 int() 로 읽어서 'bytes=3' 이 206(3번째 byte 부터 끝까지), 'bytes=1_0-12' 가 10–12 로 처리됐다(r86 round 2)."""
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
    from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
    from fastapi.staticfiles import StaticFiles

    from .audio import MicSource, NoSource, list_inputs
    from .display import disp_bundle, wav_bytes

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
    state = {"ui": None, "warned_full": False, "warned_ctl": False, "dropped": 0}
    # 탭마다 outbox(보낼 메시지 줄)와 그걸 비우는 sender task 를 둔다. 방송은 outbox 에 넣기만 하고 소켓을
    # 기다리지 않는다 — 예전에는 방송 task 하나가 탭마다 차례로 send 를 기다려서, 안 읽는 탭 하나(멈춘
    # 백그라운드 탭 · 열어 둔 confirm 창)가 다른 탭의 스트림 · 결과까지 몇 분씩 막았다(r86 F1).
    # 방송 큐(state["ui"])와 outbox 는 SendLane 이다 — 차면 오래된 stream · axes 부터 버린다(r86 round 2).
    clients = {}                               # ws -> SendLane: 그 탭의 outbox(직렬화한 문자열)
    senders = {}                               # ws -> 그 탭의 sender task
    bg_tasks = set()                           # 끊는 task 들 — 참조를 쥐고 있어야 도중에 사라지지 않는다

    def _put_nowait(msg):
        ui = state["ui"]
        if ui is None:                         # 루프가 아직 / 이미 없다
            return
        ty = msg.get("type") if isinstance(msg, dict) else None
        res = ui.put(msg, ty in SKIPPABLE)
        if res != "ok":                        # 넘침 — 오래된 stream · axes 를 버리고 넣었거나(evicted) 못 넣었다
            state["dropped"] += 1
            if not state["warned_full"]:
                print("[ws] WARN broadcast queue full - dropping the oldest stream frames")
                state["warned_full"] = True
            if res == "full" and not state["warned_ctl"]:
                # 줄이 전부 꼭 갈 메시지다 — 루프가 오래 멈췄을 때뿐. 이것만은 잃는다(재접속 hello 가 상태를 되돌린다)
                print(f"[ws] WARN broadcast queue holds only non-stream messages - dropped a {ty} message")
                state["warned_ctl"] = True
            return
        # 절반까지 비면 되돌린다 — 다음 넘침도 다시 알린다(예전에는 첫 넘침 뒤로 영영 조용했다).
        # 바로 다음 put 에서 되돌리면 넘침이 이어지는 동안 경고 · 회복 줄이 tick 마다 번갈아 찍힌다.
        if state["warned_full"] and ui.qsize() <= ui.maxsize // 2:
            print(f"[ws] broadcast queue has room again ({state['dropped']} message(s) dropped)")
            state["warned_full"], state["warned_ctl"], state["dropped"] = False, False, 0

    def emit(msg):                             # 파이프라인 · 엔진 스레드 → asyncio
        lp = loop_holder.get("loop")
        if lp is not None:
            try:
                lp.call_soon_threadsafe(_put_nowait, msg)
            except RuntimeError:               # 루프가 닫히는 중
                pass

    async def put(msg):
        # WS 명령 처리 · 스트리머는 방송 큐를 기다리지 않는다 — 가득 찼을 때 기다리면 멀쩡한 탭의 명령
        # (다이얼 · 시작)까지 멈췄다(r86 F1). 넘치면 _put_nowait 가 오래된 stream 부터 버리고 한 번 알린다.
        _put_nowait(msg)

    def _drop_client(ws, why):
        """밀린 탭을 방송 대상에서 빼고 따로 닫는다(1013 = 나중에 다시). 페이지는 1.5초 뒤 다시 붙고
        hello 가 last_result · setup · session · phase 를 되돌린다."""
        if clients.pop(ws, None) is None:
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

    def _send_to(ws, txt):
        """그 탭 하나에만(그 탭의 outbox 로 — 순서가 방송과 섞이지 않게). 꼭 갈 메시지로 넣는다."""
        ob = clients.get(ws)
        if ob is None:
            return
        if ob.put(txt, False) == "full":       # outbox 가 전부 꼭 갈 메시지 — 끊고 다시 붙게 한다
            _drop_client(ws, "outbox full")

    async def sender(ws, ob):
        """그 탭의 outbox 를 순서대로 보낸다. 한 메시지를 WS_SEND_TIMEOUT_S 넘게 못 보내면 그 탭을 끊는다.

        시간 제한은 wait_for 대신 timer 로 건다 — wait_for 는 메시지마다 task 를 하나 만들어(Python 3.10) 한 통에
        루프가 몇 바퀴씩 돌았고, 그동안 방송이 outbox 를 채웠다(r86 round 2). 소켓이 받을 수 있으면 send 는 기다리지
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
            if clients.get(ws) is ob:
                clients.pop(ws, None)
            senders.pop(ws, None)

    ring, eng, session, ctrl, src, slicer = make_pipeline(args, emit, scan_library=True)
    nonlocal_src = {"src": src}                # 장치 전환 시 최신 소스 추적
    dev_lock = asyncio.Lock()                  # 전환 직렬화 (PortAudio 호출은 스레드로)
    rings = {str(k): v for k, v in C.DIAL_RINGS.items()}

    def inputs_payload():
        """마이크 목록. --source file 서버(개발 · 리허설)에는 마이크를 내밀지 않는다(click 과 같음)."""
        return list_inputs() if args.source == "mic" else []

    def hello_payload():
        cur = nonlocal_src["src"]
        st = ctrl.hello_state()
        dev = cur.info()
        return {"type": "hello", "build": BUILD_ID, "sr": C.SR, "device": dev,
                "source_kind": dev.get("kind"), "inputs": inputs_payload(),
                "sources": {"examples": session.examples_payload(),
                            "library": session.library_payload()},
                "presets": sorted(session.presets.keys()),
                "engine": {"name": getattr(eng, "name", None), "version": getattr(eng, "version", None)},
                "rec": {"dur_s": C.REC_S, "pre_s": C.REC_PRE_S, "noise_s": C.NOISE_S,
                        "min_s": C.REC_MIN_S, "max_s": C.REC_MAX_S},
                "disp": {"span_s": C.DISP_SPAN_S, "hop_s": C.DISP_HOP_S, "f_lo": C.DISP_FMIN,
                         "f_hi": C.DISP_FMAX, "rows": C.DISP_ROWS, "db_lo": C.DISP_DB_LO,
                         "db_hi": C.DISP_DB_HI, "nfft": C.DISP_NFFT, "g": C.DISP_HOP},
                "dial": {"pos": st["dial"], "rings": rings,
                         "names": {str(k): v for k, v in C.DIAL_NAMES.items()}, "example": True},
                # A/B · 쌍 듣기 파일(/rec/<id>/ab.wav)의 짜임: A part_s 초 → B part_s 초를 repeat 번(Engine.ab_audio).
                # 페이지가 재생 위치로 '지금 어느 쪽이 나는지'를 표시한다 — 숫자를 페이지에 따로 적어 두지 않게 여기서 준다.
                "ab": {"part_s": float(C.AB_PART_S), "repeat": int(C.AB_REPEAT)},
                "paused": st["paused"], "rev": st["rev"], "phase": st["phase"],
                "purpose": st["purpose"], "lead_s": C.NOW_LEAD_S,
                "setup": session.setup_snapshot(busy=ctrl._busy),
                "session": session.session_snapshot(),
                "last_result": st["last_result"], "last_variants": st["last_variants"]}

    def _start_first_source():
        """첫 입력을 켠다. 마이크 스트림이 열렸는데 start() 에서 실패하면(그새 USB 장치가 빠짐 · 다른 앱이 잡음 등)
        그 스트림을 닫고 '입력 없음' 대기로 내려간다 — 예전에는 ASGI startup 이 깨져 예시를 고를 페이지조차 뜨지
        않았다(r86 round 2 K10). 열기 단계 실패는 make_pipeline 이 이미 같은 길(NoSource)로 보낸다."""
        cur = nonlocal_src["src"]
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
            nonlocal_src["src"] = ns
            ctrl.paused, ctrl.phase = True, "standby"   # 파이프라인 스레드는 아직 안 돌았다(make_pipeline 과 같게)

    async def broadcaster():
        burst = 0                              # 기다리지 않고 연달아 꺼낸 메시지 수
        while True:
            try:
                ui = state["ui"]
                if not ui.qsize():
                    burst = 0                  # 줄이 비었다 — get 이 기다리는 동안 sender 들이 돈다
                elif burst >= C.WS_YIELD_EVERY:
                    # 밀린 메시지를 연달아 꺼내는 동안에도 탭마다 sender 가 보낼 기회를 얻게 한다 — 예전에는 방송이
                    # 한 번도 양보하지 않아 sender 가 하나도 못 보낸 채 outbox 가 찼다(r86 round 2)
                    burst = 0
                    await asyncio.sleep(0)
                msg = await ui.get()
                burst += 1
                try:
                    txt = dumps(msg)
                except Exception as e:
                    print(f"[ws] dropped unserializable message type={msg.get('type')}: {e}")
                    continue
                skippable = msg.get("type") in SKIPPABLE
                for ws, ob in list(clients.items()):
                    # 탭을 기다리지 않는다 — 느린 탭 하나가 나머지를 막지 못한다. outbox 가 차면 그 탭의 오래된
                    # stream · axes 부터 버린다. 결과 · 셋업 같은 것조차 못 넣는 탭(전부 꼭 갈 메시지로 참)만 끊는다
                    # (다시 붙으면 hello).
                    if ob.put(txt, skippable) == "full":
                        _drop_client(ws, "outbox full")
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
                    nxt = None                 # 재개는 live edge 부터
                    await put({"type": "stream", "seq": seq, "env": None,
                               "spec": None, "status": ctrl.status()})
                    continue
                if nxt is None:
                    nxt = max(0, w - NF)
                nf = (w - nxt - NF) // G + 1   # NFFT 를 채울 수 있는 프레임 수
                if nf <= 0:                    # 입력 없음(미선택·죽음) — 상태만 보낸다
                    if tick % C.STREAM_HZ == 0:
                        await put({"type": "stream", "seq": seq, "env": None,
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
                await put({"type": "stream", "seq": seq, "env": env, "spec": spec,
                           # 이 메시지 첫 프레임의 **절대 sample** — 화면이 모터 시작 위치를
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
        state["ui"] = SendLane(C.UI_QUEUE_MAX)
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
                nonlocal_src["src"].stop()
            except Exception:
                pass

    app = FastAPI(lifespan=lifespan)

    # ── HTTP ────────────────────────────────────────────────────
    @app.get("/")
    def index():
        p = C.WEB_DIR / "index.html"
        if not p.is_file():
            return PlainTextResponse("web/index.html is missing", status_code=503)
        return FileResponse(p, headers={"Cache-Control": "no-cache"})

    def _wav(data: bytes):
        return Response(data, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    def _nf(what="not_found"):
        return JSONResponse({"error": what}, status_code=404)

    def _exclude_ids(rid):
        """같은 소리(같은 예시 · 외부 녹음 · 파일)로 만든 다른 녹음 id — 자기 복사본을 '닮은 정상'으로
        고르지 않게(r86 F6). session 이 아직 이 기능이 없는 판이면 빈 목록."""
        fn = getattr(session, "exclude_for", None)
        if not callable(fn):
            return []
        try:
            return [str(x) for x in (fn(rid) or [])]
        except Exception as e:
            print(f"[http] WARN exclude list for {rid} failed: {type(e).__name__}")
            return []

    @app.get("/rec/{rid}.wav")
    async def rec_wav(rid: str):
        rec = session.get(rid)
        if rec is None:
            return _nf()
        return _wav(await asyncio.to_thread(wav_bytes, rec.audio))

    @app.get("/rec/{rid}/ab.wav")
    async def rec_ab(rid: str, ref: str, lo: float = None, hi: float = None):
        a, b = session.get(rid), session.get(ref)
        if a is None or b is None:
            return _nf()
        band = (float(lo), float(hi)) if (lo is not None and hi is not None and 0 < lo < hi) else None
        # 모터 부분만 넘긴다(pre-roll 의 방 소음을 A/B 로 들려주지 않게)
        xa = a.audio[int(round(a.pre_s * C.SR)):]
        xb = b.audio[int(round(b.pre_s * C.SR)):]
        try:
            y = await asyncio.wrap_future(ctrl.eng_call(eng.ab_audio, xa, xb, band))
        except Exception as e:
            return JSONResponse({"error": "engine_failed", "msg": str(e)}, status_code=500)
        return _wav(await asyncio.to_thread(wav_bytes, np.asarray(y, np.float32)))

    @app.get("/rec/{rid}/inject.wav")
    async def rec_inject(rid: str, db: float = 6.0):
        rec = session.get(rid)
        if rec is None:
            return _nf()
        kw = {"band": tuple(C.INJECT_BAND), "from_seg": C.INJECT_FROM_SEG, "pre_s": rec.pre_s}
        if _accepts_kw(eng.inject, "rec_id"):
            # 화면에 그려 채점한 감도 시연과 같은 시작점(엔진이 정렬한 origin)에서 섞는다 — 없으면 엔진이
            # t0 를 다시 찾아 들리는 소리가 0–200 ms 어긋났다(r86 F18)
            kw["rec_id"] = rec.id
        try:
            y = await asyncio.wrap_future(ctrl.eng_call(eng.inject, rec.audio, float(db), **kw))
        except Exception as e:
            return JSONResponse({"error": "engine_failed", "msg": str(e)}, status_code=500)
        return _wav(await asyncio.to_thread(wav_bytes, np.asarray(y, np.float32)))

    @app.get("/rec/{rid}")
    async def rec_info(rid: str):
        """스펙트로그램 탭('닮은 정상 N6' · '닮은 견본 F2')용 표시 묶음 + 지금 기준의 5축."""
        rec = session.get(rid)
        if rec is None:
            return _nf()
        if rec.disp is None:
            rec.disp = await asyncio.to_thread(disp_bundle, rec.audio, rec.pre_s)
        an = rec.analysis
        rev_now = session.applied_rev
        if rec.role != "noise" and (an is None or an.get("applied_rev") != rev_now):
            kw = {"role": rec.role}
            if _accepts_kw(eng.analyse, "exclude_ids"):
                kw["exclude_ids"] = _exclude_ids(rec.id)
            try:
                res = jsonable(await asyncio.wrap_future(ctrl.eng_call(
                    eng.analyse, rec.id, rec.label, rec.audio, rec.pre_s, **kw)))
                an = {"applied_rev": rev_now, "axes": res.get("axes"),
                      "verdict": res.get("verdict"), "state": res.get("state")}
                rec.analysis = an
            except Exception as e:
                print(f"[http] WARN analysis for {rid} failed: {e}")
        an = an or {}
        return Response(dumps({"id": rec.id, "label": rec.label, "role": rec.role,
                               "dur_s": rec.dur_s, "total_s": rec.total_s, "pre_s": rec.pre_s,
                               "check": rec.check,
                               "stored": rec.stored, "disp": rec.disp, "axes": an.get("axes"),
                               "verdict": an.get("verdict"), "state": an.get("state"),
                               "applied_rev": an.get("applied_rev"),
                               "noise": rec.noise_info if rec.role == "noise" else None}),
                        media_type="application/json")

    # /src WAV 는 byte range 로 준다 — 브라우저는 seek 할 수 있는 소리만 서버 위치(src_pos)에 다시 맞출 수
    # 있다(range 없이 200 이면 seekable 이 비어 늦게 시작한 소리가 끝까지 밀린다, r86 재검증 실측).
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

    def _ranged(data, rng, media_type):
        """RFC 9110 single byte range(문법은 parse_byte_range). 여러 구간 요청 · 이상한 값은 무시하고 전체(200)를 준다."""
        n = len(data)
        base = {"Accept-Ranges": "bytes", "Cache-Control": "no-cache"}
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

    app.mount("/js", StaticFiles(directory=C.WEB_DIR / "js", check_dir=False), name="js")
    app.mount("/assets", StaticFiles(directory=C.WEB_DIR / "assets", check_dir=False), name="assets")

    # ── 입력 전환 (마이크 · 예시 · 외부 녹음) ──────────────────
    def _swap(old, want):
        """생성 실패 → old 유지. old 정지 후 start 실패 → old 와 같은 종류로 복귀 시도."""
        def _make(w):
            kind, ident = w
            if kind == "mic":
                if args.source != "mic":
                    raise RuntimeError("mic selection needs --source mic")
                return MicSource(ring, on_error=ctrl.fail, device=int(ident))
            # 파일은 닫힌 채로 만든다 — 고르자마자 흐르지 않는다(재생을 눌러야)
            return make_file_source(ring, session, (kind, ident), ctrl.fail, gate_open=False)

        def _rebind(src_new):
            # slicer 는 만들 때의 src.eof 에 묶여 있다 — 파일 소스를 stop 하면 그 eof 가 올라가
            # slicer 가 "진짜 끝"으로 알고 종료했다(click 실측: 전환 직후 slicer_alive=False).
            # 옛 소스를 멈추기 **전에** 새 소스의 eof 로 갈아끼운다.
            ctrl.slicer.src_eof = getattr(src_new, "eof", None) or threading.Event()

        def _revive_slicer(src_new):
            # 이미 죽은 slicer 나, 교체 직전 찰나에 옛 eof 를 읽고 종료한 race — 새로 만들어 잇는다.
            # 새 slicer 는 live edge 에서 시작한다(click 은 k=0 에서 시작해 overrun 에 기댔다 — D4).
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
        _rebind(new)
        old.stop()
        if isinstance(old, threading.Thread) and old.is_alive():
            old.join(timeout=1.0)              # 옛 파일의 마지막 블록이 경계 뒤에 떨어지지 않게
        ctrl.req_source_switch()               # ★ 새 stream 이 ring 에 쓰기 시작하기 전에 경계를 박는다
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
                    ctrl.src = back
                    nonlocal_src["src"] = back
                    restored = True
                except Exception:
                    restored = False           # 복귀도 실패 → 미선택 상태로
            if restored:
                raise RuntimeError("new input failed; previous input restored")
            ns = NoSource("previous input could not be restored")   # 복귀할 소스도 없다
            _rebind(ns)
            ctrl.src = ns
            nonlocal_src["src"] = ns
            raise RuntimeError("new input failed; no input active")

    async def _switch(want, clear=False) -> bool:
        """입력 전환. clear=True(다른 입력을 골랐다)면 이전 모터의 판정을 내린다 — 대기 화면의 새 입력
        이름 옆에 앞 모터의 '정상 범위 안'이 남아 있었다(r86 F14). 같은 파일 다시 재생(replay)은 그대로 둔다.
        새 입력으로 바뀌었으면 True, 못 바꿨으면(오류를 알리고 이전 입력 · 입력 없음으로 남았다) False."""
        async with dev_lock:
            old = nonlocal_src["src"]
            try:
                new = await asyncio.to_thread(_swap, old, want)
                nonlocal_src["src"] = new
                ctrl.src = new
                # 입력을 고르자마자 시작하지 않는다 — **재생을 눌러야** 시작.
                # 소리(예시 파일)도 그때 함께 나가야 브라우저 자동재생 정책에
                # 걸리지 않는다(사용자 제스처 안에서만 재생이 허용된다).
                ctrl.pause_now()
                if clear:                      # 파이프라인이 last_result 를 비우고 result_clear 를 보낸다
                    ctrl.req("clear_result")   # (hello 도 같게) — 모르는 판이면 조용히 무시된다
                await put({"type": "paused", "rev": ctrl.rev})
                await put({"type": "device", "device": new.info(), "inputs": inputs_payload(),
                           "standby": True})
                return True
            except Exception as e:
                await put({"type": "error", "code": "input_switch_failed",
                           "msg": f"input switch failed: {e}"})
                cur = nonlocal_src["src"]
                # 소스를 다시 만들었으면(옛 파일로 복귀 · 입력 없음) 서버도 정지 · 대기로 맞춘다. 복귀한 파일은
                # 게이트가 닫힌 채로 만들어지는데, 정지가 아니면 재생을 눌러도 resume 이 할 일이 없어 열리지
                # 않았다 — 화면은 '녹음 중'인데 소리가 영영 안 흘렀다(r86 F12).
                rebuilt = cur is not old
                # 생성(열기) 단계 실패는 옛 소스가 그대로다. 그게 흐르던 파일이면 페이지는 메뉴를 누를 때 소리를 이미
                # 껐는데 서버는 그 파일을 계속 흘려 녹음 · 판정까지 했다(r86 round 2) — 이때도 정지 · 대기로 맞춘다.
                # 재생을 누르면 멈춘 자리에서 소리와 함께 이어진다. 마이크는 페이지가 소리를 내지 않으므로 그대로 둔다.
                halt = rebuilt or (isinstance(cur, FileSource) and not ctrl.paused)
                if halt:
                    ctrl.pause_now()
                    await put({"type": "paused", "rev": ctrl.rev})
                dev = {"type": "device", "device": cur.info(), "inputs": inputs_payload()}
                if halt:
                    dev["standby"] = True
                await put(dev)
                return False

    # 페이지는 데모 화면에서 예시 · 외부 녹음을 고르는 클릭 하나로 'source' 와 'resume'(자동 시작을 기다림) 또는
    # 'start'(파일 처음부터 담음)를 잇달아 보낸다 — 고르면 바로 시작. 그 전환이 실패했는데 뒤따라온 시작 명령을 그대로
    # 받으면 **이전 입력**(마이크 · 다른 파일)이 대신 녹음된다. 그래서 전환에 실패한 탭의 바로 다음 명령이 resume · start
    # 이고 곧바로(SWITCH_FAIL_GUARD_S 안) 왔으면 버린다. 사람이 오류를 보고 다시 누른 것은 그보다 늦어 그대로 받는다.
    sw_failed = {}                             # ws -> 그 탭의 입력 전환이 실패한 시각(time.monotonic)

    async def handle(ws, m):
        cmd = m.get("cmd")
        failed_at = sw_failed.pop(ws, None)    # 바로 다음 명령 하나에만 쓴다
        if (cmd in ("resume", "start") and failed_at is not None
                and time.monotonic() - failed_at < C.SWITCH_FAIL_GUARD_S):
            print(f"[ws] ignored '{cmd}' sent together with an input switch that failed")
            return
        if cmd == "pause":
            ctrl.pause_now()
            # 항상 즉시 ACK(방송) — 첫 pause 든 중복이든 현재 상태가 진실
            await put({"type": "paused", "rev": ctrl.rev})
            lr = ctrl.last_result
            if lr is not None and ctrl.phase == "result":
                _send_to(ws, dumps(lr))        # 결과를 놓친 탭을 치유한다(그 탭에만, 그 탭의 outbox 로)
        elif cmd == "resume":
            ctrl.resume_now("inspect")         # 결과에서 재개 = 다음 모터를 기다린다
            await put({"type": "resume", "rev": ctrl.rev})
        elif cmd == "start":                   # 수동 모터 시작 — 지금 sample 을 t0 로
            if ctrl.paused:
                ctrl.resume_now("inspect")
                await put({"type": "resume", "rev": ctrl.rev})
            ctrl.req("start", ring.write_idx)
        elif cmd == "cancel":
            ctrl.req("cancel")
        elif cmd == "dial":
            try:
                pos = int(m.get("pos"))
            except (TypeError, ValueError):
                pos = None
            if ctrl.set_dial(pos):
                await put({"type": "dial", "pos": ctrl.dial, "rings": rings})
            else:
                await put({"type": "error", "code": "bad_dial", "msg": f"unknown dial position {m.get('pos')!r}"})
        elif cmd == "device":
            idx = int(m.get("index", -1))
            if idx < 0:
                await put({"type": "error", "code": "unknown_input", "msg": f"unknown input {idx}"})
                return
            if args.source != "mic":
                await put({"type": "error", "code": "mic_needs_source_mic",
                           "msg": "mic selection needs --source mic"})
                return
            if not await _switch(("mic", idx), clear=True):
                sw_failed[ws] = time.monotonic()
        elif cmd == "source":
            kind, sid = m.get("kind"), str(m.get("id"))
            if kind not in ("example", "library", "file") or session.find_source(kind, sid) is None:
                await put({"type": "error", "code": "unknown_source", "msg": f"unknown source {kind}/{sid}"})
                sw_failed[ws] = time.monotonic()
                return
            if not await _switch((kind, sid), clear=True):
                sw_failed[ws] = time.monotonic()
        elif cmd == "replay":
            cur = nonlocal_src["src"]
            if isinstance(cur, FileSource):
                # 같은 파일을 다시 고른 것과 같다 — 경계를 새로 박고 처음(sample 0)에서 재생을 기다린다
                if not await _switch((cur.src_kind, cur.sid)):
                    sw_failed[ws] = time.monotonic()
            else:
                await put({"type": "error", "code": "replay_unsupported",
                           "msg": "this input cannot be replayed"})
                sw_failed[ws] = time.monotonic()
        elif cmd == "setup":
            if m.get("action") == "record" and m.get("role") in ("noise", "normal", "fault"):
                # 녹음은 흐름이 있어야 끝난다 — 정지(파일 게이트 닫힘) 중이면 여기서 되살린다
                if ctrl.paused and ctrl._busy is None:
                    ctrl.resume_now(m.get("role"))
                    await put({"type": "resume", "rev": ctrl.rev})
            ctrl.req("setup", m)
        elif cmd == "preset":
            ctrl.req("preset", m.get("name"))
        elif cmd == "session":
            ctrl.req("session", m)
        else:
            await put({"type": "error", "code": "unknown_cmd", "msg": f"unknown command {cmd!r}"})

    @app.websocket("/ws")
    async def ws_ep(ws: WebSocket):
        await ws.accept()
        ob = SendLane(C.WS_OUTBOX_MAX)
        try:
            # hello 를 outbox 맨 앞에 넣은 뒤에 방송 대상에 넣는다 — 사이에 await 가 없어 늘 hello 가 먼저 간다
            ob.put(dumps(hello_payload()), False)
            clients[ws] = ob
            senders[ws] = asyncio.create_task(sender(ws, ob))
            while clients.get(ws) is ob:       # 밀려서 끊긴 탭이면 더 읽지 않는다(닫기는 _drop_client 가)
                raw = await ws.receive_text()
                try:
                    m = json.loads(raw)
                    if not isinstance(m, dict):
                        raise ValueError("command must be a JSON object")
                except Exception as e:
                    await put({"type": "error", "code": "bad_json", "msg": str(e)})
                    continue
                try:                           # 명령 하나가 잘못돼도 연결은 산다(click 은 끊겼다)
                    await handle(ws, m)
                except Exception as e:
                    await put({"type": "error", "code": "bad_command", "msg": f"{m.get('cmd')}: {e}"})
        except WebSocketDisconnect:
            pass
        except Exception as e:
            print(f"[ws] connection error: {e}")
        finally:
            if clients.get(ws) is ob:
                clients.pop(ws, None)
            sw_failed.pop(ws, None)
            t = senders.pop(ws, None)
            if t is not None:
                t.cancel()

    print(f"[serve] http://{C.HOST}:{args.port}/  (source={args.source})")
    try:
        # 정지 신호(SIGTERM · 터미널 닫기)에도 아래 finally 가 돌아 lock 을 지우게 한다(r86 F25).
        # lock 을 쓰기 **전에** 건다 — 쓴 뒤 handler 를 걸기 전에 SIGTERM 이 오면 lock 이 남는다.
        _exit_cleanly_on_signals()
        # 돌고 있는 데모를 뒤에서 정확히 찾을 수 있게 PID 를 남긴다. pgrep -f 패턴으로
        # 찾는 방식은 위험하다 — 그 문자열을 명령줄에 가진 **자기 셸까지 잡는다**.
        # 1 pid · 2 port · 3 이 python 실행 파일(예전과 같음) · 4 ps 명령줄 · 5 ps 시작 시각.
        # stop_demo(common.sh) · doctor 는 4 · 5 를 신호 직전에 다시 읽어 견준다 — 낡은 lock 의 PID 가
        # 같은 venv python 으로 띄운 남의 프로세스로 재사용됐어도 죽이지 않는다(r86 F10).
        try:
            ident_cmd, ident_start = _ps_identity(os.getpid())
            lock.write_text(f"{os.getpid()}\n{args.port}\n{sys.executable}\n{ident_cmd}\n{ident_start}\n",
                            encoding="utf-8")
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
    """정지 신호에도 serve() 의 finally(.run.lock 지우기)가 돌게 한다(r86 F25). 메인 스레드에서 부른다.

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


def main(argv=None):
    args = build_args().parse_args(argv)
    try:
        if args.selftest:
            raise SystemExit(selftest(args))
        serve(args)
    except KeyboardInterrupt:
        # Ctrl+C: uvicorn 이 정리를 마친 뒤 SIGINT 를 다시 올린다 — 발표자 터미널에 트레이스백 25줄 대신 한 줄.
        # lock 은 serve() 의 finally 가 이미 지웠다. 130 = 128 + SIGINT(셸 관례).
        print("\nSELFTEST interrupted (Ctrl+C)" if args.selftest else "\n[serve] stopped (Ctrl+C)")
        raise SystemExit(130)

"""Environment / audio / examples / engine diagnosis for the demo laptop.

usage: python doctor.py [--library DIR] [--port N] [--skip-audio] [--skip-engine] [--list-bad]
Exit code 0 = usable, 1 = blocking problem found.

setup.sh 의 5단계(진단 gate)이고, 현장에서 단독으로도 돌린다(.venv/bin/python doctor.py).
화면에 띄우는 것이 아니라 터미널 진단이라 출력은 영어다.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

OK, WARN, FAIL = "\033[32mOK  \033[0m", "\033[33mWARN\033[0m", "\033[31mFAIL\033[0m"
problems = []
caveats = []          # 설치를 막지는 않지만 데모 당일에 반드시 손봐야 하는 것

# doctor 전용 숫자 — 진단 절차의 값이라 데모 동작과 무관하다(데모 파라미터는 전부 app/config.py).
OPEN_ATTEMPTS = 2         # 한 번 더 시도 — 다른 앱이 장치를 잠깐 쥐고 있을 수 있다 (click 과 같음)
OPEN_HOLD_S = 1.0         # 장치를 연 채 기다리는 시간 · 재시도 간격 (click 과 같음)
LIVE_REPEATS = 5          # live() 시간은 5번 재서 중앙값
LIBRARY_SCAN_MAX = 5000   # 외부 녹음 폴더는 이만큼까지만 연다 — 홈 폴더를 잘못 가리켜도 끝나게
AUDIO_EXT = (".wav", ".flac", ".ogg", ".aif", ".aiff")


def report(tag, msg, blocking=False):
    print(f"  [{tag}] {msg}")
    if tag is FAIL and blocking:
        problems.append(msg)


def caveat(msg):
    """설치는 통과시키되 마지막 판정에 다시 적어 눈에 띄게 남긴다."""
    print(f"  [{WARN}] {msg}")
    caveats.append(msg)


def section(name, fn, *args):
    """검사 하나가 예상 못 한 예외로 죽어도 doctor 전체가 traceback 으로 끝나지 않게 한다.
    무엇을 확인하지 못했는지는 막는 문제로 남긴다(확인 못 한 것을 통과로 치지 않는다)."""
    try:
        return fn(*args)
    except Exception as e:
        # OS 오류 문자열에는 파일 경로가 들어 있다(외부 녹음 폴더일 수 있다) — 종류와 까닭만
        why = (e.strerror or "") if isinstance(e, OSError) else str(e)
        report(FAIL, f"{name} check crashed ({type(e).__name__}{': ' + why if why else ''})", blocking=True)
        return None


def main():
    ap = argparse.ArgumentParser("doctor", description="Diagnose the demo laptop: python, packages, "
                                 "audio input, built-in examples, outside recordings folder, port, engine, embedding.")
    ap.add_argument("--library", default=None,
                    help="outside recordings folder to check (default: $MOTOR_LIBRARY; must be outside the repo)")
    ap.add_argument("--port", type=int, default=None, help="port to check (default: config PORT)")
    ap.add_argument("--skip-audio", action="store_true", help="skip the audio device checks")
    ap.add_argument("--skip-engine", action="store_true", help="skip the engine smoke test")
    ap.add_argument("--list-bad", action="store_true",
                    help="also print where the recordings folder is and the names of problem files in it "
                         "(off by default - they can name a customer)")
    a = ap.parse_args()
    try:                      # 이상한 locale 의 터미널에서도 장치 이름 하나 때문에 죽지 않게
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    print("== day1-motor-demo doctor ==")

    # 1. python / packages
    v = sys.version_info
    report(OK if v >= (3, 10) else FAIL, f"python {v.major}.{v.minor}.{v.micro}", blocking=v < (3, 10))
    for mod in ("numpy", "scipy", "fastapi", "uvicorn", "soundfile"):
        try:
            m = __import__(mod)
            report(OK, f"{mod} {getattr(m, '__version__', '?')}")
        except Exception as e:    # ImportError, 그리고 libsndfile 을 못 읽을 때의 OSError
            report(FAIL, f"{mod} not usable ({type(e).__name__}: {e})", blocking=True)
    # uvicorn 은 WebSocket 라이브러리가 없어도 뜬다 — 그러면 화면은 열리는데 서버에 못 붙는다.
    ws = None
    for mod in ("websockets", "wsproto"):
        try:
            m = __import__(mod)
            ws = f"{mod} {getattr(m, '__version__', '?')}"
            break
        except Exception:
            continue
    if ws:
        report(OK, f"websocket support: {ws}")
    else:
        report(FAIL, "no websocket library (websockets / wsproto) - the page cannot connect. "
                     "pip install 'uvicorn[standard]'", blocking=True)

    try:
        from app import config as C
    except Exception as e:
        report(FAIL, f"app/config.py cannot be imported ({type(e).__name__}: {e})", blocking=True)
        return finish()

    # 2. audio devices — app/audio.py 의 MicSource 와 **같은 방식**으로 연다(1채널 · float32 ·
    #    blocksize 0 · macOS 는 장치 rate 를 실제로 바꾸게 요청). 어긋나면 doctor 는 통과하는데
    #    앱은 못 여는 일이 생긴다 — 둘 중 하나를 고치면 다른 쪽도 같이 고친다.
    #    설치를 막지 않는 이유: 마이크 없이도 예시 파일 · 외부 녹음으로 데모가 돈다(서버 · 리허설).
    #    대신 caveat 로 남겨 마지막 판정에 다시 뜨게 한다 — 당일에는 반드시 꽂혀 있어야 한다.
    if not a.skip_audio:
        section("audio", check_audio, C)
    else:
        report(WARN, "audio checks skipped")

    # 3. 합성 예시 — 데모 세트는 막는 조건(셋업 예시 시나리오 · 리허설 · selftest 가 전부 이걸 쓴다),
    #    selftest 세트는 경고만(데모 자체에는 필요 없다).
    #    seed 는 app/config.py 한 곳에만 둔다 — 여기서는 setup 을 다시 돌리라고만 안내한다.
    demo_set = section("examples", check_examples, C, C.EXAMPLES_DIR, "built-in examples", True,
                       ".venv/bin/python tools/make_examples.py")
    section("selftest examples", check_examples, C, C.SELFTEST_DIR, "selftest examples", False,
            "bash setup.sh")

    # 4. 외부 녹음 폴더 (--library 또는 MOTOR_LIBRARY) — repo 밖이어야 한다.
    section("library", check_library, C, a.library, a.list_bad)

    # 5. 오디오가 git 에 들어가 있지 않은지 — 공개 repo 다. 예시는 setup 이 만들고 녹음은 repo 밖이라
    #    추적되는 오디오는 0 이어야 정상이다(.gitignore 는 마지막 그물일 뿐, `git add -f` 는 못 막는다).
    section("tracked audio", check_tracked_audio, C)

    # 6. port
    section("port", check_port, C, a.port if a.port is not None else C.PORT)

    # 7. engine smoke — 엔진의 수치 판정은 selftest(setup 7단계)가 한다. 여기서는 import · 생성 · embedding 이 켜졌는가 ·
    #    계약 모양 · 걸리는 시간만 본다(click doctor 의 engine bench 자리).
    if not a.skip_engine:
        section("engine", check_engine, C, demo_set)
    else:
        report(WARN, "engine checks skipped")

    return finish()


# ── audio ────────────────────────────────────────────────────────────────────────────────

def check_audio(C):
    try:
        import sounddevice as sd
    except Exception as e:        # ImportError 뿐 아니라 PortAudio 로딩 실패(OSError)도 잡는다
        caveat(f"sounddevice unavailable ({type(e).__name__}: {e}) - microphone capture is off; "
               "file sources still work (Linux: sudo apt-get install -y libportaudio2)")
        return
    try:
        devs = list(sd.query_devices())
    except Exception as e:        # PortAudioError: 오디오 서브시스템 없음(헤드리스 서버 등)
        devs = []
        report(WARN, f"cannot query audio devices ({type(e).__name__}: {e})")
    ins = [(i, d) for i, d in enumerate(devs) if int(d.get("max_input_channels", 0)) > 0]
    if not ins:
        caveat("no input device found - connect the audio interface before the demo "
               "(setup continues: the built-in examples need no microphone)")
        return
    hint = (C.DEVICE_HINT or "").lower()
    report(OK, f"{len(ins)} input device(s)" + (f" ('*' = name matches '{C.DEVICE_HINT}')" if hint else ""))
    for i, d in ins:
        star = " *" if hint and hint in str(d.get("name", "")).lower() else ""
        print(f"         [{i}] {d.get('name', '?')} ({int(d.get('max_input_channels', 0))} ch, "
              f"default {float(d.get('default_samplerate', 0)):.0f} Hz){star}")
    hit = [(i, d) for i, d in ins if hint and hint in str(d.get("name", "")).lower()]
    if not hit:
        report(WARN, f"no device matching '{C.DEVICE_HINT}' - the default input will be used. "
                     "On macOS the microphone permission belongs to the terminal that runs run.sh "
                     "(System Settings > Privacy & Security > Microphone).")
        return
    i, d = hit[0]
    report(OK, f"external interface found: '{d['name']}' ({d['max_input_channels']} ch)")
    err = None
    for attempt in range(1, OPEN_ATTEMPTS + 1):
        try:
            extra = sd.CoreAudioSettings(change_device_parameters=True) \
                if sys.platform == "darwin" else None
            with sd.InputStream(device=i, samplerate=C.SR, channels=1, dtype="float32",
                                blocksize=0, extra_settings=extra) as st:
                got = int(st.samplerate)
                time.sleep(OPEN_HOLD_S)
            # 48 kHz 가 아니면 막는다 — 앱도 시작을 거부한다(리샘플로 조용히 때우지 않는다).
            report(OK if got == C.SR else FAIL, f"opened at {got} Hz (need {C.SR})", blocking=got != C.SR)
            err = None
            break
        except Exception as e:
            err = e
            if attempt < OPEN_ATTEMPTS:
                time.sleep(OPEN_HOLD_S)
    if err is not None:
        report(FAIL, f"cannot open at {C.SR} Hz: {err}\n"
                     "       another app may hold the device (browser tab, video call, an older demo), "
                     f"or the rate is locked - macOS: Audio MIDI Setup > {C.SR} Hz", blocking=True)


# ── built-in examples ────────────────────────────────────────────────────────────────────

def _manifest_items(data):
    """examples.json 의 녹음 목록. 목록 그대로이거나 {"items": [...]} 꼴을 받는다."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("items", "examples", "files"):
            if isinstance(data.get(k), list):
                return data[k]
    return None


def _role_kind(role):
    """app/session.py _role_kind 와 같은 분류 — 둘이 어긋나면 doctor 와 앱이 다른 예시를 본다."""
    r = (role or "").lower()
    if "noise" in r or r == "room":
        return "noise"
    if r.startswith("normal"):
        return "normal"
    if r.startswith("fault"):
        return "fault"
    return "other"


def _is_noise(item):
    return _role_kind(str(item.get("role", ""))) == "noise"


def _entry_id(x):
    return str(x.get("id")) if isinstance(x, dict) else str(x)


def _preset_ids(spec):
    """예시 시나리오 하나가 가리키는 id 들(앱의 Session 을 못 불러올 때만 쓰는 doctor 자체 해석).
    {"noise","normals","faults"} 꼴과 id 목록 꼴, 항목이 id 문자열이든 {"id": ...} 이든 받는다."""
    ids = []
    if isinstance(spec, dict):
        if spec.get("noise"):
            ids.append(_entry_id(spec["noise"]))
        for k in ("normals", "faults"):
            ids += [_entry_id(x) for x in (spec.get(k) or [])]
    elif isinstance(spec, list):
        ids += [_entry_id(x) for x in spec]
    return ids


def _app_preset_problems(folder):
    """예시 시나리오를 **앱이 실제로 푸는 방식**(app/session.py Session → find_source)으로 확인한다.
    doctor 가 형식을 따로 해석하면 앱과 어긋날 수 있다 — 실제로 manifest 의 항목 꼴과 앱의 해석이
    달라 리허설 버튼이 아무것도 안 싣는 상태를 이 검사가 잡았다. Session 을 못 불러오면 None."""
    import contextlib
    import io
    try:
        from app.session import Session
        with contextlib.redirect_stdout(io.StringIO()):     # Session 의 안내 줄(외부 녹음 목록 등)은 삼킨다
            s = Session(examples_dir=folder)
    except Exception:
        return None
    out = []
    for name, p in (getattr(s, "presets", None) or {}).items():
        if name == "clear" or not isinstance(p, dict):
            continue
        want = ([p["noise"]] if p.get("noise") else []) + list(p.get("normals") or []) + list(p.get("faults") or [])
        if not want:
            out.append(f"preset '{name}' is empty in the app")
            continue
        miss = [w for w in want if s.find_source("example", w) is None]
        if miss:
            shown = ", ".join(_entry_id(m) for m in miss[:4]) + (f" and {len(miss) - 4} more" if len(miss) > 4 else "")
            why = (" - written as objects ({\"id\": ...}) but the app looks up plain ids"
                   if any(isinstance(m, dict) for m in miss) else " - not in examples.json or not readable")
            out.append(f"preset '{name}': {len(miss)} of {len(want)} example(s) do not resolve in the app: "
                       f"{shown}{why}")
    return out


def _wav_truncated(path):
    """WAV 의 data chunk 가 적어 둔 크기보다 파일이 짧으면 (적힌 frame, 실제 frame), 아니면 None.
    libsndfile 은 잘린 WAV 를 있는 만큼만 읽어 '짧지만 멀쩡한 파일'로 보여 준다(실측: 13초 파일을
    반으로 자르면 6.5초짜리 정상 파일로 읽힌다 — 모터 녹음 최소 길이 6초도 통과한다). 그래서 헤더를
    직접 읽는다. 크기를 모르는 스트리밍 헤더(0 · 0xFFFFFFFF)는 판단하지 않는다."""
    import struct
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            pos, block = 12, None
            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    return None
                cid, clen = hdr[:4], struct.unpack("<I", hdr[4:])[0]
                pos += 8
                if cid == b"data":
                    if clen in (0, 0xFFFFFFFF) or not block:
                        return None
                    have = size - pos
                    return (clen // block, have // block) if have < clen else None
                body = clen + (clen % 2)              # chunk 는 짝수 바이트로 맞춰 저장된다
                if cid == b"fmt ":
                    fmt = f.read(body)
                    if len(fmt) >= 14:
                        block = struct.unpack("<H", fmt[12:14])[0]   # block align = 채널 × 바이트
                else:
                    f.seek(body, 1)
                pos += body
    except Exception:
        return None


def _read_audio(path):
    """파일을 끝까지 디코딩한다(존재가 아니라 내용을 본다). 실패하면 (None, 이유)."""
    import numpy as np
    import soundfile as sf
    cut = _wav_truncated(path) if str(path).lower().endswith(".wav") else None
    if cut:
        return None, f"truncated ({cut[1]} of {cut[0]} frames on disk)"
    try:
        info = sf.info(str(path))
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as e:
        return None, f"cannot decode ({type(e).__name__}: {e})"
    if data.shape[0] != info.frames:          # 헤더보다 짧다 = 쓰다 만 파일
        return None, f"truncated ({data.shape[0]} of {info.frames} frames)"
    if data.size == 0:
        return None, "empty"
    if not np.isfinite(data).all():
        return None, "contains NaN/Inf samples"
    return (data, int(sr)), None


def check_examples(C, folder, what, blocking, regen):
    """manifest 와 거기 적힌 파일을 전부 연다. 크기 · 존재가 아니라 내용(디코딩 · rate · 채널 · 길이)을
    본다 — 잘린 파일을 '있다'고 읽으면 화면에는 뜨는데 재생 · 분석이 안 되는, 제일 진단하기 나쁜
    상태가 된다(click 데모의 교훈). 통과한 녹음 목록을 돌려준다(엔진 검사가 그중 하나를 쓴다)."""
    folder = Path(folder)
    mani = folder / "examples.json"
    tag = FAIL if blocking else WARN
    if not mani.is_file():
        report(tag, f"{what}: {mani.relative_to(C.REPO) if C.REPO in mani.parents else mani} missing - "
                    f"generate with: {regen}", blocking=blocking)
        return None
    try:
        meta = json.loads(mani.read_text(encoding="utf-8"))
        items = _manifest_items(meta)
    except Exception as e:
        report(tag, f"{what}: examples.json unreadable ({type(e).__name__}: {e}) - regenerate with: {regen}",
               blocking=blocking)
        return None
    if not items:
        report(tag, f"{what}: examples.json lists no recordings - regenerate with: {regen}", blocking=blocking)
        return None
    good, bad = [], []
    clip = getattr(C, "CHECK_CLIP_LEVEL", None)
    for it in items:
        # 앱과 같은 규칙: id 가 있어야 하고, file 이 없으면 <id>.wav (app/session.py _load_examples)
        if not isinstance(it, dict) or not it.get("id"):
            bad.append(f"entry without an id {str(it)[:40]}")
            continue
        name = str(it.get("file") or f"{it['id']}.wav")
        p = folder / name
        if not p.is_file():
            bad.append(f"{name}: missing")
            continue
        got, why = _read_audio(p)
        if got is None:
            bad.append(f"{name}: {why}")
            continue
        data, sr = got
        dur = data.shape[0] / max(sr, 1)
        if sr != C.SR:
            bad.append(f"{name}: {sr} Hz (need {C.SR})")
            continue
        if data.shape[1] != 1:
            bad.append(f"{name}: {data.shape[1]} channels (need mono)")
            continue
        # 길이: 모터 녹음은 엔진이 받는 최소 길이(10초 단위 하나) 이상, 방 소음은 소음 검사 최소 길이 이상.
        # manifest 가 길이를 적어 두었으면 그것과도 맞춘다(slicer hop 만큼 허용).
        lo = float(getattr(C, "NOISE_MIN_S", 3.0)) if _is_noise(it) else float(getattr(C, "TAKE_MIN_S", C.ANA_WIN_S))
        if dur < lo:
            bad.append(f"{name}: {dur:.2f}s (need >= {lo:g}s)")
            continue
        want = it.get("dur_s", it.get("duration_s"))
        if isinstance(want, (int, float)) and abs(dur - float(want)) > C.HOP_S:
            bad.append(f"{name}: {dur:.2f}s but the manifest says {float(want):.2f}s")
            continue
        peak = float(abs(data).max())
        if clip is not None and peak >= clip:
            bad.append(f"{name}: clipped (peak {peak:.3f}) - the engine would hold its verdict")
            continue
        good.append((it, p))
    # 예시 시나리오(한 대 기준 · 여러 대 기준 · 불량만 · 여러 대 + 불량)가 가리키는 예시가 전부 앱에서 풀리고 쓸 수 있는
    # 파일인지 — 하나라도 빠지면 리허설 버튼이 조용히 적은 녹음으로 셋업된다(앱은 못 찾은 id 를 건너뛴다).
    presets = meta.get("presets") if isinstance(meta, dict) else None
    if not (isinstance(presets, dict) and presets):
        presets = getattr(C, "PRESETS", None) or {}
    ok_ids = {str(it["id"]) for it, _ in good}
    app_view = _app_preset_problems(folder)
    bad_presets = list(app_view or [])
    for pname, spec in presets.items():
        missing = [i for i in _preset_ids(spec) if i not in ok_ids]
        if missing and app_view is None:
            bad_presets.append(f"preset '{pname}' needs {', '.join(missing)} (missing or unusable)")
        elif missing:      # 앱은 찾지만 파일이 위 검사에서 탈락한 경우
            bad += [f"preset '{pname}' uses {i}, which failed the file checks above" for i in missing
                    if not any(i in b for b in bad_presets)]
    # 앱이 기본으로 여는 예시(--source file 의 기본 · selftest 의 실제 경로 파일)도 있어야 한다 — 시나리오에는
    # 안 쓰여도 그게 없으면 서버가 뜨지 않는다(run.sh 의 examples_present 와 같은 약속)
    try:
        demo_set = Path(folder).resolve() == Path(C.EXAMPLES_DIR).resolve()
    except (OSError, AttributeError, TypeError):
        demo_set = False
    first = getattr(C, "DEFAULT_EXAMPLE" if demo_set else "SELFTEST_FILE", None)
    if first and str(first) not in ok_ids and not any(str(first) in b for b in bad):
        bad.append(f"{first}: the app opens it by default, but it is missing or unusable")
    n_noise = sum(1 for it, _ in good if _is_noise(it))
    if bad or bad_presets:
        # 파일 문제는 다시 만들면 풀리지만, 시나리오 형식이 앱과 다르면 다시 만들어도 같다 — 안내를 가른다.
        hint = f"regenerate with: {regen}" if bad else \
            "the generator and the app disagree on the preset format - regenerating will not fix it"
        report(tag, f"{what}: {len(bad) + len(bad_presets)} problem(s) in {len(items)} listed file(s) - {hint}",
               blocking=blocking)
        for b in (bad + bad_presets)[:10]:
            print(f"         - {b}")
        if len(bad) + len(bad_presets) > 10:
            print(f"         - ... and {len(bad) + len(bad_presets) - 10} more")
    else:
        report(OK, f"{what}: {len(good)} file(s) decoded at {C.SR} Hz mono "
                   f"({len(good) - n_noise} motor run(s), {n_noise} room noise); "
                   f"{len(presets)} rehearsal preset(s) complete")
    return good


# ── outside recordings folder ────────────────────────────────────────────────────────────

def check_library(C, path_arg, list_bad):
    raw = path_arg or getattr(C, "LIBRARY_DIR", None) or os.environ.get("MOTOR_LIBRARY")
    if not raw:
        report(OK, "recordings folder: not configured (optional: --library DIR or MOTOR_LIBRARY)")
        return
    p = Path(raw).expanduser()
    rp = p.resolve()
    repo = C.REPO.resolve()
    # 폴더 위치도 파일 이름처럼 --list-bad 일 때만 찍는다 — 고객 · 라인 이름이 들어 있을 수 있고, setup 이 이 출력을 .setup.log 에
    # 남긴다
    folder = f"recordings folder {p}" if list_bad else "recordings folder"
    # repo 안이면 막는다 — 이 repo 는 공개다. .gitignore 가 오디오를 막지만 그건 마지막 그물이고,
    # 고객 녹음이 repo 폴더에 있다는 것 자체가 사고 한 번(`git add -f`, 폴더째 복사)이면 유출이다.
    if rp == repo or repo in rp.parents:
        report(FAIL, f"{folder} is inside the repo - keep recordings outside it "
                     "(this repo is public; .gitignore is only a backstop)", blocking=True)
        return
    # 폴더가 없거나 못 읽어도 앱은 뜬다 — 외부 녹음 목록만 비우고 계속 간다(app/session.py _load_library
    # 가 한 줄 남긴다). 그래서 막지 않고 caveat 로 남긴다: 데모는 되지만 가져온 녹음이 화면에 없다.
    # macOS 는 권한 비트가 열려 있어도 데스크톱 · 문서 · 외장 디스크 폴더를 터미널이 못 읽을 수 있다.
    mac = (" - macOS: allow the terminal under System Settings > Privacy & Security > Files and Folders"
           if sys.platform == "darwin" else "")
    try:
        is_dir = rp.is_dir()
    except OSError as e:      # 못 읽는 상위 폴더 안이면 is_dir 이 EACCES 를 그대로 올린다(앱은 그래도 뜬다)
        caveat(f"{folder} cannot be checked ({type(e).__name__}) - the app starts with no outside "
               f"recordings listed{mac}")
        return
    if not is_dir:
        caveat(f"{folder} not found or not a folder (--library / MOTOR_LIBRARY) - the app starts with no outside "
               "recordings listed")
        return
    if not os.access(rp, os.R_OK | os.X_OK):
        caveat(f"{folder} is not readable - the app starts with no outside recordings listed{mac}")
        return
    # 앱(app/session.py _load_library)과 **같은 목록**을 본다: 폴더 맨 위층만, LIBRARY_EXTS 만,
    # 파일 이름 순. 숨김 파일도 앱이 건너뛰지 않으므로 똑같이 센다(예: 외장 디스크의 '._' 파일은
    # 앱에서도 '읽을 수 없음'으로 빠진다).
    exts = tuple(e.lower() for e in (getattr(C, "LIBRARY_EXTS", None) or AUDIO_EXT))
    files, truncated, nested = [], False, 0
    try:
        entries = sorted(rp.iterdir())
    except Exception as e:
        caveat(f"{folder} cannot be listed ({type(e).__name__}) - the app starts with no outside "
               f"recordings listed{mac}")
        return
    for f in entries:
        try:
            if f.is_file() and f.suffix.lower() in exts:
                files.append(f)
                if len(files) >= LIBRARY_SCAN_MAX:
                    truncated = True
                    break
            elif f.is_dir() and not f.name.startswith(".") and f.resolve() != repo:
                # 한 층 아래만 센다 — 앱은 하위 폴더를 읽지 않으므로 거기 둔 녹음은 화면에 안 뜬다
                nested += sum(1 for g in f.iterdir() if g.is_file() and g.suffix.lower() in exts)
        except Exception:
            continue
    if nested:
        report(WARN, f"recordings folder: {nested} audio file(s) sit in subfolders - the app lists only "
                     "the top level of the folder, move them up to see them")
    if not files:
        caveat(f"{folder}: no audio files ({', '.join(exts)}) at its top level")
        return

    import soundfile as sf
    # 앱의 파일 읽기(app/audio.py load_audio)는 48 kHz 가 아니면 resample 하고(로그 한 줄) 첫 채널만
    # 쓴다. 다만 판정 대역 위쪽(ENG_FMAX)의 두 배보다 낮은 rate 로 녹음된 파일은 위쪽 대역이 비어 있어
    # 48 kHz 녹음과 견주면 '다른 소리'로 잘못 잡힌다 — 그래서 앱은 그런 파일을 외부 녹음 목록에 올리지
    # 않는다(app/session.py _load_library, --file 로 주면 시작을 거부). 여기서는 미리 알려만 준다.
    top_hz = float(getattr(C, "ENG_FMAX", C.DISP_FMAX))
    unreadable, low_rate, resampled, multi, short = [], [], [], [], []
    for f in files:
        try:
            info = sf.info(str(f))       # 헤더만 읽는다 — 손상 파일은 여기서 걸러진다(절대 raise 안 함)
        except Exception:
            unreadable.append(f)
            continue
        sr = int(info.samplerate)
        if sr < 2 * top_hz:
            low_rate.append(f)
        elif sr != C.SR:
            resampled.append(f)
        if int(info.channels) != 1:
            multi.append(f)
        if info.frames / max(sr, 1) < C.TAKE_MIN_S:
            short.append(f)
    more = f" (scan stopped at {LIBRARY_SCAN_MAX})" if truncated else ""
    report(OK, f"{folder}: {len(files)} audio file(s){more}")
    # 파일 이름은 기본으로 찍지 않는다 — 고객 · 라인 이름이 파일 이름에 들어 있는 경우가 흔하다.
    # caveat(마지막 판정에 다시 뜸)는 당일 손봐야 하는 것만(낮은 rate = 화면에서 빠지니 44.1 · 48 kHz 로
    # 다시 내보내야 한다), 나머지는 안내.
    groups = (
        (low_rate, f"are recorded below {2 * top_hz:.0f} Hz - not listed by the app (their top analysis "
                   f"bands, up to {top_hz / 1000:g} kHz, would be empty); export them at 44.1 or 48 kHz", True),
        (unreadable, "cannot be read - they will be skipped", False),
        (resampled, f"are not {C.SR} Hz - they are resampled on load (the microphone itself must be "
                    f"{C.SR} Hz)", False),
        (short, f"are shorter than {C.TAKE_MIN_S:g}s - the verdict will be on hold for them", False),
        (multi, "have more than one channel - only the first channel is used", False),
    )
    for lst, msg, is_caveat in groups:
        if not lst:
            continue
        line = f"recordings folder: {len(lst)} file(s) {msg}"
        if is_caveat:
            caveat(line)
        else:
            report(WARN, line)
        if list_bad:
            for f in lst[:20]:
                print(f"         - {f.relative_to(rp)}")
            if len(lst) > 20:
                print(f"         - ... and {len(lst) - 20} more")
    if (unreadable or low_rate or resampled or short or multi) and not list_bad:
        print("         (names not shown - add --list-bad to list them)")


# ── git hygiene ──────────────────────────────────────────────────────────────────────────

def check_tracked_audio(C):
    try:
        r = subprocess.run(["git", "-C", str(C.REPO), "ls-files", "-z"],
                           capture_output=True, timeout=20)
    except Exception:
        report(OK, "tracked audio: not checked (git not available)")
        return
    if r.returncode != 0:
        report(OK, "tracked audio: not checked (not a git checkout)")
        return
    tracked = [n for n in r.stdout.decode("utf-8", "replace").split("\0")
               if n and n.lower().endswith(AUDIO_EXT + (".mp3", ".m4a", ".opus"))]
    if tracked:
        caveat(f"{len(tracked)} audio file(s) are tracked by git - this public repo must hold no recordings "
               "(examples are generated by setup): git rm --cached <file>")
    else:
        report(OK, "tracked audio: none (examples are generated by setup, recordings live outside)")


# ── port ─────────────────────────────────────────────────────────────────────────────────

def _ps_identity(pid):
    """(명령줄, 시작 시각) — app/main.py serve() 가 .run.lock 4 · 5번째 줄에 적는 것과 같은 명령 · 같은 환경
    (`ps -ww -p PID -o command=` · `ps -p PID -o lstart=`, LC_ALL=C TZ=UTC, 앞뒤 공백 제거). common.sh 의
    _ps_field 와도 같아야 한다 — 셋 중 하나를 바꾸면 나머지도 같이. ps 를 못 돌리면 빈 문자열."""
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    out = []
    for cmd in (["ps", "-ww", "-p", str(pid), "-o", "command="], ["ps", "-p", str(pid), "-o", "lstart="]):
        try:                  # 서버와 같이 UTF-8 로 푼다(locale 기본값에 맡기면 비 ASCII 경로에서 어긋날 수 있다)
            r = subprocess.run(cmd, capture_output=True, timeout=5, env=env)
            out.append(r.stdout.decode("utf-8").strip() if r.returncode == 0 else "")
        except Exception:     # ps 없음 · 시간 초과 · 해독 실패
            out.append("")
    return out[0], out[1]


def _our_running_demo(C, port):
    """.run.lock 가 가리키는 살아 있는 우리 데모의 pid, 없으면 None. common.sh stop_demo 와 같은 판정이다 —
    lock 4 · 5번째 줄(서버가 시작할 때 잰 명령줄 · 시작 시각)이 지금의 ps 출력과 **둘 다** 같아야 한다.
    PID 가 재사용돼 같은 venv python 으로 띄운 남의 프로세스를 가리켜도 시작 시각이 달라 걸리지 않는다.
    6번째 줄(서버가 도는 폴더)이 있으면 이 폴더여야 한다 — 폴더를 복사하며 따라온 lock 은 다른 폴더의 데모다. 그 줄이 없는 옛 lock 은
    그 프로세스가 이 폴더의 run.py 를 돌리고 있을 때만 우리 데모다(common.sh _runs_here 에 그대로 묻는다).
    신원 줄이 없는 옛 lock 은 확인할 수 없으므로 None(이 함수는 보고만 한다 — run.sh 도 그런 lock 의
    프로세스는 멈추지 않는다). 살아 있는지는 ps 로만 본다 — Windows 의 os.kill(pid, 0)은 확인이 아니라
    그 프로세스를 끝낸다."""
    lock = C.REPO / ".run.lock"
    try:
        lines = lock.read_text(encoding="utf-8", errors="replace").split("\n")
        pid = int("".join(ch for ch in lines[0] if ch.isdigit()))
    except Exception:
        return None
    if len(lines) > 1 and lines[1].strip().isdigit() and int(lines[1]) != port:
        return None
    want_cmd = lines[3].rstrip("\r") if len(lines) > 3 else ""
    want_start = lines[4].rstrip("\r") if len(lines) > 4 else ""
    if not want_cmd or not want_start:
        return None
    want_here = lines[5].rstrip("\r") if len(lines) > 5 else ""
    if want_here and want_here != str(C.REPO):
        try:
            if not os.path.samefile(want_here, C.REPO):
                return None
        except OSError:
            return None
    cmd, start = _ps_identity(pid)
    if not cmd or cmd != want_cmd or start != want_start:
        return None
    if not want_here:
        try:
            p = subprocess.run(["bash", "-c", '. "$1"; _runs_here "$2" "$3" "$4"', "doctor", str(Path(__file__).resolve().with_name("common.sh")),
                                str(pid), cmd, str(C.REPO)], capture_output=True, timeout=10)
        except Exception:                      # bash 가 없다 · 시간 초과 — 확인할 수 없다
            return None
        if p.returncode != 0:
            return None
    return pid


def check_port(C, port):
    # 서버의 port probe 와 같은 방식(SO_REUSEADDR + bind)으로 본다.
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((C.HOST, port))
        report(OK, f"port {port} on {C.HOST} is free")
    except OSError as e:
        pid = _our_running_demo(C, port)
        if pid:
            report(OK, f"port {port} is held by the running demo (pid {pid}) - 'bash run.sh' stops it first")
        else:
            # 환경 문제가 아니라 실행 시점 충돌이라 막지는 않는다 — 서버가 뜰 때 같은 안내를 다시 낸다.
            caveat(f"port {port} on {C.HOST} is in use by another program ({e.strerror or e}) - "
                   f"the demo cannot start there; close it or use 'bash run.sh --port {port + 1}'")
    finally:
        s.close()


# ── engine smoke ─────────────────────────────────────────────────────────────────────────

def _pick_sample(demo_set):
    """엔진 검사에 쓸 모터 녹음 하나: 기본 예시 → 아무 정상 → 아무 모터 녹음 순."""
    if not demo_set:
        return None
    motors = [(it, p) for it, p in demo_set if not _is_noise(it)]
    from app import config as C
    first = str(getattr(C, "DEFAULT_EXAMPLE", ""))
    for it, p in motors:
        if str(it.get("id")) == first:
            return it, p
    for it, p in motors:
        if _role_kind(str(it.get("role", ""))) == "normal":
            return it, p
    return motors[0] if motors else None


def _contract_issues(res, C):
    """analyse() 결과가 계약한 모양인지 가볍게 본다(수치 판정은 selftest 몫)."""
    out = []
    if not isinstance(res, dict):
        return [f"result is {type(res).__name__}, not a dict"]
    for k in ("rec", "state", "verdict", "axes", "windows", "map", "disp"):
        if k not in res:
            out.append(f"missing '{k}'")
    kind = (res.get("verdict") or {}).get("kind") if isinstance(res.get("verdict"), dict) else None
    if kind not in ("in", "out", "hold", "locked", "none"):
        out.append(f"verdict.kind={kind!r}")
    axes = res.get("axes")
    want = list(getattr(C, "AXES", ()) or ())
    if not isinstance(axes, list):
        out.append("axes is not a list")
    else:
        keys = [a.get("key") if isinstance(a, dict) else None for a in axes]
        if want and keys != want:
            out.append(f"axes keys {keys} != {want}")
    return out


def check_engine(C, demo_set):
    try:
        from app.engine import Engine
    except Exception as e:
        report(FAIL, f"engine import failed ({type(e).__name__}: {e})", blocking=True)
        return
    try:
        t0 = time.perf_counter()
        eng = Engine()
        dt = time.perf_counter() - t0
    except Exception as e:
        report(FAIL, f"engine construction failed ({type(e).__name__}: {e})", blocking=True)
        return
    report(OK, f"engine {getattr(eng, 'name', '?')} {getattr(eng, 'version', '?')} constructed in {dt:.2f}s")
    # embedding(ECHO, DAL 경유)은 없어도 데모가 돈다 — 대역 점수만으로 판정하고 화면에 그렇게 적는다. 그래서 막지 않고
    # 마지막 판정에 다시 뜨게만 한다(caveat). 고치는 길: DAL 을 옆 폴더에 두고 bash setup.sh.
    if getattr(eng, "embedding", False):
        report(OK, f"embedding on: {C.EMB_MODEL} {C.EMB_VARIANT} through DAL "
                   f"({getattr(getattr(eng, 'emb', None), 'dim', '?')} dims)")
    else:
        caveat(f"embedding off ({getattr(eng, 'embedding_note', None) or 'unknown reason'}) - the verdict uses the band "
               "score only. Put the DAL checkout next to this folder (or set DAL_PATH) and run 'bash setup.sh'")

    pick = _pick_sample(demo_set)
    if pick is None:
        report(WARN, "no usable example recording - engine analysis smoke skipped")
        return
    it, path = pick
    # 앱이 실제로 파일을 읽는 함수로 읽는다(파일 → load_audio → 엔진 = 데모의 실제 경로).
    try:
        from app.audio import load_audio
        audio = load_audio(path, label="example")
    except Exception as e:
        report(FAIL, f"app.audio.load_audio cannot read {path.name} ({type(e).__name__}: {e})", blocking=True)
        return

    try:
        chk = eng.check(audio)
        if isinstance(chk, dict) and "ok" in chk and "flags" in chk:
            report(OK, f"check({path.name}): ok={chk['ok']} flags={chk['flags']}")
        else:
            report(WARN, f"check() returned {str(chk)[:80]} - expected {{'ok', 'flags'}}")
    except Exception as e:
        report(FAIL, f"check() raised ({type(e).__name__}: {e})", blocking=True)

    # 기준 없이(셋업 전) 한 건 분석 — analyse() 는 절대 raise 하지 않는 것이 계약이다(오류 = 판정 보류).
    try:
        t0 = time.perf_counter()
        res = eng.analyse("DOCTOR", "doctor", audio)
        dt = time.perf_counter() - t0
    except Exception as e:
        report(FAIL, f"analyse() raised ({type(e).__name__}: {e}) - it must never raise", blocking=True)
        return
    issues = _contract_issues(res, C)
    if issues:
        report(WARN, f"analyse() result deviates from the contract: {'; '.join(issues)}")
    else:
        report(OK, f"analyse({path.name}): {dt * 1000:.0f} ms for {len(audio) / C.SR:.1f}s of audio - "
                   f"state={res.get('state')} verdict={res['verdict'].get('kind')}")
    # 한 단위(10초, 2.5초마다 하나)의 계산이 단위 간격보다 길면 듣는 동안 판정이 계속 뒤처진다.
    try:
        n10 = int(C.ANA_WIN_S * C.SR)
        ts = []
        # 부를 때마다 값이 아주 조금(1 % 안쪽) 다른 소리로 잰다 — 같은 sample 이면 지난 진단이 남긴 cache 에서 0초에 나온다
        g = 1.0 - 1e-7 * (time.time_ns() // 1000 % 90000)
        for k in range(3):
            x = audio[k * int(C.ANA_HOP_S * C.SR):][:n10]
            if len(x) < n10:
                break
            t0 = time.perf_counter()
            w = eng.window("DOCTOR_LIVE", x * g, k, k * float(C.ANA_HOP_S))
            ts.append(time.perf_counter() - t0)
        if ts:
            med = sorted(ts)[len(ts) // 2]
            slow = med > float(getattr(C, "WINDOW_BUDGET_S", 1.0))
            report(WARN if slow else OK, f"window(): {med:.2f} s per 10 s window (one every {C.ANA_HOP_S:g} s)"
                   + (" - the live verdict will lag behind" if slow else "")
                   + ("" if isinstance(w, dict) and "scores" in w else f" - unexpected shape {str(w)[:80]}"))
    except Exception as e:
        report(FAIL, f"window() raised ({type(e).__name__}: {e}) - it must never raise", blocking=True)
    # 화면이 실제로 받는 모양으로 본다 — 백엔드가 보내기 전에 jsonable()(numpy → python, NaN → null)을
    # 거친다. 그 함수를 못 불러오면 엔진 출력 그대로 본다. NaN 토큰이 하나라도 나가면 브라우저는
    # 메시지를 통째로 버린다(click 데모 실측).
    try:
        from app.pipeline import jsonable
    except Exception:
        def jsonable(o):
            return o
    try:
        json.dumps(jsonable(res), allow_nan=False)
    except (TypeError, ValueError) as e:
        report(WARN, f"analyse() result is not strict JSON ({type(e).__name__}: {e}) - "
                     "undefined values must be null, numpy values plain Python")

    # 실시간 5축: 최근 1초. slicer 가 hop 마다 창을 내므로 hop 보다 오래 걸리면 화면이 밀린다.
    try:
        x1 = audio[C.SR:C.SR + C.WIN_N]
        if len(x1) < C.WIN_N:
            x1 = audio[-C.WIN_N:]
        times, lv = [], None
        for _ in range(LIVE_REPEATS):
            t0 = time.perf_counter()
            lv = eng.live(x1)
            times.append(time.perf_counter() - t0)
        med_ms = sorted(times)[len(times) // 2] * 1000
    except Exception as e:
        report(FAIL, f"live() raised ({type(e).__name__}: {e})", blocking=True)
        return
    n_axes = len(getattr(C, "AXES", ()) or ()) or None
    shape_ok = isinstance(lv, dict) and all(
        isinstance(lv.get(k), list) and (n_axes is None or len(lv[k]) == n_axes)
        for k in ("values", "valid", "z"))
    budget_ms = getattr(C, "LIVE_BUDGET_MS", None) or C.HOP_S * 1000
    fast = med_ms <= budget_ms
    report(OK if (shape_ok and fast) else WARN,
           f"live(): {med_ms:.1f} ms per {C.WIN_S:g}s window (budget {budget_ms:g} ms)"
           + ("" if shape_ok else f" - unexpected shape {str(lv)[:80]}"))


def finish():
    print()
    if problems:
        print(f"VERDICT: NOT READY - {len(problems)} blocking problem(s):")
        for p in problems:
            print(f"  - {p}")
        return 1
    if caveats:
        print(f"VERDICT: READY - but {len(caveats)} thing(s) to fix before the demo:")
        for c in caveats:
            print(f"  - {c}")
        return 0
    print("VERDICT: READY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Checks for the synthetic examples (tools/make_examples.py).

usage (repo root에서):  python tests/test_examples.py [--keep]        exit code 0 = all checks passed

데모 세트와 selftest 세트(다른 seed)를 임시 폴더에 실제 명령줄로 만든 뒤 확인한다:
형식(48 kHz mono 16-bit, 길이) · 레벨(정상 peak -6 dBFS 근처, clipping 없음, 방 소음 약 21 dB 아래) · 결정성(같은 seed = 같은 바이트) ·
조용한 머리와 시작 trigger 여유 · rpm 계단이 manifest 의 시각에 실제로 있는지 · 불량마다 의도한 물리 성질 · manifest · --verify.
manifest 에서는 소리 종류(kind) · 조용한 머리 여부(quiet_head — 화면이 '고르자마자 시작'을 정할 때 읽는다) · 어떤 예시 · 묶음에도
표시(stored)가 달리지 않는 것까지 본다.
측정은 여기서 따로 짠 단순 numpy 로 한다(app/engine 이나 생성기 함수를 쓰지 않는다 — 독립 확인).
출력은 영어, 확인 하나에 한 줄.
"""
import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "make_examples.py"


def _load_config():
    """app/config.py 를 파일로 읽는다(sys.path 를 건드리지 않음). config 는 상대 import 가 없다."""
    spec = importlib.util.spec_from_file_location("motor_demo_config_for_tests", REPO / "app" / "config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


C = _load_config()
SR = int(C.SR)
MOTOR_S = float(C.REC_PRE_S) + float(C.REC_S)     # 13.0 s
NOISE_S = float(C.NOISE_S)                        # 10.0 s
IDS = (["room_noise"] + [f"normal_{i:02d}" for i in range(1, 9)]
       + ["fault_tick", "fault_tone", "fault_hiss", "fault_loud", "fault_faint"])
FAULTS = ("fault_tick", "fault_tone", "fault_hiss", "fault_loud", "fault_faint")
CLAIM_WORDS = ("detect", "accura", "precision", "recall", "false alarm", "catch", "guarantee", "always", "%")
# 소리 종류 코드(manifest kind) — 화면의 짧은 설명이 이 코드를 읽는다. fault_loud 는 '큰 소리'(loud)다.
KINDS = {"room_noise": "room", **{f"normal_{k:02d}": "normal" for k in range(1, 9)},
         "fault_tick": "tick", "fault_tone": "tone", "fault_hiss": "hiss", "fault_loud": "loud", "fault_faint": "faint"}
NO_HEAD = {"normal_05", "normal_08"}              # 조용한 머리 없이 모터와 함께 시작하는 예시(quiet_head = false)


class Report:
    def __init__(self):
        self.n, self.failed = 0, []

    def check(self, ok, name, detail=""):
        self.n += 1
        if not ok:
            self.failed.append(name)
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  - {detail}" if detail else ""), flush=True)
        return ok


# ── 단순 측정 (생성기와 독립) ──────────────────────────────────────
def read_wav(path):
    with wave.open(str(path), "rb") as w:
        info = (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes())
        data = w.readframes(info[3])
    x = np.frombuffer(data, dtype="<i2").astype(np.float64) / 32768.0
    return x, info


def a_weight(f):
    f2 = np.asarray(f, dtype=np.float64) ** 2
    ra = (12194.0 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2))
                                      * (f2 + 12194.0 ** 2))
    return (ra * 10 ** 0.1) ** 2


def power_spectrum(x):
    n = len(x)
    p = np.abs(np.fft.rfft(x)) ** 2 / n ** 2
    p[1:] *= 2
    if n % 2 == 0:
        p[-1] /= 2
    return p, np.fft.rfftfreq(n, 1.0 / SR)


def lev_a(x):
    p, f = power_spectrum(x)
    return 10 * np.log10(np.sum(p * a_weight(f)) + 1e-30)


def band_db(x, lo, hi):
    p, f = power_spectrum(x)
    return 10 * np.log10(np.sum(p[(f >= lo) & (f < hi)]) + 1e-30)


def seg(x, start_s, a, b):
    return x[max(0, int(round((start_s + a) * SR))):int(round((start_s + b) * SR))]


def a_filter(x):
    """A-weighting applied in the frequency domain (whole signal)."""
    X = np.fft.rfft(x) * np.sqrt(a_weight(np.fft.rfftfreq(len(x), 1.0 / SR)))
    return np.fft.irfft(X, len(x))


def frame_db(x, frame_s=0.01):
    g = int(round(frame_s * SR))
    m = len(x) // g
    return 10 * np.log10(np.mean(x[:m * g].reshape(m, g) ** 2, axis=1) + 1e-30)


def crest_db(x, start_s):
    """1–12 kHz, 2.5 ms frame 에너지의 p99 / median (dB), 1 s 구간마다 -> 2..11번째 구간의 중앙값."""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / SR)
    X[(f < 1000) | (f > 12000)] = 0
    y = np.fft.irfft(X, len(x))
    g = int(round(0.0025 * SR))
    vals = []
    for s in range(1, 11):
        z = seg(y, start_s, s, s + 1)
        e = np.sum(z[: len(z) // g * g].reshape(-1, g) ** 2, axis=1)
        vals.append(10 * np.log10(np.percentile(e, 99) / np.median(e)))
    return float(np.median(vals))


def band_table(x, start_s, n_bands=30):
    """초마다(2..11번째 초) 50 Hz–12 kHz log 30대역 level(dB) — 정상 범위 비교용."""
    edges = np.geomspace(50.0, 12000.0, n_bands + 1)
    rows = []
    for s in range(1, 11):
        z = seg(x, start_s, s, s + 1) * np.hanning(SR)
        p, f = power_spectrum(z)
        idx = np.searchsorted(edges, f) - 1
        ok = (idx >= 0) & (idx < n_bands)
        rows.append(10 * np.log10(np.bincount(idx[ok], weights=p[ok], minlength=n_bands) + 1e-30))
    return np.array(rows)


def line_at(x, a, b, f0, tol):
    """구간 [a, b) s 의 스펙트럼에서 f0 ± tol 안의 봉우리: (주파수, 봉우리 - 주변 중앙값 dB)."""
    z = x[int(a * SR):int(b * SR)]
    nf = 1 << 17
    P = np.abs(np.fft.rfft(z * np.hanning(len(z)), nf)) ** 2
    f = np.fft.rfftfreq(nf, 1.0 / SR)
    sel = (f > f0 * (1 - tol)) & (f < f0 * (1 + tol))
    i = np.nonzero(sel)[0][np.argmax(P[sel])]
    around = (f > f0 * 0.90) & (f < f0 * 1.10) & (np.abs(f - f[i]) > f0 * 0.02)
    return float(f[i]), float(10 * np.log10(P[i] / np.median(P[around])))


def narrow_db(x, a, b, f0, rel):
    z = x[int(a * SR):int(b * SR)]
    p, f = power_spectrum(z * np.hanning(len(z)))
    return 10 * np.log10(np.sum(p[np.abs(f - f0) <= rel * f0]) + 1e-30)


# ── 세트 하나 확인 ────────────────────────────────────────────────
def check_manifest(rep, d, tag):
    raw = (d / "examples.json").read_text(encoding="utf-8")

    def no_const(v):
        raise ValueError(f"non-finite number {v}")

    try:
        man = json.loads(raw, parse_constant=no_const)
    except Exception as e:
        rep.check(False, f"{tag} manifest parses", f"{type(e).__name__}: {e}")
        return None
    items = {it.get("id"): it for it in man.get("items", [])}
    rep.check(list(items) == IDS, f"{tag} manifest ids", f"{len(items)} items")
    need = ("id", "file", "role", "label", "stored", "seed", "note", "kind", "dur_s", "quiet_head")
    missing = [f"{i}:{k}" for i, it in items.items() for k in need if k not in it]
    rep.check(not missing and man.get("sr") == SR and man.get("generator") == "make_examples",
              f"{tag} manifest fields", "missing " + ", ".join(missing) if missing else f"sr {man.get('sr')}")
    files_ok = all(it["file"] == f"{i}.wav" and (d / it["file"]).is_file() for i, it in items.items())
    leaks = [s for s in ("/home", "/tmp", "/data", "/mnt", "/Users", ":\\", "..") if s in raw]
    rep.check(files_ok and not leaks, f"{tag} manifest files are plain names, no absolute paths",
              "leaks: " + ", ".join(leaks) if leaks else "")
    roles = all(it["role"] == ("noise" if i == "room_noise" else "normal" if i.startswith("normal") else "fault")
                for i, it in items.items())
    # stored 는 칸만 남아 있다 — 어떤 예시에도 표시를 달지 않는다(값이 false 그 자체여야 한다)
    marked = sorted(i for i, it in items.items() if it["stored"] is not False)
    rep.check(roles and not marked, f"{tag} roles; no example is marked stored (the field stays, always false)",
              f"marked = {marked}")
    kinds = {i: it.get("kind") for i, it in items.items()}
    rep.check(kinds == KINDS, f"{tag} sound kinds (fault_loud is the louder motor: kind 'loud')",
              ", ".join(f"{i}={k}" for i, k in kinds.items() if KINDS.get(i) != k))
    # quiet_head: 모터 녹음은 true · false, 방 소음은 null. false 인 파일은 화면이 파일 처음부터 담는다(자동 시작이 안 걸린다)
    qh = {i: it.get("quiet_head") for i, it in items.items()}
    qh_ok = (qh.get("room_noise") is None and all(isinstance(v, bool) for i, v in qh.items() if i != "room_noise")
             and {i for i, v in qh.items() if v is False} == NO_HEAD)
    rep.check(qh_ok, f"{tag} quiet_head: true/false for every motor run, false only for {sorted(NO_HEAD)}",
              f"no quiet head = {sorted(i for i, v in qh.items() if v is False)}")
    bad_notes = [i for i, it in items.items()
                 if not it["note"] or not it["note"].isascii() or any(w in it["note"].lower() for w in CLAIM_WORDS)]
    rep.check(not bad_notes, f"{tag} notes are plain English without performance claims",
              ", ".join(bad_notes))
    said = sorted(i for i, it in items.items() if "stored" in str(it.get("note", "")).lower()
                  or "stored" in json.dumps(it.get("defect")).lower())
    rep.check(not said, f"{tag} no note or defect entry describes a unit as stored", ", ".join(said))
    want_intent = {"fault_tick": ("out", "perc"), "fault_tone": ("out", "tone"), "fault_hiss": ("out", "sharp"),
                   "fault_loud": ("out", "loud"), "fault_faint": ("in", None)}
    intents_ok = all((items[i]["intent"]["range"], items[i]["intent"]["axis"]) == v for i, v in want_intent.items())
    intents_ok &= all(items[f"normal_{k:02d}"]["intent"]["range"] == "in" for k in range(1, 9))
    rep.check(intents_ok, f"{tag} intents (what each example was built to show)")
    pre = man.get("presets", {})

    def ids(p, key):
        return [(e["id"], e["label"]) for e in pre.get(p, {}).get(key, [])]

    normals6 = [(f"normal_{k:02d}", f"N{k}") for k in range(1, 7)]
    s1f = pre.get("s1f", {}).get("faults", [])
    s2 = pre.get("s2", {}).get("faults", [])
    ok = (ids("s1n", "normals") == normals6 and not ids("s1n", "faults") and pre["s1n"]["noise"] == "room_noise"
          and not ids("s1f", "normals") and sorted(e["id"] for e in s1f) == sorted(FAULTS)
          and [e["label"] for e in s1f] == ["F1", "F2", "F3", "F4", "F5"]
          and ids("s2", "normals") == normals6
          and sorted(e["id"] for e in s2) == sorted(["fault_tick", "fault_tone", "fault_loud", "fault_faint"])
          and [e["label"] for e in s2] == ["F1", "F2", "F3", "F4"] and s2[-1]["id"] == "fault_faint"
          and "clear" in pre)
    rep.check(ok, f"{tag} presets (s1n: N1-N6, s1f: F1-F5, s2: N1-N6 + F1-F4, faint = F4)")
    # 묶음은 id 와 이름만 적는다 — 녹음에 표시를 다는 칸이 어디에도 없다
    with_mark = sorted(f"{name}:{e.get('id')}" for name, p in pre.items() if isinstance(p, dict)
                       for key in ("normals", "faults") for e in (p.get(key) or [])
                       if isinstance(e, dict) and "stored" in e)
    rep.check(not with_mark, f"{tag} presets mark nothing stored (entries carry id and label only)",
              ", ".join(with_mark))
    rep.check(man.get("test_inputs") == ["normal_07", "normal_08", *FAULTS], f"{tag} test inputs")
    return man


def check_set(rep, d, tag):
    man = check_manifest(rep, d, tag)
    if man is None:
        return
    items = {it["id"]: it for it in man["items"]}
    audio, fmt_bad = {}, []
    for i in IDS:
        try:
            x, (sr, ch, sw, nfr) = read_wav(d / f"{i}.wav")
        except Exception as e:
            fmt_bad.append(f"{i}: unreadable ({type(e).__name__})")
            continue
        want = NOISE_S if i == "room_noise" else MOTOR_S
        if (sr, ch, sw) != (SR, 1, 2) or nfr != int(round(want * SR)) or abs(items[i]["dur_s"] - want) > 1e-6:
            fmt_bad.append(f"{i}: {sr} Hz {ch} ch {8 * sw}-bit {nfr / max(sr, 1):.3f} s")
        audio[i] = x
    try:
        import soundfile
        sub = {soundfile.info(str(d / f"{i}.wav")).subtype for i in IDS}
        fmt_bad += [] if sub == {"PCM_16"} else [f"soundfile subtype {sub}"]
    except ImportError:
        pass
    rep.check(not fmt_bad, f"{tag} format: {SR} Hz mono 16-bit, motor {MOTOR_S:.1f} s, room {NOISE_S:.1f} s",
              "; ".join(fmt_bad))
    if fmt_bad:
        return
    normals = [f"normal_{k:02d}" for k in range(1, 9)]
    on = {i: items[i]["onset_s"] for i in IDS if i != "room_noise"}

    # 레벨
    peaks = {i: 20 * np.log10(np.max(np.abs(audio[i]))) for i in IDS}
    med_peak = float(np.median([peaks[i] for i in normals]))
    top = max(peaks.values())
    rep.check(-7.5 <= med_peak <= -5.5 and top <= -0.9 and (med_peak >= -6.3 or top >= -1.3),
              f"{tag} levels: normal peaks around -6 dBFS, one set gain, headroom kept",
              f"normal median peak {med_peak:.1f} dBFS (range {min(peaks[i] for i in normals):.1f} to "
              f"{max(peaks[i] for i in normals):.1f}), loudest file {top:.1f} dBFS")
    clips = {i: int(np.sum(np.abs(audio[i]) >= 0.999)) for i in IDS}
    rep.check(sum(clips.values()) == 0, f"{tag} no clipping (|x| >= 0.999)", str({k: v for k, v in clips.items() if v}))
    A = {i: lev_a(seg(audio[i], on[i], 1.0, 11.0)) for i in on}
    med_a = float(np.median([A[i] for i in normals]))
    room_a = lev_a(audio["room_noise"])
    spread = max(A[i] for i in normals) - min(A[i] for i in normals)
    rep.check(18.0 <= med_a - room_a <= 24.0 and 0.2 <= spread <= 3.0,
              f"{tag} levels: motor about 21 dB above the room, small unit-to-unit spread",
              f"normal A {med_a:.1f} dB, room A {room_a:.1f} dB (gap {med_a - room_a:.1f}), normal spread {spread:.2f} dB")

    # 조용한 머리 · 시작 trigger 여유 (10 ms frame; 가중 없음과 A-weighted 둘 다, 방 소음 파일의 frame 중앙값 기준)
    #   ENGINE_v1 §1: 방 소음 +6 dB 미만이 0.2 s 이어진 뒤 +10 dB 를 50 ms 넘는 곳이 모터 시작.
    #   방 소음 level = 방 소음 파일 전체의 rms(평균 power). 10 ms frame 은 그 둘레로 몇 dB 씩 출렁인다.
    head_bad, heads, margins = [], [], []
    for weight in (False, True):
        r = a_filter(audio["room_noise"]) if weight else audio["room_noise"]
        room_f = float(10 * np.log10(np.mean(r ** 2)))
        for i in on:
            fd = frame_db(a_filter(audio[i]) if weight else audio[i])
            k0 = int(round(on[i] / 0.01))
            w = "A" if weight else "flat"
            if items[i]["quiet_head"]:
                quiet = fd[max(0, k0 - 22):k0 - 2]
                if k0 < 25 or quiet.max() > room_f + 6.0:
                    head_bad.append(f"{i}: {w} head not quiet for 0.2 s ({quiet.max() - room_f:+.1f} dB)")
                start = fd[k0 + 1:k0 + 6]
            else:
                start = fd[0:5]
                if on[i] != 0.0:
                    head_bad.append(f"{i}: no-head file with onset {on[i]}")
            margins.append(start.min() - room_f)
            if start.min() <= room_f + 10.0:
                head_bad.append(f"{i}: {w} start only {start.min() - room_f:+.1f} dB over the room")
    for i in on:
        if items[i]["quiet_head"]:
            heads.append(lev_a(seg(audio[i], 0.0, 0.02, on[i] - 0.05)) - room_a)
    n_headless = sum(1 for i in on if not items[i]["quiet_head"])
    rep.check(not head_bad and 1 <= n_headless <= 2 and max(abs(h) for h in heads) <= 2.0,
              f"{tag} quiet heads at room level, motor start >= room +10 dB for 50 ms, 1-2 files without a head",
              "; ".join(head_bad) or f"{n_headless} without a head, head vs room {min(heads):+.1f} to {max(heads):+.1f} dB, "
                                     f"start margin >= {min(margins):+.1f} dB")

    # rpm 계단: manifest 의 시각 · rpm 이 실제 소리(24차 줄)에 있는가
    prog = man["program"]
    dw = np.array(prog["dwell_s"])
    stair_bad = []
    for i in on:
        st, rpm = np.array(items[i]["steps_s"]), np.array(items[i]["rpm"])
        if len(st) != 11 or not np.all(np.diff(rpm) > 0) or not np.all(np.diff(st)[:-1] > 0.85):
            stair_bad.append(f"{i}: manifest steps")
            continue
        hits = 0
        for k in range(11):
            a = on[i] + st[k] + 0.25
            b = (on[i] + st[k + 1] - 0.05) if k < 10 else (MOTOR_S - 0.05)
            if b - a < 0.25:
                continue
            f24 = 24 * rpm[k] / 60.0
            fpk, snr = line_at(audio[i], a, b, f24, 0.025)
            hits += abs(fpk / f24 - 1) < 0.006 and snr > 15.0
        if hits < 10:
            stair_bad.append(f"{i}: {hits}/11 steps found")
    offgrid = [abs(v - round(v)) >= 0.1 for v in np.array(items["normal_01"]["steps_s"][1:])]
    leads = [items[i]["lead_s"] for i in on]
    rep.check(not stair_bad and np.all((dw >= 0.9) & (dw <= 1.3)) and sum(offgrid) >= 6 and max(leads) - min(leads) > 0.15,
              f"{tag} rpm staircase: 11 rising steps at the manifest times, dwell 0.9-1.3 s off the 1 s grid",
              "; ".join(stair_bad) or f"dwell {dw.min():.2f}-{dw.max():.2f} s, {sum(offgrid)}/10 boundaries off-grid, "
                                      f"start-to-stairs {min(leads):.2f}-{max(leads):.2f} s")

    # 불량마다 의도한 물리 성질
    cr = {i: crest_db(audio[i], on[i]) for i in on}
    cr_max = max(cr[i] for i in normals)
    cr_med = float(np.median([cr[i] for i in normals]))
    rep.check(cr["fault_tick"] - cr_max >= 2.0 and abs(A["fault_tick"] - med_a) <= 0.5,
              f"{tag} fault_tick: 1-12 kHz crest rises, A-weighted level within 0.5 dB of the normals",
              f"crest {cr['fault_tick']:.2f} dB vs normals {min(cr[i] for i in normals):.2f}-{cr_max:.2f}, "
              f"level {A['fault_tick'] - med_a:+.2f} dB")

    t = items["fault_tone"]
    order = t["defect"]["order"]
    excess = []
    for k in range(11):
        st = t["steps_s"]
        a = on["fault_tone"] + st[k] + 0.25
        b = (on["fault_tone"] + st[k + 1] - 0.05) if k < 10 else (MOTOR_S - 0.05)
        if b - a < 0.25:
            continue
        f0 = order * t["rpm"][k] / 60.0
        ref = np.median([narrow_db(audio[i], on[i] + items[i]["steps_s"][k] + 0.25,
                                   on[i] + items[i]["steps_s"][k] + 0.25 + (b - a), f0, 0.015) for i in normals])
        excess.append(narrow_db(audio["fault_tone"], a, b, f0, 0.015) - ref)
    excess = np.array(excess)
    rep.check(abs(order - round(order)) >= 0.2 and np.sum(excess >= 10.0) >= len(excess) - 1,
              f"{tag} fault_tone: steady tone at a non-integer order ({order}x rotation), climbing with each step",
              f"narrowband excess over the normals {excess.min():.1f}-{excess.max():.1f} dB in {len(excess)} steps")

    def per_second(x, s0, lo, hi):
        return np.array([band_db(seg(x, s0, s, s + 1), lo, hi) for s in range(11)])

    lo_hz, hi_hz = items["fault_hiss"]["defect"]["band_hz"]
    hb = per_second(audio["fault_hiss"], on["fault_hiss"], lo_hz, hi_hz) - np.median(
        [per_second(audio[i], on[i], lo_hz, hi_hz) for i in normals], axis=0)
    ob = per_second(audio["fault_hiss"], on["fault_hiss"], 50, 2500) - np.median(
        [per_second(audio[i], on[i], 50, 2500) for i in normals], axis=0)
    before, after = hb[1:3].mean(), hb[4:].mean()          # 2–3번째 초 / 5–11번째 초
    rep.check(4.5 <= after - before <= 7.5 and hb[3] - before >= 4.0 and hb[2] - before <= 1.5
              and abs(ob[4:].mean() - ob[1:3].mean()) <= 1.0,
              f"{tag} fault_hiss: 3-7 kHz about +6 dB from the 4th second, other bands unchanged",
              f"3-7 kHz {after - before:+.2f} dB (4th s {hb[3] - before:+.1f}, 3rd s {hb[2] - before:+.1f}), "
              f"50-2500 Hz {ob[4:].mean() - ob[1:3].mean():+.2f} dB")

    rep.check(3.5 <= A["fault_loud"] - med_a <= 4.5 and cr["fault_loud"] - cr_med >= 1.0,
              f"{tag} fault_loud (the louder motor): about +4 dB overall with impacts",
              f"level {A['fault_loud'] - med_a:+.2f} dB, crest {cr['fault_loud'] - cr_med:+.2f} dB over the normal median")

    tabs = {i: band_table(audio[i], on[i]) for i in normals + ["fault_faint"]}
    stack = np.array([tabs[i] for i in normals])
    lo_t, hi_t = stack.min(0) - 1.5, stack.max(0) + 1.5
    inside = float(np.mean((tabs["fault_faint"] >= lo_t) & (tabs["fault_faint"] <= hi_t)))
    a_min, a_max = min(A[i] for i in normals), max(A[i] for i in normals)
    rep.check(cr["fault_faint"] <= cr_max + 0.5 and a_min - 0.5 <= A["fault_faint"] <= a_max + 0.5 and inside >= 0.9,
              f"{tag} fault_faint: stays within the normal spread",
              f"crest {cr['fault_faint']:.2f} dB (normal max {cr_max:.2f}), level {A['fault_faint'] - med_a:+.2f} dB, "
              f"{100 * inside:.0f} % of band cells inside the normal range +-1.5 dB")


def run_tool(args):
    t0 = time.monotonic()
    p = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, timeout=300)
    return p, time.monotonic() - t0


def main():
    ap = argparse.ArgumentParser(description="Check the synthetic motor examples (generates them into a temp folder).")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder and print its path")
    a = ap.parse_args()
    rep = Report()
    tmp = Path(tempfile.mkdtemp(prefix="motor_examples_test_"))
    try:
        demo, demo2, selft = tmp / "demo", tmp / "demo_again", tmp / "selftest"
        jobs = {"demo": ["--out", str(demo), "--quiet"], "demo_again": ["--out", str(demo2), "--quiet"],
                "selftest": ["--selftest-set", "--out", str(selft), "--quiet"]}
        t0 = time.monotonic()
        procs = {k: subprocess.Popen([sys.executable, str(TOOL), *v], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True) for k, v in jobs.items()}
        outs = {k: p.communicate(timeout=300)[0] for k, p in procs.items()}
        wall = time.monotonic() - t0
        for k, p in procs.items():
            rep.check(p.returncode == 0, f"generate {k} set", outs[k].strip().splitlines()[-1] if outs[k].strip() else "")
        if rep.failed:
            for k in outs:
                print(outs[k])
            raise SystemExit(1)
        _, single = run_tool(["--out", str(tmp / "timed"), "--quiet"])
        rep.check(single < 20.0, "one set generates in under 20 s", f"{single:.1f} s alone, {wall:.1f} s for 3 sets in parallel")

        def digest(d):
            return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(d.iterdir())}

        da, db, ds = digest(demo), digest(demo2), digest(selft)
        rep.check(da == db and len(da) == 15, "deterministic: same seed gives identical files", f"{len(da)} files compared")
        man_a = json.loads((demo / "examples.json").read_text())
        man_s = json.loads((selft / "examples.json").read_text())
        rep.check(man_a["seed"] != man_s["seed"] and da["normal_01.wav"] != ds["normal_01.wav"]
                  and man_a["program"]["dwell_s"] != man_s["program"]["dwell_s"],
                  "selftest set uses another seed (different audio and step timing)",
                  f"seeds {man_a['seed']} / {man_s['seed']}")

        check_set(rep, demo, "demo")
        check_set(rep, selft, "selftest")

        p, _ = run_tool(["--verify", "--out", str(demo)])
        rep.check(p.returncode == 0, "--verify accepts a good set", p.stdout.strip().splitlines()[-1])
        broken = tmp / "broken"
        shutil.copytree(demo, broken)
        (broken / "fault_tone.wav").unlink()
        raw = (broken / "normal_01.wav").read_bytes()
        (broken / "normal_01.wav").write_bytes(raw[: len(raw) // 2])
        p, _ = run_tool(["--verify", "--out", str(broken)])
        rep.check(p.returncode == 1 and "fault_tone.wav" in p.stdout and "normal_01.wav" in p.stdout,
                  "--verify reports a damaged set without crashing", " | ".join(p.stdout.strip().splitlines()[:2]))
        (broken / "examples.json").write_text("{not json")
        p, _ = run_tool(["--verify", "--out", str(broken)])
        rep.check(p.returncode == 1 and "Traceback" not in p.stdout + p.stderr, "--verify handles a broken manifest",
                  p.stdout.strip().splitlines()[0] if p.stdout.strip() else "")
    finally:
        if a.keep:
            print(f"kept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    ok = not rep.failed
    print(f"EXAMPLES TEST {'PASS' if ok else 'FAIL'} ({rep.n} checks" + ("" if ok else f", {len(rep.failed)} failed") + ")")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

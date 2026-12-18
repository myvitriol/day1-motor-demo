"""Checks for the synthetic examples (tools/make_examples.py).

usage (repo root에서):  python tests/test_examples.py [--keep]        exit code 0 = all checks passed

데모 세트와 selftest 세트(다른 seed)를 임시 폴더에 실제 명령줄로 만든 뒤 확인한다:
형식(48 kHz mono 16-bit, 길이) · 레벨(정상 peak -6 dBFS 근처, clipping 없음, 방 소음 약 21 dB 아래) · 결정성(같은 seed = 같은 바이트) ·
모터가 이미 도는 채로 시작하고 끝나는지(조용한 머리 · 기동 없음, 20 ms fade) · 10초 단위마다 앞 1/3 과 뒤 1/3 의 회전수 · 크기가
그대로인지(출렁임 예시 포함) · 변화마다 의도한 물리 성질 · 같은 모터의 두 녹음이 다른 개체보다 가까운지 · manifest · 묶음 ·
--verify · 옛 세트 파일 정리.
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


SR = int(_load_config().SR)
CHANGES = ("tick", "tone", "hiss", "loud", "wobble", "faint")
S_TAKES = ["motorA_ref", "motorA_later"]                       # 장면 S: 같은 모터의 두 녹음
S_FAULTS = [f"motorA_{k}" for k in CHANGES]                    #          같은 모터에 변화 하나
NORMALS = [f"normal_{i:02d}" for i in range(1, 9)]             # 장면 M: 같은 모델 여덟 대
M_FAULTS = [f"fault_{k}" for k in CHANGES]                     #          불량이 있는 다른 개체
IDS = ["room_noise"] + S_TAKES + S_FAULTS + NORMALS + M_FAULTS
MOTORS = IDS[1:]
DUR = {"room_noise": 10.0, "motorA_ref": 60.0}                 # 그 밖은 모두 30 s
TAKE_S = 30.0
FIELDS = ("id", "file", "role", "kind", "scene", "motor", "use", "label", "seed", "dur_s", "rpm", "defect", "intent",
          "note")
GONE = ("stored", "quiet_head", "onset_s", "lead_s", "steps_s")   # v1 의 칸 — 계단 · 조용한 머리 · 보관 표시는 없어졌다
CLAIM_WORDS = ("detect", "accura", "precision", "recall", "false alarm", "catch", "guarantee", "always", "%")
INTENT = {"normal": ("in", None), "tick": ("out", "perc"), "tone": ("out", "tone"), "hiss": ("out", "sharp"),
          "loud": ("out", "loud"), "wobble": (None, "wobble"), "faint": ("in", None)}
N6 = [(f"normal_{i:02d}", f"N{i}") for i in range(1, 7)]
PRESETS = {
    "base": ("room_noise", [("motorA_ref", "A")], []),
    "range": ("room_noise", N6, []),
    "faults": ("room_noise", [], [("fault_tone", "F1"), ("fault_tick", "F2"), ("fault_hiss", "F3"),
                                  ("fault_faint", "F4"), ("fault_loud", "F5")]),
    "range_samples": ("room_noise", N6, [("fault_tick", "F1"), ("fault_loud", "F2"), ("fault_tone", "F3"),
                                         ("fault_faint", "F4")]),
    "clear": (None, [], []),
}
TEST_INPUTS = ["motorA_later"] + S_FAULTS + ["normal_07", "normal_08"] + M_FAULTS
WIN_S, HOP_S = 10.0, 2.5                           # 엔진의 10초 단위 · 2.5초 간격
STEADY_F0_REL, STEADY_LEVEL_DB = 0.03, 3.0         # 엔진의 한계(spec §3) — 예시는 이보다 훨씬 안쪽이어야 한다
MAX_F0_REL, MAX_LEVEL_DB = 0.01, 1.5               # 여기서 요구하는 값: 한계의 1/3 · 1/2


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


def rms_db(x):
    return float(10 * np.log10(np.mean(np.asarray(x) ** 2) + 1e-30))


def dist(a, b):
    """band-spectrum distance: rms difference of two 30-band level vectors (dB)."""
    return float(np.sqrt(np.mean((np.asarray(a) - np.asarray(b)) ** 2)))


_GRID = {}                                                     # 길이별 rfft 주파수 격자와 A-weighting(파일끼리 함께 쓴다)


def _grid(n):
    if n not in _GRID:
        f = np.fft.rfftfreq(n, 1.0 / SR)
        _GRID[n] = (f, a_weight(f))
    return _GRID[n]


class Take:
    """파일 하나와, 여러 확인이 함께 쓰는 변환 몇 개(한 번만 계산)."""

    def __init__(self, x):
        self.x, self.n, self.dur = x, len(x), len(x) / SR
        self.X = np.fft.rfft(x)
        self.f, self.aw = _grid(self.n)
        self.p = np.abs(self.X) ** 2 / self.n ** 2             # one-sided power per bin (sums to mean square)
        self.p[1:] *= 2
        if self.n % 2 == 0:
            self.p[-1] /= 2
        self._xa = self._crest = self._rows = None

    def lev_a(self):
        """A-weighted level of the whole file (dB re full scale)."""
        return float(10 * np.log10(np.sum(self.p * self.aw) + 1e-30))

    def band_db(self, lo, hi):
        return float(10 * np.log10(np.sum(self.p[(self.f >= lo) & (self.f < hi)]) + 1e-30))

    def lev_a_span(self, t0, t1):
        """A-weighted level of [t0, t1) s (weighting applied in the frequency domain to the whole file)."""
        if self._xa is None:
            self._xa = np.fft.irfft(self.X * np.sqrt(self.aw), self.n)
        return rms_db(self._xa[int(round(t0 * SR)):int(round(t1 * SR))])

    def crest_rows(self):
        """1–12 kHz, 2.5 ms frame 에너지의 p99 / median (dB) — 온전한 1초마다 값 하나."""
        if self._crest is None:
            X = self.X.copy()
            X[(self.f < 1000) | (self.f > 12000)] = 0
            y = np.fft.irfft(X, self.n)
            g = int(round(0.0025 * SR))
            e = np.sum(y[: self.n // g * g].reshape(-1, g) ** 2, axis=1)
            per = SR // g
            e = e[: len(e) // per * per].reshape(-1, per)
            self._crest = 10 * np.log10(np.percentile(e, 99, axis=1) / np.median(e, axis=1))
        return self._crest

    def crest(self):
        return float(np.median(self.crest_rows()))

    def band_rows(self, n_bands=30):
        """온전한 1초마다 50 Hz–12 kHz log 30대역 level(dB), Hann 창 — [초, 30]."""
        if self._rows is None:
            edges = np.geomspace(50.0, 12000.0, n_bands + 1)
            idx = np.searchsorted(edges, np.fft.rfftfreq(SR, 1.0 / SR)) - 1
            ok = (idx >= 0) & (idx < n_bands)
            w = np.hanning(SR)
            rows = []
            for s in range(int(self.dur)):
                p = np.abs(np.fft.rfft(self.x[s * SR:(s + 1) * SR] * w)) ** 2
                rows.append(10 * np.log10(np.bincount(idx[ok], weights=p[ok], minlength=n_bands) / SR ** 2 + 1e-30))
            self._rows = np.array(rows)
        return self._rows

    def band_spec(self):
        """파일 전체의 대역 스펙트럼: 초별 level 의 중앙값 — [30]."""
        return np.median(self.band_rows(), axis=0)

    def blocks(self):
        """겹치지 않는 10초 단위마다 (대역 level 중앙값 [30], crest 중앙값)."""
        rows, cr = self.band_rows(), self.crest_rows()
        return [(np.median(rows[b * 10:(b + 1) * 10], axis=0), float(np.median(cr[b * 10:(b + 1) * 10])))
                for b in range(len(rows) // 10)]

    def band_thirds(self, lo, hi):
        """[lo, hi) Hz 대역의 level(dB)을 파일을 셋으로 나눠 따로 — 그 대역이 녹음 내내 그대로인지 본다."""
        y = np.fft.irfft(np.where((self.f >= lo) & (self.f < hi), self.X, 0), self.n)
        return [rms_db(v) for v in np.array_split(y, 3)]

    def narrow_db(self, f0, rel=0.015):
        """f0 ± rel 안의 power(dB) — 좁은 대역."""
        return float(10 * np.log10(np.sum(self.p[np.abs(self.f - f0) <= rel * f0]) + 1e-30))

    def line_speed(self, f_line, half_bw, fs_out=200.0, lp_hz=10.0):
        """줄 하나의 순간 주파수(Hz, fs_out 로 표본화, lp_hz 아래만).

        f_line ± half_bw 의 FFT bin 만 남겨 복소 baseband 로 옮기고, 위상의 기울기를 주파수로 읽는다.
        파일 양 끝 0.3 s 는 대역을 자른 탓에 울리므로 nan 으로 둔다.
        """
        k0, kb = int(round(f_line * self.dur)), int(round(half_bw * self.dur))
        m = int(round(fs_out * self.dur))
        Z = np.zeros(m, complex)
        Z[:kb + 1] = self.X[k0:k0 + kb + 1]
        Z[-kb:] = self.X[k0 - kb:k0]
        fi = np.gradient(np.unwrap(np.angle(np.fft.ifft(Z)))) * fs_out / (2 * np.pi)
        F = np.fft.rfft(fi - fi.mean())
        F[np.fft.rfftfreq(m, 1.0 / fs_out) > lp_hz] = 0
        out = k0 / self.dur + fi.mean() + np.fft.irfft(F, m)
        edge = int(0.3 * fs_out)
        out[:edge] = np.nan
        out[-edge:] = np.nan
        return out, fs_out

    def peak_hz(self, t0, t1, f0, rel=0.02):
        """[t0, t1) s 의 긴 FFT 에서 f0 ± rel 안의 가장 큰 봉우리 주파수 — 두 번째(다른 방식) 회전수 읽기."""
        z = self.x[int(round(t0 * SR)):int(round(t1 * SR))]
        nf = 1 << 20
        P = np.abs(np.fft.rfft(z * np.hanning(len(z)), nf))
        f = np.fft.rfftfreq(nf, 1.0 / SR)
        sel = np.nonzero(np.abs(f - f0) <= rel * f0)[0]
        return float(f[sel[np.argmax(P[sel])]])


def windows(dur):
    """10초 단위의 시작 시각들(엔진과 같은 식: n_win = floor((dur - 10) / 2.5) + 1)."""
    return [k * HOP_S for k in range(int(np.floor((dur - WIN_S) / HOP_S)) + 1)]


def steadiness(tk, f_inst, fs):
    """모든 10초 단위에서 앞 1/3 과 뒤 1/3 사이의 가장 큰 변화: (회전수 상대, A-weighted level dB)."""
    third, worst_f, worst_l = WIN_S / 3, 0.0, 0.0
    for t0 in windows(tk.dur):
        a = np.nanmean(f_inst[int(t0 * fs):int((t0 + third) * fs)])
        b = np.nanmean(f_inst[int((t0 + 2 * third) * fs):int((t0 + WIN_S) * fs)])
        worst_f = max(worst_f, abs(b - a) / (0.5 * (a + b)))
        worst_l = max(worst_l, abs(tk.lev_a_span(t0 + 2 * third, t0 + WIN_S) - tk.lev_a_span(t0, t0 + third)))
    return worst_f, worst_l


def wobble(f_inst, fs):
    """회전수 출렁임: 2 s 이동 평균을 뺀 회전수의 2.5–97.5 백분위 폭의 절반(%)과, 그 출렁임의 주된 빠르기(Hz)."""
    v = f_inst[np.isfinite(f_inst)]
    k = int(2.0 * fs) | 1
    slow = np.convolve(np.pad(v, k // 2, mode="edge"), np.ones(k) / k, mode="valid")
    r = ((v - slow) / np.mean(v))[k:-k]
    lo, hi = np.percentile(r, [2.5, 97.5])
    F = np.abs(np.fft.rfft(r * np.hanning(len(r))))
    return 50.0 * (hi - lo), float(np.fft.rfftfreq(len(r), 1.0 / fs)[np.argmax(F[1:]) + 1])


# ── manifest ──────────────────────────────────────────────────────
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
    rep.check(list(items) == IDS, f"{tag} manifest ids (room, scene S: motorA x 8, scene M: 8 normals + 6 faults)",
              f"{len(items)} items")
    if list(items) != IDS:
        return None
    missing = [f"{i}:{k}" for i, it in items.items() for k in FIELDS if k not in it]
    old = sorted({k for it in items.values() for k in GONE if k in it} | ({"program", "pre_s", "run_s"} & set(man)))
    rep.check(not missing and not old and (man.get("generator"), man.get("version"), man.get("sr"))
              == ("make_examples", 3, SR) and isinstance(man.get("seed"), int),
              f"{tag} manifest fields: generator make_examples version 3, every item field, none of the v1 staircase fields",
              ("missing " + ", ".join(missing) if missing else "")
              + (" left over " + ", ".join(old) if old else "") or f"sr {man.get('sr')}, seed {man.get('seed')}")
    if missing:
        return None
    files_ok = all(it["file"] == f"{i}.wav" and (d / it["file"]).is_file() for i, it in items.items())
    leaks = [s for s in ("/home", "/tmp", "/data", "/mnt", "/Users", ":\\", "..") if s in raw]
    rep.check(files_ok and not leaks, f"{tag} manifest files are plain names, no absolute paths",
              "leaks: " + ", ".join(leaks) if leaks else "")
    want_role = {i: "noise" if i == "room_noise" else "normal" if i in S_TAKES + NORMALS else "fault" for i in IDS}
    want_kind = {"room_noise": "room", **{i: "normal" for i in S_TAKES + NORMALS},
                 **{f"{p}_{k}": k for p in ("motorA", "fault") for k in CHANGES}}
    want_scene = {"room_noise": None, **{i: "S" for i in S_TAKES + S_FAULTS}, **{i: "M" for i in NORMALS + M_FAULTS}}
    bad = [i for i in IDS if (items[i]["role"], items[i]["kind"], items[i]["scene"])
           != (want_role[i], want_kind[i], want_scene[i])]
    rep.check(not bad, f"{tag} role (noise | normal | fault), kind and scene of every item", ", ".join(bad))
    motor = {i: items[i]["motor"] for i in IDS}
    m_ids = [motor[i] for i in NORMALS + M_FAULTS]
    rep.check(motor["room_noise"] is None and all(motor[i] == "motorA" for i in S_TAKES + S_FAULTS)
              and all(isinstance(v, str) and v and v != "motorA" for v in m_ids) and len(set(m_ids)) == len(m_ids),
              f"{tag} motor ids: every motorA_* file is 'motorA', each scene M file its own motor",
              f"{len(set(m_ids))} distinct scene M motors")
    use = {i: items[i]["use"] for i in IDS}
    want_use = {"room_noise": "room", "motorA_ref": "reference", "motorA_later": "test", **{i: "test" for i in S_FAULTS},
                **{i: "reference" for i in NORMALS[:6]}, **{i: "test" for i in NORMALS[6:]},
                **{i: "sample" for i in M_FAULTS}}
    labels = [items[i]["label"] for i in IDS]
    seeds_ok = all(isinstance(items[i]["seed"], list) and items[i]["seed"][0] == man["seed"] for i in IDS)
    rep.check(use == want_use and len(set(labels)) == len(labels) and all(isinstance(v, str) and v for v in labels)
              and seeds_ok and len({tuple(items[i]["seed"]) for i in IDS}) == len(IDS),
              f"{tag} use, labels (all different) and per-item random streams",
              ", ".join(i for i in IDS if use[i] != want_use[i]))
    rpm = {i: items[i]["rpm"] for i in IDS}
    model_rpm = float(man.get("model", {}).get("rpm", 0.0))
    rpm_ok = (rpm["room_noise"] is None and all(isinstance(rpm[i], (int, float)) for i in MOTORS)
              and 1500.0 <= model_rpm <= 3000.0)
    if rpm_ok:
        a = np.array([rpm[i] for i in S_TAKES + S_FAULTS])
        m = np.array([rpm[i] for i in NORMALS + M_FAULTS])
        n8 = np.array([rpm[i] for i in NORMALS])
        rpm_ok = (np.ptp(a) / a.mean() <= 0.005 and np.all(np.abs(m / model_rpm - 1) <= 0.017)
                  and abs(a.mean() / model_rpm - 1) <= 0.017 and np.ptp(n8) / model_rpm >= 0.003)
    rep.check(rpm_ok, f"{tag} rpm: one constant speed per take (25-50 Hz rotation), motorA the same in all its takes, "
                      f"units within about 1.5 % of the model",
              f"model {model_rpm:.0f} rpm, motorA {min(rpm[i] for i in S_TAKES + S_FAULTS):.1f}-"
              f"{max(rpm[i] for i in S_TAKES + S_FAULTS):.1f}, normals {min(rpm[i] for i in NORMALS):.1f}-"
              f"{max(rpm[i] for i in NORMALS):.1f}" if rpm_ok else str(rpm))
    bad_notes = [i for i, it in items.items()
                 if not it["note"] or not it["note"].isascii() or any(w in it["note"].lower() for w in CLAIM_WORDS)]
    rep.check(not bad_notes, f"{tag} notes are plain English without performance claims", ", ".join(bad_notes))
    said = sorted(i for i, it in items.items() if any(w in (str(it["note"]) + json.dumps(it["defect"])).lower()
                                                      for w in ("stored", "stair", "step", "spin")))
    rep.check(not said, f"{tag} no note or defect entry speaks of stored units, speed steps or a spin-up",
              ", ".join(said))
    bad = [i for i in MOTORS if not isinstance(items[i]["intent"], dict)
           or (items[i]["intent"].get("range"), items[i]["intent"].get("axis")) != INTENT[items[i]["kind"]]
           or not isinstance(items[i]["intent"].get("also"), list)]
    rep.check(not bad and items["room_noise"]["intent"] is None,
              f"{tag} intents (what each example was built to show; faint and the second take are 'in')",
              ", ".join(bad))
    defect_ok = (all(items[i]["defect"] is None for i in ["room_noise"] + S_TAKES + NORMALS)
                 and all(isinstance(items[i]["defect"], dict) and items[i]["defect"].get("type") for i in S_FAULTS + M_FAULTS))
    rep.check(defect_ok, f"{tag} defect entries: none for room and unchanged motors, one for every change")
    pre = man.get("presets", {})

    def ids(p, key):
        return [(e["id"], e["label"]) for e in pre.get(p, {}).get(key, [])]

    got = {p: (pre.get(p, {}).get("noise"), ids(p, "normals"), ids(p, "faults")) for p in PRESETS}
    extra = sorted(f"{name}:{e.get('id')}" for name, p in pre.items() if isinstance(p, dict)
                   for key in ("normals", "faults") for e in (p.get(key) or [])
                   if not isinstance(e, dict) or set(e) != {"id", "label"})
    rep.check(got == PRESETS and sorted(pre) == sorted(PRESETS) and not extra,
              f"{tag} presets: base (motorA_ref), range (N1-N6), faults (F1-F5), range_samples (N1-N6 + F1-F4), clear; "
              f"entries carry id and label only",
              ", ".join([p for p in PRESETS if got[p] != PRESETS[p]] + extra))
    rep.check(man.get("test_inputs") == TEST_INPUTS,
              f"{tag} test inputs: motorA_later + the six motorA changes, normal_07/08 + the six fault units")
    return man


# ── 세트 하나 확인 ────────────────────────────────────────────────
def measure(tk, item, tone_hz, hiss_band):
    """파일 하나에서 뒤의 확인들이 쓰는 숫자를 모두 뽑는다(큰 배열은 여기서 끝난다 — 한 번에 파일 하나만 메모리에 둔다)."""
    x = tk.x
    k1, k20 = int(0.001 * SR), int(0.020 * SR)
    m = {"peak": float(20 * np.log10(np.max(np.abs(x)))), "clips": int(np.sum(np.abs(x) >= 0.999)), "A": tk.lev_a(),
         # 처음 · 끝 1 ms 가 그 바로 안쪽(20–40 ms)보다 얼마나 작은가(dB), 첫 샘플
         "fade": (rms_db(x[k20:2 * k20]) - rms_db(x[:k1]), rms_db(x[-2 * k20:-k20]) - rms_db(x[-k1:]), abs(float(x[0])))}
    if item["rpm"] is None:
        return m
    fr = item["rpm"] / 60.0
    fi = tk.line_speed(24 * fr, 0.49 * fr)                     # 24차 줄(전기 차수 가운데 가장 큰 줄)로 회전수를 읽는다
    m["wf"], m["wl"] = steadiness(tk, *fi)
    m["wob"] = wobble(*fi)
    m["edge"] = (tk.lev_a_span(0.05, 0.55) - m["A"], tk.lev_a_span(tk.dur - 0.55, tk.dur - 0.05) - m["A"])
    m["crest"], m["rows"], m["spec"], m["blocks"] = tk.crest(), tk.band_rows(), tk.band_spec(), tk.blocks()
    m["hiss"], m["low"] = tk.band_db(*hiss_band), tk.band_db(50.0, 2500.0)
    m["narrow"] = {f0: tk.narrow_db(f0) for f0 in tone_hz}
    if item["kind"] == "hiss":
        m["thirds"] = tk.band_thirds(*hiss_band)
    if item["kind"] == "wobble":
        # 두 번째 읽기: 앞 1/3 · 뒤 1/3 의 긴 FFT 에서 6차 줄 봉우리 — 출렁여도 평균 회전수는 그대로여야 한다
        third = WIN_S / 3
        m["pk"] = max(abs(tk.peak_hz(t0 + 2 * third, t0 + WIN_S, 6 * fr) - tk.peak_hz(t0, t0 + third, 6 * fr)) / (6 * fr)
                      for t0 in windows(tk.dur))
    return m


def check_set(rep, d, tag):
    man = check_manifest(rep, d, tag)
    if man is None:
        return
    items = {it["id"]: it for it in man["items"]}
    tone_f0 = {i: items[i]["defect"]["order"] * items[i]["rpm"] / 60.0 for i in ("motorA_tone", "fault_tone")}
    tone_hz = [h * f for f in tone_f0.values() for h in (1, 2)]
    hiss_band = tuple(items["motorA_hiss"]["defect"]["band_hz"])
    M, fmt_bad = {}, []
    for i in IDS:
        try:
            x, (sr, ch, sw, nfr) = read_wav(d / f"{i}.wav")
        except Exception as e:
            fmt_bad.append(f"{i}: unreadable ({type(e).__name__})")
            continue
        want = DUR.get(i, TAKE_S)
        if (sr, ch, sw) != (SR, 1, 2) or nfr != int(round(want * SR)) or abs(items[i]["dur_s"] - want) > 1e-6:
            fmt_bad.append(f"{i}: {sr} Hz {ch} ch {8 * sw}-bit {nfr / max(sr, 1):.3f} s")
            continue
        M[i] = measure(Take(x), items[i], tone_hz, hiss_band)
    try:
        import soundfile
        sub = {soundfile.info(str(d / f"{i}.wav")).subtype for i in IDS}
        fmt_bad += [] if sub == {"PCM_16"} else [f"soundfile subtype {sub}"]
    except ImportError:
        pass
    rep.check(not fmt_bad, f"{tag} format: {SR} Hz mono 16-bit; room 10 s, motorA_ref 60 s, every other take 30 s",
              "; ".join(fmt_bad))
    if fmt_bad:
        return
    all_normal = S_TAKES + NORMALS
    A = {i: M[i]["A"] for i in IDS}
    cr = {i: M[i]["crest"] for i in MOTORS}

    # 레벨
    peaks = {i: M[i]["peak"] for i in IDS}
    med_peak = float(np.median([peaks[i] for i in all_normal]))
    top = max(peaks.values())
    rep.check(-7.5 <= med_peak <= -5.5 and top <= -0.9 and (med_peak >= -6.3 or top >= -1.3),
              f"{tag} levels: normal peaks around -6 dBFS, one set gain, headroom kept",
              f"normal median peak {med_peak:.1f} dBFS (range {min(peaks[i] for i in all_normal):.1f} to "
              f"{max(peaks[i] for i in all_normal):.1f}), loudest file {top:.1f} dBFS")
    clips = {i: M[i]["clips"] for i in IDS if M[i]["clips"]}
    rep.check(not clips, f"{tag} no clipping (|x| >= 0.999)", str(clips) if clips else "")
    med_a = float(np.median([A[i] for i in NORMALS]))
    spread = max(A[i] for i in NORMALS) - min(A[i] for i in NORMALS)
    rep.check(18.0 <= med_a - A["room_noise"] <= 24.0 and 18.0 <= A["motorA_ref"] - A["room_noise"] <= 24.0
              and 0.2 <= spread <= 3.0 and abs(A["motorA_later"] - A["motorA_ref"]) <= 0.5,
              f"{tag} levels: motors about 21 dB above the room, small unit-to-unit spread, two takes of motorA alike",
              f"normals {med_a - A['room_noise']:.1f} dB over the room (spread {spread:.2f} dB), motorA_ref "
              f"{A['motorA_ref'] - A['room_noise']:.1f} dB, motorA_later {A['motorA_later'] - A['motorA_ref']:+.2f} dB")

    # 모터는 이미 돌고 있다: 처음 · 끝 0.5 s 의 크기가 파일 전체와 같다(조용한 머리 · 기동 · 멈춤 없음). 처음 · 끝 20 ms 만 fade
    edge_bad = [f"{i}: {name} {dv:+.1f} dB" for i in MOTORS for name, dv in zip(("start", "end"), M[i]["edge"])
                if abs(dv) > 1.5]
    fade_bad = [i for i in IDS if min(M[i]["fade"][:2]) < 20.0 or M[i]["fade"][2] > 4 / 32768]
    rep.check(not edge_bad and not fade_bad,
              f"{tag} every motor file starts and ends with the motor running (first and last 0.5 s at the file's "
              f"level), 20 ms fades",
              "; ".join(edge_bad + [f"{i}: no fade" for i in fade_bad])
              or f"largest edge difference {max(abs(v) for i in MOTORS for v in M[i]['edge']):.2f} dB")

    # 10초 단위마다: 앞 1/3 과 뒤 1/3 의 회전수 · 크기 (엔진의 unsteady 한계 3 % · 3 dB 보다 훨씬 안쪽)
    n_win = sum(len(windows(DUR.get(i, TAKE_S))) for i in MOTORS)
    bad = [f"{i}: F0 {100 * M[i]['wf']:.2f} %, level {M[i]['wl']:.2f} dB" for i in MOTORS
           if not (M[i]["wf"] <= MAX_F0_REL and M[i]["wl"] <= MAX_LEVEL_DB)]
    rep.check(not bad, f"{tag} steady: first vs last third of every 10 s window, F0 within {100 * MAX_F0_REL:.0f} % and "
                       f"A-weighted level within {MAX_LEVEL_DB} dB (engine limits {100 * STEADY_F0_REL:.0f} % / "
                       f"{STEADY_LEVEL_DB:.0f} dB)",
              "; ".join(bad) or f"{n_win} windows in {len(MOTORS)} files: largest F0 change "
                                f"{100 * max(M[i]['wf'] for i in MOTORS):.2f} %, largest level change "
                                f"{max(M[i]['wl'] for i in MOTORS):.2f} dB")

    # ── 변화마다 의도한 물리 성질: 장면 S 는 같은 모터의 기준 녹음과, 장면 M 은 정상 여덟 대와 견준다 ──
    cr_n = [cr[i] for i in NORMALS]
    rep.check(cr["motorA_tick"] - max(cr[i] for i in S_TAKES) >= 2.0 and abs(A["motorA_tick"] - A["motorA_ref"]) <= 0.5
              and cr["fault_tick"] - max(cr_n) >= 2.0 and abs(A["fault_tick"] - med_a) <= 0.5,
              f"{tag} tick: 1-12 kHz crest rises, A-weighted level within 0.5 dB of the unchanged motor",
              f"motorA crest {cr['motorA_tick']:.2f} dB vs {cr['motorA_ref']:.2f} (level "
              f"{A['motorA_tick'] - A['motorA_ref']:+.2f} dB); fault unit {cr['fault_tick']:.2f} dB vs normals "
              f"{min(cr_n):.2f}-{max(cr_n):.2f} (level {A['fault_tick'] - med_a:+.2f} dB)")

    tone_bad, tone_txt = [], []
    for i, others in (("motorA_tone", ["motorA_ref"]), ("fault_tone", NORMALS)):
        order, f0 = items[i]["defect"]["order"], tone_f0[i]
        ex1 = M[i]["narrow"][f0] - float(np.median([M[k]["narrow"][f0] for k in others]))
        ex2 = M[i]["narrow"][2 * f0] - float(np.median([M[k]["narrow"][2 * f0] for k in others]))
        weaker = M[i]["narrow"][f0] - M[i]["narrow"][2 * f0]
        if not (abs(order - round(order)) >= 0.2 and ex1 >= 10.0 and ex2 >= 4.0 and weaker >= 3.0):
            tone_bad.append(i)
        tone_txt.append(f"{i} {order}x = {f0:.0f} Hz stands {ex1:.1f} dB over the unchanged motor, 2nd harmonic "
                        f"{ex2:.1f} dB over and {weaker:.1f} dB weaker")
    rep.check(not tone_bad, f"{tag} tone: a steady tone at a non-integer order that stands out, with a weaker 2nd harmonic",
              "; ".join(tone_txt))

    hs = M["motorA_hiss"]["hiss"] - M["motorA_ref"]["hiss"]
    hs_low = M["motorA_hiss"]["low"] - M["motorA_ref"]["low"]
    n_band = [M[i]["hiss"] for i in NORMALS]
    hm = M["fault_hiss"]["hiss"] - float(np.median(n_band))
    whole = max(float(np.ptp(M[i]["thirds"])) for i in ("motorA_hiss", "fault_hiss"))
    rep.check(5.0 <= hs <= 7.0 and abs(hs_low) <= 1.0 and 4.0 <= hm <= 8.0 and M["fault_hiss"]["hiss"] - max(n_band) >= 2.5
              and whole <= 1.0,
              f"{tag} hiss: 3-7 kHz about +6 dB over the whole take, other bands unchanged",
              f"motorA {hs:+.2f} dB (50-2500 Hz {hs_low:+.2f} dB); fault unit {hm:+.2f} dB over the normal median; "
              f"thirds of the take within {whole:.2f} dB")

    rep.check(3.5 <= A["motorA_loud"] - A["motorA_ref"] <= 4.5 and cr["motorA_loud"] - cr["motorA_ref"] >= 1.0
              and 3.5 <= A["fault_loud"] - med_a <= 4.5 and cr["fault_loud"] - float(np.median(cr_n)) >= 1.0,
              f"{tag} loud: about +4 dB overall with rough impacts",
              f"motorA {A['motorA_loud'] - A['motorA_ref']:+.2f} dB, crest {cr['motorA_loud'] - cr['motorA_ref']:+.2f} dB; "
              f"fault unit {A['fault_loud'] - med_a:+.2f} dB, crest {cr['fault_loud'] - float(np.median(cr_n)):+.2f} dB "
              f"over the normal median")

    plain_s = max(M[i]["wob"][0] for i in S_TAKES)
    plain_m = max(M[i]["wob"][0] for i in NORMALS)
    wa, wm = M["motorA_wobble"]["wob"], M["fault_wobble"]["wob"]
    rate = [items[i]["defect"]["rate_hz"] for i in ("motorA_wobble", "fault_wobble")]
    pk = max(M[i]["pk"] for i in ("motorA_wobble", "fault_wobble"))
    rep.check(1.0 <= wa[0] <= 2.2 and 1.0 <= wm[0] <= 2.2 and wa[0] >= 3 * plain_s and wm[0] >= 3 * plain_m
              and all(3.0 <= v <= 6.0 for v in (wa[1], wm[1], *rate)) and abs(wa[1] - rate[0]) <= 0.3
              and abs(wm[1] - rate[1]) <= 0.3 and pk <= MAX_F0_REL
              and abs(items["motorA_wobble"]["rpm"] / items["motorA_ref"]["rpm"] - 1) <= 0.005,
              f"{tag} wobble: speed swings about 1.5 % each way at 3-6 Hz, far above the unchanged motors, "
              f"no net drift",
              f"motorA {wa[0]:.2f} % at {wa[1]:.1f} Hz (its unchanged takes up to {plain_s:.2f} %); fault unit "
              f"{wm[0]:.2f} % at {wm[1]:.1f} Hz (normals up to {plain_m:.2f} %); 6th-order peak of first vs last "
              f"third within {100 * pk:.2f} %")

    # faint — 장면 M: 정상 여덟 대의 퍼짐 안. 장면 S: 모터 자신의 기준 녹음(10초 단위 6개 · 초별 60줄)의 퍼짐 안
    stack = np.array([M[i]["rows"] for i in NORMALS])
    lo_t, hi_t = stack.min(axis=(0, 1)) - 1.5, stack.max(axis=(0, 1)) + 1.5
    rows = M["fault_faint"]["rows"]
    inside_m = float(np.mean((rows >= lo_t) & (rows <= hi_t)))
    a_min, a_max = min(A[i] for i in NORMALS), max(A[i] for i in NORMALS)
    rep.check(cr["fault_faint"] <= max(cr_n) + 0.5 and a_min - 0.5 <= A["fault_faint"] <= a_max + 0.5 and inside_m >= 0.9,
              f"{tag} faint (scene M): stays within the spread of the eight normal motors",
              f"crest {cr['fault_faint']:.2f} dB (normals {min(cr_n):.2f}-{max(cr_n):.2f}), level "
              f"{A['fault_faint'] - med_a:+.2f} dB, {100 * inside_m:.0f} % of band cells inside the normal range +-1.5 dB")
    rb = np.array([b[0] for b in M["motorA_ref"]["blocks"]])
    rc = [b[1] for b in M["motorA_ref"]["blocks"]]
    loo = [min(dist(rb[a], rb[b]) for b in range(len(rb)) if b != a) for a in range(len(rb))]
    own_lo, own_hi = M["motorA_ref"]["rows"].min(axis=0) - 1.0, M["motorA_ref"]["rows"].max(axis=0) + 1.0

    def own(i):
        """(가장 먼 10초 단위의 '가장 가까운 기준 단위까지 거리', 초별 대역 칸이 기준 녹음 범위 ±1 dB 안인 비율, crest 범위)."""
        bl, r = M[i]["blocks"], M[i]["rows"]
        return (max(min(dist(b[0], q) for q in rb) for b in bl), float(np.mean((r >= own_lo) & (r <= own_hi))),
                min(b[1] for b in bl), max(b[1] for b in bl))

    fa, la = own("motorA_faint"), own("motorA_later")
    rep.check(len(rb) == 6 and fa[0] <= 1.6 * max(loo) and fa[1] >= 0.95 and min(rc) - 0.5 <= fa[2] and fa[3] <= max(rc) + 0.5
              and abs(A["motorA_faint"] - A["motorA_ref"]) <= 0.5,
              f"{tag} faint (scene S): stays within motorA's own spread (the six 10 s blocks of its reference take)",
              f"farthest block {fa[0]:.2f} dB from its nearest reference block (reference blocks among themselves up "
              f"to {max(loo):.2f}), {100 * fa[1]:.0f} % of band cells inside the reference range +-1 dB, crest "
              f"{fa[2]:.2f}-{fa[3]:.2f} dB (reference {min(rc):.2f}-{max(rc):.2f}), level "
              f"{A['motorA_faint'] - A['motorA_ref']:+.2f} dB")
    rep.check(la[0] <= 1.6 * max(loo) and la[1] >= 0.95 and min(rc) - 0.5 <= la[2] and la[3] <= max(rc) + 0.5,
              f"{tag} second take of motorA: within the reference take's own block-to-block spread",
              f"farthest block {la[0]:.2f} dB (reference blocks up to {max(loo):.2f}), {100 * la[1]:.0f} % of band cells "
              f"inside +-1 dB, crest {la[2]:.2f}-{la[3]:.2f} dB (reference {min(rc):.2f}-{max(rc):.2f})")
    out_s = {k: min(min(dist(b[0], q) for q in rb) for b in M[f"motorA_{k}"]["blocks"])
             for k in ("tick", "tone", "hiss", "loud")}
    rep.check(min(out_s.values()) >= 2.5 * max(max(loo), fa[0], la[0]),
              f"{tag} tick / tone / hiss / loud on motorA: every block far outside that own spread (simple band distance)",
              ", ".join(f"{k} {v:.2f} dB" for k, v in out_s.items()))

    # 같은 모터의 두 녹음 vs 다른 개체 (대역 스펙트럼 거리)
    spec = {i: M[i]["spec"] for i in MOTORS}
    d_takes = dist(spec["motorA_ref"], spec["motorA_later"])
    d_other = min(dist(spec[a], spec[k]) for a in S_TAKES for k in NORMALS)
    pair = [dist(spec[a], spec[b]) for ia, a in enumerate(NORMALS) for b in NORMALS[ia + 1:]]
    rep.check(1.5 * d_takes < d_other, f"{tag} two takes of motorA are closer to each other than to any normal unit",
              f"take to take {d_takes:.2f} dB, nearest normal unit {d_other:.2f} dB")
    rep.check(1.5 * d_takes < min(pair), f"{tag} the eight normal units differ from each other more than two takes of "
                                         f"one motor do",
              f"unit pairs {min(pair):.2f}-{max(pair):.2f} dB (median {np.median(pair):.2f}), two takes {d_takes:.2f} dB")


def run_tool(args):
    t0 = time.monotonic()
    p = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, timeout=600)
    return p, time.monotonic() - t0


def main():
    ap = argparse.ArgumentParser(description="Check the synthetic motor examples (generates them into a temp folder).")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder and print its path")
    a = ap.parse_args()
    rep = Report()
    tmp = Path(tempfile.mkdtemp(prefix="motor_examples_test_"))
    try:
        demo, demo2, selft = tmp / "demo", tmp / "demo_again", tmp / "selftest"
        # 데모 세트: 혼자 돌려 시간을 재고, 출력(영어 · 파일마다 한 줄)을 본다
        p, single = run_tool(["--out", str(demo)])
        lines = p.stdout.strip().splitlines()
        rep.check(p.returncode == 0, "generate demo set", lines[-1] if lines else p.stderr.strip()[-200:])
        if p.returncode != 0:
            print(p.stdout + p.stderr)
            raise SystemExit(1)
        rep.check(single < 40.0, "the demo set generates in under 40 s", f"{single:.1f} s")
        rep.check((p.stdout + p.stderr).isascii() and sum(".wav" in ln for ln in lines[:-1]) == len(IDS)
                  and lines[-1].startswith("examples: wrote 23 files + examples.json"),
                  "runtime output is English: one line per file and a summary line", lines[-1])
        # 두 번째 데모 세트는 옛 세트가 남아 있는 폴더에 쓴다: 이전 manifest 가 적어 둔 WAV 중 이제 안 만드는 것만 지워야 한다
        demo2.mkdir()
        (tmp / "outside.wav").write_bytes(b"RIFF")
        for name in ("fault_stored.wav", "normal_01.wav", "keep_me.wav", "notes.txt"):
            (demo2 / name).write_bytes(b"old")
        (demo2 / "examples.json").write_text(json.dumps({"generator": "make_examples", "version": 2, "items": [
            {"id": "fault_stored", "file": "fault_stored.wav"}, {"id": "normal_01", "file": "normal_01.wav"},
            {"id": "x", "file": "../outside.wav"}, {"id": "y", "file": "notes.txt"}]}))
        jobs = {"demo_again": ["--out", str(demo2), "--quiet"],
                "selftest": ["--selftest-set", "--out", str(selft), "--quiet"]}
        procs = {k: subprocess.Popen([sys.executable, str(TOOL), *v], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True) for k, v in jobs.items()}
        outs = {k: pr.communicate(timeout=600)[0] for k, pr in procs.items()}
        for k, pr in procs.items():
            rep.check(pr.returncode == 0 and len(outs[k].strip().splitlines()) == 1,
                      f"generate {k} set (--quiet prints the summary line only)",
                      outs[k].strip().splitlines()[-1] if outs[k].strip() else "")
        if rep.failed:
            for k in outs:
                print(outs[k])
            raise SystemExit(1)
        rep.check(not (demo2 / "fault_stored.wav").exists() and (demo2 / "keep_me.wav").read_bytes() == b"old"
                  and (demo2 / "notes.txt").read_bytes() == b"old" and (tmp / "outside.wav").is_file()
                  and (demo2 / "normal_01.wav").stat().st_size > 1000,
                  "stale files of the previous manifest are removed, unrelated files and files outside the folder stay",
                  ", ".join(sorted(f.name for f in demo2.iterdir() if f.name not in {f"{i}.wav" for i in IDS})))

        def digest(d):
            return {n: hashlib.sha256((d / n).read_bytes()).hexdigest() for n in [f"{i}.wav" for i in IDS] + ["examples.json"]}

        da, db, ds = digest(demo), digest(demo2), digest(selft)
        rep.check(da == db and len(da) == 24, "deterministic: same seed gives identical bytes",
                  f"{len(da)} files compared")
        man_a = json.loads((demo / "examples.json").read_text())
        man_s = json.loads((selft / "examples.json").read_text())
        same = [n for n in da if da[n] == ds[n]]
        rep.check(man_a["seed"] != man_s["seed"] and not same and man_a["model"]["rpm"] != man_s["model"]["rpm"],
                  "selftest set uses another seed: different audio in every file, another rated speed",
                  f"seeds {man_a['seed']} / {man_s['seed']}, model {man_a['model']['rpm']:.0f} / "
                  f"{man_s['model']['rpm']:.0f} rpm")
        size = sum((demo / n).stat().st_size for n in da)
        rep.check(size < 80e6, "set size on disk stays under 80 MB", f"{size / 1e6:.1f} MB")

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
        rep.check(p.returncode == 1 and "fault_tone.wav" in p.stdout and "normal_01.wav" in p.stdout
                  and "Traceback" not in p.stdout + p.stderr,
                  "--verify reports a damaged set without crashing", " | ".join(p.stdout.strip().splitlines()[:2]))
        old = tmp / "old_version"
        shutil.copytree(demo, old)
        m = json.loads((old / "examples.json").read_text())
        m["version"] = 2
        (old / "examples.json").write_text(json.dumps(m))
        p, _ = run_tool(["--verify", "--out", str(old)])
        rep.check(p.returncode == 1 and "version" in p.stdout,
                  "--verify reports a set written by another generator version",
                  p.stdout.strip().splitlines()[0] if p.stdout.strip() else "")
        m["version"] = man_a["version"]                    # right version, but examples and a scenario are missing
        m["items"] = [it for it in m["items"] if it["id"] not in ("normal_03", "fault_hiss")]
        m["presets"].pop("range_samples")
        (old / "examples.json").write_text(json.dumps(m))
        p, _ = run_tool(["--verify", "--out", str(old)])
        rep.check(p.returncode == 1 and "lacks 2 example(s): normal_03, fault_hiss" in p.stdout
                  and "lacks the scenario 'range_samples'" in p.stdout,
                  "--verify reports missing examples and missing scenarios",
                  " | ".join(p.stdout.strip().splitlines()[:3]))

        def refused(change, *texts):                       # right version and files, one thing changed in the manifest
            mm = json.loads((demo / "examples.json").read_text())
            change(mm)
            (old / "examples.json").write_text(json.dumps(mm))
            q, _ = run_tool(["--verify", "--out", str(old)])
            return q.returncode == 1 and all(t in q.stdout for t in texts) and "Traceback" not in q.stdout + q.stderr

        def item(mm, i):
            return next(it for it in mm["items"] if it["id"] == i)

        cases = {
            "an emptied role": refused(lambda mm: mm["presets"]["base"].update(normals=[]), "scenario 'base': normals differ"),
            "every role emptied": refused(lambda mm: [p_.update(noise=None, normals=[], faults=[]) for p_ in mm["presets"].values()],
                                          "scenario 'base': normals", "scenario 'faults': faults", "scenario 'range': noise"),
            "a fault among the normals": refused(lambda mm: mm["presets"]["range"]["normals"].append({"id": "fault_tick", "label": "N7"}),
                                                 "scenario 'range': normals differ"),
            "a scenario that is no table": refused(lambda mm: mm["presets"].update(range=[]), "scenario 'range' is malformed"),
            "an unknown scenario": refused(lambda mm: mm["presets"].update(extra={"noise": None}), "unknown scenario 'extra'"),
            "a changed role": refused(lambda mm: item(mm, "fault_tick").update(role="normal"),
                                      "example 'fault_tick': role is 'normal' (want 'fault')"),
            "a changed motor": refused(lambda mm: item(mm, "normal_02").update(motor="normal_01"), "example 'normal_02': motor"),
            "another file under a name": refused(lambda mm: item(mm, "normal_02").update(file="fault_loud.wav"), "example 'normal_02': file"),
            "an example listed twice": refused(lambda mm: mm["items"].append(dict(mm["items"][0])), "twice"),
            "other test inputs": refused(lambda mm: mm.update(test_inputs=[]), "test_inputs differ"),
            "an example it never makes": refused(lambda mm: mm["items"].append(dict(item(mm, "normal_01"), id="normal_99")),
                                                 "1 unknown example(s): normal_99"),
            "a length that is no number": refused(lambda mm: item(mm, "normal_03").update(dur_s=float("nan")),
                                                  "example 'normal_03': dur_s is nan", "normal_03.wav:"),
            "another length": refused(lambda mm: item(mm, "motorA_ref").update(dur_s=20.0),
                                      "example 'motorA_ref': dur_s is 20.0", "motorA_ref.wav:"),
        }
        rep.check(all(cases.values()), "--verify refuses a manifest whose scenarios or roles are not what the generator writes",
                  ", ".join(k for k, v in cases.items() if not v) or f"{len(cases)} cases")
        (broken / "examples.json").write_text("{not json")
        p, _ = run_tool(["--verify", "--out", str(broken)])
        rep.check(p.returncode == 1 and "Traceback" not in p.stdout + p.stderr, "--verify handles a broken manifest",
                  p.stdout.strip().splitlines()[0] if p.stdout.strip() else "")
        p, _ = run_tool(["--verify", "--out", str(tmp / "nowhere")])
        rep.check(p.returncode == 1 and "Traceback" not in p.stdout + p.stderr, "--verify handles a missing folder",
                  p.stdout.strip().splitlines()[0] if p.stdout.strip() else "")
        p, _ = run_tool(["--out", str(tmp / "outside.wav" / "sub"), "--quiet"])
        rep.check(p.returncode == 1 and "Traceback" not in p.stdout + p.stderr and "cannot write" in p.stdout,
                  "an unwritable output folder gives exit code 1 and one English line",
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

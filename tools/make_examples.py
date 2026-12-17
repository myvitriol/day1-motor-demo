"""Synthetic motor examples for the demo — 내장 합성 예시 (녹음이 아니다, 전부 합성).

작은 BLDC 모터를 시험대에서 rpm 계단(11단)으로 돌리고 방 안의 마이크로 녹음한 것처럼 만든다.
- 모터: 회전 차수(1–3배) · 전기 차수(6의 배수, 한 바퀴 주기 변조로 ±1배 곁띠) · PWM 고음(8 kHz 근처, ±2·전기 주파수 곁띠) ·
  속도와 함께 커지는 광대역 소음(저역 · 고역 두 갈래) · 기동(시작 '툭' + 회전자 정렬 멈춤 + spin-up) ·
  작은 회전 흔들림(0.2–0.35 %) · 단 바뀔 때 가속 · 약한 방 잔향.
- 계단: 체류 0.9–1.3 s — 세트(seed)마다 정한 시험 프로그램을 모든 모터가 공유하고, 녹음마다 단마다 ±0.04 s 흔들린다.
  평균 1.1 s 라 분석 격자(1.0 s 구간)와 어긋난다 — 일부러다(ENGINE_v1 §9).
- 방: 60 Hz 웅 소리와 배음 · pink 배경(저역 우르릉 · 조용한 고음) · 다른 장비의 1.2 kHz 삐 소리. 녹음마다 따로 만든다.
- 개체 차이: 차수 크기 · 곁띠 깊이 · 광대역 크기와 기울기 · 공진 위치 · 회전수 · 흔들림 · 전체 크기(±0.6 dB).
- 재장착 차이(녹음마다): 대역별 ±0.8 dB 이내의 완만한 EQ · 계단 시작 ±0.3 s(소리 시작은 그대로, 정렬 멈춤 길이가 달라짐) ·
  방 소음 요동(±1 dB). 소리 시작 위치는 0.8–1.0 s, 두 개(normal_05 · normal_08)는 조용한 머리 없이 모터와 함께 시작.
- 레벨: 세트 전체에 이득 하나(정상 녹음 peak 의 중앙값 = -6 dBFS). 파일마다 정규화하지 않는다 —
  크기가 5축의 하나이고, '+4 dB 큰 소리' 예시와 개체 간 크기 차이가 정규화로 지워지기 때문.
불량(각각 다른 개체):
  fault_tick   0.6/rev 주기 충격(12–30 회/s, '탁탁'). 전체 A-weighted 크기는 정상 중앙값에 맞춘다.
  fault_tone   비정수 차수(83.3배) 지속음 + 약한 2배음 — 단마다 계단처럼 올라간다.
  fault_hiss   모터 시작 3.0 s 뒤(4번째 초)부터 3–7 kHz 에 쉭 소리, 그 대역 합이 +6 dB.
  fault_loud   큰 소리: 전체 +4 dB(A-weighted, 정상 중앙값 기준) + 거친 충격(1.5/rev).
  fault_faint  fault_tick 과 같은 충격을 약 14 dB 약하게 — 정상 퍼짐 안에 남도록 만든 미약 견본.
녹음에 따로 표시(manifest 의 stored)를 달지 않는다 — 그 칸은 모양을 지키려고 남겼고 늘 false 다.
레시피 숫자는 '예시 소리의 정의'라 이 파일 위쪽 한 곳에 모았다(app 판정 파라미터는 app/config.py).
seed 는 config 에 EXAMPLES_SEED / SELFTEST_SEED 가 있으면 그것을 쓴다.

usage (repo root 에서):
  python tools/make_examples.py                        # demo set      -> web/assets/examples
  python tools/make_examples.py --selftest-set         # selftest set  -> .selftest_examples (other seed)
  python tools/make_examples.py --out DIR --seed N     # any set
  python tools/make_examples.py --verify [--out DIR]   # check an existing set only (exit 0/1)
"""
import argparse
import importlib
import importlib.util
import json
import os
import sys
import time
import wave
from pathlib import Path

import numpy as np
from scipy import fft as sfft
from scipy import ndimage, signal


def _app_config():
    """app.config 를 sys.path 를 건드리지 않고 가져온다.

    repo root 에서 import 될 때(run.py · doctor.py)는 평범한 import 가 된다. 스크립트로 실행되면
    (python tools/make_examples.py) sys.path[0] 가 tools/ 라 app 이 안 보이므로 importlib 로 패키지를 등록한다.
    """
    try:
        from app import config
        return config
    except ImportError:
        pass
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "app", root / "app" / "__init__.py", submodule_search_locations=[str(root / "app")])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["app"] = pkg
    spec.loader.exec_module(pkg)
    return importlib.import_module("app.config")


C = _app_config()

GENERATOR, GEN_VERSION = "make_examples", 2     # 2: fault_loud(kind 'loud') · stored 는 늘 false · 묶음에 stored 없음
MANIFEST = "examples.json"
SR = int(C.SR)
PRE_S = float(C.REC_PRE_S)            # 1.0 s 방 소음 머리(명목)
RUN_S = float(C.REC_S)                # 12.0 s 모터 구동
FILE_S = PRE_S + RUN_S                # 13.0 s
NOISE_S = float(C.NOISE_S)            # 10.0 s 방 소음 파일
EXAMPLES_SEED = int(getattr(C, "EXAMPLES_SEED", 20261213))
SELFTEST_SEED = int(getattr(C, "SELFTEST_SEED", 20261214))

# ════════════════════════════════════════════════════════════════
# 예시 레시피 (example recipe) — 합성 소리의 정의. 판정 파라미터가 아니다.
# ════════════════════════════════════════════════════════════════
# 시험 프로그램(세트 공통 — seed 로 정함)
N_STEPS = 11
RPM0_RANGE = (1150.0, 1250.0)          # 첫 단 rpm
RPM_STEP_RANGE = (170.0, 190.0)        # 단마다 더하는 rpm
DWELL_MEAN_S, DWELL_HALF_S = 1.10, 0.20   # 체류 0.9–1.3 s
DWELL_JITTER_S = 0.04                  # 녹음마다 · 단마다
# 기동
LEAD_S = 0.40                          # 소리 시작 -> 첫 단 도달(정렬 멈춤 + spin-up)
LEAD_SHIFT_S = 0.15                    # 재장착: ±0.15 를 두 번 더해 ±0.3 s
SPINUP_S = 0.25                        # spin-up 경사(LEAD 의 끝부분)
ENERGIZED = 0.63                       # 정렬 멈춤 동안(전류는 흐르고 회전은 없음) 광대역 진폭 — 첫 단의 -4 dB.
#   멈춤이 방 소음만큼 조용하면 '조용한 머리 + 시작'으로 잘못 읽힌다.
ACCEL_S = (0.10, 0.14)                 # 단 사이 가속 시간(개체)
ACCEL_BUMP_DB = 1.0                    # 가속 중 잠깐 커짐(토크)
BURST_DB = 8.0                         # 시작 '툭'(첫 80 ms rms) — 첫 단 rms 대비. 방 소음 +10 dB 를 50 ms 넘게(시작 trigger)
BURST_TAU_S = 0.10
THUMP_HZ = (85.0, 105.0)
ONSET_RANGE_S = (0.80, 1.00)           # 조용한 머리가 있는 녹음의 소리 시작 위치
HEADLESS = ("normal_05", "normal_08")  # 녹음과 모터가 함께 시작(조용한 머리 없음)
# 모터 소리 (진폭 dB, 6차 = 0 dB 기준)
POLE_PAIRS = 4
ELEC_ORDERS = ((6, -6.0), (12, -7.0), (18, -11.0), (24, -5.0), (36, -10.0), (48, -7.0), (72, -11.0), (96, -13.0))
ROT_ORDERS = ((1, -16.0), (2, -20.0), (3, -24.0))
SIDEBAND_DEPTH = (0.30, 0.50)          # 한 바퀴 주기 변조 깊이 -> ±1배 곁띠 약 -12–-16 dB
TONAL_DB_PER_STEP = 0.5
RES_F = (450.0, 1600.0, 3300.0, 5600.0)   # 시험대 · 하우징 공진(넓은 봉우리)
RES_G = (3.0, 5.0, 4.0, 3.0)              # dB
RES_W = (0.5, 0.4, 0.35, 0.3)             # octave
BB_LO_DB, BB_LO_PER_STEP = -6.0, 0.7      # 광대역 저역 갈래 rms dB, 단마다 dB
BB_HI_DB, BB_HI_PER_STEP = -16.0, 1.2     # 광대역 고역 갈래
BB_MECH_DB, BB_MECH_PER_STEP = -12.0, 0.4  # 저 · 중역 기계 소음(구조 진동)
PWM_HZ = 8000.0
PWM_CARRIER_DB, PWM_SIDE_DB, PWM_DB_PER_STEP = -24.0, -22.0, 0.2
WOBBLE_RMS = (0.0022, 0.0034)          # 회전 흔들림(상대) — 0.5–6 Hz 잡음
WOBBLE_SINE, WOBBLE_HZ = 0.0015, (1.8, 2.8)
COMMUTATION_JITTER_S = (8e-6, 14e-6)   # 전기 차수의 시간 흔들림(rms) — 높은 차수일수록 줄이 퍼진다
UNIT_LEVEL_DB = (0.3, 0.6)             # 개체 전체 크기: 표준편차, 상한
UNIT_ORDER_DB = (0.6, 1.2)
UNIT_BB_DB = (0.3, 0.6)
UNIT_BB_TILT_DB = 0.25                 # dB / decade
UNIT_SPEED = 0.002
UNIT_RES_F, UNIT_RES_G_DB = 0.03, 0.8
# 방 · 녹음
REVERB_DB, RT60_S, RIR_S = -14.0, 0.25, 0.30
REMOUNT_EQ_DB = (0.4, 0.8)             # 재장착 EQ 최대 크기(녹음마다 이 범위)
ROOM_BELOW_DB = 21.0                   # 방 소음 = 정상 모터 A-weighted 중앙값보다 21 dB 아래
ROOM_HUM_HZ = 60.0
ROOM_HUM_DB = (-1.0, -8.0, -14.0, -20.0)  # 60 · 120 · 180 · 240 Hz, pink rms 대비 — 스펙트럼에서 가장 큰 줄,
#   그래도 가중 안 한 방 소음 level 을 혼자 끌어올리지 않게(시작 trigger 여유)
ROOM_BEEP_HZ, ROOM_BEEP_DB = 1200.0, -14.0
ROOM_RUMBLE_DB, ROOM_HP_HZ = 3.0, 30.0   # 저역 우르릉(70 Hz 근처) · 그 아래 차단 — 10 ms level 이 너무 출렁이지 않게
ROOM_VAR_DB, ROOM_HUM_VAR_DB, ROOM_BEEP_VAR_DB = 0.4, 0.5, 1.0
PEAK_TARGET_DBFS = -6.0                # 정상 녹음 peak 중앙값
PEAK_MAX_DBFS = -1.0                   # 세트 안 어떤 파일도 이것을 넘지 않게
# 불량
TICK_PER_REV, TICK_RATIO = 0.6, 12.0   # 충격 1개의 에너지 = 배경 2.5 ms frame 의 12배 (12–30 회/s)
LOUD_GAIN_DB, LOUD_PER_REV, LOUD_RATIO = 4.0, 1.5, 2.2   # 큰 소리(fault_loud): 전체 +4 dB + 거친 충격
FAINT_BELOW_DB = 14.0
TONE_ORDER = 83.3
TONE_PARTS = ((1, 28.0), (2, 22.0))    # (배음, 4096-pt bin 하나 대비 그 주파수 광대역 바닥 위 dB) — 기본음 + 2배음
HISS_BAND, HISS_GAIN_DB, HISS_FROM_S = (3000.0, 7000.0), 6.0, 3.0
IMPACT_F = (2600.0, 4300.0, 6600.0, 9200.0)    # 충격이 울리는 구조 공진
IMPACT_TAU_MS = (2.4, 1.8, 1.3, 0.9)           # 울림 감쇠 — 에너지 대부분이 2.5 ms frame 하나 안에 든다
IMPACT_AMP = (0.8, 1.0, 0.7, 0.4)
IMPACT_DELAY_MS = (0.0, 0.12, 0.25, 0.40)     # 모드가 한 점에 겹쳐 튀지 않게
IMPACT_SOFTCLIP = 0.35                        # 충격 끝을 무디게(봉우리의 이 비율에서 tanh) — 에너지는 거의 그대로, peak 는 약 6 dB 낮게
IMPACT_FRAME_S = 0.0025
LEVEL_WIN_S = (1.0, 11.0)              # 크기 비교 창: 모터 시작 뒤 1–11 s (기동 구간 제외)

CTRL = 48                              # 제어 격자 1 ms (속도 · 진폭 곡선)


class Spec:
    __slots__ = ("id", "role", "kind", "use", "label", "idx")

    def __init__(self, id_, role, kind, use, label, idx):
        self.id, self.role, self.kind, self.use = id_, role, kind, use
        self.label, self.idx = label, idx


# idx = 이 항목의 난수 흐름 번호(0 = 시험 프로그램). 항목을 더해도 다른 항목의 소리는 바뀌지 않는다.
# kind = 그 소리의 종류(화면의 짧은 설명이 이 코드를 읽는다): room · normal · tick · tone · hiss · loud · faint.
ITEMS = (
    Spec("room_noise", "noise", "room", "room", "room", 1),
    *[Spec(f"normal_{i:02d}", "normal", "normal", "reference" if i <= 6 else "test", f"N{i}", 1 + i)
      for i in range(1, 9)],
    Spec("fault_tick", "fault", "tick", "sample", "F2", 10),
    Spec("fault_tone", "fault", "tone", "sample", "F1", 11),
    Spec("fault_hiss", "fault", "hiss", "sample", "F3", 12),
    Spec("fault_loud", "fault", "loud", "sample", "F5", 13),
    Spec("fault_faint", "fault", "faint", "sample", "F4", 14),
)

# 리허설 세트(ARCH §10). F4 = 미약(시안 S2 와 같은 이야기). 묶음은 id 와 이름만 적는다(녹음에 표시를 달지 않는다).
PRESETS = {
    "s1n": {"noise": "room_noise", "normals": [(f"normal_{i:02d}", f"N{i}") for i in range(1, 7)], "faults": []},
    "s1f": {"noise": "room_noise", "normals": [],
            "faults": [("fault_tone", "F1"), ("fault_tick", "F2"), ("fault_hiss", "F3"),
                       ("fault_faint", "F4"), ("fault_loud", "F5")]},
    "s2": {"noise": "room_noise", "normals": [(f"normal_{i:02d}", f"N{i}") for i in range(1, 7)],
           "faults": [("fault_tick", "F1"), ("fault_loud", "F2"), ("fault_tone", "F3"), ("fault_faint", "F4")]},
    "clear": {"noise": None, "normals": [], "faults": []},
}
TEST_INPUTS = ("normal_07", "normal_08", "fault_tick", "fault_tone", "fault_hiss", "fault_loud", "fault_faint")

NOTES = {
    "room": "Room noise only: mains hum at 60 Hz with harmonics, a pink background with low rumble and quiet highs, "
            "and a faint steady 1.2 kHz tone from other equipment.",
    "normal": "Normal motor run: room noise, a start knock, a short rotor-alignment pause and spin-up, "
              "then an 11-step speed staircase.",
    "tick": "Short periodic impacts at 0.6 per revolution (12-30 per second); "
            "overall A-weighted loudness set equal to the normal median.",
    "tone": "Added steady tone at a non-integer order (83.3 x rotation) with a weaker 2nd harmonic; "
            "it climbs with every speed step.",
    "hiss": "Hiss added in 3-7 kHz from 3.0 s after the motor start (the 4th second); that band is 6 dB higher.",
    "loud": "A louder motor: 4 dB louder overall (A-weighted, against the normal median) "
            "with rough impacts at 1.5 per revolution.",
    "faint": "The periodic impacts of fault_tick, about 14 dB weaker.",
}


# ── 작은 도구 ───────────────────────────────────────────────────
def _smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def a_weight(f):
    """IEC 61672 A-weighting as a power factor (1 kHz -> 1.0)."""
    f2 = np.asarray(f, dtype=np.float64) ** 2
    ra = (12194.0 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2))
                                      * (f2 + 12194.0 ** 2))
    return (ra * 10 ** (2.0 / 20)) ** 2


def _spec_power(x):
    """one-sided power per rfft bin, summing to mean(x**2)."""
    n = len(x)
    p = np.abs(sfft.rfft(x)) ** 2 / n ** 2
    p[1:] *= 2.0
    if n % 2 == 0:
        p[-1] /= 2.0
    return p, sfft.rfftfreq(n, 1.0 / SR)


def level_a_db(x):
    """A-weighted rms level, dB re full scale (20*log10 rms)."""
    p, f = _spec_power(np.asarray(x, np.float64))
    return float(10 * np.log10(np.sum(p * a_weight(f)) + 1e-30))


def band_power(x, f_lo, f_hi):
    p, f = _spec_power(np.asarray(x, np.float64))
    return float(np.sum(p[(f >= f_lo) & (f < f_hi)]))


def _shaped_noise(rng, n, psd):
    """정상(stationary) 잡음 — rfft 에 sqrt(psd(f)) 를 곱한다. rms 1."""
    nf = sfft.next_fast_len(n, real=True)
    X = sfft.rfft(rng.standard_normal(nf))
    X *= np.sqrt(psd(sfft.rfftfreq(nf, 1.0 / SR)))
    y = sfft.irfft(X, nf)[:n]
    return y / (np.std(y) + 1e-12)


def _lowpass_noise(rng, m, dt, f_lo, f_hi):
    """제어 격자 위의 느린 잡음(f_lo–f_hi Hz), rms 1."""
    X = sfft.rfft(rng.standard_normal(m))
    f = sfft.rfftfreq(m, dt)
    X[(f < f_lo) | (f > f_hi)] = 0.0
    y = sfft.irfft(X, m)
    return y / (np.std(y) + 1e-12)


def _seg(x, onset_i, s0, s1):
    a = max(0, onset_i + int(round(s0 * SR)))
    b = min(len(x), onset_i + int(round(s1 * SR)))
    return x[a:b]


def run_level_db(x, onset_i):
    """모터 시작 뒤 1–11 s 의 A-weighted 크기(기동 구간 제외)."""
    return level_a_db(_seg(x, onset_i, *LEVEL_WIN_S))


# ── 시험 프로그램 · 개체 · 녹음 ─────────────────────────────────
def program(seed):
    """세트 공통 rpm 계단(같은 시험대 프로그램). 체류 0.9–1.3 s, 평균 1.1 s."""
    rng = np.random.default_rng([seed, 0])
    rpm0 = float(np.round(rng.uniform(*RPM0_RANGE)))
    step = float(np.round(rng.uniform(*RPM_STEP_RANGE)))
    u = rng.uniform(-1.0, 1.0, N_STEPS)
    u = np.clip(u - u.mean(), -1.0, 1.0)
    return {"rpm": rpm0 + step * np.arange(N_STEPS), "rpm0": rpm0, "rpm_step": step,
            "dwell": DWELL_MEAN_S + DWELL_HALF_S * u}


def _unit(rng):
    """개체 차이 — 같은 설계의 모터끼리 조금씩 다르다."""
    no = len(ELEC_ORDERS)
    return {
        "level_db": float(np.clip(rng.normal(0, UNIT_LEVEL_DB[0]), -UNIT_LEVEL_DB[1], UNIT_LEVEL_DB[1])),
        "order_db": np.clip(rng.normal(0, UNIT_ORDER_DB[0], no), -UNIT_ORDER_DB[1], UNIT_ORDER_DB[1]),
        "rot_db": rng.normal(0, 1.0, len(ROT_ORDERS)),
        "sb_depth": float(rng.uniform(*SIDEBAND_DEPTH)),
        "sb_phase": rng.uniform(0, 2 * np.pi, no),
        "phase": rng.uniform(0, 2 * np.pi, no + len(ROT_ORDERS) + 4),
        "bb_db": float(np.clip(rng.normal(0, UNIT_BB_DB[0]), -UNIT_BB_DB[1], UNIT_BB_DB[1])),
        "bb_tilt": float(rng.normal(0, UNIT_BB_TILT_DB)),
        "pwm_db": float(rng.normal(0, 0.6)),
        "pwm_hz": PWM_HZ * (1 + rng.normal(0, 0.0005)),
        "res_f": np.array(RES_F) * (1 + rng.normal(0, UNIT_RES_F, len(RES_F))),
        "res_g": np.array(RES_G) + rng.normal(0, UNIT_RES_G_DB, len(RES_G)),
        "speed": float(1 + rng.normal(0, UNIT_SPEED)),
        "wob_rms": float(rng.uniform(*WOBBLE_RMS)),
        "wob_hz": float(rng.uniform(*WOBBLE_HZ)),
        "accel_s": float(rng.uniform(*ACCEL_S)),
        "imp_f": np.array(IMPACT_F) * (1 + rng.normal(0, 0.02, len(IMPACT_F))),
        "jitter_s": float(rng.uniform(*COMMUTATION_JITTER_S)),
    }


def _take(rng, headless):
    """녹음 한 번(재장착 한 번)의 차이. 그리는 순서는 headless 와 무관하게 고정."""
    onset = float(rng.uniform(*ONSET_RANGE_S))
    shift = float(rng.uniform(-LEAD_SHIFT_S, LEAD_SHIFT_S) + rng.uniform(-LEAD_SHIFT_S, LEAD_SHIFT_S))
    return {
        "onset_s": 0.0 if headless else onset,
        "lead_s": LEAD_S + shift,
        "dwell_jit": rng.uniform(-DWELL_JITTER_S, DWELL_JITTER_S, N_STEPS),
        "eq_c": rng.normal(0, 1.0, 4) / np.arange(1, 5),
        "eq_ph": rng.uniform(0, 2 * np.pi, 4),
        "eq_max_db": float(rng.uniform(*REMOUNT_EQ_DB)),
        "room_db": float(np.clip(rng.normal(0, ROOM_VAR_DB), -2 * ROOM_VAR_DB, 2 * ROOM_VAR_DB)),
        "hum_db": float(rng.normal(0, ROOM_HUM_VAR_DB)),
        "beep_db": float(rng.normal(0, ROOM_BEEP_VAR_DB)),
        "thump_hz": float(rng.uniform(*THUMP_HZ)),
    }


def _res_db(f, unit):
    lf = np.log2(np.maximum(f, 1.0))
    out = np.zeros_like(lf)
    for fr_, g_, w_ in zip(unit["res_f"], unit["res_g"], RES_W):
        out += g_ * np.exp(-0.5 * ((lf - np.log2(fr_)) / w_) ** 2)
    return out


def _tracks(rng, n, onset_i, prog, unit, take):
    """속도 · 진폭 곡선. 시간은 모두 '소리 시작(onset)' 기준."""
    m = n // CTRL + 2
    tc = np.arange(m) * (CTRL / SR)
    tr = tc - onset_i / SR
    lead = take["lead_s"]
    rpm = prog["rpm"] * unit["speed"]
    dw = prog["dwell"] + take["dwell_jit"]
    starts = lead + np.concatenate([[0.0], np.cumsum(dw[:-1])])     # 단 k 의 가속 시작(첫 단은 spin-up 끝)
    acc = unit["accel_s"]
    r0 = max(0.0, lead - SPINUP_S)
    rp = rpm[0] * _smooth((tr - r0) / max(lead - r0, 1e-3))
    bump = np.zeros(m)
    for k in range(1, N_STEPS):
        x = (tr - starts[k]) / acc
        rp += (rpm[k] - rpm[k - 1]) * _smooth(x)
        inside = (x > 0) & (x < 1)
        bump[inside] += 4 * x[inside] * (1 - x[inside])
    wob = unit["wob_rms"] * _lowpass_noise(rng, m, CTRL / SR, 0.5, 6.0)
    wob += WOBBLE_SINE * np.sin(2 * np.pi * unit["wob_hz"] * tc + rng.uniform(0, 2 * np.pi))
    fr_c = rp / 60.0 * (1.0 + wob)
    ratio = np.clip(rp / rpm[0], 0.0, 1.0)
    t_full = np.arange(n) * (1.0 / SR)
    fr = np.interp(t_full, tc, fr_c)
    phi = 2 * np.pi * np.cumsum(fr) / SR
    return {
        "tc": tc, "tr": tr, "t": t_full, "fr_c": fr_c, "phi": phi,
        "sidx": np.clip((rp / unit["speed"] - prog["rpm0"]) / prog["rpm_step"], 0.0, None),
        "sf": ratio ** 1.5, "sf_bb": np.maximum(ratio ** 2, ENERGIZED * _smooth(tr / 0.005)), "bump": 1.0 + (10 ** (ACCEL_BUMP_DB / 20) - 1.0) * bump,
        "on": _smooth(tr / 0.005), "starts": starts, "rpm": rpm, "lead": lead, "onset_i": onset_i,
    }


def _steady(tk, k, n):
    """단 k 의 가속이 끝난 뒤 다음 단 전까지(샘플 구간)."""
    s = tk["starts"]
    a = s[k] + (0.30 if k == 0 else 0.20)
    b = (s[k + 1] - 0.05) if k + 1 < N_STEPS else (n / SR - tk["onset_i"] / SR - 0.05)
    i0 = tk["onset_i"] + int(round(a * SR))
    i1 = tk["onset_i"] + int(round(b * SR))
    return max(0, i0), min(n, max(i1, i0 + 1))


def _interp(tk, y):
    return np.interp(tk["t"], tk["tc"], y)


def _bb_psd(f, tilt, center, width_dec, peak_db, f_hp, f_lp):
    """광대역 모양: pink(1/f) 바탕 + log 주파수 위 넓은 봉우리, 아래 · 위는 빠르게 줄어든다."""
    f = np.maximum(f, 1.0)
    lf = np.log10(f)
    db = peak_db * np.exp(-0.5 * ((lf - np.log10(center)) / width_dec) ** 2) + tilt * (lf - 3.0)
    return 10 ** (db / 10) / f / (1 + (f_hp / f) ** 4) / (1 + (f / f_lp) ** 4)


def _motor_dry(rng, n, tk, unit, take):
    """마른 모터 소리(방 · 잔향 · 재장착 EQ 전)."""
    phi = tk["phi"]
    cos1, sin1 = np.cos(phi), np.sin(phi)
    x = np.zeros(n)
    ph = unit["phase"]
    # commutation 시간 흔들림 dt(t)(20–400 Hz) -> 전기 차수 k 의 위상 흔들림 = k·2π·fr·dt (기계 소리에는 없음)
    dt = unit["jitter_s"] * _shaped_noise(rng, n, lambda f: ((f > 20.0) & (f < 400.0)).astype(float) + 1e-9)
    phi_e = phi - 2 * np.pi * _interp(tk, tk["fr_c"]) * dt
    # 전기 차수 + 곁띠(한 바퀴 주기 변조)
    for j, (k, base) in enumerate(ELEC_ORDERS):
        a_db = base + unit["order_db"][j] + _res_db(k * tk["fr_c"], unit) + TONAL_DB_PER_STEP * tk["sidx"]
        a = _interp(tk, 10 ** (a_db / 20) * tk["sf"] * tk["bump"])
        p = unit["sb_phase"][j]
        am = 1.0 + unit["sb_depth"] * (cos1 * np.cos(p) - sin1 * np.sin(p))
        x += a * am * np.sin(k * phi_e + ph[j])
    # 회전 차수(불균형 · 정렬)
    for j, (k, base) in enumerate(ROT_ORDERS):
        a = _interp(tk, 10 ** ((base + unit["rot_db"][j] + 0.3 * tk["sidx"]) / 20) * tk["sf"])
        x += a * np.sin(k * phi + ph[len(ELEC_ORDERS) + j])
    # PWM 고음: 반송파 + 2·전기 주파수 곁띠(인버터가 켜지는 순간부터)
    q = len(ELEC_ORDERS) + len(ROT_ORDERS)
    car = 2 * np.pi * unit["pwm_hz"] * tk["t"]
    pe2 = 2 * POLE_PAIRS * phi
    a_c = _interp(tk, 10 ** ((PWM_CARRIER_DB + unit["pwm_db"] + PWM_DB_PER_STEP * tk["sidx"]) / 20) * tk["on"])
    a_s = _interp(tk, 10 ** ((PWM_SIDE_DB + unit["pwm_db"] + PWM_DB_PER_STEP * tk["sidx"]) / 20)
                  * tk["on"] * np.sqrt(tk["sf"]))
    x += a_c * np.sin(car + ph[q]) + a_s * (np.sin(car - pe2 + ph[q + 1]) + np.sin(car + pe2 + ph[q + 2]))
    # 광대역(저역 · 고역 두 갈래, 고역이 속도와 함께 더 빨리 커진다)
    tilt = unit["bb_tilt"]
    lo = _shaped_noise(rng, n, lambda f: _bb_psd(f, tilt, 1500.0, 0.50, 15.0, 120.0, 9000.0))
    hi = _shaped_noise(rng, n, lambda f: _bb_psd(f, tilt, 5200.0, 0.22, 6.0, 1500.0, 14000.0))
    mech = _shaped_noise(rng, n, lambda f: _bb_psd(f, tilt, 350.0, 0.30, 8.0, 80.0, 2500.0))
    e_lo = 10 ** ((BB_LO_DB + unit["bb_db"] + BB_LO_PER_STEP * tk["sidx"]) / 20) * tk["sf_bb"] * tk["bump"]
    e_hi = 10 ** ((BB_HI_DB + unit["bb_db"] + BB_HI_PER_STEP * tk["sidx"]) / 20) * tk["sf_bb"] * tk["bump"]
    e_me = 10 ** ((BB_MECH_DB + unit["bb_db"] + BB_MECH_PER_STEP * tk["sidx"]) / 20) * tk["sf_bb"] * tk["bump"]
    x += _interp(tk, e_lo) * lo + _interp(tk, e_hi) * hi + _interp(tk, e_me) * mech
    # 시작 '툭' + 낮은 덜컹(전류가 처음 들어가는 순간) — 첫 단 rms 대비 BURST_DB
    i0 = tk["onset_i"]
    a, b = _steady(tk, 0, n)
    ref = np.sqrt(np.mean(x[a:b] ** 2)) if b > a else 0.1
    L = int(0.6 * SR)
    tb = np.arange(L) / SR
    knock = _shaped_noise(rng, L, lambda f: _bb_psd(f, 0.0, 1300.0, 0.35, 10.0, 200.0, 6000.0))
    knock = knock * np.exp(-tb / BURST_TAU_S)
    knock += 0.8 * np.sin(2 * np.pi * take["thump_hz"] * tb) * np.exp(-tb / 0.05)
    k80 = int(0.08 * SR)
    knock *= ref * 10 ** (BURST_DB / 20) / (np.sqrt(np.mean(knock[:k80] ** 2)) + 1e-12)
    end = min(n, i0 + L)
    x[i0:end] += knock[:end - i0]
    return x


# ── 불량 ─────────────────────────────────────────────────────────
def _impact_kernel(rng, unit):
    L = int(0.014 * SR)
    t = np.arange(L) / SR
    k = np.zeros(L)
    for f, tau, amp, d in zip(unit["imp_f"], IMPACT_TAU_MS, IMPACT_AMP, IMPACT_DELAY_MS):
        td = t - d * 1e-3
        k += (td >= 0) * amp * np.exp(-np.maximum(td, 0) / (tau * 1e-3)) * np.sin(
            2 * np.pi * f * td + rng.uniform(0, 2 * np.pi))
    k[:3] += rng.normal(0, 0.6, 3)              # 짧은 광대역 '딱'
    c = IMPACT_SOFTCLIP * np.max(np.abs(k))
    k = c * np.tanh(k / c)
    return k / np.sqrt(np.sum(k ** 2))


def _bg_frame_energy(x):
    """1–12 kHz 배경의 2.5 ms frame 에너지(0.25 s 이동 중앙값)."""
    n = len(x)
    nf = sfft.next_fast_len(n, real=True)
    X = sfft.rfft(x, nf)
    f = sfft.rfftfreq(nf, 1.0 / SR)
    X[(f < 1000.0) | (f > 12000.0)] = 0.0
    y = sfft.irfft(X, nf)[:n]
    g = int(round(IMPACT_FRAME_S * SR))
    e = np.sum(y[: n // g * g].reshape(-1, g) ** 2, axis=1)
    return ndimage.median_filter(e, size=101, mode="nearest"), g


def _impacts(rng, x, tk, unit, per_rev, ratio):
    """회전에 묶인 주기 충격: 결함 위상 per_rev·φ/2π 가 정수를 지날 때마다 하나, 미끄럼 ±2 %, 하중 구역 변조."""
    n = len(x)
    e_bg, g = _bg_frame_energy(x)
    cyc = np.floor(per_rev * tk["phi"] / (2 * np.pi))
    idx = np.nonzero(np.diff(cyc) > 0)[0] + 1
    out = np.zeros(n)
    if idx.size == 0:
        return out
    fr_at = np.interp(idx / SR, tk["tc"], tk["fr_c"])
    period = 1.0 / np.maximum(per_rev * fr_at, 1e-3)
    idx = idx + np.round(rng.normal(0, 0.02, idx.size) * period * SR).astype(int)
    var = np.clip(1.0 + 0.10 * rng.standard_normal(idx.size), 0.75, 1.2)
    zone = 1.0 + 0.1 * np.cos(tk["phi"][np.clip(idx, 0, n - 1)] + rng.uniform(0, 2 * np.pi))
    kernels = [_impact_kernel(rng, unit) for _ in range(3)]
    pick = rng.integers(0, 3, idx.size)
    sf = np.interp(idx / SR, tk["tc"], tk["sf"])
    L = len(kernels[0])
    for i, v, z, p, s in zip(idx, var, zone, pick, sf):
        if i < 0 or i + L >= n:
            continue
        e = e_bg[min(i // g, len(e_bg) - 1)]
        out[i:i + L] += np.sqrt(ratio * e) * v * z * np.sqrt(s) * kernels[p]
    return out


def _tone(rng, x, tk):
    """비정수 차수 지속음(기본음 + 2배음) — 단마다 그 주파수 근처 광대역 바닥 위 TONE_PARTS dB(4096-pt bin 하나 기준)."""
    n = len(x)
    bw = SR / 4096.0
    out = np.zeros(n)
    for mult, snr_db in TONE_PARTS:
        amp = np.zeros(N_STEPS)
        for k in range(N_STEPS):
            a, b = _steady(tk, k, n)
            fk = mult * TONE_ORDER * tk["rpm"][k] / 60.0
            if b - a < 4096:
                amp[k] = amp[k - 1] if k else 0.0
                continue
            f, pxx = signal.welch(x[a:b], fs=SR, nperseg=4096, noverlap=2048)
            sel = (f > 0.93 * fk) & (f < 1.07 * fk)
            amp[k] = np.sqrt(2 * np.median(pxx[sel]) * bw * 10 ** (snr_db / 10))
        # 단 경계에서 부드럽게 바뀌는 진폭 곡선(가속 시작에 맞춤)
        env = np.full(len(tk["tc"]), amp[0])
        for k in range(1, N_STEPS):
            env += (amp[k] - amp[k - 1]) * _smooth((tk["tr"] - tk["starts"][k]) / 0.1)
        out += _interp(tk, env * tk["sf"]) * np.sin(mult * TONE_ORDER * tk["phi"] + rng.uniform(0, 2 * np.pi))
    return out


def _hiss(rng, x, tk):
    """3–7 kHz 쉭 소리 — 모터 시작 HISS_FROM_S 뒤부터, 단마다 그 대역 모터 power 의 (10^(6/10) - 1) 배."""
    n = len(x)
    lo, hi = HISS_BAND
    edge = 2 ** (1 / 12)

    def psd(f):
        up = _smooth((f - lo / edge) / (lo - lo / edge))
        down = 1.0 - _smooth((f - hi) / (hi * edge - hi))
        return np.maximum(up * down, 0.0) + 1e-12

    noise = _shaped_noise(rng, n, psd)
    in_band = band_power(noise, lo, hi)
    want = np.zeros(N_STEPS)
    for k in range(N_STEPS):
        a, b = _steady(tk, k, n)
        want[k] = band_power(x[a:b], lo, hi) * (10 ** (HISS_GAIN_DB / 10) - 1.0) if b > a else 0.0
    env = np.full(len(tk["tc"]), want[0])
    for k in range(1, N_STEPS):
        env += (want[k] - want[k - 1]) * _smooth((tk["tr"] - tk["starts"][k]) / 0.1)
    env = np.sqrt(np.maximum(env, 0.0) / in_band) * _smooth((tk["tr"] - HISS_FROM_S) / 0.10)
    flutter = 1.0 + 0.15 * _lowpass_noise(rng, len(tk["tc"]), CTRL / SR, 2.0, 8.0)
    env *= flutter / np.sqrt(1.0 + 0.15 ** 2)
    return _interp(tk, env) * noise


# ── 방 · 녹음 경로 ───────────────────────────────────────────────
def _acoustics(rng, x, take):
    """약한 방 잔향(마이크가 모터 가까이) + 재장착 EQ(대역별 ±0.8 dB 이내, log 주파수 위 완만한 곡선)."""
    n = len(x)
    L = int(RIR_S * SR)
    t = np.arange(L) / SR
    tail = rng.standard_normal(L) * np.exp(-6.908 * t / RT60_S)
    tail[: int(0.003 * SR)] = 0.0
    rir = tail * np.sqrt(10 ** (REVERB_DB / 10) / np.sum(tail ** 2))
    rir[0] += 1.0
    y = signal.fftconvolve(x, rir)[:n]
    nf = sfft.next_fast_len(n + 8192, real=True)
    f = sfft.rfftfreq(nf, 1.0 / SR)
    u = np.clip(np.log(np.maximum(f, 50.0) / 50.0) / np.log(240.0), 0.0, 1.0)
    def curve(v):
        return sum(c * np.cos(np.pi * (i + 1) * v + p) for i, (c, p) in enumerate(zip(take["eq_c"], take["eq_ph"])))

    g = curve(u) * take["eq_max_db"] / (np.max(np.abs(curve(np.linspace(0, 1, 512)))) + 1e-12)
    return sfft.irfft(sfft.rfft(y, nf) * 10 ** (g / 20), nf)[:n]


def _room(rng, n, target_a_db, take):
    """방 소음: pink 바탕(저역 우르릉, 3 kHz 위로 조용) · 60 Hz 웅 소리와 배음 · 1.2 kHz 삐 소리. A-weighted 크기를 맞춘다."""
    t = np.arange(n) / SR

    def psd(f):
        f = np.maximum(f, 1.0)
        bump = 10 ** (ROOM_RUMBLE_DB * np.exp(-0.5 * ((np.log10(f) - np.log10(70.0)) / 0.25) ** 2) / 10)
        return bump / f / (1 + (ROOM_HP_HZ / f) ** 4) / (1 + (f / 3000.0) ** 2)

    y = _shaped_noise(rng, n, psd)
    y *= 1.0 + 0.10 * np.sin(2 * np.pi * 0.13 * t + rng.uniform(0, 6.3)) * np.sin(2 * np.pi * 0.047 * t)
    mains = ROOM_HUM_HZ * (1 + rng.normal(0, 0.0003))
    wav = 1.0 + 0.03 * np.sin(2 * np.pi * 0.2 * t + rng.uniform(0, 6.3))
    for h, db in enumerate(ROOM_HUM_DB, start=1):
        a = np.sqrt(2) * 10 ** ((db + take["hum_db"]) / 20)
        y += a * wav * np.sin(2 * np.pi * h * mains * t + rng.uniform(0, 6.3))
    y += np.sqrt(2) * 10 ** ((ROOM_BEEP_DB + take["beep_db"]) / 20) * np.sin(
        2 * np.pi * ROOM_BEEP_HZ * t + rng.uniform(0, 6.3))
    return y * 10 ** ((target_a_db - level_a_db(y)) / 20)


# ── 세트 만들기 ─────────────────────────────────────────────────
def _make_motor(spec, seed, prog, n, ref_db=None):
    rng = np.random.default_rng([seed, spec.idx])
    unit = _unit(rng)
    take = _take(rng, headless=spec.id in HEADLESS)
    if spec.kind in ("tick", "faint"):
        unit["level_db"] = 0.0
    onset_i = int(round(take["onset_s"] * SR))
    tk = _tracks(rng, n, onset_i, prog, unit, take)
    x = _motor_dry(rng, n, tk, unit, take)
    defect = None
    if spec.kind == "tick":
        x = x + _impacts(rng, x, tk, unit, TICK_PER_REV, TICK_RATIO)
        defect = {"type": "impacts", "per_rev": TICK_PER_REV, "frame_energy_ratio": TICK_RATIO,
                  "loudness": "normal_median"}
    elif spec.kind == "faint":
        r = TICK_RATIO * 10 ** (-FAINT_BELOW_DB / 10)
        x = x + _impacts(rng, x, tk, unit, TICK_PER_REV, r)
        defect = {"type": "impacts", "per_rev": TICK_PER_REV, "frame_energy_ratio": round(r, 3)}
    elif spec.kind == "loud":
        x = x + _impacts(rng, x, tk, unit, LOUD_PER_REV, LOUD_RATIO)
        defect = {"type": "loud", "gain_db": LOUD_GAIN_DB, "per_rev": LOUD_PER_REV,
                  "frame_energy_ratio": LOUD_RATIO}
    elif spec.kind == "tone":
        x = x + _tone(rng, x, tk)
        defect = {"type": "tone", "order": TONE_ORDER, "harmonics": [m for m, _ in TONE_PARTS],
                  "snr_db": [v for _, v in TONE_PARTS]}
    elif spec.kind == "hiss":
        x = x + _hiss(rng, x, tk)
        defect = {"type": "hiss", "band_hz": list(HISS_BAND), "gain_db": HISS_GAIN_DB, "from_s": HISS_FROM_S}
    x = _acoustics(rng, x, take) * 10 ** (unit["level_db"] / 20)
    if spec.kind == "tick":                       # 충격을 넣고도 전체 크기는 정상 중앙값 그대로
        x *= 10 ** ((ref_db - run_level_db(x, onset_i)) / 20)
    elif spec.kind == "loud":
        x *= 10 ** ((ref_db + LOUD_GAIN_DB - run_level_db(x, onset_i)) / 20)
    return {"x": x, "rng": rng, "take": take, "tk": tk, "onset_i": onset_i, "defect": defect}


def _intent(kind):
    """이 예시가 무엇을 보이려고 만들어졌는지(selftest 가 엔진과 맞대 본다). 성능 주장이 아니다."""
    return {"normal": {"range": "in", "axis": None, "also": []},
            "tick": {"range": "out", "axis": "perc", "also": []},
            "tone": {"range": "out", "axis": "tone", "also": []},
            "hiss": {"range": "out", "axis": "sharp", "also": []},
            "loud": {"range": "out", "axis": "loud", "also": ["perc"]},
            "faint": {"range": "in", "axis": None, "also": []}}.get(kind)


def _write_wav(path, x):
    """16-bit mono PCM, 원자적으로 바꿔 쓴다(읽는 쪽이 반쯤 쓴 파일을 보지 않게)."""
    pcm = np.clip(np.round(np.asarray(x, np.float64) * 32767.0), -32767, 32767).astype("<i2")
    tmp = path.with_name(path.name + ".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def _r(v, nd=3):
    return None if v is None else round(float(v), nd)


def _listed_files(out):
    """WAV file names the manifest in `out` lists (plain names only) — empty set when there is no readable manifest."""
    try:
        man = json.loads((Path(out) / MANIFEST).read_text(encoding="utf-8"))
        names = {str(it.get("file")) for it in man.get("items", []) if isinstance(it, dict) and it.get("file")}
    except Exception:
        return set()
    return {n for n in names if n.endswith(".wav") and Path(n).name == n}


def generate(out_dir, seed, log=print):
    """Write one example set (14 WAV files + examples.json) into out_dir. Returns the manifest dict."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    before = _listed_files(out)                  # 이전 세트가 적어 둔 파일 — 이번에 안 쓰는 것은 끝에서 지운다
    seed = int(seed)
    prog = program(seed)
    n = int(round(FILE_S * SR))
    motors = {}
    normals = [s for s in ITEMS if s.role == "normal"]
    for s in normals:
        motors[s.id] = _make_motor(s, seed, prog, n)
    ref_db = float(np.median([run_level_db(motors[s.id]["x"], motors[s.id]["onset_i"]) for s in normals]))
    for s in ITEMS:
        if s.role == "fault":
            motors[s.id] = _make_motor(s, seed, prog, n, ref_db)
    room_db = ref_db - ROOM_BELOW_DB
    mixes = {}
    for s in ITEMS:
        if s.role == "noise":
            rng = np.random.default_rng([seed, s.idx])
            var = _take(rng, headless=True)
            mixes[s.id] = _room(rng, int(round(NOISE_S * SR)), room_db + 0.3 * var["room_db"], var)
        else:
            m = motors[s.id]
            mixes[s.id] = m["x"] + _room(m["rng"], n, room_db + m["take"]["room_db"], m["take"])
    # 세트 전체 이득 하나: 정상 peak 중앙값 -> -6 dBFS, 어떤 파일도 -1 dBFS 를 넘지 않게
    peaks = {k: float(np.max(np.abs(v))) for k, v in mixes.items()}
    med_peak = float(np.median([peaks[s.id] for s in normals]))
    gain = 10 ** (PEAK_TARGET_DBFS / 20) / med_peak
    loudest = max(peaks, key=peaks.get)
    over = 20 * np.log10(peaks[loudest] * gain) - PEAK_MAX_DBFS
    if over > 0:
        gain *= 10 ** (-over / 20)
        if log and over >= 0.05:
            log(f"  note: set gain lowered by {over:.1f} dB so {loudest} peaks at {PEAK_MAX_DBFS:.1f} dBFS "
                f"(normal median peak {20 * np.log10(med_peak * gain):.1f} dBFS)")
    items = []
    for s in ITEMS:
        y = mixes[s.id] * gain
        path = out / f"{s.id}.wav"
        _write_wav(path, y)
        # stored 는 칸만 남긴다(늘 false) — 읽는 쪽의 모양을 깨지 않으려는 것이고, 어떤 예시에도 표시를 달지 않는다
        entry = {"id": s.id, "file": path.name, "role": s.role, "kind": s.kind, "use": s.use,
                 "label": s.label, "stored": False, "seed": [seed, s.idx],
                 "dur_s": round(len(y) / SR, 3), "onset_s": None, "quiet_head": None, "lead_s": None,
                 "steps_s": None, "rpm": None, "defect": None, "intent": _intent(s.kind),
                 "note": NOTES[s.kind]}
        peak_db = 20 * np.log10(np.max(np.abs(y)) + 1e-12)
        if s.role == "noise":
            msg = f"  {path.name:<18} {len(y) / SR:5.1f} s  peak {peak_db:6.1f} dBFS  A {level_a_db(y):6.1f} dB"
        else:
            m = motors[s.id]
            tk = m["tk"]
            entry.update({"onset_s": _r(m["onset_i"] / SR), "quiet_head": s.id not in HEADLESS,
                          "lead_s": _r(tk["lead"]), "steps_s": [_r(v) for v in tk["starts"]],
                          "rpm": [_r(v, 1) for v in tk["rpm"]], "defect": m["defect"]})
            if s.id in HEADLESS:
                entry["note"] = NOTES[s.kind] + " The recording starts together with the motor (no quiet head)."
            msg = (f"  {path.name:<18} {len(y) / SR:5.1f} s  peak {peak_db:6.1f} dBFS  "
                   f"A {run_level_db(y, m['onset_i']):6.1f} dB  onset {m['onset_i'] / SR:4.2f} s  "
                   f"lead {tk['lead']:4.2f} s")
        items.append(entry)
        if log:
            log(msg)
    manifest = {
        "generator": GENERATOR, "version": GEN_VERSION, "seed": seed, "sr": SR,
        "pre_s": PRE_S, "run_s": RUN_S, "file_s": FILE_S, "noise_s": NOISE_S,
        "note": "Synthetic motor runs written by tools/make_examples.py; no recorded audio. "
                "Times in seconds; onset_s is the motor start inside the file, steps_s are the starts of the "
                "11 speed steps counted from the motor start.",
        "level": {"normal_peak_dbfs": _r(20 * np.log10(med_peak * gain), 2), "target_peak_dbfs": PEAK_TARGET_DBFS,
                  "max_peak_dbfs": PEAK_MAX_DBFS, "set_gain_db": _r(20 * np.log10(gain), 2),
                  "room_below_normal_db": ROOM_BELOW_DB},
        "program": {"rpm": [_r(v, 1) for v in prog["rpm"]], "dwell_s": [_r(v) for v in prog["dwell"]]},
        "items": items,
        "presets": {k: {"noise": v["noise"],
                        "normals": [{"id": i, "label": lb} for i, lb in v["normals"]],
                        "faults": [{"id": i, "label": lb} for i, lb in v["faults"]]}
                    for k, v in PRESETS.items()},
        "test_inputs": list(TEST_INPUTS),
    }
    tmp = out / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(tmp, out / MANIFEST)              # manifest 는 마지막에 — 있으면 세트가 다 쓰였다는 뜻
    # 이름이 바뀐 예시의 옛 파일을 남기지 않는다. 지우는 것은 이전 manifest 가 적어 둔(= 이 생성기가 만든) WAV 뿐이다.
    stale = sorted(before - {it["file"] for it in items})
    for name in stale:
        try:
            (out / name).unlink()
        except OSError:
            pass
    if stale and log:
        log(f"  removed {len(stale)} file(s) of the previous set that are no longer generated: {', '.join(stale)}")
    return manifest


def verify(out_dir):
    """Check an existing set (manifest + every listed file: readable, 48 kHz, mono, 16-bit, duration).

    Returns a list of problems (empty = OK). Never raises — doctor · setup 이 그대로 부를 수 있다.
    """
    out = Path(out_dir)
    try:
        man = json.loads((out / MANIFEST).read_text(encoding="utf-8"))
        items = man["items"]
        if not isinstance(items, list) or not items:
            return ["manifest has no items"]
    except Exception as e:                       # 없음 · 깨짐 · 형식 다름
        return [f"{MANIFEST} unreadable ({type(e).__name__})"]
    problems = []
    for it in items:
        try:
            name, want = str(it["file"]), float(it["dur_s"])
        except Exception:
            problems.append("manifest item without file / dur_s")
            continue
        if not name or name != Path(name).name or name.startswith("."):
            problems.append(f"{name!r}: not a plain file name")
            continue
        try:
            with wave.open(str(out / name), "rb") as w:
                sr, ch, sw, nfr = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
                data = w.readframes(nfr)
        except Exception as e:
            problems.append(f"{name}: unreadable ({type(e).__name__})")
            continue
        if sr != SR or ch != 1 or sw != 2:
            problems.append(f"{name}: {sr} Hz, {ch} ch, {8 * sw}-bit (want {SR} Hz mono 16-bit)")
        elif len(data) != nfr * 2 or abs(nfr / sr - want) > 0.01:
            problems.append(f"{name}: {len(data) // 2 / sr:.2f} s of audio (want {want:.2f} s)")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(prog="make_examples",
                                 description="Write the synthetic motor examples "
                                             "(48 kHz mono 16-bit WAV files + examples.json).")
    ap.add_argument("--out", type=Path, default=None,
                    help="output folder (default: web/assets/examples, or the selftest folder with --selftest-set)")
    ap.add_argument("--seed", type=int, default=None,
                    help=f"set seed (default {EXAMPLES_SEED}; {SELFTEST_SEED} with --selftest-set)")
    ap.add_argument("--selftest-set", action="store_true",
                    help="write the selftest set (another seed) instead of the demo set")
    ap.add_argument("--verify", action="store_true",
                    help="only check an existing set (manifest, format, duration); exit code 1 on problems")
    ap.add_argument("--quiet", action="store_true", help="print the summary line only")
    a = ap.parse_args(argv)
    out = a.out if a.out is not None else Path(C.SELFTEST_DIR if a.selftest_set else C.EXAMPLES_DIR)
    seed = a.seed if a.seed is not None else (SELFTEST_SEED if a.selftest_set else EXAMPLES_SEED)
    if a.verify:
        problems = verify(out)
        for p in problems:
            print(f"examples: {p}")
        print(f"examples: {'OK' if not problems else 'PROBLEMS'} in {out}"
              + ("" if not problems else " - regenerate with: python tools/make_examples.py"))
        return 0 if not problems else 1
    t0 = time.monotonic()
    try:
        man = generate(out, seed, log=None if a.quiet else print)
    except OSError as e:
        print(f"examples: cannot write to {out}: {e}")
        return 1
    print(f"examples: wrote {len(man['items'])} files + {MANIFEST} to {out} "
          f"(seed {seed}, {time.monotonic() - t0:.1f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

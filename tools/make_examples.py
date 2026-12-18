"""Synthetic motor examples for the demo — 내장 합성 예시 (녹음이 아니다, 전부 합성).

일정한 속도로 도는 작은 모터를 방 안의 마이크로 녹음한 것처럼 만든다. 모든 모터 파일은 모터가 이미 돌고 있는 상태로 시작해
끝까지 그대로 간다 — 조용한 머리 · 시작 '툭' · spin-up · 속도 계단이 없다(처음 · 끝 20 ms fade 만 있다).
- 모델(세트 공통, seed 로 정함): 같은 세트의 모터는 모두 같은 설계다. 정격 회전은 28.9 · 34.7 Hz(1732 · 2080 rpm) 가운데 하나 —
  전기 차수 줄이 모두 분석 대역(50 Hz–12 kHz log 30대역)과 3–7 kHz 대역의 경계에서 3.4 % 떨어지는 속도들이다(아래 RATED_MARGIN).
- 모터: 회전 차수(1–3배) · 전기 차수(6의 배수, 한 바퀴 주기 변조로 ±1배 곁띠) · PWM 고음(7.8 kHz, ±2·전기 주파수 곁띠) ·
  광대역 소음 두 갈래(저역 · 고역, 개체마다 기울기와 공진이 다르고 한 바퀴 주기로 조금 출렁인다) · 약한 방 잔향.
- 속도: 개체마다 일정. 아주 작은 흔들림(0.1–0.3 %, 느린 random walk)과 느린 drift(±0.15 % 이내)만 있다 —
  10초 어디를 잘라도 앞 1/3 과 뒤 1/3 의 회전수 차이는 0.5 % 안쪽, A-weighted 크기 차이는 1 dB 안팎이다(엔진의 한계는 3 % · 3 dB).
- 모터 자신의 퍼짐: 차수 크기 · 곁띠 깊이 · 광대역 크기 · 한 바퀴 출렁임 · 전체 크기가 수십 초에 걸쳐 조금씩 움직인다.
  같은 모터를 한 번 더 녹음해도 이 움직임 안에 든다(장면 S 의 잣대).
- 방: 60 Hz 웅 소리와 배음 · pink 배경(저역 우르릉 · 조용한 고음) · 다른 장비의 1.2 kHz 삐 소리. 녹음마다 따로 만든다.
- 개체 차이(장면 M): 차수 크기 · 곁띠 깊이 · 광대역 크기와 기울기 · 공진 위치 · 회전수(±1.5 % 이내) · 전체 크기(±0.6 dB) ·
  그 모터 자리의 잔향.
- 녹음 차이(같은 모터를 다시 녹음): 방 소음을 새로 만들고, 마이크 자리가 조금 달라진다(완만한 EQ ±0.15 dB 이내 +
  잔향 꼬리의 10 %) · 회전수 ±0.08 % 이내. 일부러 작게 잡았다 — 같은 모터의 다른 녹음은 '같다'로 읽혀야 한다.
- 레벨: 세트 전체에 이득 하나(정상 녹음 peak 의 중앙값 = -6 dBFS, 어떤 파일도 -1 dBFS 를 넘지 않게). 파일마다 정규화하지
  않는다 — 크기가 5축의 하나이고, '+4 dB 큰 소리' 예시와 개체 간 크기 차이가 정규화로 지워지기 때문.
세트(WAV 23개):
  room_noise 10 s
  장면 S(모터 한 대, motor = "motorA"): motorA_ref 60 s(기준 녹음) · motorA_later 30 s(같은 모터, 다른 녹음) ·
    motorA_tick / _tone / _hiss / _loud / _wobble 30 s(같은 모터에 변화 하나) · motorA_faint 30 s(모터 자신의 퍼짐 안의 작은 변화)
  장면 M(같은 모델 여덟 대): normal_01..08 30 s · fault_tick / _tone / _hiss / _loud / _wobble / _faint 30 s(각각 다른 개체)
변화(kind):
  tick    0.6/rev 주기 충격(15–30 회/s, '탁탁'). 전체 A-weighted 크기는 변화 없는 모터에 맞춘다.
  tone    비정수 차수(62.3배) 지속음 + 약한 2배음.
  hiss    3–7 kHz 에 쉭 소리 — 녹음 내내, 그 대역 합이 +6 dB.
  loud    큰 소리: 전체 +4 dB(A-weighted) + 거친 충격(1.5/rev).
  wobble  회전수가 ±1.5 % 로 3–5 Hz 출렁인다(평균은 그대로 — 10초 단위의 앞뒤 회전수 차이는 생기지 않는다).
          1초 단위 대역 크기에는 거의 드러나지 않는다(회전 흔들림 축 · 음색의 떨림으로 드러난다).
  faint   tick 과 같은 충격을 24 dB 약하게 — 퍼짐 안에 남도록 만든 미약 견본(FAINT_BELOW_DB).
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

GENERATOR, GEN_VERSION = "make_examples", 3     # 3: 일정 속도 모터(계단 · 기동 · 조용한 머리 없음) · 장면 S / M · motor 칸
MANIFEST = "examples.json"
SR = int(C.SR)
EXAMPLES_SEED = int(getattr(C, "EXAMPLES_SEED", 20261213))
SELFTEST_SEED = int(getattr(C, "SELFTEST_SEED", 20261214))

# ════════════════════════════════════════════════════════════════
# 예시 레시피 (example recipe) — 합성 소리의 정의. 판정 파라미터가 아니다.
# ════════════════════════════════════════════════════════════════
# 길이
NOISE_S = 10.0                         # 방 소음 파일
REF_S = 60.0                           # 장면 S 의 기준 녹음(겹치지 않는 10초 단위 6개)
TAKE_S = 30.0                          # 그 밖의 모든 모터 녹음
FADE_S = 0.020                         # 파일 처음 · 끝 fade — 모터는 이미 돌고 있다, 딸깍 소리만 막는다
LEAD_S = 0.5                           # 파일 앞에 더 만들었다가 잘라내는 구간 — 잔향이 이미 차 있는 상태로 시작한다
# 모델(세트 공통 — seed 로 정함) · 속도
ROT_HZ_RANGE = (26.0, 45.0)            # 정격 회전 주파수를 고르는 범위(1560–2700 rpm) — 개체 ±1.5 % 를 더해도 25–50 Hz 안
BAND_GRID = (50.0, 12000.0, 30)        # 분석 대역 격자(50 Hz–12 kHz log 30대역 — 화면 · 엔진이 쓰는 것과 같다)
RATED_MARGIN = 0.03                    # 정격 속도에서 전기 차수 줄은 모두 대역 경계에서 이만큼(상대) 넘게 떨어져 있어야 한다.
#   줄이 경계에 걸치면 0.1 % 의 속도 차이로 이웃한 두 대역이 몇 dB 씩 오간다(같은 모터의 두 녹음도, 개체끼리도).
#   속도가 일정한 모터라 줄이 한자리에 머물기 때문이다. 차수가 배수 관계라 이런 속도는 범위 안에 몇 개뿐이다(_rated_speeds).
#   경계 = 분석 대역 격자 + 3–7 kHz 대역(HISS_BAND: 쉭 소리 예시와 화면의 민감도 시연이 쓰는 대역)의 두 끝.
#   곁띠(±1배)와 회전 3배 줄까지 모두 피할 수는 없다 — 그 줄들은 약해서 걸쳐도 1 dB 안팎이다.
UNIT_SPEED = (0.007, 0.015)            # 개체 회전수: 표준편차, 상한(±1.5 %)
TAKE_SPEED = (0.0004, 0.0008)          # 같은 모터를 다시 녹음할 때: 표준편차, 상한(±0.08 %) — 느린 drift 의 폭보다 작다
SPEED_JITTER = (0.001, 0.003)          # 회전 흔들림 rms(개체) — 느린 random walk
JITTER_HZ, JITTER_SLOPE = (0.1, 2.0), 2.0   # 그 흔들림의 대역, PSD ∝ f^-2
SPEED_DRIFT, DRIFT_PERIOD_S = 0.0015, (40.0, 90.0)   # 느린 drift: 크기 상한(±0.15 %), 주기
# 모터 소리 (진폭 dB, 6차 = 0 dB 기준)
POLE_PAIRS = 4
ELEC_ORDERS = ((6, -6.0), (12, -7.0), (18, -11.0), (24, -5.0), (36, -10.0), (48, -7.0), (72, -11.0), (108, -13.0))
#   6 x (1 · 2 · 3 · 4 · 6 · 8 · 12 · 18). 96차 대신 108차인 이유: 2배 · 3배 관계인 줄들은 log 대역 위에서 몇 무리로 모이는데,
#   96차만 그 사이 빈 곳에 떨어져 경계까지의 여유를 3.4 % 에서 1.9 % 로 줄인다(개체 속도 차이 ±1.5 % 를 못 담는다).
ROT_ORDERS = ((1, -17.0), (2, -21.0), (3, -31.0))   # 3배 줄은 정격 속도에서 대역 경계 가까이에 온다 — 약하게 둔다
SIDEBAND_DEPTH = (0.20, 0.40)          # 한 바퀴 주기 변조 깊이 -> ±1배 곁띠 약 -14–-20 dB
RES_F = (450.0, 1600.0, 3300.0, 5600.0)   # 하우징 공진(넓은 봉우리) — 차수 크기와 광대역 모양에 함께 걸린다
RES_G = (3.0, 5.0, 4.0, 3.0)              # dB
RES_W = (0.5, 0.4, 0.35, 0.3)             # octave
BB_LO_DB, BB_HI_DB = -5.0, -12.5       # 광대역 두 갈래 rms dB: 저역(120 Hz–9 kHz) · 고역(1.5–14 kHz)
BB_MECH_REL_DB = -7.5                  # 저역 갈래 안의 저 · 중역 기계 소음(350 Hz 근처) — 저역 본체 대비
BB_REV_DEPTH = (0.10, 0.30)            # 광대역이 한 바퀴 주기로 출렁이는 깊이(개체)
PWM_HZ = 7800.0                        # 8 kHz 근처. 곁띠(±8 x 회전, 최대 ±370 Hz)까지 한 대역(6.9–8.3 kHz) 안에 든다
PWM_CARRIER_DB, PWM_SIDE_DB = -25.5, -23.5
COMMUTATION_JITTER_S = (8e-6, 14e-6)   # 전기 차수의 시간 흔들림(rms) — 높은 차수일수록 줄이 퍼진다
COMM_JITTER_HZ = (20.0, 300.0)
# 모터 자신의 퍼짐 — 수십 초에 걸친 느린 움직임(PSD ∝ f^-2 라 대부분 10초보다 느리다. 아래는 표준편차)
WANDER_HZ, WANDER_SLOPE = (0.02, 1.0), 2.0
ORDER_WANDER_DB = 0.4                  # 전기 차수마다 따로
ROT_WANDER_DB = 0.5
SB_WANDER = 0.15                       # 곁띠 깊이(상대)
BB_WANDER_DB = 0.4                     # 광대역 갈래마다 따로
BB_REV_WANDER = 0.35                   # 한 바퀴 출렁임 깊이(상대)
PWM_WANDER_DB = 0.4
LEVEL_WANDER_DB = 0.12                 # 전체 크기
# 개체 차이 (표준편차, 상한)
UNIT_LEVEL_DB = (0.3, 0.6)
UNIT_ORDER_DB = (0.9, 1.8)
UNIT_ROT_DB = (1.0, 2.0)
UNIT_BB_DB = (0.4, 0.8)                # 갈래마다 따로
UNIT_BB_TILT_DB = (0.3, 0.6)           # dB / decade
UNIT_PWM_DB = (0.6, 1.2)
UNIT_RES_F = (0.04, 0.08)              # 공진 위치(상대)
UNIT_RES_G_DB = (0.8, 1.6)
FAULT_UNIT_SCALE = 0.5                 # 장면 M 의 불량 개체는 개체 차이를 절반으로 뽑는다 — 준 변화가 그 예시의 차이가 되도록
#   (정상 개체만큼 넓게 뽑으면 '3–7 kHz +6 dB' 가 개체에 따라 +3.5–+8.5 dB 로 보이고, 미약 견본이 개체 차이만으로 범위 밖에 난다)
# 방 · 녹음
REVERB_DB, RT60_S, RIR_S = -14.0, 0.25, 0.30
PLACE_MIX = 0.1                        # 다시 녹음할 때 잔향 꼬리 중 새로 바뀌는 몫(진폭) — 마이크 자리가 조금 달라진다
PLACE_EQ_DB = (0.05, 0.15)             # 마이크 자리 EQ 최대 크기(녹음마다 이 범위, log 주파수 위 완만한 곡선)
ROOM_BELOW_DB = 21.0                   # 방 소음 = 정상 녹음 A-weighted 중앙값보다 21 dB 아래
ROOM_HUM_HZ = 60.0
ROOM_HUM_DB = (-1.0, -8.0, -14.0, -20.0)  # 60 · 120 · 180 · 240 Hz, pink rms 대비 — 스펙트럼에서 가장 큰 줄
ROOM_BEEP_HZ, ROOM_BEEP_DB = 1200.0, -14.0
ROOM_RUMBLE_DB, ROOM_HP_HZ = 3.0, 30.0   # 저역 우르릉(70 Hz 근처) · 그 아래 차단
ROOM_VAR_DB, ROOM_HUM_VAR_DB, ROOM_BEEP_VAR_DB = 0.15, 0.15, 0.3   # 녹음마다 다른 크기(표준편차)
ROOM_HUM_WANDER_DB = 0.3               # 웅 소리 크기가 한 녹음 안에서 천천히 움직이는 정도
PEAK_TARGET_DBFS = -6.0                # 정상 녹음 peak 중앙값
PEAK_MAX_DBFS = -1.0                   # 세트 안 어떤 파일도 이것을 넘지 않게
# 변화
TICK_PER_REV, TICK_RATIO = 0.6, 12.0   # 충격 1개의 에너지 = 배경 2.5 ms frame 의 12배 (15–30 회/s)
LOUD_GAIN_DB, LOUD_PER_REV, LOUD_RATIO = 4.0, 1.5, 2.2   # 큰 소리: 전체 +4 dB + 거친 충격
FAINT_BELOW_DB = {"S": 24.0, "M": 24.0}   # tick 대비. 장면 S: 잣대가 모터 자신의 퍼짐이라 좁다 — 14 dB 약한 충격은 충격 공진
#   대역(4.4 · 6.3 · 9.1 kHz)을 1.2–1.8 dB 올리는데 그 대역의 10초 단위 퍼짐은 0.2–0.3 dB 다. 24 dB 약하게 해야 그 안에 든다.
#   장면 M: 대역 표로는 14 dB 도 개체 퍼짐 안이지만 embedding(ECHO)은 14 dB 를 알아듣는다(2026-12-17 실측: 14 dB r 2.7 · 2.9,
#   18 dB 1.3 · 0.9, 22 dB 부터는 충격을 아예 뺀 것과 같다). '작은 변화는 안 보인다'를 보이는 견본이라 24 dB 로 둔다.
#   fault_faint 의 개체 번호(46)는 '퍼짐 가운데쯤의 개체'를 골라 둔 것이다 — 26번은 충격이 없어도 정상 여섯 대의 끝자락이라
#   엄격 자리에서 밖으로 나와, 약한 변화와 개체 차이가 섞여 보였다(두 세트에서 8개 번호를 견줌: 46 = 0.68 · 0.64).
TONE_ORDER = 62.3                      # 정격 속도에서 기본음(1.8 · 2.2 kHz) · 2배음(3.6 · 4.3 kHz) 모두 대역 경계에서 7 % 넘게
#   떨어지고, 전기 차수 줄이 없는 대역에 놓인다(줄과 13 % 넘게 떨어짐). 기본음은 3 kHz 아래, 2배음만 3–7 kHz 안이다.
TONE_PARTS = ((1, 28.0), (2, 22.0))    # (배음, 4096-pt bin 하나 대비 그 주파수 광대역 바닥 위 dB) — 기본음 + 2배음
HISS_BAND, HISS_GAIN_DB = (3000.0, 7000.0), 6.0
HISS_FLUTTER = 0.15                    # 쉭 소리 크기의 잔 떨림(2–8 Hz)
WOBBLE_DEPTH, WOBBLE_HZ = 0.015, (3.0, 5.0)   # 회전수 출렁임: ±1.5 %, 빠르기(파일마다 이 범위)
WOBBLE_DEPTH_VAR, WOBBLE_RATE_VAR = 0.10, 0.03   # 출렁임 깊이 · 빠르기의 느린 변동(상대 표준편차)
IMPACT_F = (2600.0, 4300.0, 6600.0, 9200.0)    # 충격이 울리는 구조 공진
IMPACT_TAU_MS = (2.4, 1.8, 1.3, 0.9)           # 울림 감쇠 — 에너지 대부분이 2.5 ms frame 하나 안에 든다
IMPACT_AMP = (0.8, 1.0, 0.7, 0.4)
IMPACT_DELAY_MS = (0.0, 0.12, 0.25, 0.40)     # 모드가 한 점에 겹쳐 튀지 않게
IMPACT_SOFTCLIP = 0.35                        # 충격 끝을 무디게(봉우리의 이 비율에서 tanh) — 에너지는 거의 그대로, peak 는 약 6 dB 낮게
IMPACT_FRAME_S = 0.0025

CTRL = 48                              # 제어 격자 1 ms (속도 · 진폭 곡선)
DT = CTRL / SR
LEAD_N = int(round(LEAD_S * SR))
UNIT_STREAM = 100                      # 개체의 난수 흐름 번호 = 100 + 개체 번호(녹음의 흐름 번호와 겹치지 않는다)
_RAMP = np.arange(CTRL) / CTRL
_FG = np.geomspace(1.0, SR / 2.0, 2048)   # 완만한 PSD 곡선을 계산해 두는 log 주파수 격자


class Spec:
    __slots__ = ("id", "role", "kind", "scene", "motor", "use", "label", "idx", "unit", "dur")

    def __init__(self, id_, role, kind, scene, motor, use, label, idx, unit, dur):
        self.id, self.role, self.kind, self.scene, self.motor = id_, role, kind, scene, motor
        self.use, self.label, self.idx, self.unit, self.dur = use, label, idx, unit, dur


# idx = 이 녹음의 난수 흐름 번호(0 = 모델). unit = 개체 번호(같은 번호 = 같은 모터). 항목을 더해도 다른 항목의 소리는 바뀌지 않는다.
# kind = 그 소리의 종류(화면의 짧은 설명이 이 코드를 읽는다): room · normal · tick · tone · hiss · loud · wobble · faint.
# role 은 noise · normal · fault 셋뿐이다(motorA 에 변화를 준 파일도 fault).
CHANGES = ("tick", "tone", "hiss", "loud", "wobble", "faint")
ITEMS = (
    Spec("room_noise", "noise", "room", None, None, "room", "room", 1, None, NOISE_S),
    Spec("motorA_ref", "normal", "normal", "S", "motorA", "reference", "A", 2, 0, REF_S),
    Spec("motorA_later", "normal", "normal", "S", "motorA", "test", "A2", 3, 0, TAKE_S),
    *[Spec(f"motorA_{k}", "fault", k, "S", "motorA", "test", f"A+{k}", 4 + i, 0, TAKE_S)
      for i, k in enumerate(CHANGES)],
    *[Spec(f"normal_{i:02d}", "normal", "normal", "M", f"normal_{i:02d}", "reference" if i <= 6 else "test",
           f"N{i}", 10 + i, i, TAKE_S) for i in range(1, 9)],
    Spec("fault_tick", "fault", "tick", "M", "fault_tick", "sample", "F2", 21, 21, TAKE_S),
    Spec("fault_tone", "fault", "tone", "M", "fault_tone", "sample", "F1", 22, 22, TAKE_S),
    Spec("fault_hiss", "fault", "hiss", "M", "fault_hiss", "sample", "F3", 23, 23, TAKE_S),
    Spec("fault_loud", "fault", "loud", "M", "fault_loud", "sample", "F5", 24, 24, TAKE_S),
    Spec("fault_wobble", "fault", "wobble", "M", "fault_wobble", "sample", "F6", 25, 25, TAKE_S),
    Spec("fault_faint", "fault", "faint", "M", "fault_faint", "sample", "F4", 46, 46, TAKE_S),
)

# 예시 묶음. 묶음은 id 와 이름만 적는다. base = 장면 S(모터 한 대의 기준 녹음), range = 장면 M(정상 여섯 대).
_N6 = [(f"normal_{i:02d}", f"N{i}") for i in range(1, 7)]
PRESETS = {
    "base": {"noise": "room_noise", "normals": [("motorA_ref", "A")], "faults": []},
    "range": {"noise": "room_noise", "normals": _N6, "faults": []},
    "faults": {"noise": "room_noise", "normals": [],
               "faults": [("fault_tone", "F1"), ("fault_tick", "F2"), ("fault_hiss", "F3"),
                          ("fault_faint", "F4"), ("fault_loud", "F5")]},
    "range_samples": {"noise": "room_noise", "normals": _N6,
                      "faults": [("fault_tick", "F1"), ("fault_loud", "F2"), ("fault_tone", "F3"),
                                 ("fault_faint", "F4")]},
    "clear": {"noise": None, "normals": [], "faults": []},
}
# 살펴보라고 만든 파일: 장면 S = motorA 의 다른 녹음과 변화들, 장면 M = 기준에 안 넣는 정상 둘과 불량들
TEST_INPUTS = ("motorA_later", *[f"motorA_{k}" for k in CHANGES],
               "normal_07", "normal_08", *[f"fault_{k}" for k in CHANGES])

NOTE_ROOM = ("Room noise only: mains hum at 60 Hz with harmonics, a pink background with low rumble and quiet highs, "
             "and a faint steady 1.2 kHz tone from other equipment.")
NOTE_NORMAL = {
    "motorA_ref": "Motor A running at a constant speed: the reference take.",
    "motorA_later": "Motor A again in another take: new room noise and a slightly different microphone placement.",
    None: "A normal motor of the model running at a constant speed.",
}
NOTE_HEAD = {"S": "Motor A in another take with one change: ", "M": "Another unit of the model: "}
NOTE_CHANGE = {
    "tick": "short periodic impacts at 0.6 per revolution (15-30 per second); "
            "overall A-weighted loudness kept equal to the unchanged motor.",
    "tone": f"an added steady tone at a non-integer order ({TONE_ORDER} x rotation) with a weaker 2nd harmonic.",
    "hiss": "hiss added in 3-7 kHz over the whole take; that band is 6 dB higher.",
    "loud": "4 dB louder overall (A-weighted) with rough impacts at 1.5 per revolution.",
    "wobble": "the rotation speed swings by about 1.5 percent each way, 3 to 5 times per second; "
              "the average speed is unchanged.",
    "faint": "the periodic impacts of the tick example, about {db:.0f} dB weaker.",
}


def _note(s):
    if s.role == "noise":
        return NOTE_ROOM
    if s.kind == "normal":
        return NOTE_NORMAL.get(s.id, NOTE_NORMAL[None])
    return NOTE_HEAD[s.scene] + NOTE_CHANGE[s.kind].format(db=FAINT_BELOW_DB[s.scene])


# ── 작은 도구 ───────────────────────────────────────────────────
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


def _noise(rng, n, psd):
    """정상(stationary) 잡음 — 주파수 영역에서 바로 만든다(복소 정규 x sqrt(psd)). rms 1.

    psd 는 함수 f -> PSD(완만한 곡선이어야 한다: log 격자 _FG 에서 계산해 보간한다).
    """
    nf = sfft.next_fast_len(n, real=True)
    k = nf // 2 + 1
    X = np.empty(k, np.complex128)
    X.real = rng.standard_normal(k)
    X.imag = rng.standard_normal(k)
    X *= np.sqrt(np.interp(sfft.rfftfreq(nf, 1.0 / SR), _FG, psd(_FG)))
    X[0] = 0.0
    y = sfft.irfft(X, nf)[:n]
    y /= np.std(y) + 1e-12
    return y


def _slow(rng, m, f_lo, f_hi, slope=0.0):
    """제어 격자 위의 느린 잡음(f_lo–f_hi Hz, PSD ∝ f^-slope), rms 1."""
    mf = sfft.next_fast_len(m, real=True)
    k = mf // 2 + 1
    f = sfft.rfftfreq(mf, DT)
    w = np.zeros(k)
    sel = (f >= f_lo) & (f <= f_hi)
    w[sel] = f[sel] ** (-0.5 * slope)
    y = sfft.irfft((rng.standard_normal(k) + 1j * rng.standard_normal(k)) * w, mf)[:m]
    return y / (np.std(y) + 1e-12)


def _up(c, n):
    """제어 격자(1 ms) 위의 곡선 -> 샘플마다(선형 보간). len(c) = n // CTRL + 1."""
    k = n // CTRL
    c = np.asarray(c, np.float64)
    return (c[:k, None] + (c[1:k + 1] - c[:k])[:, None] * _RAMP[None, :]).reshape(-1)


def _area(y, f):
    """곡선 아래 넓이(사다리꼴) — PSD 의 power."""
    return float(np.sum(0.5 * (y[1:] + y[:-1]) * np.diff(f)))


def _lim(rng, sd_top, size=None):
    """상한이 있는 정규 난수(개체 · 녹음 차이)."""
    sd, top = sd_top
    return np.clip(rng.normal(0.0, sd, size), -top, top)


def _decay_tail(rng):
    """잔향 꼬리 하나(에너지 1). 처음 3 ms 는 비운다(직접음과 겹치지 않게)."""
    L = int(RIR_S * SR)
    tail = rng.standard_normal(L) * np.exp(-6.908 * np.arange(L) / SR / RT60_S)
    tail[: int(0.003 * SR)] = 0.0
    return tail / np.sqrt(np.sum(tail ** 2))


# ── 모델 · 개체 · 녹음 ──────────────────────────────────────────
def _rated_speeds():
    """정격 회전 주파수 후보 [(Hz, 여유)]: 전기 차수 줄이 모두 분석 대역 경계에서 가장 멀리 떨어지는 속도들."""
    edges = np.concatenate([np.geomspace(BAND_GRID[0], BAND_GRID[1], BAND_GRID[2] + 1), HISS_BAND])
    rot = np.arange(ROT_HZ_RANGE[0], ROT_HZ_RANGE[1] + 1e-9, 0.005)
    f = rot[:, None] * np.array([k for k, _ in ELEC_ORDERS], np.float64)[None, :]
    m = np.min(np.abs(np.log(f[:, :, None] / edges[None, None, :])), axis=(1, 2))   # 가장 가까운 경계까지(상대)
    peak = np.nonzero((m[1:-1] >= m[:-2]) & (m[1:-1] > m[2:]) & (m[1:-1] >= RATED_MARGIN))[0] + 1
    if peak.size == 0:                           # 차수 목록을 바꿔 여유가 모자라면: 가장 나은 속도 하나
        peak = np.array([int(np.argmax(m))])
    return [(float(np.round(rot[i], 3)), float(m[i])) for i in peak]


def model(seed):
    """세트 공통 모델(같은 설계의 모터): 정격 회전수. 개체는 이 둘레 ±1.5 % 안에서 돈다.

    후보 속도 가운데 seed 순서대로 돌아가며 고른다 — 이웃한 seed(데모 · selftest 세트)는 서로 다른 속도가 된다.
    """
    speeds = _rated_speeds()
    rot, margin = speeds[int(seed) % len(speeds)]
    return {"rot_hz": rot, "rpm": 60.0 * rot, "line_margin": margin}


def _unit(rng, scale=1.0):
    """개체 차이 — 같은 설계의 모터끼리 조금씩 다르다. scale < 1 이면 그만큼 평균에 가까운 개체."""
    no = len(ELEC_ORDERS)

    def mid(lo_hi):                              # 범위 안 균등 난수(scale 만큼 가운데로)
        lo, hi = lo_hi
        return float(0.5 * (lo + hi) + scale * (rng.uniform(lo, hi) - 0.5 * (lo + hi)))

    return {
        "speed": float(1.0 + scale * _lim(rng, UNIT_SPEED)),
        "level_db": float(scale * _lim(rng, UNIT_LEVEL_DB)),
        "order_db": scale * _lim(rng, UNIT_ORDER_DB, no),
        "rot_db": scale * _lim(rng, UNIT_ROT_DB, len(ROT_ORDERS)),
        "sb_depth": mid(SIDEBAND_DEPTH),
        "sb_phase": rng.uniform(0, 2 * np.pi, no),
        "phase": rng.uniform(0, 2 * np.pi, no + len(ROT_ORDERS) + 3),
        "bb_db": scale * _lim(rng, UNIT_BB_DB, 2),
        "bb_tilt": float(scale * _lim(rng, UNIT_BB_TILT_DB)),
        "bb_rev": mid(BB_REV_DEPTH),
        "bb_rev_ph": rng.uniform(0, 2 * np.pi, 2),
        "pwm_db": float(scale * _lim(rng, UNIT_PWM_DB)),
        "pwm_hz": float(PWM_HZ * (1 + rng.normal(0, 0.0005))),
        "res_f": np.array(RES_F) * (1 + scale * _lim(rng, UNIT_RES_F, len(RES_F))),
        "res_g": np.array(RES_G) + scale * _lim(rng, UNIT_RES_G_DB, len(RES_G)),
        "jit_rms": mid(SPEED_JITTER),
        "jitter_s": float(rng.uniform(*COMMUTATION_JITTER_S)),
        "imp_f": np.array(IMPACT_F) * (1 + rng.normal(0, 0.02, len(IMPACT_F))),
        "rir": _decay_tail(rng),                 # 이 모터 자리의 잔향(같은 모터의 녹음들이 함께 쓴다)
    }


def _room_var(rng):
    """녹음마다 다른 방 소음 크기(전체 · 웅 소리 · 삐 소리)."""
    return {"room_db": float(np.clip(rng.normal(0, ROOM_VAR_DB), -2 * ROOM_VAR_DB, 2 * ROOM_VAR_DB)),
            "hum_db": float(rng.normal(0, ROOM_HUM_VAR_DB)),
            "beep_db": float(rng.normal(0, ROOM_BEEP_VAR_DB))}


def _take(rng):
    """녹음 한 번의 차이: 회전수 · 느린 drift · 마이크 자리(EQ + 잔향 꼬리 일부) · 방 소음."""
    return {
        "speed_off": float(_lim(rng, TAKE_SPEED)),
        "drift": float(rng.uniform(0.4, 1.0) * SPEED_DRIFT),
        "drift_T": float(rng.uniform(*DRIFT_PERIOD_S)),
        "drift_ph": float(rng.uniform(0, 2 * np.pi)),
        "eq_c": rng.normal(0, 1.0, 4) / np.arange(1, 5),
        "eq_ph": rng.uniform(0, 2 * np.pi, 4),
        "eq_max_db": float(rng.uniform(*PLACE_EQ_DB)),
        "rir": _decay_tail(rng),
        **_room_var(rng),
    }


def _res_db(f, unit):
    lf = np.log2(np.maximum(f, 1.0))
    out = np.zeros_like(lf)
    for fr_, g_, w_ in zip(unit["res_f"], unit["res_g"], RES_W):
        out += g_ * np.exp(-0.5 * ((lf - np.log2(fr_)) / w_) ** 2)
    return out


def _tracks(rng, n, mdl, unit, take, wobble=None):
    """속도 곡선(제어 격자)과 회전 위상(샘플). 속도는 일정 — 작은 흔들림 · 느린 drift (· 출렁임 변화)만 얹힌다."""
    m = n // CTRL + 1
    tc = np.arange(m) * DT
    rel = unit["jit_rms"] * _slow(rng, m, *JITTER_HZ, slope=JITTER_SLOPE)
    rel += take["drift"] * np.sin(2 * np.pi * tc / take["drift_T"] + take["drift_ph"])
    if wobble is not None:                       # 평균 0 의 출렁임 — 깊이 · 빠르기가 아주 조금씩 변한다
        depth = wobble["depth"] * (1.0 + WOBBLE_DEPTH_VAR * _slow(rng, m, 0.05, 0.5))
        rate = wobble["rate_hz"] * (1.0 + WOBBLE_RATE_VAR * _slow(rng, m, 0.05, 0.5))
        rel += depth * np.sin(2 * np.pi * np.cumsum(rate) * DT + rng.uniform(0, 2 * np.pi))
    fr_c = mdl["rot_hz"] * unit["speed"] * (1.0 + take["speed_off"]) * (1.0 + rel)
    phi = np.cumsum(_up(fr_c, n))
    phi *= 2 * np.pi / SR
    return {"tc": tc, "fr_c": fr_c, "phi": phi}


def _bb_psd(f, tilt, center, width_dec, peak_db, f_hp, f_lp):
    """광대역 모양: pink(1/f) 바탕 + log 주파수 위 넓은 봉우리, 아래 · 위는 빠르게 줄어든다."""
    f = np.maximum(f, 1.0)
    lf = np.log10(f)
    db = peak_db * np.exp(-0.5 * ((lf - np.log10(center)) / width_dec) ** 2) + tilt * (lf - 3.0)
    return 10 ** (db / 10) / f / (1 + (f_hp / f) ** 4) / (1 + (f / f_lp) ** 4)


def _motor_dry(rng, n, tk, unit):
    """마른 모터 소리(방 · 잔향 · 마이크 자리 EQ 전). 속도가 일정해 줄은 좁고, 크기들만 천천히 움직인다."""
    m = len(tk["tc"])
    phi = tk["phi"]
    cos1, sin1 = np.cos(phi), np.sin(phi)
    x = np.zeros(n)
    buf, am = np.empty(n), np.empty(n)
    ph = unit["phase"]

    def wander():
        return _slow(rng, m, *WANDER_HZ, slope=WANDER_SLOPE)

    # commutation 시간 흔들림 dt(t) -> 전기 차수 k 의 위상 흔들림 = k·2π·fr·dt (기계 소리에는 없음)
    phi_e = phi - 2 * np.pi * _up(tk["fr_c"] * unit["jitter_s"] * _slow(rng, m, *COMM_JITTER_HZ), n)
    depth = _up(unit["sb_depth"] * np.clip(1.0 + SB_WANDER * wander(), 0.5, 1.5), n)
    # 전기 차수 + 곁띠(한 바퀴 주기 변조). 크기는 그 줄이 놓인 자리의 공진을 따른다.
    for j, (k, base) in enumerate(ELEC_ORDERS):
        a_db = base + unit["order_db"][j] + _res_db(k * tk["fr_c"], unit) + ORDER_WANDER_DB * wander()
        p = unit["sb_phase"][j]
        np.multiply(cos1, np.cos(p), out=am)     # am = 1 + depth·cos(φ + p)
        np.multiply(sin1, np.sin(p), out=buf)
        am -= buf
        am *= depth
        am += 1.0
        am *= _up(10 ** (a_db / 20), n)
        np.multiply(phi_e, float(k), out=buf)
        buf += ph[j]
        np.sin(buf, out=buf)
        buf *= am
        x += buf
    # 회전 차수(불균형 · 정렬)
    q = len(ELEC_ORDERS)
    for j, (k, base) in enumerate(ROT_ORDERS):
        np.multiply(phi, float(k), out=buf)
        buf += ph[q + j]
        np.sin(buf, out=buf)
        buf *= _up(10 ** ((base + unit["rot_db"][j] + ROT_WANDER_DB * wander()) / 20), n)
        x += buf
    # PWM 고음: 반송파 + 2·전기 주파수 곁띠
    q += len(ROT_ORDERS)
    car = np.arange(n) * (2 * np.pi * unit["pwm_hz"] / SR)
    np.multiply(phi, 2.0 * POLE_PAIRS, out=am)
    np.add(car, ph[q], out=buf)
    np.sin(buf, out=buf)
    buf *= 10 ** (PWM_CARRIER_DB / 20)
    side = np.sin(car - am + ph[q + 1])
    side += np.sin(car + am + ph[q + 2])
    side *= 10 ** (PWM_SIDE_DB / 20)
    buf += side
    buf *= _up(10 ** ((unit["pwm_db"] + PWM_WANDER_DB * wander()) / 20), n)
    x += buf
    del car, side
    # 광대역 두 갈래(저역 · 고역): 개체마다 기울기 · 공진이 다르고, 한 바퀴 주기로 조금 출렁인다
    tilt = unit["bb_tilt"]

    def psd_lo(f):
        res = 10 ** (_res_db(f, unit) / 10)
        main = _bb_psd(f, tilt, 1500.0, 0.50, 15.0, 120.0, 9000.0) * res
        mech = _bb_psd(f, tilt, 350.0, 0.30, 8.0, 80.0, 2500.0) * res
        return main / _area(main, f) + 10 ** (BB_MECH_REL_DB / 10) * mech / _area(mech, f)

    def psd_hi(f):
        return _bb_psd(f, tilt, 5200.0, 0.22, 6.0, 1500.0, 14000.0) * 10 ** (_res_db(f, unit) / 10)

    rev = unit["bb_rev"] * np.clip(1.0 + BB_REV_WANDER * wander(), 0.2, 1.8)
    for i, (psd, db) in enumerate(((psd_lo, BB_LO_DB), (psd_hi, BB_HI_DB))):
        p = unit["bb_rev_ph"][i]
        np.multiply(cos1, np.cos(p), out=am)     # 1 + rev·cos(φ + p)
        np.multiply(sin1, np.sin(p), out=buf)
        am -= buf
        am *= _up(rev, n)
        am += 1.0
        am *= _up(10 ** ((db + unit["bb_db"][i] + BB_WANDER_DB * wander()) / 20), n)
        am *= _noise(rng, n, psd)
        x += am
    x *= _up(10 ** (LEVEL_WANDER_DB * wander() / 20), n)
    return x


# ── 변화 ─────────────────────────────────────────────────────────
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
    L = len(kernels[0])
    for i, v, z, p in zip(idx, var, zone, pick):
        if i < 0 or i + L >= n:
            continue
        e = e_bg[min(i // g, len(e_bg) - 1)]
        out[i:i + L] += np.sqrt(ratio * e) * v * z * kernels[p]
    return out


def _tone(rng, x, tk):
    """비정수 차수 지속음(기본음 + 2배음) — 그 주파수 근처 광대역 바닥 위 TONE_PARTS dB(4096-pt bin 하나 기준)."""
    f, pxx = signal.welch(x, fs=SR, nperseg=4096, noverlap=2048)
    bw = SR / 4096.0
    fr_mean = float(np.mean(tk["fr_c"]))
    out = np.zeros(len(x))
    for mult, snr_db in TONE_PARTS:
        fk = mult * TONE_ORDER * fr_mean
        sel = (f > 0.93 * fk) & (f < 1.07 * fk)
        amp = np.sqrt(2 * np.median(pxx[sel]) * bw * 10 ** (snr_db / 10))
        out += amp * np.sin(mult * TONE_ORDER * tk["phi"] + rng.uniform(0, 2 * np.pi))
    return out


def _hiss(rng, x):
    """3–7 kHz 쉭 소리 — 녹음 내내, 그 대역 모터 power 의 (10^(6/10) - 1) 배. 크기가 2–8 Hz 로 조금 떨린다."""
    n = len(x)
    lo, hi = HISS_BAND
    edge = 2 ** (1 / 12)

    def psd(f):
        up = np.clip((f - lo / edge) / (lo - lo / edge), 0.0, 1.0)
        down = 1.0 - np.clip((f - hi) / (hi * edge - hi), 0.0, 1.0)
        return np.maximum(up * down, 0.0) + 1e-12

    noise = _noise(rng, n, psd)
    want = band_power(x, lo, hi) * (10 ** (HISS_GAIN_DB / 10) - 1.0)
    flutter = 1.0 + HISS_FLUTTER * _slow(rng, n // CTRL + 1, 2.0, 8.0)
    noise *= _up(flutter * np.sqrt(want / band_power(noise, lo, hi) / (1.0 + HISS_FLUTTER ** 2)), n)
    return noise


# ── 방 · 녹음 경로 ───────────────────────────────────────────────
def _acoustics(x, unit, take):
    """약한 방 잔향(마이크가 모터 가까이) + 마이크 자리 EQ(±0.25 dB 이내, log 주파수 위 완만한 곡선).

    잔향 꼬리는 그 모터 자리의 것이 대부분이고, 녹음마다 PLACE_MIX 만큼만 새로 바뀐다.
    """
    n = len(x)
    rir = (np.sqrt(1.0 - PLACE_MIX ** 2) * unit["rir"] + PLACE_MIX * take["rir"]) * 10 ** (REVERB_DB / 20)
    rir[0] += 1.0
    nf = sfft.next_fast_len(n + len(rir), real=True)
    v = np.clip(np.log(_FG / 50.0) / np.log(240.0), 0.0, 1.0)

    def curve(u):
        return sum(c * np.cos(np.pi * (i + 1) * u + p) for i, (c, p) in enumerate(zip(take["eq_c"], take["eq_ph"])))

    g = curve(v)
    g -= np.mean(g[(_FG > 400.0) & (_FG < 5000.0)])   # 소리가 몰린 대역에서 평균 0 — 자리 차이는 음색 차이지 크기 차이가 아니다
    g *= take["eq_max_db"] / (np.max(np.abs(g[(_FG >= 50.0) & (_FG <= 12000.0)])) + 1e-12)
    H = sfft.rfft(rir, nf)
    H *= np.interp(sfft.rfftfreq(nf, 1.0 / SR), _FG, 10 ** (g / 20))
    H *= sfft.rfft(x, nf)
    return sfft.irfft(H, nf)[:n]


def _room(rng, n, target_a_db, var):
    """방 소음: pink 바탕(저역 우르릉, 3 kHz 위로 조용) · 60 Hz 웅 소리와 배음 · 1.2 kHz 삐 소리. A-weighted 크기를 맞춘다."""
    t = np.arange(n) / SR

    def psd(f):
        f = np.maximum(f, 1.0)
        bump = 10 ** (ROOM_RUMBLE_DB * np.exp(-0.5 * ((np.log10(f) - np.log10(70.0)) / 0.25) ** 2) / 10)
        return bump / f / (1 + (ROOM_HP_HZ / f) ** 4) / (1 + (f / 3000.0) ** 2)

    y = _noise(rng, n, psd)
    y *= 1.0 + 0.10 * np.sin(2 * np.pi * 0.13 * t + rng.uniform(0, 6.3)) * np.sin(2 * np.pi * 0.047 * t)
    mains = ROOM_HUM_HZ * (1 + rng.normal(0, 0.0003))
    wav = 1.0 + 0.03 * np.sin(2 * np.pi * 0.2 * t + rng.uniform(0, 6.3))
    wav *= _up(10 ** (ROOM_HUM_WANDER_DB * _slow(rng, n // CTRL + 1, *WANDER_HZ, slope=WANDER_SLOPE) / 20), n)
    for h, db in enumerate(ROOM_HUM_DB, start=1):
        a = np.sqrt(2) * 10 ** ((db + var["hum_db"]) / 20)
        y += a * wav * np.sin(2 * np.pi * h * mains * t + rng.uniform(0, 6.3))
    y += np.sqrt(2) * 10 ** ((ROOM_BEEP_DB + var["beep_db"]) / 20) * np.sin(
        2 * np.pi * ROOM_BEEP_HZ * t + rng.uniform(0, 6.3))
    y *= 10 ** ((target_a_db - level_a_db(y)) / 20)
    return y


# ── 세트 만들기 ─────────────────────────────────────────────────
def _make_motor(spec, seed, mdl, ref_db=None):
    """모터 녹음 하나(방 소음을 섞기 전). ref_db = 변화 없는 모터의 A-weighted 크기(tick · loud 가 거기에 맞춘다)."""
    rng = np.random.default_rng([seed, spec.idx])                      # 이 녹음의 흐름
    unit = _unit(np.random.default_rng([seed, UNIT_STREAM + spec.unit]),   # 이 모터의 흐름(같은 모터 = 같은 개체)
                 FAULT_UNIT_SCALE if (spec.role == "fault" and spec.scene == "M") else 1.0)
    take = _take(rng)
    n = int(round(spec.dur * SR)) + LEAD_N
    wob = {"depth": WOBBLE_DEPTH, "rate_hz": float(rng.uniform(*WOBBLE_HZ))} if spec.kind == "wobble" else None
    tk = _tracks(rng, n, mdl, unit, take, wob)
    x = _motor_dry(rng, n, tk, unit)
    defect = None
    if spec.kind == "tick":
        x += _impacts(rng, x, tk, unit, TICK_PER_REV, TICK_RATIO)
        defect = {"type": "impacts", "per_rev": TICK_PER_REV, "frame_energy_ratio": TICK_RATIO,
                  "loudness": "unchanged_motor"}
    elif spec.kind == "faint":
        r = TICK_RATIO * 10 ** (-FAINT_BELOW_DB[spec.scene] / 10)
        x += _impacts(rng, x, tk, unit, TICK_PER_REV, r)
        defect = {"type": "impacts", "per_rev": TICK_PER_REV, "frame_energy_ratio": round(r, 3),
                  "below_tick_db": FAINT_BELOW_DB[spec.scene]}
    elif spec.kind == "loud":
        x += _impacts(rng, x, tk, unit, LOUD_PER_REV, LOUD_RATIO)
        defect = {"type": "loud", "gain_db": LOUD_GAIN_DB, "per_rev": LOUD_PER_REV,
                  "frame_energy_ratio": LOUD_RATIO}
    elif spec.kind == "tone":
        x += _tone(rng, x, tk)
        defect = {"type": "tone", "order": TONE_ORDER, "harmonics": [m for m, _ in TONE_PARTS],
                  "snr_db": [v for _, v in TONE_PARTS]}
    elif spec.kind == "hiss":
        x += _hiss(rng, x)
        defect = {"type": "hiss", "band_hz": list(HISS_BAND), "gain_db": HISS_GAIN_DB}
    elif spec.kind == "wobble":
        defect = {"type": "wobble", "depth": WOBBLE_DEPTH, "rate_hz": round(wob["rate_hz"], 2)}
    x = _acoustics(x, unit, take)[LEAD_N:] * 10 ** (unit["level_db"] / 20)   # 앞의 LEAD_S 는 버린다
    a_db = level_a_db(x)
    want = {"tick": ref_db, "loud": None if ref_db is None else ref_db + LOUD_GAIN_DB}.get(spec.kind)
    if want is not None:                         # 충격을 넣고도 전체 크기는 변화 없는 모터 그대로(tick) / +4 dB(loud)
        x *= 10 ** ((want - a_db) / 20)
        a_db = want
    return {"x": x.astype(np.float32), "rng": rng, "take": take, "a_db": a_db, "defect": defect,
            "rpm": 60.0 * float(np.mean(tk["fr_c"][LEAD_N // CTRL:]))}


def _intent(kind):
    """이 예시가 무엇을 보이려고 만들어졌는지(selftest 가 엔진과 맞대 본다). 성능 주장이 아니다.
    range None = 범위 안 · 밖을 정해 두지 않는다: 회전 흔들림은 대역 크기에는 거의 안 드러나고 '회전 흔들림' 축이 보여 준다 —
    판정 점수는 기준에 따라 안일 수도 밖일 수도 있다(점수와 별개로 벗어난 축을 보여 주는 예시)."""
    return {"normal": {"range": "in", "axis": None, "also": []},
            "tick": {"range": "out", "axis": "perc", "also": []},
            "tone": {"range": "out", "axis": "tone", "also": []},
            "hiss": {"range": "out", "axis": "sharp", "also": []},
            "loud": {"range": "out", "axis": "loud", "also": ["perc"]},
            "wobble": {"range": None, "axis": "wobble", "also": []},
            "faint": {"range": "in", "axis": None, "also": []}}.get(kind)


def _fade(y):
    """처음 · 끝 FADE_S 를 부드럽게 올리고 내린다(raised cosine)."""
    k = int(round(FADE_S * SR))
    w = 0.5 - 0.5 * np.cos(np.pi * (np.arange(k) + 0.5) / k)
    y[:k] *= w
    y[-k:] *= w[::-1]
    return y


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
    """Write one example set (23 WAV files + examples.json) into out_dir. Returns the manifest dict."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    before = _listed_files(out)                  # 이전 세트가 적어 둔 파일 — 이번에 안 쓰는 것은 끝에서 지운다
    seed = int(seed)
    mdl = model(seed)
    normals = [s for s in ITEMS if s.role == "normal"]
    made = {s.id: _make_motor(s, seed, mdl) for s in normals}
    lev = {s.id: made[s.id]["a_db"] for s in normals}
    # 변화 없는 모터의 크기: 장면 S = motorA 의 기준 녹음, 장면 M = 정상 여덟 대의 중앙값
    ref_db = {"S": float(np.median([lev[s.id] for s in normals if s.scene == "S" and s.use == "reference"])),
              "M": float(np.median([lev[s.id] for s in normals if s.scene == "M"]))}
    room_db = float(np.median(list(lev.values()))) - ROOM_BELOW_DB
    mixes, info = {}, {}
    for s in ITEMS:                              # 정상은 이미 만들었다. 나머지는 하나씩 만들어 바로 섞는다(메모리)
        if s.role == "noise":
            rng = np.random.default_rng([seed, s.idx])
            var = _room_var(rng)
            y = _room(rng, int(round(s.dur * SR)), room_db + 0.3 * var["room_db"], var)
            info[s.id] = {"a_db": level_a_db(y), "rpm": None, "defect": None}
        else:
            m = made.pop(s.id) if s.id in made else _make_motor(s, seed, mdl, ref_db[s.scene])
            y = m["x"].astype(np.float64)
            y += _room(m["rng"], len(y), room_db + m["take"]["room_db"], m["take"])
            info[s.id] = {"a_db": m["a_db"], "rpm": m["rpm"], "defect": m["defect"]}
            del m
        mixes[s.id] = y.astype(np.float32)
        del y
    # 세트 전체 이득 하나: 정상 peak 중앙값 -> -6 dBFS, 어떤 파일도 -1 dBFS 를 넘지 않게
    peaks = {k: float(max(v.max(), -v.min())) for k, v in mixes.items()}
    med_peak = float(np.median([peaks[s.id] for s in normals]))
    gain = 10 ** (PEAK_TARGET_DBFS / 20) / med_peak
    loudest = max(peaks, key=peaks.get)
    over = 20 * np.log10(peaks[loudest] * gain) - PEAK_MAX_DBFS
    if over > 0:
        gain *= 10 ** (-over / 20)
        if log and over >= 0.05:
            log(f"  note: set gain lowered by {over:.1f} dB so {loudest} peaks at {PEAK_MAX_DBFS:.1f} dBFS "
                f"(normal median peak {20 * np.log10(med_peak * gain):.1f} dBFS)")
    gain_db = 20 * np.log10(gain)
    items = []
    for s in ITEMS:
        y = _fade(mixes.pop(s.id).astype(np.float64) * gain)
        path = out / f"{s.id}.wav"
        _write_wav(path, y)
        inf = info[s.id]
        items.append({"id": s.id, "file": path.name, "role": s.role, "kind": s.kind, "scene": s.scene,
                      "motor": s.motor, "use": s.use, "label": s.label, "seed": [seed, s.idx],
                      "dur_s": round(len(y) / SR, 3), "rpm": _r(inf["rpm"], 1), "defect": inf["defect"],
                      "intent": _intent(s.kind), "note": _note(s)})
        if log:
            log(f"  {path.name:<18} {len(y) / SR:5.1f} s  peak {20 * np.log10(peaks[s.id] * gain + 1e-12):6.1f} dBFS  "
                f"A {inf['a_db'] + gain_db:6.1f} dB"
                + ("" if inf["rpm"] is None else f"  {inf['rpm']:7.1f} rpm"))
    manifest = {
        "generator": GENERATOR, "version": GEN_VERSION, "seed": seed, "sr": SR,
        "noise_s": NOISE_S, "ref_s": REF_S, "take_s": TAKE_S, "fade_s": FADE_S,
        "note": "Synthetic constant-speed motor takes written by tools/make_examples.py; no recorded audio. "
                "Every motor file starts with the motor already running and ends while it runs "
                "(20 ms fade in and out). rpm is the mean rotation speed of that take.",
        "model": {"rot_hz": mdl["rot_hz"], "rpm": _r(mdl["rpm"], 1), "pole_pairs": POLE_PAIRS,
                  "line_margin": _r(mdl["line_margin"], 4)},
        "level": {"normal_peak_dbfs": _r(20 * np.log10(med_peak * gain), 2), "target_peak_dbfs": PEAK_TARGET_DBFS,
                  "max_peak_dbfs": PEAK_MAX_DBFS, "set_gain_db": _r(gain_db, 2),
                  "room_below_normal_db": ROOM_BELOW_DB},
        "items": items,
        "presets": _scenarios(),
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


def _scenarios():
    """The scenario table as the manifest holds it."""
    return {k: {"noise": v["noise"],
                "normals": [{"id": i, "label": lb} for i, lb in v["normals"]],
                "faults": [{"id": i, "label": lb} for i, lb in v["faults"]]}
            for k, v in PRESETS.items()}


def verify(out_dir):
    """Check an existing set: manifest of this generator version, exactly the examples of this generator with the role,
    kind, scene, motor, label and length they are made with, every scenario with exactly its recordings, every listed
    file readable (48 kHz, mono, 16-bit, duration).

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
    if man.get("generator") != GENERATOR or man.get("version") != GEN_VERSION:   # 옛 생성기의 세트(rpm 계단 예시 등)
        problems.append(f"{MANIFEST} is from another generator version "
                        f"({man.get('generator')!r} {man.get('version')!r}, want {GENERATOR!r} {GEN_VERSION})")
    by_id = {str(it.get("id")): it for it in items if isinstance(it, dict)}
    gone = [s.id for s in ITEMS if s.id not in by_id]
    if gone:
        problems.append(f"{MANIFEST} lacks {len(gone)} example(s): {', '.join(gone[:4])}{' ...' if len(gone) > 4 else ''}")
    if len(by_id) != len(items):
        problems.append(f"{MANIFEST} lists an example twice or an entry without an id")
    known = {s.id for s in ITEMS}
    extra = [i for i in by_id if i not in known]  # 목록에 없는 항목도 화면의 파일 목록에는 나온다 — 그냥 두지 않는다
    if extra:
        problems.append(f"{MANIFEST} has {len(extra)} unknown example(s): {', '.join(extra[:4])}"
                        f"{' ...' if len(extra) > 4 else ''}")
    for s in ITEMS:                              # 화면과 묶음이 읽는 칸: 역할이 바뀐 목록은 조용히 다른 시연이 된다
        it = by_id.get(s.id)
        want = {"file": f"{s.id}.wav", "role": s.role, "kind": s.kind, "scene": s.scene, "motor": s.motor,
                "use": s.use, "label": s.label, "dur_s": round(float(s.dur), 3)}
        wrong = [k for k, v in want.items() if it is not None and it.get(k) != v]
        if wrong:
            k = wrong[0]
            problems.append(f"example {s.id!r}: {k} is {it.get(k)!r} (want {want[k]!r})")
    presets = man.get("presets")
    presets = presets if isinstance(presets, dict) else {}
    for name, want in _scenarios().items():
        got = presets.get(name)
        if name not in presets:
            problems.append(f"{MANIFEST} lacks the scenario {name!r}")
        elif not isinstance(got, dict):
            problems.append(f"scenario {name!r} is malformed")
        else:
            for k, v in want.items():
                if got.get(k) != v:
                    problems.append(f"scenario {name!r}: {k} differ from what this generator writes")
    for name in [k for k in presets if k not in PRESETS]:
        problems.append(f"{MANIFEST} has an unknown scenario {name!r}")
    if man.get("test_inputs") != list(TEST_INPUTS):
        problems.append(f"{MANIFEST}: test_inputs differ from what this generator writes")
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
        elif len(data) != nfr * 2 or not abs(nfr / sr - want) <= 0.01:   # nan 도 여기서 걸린다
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

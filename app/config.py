"""Demo-wide configuration — every path and parameter lives in this one file.

숫자 대부분은 **예시 기준**이다(현장 리허설 전). 화면에도 '예시 기준'이라고 적는다.
엔진 숫자는 아래 ENGINE 절에 모아 둔다(app/engine 이 읽는다).
"""
import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEB_DIR = REPO / "web"
EXAMPLES_DIR = WEB_DIR / "assets" / "examples"      # tools/make_examples.py 가 setup 때 만든다(git 제외)
SELFTEST_DIR = REPO / ".selftest_examples"           # selftest 전용 세트(다른 seed, git 제외)
EXAMPLES_SEED = 20261213      # 데모 예시 세트 seed — 이 값 하나가 주인(make_examples · setup 이 읽는다)
SELFTEST_SEED = 20261214      # selftest 세트 seed — 데모와 달라야 예시에 맞춘 튜닝이 안 숨는다

# 외부 녹음 폴더(실제 모터 녹음). repo 밖에 둔다 — 경로를 코드에 적지 않는다.
LIBRARY_DIR = os.environ.get("MOTOR_LIBRARY")        # --library 가 우선

# ── 오디오 ──────────────────────────────────────────────────────
SR = 48000                    # 마이크는 48 kHz 가 아니면 시작을 막는다(click 과 같은 원칙)
RING_S = 40                   # ring buffer(초) — 최대 녹음 20 s + pre-roll + 여유
FILE_BLOCK = 2400             # file source 쓰기 블록(50 ms)
DEVICE_HINT = "Scarlett"      # 입력 장치 이름 힌트(부분 일치)
WIN_S, HOP_S = 1.0, 0.25      # slicer: 1초 창을 0.25초마다 (start trigger · 실시간 5축)
WIN_N, HOP_N = int(SR * WIN_S), int(SR * HOP_S)
LIVE_AXES_PERIOD_S = 1.0      # 실시간 5축 메시지 주기

# ── 녹음 1건 ────────────────────────────────────────────────────
REC_S = 12.0                  # 모터 한 대 한 번 구동(기본)
REC_MIN_S, REC_MAX_S = 6.0, 20.0
REC_PRE_S = 1.0               # 모터 시작 앞의 방 소음 머리(t0 찾기 · 회색 표시)
NOISE_S = 10.0                # 셋업의 방 소음 녹음 길이

# ── 모터 시작 trigger (방 소음 대비 level, 10 ms frame) ────────
TRIG_ON_DB = 10.0             # 방 소음 +10 dB 를
TRIG_ON_MS = 50               # 50 ms 이상 넘으면 시작
TRIG_REARM_DB = 6.0           # +6 dB 아래로
TRIG_REARM_S = 0.2            # 0.2 s 내려가야 다시 대기
TRIG_FRAME_S = 0.01
CAPTURE_TIMEOUT_S = 30.0      # ring 이 멈추면 capture 를 버린다

# ── 파이프라인 ──────────────────────────────────────────────────
QUEUE_MAX = 64                # window 큐 (never-drop, 가득이 지속되면 fail-close)
MAX_LAG_S = 5.0               # 처리 지연 상한

# ── 서버 ────────────────────────────────────────────────────────
HOST, PORT = "127.0.0.1", 8766    # click 데모(8765)와 한 노트북에서 같이 돌 수 있게
STREAM_HZ = 10

# ── 표시(화면 전용, 판정과 무관) ────────────────────────────────
DISP_HOP_S = 0.01             # 파형 · 스펙트로그램 공통 격자 10 ms (click 과 같음)
DISP_HOP = int(SR * DISP_HOP_S)
DISP_NFFT = 2048              # 모터 배음이 보이도록 click(1024)보다 크게
DISP_FMIN, DISP_FMAX = 50.0, 12000.0
DISP_ROWS = 96                # log 간격 줄 수
DISP_SPAN_S = 12.0            # 실시간 화면 폭(초)
DISP_DB_LO, DISP_DB_HI = -80.0, -25.0    # 절대 dBFS 색 범위. 모터는 정상 성분이 곧 신호라
#   click 처럼 줄마다 바닥을 빼지 않는다(빼면 배음 줄이 사라진다). 예시(정상 peak −6 dBFS)에서
#   모터 줄 p5 −62 · p50 −45 · p99.5 −28 dBFS 라 −100 – −30 이면 색이 바랜다. 현장 mic gain 이 다르면 다시 본다.

# ── 판정 기준 세 자리 ──────────────────────────────────────────
DIAL_POS = (-1, 0, 1)
DIAL_RINGS = {-1: 2.4, 0: 1.8, 1: 1.4}   # 예시 기준: 정상 간 거리 단위 U 의 배수, 작을수록 엄격
DIAL_NAMES = {-1: "loose", 0: "normal", 1: "strict"}
DIAL_DEFAULT = 0
N_FOR_VERDICT = 5             # 정상 5대부터 범위 안 · 밖 판정

# ── 백엔드 세부 (backend builder) ───────────────────────────────
SILENT_PEAK = 1e-5            # 디지털 무음(파일 hold 구간): window · frame peak 가 이 아래면 통계에서 뺀다
TRIG_NOISE_S = 30.0           # trigger 의 running 방 소음 = 최근 이만큼의 hop 조각 level 중 최솟값
TRIG_WEIGHTING = "A"          # trigger frame level 가중: "A"(저역 웅 소리에 덜 끌림) | "none"(broadband)
TRIG_ARM_MAX_S = 1.5          # 대기 중 '조용하지도 시작도 아닌'(+6–10 dB) 상태가 이만큼 이어지면 다시 조용함을 요구
TRIG_SWITCH_GUARD_S = 0.1     # 입력 전환 경계 뒤 이만큼은 trigger 가 안 본다(옛 소스의 마지막 블록 방어)
NOW_LEAD_S = 0.0              # status.lead_s — click 의 '지금 선' 지연. 모터 데모는 지연 없이 바로 재생
SWITCH_FAIL_GUARD_S = 1.0     # 입력 전환이 실패한 탭에서 이 안에 바로 뒤따라온 resume · start 는 버린다 — 페이지가 '고르면
#   바로 시작'으로 source 와 함께 보낸 명령이 이전 입력(마이크 · 다른 파일)을 대신 녹음하지 않게
UI_QUEUE_MAX = 1000           # 브라우저 방송 큐(click 과 같음). 차면 가장 오래된 stream · axes 부터 버린다(결과 · 제어는 남는다)
WS_OUTBOX_MAX = 200           # 탭마다 보낼 메시지 줄(stream 10 Hz 로 약 18초). 차면 가장 오래된 stream · axes 부터 버려
#   결과 · 셋업 같은 메시지 자리를 만든다. 줄이 전부 그런 메시지로 찼을 때만 그 탭을 끊는다 — 페이지가 다시 붙고
#   hello 가 상태를 되돌린다
WS_SEND_TIMEOUT_S = 10.0      # 한 메시지를 이만큼 못 보내면(그 탭이 안 읽는다) 그 탭을 끊는다(다른 탭은 그대로 흐른다)
WS_YIELD_EVERY = 8            # 방송 task 가 밀린 메시지를 이만큼 연달아 꺼낼 때마다 한 번 양보한다(그사이 탭마다 sender 가 보낸다)
LEVEL_HIST_N = 75             # status floor_db · level_db 용 window level 기록 수(click 과 같음)
SESSION_MAX_RECS = 200        # 메모리에 두는 녹음 수 상한(넘으면 오래된 검사 녹음부터 비운다)
MEMO_MAX = 80                 # 불량 메모 글자 수 상한(현장에서 들은 말 그대로)
LIBRARY_EXTS = (".wav", ".flac")
LIBRARY_CACHE = 8             # 해독해 둔 외부 녹음 수(LRU)
# 외부 녹음은 서버가 뜰 때 파일마다 '재생하면 모터 시작이 저절로 잡히는가'를 미리 살핀다(목록의 quiet_head). 화면이 그 값으로
# '고르면 바로 시작'을 정한다: 저절로 잡히면 자동 시작을 기다리고, 아니면 파일 처음부터 담는다.
LIBRARY_HEAD_SCAN_S = 30.0    # 파일마다 처음 이만큼만 읽어 살핀다(그 안에서 안 잡힌 더 긴 파일은 '모름'으로 둔다)
LIBRARY_HEAD_BUDGET_S = 3.0   # 살피는 데 쓰는 시간 상한 — 서버 시작을 이보다 오래 붙잡지 않는다(남은 파일은 '모름')
DEFAULT_EXAMPLE = "normal_07" # --source file 에 --file 이 없을 때 쓰는 예시
SELFTEST_FILE = "normal_07"   # selftest 실제 경로 1건에 흘리는 파일(selftest 세트 안)
SELFTEST_TIMEOUT_S = 45.0     # selftest 실제 경로 결과 대기 상한
# 리허설 예시 묶음 — examples.json 의 "presets" 가 우선이고(예시를 만든 쪽이 정한다), 이건 그게 없을 때의
# 대비책이다. 순서 = label 순서(F1, F2, …). 묶음은 녹음에 아무 표시도 달지 않는다(id 만 적는다).
PRESETS = {
    "s1n": {"noise": "room_noise", "normals": ["normal_01", "normal_02", "normal_03",
                                               "normal_04", "normal_05", "normal_06"], "faults": []},
    "s1f": {"noise": "room_noise", "normals": [],
            "faults": ["fault_tone", "fault_tick", "fault_hiss", "fault_faint", "fault_loud"]},
    "s2": {"noise": "room_noise", "normals": ["normal_01", "normal_02", "normal_03",
                                              "normal_04", "normal_05", "normal_06"],
           "faults": ["fault_tick", "fault_loud", "fault_tone", "fault_faint"]},
    "clear": {"noise": None, "normals": [], "faults": []},
}

# ════════════════════════════════════════════════════════════════
# ---- ENGINE (owned by app/engine — ENGINE_v1, 예시 기준) ----
# ════════════════════════════════════════════════════════════════
# 판정 특징 표
ENG_NFFT, ENG_HOP = 4096, 1024
ENG_FMIN, ENG_FMAX, ENG_NBANDS = 50.0, 12000.0, 30
ENG_SEG_S = 1.0
ENG_MIN_SEGS = 5              # 공통 구간이 이보다 적으면 판정 보류
ENG_NOISE_FLOOR_DBFS = -90.0  # 방 소음 미측정일 때 바닥
IMPACT_FMIN, IMPACT_FMAX = 1000.0, 12000.0
IMPACT_FRAME_S = 0.0025       # 충격 행: 2.5 ms frame 의 p99/median (dB)

# t0 · 정렬
T0_QUIET_DB, T0_QUIET_S = 6.0, 0.2
T0_ON_DB, T0_ON_S = 10.0, 0.05
ALIGN_MAX_S = 0.5
ALIGN_BANDS = ((50, 300), (300, 1000), (1000, 4000), (4000, 12000))
ALIGN_ENV_S = 0.05
ALIGN_PEAK_RATIO = 1.2
T0_FRAME_S = 0.01             # t0 level frame — capture trigger(TRIG_FRAME_S)와 같게 둔다(같은 사건, 한 정의)
T0_WEIGHTING = "A"            # t0 · 너무 조용함 · '방 소음보다 N dB' 의 level 가중 — TRIG_WEIGHTING 과 같게("A" | "none")
T0_NOISE_PCT = 10             # 방 소음 미측정: pre-roll 10 ms level 의 이 백분위를 방 소음으로 본다
T0_SEARCH_EXTRA_S = 3.0       # t0 는 pre-roll 끝 + 이만큼 안에서만 찾는다(못 찾으면 조용한 머리 없음 = head)
ALIGN_MIN_CORR = 0.2          # 최고 상관이 이보다 낮으면 이동하지 않는다
ALIGN_PEAK_PROM = 0.02        # '둘째 봉우리'로 칠 최소 prominence(상관 단위) — 최고점 어깨의 잔물결은 봉우리가 아니다
ALIGN_MIN_FRAMES = 40         # 기준 envelope 이 이 frame 수(× 50 ms)보다 짧으면 미세 정렬을 하지 않는다
ALIGN_HOLD_OK_FRAC = 0.8      # 정상의 이만큼 이상이 정렬 ok 인데 시험 녹음만 weak 면 판정 보류(align)
ALIGN_SKIP_S = 1.0            # 상관에서 t0 뒤 이만큼(시작 '툭' · 회전자 정렬 멈춤)은 뺀다 — 계단에 맞추려고
ALIGN_HP_FRAMES = 20          # envelope 에서 이 frame 수(1 s) 이동 평균을 빼고 견준다(느린 오름 제거, 계단 모서리만)
ALIGN_ITER = 3                # 정상끼리 정렬 → 중앙 envelope 다시 만들기를 최대 이만큼 되풀이

# 점수
SCALE_FLOOR_DB = 0.8          # a0_b (일반 대역)
SCALE_FLOOR_IMPACT_DB = 1.0   # a0_b (충격 행)
BLOCK_SEGS, BLOCK_BANDS = 3, 5
BLOCK_LAMBDA = 0.5
U_FLOOR = 1e-6                # 단위 U 의 하한
DUP_RMS_DB = 0.05             # 대역 표가 이만큼(RMS dB)보다 가까운 두 녹음 = 같은 녹음(예: 같은 파일 두 번) → 서로 비교 안 함
IMPACT_PCT = 99.0             # 충격 행 crest = 이 백분위 / 중앙값

# 차이 지도
DIFF_MARGIN_DB = 3.0

# 녹음 체크
CHECK_CLIP_LEVEL, CHECK_CLIP_RUN, CHECK_CLIP_COUNT = 0.999, 3, 5
CHECK_QUIET_DB = 6.0
CHECK_SILENT = 1e-5

# 5축
AXES = ("wobble", "tone", "loud", "sharp", "perc")
AXIS_FLOOR = {"wobble": 0.03, "tone": 0.8, "loud": 0.5, "sharp": 0.5, "perc": 0.8}
AXIS_SIDE = {"wobble": "up", "tone": "up", "loud": "both", "sharp": "both", "perc": "up"}
AXIS_MARGIN_K = 0.6
F0_NFFT, F0_HOP = 8192, 960
F0_FMIN, F0_FMAX = 20.0, 1000.0
F0_HARMONICS = 4
F0_MIN_CONTRAST = 3.0
F0_STEP_JUMP = 0.03
TONE_NFFT = 8192
TONE_MIN_HALF_BINS = 2
TONE_PERSIST = 0.3
SHARP_SPLIT_HZ = 2000.0
PERC_FMIN = 1000.0
PERC_NFFT, PERC_HOP = 512, 128
PERC_TIME_MED, PERC_FREQ_MED = 7, 17
PERC_MARGIN = 2.0             # HPSS separation margin(Driedger 2014 · librosa hpss margin) — 잡음은 residual 로
F0_CAND_STEP = 0.01           # f0 후보 간격(log 간격 1 %)
F0_HARM_DECAY = 0.84          # harmonic sum 배음 가중(h 번째 = 0.84^(h-1)), 반배음 자리는 같은 가중으로 감점
F0_SEARCH_REL = 0.02          # 정밀 추적: 배음 근처 ±2 %(최소 ±2 bin)에서 peak 를 parabolic 보간
F0_WHITEN_BINS = 41           # whitening 이동 평균 폭(bin ≈ 240 Hz)
F0_HPSS_TIME_MED, F0_HPSS_FREQ_MED = 7, 17   # f0 용 지속음 쪽 HPSS(n_fft 8192 frame; live 에서는 안 한다)
F0_JUMP_WIN = 9               # 이 frame 수(≈ STFT 창 길이) 안에서 f0 가 F0_STEP_JUMP 넘게 움직이면 계단 전환 → 그 부분은 뺀다
F0_MIN_STABLE_FRAC = 0.4      # 구간의 이만큼 이상이 안정 frame 이어야 그 구간 값을 낸다
F0_MIN_RUN = 8                # 안정 조각의 최소 frame 수(짧으면 버림)
TONE_HALF_REL = 0.003         # 튀는 음 중심 폭 = ±max(TONE_MIN_HALF_BINS, 주파수 × 0.3 %) bin
TONE_FLANK_BINS = 12          # 양옆 PSD = 중심 밖 1 bin 띄고 양쪽 flank(최소 12 bin)의 평균 power
TONE_FLANK_REL = 0.1          # flank 폭 = max(TONE_FLANK_BINS, 주파수의 10 %) — 1/3 octave 반폭 정도
TONE_TOPK = 32                # frame 마다 살펴보는 peak 수(국소 평균 대비 큰 순)
TONE_MIN_DB = 6.0             # 이보다 낮은 prominence 는 peak 로 치지 않는다
LOUD_SUB_MAX_DB = 10.0        # 크기: 방 소음 power 를 빼도 원래보다 이만큼 넘게 내려가지 않게
SHARP_AUX_MIN_DB = 0.5        # 고음 쏠림 곁값: 가장 크게 오른 대역이 이보다 작으면 표시 안 함
SHARP_AUX_FRAC = 0.5          # 곁값 대역 = 최대 상승의 절반 이상으로 이어진 이웃 대역까지
PERC_REP_FMIN, PERC_REP_FMAX = 2.0, 150.0   # 탁탁 반복을 찾는 범위(Hz)
PERC_REP_MIN_RATIO = 4.0      # 타격음 envelope spectrum 의 peak / 중앙값이 이보다 커야 반복으로 본다

# 지도
MAP_AXIS_DEG = {"wobble": -126.0, "perc": -54.0, "sharp": 18.0, "loud": 90.0, "tone": 162.0}
MAP_TILT_MAX_DEG = 20.0
MAP_SPREAD_START_DEG = -90.0  # 방향에 뜻이 없는 점(엄격 자리 안 · 올라간 축 없음)을 이름 순으로 흩어 놓는 시작 각도

# 감도 시연
INJECT_BAND = (3000.0, 7000.0)
INJECT_FROM_SEG = 4
INJECT_DB = (3.0, 6.0, 10.0)
INJECT_XFADE_S = 0.05
INJECT_TAPER_HZ = 100.0       # FFT band gain 가장자리 taper 폭(대역 안쪽으로 — 대역 밖은 그대로)

# A/B 듣기
AB_PART_S = 1.5
AB_REPEAT = 2
AB_FADE_S = 0.01              # 조각마다 fade in/out(딸깍 소리 방지)
AB_PAD_S = 0.1                # band-pass 가장자리 영향을 피하려고 앞뒤로 더 잘라 거른 뒤 버리는 폭
AB_BP_ORDER = 4               # Butterworth 차수(zero-phase)

# 방 소음 카드
NOISE_MIN_S = 3.0             # 방 소음 녹음이 이보다 짧으면 ok = false
NOISE_MAX_SPREAD_DB = 15.0    # 10 ms level 의 p95 − p5 가 이보다 크면(중간에 모터가 돌았다 등) ok = false
NOISE_PEAK_MIN_DB = 10.0      # 방 소음의 튀는 음(웅 · 삐)으로 표시할 최소 prominence
NOISE_PEAK_MAX = 3

# 엔진 내부
ENG_CACHE_MAX = 48            # frame 표 cache 녹음 수(LRU)
ENG_CACHE_RECENT = 16         # 셋업에서 빠진 녹음도 최근 이만큼은 cache 에 남긴다(재검사 · 되돌리기)
LIVE_BUDGET_MS = 60.0         # 시작 때 잰 live() p95 가 이보다 길면 경고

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
FILE_BLOCK = 2400             # file source 쓰기 블록(50 ms)
FILE_PACE = 1.0               # 파일 재생 속도(1 = 실시간). 화면의 소리와 어긋나므로 서버 테스트만 바꾼다
DEVICE_HINT = "Scarlett"      # 입력 장치 이름 힌트(부분 일치)
WIN_S, HOP_S = 1.0, 0.25      # slicer: 1초 창을 0.25초마다(실시간 5축 · 상태 줄의 level). 판정에 쓰는 10초 단위는 ENGINE 절
WIN_N, HOP_N = int(SR * WIN_S), int(SR * HOP_S)
LIVE_AXES_PERIOD_S = 1.0      # 실시간 5축 메시지 주기

# ── 녹음 1건 (take: 듣기 한 번. 시작을 요청한 순간 시작한다 — trigger 없음) ─────────
TAKE_MIN_S = 10.0             # 이보다 짧게 멈추면 버린다(판정 단위 하나 = 10초)
TAKE_MAX_S = 120.0            # 파일은 처음부터 끝까지 듣되 이만큼까지만(더 긴 파일은 앞부분만 읽는다)
REF_TAKE_S = 60.0             # 셋업의 첫 정상 모터 — 한 대 기준은 겹치지 않는 10초가 여섯 개 있어야 한다
NORMAL_TAKE_S = 30.0          # 그다음 정상 모터들
INSPECT_TAKE_S = 30.0         # 데모 화면의 검사(마이크)
SAMPLE_TAKE_S = 30.0          # 불량 견본
NOISE_S = 10.0                # 방 소음
TAKE_STALL_S = 30.0           # 듣는 중에 소리가 이만큼 안 들어오면 그 녹음을 버린다(마이크가 뽑혔다 등)
PAUSE_STALL_S = 1.0           # 10초를 못 채우고 멈춘 순간 마이크가 이만큼 소리를 안 주고 있었으면 끊긴 것이다 — 남기지 않고 버린다. 10초를 채우려고
#   남은 블록을 기다릴 때(STOP_SLACK_S)도 멈춘 뒤 이만큼이 마감이다(어느 입력이든). 10초를 이미 받은 녹음은 잠깐 멈칫해도 그대로 남긴다
STOP_SLACK_S = 0.25           # 10초에 이만큼 안으로 모자라게 멈추면 남은 블록을 기다려 10초를 채운다 — 소리는 블록으로 늦게 도착해서, 화면의
#   10.0초에 멈춘 녹음이 9.98초로 잘려 버려졌다
RING_S = TAKE_MAX_S + 30.0    # ring buffer(초) — 가장 긴 녹음 + 파이프라인이 밀릴 여유

# ── 파이프라인 ──────────────────────────────────────────────────
QUEUE_MAX = 64                # 1초 창 큐 (never-drop, 가득이 지속되면 fail-close)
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

# ── 판정 기준 세 자리 (자리마다의 여유 m 은 ENGINE 절의 RANK_MARGIN) ──────────────
DIAL_POS = (-1, 0, 1)
DIAL_NAMES = {-1: "loose", 0: "normal", 1: "strict"}
DIAL_DEFAULT = 0
N_FOR_VERDICT = 5             # 정상 모터 5대부터 '정상 범위 안 · 밖'(한 대 기준은 BASE_MIN_BLOCKS)

# ── 백엔드 세부 ─────────────────────────────────────────────────
SILENT_PEAK = 1e-5            # 디지털 무음(파일이 끝난 뒤의 hold 구간): peak 가 이 아래인 창은 실시간 값 · level 에서 뺀다
METER_FRAME_S = 0.01          # level 계기가 디지털 무음을 찾는 frame
NOW_LEAD_S = 0.0              # status.lead_s — click 의 '지금 선' 지연. 모터 데모는 지연 없이 바로 재생
SWITCH_FAIL_GUARD_S = 1.0     # 입력 전환이 실패한 탭에서 이 안에 바로 뒤따라온 resume 은 버린다 — 페이지가 '고르면
#   바로 시작'으로 source 와 함께 보낸 명령이 이전 입력(마이크 · 다른 파일)을 대신 녹음하지 않게
UI_QUEUE_MAX = 1000           # 브라우저 방송 큐(click 과 같음). 차면 가장 오래된 stream · axes 부터 버린다(결과 · 제어는 남는다)
WS_OUTBOX_MAX = 200           # 탭마다 보낼 메시지 줄(stream 10 Hz 로 약 18초). 차면 가장 오래된 stream · axes 부터 버려
#   결과 · 셋업 같은 메시지 자리를 만든다. 줄이 전부 그런 메시지로 찼을 때만 그 탭을 끊는다 — 페이지가 다시 붙고
#   hello 가 상태를 되돌린다
WS_SEND_TIMEOUT_S = 10.0      # 한 메시지를 이만큼 못 보내면(그 탭이 안 읽는다) 그 탭을 끊는다(다른 탭은 그대로 흐른다)
EXIT_WAIT_S = 2.0             # 끝낼 때 돌고 있는 엔진 계산을 기다리는 상한(예시 묶음을 처음 열면 수십 초짜리도 있다)
WS_YIELD_EVERY = 8            # 방송 task 가 밀린 메시지를 이만큼 연달아 꺼낼 때마다 한 번 양보한다(그사이 탭마다 sender 가 보낸다)
LEVEL_HIST_N = 75             # status floor_db · level_db 용 창 level 기록 수(click 과 같음)
SESSION_MAX_S = 2400.0        # 메모리에 두는 녹음 길이의 합(초, 40분 = 약 460 MB). 넘으면 오래된 검사 녹음부터 비운다
SETUP_MAX_TOTAL_S = 3600.0    # 셋업 녹음(방 소음 · 정상 · 불량, 초안 + 적용본) 길이의 합 상한(초, 60분 = 약 690 MB). 셋업 녹음은 저절로
#   비우지 않으므로, 넘길 녹음 · 가져오기는 등록하기 전에 거절한다(setup_full)
SAVE_WAIT_S = 4.0             # 끝낼 때 --save-dir WAV 쓰기를 기다리는 상한(stop_demo 가 5초 뒤 강제로 끝내기 전에)
MEMO_MAX = 80                 # 불량 메모 글자 수 상한(현장에서 들은 말 그대로)
LIBRARY_EXTS = (".wav", ".flac")
LIBRARY_CACHE = 8             # 해독해 둔 예시 · 외부 녹음 수(LRU, 하나에 최대 TAKE_MAX_S = 23 MB)
DEFAULT_EXAMPLE = "motorA_later"  # --source file 에 --file 이 없을 때 쓰는 예시
SELFTEST_FILE = "motorA_later"    # selftest 실제 경로 1건에 흘리는 파일(selftest 세트 안)
SELFTEST_TIMEOUT_S = 60.0     # selftest 실제 경로: 듣기 시작부터 결과까지 기다리는 상한
# 리허설 예시 시나리오 — examples.json 의 "presets" 가 우선이고(예시를 만든 쪽이 정한다), 이건 그게 없을 때의
# 대비책이다. 묶음은 녹음에 아무 표시도 달지 않는다(id 만 적는다). 이름은 넣은 순서대로 N1 · N2 … F1 · F2 …
_RANGE6 = ["normal_01", "normal_02", "normal_03", "normal_04", "normal_05", "normal_06"]
PRESETS = {
    "base": {"noise": "room_noise", "normals": ["motorA_ref"], "faults": []},
    "range": {"noise": "room_noise", "normals": list(_RANGE6), "faults": []},
    "faults": {"noise": "room_noise", "normals": [],
               "faults": ["fault_tone", "fault_tick", "fault_hiss", "fault_faint", "fault_loud"]},
    "range_samples": {"noise": "room_noise", "normals": list(_RANGE6),
                      "faults": ["fault_tick", "fault_loud", "fault_tone", "fault_faint"]},
    "clear": {"noise": None, "normals": [], "faults": []},
}
PRESET_ORDER = ("base", "range", "faults", "range_samples", "clear")    # 화면 메뉴 순서(hello.presets)

# ════════════════════════════════════════════════════════════════
# ---- ENGINE (owned by app/engine — ENGINE_v2, 예시 기준) ----
# ════════════════════════════════════════════════════════════════
ENGINE_VERSION = "v2.9"       # 10초 단위 cache(.cache/win)의 키에 들어간다 — 단위 특징 계산이 바뀌면 올린다

# 10초 단위 (정속 모터: 시작 찾기 · 정렬 없음. 단위는 자기 10초의 sample 만으로 계산한다)
ANA_WIN_S, ANA_HOP_S = 10.0, 2.5      # 단위 길이 · 간격. 겹치지 않는 단위(block) = 0, 4, 8, … 번째
ANA_MAX_S = 120.0             # 한 녹음에서 이보다 뒤는 보지 않는다(= 앱의 TAKE_MAX_S — 실시간 · 사후 · 셋업이 같은 범위를 본다)
BASE_MIN_BLOCKS = 6           # 한 대 기준(scene S): 그 모터의 쓸 수 있는 block 이 이만큼(= 60초) 있어야 '같다 · 다르다'
AUDIO_HELD_FRAC = 0.9         # 단위의 소리 가운데(시간으로) 이만큼 넘게가 다른 녹음(또는 앞 단위)에 이미 있으면 '이미 있는 소리'다
TAKE_MIN_VALID = 2            # 녹음 하나에 쓸 수 있는 단위가 이보다 적으면 보류(few)
STEADY_F0_REL = 0.03          # 단위 안에서 앞 1/3 과 뒤 1/3 의 회전 속도가 이만큼(3 %) 넘게 다르면 unsteady(spectrum 의 선들이 옮겨 간 비율)
STEADY_LINE_MIN, STEADY_LINE_MARGIN = 0.3, 0.05   # 선들의 모양이 이만큼(correlation)은 닮아야 속도를 말하고, 3 % 넘게 옮긴 자리가
#   제자리보다 이만큼 더 잘 맞아야 '속도가 변했다'고 한다
STEADY_LEVEL_DB = 3.0         # 단위 안에서 앞 1/3 과 뒤 1/3 의 A-weighted level 이 이만큼 넘게 다르면 unsteady
STEADY_BAND_DB = 6.0          # 단위 안에서 앞 3초와 뒤 3초의 대역 모양(30대역 level 차이의 RMS)이 이만큼 넘게 다르면 unsteady —
#   따라갈 선이 없는 소리의 변화도 걸리게. 공개 데이터 정상 단위의 99 % 가 5 dB 아래였다(2026-12-18)
DROP_MAX_S = 0.015            # 단위 안에서 소리가 이만큼 넘게 끊기면(디지털 무음, 또는 한 값에 멈춘 입력) silent. 20–30 ms 끊긴 곳 하나가
#   embedding 점수를 2–3배로 올린다(2026-12-18 실측). 실제 녹음 1,100개에는 5 ms 넘게 멈춘 곳이 clip 말고는 없었다
DROP_MAX_FRAC = 0.006         # 짧게 끊긴 곳을 다 합친 몫이 이보다(10초에 60 ms) 크면 silent
ZERO_MAX_FRAC = 0.2           # 0 에 붙은 sample 의 몫이 이보다 크면 silent(열에 아홉이 빠진 파일 같은 것)
TAKE_LEAD_MAX_S = 0.05        # 녹음 첫 단위가 이만큼 이하의 '소리 없는 머리'로 시작하면 끊김으로 세지 않는다 — mp3 · aac 를 풀어 만든
#   파일은 맨 앞 20 ms 남짓이 거의 0 이다(실측: 192 kbps mp3 → wav 19.8 ms). 녹음 중간의 끊김은 그대로 센다
CHECK_CLIP_FRAC = 0.001       # full scale 에 닿은 sample 이 이 비율을 넘으면 clip(계속 붙어 있으면 '횟수'로는 안 걸린다)
BAND_VALID_REL = 0.45         # 원본 sample rate 의 이 배수보다 중심이 높은 대역은 그 녹음에서 쓰지 않는다

# 판정 통계량 하나: T = rms(G_emb, G_band) (embedding 이 없으면 G_band). 5축은 설명만 한다(E132 · spec §6)
COMBINE = "rms_emb_band"      # "rms_emb_band" | "max_emb_band" | "emb" | "band"
RANK_MARGIN = {-1: 1.5, 0: 1.25, 1: 1.0}   # dial 자리마다의 여유 m: out ⇔ T > m × (기준 단위들의 nested LOO 값 중 최댓값)
#   예시 기준(리허설에서 정한다). 화면에는 r = T / thr 로 내고, 고리는 r = m 에 그린다.

# embedding (ECHO, DAL 을 그대로 불러 쓴다 — DAL 폴더에는 아무것도 쓰지 않는다)
EMB_ENABLE = True
EMB_MODEL, EMB_VARIANT = "echo", "small-v2"
EMB_SR = 48000                # ECHO 입력 rate(= SR 이어야 한다. 다르면 embedding 없이 돈다)
EMB_THREADS = 4               # torch.set_num_threads
EMB_PART_HZ, EMB_PART_DIM = 1280.0, 384      # ECHO 는 소리를 이 폭의 구간으로 나눠 낮은 구간부터 구간마다 이만큼의 숫자를 낸다(48 kHz 면 19구간)
EMB_VALID_REL = 0.40          # 48 kHz 보다 낮은 rate 로 만든 녹음: 원본 rate 의 이 배수 위에 걸친 구간은 견주지 않는다(그 위는 비어 있다)
EMB_BATCH = 1                 # 단위 하나씩 넣는다. 이 PC 실측: 8개 묶음이 단위당 더 느리고(0.179 s 대 0.157 s) 하나씩 넣은
#   값과 bit 단위로 같지 않다(2e-6) — 실시간과 사후 계산이 같은 숫자를 내려면 1 이어야 한다
CACHE_DIR = REPO / ".cache"   # win/ = 단위 특징(float32 sample 의 sha1 + 엔진 판), pyc/ = DAL import 의 bytecode
CACHE_DISK = True             # False 면 디스크 cache 를 읽지도 쓰지도 않는다
CACHE_MAX_MB = 512            # win/ 이 이보다 커지면 엔진 시작 때 오래된 것부터 지운다
WIN_MEM_MAX = 2048            # 메모리에 두는 단위 수(LRU, 단위 하나 약 40 kB)
TAKE_MEM_MAX = 64             # 실시간으로 들어온 단위를 기억해 두는 녹음 수(finish 가 다시 쓴다)

# 단위 특징 표 (1초 구간 10개 × (30대역 + 충격 행))
ENG_NFFT, ENG_HOP = 4096, 1024
ENG_FMIN, ENG_FMAX, ENG_NBANDS = 50.0, 12000.0, 30
ENG_SEG_S = 1.0
ENG_NOISE_FLOOR_DBFS = -90.0  # 방 소음 미측정일 때 바닥
IMPACT_FMIN, IMPACT_FMAX = 1000.0, 12000.0
IMPACT_FRAME_S = 0.0025       # 충격 행: 2.5 ms frame 의 p99/median (dB)
IMPACT_PCT = 99.0             # 충격 행 crest = 이 백분위 / 중앙값
LEVEL_FRAME_S = 0.01          # level frame(너무 조용함 · level 일정함 · '방 소음보다 N dB')
LEVEL_WEIGHTING = "A"         # 그 level 의 가중("A" | "none") — 방 소음의 저역 웅 소리에 덜 끌리게

# 거리 (band-61 = 30대역 median + 30대역 IQR + 충격 crest median)
SCALE_FLOOR_DB = 0.8          # 척도 바닥: 대역 median
SCALE_FLOOR_IQR_DB = 0.5      # 척도 바닥: 대역 IQR
SCALE_FLOOR_IMPACT_DB = 1.0   # 척도 바닥: 충격 crest
BLOCK_BANDS = 5               # 이웃한 이만큼의 대역 묶음 중 가장 크게 벗어난 것을
BLOCK_LAMBDA = 0.5            # 이 가중으로 더한다(좁은 대역만 달라진 소리를 놓치지 않게)
# 기준이 아주 고르면 나눗값이 0 에 가까워져 작은 차이도 몇십 배로 보인다. 그래서 '이보다 작은 차이는 다르다고 하지 않는다'는
# 바닥을 둔다: 나눗값의 하한(부분마다) + threshold 의 하한 1(바닥 단위로 잰 값). 보통의 기준에서는 작동하지 않는다.
EMB_U_FLOOR = 3e-4            # embedding: 같은 소리의 볼륨만 1 dB 바꿨을 때의 거리가 1e-4–3e-4 (2026-12-16 실측)
BAND_U_FLOOR = 0.4            # 대역: 척도 바닥(0.8 dB 등) 단위로 0.4 ≈ 0.3 dB
THR_FLOOR = 1.0
REF_OUTLIER_RATIO = 4.0       # 기준 단위 하나의 값이 나머지의 중앙값보다 이 배수를 넘으면 '혼자 튄다'고 알린다(판정에는 안 쓴다).
#   2.5 면 공개 데이터(소음 섞인 fan · pump)의 정상 6단위 기준 절반 넘게 울린다. 4 배면 threshold 를 사실상 그 하나가 정한 경우다

# 차이 지도
DIFF_MARGIN_DB = 3.0

# 녹음 체크
CHECK_CLIP_LEVEL, CHECK_CLIP_RUN, CHECK_CLIP_COUNT = 0.999, 3, 5
CHECK_QUIET_DB = 6.0
CHECK_SILENT = 1e-5
CHECK_SILENT_DB = -85.0       # 움직임(AC)의 RMS 가 이 아래(dBFS)면 silent — 아무것도 안 꽂힌 입력의 자체 잡음뿐이다(16 bit ±1 칸 = -92)

# 5축 (설명 층 — 판정에 들어가지 않는다)
AXES = ("wobble", "tone", "loud", "sharp", "perc")
AXIS_FLOOR = {"wobble": 0.03, "tone": 0.8, "loud": 0.5, "sharp": 0.5, "perc": 0.8}
AXIS_SIDE = {"wobble": "up", "tone": "up", "loud": "both", "sharp": "both", "perc": "up"}
AXIS_MARGIN_K = 1.5           # 점선 = 띠 끝 ± 이 배수 × 퍼짐. 0.6 이면 공개 데이터의 정상 30초 녹음 15 % 에서 축 하나는 밖이었다(1.5 = 5 %)
AXIS_MIN_UNITS = 4            # 기준 단위(block · 모터) 값이 이만큼은 있어야 그 축에 띠를 그린다
F0_NFFT, F0_HOP = 8192, 960
F0_FMIN, F0_FMAX = 20.0, 1000.0
F0_HARMONICS = 4
F0_MIN_CONTRAST = 3.0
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
F0_MIN_STABLE_FRAC = 0.4      # 구간(또는 단위의 1/3)의 이만큼 이상에서 f0 가 잡혀야 그 값을 낸다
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

# 감도 시연 (녹음 전체에 3–7 kHz 를 올려 본다)
INJECT_BAND = (3000.0, 7000.0)
INJECT_DB = (3.0, 6.0, 10.0)
INJECT_MAX_DB = 40.0          # 밖에서 부르는 주입 크기의 한계(dB)
INJECT_TAPER_HZ = 100.0       # FFT band gain 가장자리 taper 폭(대역 안쪽으로 — 대역 밖은 그대로)
VARIANT_BLOCKS_ONLY = True    # 감도 시연은 겹치지 않는 단위(0, 4, 8, …)만 다시 계산한다(30초 녹음: 단 3개 × 단위 3개 ≈ 3 s.
#   전부 다시 계산하면 27 단위 ≈ 8 s). False 면 모든 단위

# A/B 듣기
AB_PART_S = 2.0               # 정속 소리는 느린 흔들림 · 탁탁 주기가 들리도록 v1(1.5 s)보다 길게
AB_REPEAT = 2
AB_FADE_S = 0.01              # 조각마다 fade in/out(딸깍 소리 방지)
AB_PAD_S = 0.1                # band-pass 가장자리 영향을 피하려고 앞뒤로 더 잘라 거른 뒤 버리는 폭
AB_BP_ORDER = 4               # Butterworth 차수(zero-phase)

# 방 소음 카드
NOISE_MIN_S = 3.0             # 방 소음 녹음이 이보다 짧으면 ok = false
NOISE_DROP_MAX_S = 0.5        # 방 소음 녹음이 이보다 길게 끊기면 쓰지 않는다(평균만 쓰므로 단위보다 너그럽다)
NOISE_MAX_SPREAD_DB = 15.0    # 10 ms level 의 p95 − p5 가 이보다 크면(중간에 모터가 돌았다 등) ok = false
NOISE_PEAK_MIN_DB = 10.0      # 방 소음의 튀는 음(웅 · 삐)으로 표시할 최소 prominence
NOISE_PEAK_MAX = 3

# 엔진 내부
LIVE_BUDGET_MS = 60.0         # 시작 때 잰 live() p95 가 이보다 길면 경고
WINDOW_BUDGET_S = 1.0         # 시작 때 잰 단위 하나(특징 + embedding)가 이보다 길면 경고(간격 2.5 s 안에 끝나야 한다)

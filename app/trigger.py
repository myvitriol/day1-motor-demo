"""모터 시작 trigger — click counter.py 의 latch 를 '방 소음 대비 level' 에 그대로 옮겼다.

click 은 window 확률 p_click 에 hysteresis(tau_on / tau_off / min_on)를 걸고 **상승 edge 만**
이벤트로 냈다. 여기서는 판정량이 '10 ms frame level − 방 소음(dB)' 이다:
- on : TRIG_ON_DB 이상이 TRIG_ON_MS 동안 이어지면 시작 1건 (latch 를 건다)
- off: TRIG_REARM_DB 아래가 TRIG_REARM_S 동안 이어져야 다시 대기 (신호 기반 해제, 시간 refractory 없음)

click 이 시간 기반 refractory 를 두지 않은 이유가 여기서도 같다 — 같은 모터의 나머지 소리는
latch 가 켜진 채로 이어지므로 중복이 안 생기고, 다음 모터는 소리가 내려갔다 올라와야 잡힌다.

frame 은 window 가 겹치지 않는 **hop 조각(최근 HOP_S)** 에서만 잰다 — 겹친 window 를 그대로 세면
같은 소리를 여러 번 센다(click 이 false alarm 집계에서 실제로 고친 함정).

시작 시각 t0 는 '연속으로 넘은 구간의 첫 frame' 의 절대 sample 이다. window 중심이나 판정 시점을
쓰면 그만큼 녹음 머리가 밀린다(click 이 onset 을 따로 구한 이유와 같다).
"""
from collections import deque

import numpy as np

from . import config as C

SILENT_DB = -200.0     # 디지털 무음 frame 표시값 (방 소음 계산에서 뺀다)
_A_SOS = {}


def a_weight_sos(sr: int = None):
    """IEC 61672 A-weighting (아날로그 원형 → bilinear), 1 kHz 에서 0 dB. sr 마다 한 번 만든다."""
    sr = int(sr or C.SR)
    if sr not in _A_SOS:
        from scipy import signal
        f1, f2, f3, f4 = 20.598997, 107.65265, 737.86223, 12194.217
        p = [-2 * np.pi * f1] * 2 + [-2 * np.pi * f2, -2 * np.pi * f3] + [-2 * np.pi * f4] * 2
        zd, pd, kd = signal.bilinear_zpk([0, 0, 0, 0], p, (2 * np.pi * f4) ** 2, sr)
        sos = signal.zpk2sos(zd, pd, kd)
        _w, h = signal.sosfreqz(sos, worN=[1000.0], fs=sr)
        sos[0, :3] /= abs(h[0])
        _A_SOS[sr] = sos
    return _A_SOS[sr]


def frame_levels(x: np.ndarray, frame_n: int = None, y: np.ndarray = None) -> np.ndarray:
    """10 ms frame 마다 dBFS(평균 power, full-scale sine = 0 dB — 엔진 dsp.level_db 와 같은 약속).
    y 를 주면 level 은 y(가중한 신호)로 재고, 디지털 무음(원신호 peak < SILENT_PEAK) 판정은 x 로 한다.
    무음 frame 은 SILENT_DB. 끝의 덜 찬 frame 은 버린다."""
    fn = int(frame_n or round(C.SR * C.TRIG_FRAME_S))
    x = np.asarray(x, np.float32)
    nf = len(x) // fn
    if nf <= 0:
        return np.zeros(0, np.float64)
    blk = x[:nf * fn].reshape(nf, fn)
    v = blk if y is None else np.asarray(y)[:nf * fn].reshape(nf, fn)
    v = v.astype(np.float64)
    lv = 10.0 * np.log10(2.0 * np.mean(v * v, axis=1) + 1e-20)
    silent = np.max(np.abs(blk), axis=1) < C.SILENT_PEAK
    lv[silent] = SILENT_DB
    return lv


class NoiseTracker:
    """방 소음 기준(running) — hop 조각마다 frame level 중앙값을 남기고, 최근 TRIG_NOISE_S 의 최솟값.

    click 은 '최근 75 window level 의 20 % 분위'를 바닥으로 썼다. 모터를 연달아 돌리면 그 분위가
    모터 소리로 올라가서 시작을 못 잡는다(port note P4). 그래서 **조용했던 순간 하나**만 있으면
    되는 최솟값을 쓴다 — 모터 사이의 짧은 틈이 곧 방 소음이다.
    개수 기준으로 잘라 둔다(시간 기준이면 정지했다 재개할 때 기록이 통째로 사라진다).
    디지털 무음(파일 hold 구간)은 넣지 않는다 — 방 소음이 아니라 '소리 없음'이다."""

    def __init__(self, span_s: float = None):
        n = int(round((span_s or C.TRIG_NOISE_S) / C.HOP_S))
        self.hist = deque(maxlen=max(1, n))
        self._min = None                        # 다른 스레드(status)는 이 값만 읽는다 — deque 를 순회하지 않게

    def reset(self):
        self.hist.clear()
        self._min = None

    def push(self, lv: np.ndarray):
        ok = lv[lv > SILENT_DB]
        if len(ok) * 2 < max(1, len(lv)):          # 절반 넘게 무음인 조각은 기준에 넣지 않는다
            return
        self.hist.append(float(np.median(ok)))
        self._min = min(self.hist)

    def value(self):
        return self._min

    def __len__(self):
        return len(self.hist)


class StartTrigger:
    """모터 시작 latch. 파이프라인 스레드에서만 만진다(직렬)."""

    def __init__(self, on_db=None, on_ms=None, rearm_db=None, rearm_s=None, frame_s=None):
        self.frame_s = float(frame_s or C.TRIG_FRAME_S)
        self.frame_n = int(round(C.SR * self.frame_s))
        self.on_db = float(C.TRIG_ON_DB if on_db is None else on_db)
        self.rearm_db = float(C.TRIG_REARM_DB if rearm_db is None else rearm_db)
        self.on_frames = max(1, int(round((C.TRIG_ON_MS if on_ms is None else on_ms) / 1000.0 / self.frame_s)))
        self.rearm_frames = max(1, int(round((C.TRIG_REARM_S if rearm_s is None else rearm_s) / self.frame_s)))
        self.arm_max_frames = max(1, int(round(C.TRIG_ARM_MAX_S / self.frame_s)))
        self.fired = 0                          # 누적 시작 수(status 표시용)
        self.reset()

    def reset(self):
        """스트림 경계(입력 전환·복구)에서만. 옛 신호는 무관하니 완전히 재무장한다."""
        self.latched = False                    # 지금 '모터 도는 중' 으로 보고 있는가
        self._on = 0
        self._on_start = None
        self._off = 0
        self._busy = 0                          # 대기 중 '조용하지 않은' frame 연속 수

    def resync(self):
        """재개(정지→재생) 경계 — latch 는 **보존**한다(click counter.resync 와 같은 이유).

        방금 녹음한 모터가 아직 돌고 있다. 여기서 재무장하면 같은 구동이 상승 edge 로 다시 잡혀
        녹음이 두 번 된다. 해제는 원래 설계대로 소리가 내려갈 때만 일어난다."""
        self._on = 0
        self._on_start = None
        self._off = 0
        self._busy = 0

    def hold(self):
        """다음 시작 전에 **조용함을 요구**한다(latch 를 건다).

        재개 직후 이미 돌고 있는 모터(정지 중에 켠 것)를 시작으로 잡으면 녹음 머리에 조용한 구간이
        없다. 방 소음 수준이 TRIG_REARM_S 만 이어지면 바로 풀리므로, 조용한 방에서는 0.2초 늦을 뿐이다."""
        self.latched = True
        self._on = 0
        self._on_start = None
        self._off = 0
        self._busy = 0

    def push(self, lv: np.ndarray, first_sample: int, noise_db):
        """frame level(dBFS) 묶음 → 이번에 새로 시작한 모터의 t0(절대 sample) 또는 None.

        noise_db 가 None 이면(기준 없음) 그 frame 은 건너뛴다 — 디지털 무음만 조용함으로 친다."""
        ev = None
        fn = self.frame_n
        for i, L in enumerate(lv):
            if L <= SILENT_DB:
                over = -np.inf                  # 디지털 무음 = 조용함
            elif noise_db is None:              # 기준 없음 = 정보 없음(조용하다고도 시작이라고도 안 본다)
                self._on, self._on_start, self._off, self._busy = 0, None, 0, 0
                continue
            else:
                over = float(L) - float(noise_db)
            if not self.latched:
                # 대기 중인데 '조용하지도 시작도 아닌' 소리가 오래 이어진다 = 이미 도는 모터(조용한 머리 없이
                # 시작한 녹음)의 단 변화다. 그 오름을 시작으로 잡지 않게 다시 조용함을 요구한다.
                self._busy = self._busy + 1 if over >= self.rearm_db else 0
                if self._busy > self.arm_max_frames and self._on < self.on_frames:
                    self.latched = True
                    self._off = 0
                    self._busy = 0
            if self.latched:
                if over < self.rearm_db:
                    self._off += 1
                    if self._off >= self.rearm_frames:     # 해제 → 자동 재무장
                        self.latched = False
                        self._off = 0
                else:
                    self._off = 0
            if over >= self.on_db:
                if self._on == 0:
                    self._on_start = int(first_sample) + i * fn
                self._on += 1
                if self._on >= self.on_frames and not self.latched and ev is None:   # ← 상승 edge = 시작 1건
                    ev = self._on_start
                    self.latched = True
                    self._off = 0
                    self.fired += 1
            else:
                self._on = 0
                self._on_start = None
        return ev

    def state(self):
        return {"latched": self.latched, "on_db": self.on_db, "rearm_db": self.rearm_db,
                "fired": self.fired}


class StartDetector:
    """window 흐름 → 모터 시작 t0. 10 ms frame 을 **정확히 한 번씩, 순서대로** 본다.

    평소에는 window 마다 새로 들어온 hop 조각(최근 HOP_S)만 본다 — 겹친 window 를 다시 세지 않게.
    경계(입력 전환 · 시작) 뒤 첫 window 는 경계부터 끝까지 본다. 슬라이서는 완성된 1초 window 만
    내므로, hop 조각만 보면 파일 첫 0.75초(조용한 머리 · 방 소음)를 영영 못 보고 첫 1초 안의 모터
    시작을 놓친다(합성 예시로 실측: 시작 0.85–1.0초 파일 13개 중 대부분이 8–11초 늦게 잡히거나 안 잡혔다).
    한 번에 HOP_N 조각씩 — 조각마다 '그 전까지의' 방 소음을 기준으로 잰다(자기 자신을 기준에 섞지 않는다).

    level 은 A-weighted 다(TRIG_WEIGHTING = "A"). 방 소음은 저역 웅 소리 · 우르릉이 broadband level 을
    차지해서, 모터가 A-weighted 로 방보다 20 dB 커도 broadband 로는 첫 속도 단에서 +6–9 dB 뿐이다 —
    +10 dB 규칙이 시작 '툭' 이 50 ms 넘게 이어질 때만 맞았다. 합성 예시 두 세트(seed 2개)의 조용한 머리
    26개로 실측: broadband 10/26 이 3–6초 늦게 잡힘, A-weighted 26/26 이 ±10 ms 안.
    필터 상태는 이어지는 조각끼리만 넘긴다(건너뛰면 0 에서 다시)."""

    def __init__(self, weighting=None):
        self.trigger = StartTrigger()
        self.noise = NoiseTracker()
        self.next = 0                           # 여기까지(절대 sample) frame 을 봤다
        w = (C.TRIG_WEIGHTING if weighting is None else weighting) or "none"
        self.sos = a_weight_sos(C.SR) if str(w).upper() == "A" else None
        self._zi = None

    def reset(self):
        """스트림 경계 — latch 재무장 + 방 소음 기준도 새 입력으로."""
        self.trigger.reset()
        self.noise.reset()
        self._zi = None

    def feed(self, start, w, not_before=0, fallback_ref=None):
        """window [start, start+len(w)) → 새로 시작한 모터의 t0(절대 sample) 또는 None.
        not_before 앞의 sample 은 보지 않는다(입력 전환 경계). fallback_ref = running 기준이 아직
        없을 때 쓸 방 소음(dBFS, 또는 그것을 돌려주는 함수). 같은 가중 · 같은 약속의 값일 때만 넘긴다."""
        fn = self.trigger.frame_n
        t_from = max(int(self.next), int(not_before), int(start))
        n_use = ((int(start) + len(w) - t_from) // fn) * fn
        if n_use <= 0:
            return None
        seg = np.asarray(w[t_from - int(start): t_from - int(start) + n_use], np.float64)
        y = None
        if self.sos is not None:
            from scipy.signal import sosfilt
            if self._zi is None or t_from != self.next:
                self._zi = np.zeros((self.sos.shape[0], 2))
            y, self._zi = sosfilt(self.sos, seg, zi=self._zi)
        ev = None
        for p in range(0, n_use, C.HOP_N):
            lv = frame_levels(seg[p:p + C.HOP_N], fn, None if y is None else y[p:p + C.HOP_N])
            ref = self.noise.value()
            if ref is None:
                ref = fallback_ref() if callable(fallback_ref) else fallback_ref
            t0 = self.trigger.push(lv, t_from + p, ref)
            self.noise.push(lv)
            if t0 is not None and ev is None:
                ev = t0
        self.next = t_from + n_use
        return ev

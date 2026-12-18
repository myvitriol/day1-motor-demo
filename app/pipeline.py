"""녹음(take) 제어 스레드 + 엔진 작업 스레드.  (click app/cycle.py 의 패턴 이식, v2 = 정속 모터 · 10초 단위)

  standby ─듣기 시작(resume · 셋업 녹음)─► listening ─목표 길이 · 파일 끝 · 멈춤(10초 이상)─► finishing ─► result(자동 정지)
     ▲                                        │ 멈춤(10초 미만) · 취소 · 입력 전환 · 오디오 오류                    │
     └────────────────────────────────────────┴──────────────── 방 소음은 결과 화면 없이 standby 로 ◄─────────────┘

녹음은 **시작을 요청한 순간** 시작한다 — 기다리는 상태(armed)도 모터 시작 trigger 도 없다. 파일은 첫 sample 부터(FileSource.begin),
마이크는 그 순간의 ring 위치부터. 정지(paused)가 아니면 늘 녹음 하나가 진행 중이다(listening, 또는 목표에 닿아 finishing).

즉답성 · 순서 원칙 (click 그대로):
- paused 의 진실은 이 객체의 bool 하나. WS 핸들러가 start_take() · pause_now() · cancel_now() 로 직접 뒤집는다.
- 녹음의 상태(listening → finishing → 끝)는 **_gen_lock 안에서만** 바뀌고, 그 바뀜을 알리는 메시지도 같은 lock 안에서 낸다
  (emit 은 큐에 넣기만 한다) — 메시지 순서 = 상태가 바뀐 순서다. 버린 녹음의 window · result 는 take 메시지(cancel · short)
  뒤에 나오지 않는다.
- ev    = 내보낸 메시지 번호(emit 이 붙인다). hello 는 '여기까지 담았다'를 같이 말하고, 새로 붙은 탭은 그 뒤의 것만 받는다.
- rev   = 정지/재생 전환마다 +1. 상태 메시지에 실어 보내고, 클라이언트는 낡은 rev 를 버린다.
- source_rev = 입력이 바뀔 때마다 +1. 시작 명령은 자기가 본 번호를 싣는다 — 그 사이 입력이 바뀌었으면 시작하지 않는다. 멈춤 · 취소는 자기가
  본 녹음(take_id)을 싣는다 — 그 사이 다른 녹음이 시작됐으면 그것을 건드리지 않는다.
- epoch = '녹음 세대'. 시작 · 취소 · 입력 전환마다 +1. 엔진에 맡긴 일은 자기 녹음이 아직 현재 녹음인지 확인하고서야
  결과를 낸다(버린 녹음의 결과가 늦게 도착해 화면을 되얼리는 레이스 차단).
- listen_gen = 실시간 값 세대. 느린 호출(엔진 live) 전에 잡고, 끝나고 비교한다.

엔진 호출은 전부 **엔진 스레드 하나**(single-thread executor)에서 한다. 이 스레드는 10초 단위가 완성될 때마다(2.5초) ring 에서
절대 sample 로 잘라 엔진 줄에 넣는다. 엔진이 밀리면 단위는 줄에 쌓일 뿐 버려지지 않고, 녹음의 마무리(finish)는 그 뒤에
선다 — 그래서 window k 는 늘 k+1 보다 먼저, 결과는 그 녹음의 모든 window 뒤에 나간다.

새 적용본은 한순간에 바뀐다: 옛 기준으로 낸 것을 내리고(result_clear) → 새 셋업을 알리고 → 듣던 녹음이면 이미 낸 단위들을 새
기준으로 다시 내고(같은 idx, 새 applied_rev) → 보던 녹음이면 다시 잰 결과를 낸다(rejudged). 기준 하나에 판정 하나다.
예시 묶음은 옆에서 만들어 엔진에 먼저 적용해 본다 — 엔진이 받아들인 그 순간에만 초안 · 적용본이 함께 바뀌고 듣던 녹음이 버려진다.
"""
import math
import os
import queue
import threading
import time
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor

import numpy as np

from . import config as C
from .audio import LevelMeter, NoSource, RingBuffer, RingOverrun
from .session import ANA_HOP_N, ANA_WIN_N, ROLE_OF, at_dial, audio_digest, votes

PURPOSES = ("inspect", "noise", "normal", "fault")
SETUP_PURPOSES = ("noise", "normal", "fault")      # 셋업 녹음의 용도(데모 화면 검사 = inspect)
PURPOSE_OF_ROLE = {"normal": "normal", "fault": "fault", "test": "inspect", "noise": "noise"}
LISTENING, FINISHING, DEAD = "listening", "finishing", "dead"
TAKE_MIN_N = int(round(C.TAKE_MIN_S * C.SR))
STOP_SLACK_N = int(round(C.STOP_SLACK_S * C.SR))
_NOW = object()                                    # _phase_now: 결과를 따로 넘기지 않았다


def jsonable(o):
    """JSON 으로 보낼 수 있게: numpy → python, NaN/Inf → None, tuple → list (ARCH 규칙 8).
    click 은 json.dumps(default=float) 였는데, NaN 이 그대로 'NaN' 토큰으로 나가 브라우저가 메시지를 통째로 버렸다."""
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return jsonable(o.tolist())
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        f = float(o)
        return f if math.isfinite(f) else None
    if o is None or isinstance(o, str):
        return o
    return str(o)


def margins() -> dict:
    """dial 자리마다의 여유 m — r ≤ m 이면 안쪽(hello.dial · dial 메시지)."""
    return {str(p): float(C.RANK_MARGIN[p]) for p in C.DIAL_POS}


class TimedRing(RingBuffer):
    """RingBuffer + 정해 둔 자리까지 sample 이 들어온 시각(time.monotonic). 10초를 채우려고 남은 블록을 기다리는 녹음은 그 블록이 마감 안에
    들어왔는지를 이 시각으로 가린다. 쓰기와 그 시각, 그리고 그것을 읽는 일(watch · seen)이 한 lock(_tlock) 안이다: 시각은 블록을 쓰기 직전에
    그 lock 안에서 읽으므로 쓰는 스레드가 늦게 적을 수 없고, 읽는 쪽은 '지금'과 그 시각을 같은 lock 안에서 보므로 시각이 아직 없으면 그 블록은
    '지금'보다 늦게 들어온다 — 두 스레드가 어떻게 밀려도 제때 온 블록은 받고 늦게 온 블록은 받지 않는다. 한 번에 한 자리만 잰다(기다리는
    녹음은 하나다)."""

    def __init__(self, capacity: int):
        super().__init__(capacity)
        self._watch = None                      # 재는 중인 기록 [자리, 그 자리까지 들어온 시각 | None]
        self._tlock = threading.Lock()

    def write(self, block, gen=None) -> bool:
        with self._tlock:
            t = time.monotonic()                # 이 블록이 들어오는 시각
            ok = super().write(block, gen)
            w = self._watch
            if ok and w is not None and self.write_idx >= w[0]:
                w[1], self._watch = t, None
        return ok

    def watch(self, pos):
        """지금 들어와 있는 자리와 그 시각, 그리고 pos 까지 들어오는 시각을 잴 기록을 한 순간에 → (write_idx, 지금, [pos, t])
        (이미 들어와 있으면 t = 지금). 앞의 기록은 버린다."""
        with self._tlock:
            now, w = time.monotonic(), self.write_idx
            rec = [int(pos), now if w >= pos else None]
            self._watch = None if rec[1] is not None else rec
        return w, now, rec

    def unwatch(self, rec):
        with self._tlock:
            if self._watch is rec:
                self._watch = None

    def seen(self, rec):
        """(지금, rec 의 자리까지 들어온 시각 | None) — 쓰기와 같은 lock 안에서. None 이면 그 자리는 '지금'보다 늦게 들어온다."""
        with self._tlock:
            return time.monotonic(), rec[1]


class LiveTake:
    """진행 중인 녹음 하나. state · stop 은 Pipeline._gen_lock 안에서만 바뀐다."""

    __slots__ = ("id", "label", "purpose", "role", "trigger", "motor", "source", "sr_orig", "src", "start", "target_n",
                 "stop", "state", "epoch", "n_cut", "n_scored", "n_win", "windows", "audio", "digest", "submitted",
                 "last_idx", "last_adv", "gap_at", "wait_until", "reach")

    def __init__(self, rid, label, purpose, trigger, start, target_n, src, epoch, motor=None, source=None, sr_orig=None):
        self.id, self.label, self.purpose, self.role = rid, label, purpose, ROLE_OF[purpose]
        self.trigger = trigger                  # "button"(마이크) | "file"
        self.motor, self.source, self.sr_orig = motor, source, sr_orig
        self.src = src                          # 시작할 때의 입력 — 그 사이 ctrl.src 가 바뀌어도 이 녹음의 끝은 여기서 읽는다
        self.start = int(start)                 # 첫 sample (ring 절대 위치)
        self.target_n = int(target_n)
        self.stop = None                        # 끝 sample 바로 뒤(finishing 부터)
        self.state = LISTENING
        self.epoch = epoch
        self.n_cut = 0                          # 엔진 줄에 넣은 10초 단위 수
        self.n_scored = 0                       # [엔진 스레드] 잰 단위 수 — 기준이 바뀌면 여기까지를 다시 잰다
        self.n_win = 0                          # 계산이 끝나 방송한 단위 수
        self.windows = []                       # 방송한 window 메시지(새로 붙은 탭의 hello 가 이어 그리게)
        self.audio = None
        self.digest = None                      # 셋업 녹음의 소리 digest(초안이 같은 소리를 두 번 세지 않게)
        self.submitted = False                  # 마무리(finish)를 엔진 줄에 넣었다
        self.last_idx, self.last_adv = int(start), time.time()
        self.gap_at = None                      # 시작 뒤 처음 소리를 잃은 자리(절대 sample, 가장 이른 것 — lost) — callback 이 바로 적는다(fail)
        self.wait_until = None                  # 멈춘 자리가 아직 안 왔을 때 그 블록을 기다리는 마감(time.monotonic) — _close_take 가 정한다
        self.reach = None                       # 그 자리까지 ring 에 써진 시각을 재는 기록(TimedRing.watch) — 기다릴 것이 없으면 None

    def lost(self, at):
        """at 에서 소리를 잃었다(Pipeline._gap_lock 안에서). 시작 뒤의 것이면 가장 이른 자리를 남긴다 — 늦게 읽은 앞 자리가 먼저 적힌
        뒤 자리에 가려지면, 처음 0.1초에 끊긴 녹음에 '안'이 나온다."""
        if at > self.start and (self.gap_at is None or at < self.gap_at):
            self.gap_at = at


class _StartMark:
    """놓이는 중인 마이크 녹음의 첫 sample 과 그 뒤에 처음 잃은 자리 — 녹음(LiveTake)이 놓이기 전까지 끊김을 대신 받는다
    (Pipeline._gap_lock 안에서)."""

    __slots__ = ("start", "gap_at")

    def __init__(self, start):
        self.start, self.gap_at = int(start), None

    lost = LiveTake.lost


class Pipeline(threading.Thread):
    def __init__(self, ring, win_queue, engine, session, emit, realtime=True, save_dir=None):
        super().__init__(daemon=True, name="pipeline")
        self.ring, self.q, self.eng, self.session = ring, win_queue, engine, session
        self._sink = emit                       # 메시지가 나가는 곳 — emit() 만 부른다
        self.ev = 0                             # 지금까지 내보낸 메시지 번호
        self.realtime = realtime
        self.save_dir = save_dir
        self.stop_flag = threading.Event()
        # 엔진은 이 스레드 하나에서만 돈다 — 직렬화가 곧 엔진의 스레드 안전이다.
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engine")
        # 녹음 상태 · 세대 번호 · 떠 있는 결과를 바꾸는 일은 전부 이 lock 안에서(WS · 파이프라인 두 스레드가 바꾼다).
        # RLock — 확정 중에 _auto_pause → _bump 가 같은 스레드에서 다시 잡는다. 순서: _gen_lock → session.lock · 소스 lock.
        self._gen_lock = threading.RLock()

        self.paused = True                      # 진실. 정지가 아니면 늘 녹음 하나가 진행 중이다
        self.rev = 0                            # 정지/재생 전환 revision
        self.listen_gen = 0                     # 실시간 값 세대
        self.epoch = 0                          # 녹음 세대
        self.phase = "standby"                  # standby | listening | finishing | result
        self.purpose = "inspect"
        self.dial = C.DIAL_DEFAULT              # 판정 기준 세 자리(-1 느슨 · 0 보통 · 1 엄격)
        self._take = None                       # 진행 중인 녹음(LiveTake) — 듣는 중 · 정리 중
        self._rejudge = None                    # 적용 뒤 다시 재는 직전 결과 token
        self._busy = None                       # 셋업 작업 중("apply" | "import" | "preset")
        self._setup_epoch = 0                   # 셋업 초기화 세대 — 그 전에 시작한 가져오기는 버린다
        self._result_seq = 0                    # result 를 낼 때마다 +1 (늦게 온 다시 재기 · 감도 시연 폐기)
        self.last_result = None                 # 재접속 · 중복 pause 때 다시 보내는 마지막 결과
        self.last_variants = None
        self._eng_n_motor = 0                   # [엔진 스레드] 엔진이 지금 들고 있는 기준의 모터 수
        self._eng_rev = 0                       # [엔진 스레드] 그 기준의 번호(확정되면 session.applied_rev 가 된다)
        self._reqs = queue.Queue()              # 무거운 일 · 엔진이 끝낸 일 (이 스레드가 처리)
        self._err = None                        # 다른 스레드가 올린 오디오 오류 문장
        self._gaps = deque(maxlen=256)          # 아직 안 본 입력 overflow 의 자리(절대 sample)
        self._mark = None                       # 놓이는 중인 마이크 녹음의 첫 sample · 끊김(_StartMark) — start_take 가 장치 · 세션을 기다리는 동안
        # 그 줄 · 녹음의 첫 끊김 · 녹음을 놓는 일(_take · _mark)을 함께 지키는 작은 lock. callback 스레드도 잡으므로 이 안에서는 다른 lock 을
        # 잡지 않는다
        self._gap_lock = threading.Lock()
        self._last_win = time.time()
        self.meter = LevelMeter()               # 상태 줄의 level · '방 소음보다 N dB'
        self._live_busy = False
        self._live_next = 0
        self._warned = set()                    # 한 번만 찍는 경고
        self._warn_next = 0.0                   # 다음 오디오 경고를 낼 수 있는 시각
        self.session_t0 = time.time()
        self.n_windows = 0
        self._src = None
        self.source_rev = 0                     # 입력 번호(바뀔 때마다 +1)
        self.switching = False                  # 입력을 갈아 끼우는 중 — 이때는 녹음을 시작하지 않는다
        self.slicer = None
        self._saves = []                        # --save-dir 에 쓰고 있는 스레드들

    # ── 내보내기 ────────────────────────────────────────────────
    def emit(self, msg, to=None):
        """메시지 하나를 번호(ev)를 붙여 내보낸다(어느 스레드에서든, 넣기만 한다). to = 그 탭에만 보내는 답.
        번호 순서가 곧 나가는 순서가 되도록 _gen_lock 안에서 한다 — hello_state 도 같은 lock 에서 ev 를 읽으므로 hello 에 이미 담긴
        일과 그 뒤의 일이 정확히 갈린다 — 막 붙은 탭이 같은 window 를 hello 와 방송으로 두 번 받지 않는다."""
        with self._gen_lock:
            self.ev += 1
            m = dict(msg, ev=self.ev)
            if to is None:
                self._sink(m)
            else:
                self._sink(m, to)

    # ── 입력 소스 ───────────────────────────────────────────────
    @property
    def src(self):
        return self._src

    @src.setter
    def src(self, v):
        """main 이 입력을 갈아 끼울 때 쓴다(입력 번호 +1). 새 입력 시작과 이전 입력 복구가 모두 실패해 '입력 없음'(NoSource)으로
        떨어지면 보이던 결과도 내린다 — 'device none · 대기' 화면에 이전 모터의 판정이 남지 않게."""
        with self._gen_lock:
            if v is not self._src:
                self.source_rev += 1
            self._src, self.switching = v, False
            if isinstance(v, NoSource) and (self.last_result is not None or self._rejudge is not None):
                self.clear_result("no_input")

    def _gate_src(self, run: bool):
        """파일 소스면 읽기를 함께 멈추거나 잇는다. 마이크면 아무 일도 하지 않는다."""
        g = getattr(self._src, "gate", None)
        if g:
            try:
                g(run)
            except Exception:
                pass

    def _src_info(self) -> dict:
        try:
            return self._src.info() if self._src is not None else {"kind": "none"}
        except Exception:
            return {"kind": "none"}

    def current_source(self):
        """(지금 입력, 그 번호) 를 한 순간에 — 'replay' 가 다시 들을 파일과 그때의 번호."""
        with self._gen_lock:
            return self._src, self.source_rev

    def source_state(self) -> dict:
        """지금 입력과 그 번호 — hello 와 device 메시지가 같은 것을 싣는다."""
        with self._gen_lock:
            dev = dict(self._src_info(), rev=self.source_rev)
            return {"device": dev, "source": dev, "source_rev": self.source_rev}

    def device_msg(self, inputs, **more) -> dict:
        """지금 입력을 알리는 메시지. source_rev(= device.rev = source.rev)가 그 번호다 — 페이지는 이 번호를 시작 명령에 실어 보낸다.
        inputs = 마이크 목록(묻는 데 시간이 걸릴 수 있어 부르는 쪽이 lock 밖에서 얻어 온다)."""
        return dict({"type": "device", "inputs": inputs}, **self.source_state(), **more)

    def set_source(self, src, inputs, clear=False, start=False):
        """새 입력을 놓고 알린다. clear = 다른 입력을 골랐다(이전 모터의 판정을 내린다). start = 그 입력으로 바로 듣는다 — 입력 번호 +1 →
        result_clear → device → resume · take start 가 한 lock 안이라 그 사이에 다른 탭의 명령이 끼어들지 않는다."""
        with self._gen_lock:
            self.src = src
            if clear:                           # last_result 를 비우고 result_clear 를 보낸다(hello 도 같게)
                self.clear_result("source")
            if start:
                self.emit(self.device_msg(inputs))
                why = self.start_take("inspect", source_rev=self.source_rev)
                if why is None:
                    return
                self._error(*why)               # 켜자마자 멈춘 입력 — 대기로 남는다(다시 듣기였으면 그 전의 결과가 다시 뜬다)
                self._back_to_result()
            self.ack()
            self.emit(self.device_msg(inputs, standby=True))

    # ── 세대 번호 · 결과 비우기 ─────────────────────────────────
    def _bump(self, *names):
        with self._gen_lock:
            for n in names:
                setattr(self, n, getattr(self, n) + 1)

    def clear_result(self, reason="source"):
        """보이던 결과 · 감도 시연을 내린다(어느 스레드에서든). _result_seq 도 올려 늦게 오는 다시 재기 · 감도 시연을 버린다. hello 는 이
        순간부터 결과 없이 나간다. reason: reference(새 기준 — 같은 녹음을 다시 재서 곧 보낸다) · stale(새 기준인데 다시 잴 화면이
        아니다) · failed(다시 재지 못했다) · removed(그 녹음이 목록에서 사라졌다) · source(다른 입력을 골랐다) · no_input · session."""
        with self._gen_lock:
            self.last_result = None
            self.last_variants = None
            self._rejudge = None
            self._result_seq += 1
            if self.phase == "result":
                self.phase = "standby"
            self.emit({"type": "result_clear", "reason": reason})

    def _check_shown(self):
        """떠 있는(다시 재는 중인 것도) 결과의 녹음이 목록에서 사라졌으면 결과도 내린다 — 소리(/rec/…)가 404 인 결과가 화면에 남지
        않게. 셋업 녹음은 초안에서 빠진 순간이다(적용본이 아직 쥐고 있어도 사람은 그것을 지웠다)."""
        with self._gen_lock:
            if self.last_result is not None:
                rid = self.last_result["rec"]["id"]
            elif self._rejudge is not None:
                rid = self._rejudge["rec"].id
            else:
                return
            if self._listed(rid) is None:
                self.clear_result("removed")

    def _listed(self, rid):
        """목록에 있는 녹음(검사 녹음, 또는 초안에 있는 셋업 녹음) — 없으면 None."""
        rec = self.session.get(rid)
        return rec if rec is not None and (rec.role == "test" or self.session.in_setup(rid)) else None

    # ── WS(이벤트 루프)에서 직접 부른다 ────────────────────────
    def ack(self, to=None):
        """지금의 정지/재생 상태를 다시 알린다 — 중복 명령은 무시하지 않고 현재 상태로 답해 어긋난 탭을 치유한다."""
        with self._gen_lock:
            self.emit({"type": "paused" if self.paused else "resume", "rev": self.rev}, to)

    def tell_state(self, to):
        """그 탭에만 지금 상태를: 정지/재생, 결과 화면이면 그 결과까지. 결과를 찾아 보내는 일이 한 lock 안이다 — 그 사이 지운 녹음의 '안'이
        result_clear 뒤에 다시 나가지 않게."""
        with self._gen_lock:
            self.ack(to)
            if self.last_result is not None and self.phase == "result":
                self.emit(self.last_result, to)

    def tell_source(self, to, why, inputs):
        """그 탭에만: 시작하지 않은 까닭(입력이 바뀌었다) → 지금 입력과 그 번호 → 지금 상태(정지/재생, 결과 화면이면 그 결과). '대기'(standby)는
        정말 대기일 때만 붙인다 — 결과 화면인데 대기라고 하면 그 탭이 떠 있는 결과를 내린다. 전부 한 lock 안이라 그 사이에 바뀌지 않는다."""
        with self._gen_lock:
            self.emit({"type": "error", "code": why[0], "msg": why[1]}, to)
            self.emit(self.device_msg(inputs, **({"standby": True} if self._phase_now() == "standby" else {})), to)
            self.tell_state(to)

    def _another(self, take_id) -> bool:
        """부르는 화면이 본 녹음(take_id)이 지금 녹음이 아니다 — 이미 끝났거나 다른 것이 시작됐다. 안 주면 지금 녹음을 말한다."""
        return take_id is not None and (self._take is None or self._take.id != str(take_id))

    def start_take(self, purpose="inspect", same_as=None, source_rev=None):
        """듣기를 시작한다 → None(시작했다) 또는 (code, msg)(시작하지 못한 까닭, 상태는 그대로).
        파일이면 그 파일의 첫 sample 부터, 마이크면 요청을 받은 지금부터. 진행 중인 녹음이 있으면 새로 시작하지 않는다.
        source_rev = 부르는 화면이 본 입력 번호. 지금 번호와 다르면 시작하지 않는다 — 다른 탭이 그 사이 바꾼 입력(다른 모터)이 이 화면이
        고른 모터 이름으로 녹음되지 않게. None 이면 묻지 않는다(서버 안에서 부를 때 — 탭의 resume · replay · 셋업 녹음은 늘 번호를 내고,
        없으면 틀린 번호로 친다)."""
        if purpose not in PURPOSES:
            return "bad_role", f"unknown role {purpose!r}"
        with self._gen_lock:
            if self.switching or (source_rev is not None and source_rev != self.source_rev):
                return "source_changed", "the input was changed - no take started; check the input and start again"
            if self._take is not None:
                return "busy", "a take is already in progress"
            src, info = self._src, self._src_info()
            kind = info.get("kind")
            if kind not in ("mic", "file"):
                return "no_input", "no input is selected - pick a microphone or a file from the menu"
            setup = purpose in SETUP_PURPOSES
            if setup and kind != "mic":
                return "record_needs_mic", "setup takes are recorded from a microphone - import a file instead"
            if setup and self._busy:
                return "busy", f"setup is busy ({self._busy})"
            mark = None
            if kind == "mic":
                # 마이크 녹음은 요청을 받은 이 순간의 sample 부터다: 아래에서 장치(is_alive) · 세션(lock — 번호 · 이름)을 기다리는 동안 들어온
                # 소리도 이 녹음이고, 그동안 알려진 끊김도 이 녹음의 것이다. 첫 sample 과 끊김 추적을 _gap_lock 안에서 한 번에 정한다 — 그 앞에
                # 알려진 끊김은 callback 이 블록을 쓰기 전에 알린 자리라 첫 sample 이거나 그 앞이다(길이가 정해진 줄 _gaps 에서 밀려나도 된다).
                # 누른 순간을 담고 있던 callback 블록(50 ms 이하)이 통째로 들어올 수 있다 — 정속 모터의 소리다.
                with self._gap_lock:
                    mark = self._mark = _StartMark(self.ring.write_idx)
            try:
                return self._start_marked(purpose, same_as, src, info, kind, setup, mark)
            finally:
                if mark is not None:
                    with self._gap_lock:
                        if self._mark is mark:          # 시작하지 못했다 — 추적을 거둔다(시작했으면 녹음이 넘겨받았다)
                            self._mark = None

    def _start_marked(self, purpose, same_as, src, info, kind, setup, mark):
        """start_take 의 나머지(_gen_lock 안에서): 장치 · 셋업 길이 · 번호 · 이름을 정하고 녹음을 놓는다. mark = 마이크의 첫 sample · 끊김."""
        try:
            alive = bool(src.is_alive())
        except Exception:
            alive = True
        if not alive:
            return "input_lost", "the input has stopped - pick it again from the menu"
        s = self.session
        if setup and not self._fits(self.target_s(purpose), purpose == "noise"):
            return self._setup_full()
        rid = s.new_id()
        motor = source = sr = None
        if kind == "file":
            source = {"kind": info.get("src"), "id": info.get("id"), "label": info.get("label")}
            motor = s.motor_of_source(source["kind"], source["id"])
            sr = getattr(src, "sr_orig", None)
            target_n = min(len(src.data), int(round(C.TAKE_MAX_S * C.SR)))
            start = src.begin()                 # 그 파일의 첫 sample 이 놓일 자리(파일은 우리가 흘려 끊김이 없다)
        else:
            if setup and purpose != "noise":
                motor = f"mic:{rid}"            # 마이크: 녹음마다 새 모터
                if same_as is not None:          # '같은 모터 한 번 더'
                    motor = s.motor_of_take(str(same_as))
                    if motor is None:
                        return "not_found", "no such normal take - cannot add another recording of the same motor"
            target_n = int(round(self.target_s(purpose) * C.SR))
            start = mark.start
        self._bump("rev", "epoch", "listen_gen")
        label = s.reserve_label(rid, purpose, motor)
        with self._gap_lock:                    # 녹음을 놓는다 — 이 뒤의 끊김은 녹음이 직접 받는다(fail)
            tk = LiveTake(rid, label, purpose, "file" if kind == "file" else "button", start, target_n, src, self.epoch,
                          motor=motor, source=source, sr_orig=sr)
            if mark is not None:
                tk.gap_at, self._mark = mark.gap_at, None
            self._take = tk
            for at in self._gaps:
                tk.lost(at)
        self._live_next = 0
        self.meter.reset()
        self.phase, self.purpose = "listening", purpose
        self.paused = False
        self.emit({"type": "resume", "rev": self.rev})
        self.emit(self._take_msg(tk, "start", 0.0))
        return None

    def target_s(self, purpose) -> float:
        """마이크 녹음의 목표 길이. 첫 정상 모터는 60초(한 대 기준은 겹치지 않는 10초 여섯 개가 필요하다), 그다음은 30초."""
        if purpose == "noise":
            return C.NOISE_S
        if purpose == "normal":
            return C.NORMAL_TAKE_S if self.session.normals else C.REF_TAKE_S
        return C.SAMPLE_TAKE_S if purpose == "fault" else C.INSPECT_TAKE_S

    @staticmethod
    def _setup_full():
        return "setup_full", (f"the setup recordings would exceed {C.SETUP_MAX_TOTAL_S / 60:g} minutes in total - "
                              "remove some (or start over) first")

    def pause_now(self, take_id=None) -> bool:
        """멈춤 = 듣기를 끝낸다. 10초 이상이면 그때까지를 녹음으로 남겨 분석하고(finishing), 짧으면 버린다(take short).
        멈춘 순간을 먼저 정한다: 그때까지 들어온 자리와 그 시각, 그리고 10초째 sample 이 들어오는 시각을 잴 기록을 한 번에(TimedRing.watch) —
        아래에서 장치를 묻느라 늦어져도 녹음의 끝과 마감은 이 순간의 것이다.
        10초에 STOP_SLACK_S 안으로 모자라면 남은 블록을 기다려 10초를 채운다 — 소리는 블록으로 늦게 도착해서, 기다리지 않으면
        10.001초를 듣고 멈춘 녹음이 9.984초로 잘려 버려진다(화면의 숫자는 이미 10.0 이다). 남은 블록은 멈춘 순간부터 PAUSE_STALL_S 안에
        ring 에 들어와야 한다 — 어느 입력이든, 들어온 시각으로 가린다(_advance).
        이미 끊긴 입력이면 남기지 않는다 — 20초에 죽은 마이크의 녹음을 멈추면 그때까지의 소리로 '안'이 나올 것이다. 10초를 이미 받았거나
        남은 블록을 기다리는 경우엔 장치가 죽었을 때만이다: 블록이 잠깐 늦는 것(stall)은 잃은 것이 아니다 — 무손실 녹음을 잠깐 멈칫한
        뒤에 멈췄다고 버리지 않는다. 잃은 소리는 _check_audio 가 따로 본다.
        take_id = 그 화면이 본 녹음(없으면 지금 녹음). 지금 녹음이 아니면 아무것도 바꾸지 않는다.
        True = 상태가 바뀜 / False = 이미 정지 · 다른 녹음(부르는 쪽이 현재 상태를 다시 알린다)."""
        with self._gen_lock:
            if self.paused or self._another(take_id):
                return False
            tk, lost = self._take, None
            listening = tk is not None and tk.state == LISTENING
            if listening:
                least = tk.start + TAKE_MIN_N
                w, t0, reach = self.ring.watch(least)       # 멈춘 순간
            self._gate_src(False)               # 파일이면 읽기도 멈춘다 — 이 뒤로 ring 에 더 써지지 않는다
            self.paused = True
            self._bump("rev", "listen_gen")
            self.emit({"type": "paused", "rev": self.rev})
            if listening:
                end = self._end_of(tk)
                stop = min(w, end)
                wait = least - STOP_SLACK_N <= stop < least <= end
                # 남은 블록을 기다릴 녹음은 장치가 죽었을 때만 여기서 버린다 — 그 전에 마이크가 잠깐 쉬었는지는 묻지 않는다(마감이 가린다)
                lost = self._input_lost(tk, None if stop >= least or wait else C.PAUSE_STALL_S)
                if lost or not wait:
                    self.ring.unwatch(reach)
                if lost:
                    self._kill_take("audio")
                elif wait:
                    self._close_take(tk, least, "stop", (t0 + C.PAUSE_STALL_S, reach))
                    self._gate_src(True)        # 파일도 그만큼 더 흘린다 — _advance 가 다 받으면 닫는다
                else:
                    self._close_take(tk, stop, "stop")
        if lost:
            self._error("capture_audio", lost)
        return True

    def cancel_now(self, reason="user", take_id=None) -> bool:
        """진행 중인 녹음을 버리고 멈춘다(길이와 상관없이). 버린 것이 있었으면 True. take_id 는 pause_now 와 같다 — 다른 탭의 늦은 취소가
        이미 시작한 다음 녹음을 버리지 않게."""
        with self._gen_lock:
            if self._another(take_id):
                return False
            hit = self._kill_take(reason)
            self._pause_if_running()
        return hit

    def _cancel_upto(self, epoch, reason):
        with self._gen_lock:
            if self._take is None or self._take.epoch <= epoch:
                self.cancel_now(reason)

    def set_dial(self, pos) -> bool:
        """판정 기준 자리. 점수는 자리와 무관하므로 녹음 · 분석을 무효로 하지 않는다. 떠 있는 결과와 듣는 중인 녹음의 안/밖 · 개수만 새
        자리로(목록 · /rec/{id} 는 읽을 때 지금 자리로 본다)."""
        if isinstance(pos, bool) or pos not in C.DIAL_POS:
            return False
        with self._gen_lock:
            self.dial = int(pos)
            if self.last_result is not None:
                self.last_result = self._redial(self.last_result)
            if self.last_variants is not None:
                self.last_variants = self._redial_ladder(self.last_variants)
            if self._take is not None:
                self._take.windows = self._redial_windows(self._take.windows)
            self.emit({"type": "dial", "pos": self.dial, "margins": margins()})
        try:
            self.pool.submit(setattr, self.eng, "dial_pos", int(pos))     # 엔진의 값도 엔진 스레드에서만 바꾼다
        except RuntimeError:                    # 내려가는 중
            pass
        return True

    def req(self, *item):
        """파이프라인 스레드에서 처리할 요청을 넣는다(셋업 · 예시 묶음 · 세션). 묶음 · 초기화가 버리는 녹음은 **요청한 순간까지**의
        것뿐이다 — 그때의 epoch 를 같이 넣는다(요청이 처리되기 직전에 시작한 녹음은 새 셋업의 것이다)."""
        self._reqs.put(item + (self.epoch,) if item[0] in ("preset", "session") else item)

    def begin_switch(self, quiet=False):
        """입력 전환이 시작됐다 — 그 결과를 놓을 때까지(set_source · switch_failed) 녹음을 시작하지 않는다. 흐르던 파일은 지금 세우고 그
        녹음을 버린다: 메뉴를 누른 순간 페이지는 그 소리를 껐고, 새 입력을 여는 데 오래 걸려도 그 뒤에 옛 파일의 판정이 나오면(hello 에도)
        안 된다. 마이크 녹음은 그대로 둔다 — 새 입력을 열지 못하면 이어진다. quiet = 새 입력으로 바로 이어 듣는다(정지는 알리지 않는다)."""
        with self._gen_lock:
            self.switching = True
            if self._src_info().get("kind") == "file":
                self._kill_take("source")
                self._pause_if_running(quiet)

    def switch_failed(self, post, inputs, msg):
        """입력 전환이 실패했다: 그 자리에 놓을 입력(post — 되살린 옛 입력 · 입력 없음, None 이면 옛 입력이 그대로다)을 놓고 실패를 알린다.
        놓는 일과 처리가 한 lock 안이다 — 놓은 입력의 번호를 받은 다른 탭이 그 사이에 녹음을 시작해도 이 처리가 그 녹음을 버리지 않는다.
        흐르던 파일의 녹음은 begin_switch 가, 마이크 녹음은 전환 경계(req_source_switch)가 이미 버렸고, 경계 전에 실패했으면 마이크 녹음은
        이어진다. 녹음이 없고 그 전의 결과가 남아 있으면 다시 결과 화면이다(_back_to_result). device 의 standby = 도는 녹음이 없다."""
        with self._gen_lock:
            if post is not None:
                self.src = post                 # 입력 번호 +1, 전환이 끝난다(입력 없음이면 결과도 내린다)
            self.switching = False
            self.emit({"type": "error", "code": "input_switch_failed", "msg": msg})
            if post is not None:
                self.cancel_now("source")
            self._back_to_result()
            self.ack()
            self.emit(self.device_msg(inputs, **({"standby": True} if self._take is None else {})))

    def req_source_switch(self, quiet=False):
        """입력 전환 경계 — 옛 소스를 닫고 새 소스를 열기 **전에** 부른다. 진행 중인 녹음을 버리고 멈추며, 이 순간부터 옛 소스가 ring 에
        쓰는 것은 버려진다(닫지 못한 마이크라도). 새 소스가 놓일 때까지(src) 녹음은 시작하지 않는다.
        quiet = 새 입력으로 바로 이어 듣는다(set_source start) — 정지는 알리지 않는다(곧 resume 이 나간다)."""
        with self._gen_lock:
            self.switching = True
            self._kill_take("source")
            self._pause_if_running(quiet)
            self.ring.claim()
            self._bump("listen_gen")
            self.meter.reset()
            self.phase = "standby"
        self._reqs.put(("source_switch",))

    def fail(self, msg, at=None):
        """소스 · 슬라이서 오류 훅(콜백 스레드에서도 불린다 — 넣기만 한다). 입력 overflow 는 자리와 함께 따로 남긴다."""
        msg = str(msg)
        if at is not None and msg.startswith("input overflow"):
            try:
                at = int(at)
            except (TypeError, ValueError):
                pass
            else:
                with self._gap_lock:
                    self._gaps.append(at)
                    # 듣는 중인(놓이는 중인) 녹음이 첫 끊김의 자리를 스스로 기억한다 — 줄(_gaps)은 길이가 있어 밀려난다
                    tk = self._take if self._take is not None else self._mark
                    if tk is not None:
                        tk.lost(at)
                return
        self._err = msg

    def eng_call(self, fn, *args, **kw):
        """HTTP 경로(A/B · 섞기 · 표시)도 엔진은 엔진 스레드에서만 — concurrent Future 를 돌려준다."""
        return self.pool.submit(fn, *args, **kw)

    def analyse_rec(self, rec):
        """장부의 녹음 하나를 지금 기준으로 다시 잰다(엔진 스레드) — concurrent Future → (Result, 그때의 applied_rev)."""
        return self.pool.submit(self._run_analyse, rec)

    # ── 녹음 상태 바꾸기 (전부 _gen_lock 안에서) ───────────────
    def _take_msg(self, tk, event, dur_s, **more):
        m = {"type": "take", "event": event, "take_id": tk.id, "label": tk.label, "purpose": tk.purpose,
             "target_s": round(tk.target_n / C.SR, 3), "dur_s": round(float(dur_s), 3), "trigger": tk.trigger,
             "t0_abs": tk.start, "motor": tk.motor, "rev": self.rev}
        m.update(more)
        return m

    def _end_of(self, tk) -> int:
        """이 녹음이 끝나는(끝날) ring 위치: 멈춘 자리, 아니면 목표 길이, 파일이면 마지막 진짜 sample 까지(그 뒤는 무음이다)."""
        if tk.stop is not None:
            return tk.stop
        end = tk.start + tk.target_n
        eof = getattr(tk.src, "end_abs", None)
        if eof is not None and tk.trigger == "file":
            end = min(end, int(eof))
        return end

    def _heard_s(self, tk) -> float:
        stop = tk.stop if tk.stop is not None else min(self.ring.write_idx, self._end_of(tk))
        return max(0, stop - tk.start) / C.SR

    def _pause_if_running(self, quiet=False):
        if not self.paused:
            self._gate_src(False)
            self.paused = True
            self._bump("rev", "listen_gen")
            if not quiet:
                self.emit({"type": "paused", "rev": self.rev})

    def _auto_pause(self):
        """결과를 낸 뒤의 자동 정지(연출). 알림은 결과 메시지의 rev 가 겸한다."""
        with self._gen_lock:
            if not self.paused:
                self._gate_src(False)
                self.paused = True
                self._bump("rev", "listen_gen")

    def _forget_take(self, tk):
        self._gate_src(False)
        tk.state = DEAD                         # 엔진 줄에 남은 이 녹음의 단위 · 마무리는 계산하지 않고 지나간다
        self._take = None
        self.session.release_label(tk.id)
        self._bump("epoch")
        self.phase, self.purpose = "standby", "inspect"

    def _kill_take(self, reason) -> bool:
        tk = self._take
        if tk is None:
            return False
        heard, stage = self._heard_s(tk), tk.state
        self._forget_take(tk)
        self.emit(self._take_msg(tk, "cancel", heard, reason=reason, stage=stage))
        if reason != "source":                  # 입력을 바꿔 버린 것이 아니면 앞 결과가 다시 화면에 뜬다
            self._back_to_result()
        return True

    def _close_take(self, tk, stop, why, wait=None):
        """listening → finishing(10초 이상) 또는 버림(short). why = "stop"(사람이 멈춤) | "end"(목표 · 파일 끝).
        wait = (마감, 기록) — 멈춘 자리가 아직 안 들어왔다(pause_now 가 멈춘 순간에 정했다). 그 둘을 먼저 놓고 나서 finishing 을 놓는다:
        _advance 는 lock 없이 state 를 보므로, 기다릴 것이 아직 없는 finishing 을 보면 들어오지 않은 소리 앞에서 파일을 닫았다."""
        n = max(0, int(stop) - tk.start)
        if n < TAKE_MIN_N:
            self._forget_take(tk)
            self.emit(self._take_msg(tk, "short", n / C.SR, reason=why))
            self._pause_if_running()
            self._back_to_result()
            return
        tk.stop = tk.start + n
        if wait is not None:
            tk.wait_until, tk.reach = wait
        tk.state = FINISHING
        self.phase = "finishing"
        self._gate_src(False)                   # 파일은 녹음이 끝난 자리에서 같이 선다
        self.emit(self._take_msg(tk, "done", n / C.SR, reason=why))

    def _abort(self, tk, reason, code, msg):
        """그 녹음만 버린다(fail-close) + 오류 알림."""
        with self._gen_lock:
            if self._take is not tk:
                return
            self._kill_take(reason)
            self._pause_if_running()
        self._error(code, msg)

    # ── 메인 루프 ───────────────────────────────────────────────
    def run(self):
        while not self.stop_flag.is_set():
            self._handle_reqs()
            try:
                self._check_audio()
                self._advance()
            except Exception as e:              # 이 스레드는 죽으면 안 된다
                if self.stop_flag.is_set():
                    return
                why = f"pipeline step failed: {type(e).__name__}: {e}"
                tk = self._take
                if tk is not None:
                    self._abort(tk, "failed", "pipeline_error", why)
                else:
                    self._error("pipeline_error", why)
            try:
                _k, start, w = self.q.get(timeout=0.05)
            except queue.Empty:
                continue
            self._last_win = time.time()
            self.n_windows += 1
            lag_s = (self.ring.write_idx - (start + C.WIN_N)) / C.SR
            if self.realtime and not self.paused and lag_s > C.MAX_LAG_S:
                self._drain()                   # 실시간 값만 건너뛴다 — 녹음의 단위는 ring 에서 절대 위치로 자르므로 그대로다
                self._warn(f"pipeline lag {lag_s:.1f}s")
                continue
            if self.paused:                     # 정지는 정지다 — 실시간 값 · level 전부 멈춘다
                continue
            try:
                self._process(start, w)
            except Exception as e:
                self._error("pipeline_error", f"live step failed: {type(e).__name__}: {e}")

    def stop(self):
        self.stop_flag.set()
        tk = self._take
        if tk is not None:
            tk.state = DEAD
        try:
            self.pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _drain(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass

    def _process(self, start, w):
        """1초 창 하나(0.25초마다): 상태 줄의 level 과 실시간 5축. 이 녹음이 시작된 뒤의 소리만 본다."""
        tk = self._take
        if tk is None or start < tk.start or float(np.abs(w).max()) < C.SILENT_PEAK:
            return
        self.meter.push(w)
        if tk.state == LISTENING:
            self._maybe_live(start, w, self.listen_gen)

    # ── 오디오 오류 ─────────────────────────────────────────────
    def _warn(self, msg):
        """아무 녹음도 무효로 하지 않은 오디오 경고. 끊김이 줄줄이 나도 화면 · 로그에는 5초에 한 번만."""
        now = time.monotonic()
        if now < self._warn_next:
            return
        self._warn_next = now + 5.0
        print(f"[pipeline] audio warning - {msg}")
        self.emit({"type": "error", "code": "audio_warn", "msg": msg})

    def _check_audio(self):
        """fail-close: 녹음 구간 **안**의 끊김이면 그 녹음을 버린다. 구간 밖의 끊김은 아무것도 무효로 하지 않는다.
        at == start 는 끊김 뒤에서 시작한 녹음, at ≥ 끝은 이미 다 받은 녹음이다. 녹음마다 가장 이른 끊김(gap_at) 하나면 된다.
        callback 이 적어 두고, 녹음을 놓던 순간의 것은 start_take 가 줄에서 옮겨 적는다 — 여기서 늦게 읽은 것도 더 이르면 그 자리로."""
        n = 0
        with self._gen_lock:
            tk = self._take
            with self._gap_lock:
                while self._gaps:
                    at, n = self._gaps.popleft(), n + 1
                    if tk is not None:
                        tk.lost(at)
            hole = tk is not None and tk.gap_at is not None and tk.gap_at < self._end_of(tk)
        if hole:
            self._abort(tk, "audio", "capture_audio", "input overflow inside the take - cancelled")
        elif n:
            self._warn("input overflow (capture)")
        if self._err:
            msg, self._err = self._err, None
            tk = self._take
            if tk is not None and tk.state == LISTENING and msg.startswith(("file source failed", "input overflow")):
                self._abort(tk, "audio", "capture_audio", msg)
            else:
                self._warn(msg)

    def _input_lost(self, tk, stall_s=None):
        """소리를 더 받아야 하는 녹음의 입력이 끊겼으면 그 까닭(영어 한 줄), 아니면 None. 이미 끝까지 받은 녹음은 끊긴 것이 아니다.
        stall_s = 살아 있다는 마이크가 이만큼 sample 을 안 주고 있으면 그것도 끊긴 것으로 본다(파일은 우리가 흘리므로 묻지 않는다)."""
        w = self.ring.write_idx
        if w >= self._end_of(tk):
            return None
        try:
            alive = bool(tk.src.is_alive())
        except Exception:
            alive = True
        if not alive:
            return "the input stopped during the take - cancelled"
        if stall_s is not None and tk.trigger != "file" and w == tk.last_idx and time.time() - tk.last_adv > stall_s:
            return f"the input delivered no sound for {time.time() - tk.last_adv:.1f} s - take cancelled"
        return None

    # ── 녹음 진행 ───────────────────────────────────────────────
    def _advance(self):
        tk = self._take                         # 한 번만 읽는다 — WS 스레드가 버릴 수 있다(그러면 아래 일은 헛일이 될 뿐이다)
        if tk is None:
            return
        w, now = self.ring.write_idx, time.time()
        if w != tk.last_idx:
            tk.last_idx, tk.last_adv = w, now
        if tk.state == LISTENING:
            if now - tk.last_adv > C.TAKE_STALL_S:      # 장치는 살아 있다는데 소리가 안 온다
                self._abort(tk, "timeout", "capture_timeout", f"no audio for {C.TAKE_STALL_S:.0f} s - take cancelled")
                return
            lost = self._input_lost(tk)         # 장치가 죽었다(마이크 뽑힘 등) — 30초를 기다리지 않는다
            if lost:
                self._abort(tk, "audio", "capture_audio", lost)
                return
            end = self._end_of(tk)
            if not self._cut_windows(tk, min(w, end)):
                return
            if w >= end:
                with self._gen_lock:
                    if self._take is tk and tk.state == LISTENING:
                        self._close_take(tk, end, "end")
        if tk.state == FINISHING and not tk.submitted:
            if tk.reach is not None:            # 10초에 조금 모자라게 멈췄다(pause_now) — 남은 블록을 기다린다. 마감은 어느 입력이든 같다
                now, t = self.ring.seen(tk.reach)           # 쓰기와 같은 lock 에서 — t 가 아직 없으면 그 블록은 now 보다 늦게 들어온다
                lost = None
                if t is None and now <= tk.wait_until:
                    lost = self._input_lost(tk)             # 마감 전이다 — 장치가 죽었으면 더 기다리지 않는다
                    if not lost:
                        return                  # 기다린다
                if lost or t is None or t > tk.wait_until:  # 장치가 죽었거나 · 마감까지 안 왔거나 · 마감 뒤에 들어왔다(파이프라인이 먼저 봤어도)
                    self._abort(tk, "audio", "capture_audio", lost or f"the rest of the take did not arrive within {C.PAUSE_STALL_S:g} s "
                                "of the stop - take cancelled")
                    return
            with self._gen_lock:
                if self._take is not tk:        # 그 사이 버리고 다른 입력으로 시작했다 — 새 입력을 닫지 않게
                    return
                self._gate_src(False)
            if not self._cut_windows(tk, tk.stop):
                return
            try:
                x = self.ring.read_at(tk.start, tk.stop - tk.start)
            except RingOverrun:                 # 구간이 이미 덮어써졌다 — 그 녹음만 버린다(fail-close)
                self._abort(tk, "overrun", "capture_audio", "take overwritten before it was read - cancelled")
                return
            if x is None:
                return
            tk.audio = x
            tk.submitted = True
            self._submit("take_done", tk, self._run_finish, tk)

    def _cut_windows(self, tk, upto) -> bool:
        """완성된 10초 단위를 순서대로 엔진 줄에 넣는다(단위 k = 녹음의 [k·2.5초, k·2.5초 + 10초)). 방 소음은 단위가 없다."""
        if tk.purpose == "noise":
            return True
        while tk.start + tk.n_cut * ANA_HOP_N + ANA_WIN_N <= upto:
            k = tk.n_cut
            try:
                x = self.ring.read_at(tk.start + k * ANA_HOP_N, ANA_WIN_N)
            except RingOverrun:
                self._abort(tk, "overrun", "capture_audio", "take overwritten before it was read - cancelled")
                return False
            if x is None:
                break
            tk.n_cut = k + 1
            self._submit("window_done", (tk, k), self._run_window, tk, k, x)
        return True

    def _submit(self, done, token, fn, *args):
        """엔진 스레드에 맡기고, 끝나면 (done, token, future) 를 이 스레드의 요청 줄로 돌려받는다."""
        fut = self.pool.submit(fn, *args)
        fut.add_done_callback(lambda f: self._reqs.put((done, token, f)))

    # ── 엔진 스레드에서 도는 일 ────────────────────────────────
    def _ctx(self, tk) -> dict:
        """엔진에 넘길 견줌 조건(부르는 순간의 기준으로 정한다). tk = 듣는 중인 녹음이나 장부의 녹음.
        motor 는 기준이 여러 대일 때만 넘긴다 — 자기 모터의 기준 단위를 빼고 견주게. 한 대 기준에서는 모두가 그 한 모터라
        뺄 것이 없고, 넘기면 '닮은 견본' · 짝 듣기가 통째로 비었다.
        같은 소리(기준에 넣은 파일을 다시 튼 것 · 그 조각 · 사본)는 엔진이 sample 로 알아보고 겹치는 부분만 뺀다 — 여기서 따로
        알려 줄 것이 없다."""
        multi = self._eng_n_motor >= 2
        return {"role": tk.role, "meta": {"motor": tk.motor if multi else None, "role": tk.role, "sr_orig": tk.sr_orig}}

    def _run_window(self, tk, k, x):
        if tk.state == DEAD:
            return None
        try:
            info = self.eng.window(tk.id, x, k, k * float(C.ANA_HOP_S), **self._ctx(tk))
            if isinstance(info, dict) and isinstance(info.get("take"), dict):
                # 안 · 밖 개수는 이 자리로 센 것이다 — 그 사이 dial 이 움직였으면 at_dial 이 다시 센다
                info["take"]["margin"] = C.RANK_MARGIN.get(getattr(self.eng, "dial_pos", None))
            return info
        finally:
            tk.n_scored = max(tk.n_scored, k + 1)

    def _rescore(self):
        """적용 바로 뒤, 같은 엔진 작업 안에서: 듣던 녹음의 이미 낸 단위들을 새 기준으로 다시 잰다 → (녹음, [단위 값 | None]) 또는 None.
        다음 단위보다 먼저, 0 번부터 순서대로 — 엔진의 '지금까지' 요약이 그 순서로 쌓인다. 특징은 cache 에 있어 채점만 다시 한다.
        못 잰 단위는 None 이다(예외로 올리지 않는다): 엔진의 기준은 이미 새것이라 여기서의 실패는 적용의 실패가 아니다."""
        tk = self._take
        if tk is None or tk.state == DEAD or tk.purpose == "noise" or not tk.n_scored:
            return None
        out = []
        for k in range(tk.n_scored):
            a, x = k * ANA_HOP_N, tk.audio
            try:
                x = x[a:a + ANA_WIN_N] if x is not None else self.ring.read_at(tk.start + a, ANA_WIN_N)
                out.append(self._run_window(tk, k, x))
            except RingOverrun:                 # 이미 덮어써진 녹음은 _advance 가 버린다
                return None
            except Exception as e:
                if None not in out:             # 한 번만 적는다
                    print(f"[pipeline] WARN a 10 s window could not be scored again: {type(e).__name__}: {e}")
                out.append(None)
        return tk, out

    def _run_finish(self, tk):
        if tk.state == DEAD:
            return None
        if tk.purpose == "noise":
            return self.eng.noise_info(tk.audio)
        if tk.purpose in SETUP_PURPOSES:
            tk.digest = audio_digest(tk.audio)
        return self.eng.finish(tk.id, tk.label, tk.audio, **self._ctx(tk))

    def _run_analyse(self, rec):
        return self.eng.analyse(rec.id, rec.label, rec.audio, **self._ctx(rec)), self._eng_rev

    def _run_variants(self, rec, seq):
        if seq != self._result_seq:
            return None                         # 그 결과는 이미 내려갔다(다른 결과 · 비우기) — 알릴 것도 없다
        if self._take is not None:              # 새 녹음이 시작됐다 — 몇 초짜리 계산을 시작하지 않고 '건너뜀'을 알린다(_ladder_again)
            return self._no_ladder("skipped")
        return self.eng.variants(rec.id, rec.audio)

    def _run_apply(self, inp):
        """→ (AppliedInfo, 듣던 녹음을 다시 잰 것) 또는 None(실패). 엔진의 apply 는 전부 아니면 전무다 — 실패하면 옛 기준이 그대로 남고
        돌려준 info 는 그 옛 기준의 것이며 error 가 있다."""
        info = self.eng.apply(inp["noise"], inp["normals"], inp["faults"])
        if not isinstance(info, dict) or info.get("error"):
            return None
        self._eng_n_motor = int(info.get("n_motor") or 0)
        self._eng_rev += 1
        return dict(info), self._rescore()

    # ── 끝난 일 · 요청 처리 (파이프라인 스레드) ────────────────
    def _handle_reqs(self):
        table = {"window_done": self._on_window_done, "take_done": self._on_take_done,
                 "source_switch": self._drain, "setup": self._on_setup, "preset": self._on_preset,
                 "session": self._on_session, "setup_done": self._on_setup_done,
                 "rejudge_done": self._on_rejudge_done, "variants_done": self._on_variants_done}
        while True:
            try:
                item = self._reqs.get_nowait()
            except queue.Empty:
                return
            fn = table.get(item[0])
            if fn is None:
                continue
            try:
                fn(*item[1:])
            except Exception as e:              # 요청 하나가 실패해도 스레드는 산다
                if self.stop_flag.is_set():
                    return
                self._error("request_failed", f"request {item[0]} failed: {type(e).__name__}: {e}")

    @staticmethod
    def _result_of(fut):
        """(값, 오류 문장). 취소된 future 도 오류로."""
        try:
            return fut.result(), None
        except CancelledError:
            return None, "cancelled"
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    def _on_window_done(self, token, fut):
        tk, k = token
        info, err = self._result_of(fut)
        if err and "window" not in self._warned:
            self._warned.add("window")
            print(f"[pipeline] WARN a 10 s window could not be scored: {err}")
        # 알려진 끊김을 먼저 본다(결과와 같은 규칙, _on_take_done): 녹음 안에서 소리를 잃었으면 그 녹음은 여기서 버려지고 이 단위도 나가지
        # 않는다. 단위 끝까지의 끊김은 그 단위를 자르기 전에 이미 알려져 있다 — callback 은 블록을 쓰기 전에 끊김을 알린다.
        self._check_audio()
        with self._gen_lock:
            if self._take is not tk or not isinstance(info, dict):
                return
            tk.n_win = k + 1
            tk.windows = self._redial_windows(tk.windows + [self._window_msg(tk, k, info)])
            self.emit(tk.windows[-1])

    def _window_msg(self, tk, k, info) -> dict:
        """단위 하나의 메시지. applied_rev: 엔진 줄과 이 요청 줄의 순서가 같으므로, 지금의 적용본 = 이 단위를 잴 때의 기준이다."""
        msg = {"type": "window"}
        msg.update(info)
        msg.update({"take_id": tk.id, "label": tk.label, "purpose": tk.purpose, "n_win": k + 1, "rev": self.rev,
                    "applied_rev": self.session.applied_rev})
        return msg

    def _on_take_done(self, tk, fut):
        out, err = self._result_of(fut)
        # 등록 직전에 이 녹음 구간의 끊김 기록을 본다 — 마지막 callback 의 overflow 보다 마무리가 먼저 도착하면 구멍 난 녹음에 판정이
        # 나온다. 끊김은 그 뒤의 소리를 쓰기 전에 남으므로, 구간을 다 받은 지금은 빠짐없이 와 있다.
        self._check_audio()
        if self._take is not tk:                # 취소 · 교체된 녹음 — 결과를 버린다
            return
        if err or not isinstance(out, dict):
            self._abort(tk, "failed", "analysis_failed", f"analysis failed: {err or 'no result'}")
            return
        if tk.purpose == "noise":
            self._commit_noise(tk, out)
        else:
            self._commit_result(tk, out)

    def _register(self, tk):
        """녹음을 장부에 넣고 저장을 맡긴다(_gen_lock 안에서, **알리기 전에**: 결과가 나간 뒤에 저장을 맡기면 그 사이에 데모를 껐을 때 그 WAV 가
        없다). 셋업의 길이 상한을 넘기면 넣지 않고 그 녹음을 버린다 → None."""
        if tk.purpose in SETUP_PURPOSES and not self._fits(len(tk.audio) / C.SR, tk.purpose == "noise"):
            self._abort(tk, "full", *self._setup_full())
            return None
        rec = self.session.add_take(tk.id, tk.purpose, tk.audio, tk.trigger, t0_abs=tk.start, motor=tk.motor,
                                    source=tk.source, sr_orig=tk.sr_orig, digest=tk.digest)
        self._save(rec)
        return rec

    def _commit_noise(self, tk, info):
        with self._gen_lock:                    # 확인 → 등록 → 정지 → 알림을 WS 의 정지 · 취소와 원자적으로
            rec = self._register(tk) if self._take is tk else None
            if rec is None:
                return
            self.session.set_noise_info(rec.id, info)
            self._take = None
            self.phase, self.purpose = "standby", "inspect"      # 방 소음은 결과 화면이 없다 — 다음 셋업을 기다린다
            self._auto_pause()
            self._check_shown()
            self.emit(self.setup_msg())
            self.emit({"type": "paused", "rev": self.rev})

    def _commit_result(self, tk, res):
        with self._gen_lock:
            rec = self._register(tk) if self._take is tk else None
            if rec is None:
                return
            rec.set_check(res.get("rec"))
            self._take = None
            self._auto_pause()
            self.phase, self.purpose = "result", "inspect"
            msg = self._result_msg(rec, res, tk.purpose)
            self._result_seq += 1
            seq = self._result_seq
            self.last_result, self.last_variants = msg, None
            if tk.purpose in SETUP_PURPOSES:
                self.emit(self.setup_msg())
            self.emit(msg)
        self._maybe_variants(msg, rec, seq)

    # ── 결과 메시지 ─────────────────────────────────────────────
    def _result_msg(self, rec, res, purpose):
        s = self.session
        near = res.get("nearest") or {}
        ref = near.get("normal") or near.get("sample")
        box = res.get("box") or None
        ab = ab_band = None
        if ref and ref != rec.id:
            # 들려줄 자리: 이 녹음은 '가장 다른 부분'의 가운데, 상대는 가장 닮은 10초의 가운데(모르면 각 녹음의 가운데)
            ab = f"/rec/{rec.id}/ab.wav?ref={ref}"
            half = float(C.AB_PART_S) / 2
            if box and box.get("t_lo_s") is not None and box.get("t_hi_s") is not None:
                ab += f"&ta={max(0.0, (box['t_lo_s'] + box['t_hi_s']) / 2 - half):.2f}"
            if near.get("normal") and near.get("t_s") is not None:
                ab += f"&tb={max(0.0, near['t_s'] + C.ANA_WIN_S / 2 - half):.2f}"
            if box and box.get("f_lo") is not None and box.get("f_hi") is not None:
                ab_band = f"{ab}&lo={box['f_lo']}&hi={box['f_hi']}"
        msg = {"type": "result", "rev": self.rev, "setup_rev": s.setup_rev,
               "applied_rev": s.applied_rev, "session_rev": s.session_rev, "purpose": purpose,
               "audio": f"/rec/{rec.id}.wav", "ab": ab, "ab_band": ab_band}
        msg.update(res)
        r = dict(res.get("rec") or {})
        r.update({"id": rec.id, "label": rec.label, "role": rec.role, "purpose": purpose, "motor": rec.motor,
                  "trigger": rec.trigger, "t0_abs": rec.t0_abs, "source": rec.source})
        msg["rec"] = r
        # 이 분석이 쓴 방 소음 녹음 id(없거나 측정 실패면 null). 화면의 방 소음 카드는 이 id 가 카드의 소음과 같을 때만
        # '모터 소리는 이 소음보다 N dB 크다'를 쓴다(새로 녹음한 소음엔 옛 값 금지).
        msg["level"] = dict(res.get("level") or {}, noise_id=s.applied_noise_id())
        msg["has_samples"] = s.applied_has_samples()
        msg["counts"] = s.counts()
        rec.set_analysis(res, s.applied_rev)
        return self._redial(msg)

    # 안/밖은 전부 session.at_dial 한 곳에서 읽는다(점수 r 은 자리와 무관하다). 다른 스레드가 읽고 있을 수 있어 새 dict 를 만든다.
    def _redial(self, msg):
        """결과의 안/밖 · 개수와, 단위마다의 '거기까지'(windows[].take, 엔진 v2.4 부터)를 지금 dial 자리로."""
        rows = msg.get("windows") or []
        return dict(msg, dial=self.dial, verdict=at_dial(msg.get("verdict"), self.dial, votes(rows)),
                    windows=[dict(w, take=at_dial(w["take"], self.dial)) if w.get("take") else w for w in rows])

    def _redial_ladder(self, msg):
        """감도 시연의 단마다."""
        return dict(msg, ladder=[at_dial(d, self.dial) for d in msg.get("ladder") or []])

    def _redial_windows(self, wins) -> list:
        """녹음 하나의 window 메시지들: 단위마다의 안/밖과, 그 단위까지의 요약(take)의 안/밖 · 개수."""
        return [dict(at_dial(w, self.dial), take=at_dial(w.get("take"), self.dial, votes(wins[:k + 1])))
                for k, w in enumerate(wins)]

    # ── 실시간 5축 ─────────────────────────────────────────────
    def _maybe_live(self, start, w, gen):
        """듣는 중 1초 창의 5축 값을 LIVE_AXES_PERIOD_S 마다. 엔진 스레드에서 돌고 한 번에 하나만 — 밀리면 건너뛴다."""
        t_abs = start + C.WIN_N
        if self._live_busy or t_abs < self._live_next:
            return
        self._live_next = t_abs + int(round(C.LIVE_AXES_PERIOD_S * C.SR))
        self._live_busy = True
        try:
            fut = self.pool.submit(self._run_live, w, gen)
        except RuntimeError:
            self._live_busy = False
            return
        fut.add_done_callback(lambda f, t=t_abs, g=gen: self._live_done(f, t, g))

    def _run_live(self, w, gen):
        return self.eng.live(w) if gen == self.listen_gen else None

    def _live_done(self, fut, t_abs, gen):     # 엔진 스레드에서 돈다 — emit 만 한다
        self._live_busy = False
        out, err = self._result_of(fut)
        if err and err != "cancelled" and "live" not in self._warned:
            self._warned.add("live")
            print(f"[pipeline] WARN live axes failed: {err}")
        with self._gen_lock:
            if gen != self.listen_gen or self.paused or not isinstance(out, dict):
                return
            self.emit({"type": "axes", "t_abs": int(t_abs), "values": out.get("values"),
                       "valid": out.get("valid"), "z": out.get("z")})

    # ── 셋업 (파이프라인 스레드가 세션을 소유한다) ─────────────
    def setup_msg(self):
        m = self.session.setup_snapshot(busy=self._busy)
        m["type"] = "setup"
        return m

    def _setup_busy(self):
        """셋업을 비우거나 적용하면 안 되는 이유(짧은 영어) 또는 None: 셋업 작업(apply · import · preset)이 돌고 있거나
        셋업 녹음(방 소음 · 정상 · 불량)이 진행 중이다. 그 사이 셋업을 비우면 녹음이 끝난 뒤 빈 목록에 N1 이 다시
        생기고, 적용 중에 끝난 방 소음 녹음이 적용본의 id 를 가로챈다."""
        if self._busy:
            return self._busy
        tk = self._take
        return "recording" if tk is not None and tk.purpose in SETUP_PURPOSES else None

    def _on_setup(self, m):
        a = m.get("action")
        if a == "delete":
            # 적용 · 예시 묶음이 도는 중에 지우면 엔진이 쓰는 녹음이 장부에서 빠진다
            if self._busy:
                self._error("busy", f"setup is busy ({self._busy})")
            elif not self.session.delete(m.get("id")):
                self._error("not_found", "no such setup recording")
            else:
                self._check_shown()
        elif a == "meta":
            memo = m.get("memo")
            if not self.session.meta(m.get("id"), None if memo is None else str(memo)):
                self._error("not_found", "no such setup recording")
        elif a in ("apply", "reset"):
            # 확인부터 비우기(적용이면 시작)까지 한 lock 안에서 — 녹음 시작(start_take)도 이 lock 안에서 이름을 잡는다. 그러지 않으면 확인 직후
            # 다른 탭이 시작한 정상 녹음이 N1 을 받고, 비운 뒤의 다음 녹음이 또 N1 을 받는다
            with self._gen_lock:
                busy = self._setup_busy()
                if busy:
                    self._error("busy", f"setup is busy ({busy})")
                elif a == "apply":
                    self._start_apply("apply")
                    return
                else:
                    self._setup_epoch += 1
                    self.session.reset_setup()
                    self._check_shown()
                    self.emit(self.setup_msg())
                    return
        elif a == "import":
            if self._busy:
                self._error("busy", f"setup is busy ({self._busy})")
            elif self._setup_import(m.get("role"), m.get("kind"), m.get("id")):
                return
        elif a != "state":
            self._error("bad_action", f"unknown setup action {a!r}")
        self.emit(self.setup_msg())

    def _setup_import(self, role, kind, sid) -> bool:
        if role not in SETUP_PURPOSES or kind not in ("example", "library", "file"):
            self._error("bad_import", "import needs role noise|normal|fault and kind example|library|file")
            return False
        if self.session.find_source(kind, str(sid)) is None:
            self._error("not_found", f"unknown {kind} source")
            return False
        token = {"kind": "import", "setup_epoch": self._setup_epoch}
        self._busy = "import"
        self.emit(self.setup_msg())
        self._submit("setup_done", token, self._run_import, [(role, kind, str(sid))], True)
        return True

    def _run_import(self, wanted, check):
        """[엔진 스레드] 파일들을 읽고(방 소음은 측정, 나머지는 check 면 체크까지) → 넣을 것 목록. 하나라도 못 읽으면 None(전부 아니면
        전무 — 예시 묶음의 일부만 담은 셋업은 그 묶음이 아니다)."""
        out = []
        for role, kind, sid in wanted:
            audio, info = self.session.load_source(kind, sid)      # 앞에서부터 TAKE_MAX_S(120초)까지 — 방 소음도 그만큼 다 쓴다
            if audio is None:
                return None                     # 까닭은 load_source 가 한 줄로 적었다
            d = {"role": role, "audio": audio, "info": info, "source": {"kind": kind, "id": sid, "label": info["label"]},
                 "digest": None if role == "noise" else audio_digest(audio)}
            if role == "noise":
                d["noise_info"] = self.eng.noise_info(audio)
            elif check:
                d["check"] = self.eng.check(audio)
            out.append(d)
        return out

    def _tell_import(self, rec):
        self.emit({"type": "take", "event": "done", "take_id": rec.id, "label": rec.label, "purpose": PURPOSE_OF_ROLE[rec.role],
                   "target_s": rec.dur_s, "dur_s": rec.dur_s, "trigger": "import", "t0_abs": None, "motor": rec.motor,
                   "rev": self.rev})

    def _start_apply(self, busy, aside=None, **token):
        """적용을 엔진에 맡긴다. aside = 옆에 만들어 둔 새 셋업(예시 묶음, Session.prepare) — 없으면 시작하는 순간의 초안(끝날 때 다시 읽지
        않는다)."""
        inp = aside["inp"] if aside is not None else self.session.apply_inputs()
        self._busy = busy
        self.emit(self.setup_msg())
        self._submit("setup_done", dict(token, kind="apply", inp=inp, aside=aside), self._run_apply, inp)

    def _on_setup_done(self, token, fut):
        """엔진 스레드가 끝낸 셋업 일: 가져오기 · 예시 묶음 읽기 · 적용. 실패하면 초안도 적용본도 듣던 녹음도 그대로다(알리기만 한다)."""
        kind = token["kind"]
        out, err = self._result_of(fut)
        self._busy = None
        if out is None:
            what = {"import": "import failed: the source file could not be read",
                    "preset": "a recording of this preset could not be read - the setup was not changed",
                    "apply": "apply failed - the previous reference stays in force"}[kind]
            self._error(f"{kind}_failed", what + (f" ({err})" if err else ""))
        elif kind == "apply":
            self._commit_apply(token, *out)
            return
        elif kind == "import" and token["setup_epoch"] != self._setup_epoch:
            pass                                # 그 사이 셋업을 비웠다 — 버린다
        elif kind == "import":
            dur_s, noise = sum(len(d["audio"]) for d in out) / C.SR, any(d["role"] == "noise" for d in out)
            with self._gen_lock:                # 길이를 보고 넣는 사이에 셋업 녹음이 시작되지 않게
                fits = self._fits(dur_s, noise, self._take)
                for d in out if fits else ():
                    self._tell_import(self.session.add_import(d))
                self._check_shown()             # 메모리 상한이 오래된 검사 녹음을 비웠을 수 있다
            if not fits:
                self._error(*self._setup_full())
        elif sum(len(d["audio"]) for d in out) / C.SR > C.SETUP_MAX_TOTAL_S:      # 셋업을 통째로 바꾸므로 묶음의 길이만 본다
            self._error(*self._setup_full())
        else:
            self._start_apply("preset", self.session.prepare(out), epoch=token["epoch"])
            return
        self.emit(self.setup_msg())

    def _fits(self, dur_s, noise=False, other=None) -> bool:
        """셋업 녹음 dur_s 초를 더 담아도 길이의 합이 상한 안인가(noise = 방 소음: 지금 것을 대신한다). other = 지금 듣는 중인 녹음 — 셋업
        녹음이면 그 자리(목표 길이)도 남겨 둔다(끝난 녹음을 버리는 일이 없게). 등록 · 시작과 같은 _gen_lock 안에서 묻는다."""
        total = dur_s + self.session.setup_total_s(noise)
        if other is not None and other.purpose in SETUP_PURPOSES:
            total += other.target_n / C.SR
        return total <= C.SETUP_MAX_TOTAL_S

    def _commit_apply(self, token, info, again):
        """새 적용본을 확정하고 알린다: (예시 묶음이면 옛 셋업의 녹음을 버리고 초안을 바꾸고) → 옛 기준의 결과 내리기 → 셋업 → 듣던 녹음의
        단위들(다시 잰 것) → 보던 녹음을 다시 잰다. 전부 한 lock 안에서 — 그 사이에 붙는 탭의 hello 에도 새 기준과 옛 판정이 같이 실리지
        않는다."""
        rec, aside = None, token["aside"]
        with self._gen_lock:
            if aside is not None:               # 엔진이 받아들였다 — 이제야 바꾼다. 실패한 묶음은 초안 · 검사를 건드리지 않는다
                tk = self._take                 # 진행 중이던 녹음은 옛 셋업의 것 — 버린다(묶음을 부른 뒤에 시작한 검사는 남긴다)
                if tk is not None and (tk.epoch <= token["epoch"] or tk.purpose in SETUP_PURPOSES):
                    self.cancel_now("preset")
                self._setup_epoch += 1
            self.session.commit_applied(info, token["inp"], aside)
            for r in aside["takes"] if aside is not None else ():
                self._tell_import(r)
            if self.last_result is not None:
                rec = self._listed(self.last_result["rec"]["id"])
                show = self._take is None and self.paused and self.phase == "result"
                self.clear_result("removed" if rec is None else ("reference" if show else "stale"))
                rec = rec if show else None     # 듣는 중 · 대기 화면에 남아 있던 이전 결과는 다시 재지 않는다
            tk = self._take
            if tk is not None:                  # 듣는 중: 옛 기준으로 낸 단위 · '지금까지' 를 내린다 — 결과가 없어도
                self.emit({"type": "result_clear", "reason": "reference"})
            self.emit(self.setup_msg())
            if tk is not None:                  # 다시 잰 단위들. 못 잰 단위는 빠진다 — 실시간에서 못 잰 것과 같다(그 10초는 세지 않는다)
                infos = again[1] if again is not None and again[0] is tk else []
                tk.windows = self._redial_windows([self._window_msg(tk, k, w) for k, w in enumerate(infos) if isinstance(w, dict)])
                for msg in tk.windows:
                    self.emit(msg)
            if rec is not None:
                token = {"rec": rec, "epoch": self.epoch, "purpose": PURPOSE_OF_ROLE.get(rec.role, "inspect")}
                self._rejudge = token
        if rec is not None:
            self._submit("rejudge_done", token, self._run_analyse, rec)

    # ── 예시 시나리오 (리허설) ─────────────────────────────────
    def _on_preset(self, name, epoch):
        """묶음의 파일을 먼저 **전부** 읽어 옆에 새 셋업을 만들고 엔진에 적용해 본다. 초안을 바꾸고 듣던 녹음을 버리는 것은 엔진이 받아들인
        뒤다(_commit_apply) — 하나를 못 읽었으면 나머지로 기준을 만들지 않고, 적용에 실패하면 초안을 그대로 둔다."""
        p = self.session.presets.get(str(name))
        if p is None or self._busy:
            if p is None:
                self._error("unknown_preset", f"unknown preset {name!r}")
            else:
                self._error("busy", f"setup is busy ({self._busy})")
            self.emit(self.setup_msg())
            return
        wanted = ([("noise", "example", p["noise"])] if p.get("noise") else []) \
            + [("normal", "example", i) for i in p.get("normals") or []] \
            + [("fault", "example", i) for i in p.get("faults") or []]
        self._busy = "preset"
        self.emit(self.setup_msg())
        # 체크는 따로 하지 않는다 — 바로 이어지는 적용이 이 묶음의 방 소음으로 다시 낸다
        self._submit("setup_done", {"kind": "preset", "epoch": epoch}, self._run_import, wanted, False)

    def _on_session(self, m, epoch):
        if (m or {}).get("action") != "reset":
            self._error("bad_action", "session action must be reset")
            return
        with self._gen_lock:                    # 확인부터 비우기까지 한 번에 — 셋업 초기화와 같은 까닭
            busy = self._setup_busy()
            if busy:
                self._error("busy", f"setup is busy ({busy})")
                self.emit(self.setup_msg())
                return
            self._cancel_upto(epoch, "reset")
            self._setup_epoch += 1
            self.session.reset_session()
            self.clear_result("session")        # 보이던 녹음도 사라졌다 — 화면에서도 내린다
            self._start_apply("apply")          # 엔진의 적용본도 비운다(초안이 비었다 = 셋업 전)

    # ── 적용 뒤: 보고 있던 녹음을 새 기준으로 다시 잰 것 ────────
    def _on_rejudge_done(self, token, fut):
        out, err = self._result_of(fut)
        rec, msg = token["rec"], None
        # 마지막 확인 · 발행할 rev · last_result 갱신 · 방송을 WS 의 시작 · 정지와 같은 lock 안에서
        with self._gen_lock:
            if self._rejudge is not token:      # 그 사이 내렸다(다른 입력 · 삭제 · 세션) — 알림도 이미 나갔다
                return
            self._rejudge = None
            if (not err and token["epoch"] == self.epoch and self._take is None and self.paused
                    and self.session.get(rec.id) is rec):
                rec.set_check(out[0].get("rec"))
                self.phase = "result"
                msg = self._result_msg(rec, out[0], token["purpose"])
                msg["rejudged"] = True
                self._result_seq += 1
                seq = self._result_seq
                self.last_result, self.last_variants = msg, None
                self.emit(msg)
            else:                               # 새 녹음이 시작됐거나 재지 못했다 — '다시 재는 중'을 내린다
                self.clear_result("failed" if err else "stale")
        if err:
            self._error("analysis_failed", f"re-analysis failed: {err}")
        if msg is not None:
            self._maybe_variants(msg, rec, seq)

    # ── 감도 시연 (판정 기준이 있고 견본이 없을 때, 결과 뒤에 따로) ─
    def _maybe_variants(self, msg, rec, seq):
        """검사 녹음의 안/밖 판정에만 — 보류된 녹음은 섞어도 전부 보류라 계산하지 않는다.
        seq = 이 감도 시연이 딸린 결과의 _result_seq(그 결과를 확정한 lock 안에서 읽은 값)."""
        if (msg.get("state") not in ("base", "range") or msg.get("has_samples") or rec.role != "test"
                or (msg.get("verdict") or {}).get("kind") not in ("in", "out")):
            return
        token = {"rec_id": rec.id, "applied_rev": self.session.applied_rev, "result_seq": seq}
        self._submit("variants_done", token, self._run_variants, rec, seq)

    @staticmethod
    def _no_ladder(reason):
        """감도 시연 없이 끝났다는 알림의 몸 — 엔진이 스스로 못 낼 때와 같은 모양이라 화면이 기다리기를 그친다(나중에 붙은 탭도)."""
        return {"band": [float(f) for f in C.INJECT_BAND], "windows": None, "r0": None, "r0_ring_in": None, "ladder": [], "reason": reason}

    def _back_to_result(self):
        """녹음이 결과 없이 끝났다(취소 · 짧음 · 실패한 전환): 그 녹음 전에 떠 있던 결과가 남아 있으면 다시 결과 화면이다 — 페이지가 그렇게
        보이므로 서버도 그렇다(hello 의 phase, 거절된 탭에 보내는 상태, 다음 적용이 그 결과를 다시 재는 것). 그 결과의 감도 시연이
        건너뛰어졌으면 이제 잰다. 입력을 바꿔 버린 녹음(source)은 여기 오지 않는다 — 결과는 내려가거나(다른 입력) 새 녹음 뒤에 남는다.
        _gen_lock 안에서."""
        if self._take is None and self.last_result is not None and self.phase == "standby":
            self.phase = "result"
            self._ladder_again()

    def _ladder_again(self):
        """결과 화면(phase result)의 결과가 감도 시연을 '건너뜀'으로 받았으면 다시 잰다 — 결과 없이 끝난 녹음 뒤에 그 결과가 다시 화면에 뜰 때다.
        그래서 화면의 결과는 늘 감도 시연의 마지막 알림(시연 · 없음 · 오류 · 건너뜀)을 받고, 건너뛴 것은 다시 보일 때 잰다. 대기 화면 · 듣는
        중에는 재지 않는다. _gen_lock 안에서."""
        lr, lv = self.last_result, self.last_variants
        if (self._take is not None or self.phase != "result" or lr is None or not lv or lv.get("reason") != "skipped"
                or lv.get("take_id") != lr["rec"]["id"] or lr.get("applied_rev") != self.session.applied_rev):
            return
        rec = self.session.get(lr["rec"]["id"])
        if rec is None:
            return
        self.last_variants = None               # 다시 재는 중 — 한 번만 맡긴다
        try:
            self._maybe_variants(lr, rec, self._result_seq)
        except RuntimeError:                    # 내려가는 중(엔진 줄이 닫혔다)
            pass

    def _on_variants_done(self, token, fut):
        out, err = self._result_of(fut)
        if err:
            out = self._no_ladder("error")
        if out is None:
            return
        with self._gen_lock:                    # 결과 비우기(다른 스레드에서도)와 섞이지 않게
            if token["result_seq"] != self._result_seq or token["applied_rev"] != self.session.applied_rev:
                return                          # 다른 결과가 떴거나 · 결과를 내렸거나 · 기준이 바뀌었다
            msg = {"type": "variants", "setup_rev": self.session.setup_rev, "applied_rev": self.session.applied_rev}
            msg.update(out)
            msg["take_id"] = token["rec_id"]
            msg = self._redial_ladder(msg)
            self.last_variants = msg
            self.emit(msg)
            if err:
                self._error("variants_failed", f"sensitivity variants failed: {err}", take_id=token["rec_id"],
                            applied_rev=token["applied_rev"])
            self._ladder_again()                # 건너뛰게 한 녹음이 그새 결과 없이 끝났으면 지금 잰다

    # ── 기타 ───────────────────────────────────────────────────
    def _error(self, code, msg, **more):
        print(f"[pipeline] {code}: {msg}")
        self.emit(dict(more, type="error", code=code, msg=msg))

    def _save(self, rec):
        """--save-dir 이 있을 때만 WAV 로 남긴다(기본 꺼짐, repo 밖). 실패는 한 줄 경고. 다 쓴 뒤에야 제 이름을 얻는다 — 도중에 꺼져도
        반쪽짜리 WAV 가 녹음으로 남지 않는다. 쓰는 일은 따로 한 스레드가 하고, 그 일은 스레드를 띄우기 **전에** 기다릴 목록에 오른다 —
        스레드가 늦게 떠도 끝낼 때 wait_saves 가 놓치지 않는다. 띄우지 못하면(자원 바닥) 경고만 남기고 끝난 일로 친다: 저장은 덤이라
        결과 · 상태 전이는 그대로 간다."""
        if not self.save_dir:
            return
        done = threading.Event()                # 다 썼거나 · 쓰지 못하게 됐다
        self._saves = [d for d in self._saves if not d.is_set()] + [done]
        try:
            self._save_thread(rec, done).start()
        except Exception as e:
            print(f"[save] WARN cannot save {rec.id}: the save thread did not start ({type(e).__name__})")
            done.set()

    def _save_thread(self, rec, done):
        """그 녹음을 쓰는 스레드(아직 띄우지 않은 것). 끝나면(실패해도) done 을 올린다."""
        name = "room" if rec.role == "noise" else rec.label
        path = self.save_dir / f"{time.strftime('%Y%m%d_%H%M%S')}_{name}_{rec.id}_{rec.role}.wav"
        audio = rec.audio

        def write():
            part = path.with_name(path.name + ".part")
            try:
                import soundfile as sf
                sf.write(str(part), audio, C.SR, subtype="PCM_16", format="WAV")
                os.replace(part, path)
            except Exception as e:
                print(f"[save] WARN cannot save {rec.id}: {type(e).__name__}")
                try:
                    part.unlink()
                except OSError:
                    pass
            finally:
                done.set()
        return threading.Thread(target=write, daemon=True, name="save")

    def wait_saves(self, timeout) -> int:
        """끝내기 전에: 맡은 WAV 저장이 끝나기를(다 썼거나 · 쓰지 못했거나) 기다린다(모두 합쳐 최대 timeout 초) → 끝나지 않은 수. 저장은
        daemon 스레드라 기다리지 않으면 결과 직후에 끈 데모의 마지막 녹음이 사라진다. 파이프라인 스레드가 방금 녹음을 등록하던 중일 수 있어
        그 스레드가 끝나기를 먼저 기다린다 — 등록과 저장 맡기기는 그 스레드에서 한 번에 일어난다."""
        end = time.monotonic() + timeout
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout)
        jobs = list(self._saves)
        for d in jobs:
            d.wait(max(0.0, end - time.monotonic()))
        return sum(not d.is_set() for d in jobs)

    def _take_status(self, tk):
        """status.take — 듣는 중 · 정리 중인 녹음(없으면 null). n_win = 계산이 끝난 10초 단위 수."""
        if tk is None:
            return None
        target = tk.target_n / C.SR
        return {"id": tk.id, "purpose": tk.purpose, "label": tk.label, "t_s": round(min(self._heard_s(tk), target), 2),
                "target_s": round(target, 3), "n_win": tk.n_win, "t0_abs": tk.start, "trigger": tk.trigger}

    def stream_from(self, default):
        """화면 스트림이 다시 시작할 자리 — 녹음의 첫 sample(파형이 그 자리부터 그려진다)."""
        tk = self._take
        return tk.start if tk is not None and tk.state == LISTENING else default

    def hello_state(self) -> dict:
        """새로 붙은 탭의 hello 에 들어갈 지금 상태 — 전부 한 순간의 값이고, ev = 그 순간까지 내보낸 마지막 메시지 번호다."""
        with self._gen_lock:
            lr, lv, tk = self.last_result, self.last_variants, self._take
            take = self._take_status(tk)
            if take is not None:
                take["windows"] = list(tk.windows)      # 도중에 붙은 탭도 실시간 흐름을 처음부터 그린다
            return {"ev": self.ev, **self.source_state(),
                    "paused": self.paused, "rev": self.rev, "phase": self._phase_now(lr),
                    "purpose": self.purpose, "dial": self.dial, "take": take,
                    "last_result": lr, "last_variants": lv, "setup": self.session.setup_snapshot(busy=self._busy),
                    "session": self.session.session_snapshot(self.dial)}

    def _phase_now(self, lr=_NOW):
        if lr is _NOW:
            lr = self.last_result
        return "standby" if self.phase == "result" and lr is None else self.phase

    def status(self):
        s = self.session
        with self._gen_lock:
            tk = self._take
            head = {"paused": self.paused, "rev": self.rev, "phase": self._phase_now(), "purpose": self.purpose,
                    "state": "PAUSED" if self.paused else "LIVE", "take": self._take_status(tk)}
        latest, floor = self.meter.latest(), self.meter.floor()
        noise = s.noise_level_db()
        sl, src = self.slicer, self._src
        r1 = lambda v: None if v is None else round(float(v), 1)    # noqa: E731
        head.update({
            "busy": self._busy,
            "setup_rev": s.setup_rev, "applied_rev": s.applied_rev, "session_rev": s.session_rev,
            "counts": s.counts(),
            "demo_state": s.applied_state(),
            "noise_db": r1(noise),
            "over_noise_db": r1(latest - noise) if (latest is not None and noise is not None) else None,
            "dial": self.dial,
            "session_s": int(time.time() - self.session_t0),
            # dB 는 전부 A-weighted dBFS (click 은 +100 을 더한 상대 dB 였다)
            "floor_db": r1(floor), "level_db": r1(latest),
            "snr_db": r1(max(0.0, latest - floor)) if (latest is not None and floor is not None) else None,
            "src_ended": bool(getattr(src, "finished", None) and src.finished.is_set()),
            # 파일 소스의 재생 위치 — 화면의 가청 재생이 여기에 맞춰 따라온다
            "src_pos": getattr(src, "pos_s", None),
            "src_dur": getattr(src, "dur_s", None),
            "lead_s": C.NOW_LEAD_S,
            "qdepth": self.q.qsize(),
            "starved_s": round(time.time() - self._last_win, 1),
            "src_alive": bool(src and getattr(src, "is_alive", lambda: True)()),
            "slicer_alive": bool(sl and sl.is_alive()),
            "listen_gen": self.listen_gen,
            "resyncs": getattr(sl, "resyncs", 0),
            "backpressure": getattr(sl, "backpressure", 0)})
        return head

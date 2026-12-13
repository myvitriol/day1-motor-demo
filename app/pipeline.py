"""캡처 제어 스레드 + 엔진 작업 스레드.  (click app/cycle.py 의 패턴 이식)

click 은 0.5초 window 마다 모델을 돌리고, 검출 → 정지 화면(freeze) 완성 → 자동 정지였다.
모터 데모는 같은 뼈대 위에서 한 번의 녹음이 한 번의 검출이다:

  standby ─재생─► armed ─모터 시작(자동 trigger · 버튼)─► capturing(12초) ─► analysing ─► result(자동 정지)
     ▲              ▲                                         │ 정지·취소·입력 전환·오디오 오류      │
     └ 입력 전환 · 수동 정지        └──────────── resume ◄────┴───────────────────────────────────┘

즉답성·순서 원칙 (click 그대로):
- paused 의 진실은 이 객체의 bool 하나. WS 핸들러가 pause_now()/resume_now() 로 직접 뒤집는다.
  phase(armed/capturing/analysing…)는 파이프라인 스레드가 가진 하위 상태다.
- rev   = 정지/재생 전환마다 +1. 모든 상태 메시지에 실어 보내고, 클라이언트는 낡은 rev 를 버린다.
- epoch = '녹음 세대'. 정지 · 재개 · 입력 전환 · 취소마다 +1. 녹음 · 분석은 자기를 시작한 epoch 가
  지나갔으면 결과를 내지 않는다(정지 중 끝난 분석이 재개 직후 도착해 화면을 되얼리는 레이스 차단).
- listen_gen = 실시간 값 세대. 느린 호출(엔진 live) 전에 잡고, 끝나고 비교한다.

엔진 호출은 전부 **엔진 스레드 하나**(single-thread executor)에서 한다. 파이프라인 스레드는 분석을
기다리지 않는다 — 분석하는 동안에도 window 는 계속 흐르고(trigger 해제 · status), 화면 스트림은
아예 별개다(main.streamer). 분석이 끝나면 결과가 요청 큐로 돌아와 파이프라인 스레드가 확정한다:
lock 안에서 epoch · 정지 재확인 → 장부 등록 → 자동 정지(rev) → 메시지 · last_result → lock 밖에서 저장 · 방송.
확인과 등록 사이에 WS 의 정지가 끼지 못하게 pause_now · resume_now 도 같은 lock 을 잡는다(r86 F4). 적용 뒤 다시 재기의
확정과 결과 비우기(입력 전환 · 입력 없음 · 다시 잴 수 없는 결과)도 같은 lock 안에서 한다(r86 round 2 F4 · F14 · K5).
"""
import math
import queue
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import config as C
from .audio import NoSource, RingOverrun
from .session import ROLE_OF, state_of
from .trigger import SILENT_DB, StartDetector, a_weight_sos, frame_levels

PURPOSES = ("inspect", "noise", "normal", "fault")
SETUP_PURPOSES = ("noise", "normal", "fault")      # 셋업 녹음의 용도(데모 화면 검사 = inspect)
PURPOSE_OF_ROLE = {"normal": "normal", "fault": "fault", "test": "inspect", "noise": "noise"}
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


def _trim(audio, role):
    """가져온 파일을 녹음 1건 길이로 자른다(캡처와 같은 모양: pre-roll + REC_S, 방 소음은 NOISE_S)."""
    if role == "noise":
        n = int(round(C.NOISE_S * C.SR))
    else:
        n = int(round((C.REC_PRE_S + C.REC_S) * C.SR))
    return np.ascontiguousarray(audio[:n], dtype=np.float32)


class Pipeline(threading.Thread):
    def __init__(self, ring, win_queue, engine, session, emit, realtime=True, save_dir=None):
        super().__init__(daemon=True, name="pipeline")
        self.ring, self.q, self.eng, self.session = ring, win_queue, engine, session
        self.emit = emit
        self.realtime = realtime
        self.save_dir = save_dir
        self.stop_flag = threading.Event()
        # 엔진은 이 스레드 하나에서만 돈다 — 직렬화가 곧 엔진의 스레드 안전이다.
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engine")
        # 두 스레드가 세대 번호를 올릴 때 유실 방지 + 정지 · 재개와 결과 확정(_commit_*)을 원자적으로(r86 F4).
        # RLock — 확정 중에 _auto_pause → _bump 가 같은 스레드에서 다시 잡는다.
        self._gen_lock = threading.RLock()

        self.paused = False                     # 진실. WS 핸들러가 직접 뒤집는다.
        self.rev = 0                            # 정지/재생 전환 revision
        self.listen_gen = 0                     # 실시간 값 세대 — 정지/재개/입력 전환마다 +1
        self.epoch = 0                          # 녹음 세대 — 녹음 · 분석 결과의 유효성
        self.phase = "armed"                    # standby | armed | capturing | analysing | result
        self.purpose = "inspect"                # 다음 녹음의 용도 (셋업 버튼이 한 번만 바꾼다)
        self.dial = C.DIAL_DEFAULT              # 판정 기준 세 자리(-1 느슨 · 0 보통 · 1 엄격)
        # 입력 전환 경계(절대 sample). click 은 window 하나(switch_sample)만 있었는데, 모터 시작은
        # 전환 직후 1초 안에 올 수 있어 trigger 는 겹치지 않는 hop 조각 단위로 더 일찍 본다.
        self.boundary = 0                       # 녹음 pre-roll 이 이 앞으로 넘어가지 않는다
        self.trig_from = 0                      # trigger 는 이 sample 부터 본다(경계 + 여유)
        self.switch_sample = 0                  # 이 sample 이전에 시작한 window 는 옛 입력 것(실시간 값 · 지표)
        self._reqs = queue.Queue()              # 무거운 일 · 상태 변경 요청 (파이프라인 스레드가 처리)
        self._cap = None                        # 진행 중 녹음 {rec_id, t0, start, end, epoch, …}
        self._job = None                        # 분석 중인 녹음 token
        self._rejudge = None                    # 적용 뒤 다시 재는 직전 결과 token
        self._busy = None                       # 셋업 작업 중("apply" | "import" | "preset")
        self._setup_epoch = 0                   # 셋업 초기화 세대 — 그 전에 시작한 가져오기는 버린다
        self._result_seq = 0                    # result 를 낼 때마다 +1 (늦게 온 다시 재기 · 감도 시연 폐기)
        self.last_result = None                 # 재접속 · 중복 pause 때 다시 보내는 마지막 결과
        self.last_variants = None
        self._err = None                        # (msg, at) — 다른 스레드가 올린 오디오 오류
        # 입력 overflow 가 난 자리(절대 sample) — 녹음을 확정하기 직전에 구간 안 끊김을 본다(r86 F2).
        # _err 는 한 칸이라 뒤 오류가 앞 위치를 덮고, window 가 와야 처리된다. append 는 콜백 스레드에서도 안전.
        self._gaps = deque(maxlen=256)
        self._last_win = time.time()
        self._rms_hist = []                     # (k, dBFS) — status floor_db · level_db
        # status 의 level 은 방 소음 기준(엔진 noise_info, T0_WEIGHTING 가중)과 같은 가중으로 잰다(r86 F20)
        self._metric_sos = (a_weight_sos(C.SR)
                            if str(getattr(C, "T0_WEIGHTING", "A")).upper() == "A" else None)
        self.detector = StartDetector()         # 모터 시작 latch + running 방 소음
        self.trigger = self.detector.trigger
        self._live_busy = False
        self._live_next = 0
        self._live_err = False
        self.session_t0 = time.time()
        self.n_windows = 0
        self._src = None
        self.src = None
        self.slicer = None

    # ── 입력 소스 ───────────────────────────────────────────────
    @property
    def src(self):
        return self._src

    @src.setter
    def src(self, v):
        """main 이 입력을 갈아 끼울 때 쓴다. 새 입력 시작과 이전 입력 복구가 모두 실패해 '입력 없음'(NoSource)으로
        떨어지면 보이던 결과도 내린다(clear_result 와 같게) — 'device none · 대기' 화면에 이전 모터의 판정이 남고
        result_clear 도 오지 않았다(r86 round 2 F14). hello 는 이 순간부터 결과 없이 나간다."""
        self._src = v
        if isinstance(v, NoSource) and self._drop_result():
            self._reqs.put(("clear_result",))   # phase 정리 · result_clear 방송은 파이프라인 스레드가

    # ── 세대 번호 (두 스레드가 올린다) ─────────────────────────
    def _bump(self, *names):
        with self._gen_lock:
            for n in names:
                setattr(self, n, getattr(self, n) + 1)

    def _drop_result(self) -> bool:
        """보이던 결과 · 감도 시연을 비운다(어느 스레드에서든). _result_seq 도 올려 늦게 오는 다시 재기 · 감도 시연을
        버린다. 셋을 같은 lock 안에서 — 결과를 확정 · 다시 재는 쪽(_commit_result · _on_rejudge_done)도 이 lock 안에서
        last_result 를 쓰므로, 비운 결과가 되살아나지 않는다. 비울 것이 있었으면 True."""
        with self._gen_lock:
            had = self.last_result is not None or self.last_variants is not None
            self.last_result = None
            self.last_variants = None
            self._result_seq += 1
        return had

    def _gate_src(self, run: bool):
        """파일 소스면 읽기를 함께 멈추거나 잇는다. 마이크면 아무 일도 하지 않는다."""
        g = getattr(self.src, "gate", None)
        if g:
            try:
                g(run)
            except Exception:
                pass

    def _eof(self):
        """파일 소스의 진짜 끝 = 마지막 진짜 sample 바로 뒤의 ring 절대 위치(FileSource.end_abs). 그 뒤는
        hold 무음이다. 아직 안 끝났거나 · 다시 재생 중이거나 · 마이크면 None."""
        v = getattr(self.src, "end_abs", None)
        try:
            return None if v is None else int(v)
        except (TypeError, ValueError):
            return None

    # ── WS(이벤트 루프)에서 직접 부른다 — bool/int 쓰기와 큐 넣기만 ─────
    def pause_now(self) -> bool:
        """즉시 정지. True=상태가 바뀜 / False=이미 정지(호출측이 현재 상태를 재전송).
        뒤집기와 세대 올리기는 결과 확정(_commit_*)과 같은 lock 안에서 — 확정 도중에 끼어든 정지가
        '등록은 됐는데 결과도 취소도 없는' 반쪽 상태를 만들지 않게(r86 F4)."""
        with self._gen_lock:
            if self.paused:
                return False
            self.paused = True
            self._bump("rev", "listen_gen", "epoch")   # 진행 중 녹음 · 분석 · 실시간 값 무효화
        self._gate_src(False)                  # 파일이면 읽기도 멈춘다(재개 시 건너뛰지 않게)
        self._reqs.put(("paused",))            # 녹음 취소 알림과 phase 정리는 파이프라인 스레드가
        return True

    def resume_now(self, purpose="inspect") -> bool:
        with self._gen_lock:
            if not self.paused:
                return False
            self._bump("rev", "epoch", "listen_gen")
            self._reqs.put(("resumed", purpose))   # trigger 재무장(조용함 요구) · phase=armed
            self._gate_src(True)                   # 파일 읽기 재개 — 멈춘 자리에서 그대로 이어진다
            self.paused = False                    # ← 반드시 마지막. 먼저 풀면 파이프라인 스레드가
            #   위 필드들이 갱신되기 전의 반쪽 상태로 window 를 처리한다.
        return True

    def set_dial(self, pos) -> bool:
        """판정 기준 자리. 점수는 자리와 무관하므로 녹음 · 분석을 무효로 하지 않는다(click 과 다름 —
        그쪽 dial 은 검출 자체를 바꿨다). 결과에 세 자리의 안/밖(ring_in)이 다 들어 있다."""
        if pos not in C.DIAL_POS:
            return False
        self.dial = int(pos)
        return True

    def req(self, *item):
        """파이프라인 스레드에서 처리할 요청을 넣는다(셋업 · 예시 묶음 · 세션 · 시작 · 취소).
        clear_result 는 보이던 결과를 여기서 바로 비운다 — 입력을 바꾼 직후 파이프라인 스레드가 요청을 처리하기 전에
        읽은 hello 가 '새 입력 + 이전 결과'를 함께 내보냈다(r86 round 2 F14). phase 정리와 result_clear 방송은 그 스레드가."""
        if item and item[0] == "clear_result":
            self._drop_result()
        self._reqs.put(item)

    def req_source_switch(self):
        """입력 장치 전환 후 — 옛/새 소리가 섞인 구간을 버리고 새 기준으로.

        경계를 sample 로 못 박는다(요청 시점, 호출 스레드에서): 녹음 pre-roll 은 이 앞으로 넘어가지 않고,
        trigger 는 경계 + 여유 뒤의 hop 조각부터, 실시간 값은 경계 + 1 window 뒤부터 본다.
        세대도 올려 진행 중 녹음 · 분석 · 실시간 값을 무효화한다."""
        w = self.ring.write_idx
        self.boundary = w
        self.trig_from = w + int(round(C.TRIG_SWITCH_GUARD_S * C.SR))
        self.switch_sample = w + C.WIN_N
        self._bump("listen_gen", "epoch")
        self._reqs.put(("source_switch",))

    def fail(self, msg, at=None):
        """소스 · 슬라이서 오류 훅. 다음 window 에서 _recover 가 처리한다.
        입력 overflow 는 자리도 따로 남긴다 — 녹음 확정 직전에 구간 안 끊김을 보는 데 쓴다(_check_capture)."""
        msg = str(msg)
        if at is not None and msg.startswith("input overflow"):
            try:
                self._gaps.append(int(at))
            except (TypeError, ValueError):
                pass
        self._err = (msg, at)

    def eng_call(self, fn, *args, **kw):
        """HTTP 경로(A/B · 섞기 · 표시)도 엔진은 엔진 스레드에서만 — concurrent Future 를 돌려준다."""
        return self.pool.submit(fn, *args, **kw)

    # ── 메인 루프 ───────────────────────────────────────────────
    def run(self):
        while not self.stop_flag.is_set():
            self._handle_reqs()
            try:
                k, start, w = self.q.get(timeout=0.05)
            except queue.Empty:
                self._check_capture()           # 입력이 멈춰도 녹음 시간초과는 본다
                continue
            self._last_win = time.time()
            self.n_windows += 1
            if self._err:
                (msg, at), self._err = self._err, None
                self._recover(msg, at)
                continue
            lag_s = (self.ring.write_idx - (start + C.WIN_N)) / C.SR
            if self.realtime and not self.paused and lag_s > C.MAX_LAG_S:
                self._recover(f"pipeline lag {lag_s:.1f}s", None)
                continue
            # 정지(paused)는 정지다 — trigger · 실시간 값 · 지표 전부 멈춘다(지표까지 멈춰야 방 소음
            # 기준이 정지 구간에 오염되지 않는다).
            if self.paused:
                continue
            try:
                self._process(k, start, w)
                self._check_capture()
            except Exception as e:              # 이 스레드는 죽으면 안 된다
                self._error("pipeline_error", f"pipeline step failed: {e}")

    def stop(self):
        self.stop_flag.set()
        try:
            self.pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _process(self, k, start, w):
        gen = self.listen_gen                   # 이 window 를 처리하기 시작한 세대
        silent = float(np.abs(w).max()) < C.SILENT_PEAK
        fresh = start >= self.switch_sample
        if fresh and not silent:
            # 완전 무음(파일이 끝난 뒤 hold) 은 지표에 넣지 않는다 — 넣으면 바닥이 무너진다.
            self._metrics(k, w)
        # 모터 시작: 10 ms frame 을 한 번씩 순서대로(겹친 window 를 다시 세지 않는다). 경계 뒤 첫
        # window 는 경계부터 — 파일 첫 1초 안의 시작도 잡는다(trigger.StartDetector).
        t0 = self.detector.feed(start, w, self.trig_from,
                                self._setup_noise_db if self.detector.sos is None else None)
        if (t0 is not None and self.phase == "armed" and self.purpose != "noise"
                and not self.paused and gen == self.listen_gen):
            self._begin_capture(t0, self.purpose, "auto")
        # 파일이 시작 없이 끝났다(조용한 머리가 없는 파일을 '지금 시작' 없이 틀었다 등): 뒤는 무음뿐이라 기다릴
        # 것이 없다 — 멈춰 서서 다시 재생을 기다린다. 그대로 두면 'armed · 끝남' 화면에서 '지금 시작'이 무음
        # 12초를 녹음했다(r86 F3). window 가 끝 뒤에서 시작해야 — trigger 가 진짜 sample 을 다 본 뒤다.
        eof = self._eof()
        if (eof is not None and start >= eof and self.phase == "armed" and self._cap is None
                and self._job is None and not self.paused):
            self._auto_pause()
            self.phase, self.purpose = "standby", "inspect"
            self.emit({"type": "paused", "rev": self.rev})
        if fresh and not silent:
            self._maybe_live(start, w, gen)

    # ── 요청 처리 (파이프라인 스레드) ──────────────────────────
    def _handle_reqs(self):
        while True:
            try:
                item = self._reqs.get_nowait()
            except queue.Empty:
                return
            cmd = item[0]
            try:
                if cmd == "paused":
                    self._on_paused()
                elif cmd == "resumed":
                    self._on_resumed(item[1])
                elif cmd == "start":
                    self._on_start(item[1])
                elif cmd == "cancel":
                    self._on_cancel()
                elif cmd == "source_switch":
                    self._on_source_switch()
                elif cmd == "clear_result":
                    self._on_clear_result()
                elif cmd == "setup":
                    self._on_setup(item[1])
                elif cmd == "preset":
                    self._on_preset(item[1])
                elif cmd == "session":
                    self._on_session(item[1])
                elif cmd == "job_done":
                    self._on_job_done(item[1], item[2])
                elif cmd == "setup_done":
                    self._on_setup_done(item[1], item[2])
                elif cmd == "rejudge_done":
                    self._on_rejudge_done(item[1], item[2])
                elif cmd == "variants_done":
                    self._on_variants_done(item[1], item[2])
            except Exception as e:              # 요청 하나가 실패해도 스레드는 산다
                self._error("request_failed", f"request {cmd} failed: {e}")

    def _on_paused(self):
        self._cancel_capture("pause")
        self._drop_job("pause")
        self.purpose = "inspect"
        if self.phase != "result":
            self.phase = "standby"

    def _on_resumed(self, purpose):
        self._cancel_capture("resume")
        self._drop_job("resume")
        # 재개 경계 — latch 는 보존하고(같은 구동을 두 번 잡지 않게) 다음 시작 전 조용함을 요구한다.
        self.trigger.resync()
        self.trigger.hold()
        self.purpose = purpose if purpose in ("inspect", "normal", "fault") else "inspect"
        self._live_next = 0
        self.phase = "armed"

    def _on_start(self, t0):
        if self._cap is not None or self._job is not None:
            self._error("busy", "a recording is already in progress")
            return
        if self.paused:
            self._error("paused", "press play first")
            return
        # 파일이 이미 끝났다 — 지금부터는 hold 무음뿐이다(무음 12초를 녹음해 '보류'로 세던 구멍, r86 F3)
        eof = self._eof()
        fin = getattr(self.src, "finished", None)
        if (eof is not None and int(t0) >= eof) or (eof is None and fin is not None and fin.is_set()):
            self._error("file_ended", "the file has ended - press play to replay it")
            return
        self._begin_capture(int(t0), self.purpose, "button")

    def _on_cancel(self):
        self._bump("epoch")
        self._cancel_capture("user")            # 취소할 것이 있을 때만 phase 가 바뀐다(_after_cancel)
        self._drop_job("user")
        self.purpose = "inspect"

    def _on_source_switch(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        self._cancel_capture("source")
        self._drop_job("source")
        self.detector.reset()                   # 스트림 경계 — 완전히 재무장, 방 소음도 새 입력으로
        self._rms_hist = []
        self._live_next = 0
        self.purpose = "inspect"
        self.phase = "standby" if self.paused else "armed"

    def _on_clear_result(self):
        """보이던 결과를 내린다: 다른 입력을 골랐다(같은 파일 다시 재생은 제외, r86 F14) · 입력 없음 · 새 적용본으로
        다시 잴 수 없다(r86 round 2 K5). 늦게 오는 다시 재기 · 감도 시연도 버린다(_result_seq). hello 도 이제 결과 없이 나간다."""
        self._drop_result()
        self._rejudge = None
        if self.phase == "result":
            self.phase = "standby"
        self.emit({"type": "result_clear"})

    def _recover(self, msg, at):
        """fail-close: 그 듣기를 버리고 즉시 복구. 녹음 구간 안의 끊김이면 그 녹음만 버린다.
        (구간 밖 overflow 는 아무것도 무효로 하지 않는다 — port note P3)"""
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        self.trigger.resync()
        cap = self._cap
        # 끊김이 녹음 구간 **안**(start < at < end)일 때만 그 녹음을 버린다. at == start 는 끊김 뒤에서 시작한
        # 녹음, at >= end 는 이미 다 받은 녹음이다(확정 대기 50 ms 사이에 온 overflow 가 멀쩡한 녹음을 버렸다, r86 F2).
        hit = cap is not None and (
            msg.startswith("file source failed")
            or (msg.startswith("input overflow") and (at is None or cap["start"] < at < cap["end"])))
        if hit:
            self._bump("epoch")
            self._cancel_capture("audio")
        print(f"[pipeline] audio warning - {msg}")
        self.emit({"type": "error", "code": "capture_audio" if hit else "audio_warn", "msg": msg})

    # ── 녹음 (capture) ─────────────────────────────────────────
    def _begin_capture(self, t0, purpose, trigger) -> bool:
        """녹음 1건 시작. 실제 읽기는 끝 sample 이 ring 에 다 써진 뒤 한 번에(소급 읽기) —
        그래서 trigger 가 늦어도 pre-roll 을 잃지 않는다."""
        if self._cap is not None or self._job is not None:
            return False
        dur_s = C.NOISE_S if purpose == "noise" else C.REC_S
        pre_n = 0 if purpose == "noise" else int(round(C.REC_PRE_S * C.SR))
        w = self.ring.write_idx
        oldest = w - self.ring.cap + C.SR // 2  # ring 끝자락은 덮어쓰기 직전이라 반 초 여유
        start = min(int(t0), max(int(t0) - pre_n, self.boundary, 0, oldest))
        end = int(t0) + int(round(dur_s * C.SR))
        rid = self.session.new_id()
        label = self.session.preview_label(purpose)
        self._cap = {"rec_id": rid, "label": label, "purpose": purpose, "trigger": trigger,
                     "t0": int(t0), "start": int(start), "end": end, "dur_s": dur_s,
                     "epoch": self.epoch, "last_idx": w, "last_adv": time.time(),
                     # 출처는 녹음을 **시작할 때** 고정한다 — 확정 때 ctrl.src 를 읽으면 그 사이 바뀐 입력이 붙는다
                     "src": self._src_meta()}
        self.phase = "capturing"
        self.emit({"type": "capture", "event": "start", "rec_id": rid, "label": label,
                   "purpose": purpose, "t0_abs": int(t0), "trigger": trigger, "dur_s": dur_s,
                   "pre_s": round((int(t0) - start) / C.SR, 3)})
        return True

    def _check_capture(self):
        cap = self._cap                         # 한 번만 읽는다 — 다른 경로가 취소할 수 있다
        if cap is None:
            return
        w = self.ring.write_idx
        now = time.time()
        if w != cap["last_idx"]:
            cap["last_idx"], cap["last_adv"] = w, now
        elif now - cap["last_adv"] > C.CAPTURE_TIMEOUT_S:   # 입력이 끊겼다(마이크 뽑힘 등)
            self._cancel_capture("timeout")
            self._error("capture_timeout", f"no audio for {C.CAPTURE_TIMEOUT_S:.0f} s - recording cancelled")
            return
        # 파일이 녹음 도중에 끝났으면 진짜 sample 까지만 — 뒤의 hold 무음을 모터 소리로 재면 짧은 파일의 'in' 이
        # 'out' · 보류로 뒤집혔다(r86 F3). 모터 시작 전에(또는 그 자리에서) 끝났으면 녹음할 것이 없다.
        end = cap["end"]
        eof = self._eof()
        if eof is not None:
            if eof <= cap["t0"]:
                self._cancel_capture("ended")
                self._error("file_ended", "the file has ended - press play to replay it")
                return
            if cap["start"] < eof < end:
                end = eof
        if w < end:
            return
        # 녹음 구간 안에서 입력이 끊겼다 — window 가 오기 전에 확정되는 경로(큐 시간초과)에서도 버린다(r86 F2)
        if any(cap["start"] < g < end for g in tuple(self._gaps)):
            self._bump("epoch")
            self._cancel_capture("audio")
            self._drop_gap_err(cap["start"], end)
            self._error("capture_audio", "input overflow inside the recording - cancelled")
            return
        try:
            x = self.ring.read_at(cap["start"], end - cap["start"])
        except RingOverrun:                     # 녹음 구간이 이미 덮어써졌다 — 그 녹음만 버린다(fail-close)
            self._cancel_capture("overrun")
            self._error("capture_audio", "recording overwritten before it was read - cancelled")
            return
        if x is None:
            return
        if cap["epoch"] != self.epoch:
            self._cancel_capture("stale")
            return
        token = dict(cap)
        token["audio"] = x
        token["pre_s"] = (cap["t0"] - cap["start"]) / C.SR
        if end != cap["end"]:                   # 파일 끝에서 잘렸다 — 실제 길이를 싣는다
            token["end"] = end
            token["dur_s"] = round(max(0, end - cap["t0"]) / C.SR, 3)
        self._job = token                       # _job 먼저, _cap 나중 — 둘 다 비는 순간을 만들지 않는다
        self._cap = None
        self.phase = "analysing"
        self.emit({"type": "capture", "event": "done", "rec_id": cap["rec_id"], "label": cap["label"],
                   "purpose": cap["purpose"], "t0_abs": cap["t0"], "trigger": cap["trigger"],
                   "dur_s": token["dur_s"], "pre_s": round(token["pre_s"], 3)})
        self._submit_job(token)

    def _drop_gap_err(self, start, end):
        """구간 안 끊김으로 녹음을 버렸으면, 같은 끊김의 대기 중인 알림(_err)은 지운다 — 다음 window 에서
        'audio_warn' 토스트가 한 번 더 뜨지 않게. 구간 밖 끊김 알림은 그대로 둔다."""
        err = self._err
        if err is None or not str(err[0]).startswith("input overflow") or err[1] is None:
            return
        try:
            at = int(err[1])
        except (TypeError, ValueError):
            return
        if start < at < end and self._err is err:
            self._err = None

    def _submit_job(self, token):
        eng = self.eng
        audio, purpose = token["audio"], token["purpose"]
        if purpose == "noise":
            def fn():
                return {"noise_info": eng.noise_info(audio)}
        else:
            role = ROLE_OF[purpose]
            # 같은 파일로 만든 셋업 녹음과는 견주지 않는다 — 기준에 넣은 예시를 다시 검사하면 자기 사본을
            # '닮은 정상' 으로 골랐다(r86 F6). 아직 장부에 없으니 녹음을 시작할 때 고정한 출처로 찾는다.
            excl = self.session.exclude_for(token["rec_id"], token.get("src"))

            def fn():
                chk = eng.check(audio)
                res = eng.analyse(token["rec_id"], token["label"], audio, token["pre_s"], role=role,
                                  exclude_ids=excl)
                return {"check": chk, "result": res}
        fut = self.pool.submit(fn)
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("job_done", t, f)))

    def _cancel_capture(self, reason):
        cap = self._cap
        if cap is None:
            return
        self._cap = None
        self.emit({"type": "capture", "event": "cancel", "rec_id": cap["rec_id"], "label": cap["label"],
                   "purpose": cap["purpose"], "t0_abs": cap["t0"], "trigger": cap["trigger"],
                   "dur_s": cap["dur_s"], "reason": reason})
        self._after_cancel()

    def _drop_job(self, reason):
        job = self._job
        if job is None:
            return
        self._job = None                        # 늦게 끝난 분석은 job_done 에서 버려진다
        self.emit({"type": "capture", "event": "cancel", "rec_id": job["rec_id"], "label": job["label"],
                   "purpose": job["purpose"], "t0_abs": job["t0"], "trigger": job["trigger"],
                   "dur_s": job["dur_s"], "reason": reason, "stage": "analysing"})
        self._after_cancel()

    def _after_cancel(self):
        self.purpose = "inspect"
        if self.paused:
            if self.phase != "result":
                self.phase = "standby"
        else:
            self.phase = "armed"

    def _on_job_done(self, token, fut):
        if self._job is not token:              # 취소 · 교체된 작업 — 결과를 버린다
            return
        self._job = None
        try:
            out = fut.result()
        except Exception as e:
            self._error("analysis_failed", f"analysis failed: {e}")
            self._after_cancel()
            return
        if token["epoch"] != self.epoch or self.paused:
            self._stale_commit(token)           # _job 은 이미 비웠다 — 취소 알림은 여기서 낸다
            return
        if token["purpose"] == "noise":
            self._commit_noise(token, out)
        else:
            self._commit_result(token, out)

    def _src_meta(self):
        try:
            inf = self.src.info()
        except Exception:
            return None
        if inf.get("kind") == "file":
            return {"kind": inf.get("src"), "id": inf.get("id"), "label": inf.get("label")}
        return {"kind": inf.get("kind"), "id": inf.get("index"), "label": None}

    def _stale_commit(self, token):
        """확정 직전에 정지 · 재개 · 전환이 끼어들었다 — 등록 · 저장 · 방송 없이 취소로 알린다."""
        self.emit({"type": "capture", "event": "cancel", "rec_id": token["rec_id"], "label": token["label"],
                   "purpose": token["purpose"], "t0_abs": token["t0"], "trigger": token["trigger"],
                   "dur_s": token["dur_s"], "reason": "pause" if self.paused else "stale",
                   "stage": "analysing"})
        self._after_cancel()

    def _commit_noise(self, token, out):
        info = jsonable(out.get("noise_info") or {})
        # epoch 확인 → 등록 → 자동 정지를 pause_now · resume_now 와 원자적으로. 저장 · 방송은 그 뒤에만(r86 F4).
        with self._gen_lock:
            ok = token["epoch"] == self.epoch and not self.paused
            if ok:
                rec = self.session.add_recording(token["rec_id"], "noise", token["audio"], 0.0,
                                                 token["trigger"], t0_abs=token["t0"], source=token.get("src"))
                self.session.set_noise_info(rec.id, info)
                self._auto_pause()              # 방 소음은 결과 화면이 없다 — 멈춰 서서 다음 셋업을 기다린다
                rev = self.rev
        if not ok:
            self._stale_commit(token)
            return
        self._save(rec)
        self.emit(self.setup_msg())
        self.phase = "standby"
        self.emit({"type": "paused", "rev": rev})

    def _commit_result(self, token, out):
        purpose = token["purpose"]
        chk = jsonable(out.get("check"))
        res = jsonable(out.get("result") or {})
        if chk is None:
            chk = (res.get("rec") or {}).get("check")
        # epoch · 정지 확인 → 등록 → 자동 정지를 pause_now · resume_now 와 원자적으로(r86 F4: 그 사이 정지가
        # 끼면 '셋업에 정상이 늘었는데 결과도 취소 알림도 없는' 상태가 됐다). 발행할 rev 와 last_result 도 같은 lock
        # 안에서 정한다 — 입력 전환의 결과 비우기(_drop_result)가 그 사이에 끼어 비운 결과를 되살리지 않게(r86 round 2 F14).
        # 저장 · 방송은 그 뒤에만.
        with self._gen_lock:
            ok = token["epoch"] == self.epoch and not self.paused
            if ok:
                rec = self.session.add_recording(token["rec_id"], purpose, token["audio"], token["pre_s"],
                                                 token["trigger"], t0_abs=token["t0"], check=chk,
                                                 stored=None, source=token.get("src"))
                self._auto_pause()
                msg = self._result_msg(rec, res, purpose)
                msg["rev"] = self.rev
                self._result_seq += 1
                seq = self._result_seq
                self.last_result = msg
                self.last_variants = None
        if not ok:
            self._stale_commit(token)
            return
        self._save(rec)
        if purpose in ("normal", "fault"):
            self.emit(self.setup_msg())
        self.phase = "result"
        self.purpose = "inspect"
        self.emit(msg)
        if self._wants_variants(msg, rec):
            self._submit_variants(rec, seq)

    @staticmethod
    def _wants_variants(msg, rec):
        """감도 시연은 정상만 상태(s1n)의 검사 녹음에만 — 보류(hold)된 녹음은 섞어도 전부 보류라 계산하지 않는다(r86 F9)."""
        return (msg.get("state") == "s1n" and rec.role == "test"
                and (msg.get("verdict") or {}).get("kind") != "hold")

    def _result_msg(self, rec, res, purpose):
        s = self.session
        nearest = res.get("nearest") or {}
        ref = nearest.get("normal") or nearest.get("fault")
        box = res.get("box") or None
        ab = f"/rec/{rec.id}/ab.wav?ref={ref}" if ref else None
        ab_band = None
        if ab and isinstance(box, dict) and box.get("f_lo") is not None and box.get("f_hi") is not None:
            ab_band = f"{ab}&lo={box['f_lo']}&hi={box['f_hi']}"
        msg = {"type": "result", "rev": self.rev, "setup_rev": s.setup_rev,
               "applied_rev": s.applied_rev, "session_rev": s.session_rev,
               "audio": f"/rec/{rec.id}.wav", "ab": ab, "ab_band": ab_band}
        msg.update(res)
        r = dict(res.get("rec") or {})
        r.update({"id": rec.id, "label": rec.label, "role": rec.role, "purpose": purpose,
                  "trigger": rec.trigger, "t0_abs": rec.t0_abs})
        r.setdefault("dur_s", rec.dur_s)
        r.setdefault("pre_s", round(rec.pre_s, 3))
        r["total_s"] = rec.total_s
        if r.get("check") is None:
            r["check"] = rec.check
        msg["rec"] = r
        # 이 분석이 쓴 방 소음 녹음 id(없거나 측정 실패면 null, r86 round 2 K1). 엔진은 작업을 들어온 순서대로 하나씩
        # 하고 끝난 알림도 그 순서로 이 스레드에 오므로, 지금의 적용본 = 이 분석을 돌릴 때의 적용본이다. 화면의 방 소음
        # 카드는 이 id 가 카드의 소음과 같을 때만 '모터 소리는 이 소음보다 N dB 크다'를 쓴다(새로 녹음한 소음엔 옛 값 금지).
        lvl = msg.get("level")
        lvl = dict(lvl) if isinstance(lvl, dict) else {}
        lvl["noise_id"] = s.applied_noise_id()
        msg["level"] = lvl
        msg["counts"] = s.counts()
        msg["dial"] = self.dial
        rec.analysis = {"applied_rev": s.applied_rev, "axes": res.get("axes"),
                        "verdict": res.get("verdict"), "state": res.get("state")}
        if res.get("disp") is not None:
            rec.disp = res.get("disp")
        return msg

    def _auto_pause(self):
        with self._gen_lock:                   # pause_now · resume_now 와 같은 lock — 반쪽 뒤집기 없이
            if not self.paused:                # 자동 정지 (연출) — 잡은 자리에서 파일도 함께 선다
                self.paused = True
                self._gate_src(False)
                self._bump("rev", "listen_gen")

    # ── 실시간 5축 · 지표 ──────────────────────────────────────
    def _maybe_live(self, start, w, gen):
        """듣는 중(armed · capturing) 1초 창의 5축 값을 LIVE_AXES_PERIOD_S 마다. 엔진 스레드에서
        돌고 한 번에 하나만 — 밀리면 건너뛴다(쌓아 두지 않는다)."""
        if self.phase not in ("armed", "capturing") or self._live_busy:
            return
        t_abs = start + C.WIN_N
        if t_abs < self._live_next:
            return
        self._live_next = t_abs + int(round(C.LIVE_AXES_PERIOD_S * C.SR))
        self._live_busy = True
        try:
            fut = self.pool.submit(self.eng.live, w)
        except RuntimeError:
            self._live_busy = False
            return
        fut.add_done_callback(lambda f, t=t_abs, g=gen: self._live_done(f, t, g))

    def _live_done(self, fut, t_abs, gen):     # 엔진 스레드에서 돈다 — emit 만 한다
        self._live_busy = False
        if gen != self.listen_gen or self.paused:
            return
        try:
            out = jsonable(fut.result() or {})
        except Exception as e:
            if not self._live_err:
                print(f"[pipeline] WARN live axes failed: {e}")
                self._live_err = True
            return
        self.emit({"type": "axes", "t_abs": int(t_abs), "values": out.get("values"),
                   "valid": out.get("valid"), "z": out.get("z")})

    def _metrics(self, k, w):
        """status 의 level · 바닥 · '방 소음보다 N dB'. 방 소음 기준(엔진 noise_info level)과 **같은 가중**으로
        잰다 — broadband 로 재면 저역 웅 소리 몫만큼(예시 방 +6 dB) 방 소음이 자기보다 크다고 나왔다(r86 F20).
        디지털 무음 10 ms frame 이 하나라도 섞인 창(파일 끝 hold 의 0)은 넣지 않는다 — 반쯤 빈 창이 가짜로
        낮은 값을 남기고, 그 뒤 완전 무음 창은 빠지므로 그 값이 화면에 그대로 멈춰 있었다."""
        x = np.asarray(w, np.float64)
        if np.any(frame_levels(x) <= SILENT_DB):
            return
        if self._metric_sos is not None:
            from scipy.signal import sosfilt
            x = sosfilt(self._metric_sos, x)
        db = float(10 * np.log10(2 * np.mean(x * x) + 1e-20))   # full-scale sine = 0 dB (엔진과 같은 약속)
        self._rms_hist.append((k, db))
        self._rms_hist = self._rms_hist[-C.LEVEL_HIST_N:]

    def _floor_db(self):
        if not self._rms_hist:
            return None
        return float(np.percentile([d for _, d in self._rms_hist], 20))

    def _setup_noise_db(self):
        """셋업에서 잰 방 소음(적용본, 없으면 초안) — running 기준이 아직 없을 때만 쓴다."""
        v = self.session.noise_level_db()
        if v is None:
            v = self.session.draft_noise_level_db()
        return v

    def _noise_ref(self):
        """trigger 기준 방 소음(dBFS, trigger 와 같은 가중): 지금 입력에서 잰 running 값.
        broadband 일 때만 셋업에서 잰 값으로 물러선다(A 가중이면 엔진 값과 약속이 달라 섞지 않는다)."""
        v = self.detector.noise.value()
        if v is None and self.detector.sos is None:
            v = self._setup_noise_db()
        return v

    # ── 셋업 (파이프라인 스레드가 세션을 소유한다) ─────────────
    def setup_msg(self):
        m = self.session.setup_snapshot(busy=self._busy)
        m["type"] = "setup"
        return m

    def _setup_busy(self):
        """셋업을 비우거나 적용하면 안 되는 이유(짧은 영어) 또는 None: 셋업 작업(apply · import · preset)이 돌고
        있거나, 셋업 녹음(방 소음 · 정상 · 불량)이 모터를 기다리는 중 · 녹음 중 · 분석 중이다. 그 사이 셋업을 비우면
        녹음이 끝난 뒤 빈 목록에 N1 이 다시 생겼고, 적용 중에 끝난 방 소음 녹음이 적용본의 id 를 가로챘다(r86 round 2 F5/F7)."""
        if self._busy:
            return self._busy
        cap, job = self._cap, self._job
        for t in (cap, job):
            if t is not None and t.get("purpose") in SETUP_PURPOSES:
                return "recording"
        if not self.paused and self.phase == "armed" and self.purpose in SETUP_PURPOSES:
            return "recording"                  # '모터를 올려 주세요' — 셋업 녹음이 시작을 기다린다
        return None

    def _on_setup(self, m):
        a = m.get("action")
        if a == "record":
            self._setup_record(m.get("role"))
            return
        if a == "delete":
            # 적용 · 예시 묶음이 도는 중에 지우면 엔진이 쓰는 녹음이 registry 에서 빠진다(F5 와 같은 종류)
            if self._busy:
                self._error("busy", f"setup is busy ({self._busy})")
            elif not self.session.delete(m.get("id")):
                self._error("not_found", "no such setup recording")
        elif a == "meta":
            stored = m.get("stored")
            memo = m.get("memo")
            if not self.session.meta(m.get("id"), None if stored is None else bool(stored),
                                     None if memo is None else str(memo)):
                self._error("not_found", "no such setup recording")
        elif a == "apply":
            busy = self._setup_busy()           # 셋업 녹음이 대기 · 녹음 · 분석 중이어도 — 끝난 뒤에(r86 round 2 F7)
            if busy:
                self._error("busy", f"setup is busy ({busy})")
            else:
                self._start_apply()
                return
        elif a == "reset":
            busy = self._setup_busy()           # 적용 · 가져오기 · 예시 묶음 · 셋업 녹음이 도는 중 — 끝난 뒤에(apply 와 같은
            if busy:                            # 규칙). 그 사이 비우면 적용본이 장부에 없는 녹음을 가리켰고(r86 F5: '닮은 정상' ·
                # A/B 404), 녹음 중이던 정상이 비운 목록에 N1 로 다시 생겼다(r86 round 2 F5)
                self._error("busy", f"setup is busy ({busy})")
            else:
                self._setup_epoch += 1
                self.session.reset_setup()
        elif a == "import":
            if self._busy:
                self._error("busy", f"setup is busy ({self._busy})")
            else:
                self._setup_import(m.get("role"), m.get("kind"), m.get("id"))
                return
        elif a != "state":
            self._error("bad_action", f"unknown setup action {a!r}")
        self.emit(self.setup_msg())

    def _setup_record(self, role):
        if role not in ("noise", "normal", "fault"):
            self._error("bad_role", f"unknown role {role!r}")
        elif self._cap is not None or self._job is not None:
            self._error("busy", "a recording is already in progress")
        elif self._busy:
            self._error("busy", f"setup is busy ({self._busy})")
        elif self.paused:
            self._error("paused", "press play first")
        elif role == "noise":
            # 방 소음은 trigger 가 필요 없다 — 모터를 다 끈 방을 지금부터 NOISE_S 동안
            self.purpose = "noise"
            self._begin_capture(self.ring.write_idx, "noise", "button")
        else:
            self.purpose = role                 # 다음 시작 한 번만 이 용도로(끝나면 inspect 로 돌아간다)
            if self._cap is None and self._job is None:
                self.phase = "armed"
        self.emit(self.setup_msg())

    def _setup_import(self, role, kind, sid):
        if role not in ("noise", "normal", "fault") or kind not in ("example", "library", "file"):
            self._error("bad_import", "import needs role noise|normal|fault and kind example|library")
            self.emit(self.setup_msg())
            return
        if self.session.find_source(kind, str(sid)) is None:
            self._error("not_found", f"unknown {kind} source")
            self.emit(self.setup_msg())
            return
        rid = self.session.new_id()
        token = {"kind": "import", "rid": rid, "role": role, "src_kind": kind, "sid": str(sid),
                 "setup_epoch": self._setup_epoch}
        sess, eng = self.session, self.eng

        def fn():
            audio, info = sess.load_source(kind, str(sid))
            if audio is None:
                raise RuntimeError("cannot read the source file")
            audio = _trim(audio, role)
            if role == "noise":
                return {"audio": audio, "info": info, "noise_info": eng.noise_info(audio)}
            return {"audio": audio, "info": info, "check": eng.check(audio)}
        self._busy = "import"
        self.emit(self.setup_msg())
        fut = self.pool.submit(fn)
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("setup_done", t, f)))

    def _start_apply(self, token_extra=None):
        noise, normals, faults, excluded = self.session.apply_inputs()
        # 적용본의 방 소음 id · 측정값은 엔진에 넘기는 이 소리와 같은 순간에 고정한다 — 끝날 때 초안을 다시 읽으면 그 사이
        # 끝난 다른 방 소음 녹음이 적용본 id 를 가로챘다(r86 round 2 F5/F7: 엔진 −41.7 dBFS · 적용본과 화면 −32.1 dBFS)
        token = {"kind": "apply", "setup_rev": self.session.setup_rev, "normals": normals,
                 "faults": faults, "excluded": excluded, "noise": self.session.noise_for_apply()}
        if token_extra:
            token.update(token_extra)
        self._busy = "apply"
        self.emit(self.setup_msg())
        fut = self.pool.submit(self.eng.apply, noise, normals, faults)
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("setup_done", t, f)))

    def _on_setup_done(self, token, fut):
        kind = token["kind"]
        self._busy = None
        try:
            out = fut.result()
        except Exception as e:
            self._error(f"{kind}_failed", f"{kind} failed: {e}")
            self.emit(self.setup_msg())
            return
        if kind == "import":
            if token["setup_epoch"] != self._setup_epoch:    # 그 사이 셋업을 비웠다 — 버린다
                self.emit(self.setup_msg())
                return
            role, info = token["role"], out.get("info") or {}
            src = {"kind": token["src_kind"], "id": token["sid"], "label": info.get("label"),
                   "stored": bool(info.get("stored"))}
            if role == "noise":
                rec = self.session.add_recording(token["rid"], "noise", out["audio"], 0.0, "import",
                                                 source=src)
                self.session.set_noise_info(rec.id, jsonable(out.get("noise_info") or {}))
            else:
                pre_s = min(C.REC_PRE_S, len(out["audio"]) / C.SR)
                rec = self.session.add_recording(token["rid"], role, out["audio"], pre_s, "import",
                                                 check=jsonable(out.get("check")), source=src)
            self.emit({"type": "capture", "event": "done", "rec_id": rec.id, "label": rec.label,
                       "purpose": PURPOSE_OF_ROLE.get(rec.role, rec.role), "t0_abs": None,
                       "trigger": "import", "dur_s": rec.dur_s})
            self.emit(self.setup_msg())
        elif kind in ("apply", "preset"):
            if kind == "preset" and token.get("setup_epoch") != self._setup_epoch:
                # 그 사이 셋업을 비웠다(바쁜 동안의 비우기는 이제 거절하므로 일어나지 않아야 한다). 엔진은 묶음의
                # 기준을 들고 있는데 그 녹음들은 장부에 없다 — 지금 초안으로 다시 적용해 엔진과 세션을 맞춘다.
                self._start_apply()
                return
            if kind == "preset":
                self._commit_preset(token, out)
                applied, normals, faults = out["applied"], out["normals"], out["faults"]
                setup_rev = self.session.setup_rev
                nz = out.get("noise")           # 묶음의 방 소음 = 엔진에 넘긴 바로 그 녹음
                noise = (nz[0], jsonable(nz[3] or {})) if nz else (None, None)
            else:
                applied, normals, faults = out, token["normals"], token["faults"]
                setup_rev = token["setup_rev"]
                noise = token.get("noise")      # apply 를 시작할 때 고정한 (id, 측정값)
            # 엔진은 이미 이 기준을 들고 있다 — 세션도 같은 것을 적용본으로 확정한다(둘이 어긋나지 않게)
            self.session.commit_applied(jsonable(applied or {}), normals, faults, setup_rev, noise=noise)
            # 적용본이 바뀌었다: 떠 있는 결과를 새 기준으로 다시 재거나, 그럴 수 없으면 내린다(r86 round 2 K5).
            # 셋업 방송보다 먼저 — 새 적용본 옆에 옛 판정이 한 순간도 그려지지 않게.
            self._rejudge_last()
            self.emit(self.setup_msg())

    # ── 예시 묶음 (리허설) ─────────────────────────────────────
    def _on_preset(self, name):
        p = self.session.presets.get(str(name))
        if p is None:
            self._error("unknown_preset", f"unknown preset {name!r}")
            self.emit(self.setup_msg())
            return
        if self._busy:
            self._error("busy", f"setup is busy ({self._busy})")
            self.emit(self.setup_msg())
            return
        self._bump("epoch")                     # 진행 중 녹음은 옛 셋업의 것 — 버린다
        self._cancel_capture("preset")
        self._drop_job("preset")
        self._setup_epoch += 1
        self.session.reset_setup()
        items = []
        if p.get("noise"):
            items.append(("noise", p["noise"], self.session.new_id(), "noise"))
        for i, sid in enumerate(p.get("normals") or []):
            items.append(("normal", sid, self.session.new_id(), f"N{i + 1}"))
        for j, sid in enumerate(p.get("faults") or []):
            items.append(("fault", sid, self.session.new_id(), f"F{j + 1}"))
        stored_map, stored_labels = dict(p.get("stored") or {}), set(p.get("stored_labels") or ())
        sess, eng = self.session, self.eng
        motor = {sid: sess.source_key("example", sid) for _r, sid, _i, _l in items}   # 출처 = 같은 모터

        def fn():
            got, noise = [], None
            for role, sid, rid, label in items:
                audio, info = sess.load_source("example", sid)
                if audio is None:
                    print(f"[preset] WARN example {sid} missing - skipped")
                    continue
                audio = _trim(audio, role)
                if role == "noise":
                    noise = (rid, audio, info, eng.noise_info(audio))
                    continue
                chk = eng.check(audio)
                if role != "fault":
                    stored = False
                elif sid in stored_map:             # 묶음에 적힌 값이 예시 자체의 값보다 우선
                    stored = stored_map[sid]
                else:
                    stored = label in stored_labels or bool(info.get("stored"))
                got.append((role, sid, rid, label, audio, info, chk, stored))
            pre = lambda a: min(C.REC_PRE_S, len(a) / C.SR)          # noqa: E731

            def meta(role, a, st, sid):
                m = {"role": role, "pre_s": pre(a), "stored": st, "dur_s": round(len(a) / C.SR, 3),
                     "trigger": "import"}
                if motor.get(sid) is not None:
                    m["motor"] = motor[sid]     # Session.as_engine 과 같은 약속(같은 파일 = 같은 모터)
                return m
            # 정상은 전부 넘긴다 — 엔진이 이 묶음의 방 소음으로 다시 검사해 쓸 것만 쓴다(r86 F7, apply 와 같은 규칙)
            normals = [(rid, label, a, meta("normal", a, False, sid)) for role, sid, rid, label, a, inf, chk, st
                       in got if role == "normal"]
            faults = [(rid, label, a, meta("fault", a, st, sid)) for role, sid, rid, label, a, inf, chk, st
                      in got if role == "fault"]
            applied = eng.apply(noise[1] if noise else None, normals, faults)
            return {"items": got, "noise": noise, "applied": applied, "normals": normals, "faults": faults}
        token = {"kind": "preset", "name": str(name), "setup_epoch": self._setup_epoch}
        self._busy = "preset"
        self.emit(self.setup_msg())
        fut = self.pool.submit(fn)
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("setup_done", t, f)))

    def _commit_preset(self, token, out):
        """예시 묶음을 셋업 초안에 넣는다(엔진이 이미 같은 id · label 로 적용했다)."""
        if token["setup_epoch"] != self._setup_epoch:
            # 그 사이 셋업을 다시 비웠다 — 그래도 엔진의 적용본과 세션은 맞춘다(초안만 비어 있다)
            return
        noise = out.get("noise")
        if noise:
            rid, audio, info, ninfo = noise
            rec = self.session.add_recording(rid, "noise", audio, 0.0, "import",
                                             source={"kind": "example", "id": info.get("id"),
                                                     "label": info.get("label")})
            self.session.set_noise_info(rec.id, jsonable(ninfo or {}))
        for role, sid, rid, label, audio, info, chk, stored in out.get("items") or []:
            pre_s = min(C.REC_PRE_S, len(audio) / C.SR)
            rec = self.session.add_recording(rid, role, audio, pre_s, "import", check=jsonable(chk),
                                             stored=stored, source={"kind": "example", "id": sid,
                                                                    "label": info.get("label")})
            if rec.label != label:              # 이름이 엔진에 준 것과 어긋나면 알린다(일어나면 안 됨)
                print(f"[preset] WARN label mismatch {rec.label} != {label}")

    def _on_session(self, m):
        if (m or {}).get("action") != "reset":
            self._error("bad_action", "session action must be reset")
            return
        busy = self._setup_busy()               # 셋업 작업 · 셋업 녹음이 도는 중 — 끝난 뒤에(셋업 비우기와 같은 규칙,
        if busy:                                # r86 F5 · round 2 F5/F7)
            self._error("busy", f"setup is busy ({busy})")
            self.emit(self.setup_msg())
            return
        self._bump("epoch")
        self._cancel_capture("reset")
        self._drop_job("reset")
        self._setup_epoch += 1
        self.session.reset_session()
        self._on_clear_result()                 # 보이던 녹음도 사라졌다 — 화면에서도 내린다(result_clear)
        self.purpose = "inspect"
        # 엔진의 적용본도 비운다(정상 0 · 불량 0 = 셋업 전)
        token = {"kind": "apply", "setup_rev": self.session.setup_rev, "normals": [], "faults": [],
                 "excluded": [], "noise": (None, None)}
        self._busy = "apply"
        self.emit(self.setup_msg())
        fut = self.pool.submit(self.eng.apply, None, [], [])
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("setup_done", t, f)))

    # ── 적용 뒤: 보고 있던 결과를 새 기준으로 다시 잰다 ─────────
    def _rejudge_last(self):
        """'데모 화면에 적용' 뒤, 정지 화면에 떠 있는 녹음을 새 기준으로 다시 잰다(옛 기준으로 낸 판정이 화면에 남지 않게).
        다시 잴 수 없는 결과 — 듣는 중 · 대기 화면에 남아 있던 이전 결과 · 녹음이 사라짐 — 는 내린다(r86 round 2 K5:
        s1n 결과를 본 뒤 재생 · 정지 · 's1f' 를 적용하면 서버 적용본은 s1f 인데 hello 와 화면은 s1n 판정이었다)."""
        lr = self.last_result                   # 한 번만 읽는다 — 다른 스레드(입력 전환)가 비울 수 있다
        if lr is None:
            return
        rec = self.session.get((lr.get("rec") or {}).get("id"))
        token = None
        if rec is not None and rec.role != "noise":
            with self._gen_lock:                # 정지 확인과 세대 번호를 resume_now 와 같은 순간의 값으로
                if self.paused and self.phase == "result" and self.last_result is lr:
                    token = {"rec_id": rec.id, "epoch": self.epoch, "result_seq": self._result_seq,
                             "purpose": PURPOSE_OF_ROLE.get(rec.role, "inspect")}
        if token is None:
            self._on_clear_result()
            return
        self._rejudge = token
        eng = self.eng
        audio, pre_s, role, label = rec.audio, rec.pre_s, rec.role, rec.label
        excl = self.session.exclude_for(rec.id)     # 같은 파일로 만든 셋업 녹음과는 견주지 않는다(r86 F6)
        fut = self.pool.submit(lambda: eng.analyse(rec.id, label, audio, pre_s, role=role, exclude_ids=excl))
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("rejudge_done", t, f)))

    def _on_rejudge_done(self, token, fut):
        if self._rejudge is not token:
            return                              # 더 새 다시 재기가 떴거나, 결과를 이미 내렸다
        self._rejudge = None
        try:
            res = jsonable(fut.result() or {})
        except Exception as e:
            self._error("analysis_failed", f"re-analysis failed: {e}")
            self._drop_unrejudged(token)
            return
        # 마지막 확인 · 발행할 rev 고정 · last_result 갱신을 pause_now · resume_now 와 같은 lock 안에서(r86 round 2 F4):
        # 확인 직후 끼어든 재개의 새 rev 를 옛 결과가 달고 나가면, 서버는 듣는 중인데 페이지는 그 결과를 받아 다시
        # 멈추고 모니터 소리도 껐다. 이제 재개는 확인 전(→ 버림) 아니면 발행 rev 를 정한 뒤(→ 페이지가 낡은 rev 로 버림)다.
        msg = rec = None
        with self._gen_lock:
            if (token["epoch"] == self.epoch and token["result_seq"] == self._result_seq
                    and self.paused and self.phase == "result"):
                rec = self.session.get(token["rec_id"])
            if rec is not None:
                msg = self._result_msg(rec, res, token["purpose"])
                msg["rev"] = self.rev
                msg["rejudged"] = True
                self._result_seq += 1
                seq = self._result_seq
                self.last_result = msg
                self.last_variants = None
        if msg is None:                         # 그 사이 재개 · 새 결과 · 녹음이 사라짐
            self._drop_unrejudged(token)
            return
        self.emit(msg)
        if self._wants_variants(msg, rec):
            self._submit_variants(rec, seq)

    def _drop_unrejudged(self, token):
        """다시 재기를 못 했다(실패 · 그 사이 재개 · 녹음이 사라짐). 옛 적용본으로 낸 그 결과가 아직 남아 있으면 내린다
        (r86 round 2 K5). 그 사이 새 결과가 떴거나(_result_seq 가 바뀜) 이미 내렸으면 그대로 둔다."""
        if token["result_seq"] == self._result_seq and self.last_result is not None:
            self._on_clear_result()

    # ── 감도 시연 (정상만 상태, 결과 뒤에 따로) ───────────────
    def _submit_variants(self, rec, seq):
        """seq = 이 감도 시연이 딸린 결과의 _result_seq(그 결과를 확정한 lock 안에서 읽은 값)."""
        token = {"rec_id": rec.id, "applied_rev": self.session.applied_rev, "result_seq": seq}
        fut = self.pool.submit(self.eng.variants, rec.id, rec.audio, rec.pre_s)
        fut.add_done_callback(lambda f, t=token: self._reqs.put(("variants_done", t, f)))

    def _on_variants_done(self, token, fut):
        try:
            out = jsonable(fut.result() or {})
        except Exception as e:
            self._error("variants_failed", f"sensitivity variants failed: {e}")
            return
        with self._gen_lock:                    # 결과 비우기(_drop_result, 다른 스레드에서도)와 섞이지 않게
            if token["result_seq"] != self._result_seq or token["applied_rev"] != self.session.applied_rev:
                return                          # 다른 결과가 떴거나 · 결과를 내렸거나 · 기준이 바뀌었다
            msg = {"type": "variants", "setup_rev": self.session.setup_rev,
                   "applied_rev": self.session.applied_rev}
            msg.update(out)
            msg["rec_id"] = token["rec_id"]
            self.last_variants = msg
        self.emit(msg)

    # ── 기타 ───────────────────────────────────────────────────
    def _error(self, code, msg):
        print(f"[pipeline] {code}: {msg}")
        self.emit({"type": "error", "code": code, "msg": msg})

    def _save(self, rec):
        """--save-dir 이 있을 때만 WAV 로 남긴다(기본 꺼짐, repo 밖). 실패는 한 줄 경고."""
        if not self.save_dir:
            return
        path = self.save_dir / f"{time.strftime('%Y%m%d_%H%M%S')}_{rec.label}_{rec.id}_{rec.role}.wav"
        audio = rec.audio

        def write():
            try:
                import soundfile as sf
                sf.write(str(path), audio, C.SR, subtype="PCM_16")
            except Exception as e:
                print(f"[save] WARN cannot save {rec.id}: {e}")
        threading.Thread(target=write, daemon=True, name="save").start()

    def hello_state(self) -> dict:
        with self._gen_lock:                    # 결과 · 정지 · rev 를 한 순간의 값으로(입력 전환의 결과 비우기와 섞이지 않게)
            lr, lv, paused, rev = self.last_result, self.last_variants, self.paused, self.rev
        return {"paused": paused, "rev": rev, "phase": self._phase_now(lr),
                "purpose": self.purpose, "dial": self.dial,
                "last_result": lr, "last_variants": lv}

    def _phase_now(self, lr=_NOW):
        ph = self.phase
        if lr is _NOW:
            lr = self.last_result
        if ph == "result" and lr is None:
            return "standby"                    # 결과를 막 내렸다(입력 전환 · 입력 없음) — 파이프라인 스레드가 phase 를 고치기 전
        if self.paused and ph not in ("standby", "result"):
            return "standby"                    # 정지 직후 파이프라인 스레드가 정리하기 전 50 ms
        return ph

    def status(self):
        s = self.session
        latest = self._rms_hist[-1][1] if self._rms_hist else None
        floor = self._floor_db()
        noise = s.noise_level_db()
        cap = self._cap                         # 다른 스레드가 바꾸므로 한 번씩만 읽는다
        job = self._job
        capd = None
        if cap is not None:
            t_s = (self.ring.write_idx - cap["t0"]) / C.SR
            capd = {"rec_id": cap["rec_id"], "label": cap["label"], "purpose": cap["purpose"],
                    "t0_abs": cap["t0"], "t_s": round(min(max(t_s, 0.0), cap["dur_s"]), 2),
                    "dur_s": cap["dur_s"], "trigger": cap["trigger"],
                    # 실제 pre-roll(경계 · ring 끝에서 잘리면 1초보다 짧다, 방 소음은 0) — 화면의 녹음 구간 음영이 고정
                    # 1초가 아니라 이 값을 쓴다(capture start 의 pre_s 와 같은 값, r86 round 2 K8)
                    "pre_s": round((cap["t0"] - cap["start"]) / C.SR, 3)}
        sl = self.slicer
        src = self.src
        r1 = lambda v: None if v is None else round(float(v), 1)    # noqa: E731
        return {"paused": self.paused, "rev": self.rev, "phase": self._phase_now(),
                "purpose": self.purpose,
                "state": "PAUSED" if self.paused else "LIVE",
                "cap": capd,
                "analysing": job["rec_id"] if job is not None else None,
                "busy": self._busy,
                "setup_rev": s.setup_rev, "applied_rev": s.applied_rev, "session_rev": s.session_rev,
                "counts": s.counts(),
                "demo_state": s.applied_state(),
                "noise_db": r1(noise),
                "over_noise_db": r1(latest - noise) if (latest is not None and noise is not None) else None,
                "dial": self.dial,
                "session_s": int(time.time() - self.session_t0),
                # dB 는 전부 dBFS (click 은 +100 을 더한 상대 dB 였다)
                "floor_db": r1(floor), "level_db": r1(latest),
                "snr_db": r1(max(0.0, latest - floor)) if (latest is not None and floor is not None) else None,
                "trig_ref_db": r1(self._noise_ref()), "trig_latched": self.trigger.latched,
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
                "backpressure": getattr(sl, "backpressure", 0)}

"""오디오 소스(mic/file) → RingBuffer → 절대 sample index 기준 window slicer.  (click app/audio.py 이식)

시각의 진실은 전부 '스트림 시작 이후 누적 sample 수'다 — wallclock 을 쓰지 않는다.
window k = [k*HOP_N, k*HOP_N + WIN_N). 완전히 써진 뒤에만 낸다.

click 과 달라진 점(이유와 함께)
- 파일 해독은 torchaudio 대신 soundfile(WAV · FLAC). torch 를 끌고 오지 않는다.
- 외부 녹음은 48 kHz 가 아니면 resample_poly 로 맞추고 한 줄 남긴다(엔진은 12 kHz 까지만 본다 —
  click 처럼 '모델 입력 bin' 때문에 거부할 이유가 없다). 마이크는 여전히 48 kHz 가 아니면 시작을 막는다.
- 파일 하나 = 모터 한 번 구동. one-shot + hold(끝나면 무음을 계속 써서 스트림을 살려 둔다)가 주 경로다.
- info() 에 경로를 싣지 않는다 — 화면 · 스크린샷 · 리포트로 폴더 이름이 새지 않게 label 만 보낸다.
"""
import math
import queue
import threading
import time

import numpy as np

from . import config as C


class RingOverrun(RuntimeError):
    """읽기 전에 데이터가 덮어써짐 — 파이프라인이 실시간을 못 따라간 것."""


class RingBuffer:
    def __init__(self, capacity: int):
        self.buf = np.zeros(capacity, np.float32)
        self.cap = capacity
        self.write_idx = 0                     # 절대 누적 sample 수
        self._lock = threading.Lock()

    def write(self, block: np.ndarray):
        block = np.asarray(block, np.float32).reshape(-1)
        with self._lock:
            n = len(block)
            i = self.write_idx % self.cap
            e = min(n, self.cap - i)
            self.buf[i:i + e] = block[:e]
            if n > e:
                self.buf[: n - e] = block[e:]
            self.write_idx += n

    def read_at(self, start: int, n: int):
        """[start, start+n) 절대 구간. 미도래→None, 덮어써짐→RingOverrun.

        음수 start 는 '스트림 시작 전' = 존재한 적 없는 데이터라 덮어써진 것과 같게 취급한다
        (click 은 호출측이 max(0, …) 로 막았다 — 젊은 ring 에서 안 쓴 0 을 돌려주던 구멍)."""
        if start < 0:
            raise RingOverrun(f"ring read before stream start: start={start}")
        out = np.empty(n, np.float32)          # 할당은 lock 밖 — 캡처 콜백 경합 최소화
        with self._lock:
            w = self.write_idx
            if start + n > w:
                return None
            if start < w - self.cap:
                raise RingOverrun(f"ring overrun: start={start} < {w - self.cap}")
            i = start % self.cap
            e = min(n, self.cap - i)
            out[:e] = self.buf[i:i + e]
            if n > e:
                out[e:] = self.buf[: n - e]
        return out


def load_audio(path, label: str = "file") -> np.ndarray:
    """오디오 파일 → float32 mono(ch0) @ C.SR. 실패는 예외 — 호출측이 한 줄 로그로 건너뛴다.

    soundfile 은 [frames, channels] 를 ±1 로 돌려준다(마이크와 같은 척도 — 엔진은 보정 없는 dBFS 로
    재고 clipping 체크가 |x| >= 0.999 라 척도가 같아야 한다). 48 kHz 가 아니면 resample_poly 로 맞추고
    **한 줄** 남긴다. 로그에는 label 만 — 외부 폴더의 파일 이름은 고객 정보를 담을 수 있다."""
    import soundfile as sf
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    if data.ndim != 2 or data.shape[0] == 0 or data.shape[1] == 0:
        raise RuntimeError("empty audio")
    x = np.ascontiguousarray(data[:, 0], dtype=np.float32)
    sr = int(sr)
    if sr != C.SR:
        from scipy.signal import resample_poly
        g = math.gcd(C.SR, sr)
        x = resample_poly(x, C.SR // g, sr // g).astype(np.float32)
        print(f"[audio] {label}: resampled {sr} -> {C.SR} Hz")
    if not np.all(np.isfinite(x)):
        raise RuntimeError("audio contains NaN/Inf")
    return x


def load_head(path, max_s: float):
    """파일의 처음 max_s 초만 → (float32 mono(ch0) @ C.SR, 파일을 끝까지 읽었는가). 실패는 예외.
    load_audio 와 같은 해독 · 같은 변환이되 로그를 남기지 않는다 — 서버가 뜰 때 외부 녹음을 한꺼번에 훑어보는 데 쓴다
    (파일마다 한 줄씩 찍으면 시작 로그가 묻힌다). 판정에 쓰는 소리는 여전히 load_audio 로 읽는다."""
    import soundfile as sf
    with sf.SoundFile(str(path)) as f:
        sr = int(f.samplerate)
        want = max(1, int(round(float(max_s) * sr)))
        whole = f.frames <= want
        data = f.read(frames=want, dtype="float32", always_2d=True)
    if data.ndim != 2 or data.shape[0] == 0 or data.shape[1] == 0:
        raise RuntimeError("empty audio")
    x = np.ascontiguousarray(data[:, 0], dtype=np.float32)
    if sr != C.SR:
        from scipy.signal import resample_poly
        g = math.gcd(C.SR, sr)
        x = resample_poly(x, C.SR // g, sr // g).astype(np.float32)
    if not np.all(np.isfinite(x)):
        raise RuntimeError("audio contains NaN/Inf")
    return x, bool(whole)


class FileSource(threading.Thread):
    """파일(이미 해독한 배열) → ring. 실시간 페이싱(기본) 또는 fast(무페이싱).

    loop 는 **이음매 없이** 돈다. 예전에는 사이클 사이에 1초 무음을 넣었는데, 화면의
    가청 재생(<audio loop>)에는 그 무음이 없어서 한 바퀴마다 1초씩 어긋났고 소리가
    "빈 곳"과 함께 뚝뚝 끊겼다. 파일 길이 = 재생 주기여야 둘이 같은 속도로 돈다.
    페이싱도 sleep 누적이 아니라 **절대 시각 기준**이다 — sleep 오차가 쌓이면 서버가
    실시간보다 느려져 소리와 화면이 서서히 벌어진다.

    모터 데모의 주 경로는 one-shot + hold 다(파일 하나 = 모터 한 번 구동). 끝나면 죽지 않고
    무음을 계속 써서 화면이 흐르고 경고 chip 도 뜨지 않는다.
    gate_open=False 로 만들면 **닫힌 채로** 시작한다 — 입력을 고르면 서버가 어차피 멈추므로
    (재생 제스처를 기다린다), 시작과 정지 사이에 첫 블록이 새어 나가는 틈을 없앤다."""

    def __init__(self, ring: RingBuffer, data, fast=False, loop=False, on_error=None,
                 hold=False, kind="file", sid=None, label=None, url=None, gate_open=True):
        super().__init__(daemon=True, name="file-source")
        if isinstance(data, np.ndarray):
            self.data = np.ascontiguousarray(data, dtype=np.float32).reshape(-1)
        else:                                   # 경로가 오면 여기서 해독(실패는 호출측으로)
            self.data = load_audio(data, label or "file")
        if len(self.data) == 0:
            raise RuntimeError("empty audio")
        self.ring, self.fast, self.loop = ring, fast, loop
        self.hold = hold                        # 끝나면 죽지 않고 무음을 계속 쓴다(one-shot)
        self.finished = threading.Event()       # hold 로 무음을 흘리는 중 = 파일이 끝났다
        # 파일의 마지막 진짜 sample 바로 뒤의 ring 절대 위치. 끝나기 전에는 None, 다시 재생하면 None 으로
        # 돌아간다. hold 무음보다 **먼저** 박는다 — 파이프라인이 녹음을 여기서 끊어 뒤의 무음을 모터 소리로
        # 재지 않게 한다(r86 F3: 짧은 파일 끝의 무음이 'in' 을 'out' · 보류로 뒤집었다).
        self.end_abs = None
        self.src_kind = kind                    # "example" | "library" | "file"
        self.sid = sid                          # 화면 메뉴의 id (경로 아님)
        self.label = label or (str(sid) if sid is not None else "file")
        self.url = url                          # 페이지가 같은 소리를 재생할 주소(/src/…)
        # 재생 위치(sample). 화면의 <audio> 는 스스로 재생하고, 크게 벌어졌을 때만 이 값으로
        # 자리를 맞춘다(정지 후 재개 등). 매 프레임 맞추면 소리가 끊긴다.
        self._pos = 0
        self.eof = threading.Event()
        self.stop_flag = threading.Event()
        self._replay = threading.Event()        # replay() 요청
        # **녹음 파일은 정지하면 읽기도 멈춘다.** 마이크와 달리 파일에는 "지금"이 없다 —
        # 정지 중에도 계속 읽으면 재개할 때 그만큼 앞으로 건너뛰어, 화면이 멈춘 자리와
        # 다시 듣는 자리가 어긋난다. 게이트를 닫으면 소리·화면·판정이 같은 자리에서
        # 함께 서고 함께 이어진다.
        self._gate = threading.Event()
        if gate_open:
            self._gate.set()
        self.on_error = on_error
        self.name_str = self.label              # 경로를 싣지 않는다(click 은 "file:<path>")

    def run(self):
        try:
            dt = C.FILE_BLOCK / C.SR
            due = time.perf_counter()

            def pace():
                """절대 시각으로 다음 블록을 기다린다(sleep 오차가 쌓이지 않게).
                정지 중이면 여기서 멈춰 선다 — 깨어날 때 밀린 시간을 몰아 쓰지 않도록
                기준 시각을 다시 잡는다."""
                nonlocal due
                if not self._gate.is_set():
                    self._gate.wait()
                    due = time.perf_counter()
                due += dt
                if not self.fast:
                    time.sleep(max(0.0, due - time.perf_counter()))

            # 닫힌 채로 시작했으면 첫 블록도 열릴 때까지 기다린다.
            if not self._gate.is_set():
                self._gate.wait()
                due = time.perf_counter()
            n = len(self.data)
            while not self.stop_flag.is_set():
                i = 0
                while i < n:
                    if self.stop_flag.is_set():
                        return
                    if self._replay.is_set():   # 재생 중 replay — 이 바퀴를 버리고 처음부터(D2)
                        self._replay.clear()
                        self.finished.clear()
                        self.end_abs = None
                        i = 0
                    self.ring.write(self.data[i:i + C.FILE_BLOCK])
                    self._pos = min(i + C.FILE_BLOCK, n)
                    i += C.FILE_BLOCK
                    pace()
                if not self.loop:
                    # 이 스레드만 ring 에 쓰므로 지금 write_idx = 마지막 진짜 sample 바로 뒤.
                    # finished · 첫 무음 블록보다 먼저 박는다(읽는 쪽이 끝을 보면 위치도 이미 있다).
                    self.end_abs = int(self.ring.write_idx)
                    if self.hold:
                        self.finished.set()     # 화면이 "끝났다"고 말할 수 있게
                    replay = False
                    zeros = np.zeros(C.FILE_BLOCK, np.float32)
                    while self.hold and not self.stop_flag.is_set():
                        # one-shot: 파일이 끝나도 스트림은 살아 있어야 한다 — 화면이 계속 흐르고
                        # 경고 chip 도 뜨지 않는다.
                        if self._replay.is_set():
                            self._replay.clear()
                            replay = True
                            break               # 파일 처음부터 다시
                        self.ring.write(zeros)
                        pace()
                    if replay:
                        self.finished.clear()
                        self.end_abs = None
                        self._pos = 0
                        continue
                    break
                self._pos = 0                # 이음매 없이 곧바로 다음 바퀴
        except Exception as e:                                # crash-proof: 소스 죽음 → 상위 통지
            if self.on_error:
                self.on_error(f"file source failed: {e}")
        finally:
            self.eof.set()

    def stop(self):
        self.stop_flag.set()
        self._gate.set()                        # 정지 중이어도 스레드가 빠져나오게

    def gate(self, run: bool):
        """읽기를 멈추거나(False) 잇는다(True). 파일 소스에만 있다 — 마이크는 못 멈춘다."""
        self._gate.set() if run else self._gate.clear()

    def replay(self) -> bool:
        """처음부터 다시 재생한다 — 스레드를 새로 만들지 않고 커서만 되돌린다.
        click 은 파일이 끝난 뒤에만 맞았다(D2). 재생 중에도 다음 블록부터 처음으로 돌아간다."""
        if not self.hold:
            return False
        self.finished.clear()
        self.end_abs = None
        self._pos = 0
        self._replay.set()
        return True

    def info(self):
        return {"kind": "file", "name": self.label, "src": self.src_kind, "id": self.sid,
                "label": self.label, "url": self.url, "sr": C.SR, "channels": 1,
                "ended": self.finished.is_set(), "pos_s": self.pos_s, "dur_s": self.dur_s}

    @property
    def pos_s(self) -> float:
        return round(self._pos / C.SR, 3)

    @property
    def dur_s(self) -> float:
        return round(len(self.data) / C.SR, 3)


def list_inputs():
    """입력 장치 목록 [{index,name,channels,default,hint}] — sounddevice 없으면 []."""
    try:
        import sounddevice as sd
    except Exception:
        return []
    out = []
    try:
        default_in = sd.default.device[0]
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] <= 0:
                continue
            out.append({"index": i, "name": str(d["name"]),
                        "channels": int(d["max_input_channels"]),
                        "default": i == default_in,
                        "hint": C.DEVICE_HINT.lower() in d["name"].lower()})
    except Exception:
        return []
    return out


class NoSource:
    """입력 미선택 상태. 서버는 뜨고 화면은 열리며, 사용자가 메뉴에서 고를 때까지 조용하다.

    데모 당일 흐름: run.sh → 브라우저 열림 → 마이크 선택 → 시작.
    마이크가 48kHz 로 안 열려도 서버가 죽지 않아야 이 흐름이 성립한다.
    """

    def __init__(self, reason=""):
        self.eof = threading.Event()
        self.reason = reason

    def start(self):
        pass

    def stop(self):
        pass

    def is_alive(self):
        return False

    def info(self):
        return {"kind": "none", "name": "no input selected", "sr": C.SR,
                "channels": 0, "index": -1, "reason": self.reason}


class MicSource:
    """sounddevice 캡처. 48k 로 실제 열렸는지 확인하고 아니면 시작 거부."""

    def __init__(self, ring: RingBuffer, on_error=None, device=None):
        import sounddevice as sd                # lazy — 파일 소스만 쓰는 서버엔 없어도 됨
        self.sd = sd
        self.ring = ring
        self.on_error = on_error
        self.eof = threading.Event()            # mic 은 EOF 없음(인터페이스 통일용)
        dev = self._pick_device() if device is None else int(device)
        self.dev_info = sd.query_devices(dev, "input")
        extra = None
        import sys
        if sys.platform == "darwin":            # CoreAudio: 장치 rate 를 48k 로 실제 변경 요구
            extra = sd.CoreAudioSettings(change_device_parameters=True)
        # 항상 mono(1ch) — 어차피 ch0 만 쓰고, doctor 의 1ch 시험과도 일치한다
        self.stream = sd.InputStream(
            device=dev, samplerate=C.SR, channels=1, dtype="float32",
            blocksize=0, callback=self._cb, extra_settings=extra,   # blocksize=0: CoreAudio 가변
        )
        if int(self.stream.samplerate) != C.SR:
            try:
                self.stream.close()             # 실패한 스트림을 물고 있지 않는다
            except Exception:
                pass
            raise RuntimeError(
                f"device opened at {self.stream.samplerate} Hz, need {C.SR} Hz - refusing to start")

    def _pick_device(self):
        devs = self.sd.query_devices()
        for i, d in enumerate(devs):
            if d["max_input_channels"] > 0 and C.DEVICE_HINT.lower() in d["name"].lower():
                return i
        print(f"WARN: no input device matching '{C.DEVICE_HINT}' - using system default. "
              "Check the interface cable / mic permission before the demo.")
        return self.sd.default.device[0]        # 화면 헤더에 실제 장치명이 표시된다

    def _cb(self, indata, frames, t, status):
        # 콜백은 복사만 한다. 무거운 일 금지.
        if status and status.input_overflow:
            if self.on_error:
                # blocksize=0 에서 overflow = 이 버퍼 첫 sample 직전이 버려졌다 → 그 절대 위치를 같이 넘긴다
                # (녹음 구간 안이면 그 녹음만 버리고, 밖이면 아무것도 무효로 하지 않는다)
                self.on_error("input overflow (capture)", self.ring.write_idx)
        self.ring.write(np.ascontiguousarray(indata[:, 0]))

    def start(self):
        self.stream.start()

    def stop(self):
        try:
            self.stream.stop(); self.stream.close()
        except Exception:
            pass

    def is_alive(self):
        try:
            return bool(self.stream.active)
        except Exception:
            return False

    def info(self):
        return {"kind": "mic", "name": str(self.dev_info["name"]),
                "sr": int(self.stream.samplerate), "channels": int(self.stream.channels),
                "index": int(self.stream.device) if not isinstance(self.stream.device, tuple)
                         else int(self.stream.device[0])}


class WindowSlicer(threading.Thread):
    """ring → (k, start, window[WIN_N]) 를 큐에. 완성된 window 만.

    이 스레드는 **죽지 않는다**. 뒤처져서 ring 이 덮어써졌으면(overrun) 예외로 끝내는 대신
    live edge 로 재동기하고 계속 간다 — 라이브 데모에서 슬라이서가 조용히 죽으면 화면은
    흐르는데 검출만 영구 정지하는(진단 불가) 상태가 된다.

    start_sample 을 주면 그 sample 이후에 시작하는 첫 window 부터 낸다 — 되살린 슬라이서가
    k=0 부터 지난 window 를 몽땅 다시 내지 않게(click D4: overrun 이 날 만큼 오래된 스트림에서만
    우연히 맞았다).
    """

    def __init__(self, ring: RingBuffer, out_queue, source_eof: threading.Event, on_error=None,
                 win_n=None, hop_n=None, start_sample=None):
        super().__init__(daemon=True, name="slicer")
        self.ring, self.q, self.src_eof = ring, out_queue, source_eof
        self.win_n = int(win_n or C.WIN_N)
        self.hop_n = int(hop_n or C.HOP_N)
        self.stop_flag = threading.Event()
        self.done = threading.Event()           # 진짜 EOF 까지 전부 냈음(selftest barrier)
        self.on_error = on_error
        self.k = 0 if start_sample is None else max(0, -(-int(start_sample) // self.hop_n))
        self.last_start = 0
        self.resyncs = 0                        # overrun 재동기 횟수 (status 로 노출)
        self.backpressure = 0                   # 큐 가득으로 대기한 횟수

    def _resync(self, why):
        """live edge 직전으로 k 를 점프. 건너뛴 구간은 포기한다(그 녹음은 무효 처리됨)."""
        live = self.ring.write_idx
        self.k = max(self.k, (live - self.win_n) // self.hop_n + 1)
        self.resyncs += 1
        if self.on_error:
            self.on_error(f"{why} - resynced to live edge (#{self.resyncs})")

    def run(self):
        try:
            while not self.stop_flag.is_set():
                start = self.k * self.hop_n
                try:
                    w = self.ring.read_at(start, self.win_n)
                except RingOverrun as e:
                    self._resync(str(e))
                    continue
                except Exception as e:          # 예상 밖 오류에도 멈추지 않는다
                    self._resync(f"slicer read failed: {e}")
                    time.sleep(0.05)
                    continue
                if w is None:
                    if self.src_eof.is_set() and self.ring.write_idx < start + self.win_n:
                        break                    # 소스 끝 — 더는 완성될 window 가 없다
                    time.sleep(0.005)
                    continue
                while not self.stop_flag.is_set():
                    try:
                        self.q.put((self.k, start, w), timeout=0.5)
                        break
                    except queue.Full:
                        self.backpressure += 1   # 소비자가 느림 — 대기하되 영구 블록은 안 한다
                self.last_start = start
                self.k += 1
        finally:
            self.done.set()

    def stop(self):
        """flag 만 올린다. (click 의 stop()/gate() 는 FileSource 것을 잘못 복사해 없는 _gate 를
        불렀다 — D1. 슬라이서에는 게이트가 없다.)"""
        self.stop_flag.set()

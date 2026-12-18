"""오디오 소스(mic/file) → RingBuffer → 절대 sample index 기준 window slicer · level 계기.  (click app/audio.py 이식)

시각의 진실은 전부 '스트림 시작 이후 누적 sample 수'다 — wallclock 을 쓰지 않는다.
slicer 의 창 k = [k*HOP_N, k*HOP_N + WIN_N). 완전히 써진 뒤에만 낸다. (판정에 쓰는 10초 단위는 녹음의 시작을 원점으로
파이프라인이 ring 에서 직접 자른다 — 여기의 1초 창은 실시간 5축과 상태 줄의 level 용이다.)

click 과 달라진 점(이유와 함께)
- 파일 해독은 torchaudio 대신 soundfile(WAV · FLAC). 이 모듈은 torch 를 끌고 오지 않는다.
- 외부 녹음은 48 kHz 가 아니면 resample_poly 로 맞추고 한 줄 남긴다(엔진은 12 kHz 까지만 본다 —
  click 처럼 '모델 입력 bin' 때문에 거부할 이유가 없다). 마이크는 여전히 48 kHz 가 아니면 시작을 막는다.
- 파일 하나 = 녹음 하나. begin() 을 부를 때마다 **첫 sample 부터** 흐르고, 그 첫 sample 이 놓이는 ring 위치를 돌려준다.
  녹음이 파일의 sample 을 그대로 담아야 엔진이 '기준에 넣은 바로 그 녹음'을 알아본다.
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
        self.gen = 0                           # 지금 쓰는 입력의 세대
        self._lock = threading.Lock()

    def claim(self) -> int:
        """입력이 바뀌었다 → 새 세대 번호. 이 순간부터 앞 세대의 write 는 버린다 — 닫지 못한 옛 마이크나 늦게 온 callback 의
        소리가 새 입력의 녹음에 섞이지 않게(실측: 이게 없으면 파일 녹음에 마이크 sample 2,400개가 들어갔다)."""
        with self._lock:
            self.gen += 1
            return self.gen

    def write(self, block: np.ndarray, gen: int = None) -> bool:
        """gen = 쓰는 입력의 세대(claim 이 준 번호, None = 묻지 않는다). 지난 세대면 아무것도 쓰지 않고 False."""
        block = np.asarray(block, np.float32).reshape(-1)
        with self._lock:
            if gen is not None and gen != self.gen:
                return False
            n = len(block)
            i = self.write_idx % self.cap
            e = min(n, self.cap - i)
            self.buf[i:i + e] = block[:e]
            if n > e:
                self.buf[: n - e] = block[e:]
            self.write_idx += n
            return True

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


# ── 파일 읽기 ───────────────────────────────────────────────────
_COARSE = frozenset(("PCM_U8", "PCM_S8", "ULAW", "ALAW", "DPCM_8"))
# 8 bit 로 저장한 소리는 받지 않는다: 눈금 한 칸이 -42 dBFS 라 조용한 모터는 계단만 남고(실측: -37 dBFS 모터의 23 % 가 0), 끊김 · 포화 판단이
#   그 눈금에 끌려간다. 읽기 전에 subtype 으로 거른다(16 bit 파일 안에 8 bit 눈금의 소리가 담긴 것은 가려낼 수 없다 — ENGINE_v2.md 한계)


def _cut_ends(x, sr, label, at_end: bool = True):
    """맨 앞 · 맨 뒤의 디지털 0(정확히 0 인 sample 이 5 ms 넘게)을 떼어 낸다. 휴대폰 녹음 · 변환한 파일은 흔히 20–100 ms 의 0 으로 시작하는데,
    엔진은 단위 안에서 소리가 15 ms 넘게 끊기면 그 단위를 세지 않는다 — 그대로 두면 첫 10초가 통째로 빠진다. 정확히 0 만 뗀다: 아주 조용한
    파형(24 bit 에서 몇 ms 동안 거의 안 움직이는 것)이나 full scale 에 붙은 clipping 은 녹음의 일부라 그대로 둔다. 끝은 파일의 진짜 끝까지 읽었을
    때만(at_end) 뗀다 — 앞부분만 읽었으면 거기서 끊긴 0 은 녹음 중간의 끊김이다. 전부 0 이면 그대로 둔다(엔진이 '소리 없음'으로 보류한다)."""
    least = int(0.005 * sr)
    nz = np.flatnonzero(x != 0)
    if not nz.size:
        return x
    a, z = int(nz[0]), (len(x) - 1 - int(nz[-1])) if at_end else 0
    a, z = (n if n > least else 0 for n in (a, z))
    if a or z:
        print(f"[audio] {label}: digital silence cut off - {1000 * a / sr:.0f} ms at the start, {1000 * z / sr:.0f} ms at the end")
    return np.ascontiguousarray(x[a:len(x) - z])


def _to_rate(x, sr):
    """sr → C.SR 로 resample_poly. 세 가지를 원래 표본율의 판단 그대로 옮긴다.
    ① 포화(clip): 포화는 원래 표본율에서 잰다. CHECK_CLIP_RUN 개 이상 이어진 포화는 변환 뒤에도 그 시각에 그 값으로 이어지고(그 시간만큼,
       적어도 CHECK_CLIP_RUN 개), 그보다 짧은 포화는 그 시간만큼의 개수로 남되 CHECK_CLIP_RUN 개가 잇따르지 않게 띄운다 — 변환이 짧은
       포화를 이어진 포화로 늘리지도(24 kHz 의 두 sample 짜리 꼭대기가 48 kHz 의 네 sample: 정상 녹음이 clip), 없애지도(96 kHz 의 한 sample
       짜리 꼭대기가 빈 구간으로 반올림: 포화 0 %) 않게. 포화하지 않은 표본은 변환 뒤에도 포화 경계 아래에 둔다 — 변환 filter 는 포화한 꼭대기를 깎기도 하고
       (32 kHz 의 톤이 꼭대기 표본에서만 포화한 녹음: 변환 뒤 최대 0.996, 포화를 놓쳤다) 포화하지 않은 꼭대기를 넘치게도 한다.
    ② 한 값에 멈춰 있던 구간(끊김 · 멈춘 입력: 엔진의 hold_runs 가 찾는 것, 값이 바뀌는 곳마다 따로)은 변환 뒤에도 정확히 그 값으로 둔다 —
       변환 filter 가 그 위에 아주 작은 물결을 얹으면 멈춤이 소리로 재진다.
    ③ 원래 파일이 8 · 16 · 24 bit 눈금 위에 있었으면 변환한 값도 그 눈금으로 되돌린다 — 엔진은 아주 조용한 파형의 평평한 계단(눈금 한 칸씩
       오르내리는 것)을 끊김과 가르는데, 보간한 값은 눈금이 없어 그 계단이 끊김으로 보였다(32 · 44.1 kHz 16 bit 의 조용한 녹음이 '소리 없음')."""
    from scipy.signal import resample_poly
    from .engine.features import clip_mask
    from .engine.windows import hold_runs, scale_step
    g = math.gcd(C.SR, sr)
    y = resample_poly(x, C.SR // g, sr // g).astype(np.float32)
    k = C.SR / float(sr)
    n = len(y)
    need = int(C.CHECK_CLIP_RUN)
    cm = clip_mask(x, C)
    keep = np.zeros(n, dtype=bool)
    if cm.any():
        d = np.diff(np.concatenate(([0], cm.view(np.int8), [0])))
        last, owe = -2, 0.0                                   # 마지막으로 쓴 포화 sample · 짧은 포화가 아직 못 받은 sample 수(다음으로 넘긴다)
        for a, z in zip(np.nonzero(d == 1)[0].tolist(), np.nonzero(d == -1)[0].tolist()):
            s, e = int(math.ceil((a - 0.5) * k)), int(math.ceil((z - 0.5) * k))   # 원래 sample a 는 [a-0.5, a+0.5) 의 시각을 맡는다
            mid = (a + z - 1) * k / 2.0
            if z - a >= need:                                 # 원래 표본율에서 이어진 포화: 여기서도 이어진 포화, 적어도 need 개
                m = max(e - s, need)
                if m != e - s:
                    s = int(round(mid - (m - 1) / 2.0))
                idx = np.arange(max(s, last + 2), max(s, last + 2) + m)
            else:                                             # 이어지지 않은 포화: 그 시간만큼의 개수로(변환으로 없어지지도, 늘지도 않게),
                owe += (z - a) * k                            # 그러나 need 개가 잇따르지는 않게 need - 1 개마다 한 칸 띄운다
                m = int(owe)
                if m < 1:
                    continue
                owe -= m
                span = m + (m - 1) // max(1, need - 1)
                j = np.arange(span)
                idx = max(int(round(mid - (span - 1) / 2.0)), last + 2) + j[(j + 1) % need != 0]
            idx = idx[(idx >= 0) & (idx < n)]
            if idx.size:
                y[idx] = x[np.clip(np.rint(idx / k).astype(np.int64), a, z - 1)]
                keep[idx] = True
                last = int(idx[-1])
    for a, z in hold_runs(x, sr):
        s, e = int(math.ceil(a * k)), min(n, int(math.floor((z - 1) * k)) + 1)
        if e > s:
            y[s:e] = np.float32(np.mean(x[a:z], dtype=np.float64))
    step = scale_step(x)
    if step:
        y = (np.rint(y * np.float32(1.0 / step)) * np.float32(step)).astype(np.float32)
    over = clip_mask(y, C) & ~keep
    if over.any():
        yy = y * np.float32(128.0)
        if np.array_equal(yy, np.rint(yy)):                  # 8 bit 눈금: -1 … 127/128 (clip_mask 와 같은 끝)
            hi, lo = 126.0 / 128.0, -127.0 / 128.0
        else:
            lv = float(C.CHECK_CLIP_LEVEL)
            hi = (math.ceil(lv / step) - 1) * step if step else float(np.nextafter(np.float32(lv), np.float32(0)))
            lo = -hi
        y[over & (y > 0)] = np.float32(hi)
        y[over & (y < 0)] = np.float32(lo)
    return y


def read_audio(path, label: str = "file", max_s: float = None):
    """오디오 파일 → (float32 mono(ch0) @ C.SR, 원본 sample rate). 실패는 예외 — 호출측이 한 줄 로그로 건너뛴다.

    soundfile 은 [frames, channels] 를 ±1 로 돌려준다(마이크와 같은 척도 — 엔진은 보정 없는 dBFS 로
    재고 clipping 체크가 |x| >= 0.999(8 bit 눈금의 소리는 그 끝값 127/128 · -1) 라 척도가 같아야 한다). 8 bit 로 저장한 파일은 받지 않는다(_COARSE). 앞뒤의 디지털 0 은 떼어 내고(_cut_ends — 끝은 파일
    끝까지 읽었을 때만), 48 kHz 가 아니면 resample_poly 로 맞추고(_to_rate), 그때마다 **한 줄** 남긴다. 로그에는 label 만 — 외부 폴더의 파일
    이름은 고객 정보를 담을 수 있다. max_s 를 주면 처음 그만큼만 읽는다(한 시간짜리 현장 녹음을 통째로 메모리에 올리지 않게)."""
    import soundfile as sf
    with sf.SoundFile(str(path)) as f:
        if str(f.subtype).upper() in _COARSE:
            raise RuntimeError(f"8-bit audio ({f.subtype}) is too coarse to judge - use a 16 or 24-bit recording")
        sr = int(f.samplerate)
        want = -1 if max_s is None else max(1, int(math.ceil(float(max_s) * sr)))
        data = f.read(frames=want, dtype="float32", always_2d=True)
        at_end = want < 0 or data.shape[0] < want or f.read(frames=1, dtype="float32", always_2d=True).shape[0] == 0
    if data.ndim != 2 or data.shape[0] == 0 or data.shape[1] == 0:
        raise RuntimeError("empty audio")
    x = np.ascontiguousarray(data[:, 0], dtype=np.float32)
    if not np.all(np.isfinite(x)):
        raise RuntimeError("audio contains NaN/Inf")
    x = _cut_ends(x, sr, label, at_end)
    if sr != C.SR:
        x = _to_rate(x, sr)
        print(f"[audio] {label}: resampled {sr} -> {C.SR} Hz")
    if max_s is not None:
        x = np.ascontiguousarray(x[:int(round(float(max_s) * C.SR))])
    return x, sr


def load_audio(path, label: str = "file", max_s: float = None) -> np.ndarray:
    """read_audio 의 소리만(doctor · 테스트가 쓴다)."""
    return read_audio(path, label, max_s)[0]


class FileSource(threading.Thread):
    """파일(이미 해독한 배열) → ring, 실시간 페이싱. 파일 하나 = 녹음 하나.

    페이싱은 sleep 누적이 아니라 **절대 시각 기준**이다 — sleep 오차가 쌓이면 서버가 실시간보다 느려져
    화면이 재생하는 소리와 서서히 벌어진다.

    - 만들면 **닫힌 채**로 기다린다(입력을 고르는 것과 듣기 시작은 다른 일이다). begin() 이 첫 sample 부터 흘리고,
      gate(False) 가 멈춘다. 파일에는 '지금'이 없다 — 멈춰 있는 동안 읽기를 이어 가면 소리 · 화면 · 판정이 어긋난다.
    - ring 에 쓰는 일과 커서를 바꾸는 일은 같은 lock(_cv) 안에서 한다. 그래서 begin() 이 돌려준 자리(start_abs)가 정확히
      파일의 첫 sample 이고, gate(False) 가 돌아온 뒤에는 한 블록도 더 써지지 않는다(멈춘 자리 = ring.write_idx).
    - 끝나면(end_abs) 죽지 않고 무음을 계속 쓴다 — 파이프라인이 끝을 알아채고 멈출 때까지 화면이 끊기지 않게."""

    def __init__(self, ring: RingBuffer, data, on_error=None, kind="file", sid=None, label=None, url=None,
                 pace: float = None):
        super().__init__(daemon=True, name="file-source")
        self.data = np.ascontiguousarray(data, dtype=np.float32).reshape(-1)
        if len(self.data) == 0:
            raise RuntimeError("empty audio")
        self.ring = ring
        self.pace = float(C.FILE_PACE if pace is None else pace)
        self.on_error = on_error
        self.src_kind = kind                    # "example" | "library" | "file"
        self.sid = sid                          # 화면 메뉴의 id (경로 아님)
        self.label = label or (str(sid) if sid is not None else "file")
        self.url = url                          # 페이지가 같은 소리를 재생할 주소(/src/…)
        self.finished = threading.Event()       # 마지막 진짜 sample 까지 흘렸다(뒤는 무음)
        self.start_abs = None                   # 이번 재생의 첫 sample 이 놓인 ring 절대 위치(begin 이 정한다)
        # 파일의 마지막 진짜 sample 바로 뒤의 ring 절대 위치. 끝나기 전에는 None. 무음 블록보다 **먼저** 박는다 —
        # 파이프라인이 녹음을 여기서 끊어 뒤의 무음을 모터 소리로 재지 않게 한다(짧은 파일 끝의 무음이 'in' 을
        # 'out' · 보류로 뒤집은 적이 있다).
        self.end_abs = None
        self.eof = threading.Event()            # 이 소스가 ring 에 더는 쓰지 않는다(스레드가 끝났다)
        self.stop_flag = threading.Event()
        self._cv = threading.Condition()
        self._open = False
        self._rebase = True                     # 막 열렸다 — 페이싱 기준 시각을 다시 잡는다
        self._i = 0                             # 다음에 쓸 파일 sample
        self.gen = None                         # 이 소스가 ring 에 쓰는 세대(start 가 정한다)

    def start(self):
        self.gen = self.ring.claim()
        super().start()

    def run(self):
        n, B = len(self.data), C.FILE_BLOCK
        dt = B / C.SR / max(self.pace, 1e-3)
        zeros = np.zeros(B, np.float32)
        due = 0.0
        try:
            while True:
                with self._cv:
                    while not (self._open or self.stop_flag.is_set()):
                        self._cv.wait()
                    if self.stop_flag.is_set():
                        return
                    now = time.perf_counter()
                    if self._rebase or now - due > 1.0:
                        # 닫혀 있던 시간(또는 노트북이 잠든 시간)을 몰아 쓰지 않는다
                        self._rebase = False
                        due = now
                    i = self._i
                    if i < n:
                        blk = self.data[i:i + B]
                        self.ring.write(blk, self.gen)
                        self._i = i + len(blk)
                        if self._i >= n:
                            # 이 스레드만 ring 에 쓰므로 지금 write_idx = 마지막 진짜 sample 바로 뒤
                            self.end_abs = int(self.ring.write_idx)
                            self.finished.set()
                    else:
                        self.ring.write(zeros, self.gen)
                due += dt
                time.sleep(max(0.0, due - time.perf_counter()))
        except Exception as e:                  # crash-proof: 소스 죽음 → 상위 통지(이미 다른 입력으로 바뀌었으면 그쪽 일이 아니다)
            if self.on_error and self.gen == self.ring.gen:
                self.on_error(f"file source failed: {e}")
        finally:
            self.eof.set()

    def begin(self) -> int:
        """첫 sample 부터 새로 흘린다 → 그 sample 이 놓일 ring 절대 위치."""
        with self._cv:
            self._i = 0
            self.finished.clear()
            self.end_abs = None
            self.start_abs = int(self.ring.write_idx)
            self._open = self._rebase = True
            self._cv.notify_all()
            return self.start_abs

    def gate(self, run: bool):
        """읽기를 멈추거나(False) 그 자리에서 잇는다(True). 파일 소스에만 있다 — 마이크는 못 멈춘다."""
        with self._cv:
            self._rebase = self._rebase or (run and not self._open)
            self._open = bool(run)
            self._cv.notify_all()

    def stop(self):
        with self._cv:
            self.stop_flag.set()                # 닫혀 있어도 스레드가 빠져나오게
            self._cv.notify_all()

    def info(self):
        return {"kind": "file", "name": self.label, "src": self.src_kind, "id": self.sid,
                "label": self.label, "url": self.url, "sr": C.SR, "channels": 1,
                "ended": self.finished.is_set(), "pos_s": self.pos_s, "dur_s": self.dur_s}

    @property
    def pos_s(self) -> float:
        return round(min(self._i, len(self.data)) / C.SR, 3)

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
        self.gen = None                         # 이 마이크가 ring 에 쓰는 세대(start 가 정한다)
        self._stopped = False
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
        if self.gen != self.ring.gen:           # 이미 다른 입력으로 바뀌었는데 이 장치가 아직 닫히지 않았다 — 소리도 오류도 남기지 않는다
            return
        if status and status.input_overflow:
            if self.on_error:
                # blocksize=0 에서 overflow = 이 버퍼 첫 sample 직전이 버려졌다 → 그 절대 위치를 같이 넘긴다
                # (녹음 구간 안이면 그 녹음만 버리고, 밖이면 아무것도 무효로 하지 않는다)
                self.on_error("input overflow (capture)", self.ring.write_idx)
        self.ring.write(np.ascontiguousarray(indata[:, 0]), self.gen)

    def start(self):
        self.gen = self.ring.claim()
        self.stream.start()

    def stop(self):
        self._stopped = True                    # 닫는 중인 스트림의 상태를 다른 스레드가 묻지 않게
        try:
            self.stream.stop()
        except Exception:
            pass
        finally:                                # stop 이 실패해도 닫는다 — 안 닫힌 장치는 callback 을 계속 부르고 다음 열기를 막는다
            try:
                self.stream.close()
            except Exception:
                pass

    def is_alive(self):
        if self._stopped:
            return False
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
    흐르는데 실시간 값만 영구 정지하는(진단 불가) 상태가 된다.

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
        """live edge 직전으로 k 를 점프. 건너뛴 구간은 포기한다."""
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


# ── level 계기 (상태 줄의 '방 소음보다 N dB') ──────────────────
_A_SOS = {}


def a_weight_sos(sr: int = None):
    """IEC 61672 A-weighting (아날로그 원형 → bilinear), 1 kHz 에서 0 dB. sr 마다 한 번 만든다.
    엔진의 level 체크(app/engine/dsp.a_weight_sos)와 같은 filter 다 — 상태 줄과 엔진이 같은 level 을 말한다."""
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


class LevelMeter:
    """1초 창마다 level(dBFS, full-scale sine = 0 dB) 하나. 방 소음 기준(엔진 noise_info level)과 **같은 가중**으로 잰다 —
    broadband 로 재면 저역 웅 소리 몫만큼(예시 방 +6 dB) 방 소음이 자기보다 크다고 나왔다.

    디지털 무음 10 ms frame 이 하나라도 섞인 창(파일 끝 hold 의 0)은 넣지 않는다 — 반쯤 빈 창이 가짜로 낮은 값을 남기고,
    그 뒤 완전 무음 창은 빠지므로 그 값이 화면에 그대로 멈춰 있었다.
    파이프라인 스레드가 push 하고 다른 스레드(status)가 읽는다 — 기록은 통째로 갈아 끼우는 tuple 이라 lock 이 없다."""

    def __init__(self):
        a = str(getattr(C, "LEVEL_WEIGHTING", "A")).upper() == "A"
        self.sos = a_weight_sos(C.SR) if a else None
        self.hist = ()

    def reset(self):
        self.hist = ()

    def push(self, w) -> None:
        x = np.asarray(w, np.float64)
        fn = max(1, int(round(C.SR * C.METER_FRAME_S)))
        nf = len(x) // fn
        if nf == 0 or np.any(np.abs(x[:nf * fn]).reshape(nf, fn).max(axis=1) < C.SILENT_PEAK):
            return
        if self.sos is not None:
            from scipy.signal import sosfilt
            x = sosfilt(self.sos, x)
        db = float(10 * np.log10(2 * np.mean(x * x) + 1e-20))
        self.hist = (self.hist + (db,))[-int(C.LEVEL_HIST_N):]

    def latest(self):
        h = self.hist
        return h[-1] if h else None

    def floor(self):
        h = self.hist
        return float(np.percentile(h, 20)) if h else None

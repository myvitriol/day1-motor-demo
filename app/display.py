"""Display-only encoders shared by the live stream and the result view (port of the click helpers).

실시간 화면(main.py streamer)과 결과 화면(engine.display)이 **같은 함수**로 파형 · 스펙트로그램을 만든다.
그래야 녹음이 끝나고 결과로 넘어갈 때 색과 격자가 그대로 이어진다.
- 격자: DISP_HOP(10 ms) — 파형 프레임 i 와 스펙트로그램 열 i 의 시작 sample 이 같다(click 과 같은 약속).
- 색 범위: 절대 dBFS 고정(DISP_DB_LO..HI). click 은 줄마다 정상 성분을 뺐지만 모터는 정상 성분이 곧 신호라 빼지 않는다.
"""
import base64
import io
import wave as wavmod

import numpy as np

from . import config as C

_EDGES = np.geomspace(C.DISP_FMIN, C.DISP_FMAX, C.DISP_ROWS + 1)
_FREQS = np.fft.rfftfreq(C.DISP_NFFT, 1 / C.SR)
_WIN = np.hanning(C.DISP_NFFT).astype(np.float32)


def _row_index():
    """각 표시 줄에 들어가는 FFT bin. 비어 있으면 가장 가까운 bin 하나(저역 해상도 부족)."""
    centers = np.sqrt(_EDGES[:-1] * _EDGES[1:])
    idx = []
    for b in range(C.DISP_ROWS):
        m = np.nonzero((_FREQS >= _EDGES[b]) & (_FREQS < _EDGES[b + 1]))[0]
        if m.size == 0:
            m = np.array([int(np.argmin(np.abs(_FREQS - centers[b])))])
        idx.append(m)
    return idx


_ROWS = _row_index()


def spec_rows(seg: np.ndarray, hop: int = None) -> np.ndarray:
    """log-magnitude STFT → [DISP_ROWS, cols] dBFS (row 0 = lowest band)."""
    n = C.DISP_NFFT
    h = C.DISP_HOP if hop is None else int(hop)
    seg = np.asarray(seg, dtype=np.float32)
    cols = max(1, (len(seg) - n) // h + 1)
    if len(seg) < n:
        seg = np.pad(seg, (0, n - len(seg)))
    idx = np.arange(n)[None, :] + h * np.arange(cols)[:, None]
    frames = seg[idx] * _WIN
    mag = np.abs(np.fft.rfft(frames, axis=1)) / (n / 4)     # 사인파 진폭 1 ≈ 0 dBFS 근처가 되게
    img = np.empty((C.DISP_ROWS, cols), np.float32)
    for b, m in enumerate(_ROWS):
        img[b] = mag[:, m].mean(1)
    return 20 * np.log10(img + 1e-9)


def pack_spec(rows: np.ndarray) -> dict:
    """dB grid → uint8 b64 with a fixed range (no frame-to-frame brightness pumping)."""
    u8 = np.clip((rows - C.DISP_DB_LO) / (C.DISP_DB_HI - C.DISP_DB_LO), 0, 1)
    u8 = (u8 * 255).astype(np.uint8)
    return {"b64": base64.b64encode(np.ascontiguousarray(u8).tobytes()).decode(),
            "rows": int(rows.shape[0]), "cols": int(rows.shape[1])}


def env_frames(seg: np.ndarray, nf: int = None) -> list:
    """[[min, max], ...] per DISP_HOP frame — the click stream's waveform encoding."""
    g = C.DISP_HOP
    seg = np.asarray(seg, dtype=np.float32)
    if nf is None:
        nf = len(seg) // g
    nf = max(0, min(nf, len(seg) // g))
    if nf == 0:
        return []
    blk = seg[:nf * g].reshape(nf, g)
    lo, hi = blk.min(1), blk.max(1)
    return [[round(float(a), 4), round(float(b), 4)] for a, b in zip(lo, hi)]


def disp_bundle(audio: np.ndarray, pre_s: float) -> dict:
    """Whole-recording display bundle for the result view (same grid and colours as the live stream)."""
    audio = np.asarray(audio, dtype=np.float32)
    g, n = C.DISP_HOP, C.DISP_NFFT
    nf = max(1, (len(audio) - n) // g + 1) if len(audio) >= n else 1
    spec = pack_spec(spec_rows(audio))
    env = env_frames(audio, nf)
    return {"env": env, "spec": spec["b64"], "cols": spec["cols"], "rows": spec["rows"],
            "hop_s": C.DISP_HOP_S, "t0_col": int(round(pre_s / C.DISP_HOP_S)),
            "f_lo": C.DISP_FMIN, "f_hi": C.DISP_FMAX}


def wav_bytes(seg: np.ndarray, sr: int = None) -> bytes:
    """16-bit mono WAV bytes (playback over HTTP)."""
    pcm = (np.clip(np.asarray(seg, dtype=np.float32), -1, 1) * 32767).astype("<i2")
    bio = io.BytesIO()
    with wavmod.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr or C.SR))
        w.writeframes(pcm.tobytes())
    return bio.getvalue()


def wav_b64(seg: np.ndarray) -> str:
    return base64.b64encode(wav_bytes(seg)).decode()

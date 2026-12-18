"""Pure DSP helpers for the motor engine (numpy / scipy only, no state, no config).

판정 · 설명 계산에 쓰는 순수 함수만 둔다. 숫자 기본값은 전부 호출하는 쪽(config)이 넘긴다.
- 레벨 단위: dBFS, **full-scale sine = 0 dB** (AES17 관례). 대역 power 를 합하면 sine 진폭²이 된다.
- STFT 는 넘겨받은 조각(10초 단위 · 실시간 1초)의 첫 sample 부터 frame 을 자른다 — 단위는 자기 sample 만의 함수다.
"""
import re

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import fft as sfft
from scipy import ndimage, signal

EPS = 1e-20          # power floor before log (digital silence -> -200 dB, never -inf)


# ── 입력 정리 ──────────────────────────────────────────────────
def as_mono(audio) -> np.ndarray:
    """Any array-like -> contiguous float32 mono, NaN/inf replaced by 0 (never raises on shape)."""
    x = np.asarray(audio if audio is not None else [], dtype=np.float32)
    if x.ndim == 2:
        # (n, ch) from soundfile, or (ch, n): average the short axis
        x = x.mean(axis=1) if x.shape[1] <= x.shape[0] else x.mean(axis=0)
    x = np.nan_to_num(x.ravel(), nan=0.0, posinf=0.0, neginf=0.0)
    return np.ascontiguousarray(x, dtype=np.float32)


# ── 레벨 ────────────────────────────────────────────────────────
def level_db(x: np.ndarray) -> float:
    """Broadband level in dBFS (full-scale sine = 0 dB)."""
    if len(x) == 0:
        return float(10 * np.log10(EPS))
    ms = float(np.mean(np.square(x, dtype=np.float64)))
    return float(10 * np.log10(2 * ms + EPS))


def frame_levels_db(x: np.ndarray, frame: int) -> np.ndarray:
    """Non-overlapping frame levels in dBFS (10 ms grid of the level checks)."""
    frame = max(1, int(frame))
    nf = len(x) // frame
    if nf == 0:
        return np.array([level_db(x)], dtype=np.float64)
    blk = x[:nf * frame].reshape(nf, frame).astype(np.float64)
    return 10 * np.log10(2 * np.mean(blk * blk, axis=1) + EPS)


def db(p):
    return 10 * np.log10(np.maximum(p, EPS))


_A_SOS = {}


def a_weight_sos(sr: int):
    """IEC 61672 A-weighting as an SOS filter (analogue prototype -> bilinear), 0 dB at 1 kHz.
    The backend's level meter builds the same filter — the readout and the engine's level checks agree."""
    sr = int(sr)
    if sr not in _A_SOS:
        f1, f2, f3, f4 = 20.598997, 107.65265, 737.86223, 12194.217
        p = [-2 * np.pi * f1] * 2 + [-2 * np.pi * f2, -2 * np.pi * f3] + [-2 * np.pi * f4] * 2
        zd, pd, kd = signal.bilinear_zpk([0, 0, 0, 0], p, (2 * np.pi * f4) ** 2, sr)
        sos = signal.zpk2sos(zd, pd, kd)
        _w, h = signal.sosfreqz(sos, worN=[1000.0], fs=sr)
        sos[0, :3] /= abs(h[0])
        _A_SOS[sr] = sos
    return _A_SOS[sr]


# ── STFT ────────────────────────────────────────────────────────
def hann(n: int) -> np.ndarray:
    return np.hanning(n).astype(np.float32)


def power_scale(win: np.ndarray) -> float:
    """|X|^2 * scale = one-sided power per bin; a full-scale sine sums to 1 over its lobe (0 dB)."""
    return float(4.0 / (len(win) * np.sum(win.astype(np.float64) ** 2)))


def stft(x: np.ndarray, n_fft: int, hop: int, win: np.ndarray) -> np.ndarray:
    """Frames from sample 0, no centring; short input is zero-padded to one frame. complex64 [T, F]."""
    if len(x) < n_fft:
        x = np.pad(x, (0, n_fft - len(x)))
    T = (len(x) - n_fft) // hop + 1
    frames = sliding_window_view(x, n_fft)[::hop][:T]
    return sfft.rfft(frames * win, axis=1)


def frame_centres(n_frames: int, n_fft: int, hop: int, sr: int) -> np.ndarray:
    return (np.arange(n_frames) * hop + n_fft / 2.0) / sr


# ── 대역 표 ────────────────────────────────────────────────────
def band_edges(fmin: float, fmax: float, nb: int) -> np.ndarray:
    return np.geomspace(fmin, fmax, nb + 1)


def band_matrix(freqs: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """[F, nb] 0/1 matrix: P[T, F] @ M = band power. An empty band takes the nearest bin
    (low bands hold one FFT bin at n_fft 4096 — the display STFT has the same fallback)."""
    nb = len(edges) - 1
    M = np.zeros((len(freqs), nb), np.float32)
    centres = np.sqrt(edges[:-1] * edges[1:])
    for b in range(nb):
        m = np.nonzero((freqs >= edges[b]) & (freqs < edges[b + 1]))[0]
        if m.size == 0:
            m = np.array([int(np.argmin(np.abs(freqs - centres[b])))])
        M[m, b] = 1.0
    return M


def a_weight_db(f) -> np.ndarray:
    """IEC 61672-1 A-weighting (dB) at frequency f (Hz)."""
    f = np.asarray(f, dtype=np.float64)
    f2 = f * f
    ra = (12194.0 ** 2 * f2 * f2) / ((f2 + 20.6 ** 2)
                                     * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2))
                                     * (f2 + 12194.0 ** 2))
    return 20 * np.log10(np.maximum(ra, 1e-30)) + 2.0


# ── 중앙값 filter · HPSS ───────────────────────────────────────
def moving_median(a: np.ndarray, k: int, axis: int) -> np.ndarray:
    """Centred running median (odd k, edge padding). np.partition on a window view —
    about 4x faster than ndimage.median_filter for these shapes (measured)."""
    k = int(k) | 1
    if k <= 1:
        return np.array(a, copy=True)
    h = k // 2
    pad = [(0, 0)] * a.ndim
    pad[axis] = (h, h)
    ap = np.pad(a, pad, mode="edge")
    w = sliding_window_view(ap, k, axis=axis)
    return np.partition(w, h, axis=-1)[..., h]


def hpss_masks(S: np.ndarray, t_med: int, f_med: int, power: float = 2.0, margin: float = 1.0):
    """Soft HPSS masks (Fitzgerald): H = median over time, P = median over frequency. S = magnitude [T, F].

    margin > 1 = separation margin (Driedger, Müller & Disch, ISMIR 2014; librosa.decompose.hpss 의
    margin): mask_P = P^p / (P^p + (margin·H)^p). 구조 없는 잡음(H ≈ P)은 어느 쪽에도 크게 안 들어가고
    residual 로 빠진다. margin = 1 이면 원래의 Fitzgerald soft mask 와 같다."""
    H = moving_median(S, t_med, axis=0)
    P = moving_median(S, f_med, axis=1)
    Hp = np.power(H, power, dtype=np.float32)
    Pp = np.power(P, power, dtype=np.float32)
    if margin <= 1.0:
        den = Hp + Pp + np.float32(1e-30)
        return Hp / den, Pp / den
    mb = np.float32(float(margin) ** power)
    return Hp / (Hp + mb * Pp + np.float32(1e-30)), Pp / (Pp + mb * Hp + np.float32(1e-30))


# ── peak 보간 ──────────────────────────────────────────────────
def parabolic(ym1, y0, yp1):
    """Vertex offset (bins, in [-0.5, 0.5]) of the parabola through three points."""
    ym1, y0, yp1 = (np.asarray(v, dtype=np.float64) for v in (ym1, y0, yp1))
    den = ym1 - 2.0 * y0 + yp1
    with np.errstate(divide="ignore", invalid="ignore"):
        d = np.where(np.abs(den) > 1e-12, 0.5 * (ym1 - yp1) / den, 0.0)
    return np.clip(d, -0.5, 0.5)


def robust_std(x) -> float:
    x = np.asarray(x, dtype=np.float64)
    if x.size == 0:
        return float("nan")
    return float(1.4826 * np.median(np.abs(x - np.median(x))))


# ── 필터 · 소리 조작 ──────────────────────────────────────────
def bandpass_sos(lo: float, hi: float, sr: int, order: int = 4):
    nyq = sr / 2.0
    lo = max(1.0, float(lo))
    hi = min(float(hi), nyq * 0.98)
    if hi <= lo * 1.01:
        hi = min(lo * 1.5, nyq * 0.98)
    return signal.butter(order, [lo, hi], btype="bandpass", fs=sr, output="sos")


def bandpass_zero_phase(x: np.ndarray, lo: float, hi: float, sr: int, order: int = 4) -> np.ndarray:
    """4th-order Butterworth band-pass, forward-backward (zero phase)."""
    if len(x) < 32:
        return np.zeros_like(x, dtype=np.float32)
    sos = bandpass_sos(lo, hi, sr, order)
    pad = min(len(x) - 1, 3 * 2 * order * 50)
    return signal.sosfiltfilt(sos, x.astype(np.float64), padlen=pad).astype(np.float32)


def band_gain(x: np.ndarray, sr: int, gain_db: float, band, i_start: int, xfade_n: int,
              taper_hz: float) -> np.ndarray:
    """FFT band gain from sample i_start on (v2: 0 = the whole take), raised-cosine crossfade of xfade_n samples.

    대역 성분(FFT mask, 가장자리는 대역 **안쪽**으로 taper)을 뽑아 (g-1)배를 시간 ramp 로 더한다.
    i_start 앞 sample 은 그대로(bit-exact) 둔다.
    """
    x = np.asarray(x, dtype=np.float32)
    n = len(x)
    i_start = int(np.clip(i_start, 0, n))
    if n == 0 or i_start >= n:
        return x.copy()
    X = np.fft.rfft(x.astype(np.float64))
    f = np.fft.rfftfreq(n, 1.0 / sr)
    lo, hi = float(band[0]), float(band[1])
    tw = max(1e-6, min(float(taper_hz), (hi - lo) / 4.0))
    m = np.zeros_like(f)
    inside = (f >= lo) & (f <= hi)
    m[inside] = 1.0
    up = (f >= lo) & (f < lo + tw)
    m[up] = 0.5 - 0.5 * np.cos(np.pi * (f[up] - lo) / tw)
    dn = (f > hi - tw) & (f <= hi)
    m[dn] = 0.5 - 0.5 * np.cos(np.pi * (hi - f[dn]) / tw)
    comp = np.fft.irfft(X * m, n)
    g = 10.0 ** (float(gain_db) / 20.0) - 1.0
    ramp = np.ones(n - i_start)
    k = min(max(1, int(xfade_n)), n - i_start)
    ramp[:k] = 0.5 - 0.5 * np.cos(np.pi * (np.arange(k) + 0.5) / k)
    y = x.copy()
    y[i_start:] = (x[i_start:].astype(np.float64) + g * comp[i_start:] * ramp).astype(np.float32)
    return y


def fade(x: np.ndarray, n_fade: int) -> np.ndarray:
    """Raised-cosine fade in/out (A/B parts start and stop without a click)."""
    y = np.array(x, dtype=np.float32, copy=True)
    k = min(int(n_fade), len(y) // 2)
    if k > 0:
        r = (0.5 - 0.5 * np.cos(np.pi * (np.arange(k) + 0.5) / k)).astype(np.float32)
        y[:k] *= r
        y[-k:] *= r[::-1]
    return y


# ── 지도 기하 ──────────────────────────────────────────────────
def classical_mds(D: np.ndarray, k: int = 2) -> np.ndarray:
    """Classical (Torgerson) MDS of a distance matrix -> [n, k]. Negative eigenvalues clipped."""
    D = np.asarray(D, dtype=np.float64)
    n = D.shape[0]
    if n <= 1:
        return np.zeros((n, k))
    J = np.eye(n) - 1.0 / n
    B = -0.5 * J @ (D * D) @ J
    B = 0.5 * (B + B.T)
    w, V = np.linalg.eigh(B)
    order = np.argsort(w)[::-1][:k]
    w = np.clip(w[order], 0.0, None)
    X = V[:, order] * np.sqrt(w)[None, :]
    if X.shape[1] < k:
        X = np.pad(X, ((0, 0), (0, k - X.shape[1])))
    return X


def normalise_layout(X: np.ndarray) -> np.ndarray:
    """Centre on the centroid and scale so the farthest point sits on the unit circle."""
    X = np.asarray(X, dtype=np.float64)
    if len(X) == 0:
        return X
    X = X - X.mean(axis=0, keepdims=True)
    r = float(np.sqrt((X * X).sum(axis=1)).max())
    return X / r if r > 1e-12 else X * 0.0


def procrustes_rotation(A: np.ndarray, B: np.ndarray) -> np.ndarray:
    """Orthogonal 2x2 R (reflection allowed) minimising ||A R - B|| (both origin-centred)."""
    M = A.T @ B
    U, _, Vt = np.linalg.svd(M)
    return U @ Vt


def rotation_to(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pure rotation taking direction a onto direction b (one shared point)."""
    ta = np.arctan2(a[1], a[0])
    tb = np.arctan2(b[1], b[0])
    d = tb - ta
    c, s = np.cos(d), np.sin(d)
    return np.array([[c, s], [-s, c]])        # row-vector convention: x @ R


def wrap_deg(d: float) -> float:
    """Wrap to (-180, 180]."""
    d = (float(d) + 180.0) % 360.0 - 180.0
    return 180.0 if d == -180.0 else d


def ang_diff(a: float, b: float) -> float:
    """Signed shortest angle from a to b (degrees)."""
    return wrap_deg(b - a)


# ── 연결 덩어리 ─────────────────────────────────────────────────
_CROSS = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool)


def components_4(mask: np.ndarray):
    """4-neighbour connected components -> (labels, n)."""
    lab, n = ndimage.label(mask, structure=_CROSS)
    return lab, int(n)


# ── 기타 ────────────────────────────────────────────────────────
def natural_key(s):
    """'N2' < 'N10' (labels sorted the way people read them)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s))]

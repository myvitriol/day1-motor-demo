"""Per-segment features of a stretch of audio: frame tables, one-second segment tables, five axes.

흐름:  audio ─► FrameTables (첫 sample 기준 frame 표, 방 소음과 무관)
             ─► SegTable (origin 부터 1초 구간마다의 합)
             ─► L 표 (S × 31: 30대역 + 충격 행) · 5축 구간 값
v2(정속 모터): 모터 시작을 찾지 않고 정렬도 하지 않는다. 10초 단위 하나 = frame_tables(그 10초) →
seg_table(origin 0, 10 구간). 실시간 1초 막대(live)는 같은 함수를 1초에 쓴다(구간 하나).
"""
import math

import numpy as np
from scipy import ndimage, signal

from . import dsp

AXES = ("wobble", "tone", "loud", "sharp", "perc")      # fixed order (ARCH §5)


# ════════════════════════════════════════════════════════════════
# 상수 표 (config 에서 한 번 만든다)
# ════════════════════════════════════════════════════════════════
class Tables:
    """Windows, band matrices, A-weights and candidate grids built once from the config."""

    def __init__(self, C):
        self.C = C
        sr = self.sr = int(C.SR)
        # 판정 특징 표 (n_fft 4096 · hop 1024)
        self.n4, self.h4 = int(C.ENG_NFFT), int(C.ENG_HOP)
        self.w4 = dsp.hann(self.n4)
        self.ps4 = dsp.power_scale(self.w4)
        self.f4 = np.fft.rfftfreq(self.n4, 1.0 / sr)
        self.edges = dsp.band_edges(C.ENG_FMIN, C.ENG_FMAX, C.ENG_NBANDS)
        self.nb = int(C.ENG_NBANDS)
        self.M4 = dsp.band_matrix(self.f4, self.edges)                    # [F, 30]
        aw = 10.0 ** (dsp.a_weight_db(np.maximum(self.f4, 1.0)) / 10.0)
        aw[0] = 0.0
        self.aw4 = aw.astype(np.float32)
        self.aw4_hi = np.where(self.f4 >= C.SHARP_SPLIT_HZ, aw, 0.0).astype(np.float32)
        # 충격 행 (1–12 kHz, 2.5 ms frame)
        self.sos_imp = dsp.bandpass_sos(C.IMPACT_FMIN, C.IMPACT_FMAX, sr, 4)
        self.imp_frame = max(8, int(round(C.IMPACT_FRAME_S * sr)))
        # f0 · 튀는 음 (n_fft 8192 · hop 960)
        self.n8, self.h8 = int(C.F0_NFFT), int(C.F0_HOP)
        self.w8 = dsp.hann(self.n8)
        self.ps8 = dsp.power_scale(self.w8)
        self.df8 = sr / self.n8
        H = int(C.F0_HARMONICS)
        self.k8max = int(min(self.n8 // 2 + 1,
                             math.ceil(C.F0_FMAX * (H + 0.5) / self.df8) + C.F0_WHITEN_BINS))
        nc = int(math.ceil(math.log(C.F0_FMAX / C.F0_FMIN) / math.log(1.0 + C.F0_CAND_STEP))) + 1
        self.f0c = np.geomspace(C.F0_FMIN, C.F0_FMAX, nc)
        hb = np.arange(1, H + 1)[None, :] * self.f0c[:, None] / self.df8           # [NC, H] (fractional bins)
        half = (np.arange(1, H + 1)[None, :] - 0.5) * self.f0c[:, None] / self.df8
        self.hs_i0, self.hs_fr = self._interp_idx(hb)
        self.pen_i0, self.pen_fr = self._interp_idx(half)
        self.hw = (C.F0_HARM_DECAY ** np.arange(H)).astype(np.float32)
        # 정밀 추적 창(±상대 폭, 최소 ±2 bin)
        self.f0_wmax = int(max(2, math.ceil(C.F0_SEARCH_REL * H * C.F0_FMAX / self.df8)))
        # 튀는 음 탐색 범위 · 중심 폭
        F8 = self.n8 // 2 + 1
        self.F8 = F8
        self.tk_lo = max(2, int(math.ceil(C.ENG_FMIN / self.df8)))
        self.tk_hi = min(F8 - 2, int(math.floor(C.ENG_FMAX / self.df8)))
        kk = np.arange(F8)
        self.tone_w = np.maximum(int(C.TONE_MIN_HALF_BINS),
                                 np.rint(kk * C.TONE_HALF_REL)).astype(np.int64)
        self.tone_fl = np.maximum(int(C.TONE_FLANK_BINS), np.rint(kk * C.TONE_FLANK_REL)).astype(np.int64)
        # 탁탁 (n_fft 512 · hop 128, 1 kHz 이상)
        self.n5, self.h5 = int(C.PERC_NFFT), int(C.PERC_HOP)
        self.w5 = dsp.hann(self.n5)
        f5 = np.fft.rfftfreq(self.n5, 1.0 / sr)
        sel = np.nonzero((f5 >= C.PERC_FMIN) & (f5 <= C.ENG_FMAX))[0]
        self.k5_lo, self.k5_hi = int(sel[0]), int(sel[-1]) + 1
        # level frame (10 ms)
        self.fl_n = max(1, int(round(C.LEVEL_FRAME_S * sr)))

    def _interp_idx(self, pos):
        """Linear-interpolation indices for fractional bin positions (exact harmonic places)."""
        i0 = np.clip(np.floor(pos).astype(np.int64), 0, self.k8max - 2)
        fr = np.clip(pos - i0, 0.0, 1.0).astype(np.float32)
        return i0, fr

    # 이 대역들이 비어 있지 않은지(시작 검사용)
    def empty_bands(self):
        return [b for b in range(self.nb) if not self.M4[:, b].any()]


# ════════════════════════════════════════════════════════════════
# frame 표 (녹음당 한 번)
# ════════════════════════════════════════════════════════════════
class FrameTables:
    """Noise-independent per-frame features of one stretch of audio (a 10 s window, or the live second)."""
    __slots__ = ("n", "dur_s", "peak", "clip_runs", "fl_db",
                 "c4", "pb", "pa", "pah",
                 "ci", "pimp",
                 "c8", "p8", "hs", "f0", "tk", "tp",
                 "c5", "eh", "ep", "key")

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


def clip_mask(x: np.ndarray, C) -> np.ndarray:
    """True where a sample of x is clipped: |x| >= C.CHECK_CLIP_LEVEL, or, when every sample of x lies on an 8-bit scale,
    at an end of that scale - each side by its own end: 8 bits hold -1 … 127/128, so a recording that clips on the positive
    side stays one step below 1, and one that reaches -127/128 has not clipped."""
    x = np.asarray(x, dtype=np.float32)
    if x.size:
        y = x * np.float32(128.0)
        if np.array_equal(y, np.rint(y)):
            return (y >= np.float32(127.0)) | (y <= np.float32(-128.0))
    return np.abs(x) >= np.float32(C.CHECK_CLIP_LEVEL)


def clip_runs(m: np.ndarray, run: int) -> int:
    """Number of places where the clip mask m (clip_mask) holds for at least `run` consecutive samples."""
    m = np.asarray(m, dtype=bool)
    if not m.any():
        return 0
    d = np.diff(np.concatenate(([0], m.view(np.int8), [0])))
    starts = np.nonzero(d == 1)[0]
    ends = np.nonzero(d == -1)[0]
    return int(np.count_nonzero((ends - starts) >= int(run)))


def _f0_track(M: np.ndarray, T: Tables, C, use_hpss: bool):
    """Per-frame harmonic-sum contrast (max / median over candidates) [T] and refined f0 [T] (nan = none).

    지속음 쪽 spectrum(HPSS) → whitening → log 간격 후보의 harmonic sum(1–4배, 반배음 감점)으로
    굵은 f0 → 배음 peak 를 parabolic 보간해 f0 를 세밀하게(높은 배음일수록 상대 정밀도가 좋다).
    """
    Mh = M
    if use_hpss and M.shape[0] >= 3:
        mh, _ = dsp.hpss_masks(M, C.F0_HPSS_TIME_MED, C.F0_HPSS_FREQ_MED, 2.0)
        Mh = M * mh
    env = ndimage.uniform_filter1d(Mh, size=int(C.F0_WHITEN_BINS), axis=1, mode="nearest")
    W = Mh / (env + np.float32(1e-12))                                    # [T, k8max]
    # W 를 배음 자리(분수 bin)에서 선형 보간해 읽는다 — ±1 bin 최대를 쓰면 촘촘한 배음열에서
    # 아무 후보나 배음에 걸려 대비가 무너진다(실측: 대비 2.2 → 보간 뒤 다시 잰다).
    hit = W[:, T.hs_i0] * (1 - T.hs_fr) + W[:, T.hs_i0 + 1] * T.hs_fr       # [T, NC, H]
    pen = W[:, T.pen_i0] * (1 - T.pen_fr) + W[:, T.pen_i0 + 1] * T.pen_fr
    hs_plain = hit.sum(axis=2)                                            # [T, NC]
    hs_pen = (hit * T.hw).sum(axis=2) - (pen * T.hw).sum(axis=2)
    contrast = hs_plain.max(axis=1) / np.maximum(np.median(hs_plain, axis=1), 1e-9)
    ci = np.argmax(hs_pen, axis=1)
    f0c = T.f0c[ci]                                                       # coarse f0 per frame
    # 정밀 추적: 배음 h 마다 h·f0 근처 ±max(2, rel) bin 에서 최대 → parabolic
    nT = M.shape[0]
    H = int(C.F0_HARMONICS)
    wmax = T.f0_wmax
    offs = np.arange(-wmax, wmax + 1)
    hh = np.arange(1, H + 1)
    centre = f0c[:, None] * hh[None, :] / T.df8                           # [T, H] (bins)
    halfw = np.maximum(2.0, np.ceil(C.F0_SEARCH_REL * centre))           # [T, H]
    idx = np.rint(centre)[:, :, None].astype(np.int64) + offs[None, None, :]
    inwin = np.abs(offs)[None, None, :] <= halfw[:, :, None]
    idx = np.clip(idx, 1, M.shape[1] - 2)
    logm = np.log(Mh + np.float32(1e-12))
    rows = np.arange(nT)[:, None, None]
    vals = np.where(inwin, logm[rows, idx], -np.inf)
    j = np.argmax(vals, axis=2)                                           # [T, H]
    kbest = np.take_along_axis(idx, j[:, :, None], axis=2)[:, :, 0]
    r2 = np.arange(nT)[:, None]
    d = dsp.parabolic(logm[r2, kbest - 1], logm[r2, kbest], logm[r2, kbest + 1])
    fh = (kbest + d) * T.df8 / hh[None, :]                                 # f0 estimate per harmonic
    wpk = np.maximum(W[r2, np.clip(kbest, 0, W.shape[1] - 1)] - 1.0, 0.0) * hh[None, :]
    wsum = wpk.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        f0 = np.where(wsum > 1e-9, (fh * wpk).sum(axis=1) / np.maximum(wsum, 1e-9), np.nan)
    return contrast.astype(np.float32), f0.astype(np.float64)


def _tone_candidates(P: np.ndarray, T: Tables, C):
    """Per frame the TONE_TOPK local maxima (by a cheap local-mean proxy) and their prominence in dB:
    10·log10(centre power / (flank PSD × centre width)), centre ±max(2, rel) bins, flank PSD = mean."""
    nT, F = P.shape
    lo, hi = T.tk_lo, T.tk_hi
    fl = int(C.TONE_FLANK_BINS)
    loc = P[:, lo:hi]
    lm = (loc > P[:, lo - 1:hi - 1]) & (loc >= P[:, lo + 1:hi + 1])
    lmean = ndimage.uniform_filter1d(P, size=2 * fl + 1, axis=1, mode="nearest")[:, lo:hi]
    proxy = np.where(lm, loc / (lmean + 1e-30), 0.0)
    K = int(min(C.TONE_TOPK, proxy.shape[1]))
    sel = np.argpartition(-proxy, K - 1, axis=1)[:, :K]
    ok = np.take_along_axis(proxy, sel, axis=1) > 1.0
    kb = sel + lo                                                          # [T, K] absolute bins
    w = T.tone_w[kb]
    cs = np.concatenate([np.zeros((nT, 1), np.float64), np.cumsum(P, axis=1, dtype=np.float64)], axis=1)
    r = np.arange(nT)[:, None]
    a = np.clip(kb - w, 0, F)
    b = np.clip(kb + w + 1, 0, F)
    centre = cs[r, b] - cs[r, a]
    # 양옆 PSD = 중심 밖 1 bin 띄고 양쪽 flank 의 평균 power(bin 당). flank 폭 = max(fl bin, 주파수의 ±rel).
    # 평균이라 촘촘한 배음열은 이웃 배음이 flank 에 들어가 덜 튀고, 홀로 선 음은 더 튄다.
    flw = T.tone_fl[kb]                                                    # [T, K]
    a1 = np.clip(kb - w - 1 - flw, 0, F)
    b1 = np.clip(kb - w - 1, 0, F)
    a2 = np.clip(kb + w + 2, 0, F)
    b2 = np.clip(kb + w + 2 + flw, 0, F)
    fsum = (cs[r, b1] - cs[r, a1]) + (cs[r, b2] - cs[r, a2])
    fcnt = np.maximum((b1 - a1) + (b2 - a2), 1)
    fmean = fsum / fcnt
    with np.errstate(divide="ignore", invalid="ignore"):
        prom = 10.0 * np.log10(np.maximum(centre, 1e-30) / (np.maximum(fmean, 1e-30) * (2 * w + 1)))
    prom = np.where(ok, prom, np.nan)
    return kb.astype(np.int32), prom.astype(np.float32)


def frame_tables(x: np.ndarray, T: Tables, C, use_hpss: bool = True) -> FrameTables:
    """All per-frame features of one stretch of audio. x = float32 mono at C.SR."""
    ft = FrameTables()
    sr = T.sr
    ft.n = int(len(x))
    ft.dur_s = ft.n / sr
    ft.peak = float(np.max(np.abs(x))) if len(x) else 0.0
    ft.clip_runs = clip_runs(clip_mask(x, C), C.CHECK_CLIP_RUN)
    ft.fl_db = level_frames(x, T, C)
    # 1) 판정 표 STFT 4096/1024 — 대역 power · A-weighted
    X4 = dsp.stft(x, T.n4, T.h4, T.w4)
    P4 = (X4.real ** 2 + X4.imag ** 2) * np.float32(T.ps4)
    ft.c4 = dsp.frame_centres(P4.shape[0], T.n4, T.h4, sr)
    ft.pb = P4 @ T.M4
    ft.pa = P4 @ T.aw4
    ft.pah = P4 @ T.aw4_hi
    # 2) 충격 행: 1–12 kHz power 의 2.5 ms frame
    y = signal.sosfilt(T.sos_imp, x.astype(np.float64)) if len(x) > 32 else np.zeros(len(x))
    nf = len(y) // T.imp_frame
    if nf >= 1:
        blk = y[:nf * T.imp_frame].reshape(nf, T.imp_frame)
        ft.pimp = np.mean(blk * blk, axis=1)
    else:
        ft.pimp = np.zeros(1)
        nf = 1
    ft.ci = (np.arange(nf) * T.imp_frame + T.imp_frame / 2.0) / sr
    # 3) f0 · 튀는 음 STFT 8192/960
    X8 = dsp.stft(x, T.n8, T.h8, T.w8)
    P8 = (X8.real ** 2 + X8.imag ** 2) * np.float32(T.ps8)
    ft.c8 = dsp.frame_centres(P8.shape[0], T.n8, T.h8, sr)
    ft.p8 = P8                                        # power spectra of the f0 frames (used once, then dropped with ft)
    M8 = np.sqrt(P8[:, :T.k8max])
    ft.hs, ft.f0 = _f0_track(M8, T, C, use_hpss)
    ft.tk, ft.tp = _tone_candidates(P8, T, C)
    # 4) 탁탁: STFT 512/128, 1 kHz 이상, HPSS(시간 7 · 주파수 17, soft mask power 2, margin PERC_MARGIN)
    X5 = dsp.stft(x, T.n5, T.h5, T.w5)
    S5 = np.abs(X5[:, T.k5_lo:T.k5_hi]).astype(np.float32)
    ft.c5 = dsp.frame_centres(S5.shape[0], T.n5, T.h5, sr)
    if S5.shape[0] >= 3:
        # margin HPSS: 고르게 깔린 잡음(쉭 소리)은 percussive 로 세지 않는다 — margin 없는 soft mask 는
        # 그 절반을 percussive 로 넣어서 쉭 소리가 '탁탁' 을 올렸다(합성 예시 seed 11개 실측). 비율의
        # 분모는 전체 power(harmonic + percussive + residual)이므로 eh 는 '탁탁이 아닌 나머지' 다.
        _mh, mp = dsp.hpss_masks(S5, C.PERC_TIME_MED, C.PERC_FREQ_MED, 2.0, C.PERC_MARGIN)
        ft.ep = np.sum((mp * S5) ** 2, axis=1, dtype=np.float64)
        ft.eh = np.maximum(np.sum(S5.astype(np.float64) ** 2, axis=1) - ft.ep, 0.0)
    else:
        ft.eh = np.sum(S5 ** 2, axis=1, dtype=np.float64)
        ft.ep = np.zeros(S5.shape[0])
    ft.key = None
    return ft


# ════════════════════════════════════════════════════════════════
# level frame
# ════════════════════════════════════════════════════════════════
def level_frames(x: np.ndarray, T: Tables, C) -> np.ndarray:
    """10 ms frame levels (dBFS) for the quiet check, the level steadiness check and 'level over room
    noise' — A-weighted by default.

    방 소음은 저역 웅 소리 · 우르릉이 broadband level 을 차지해서, A-weighted 로 방보다 20 dB 큰 모터도
    broadband 로는 +6–9 dB 뿐이다(v1 합성 예시 실측). 그래서 level 은 A 가중으로 잰다(config LEVEL_WEIGHTING)."""
    if str(getattr(C, "LEVEL_WEIGHTING", "A")).upper() == "A" and len(x) > 32:
        y = signal.sosfilt(dsp.a_weight_sos(T.sr), x.astype(np.float64))
        return dsp.frame_levels_db(y, T.fl_n)
    return dsp.frame_levels_db(x, T.fl_n)


# ════════════════════════════════════════════════════════════════
# 구간 표 (origin 부터 1초씩)
# ════════════════════════════════════════════════════════════════
def n_segments(ft: FrameTables, origin_s: float, seg_s: float) -> int:
    """Whole segments after the origin; an origin before the first sample does not add a segment."""
    return max(0, int(math.floor((ft.dur_s - max(origin_s, 0.0)) / seg_s + 1e-9)))


def _seg_ids(centres: np.ndarray, origin: float, nseg: int, seg_s: float) -> np.ndarray:
    """Segment id per frame by its centre time (-1 = outside)."""
    k = np.floor((centres - origin) / seg_s).astype(np.int64)
    k[(k < 0) | (k >= nseg)] = -1
    return k


class SegTable:
    """Per-segment sums of one stretch of audio from one origin."""
    __slots__ = ("origin", "nseg", "pb", "imp", "pa", "pah", "eh", "ep", "wob", "wob_ok",
                 "tone", "tone_hz", "ep_frames", "ep_seg")


def fold_octave(ratio):
    """ratio -> ratio / 2^round(log2(ratio)): a tracker that locked onto the neighbouring octave for some
    frames is not a speed change. Works on arrays; non-positive / non-finite values come back as nan."""
    r = np.asarray(ratio, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        k = np.round(np.log2(r))
        out = r / np.power(2.0, k)
    return np.where(np.isfinite(out) & (r > 0), out, np.nan)


def _wobble_segment(f0: np.ndarray, contrast: np.ndarray, C):
    """One segment -> (wobble %, ok): robust spread of f0 around its own straight line, in percent.

    v2(정속): 속도 계단을 잘라 내지 않는다(계단이 없다 — v1 의 자르기는 큰 흔들림 자체를 '계단'으로 보고
    버렸다). 대신 frame 마다의 f0 를 구간 중앙값의 octave 로 접는다 — 추적기가 몇 frame 동안 옆 octave 를
    잡은 것은 흔들림이 아니다. 느린 변화(구간 안의 직선)는 빼고 남은 것의 robust std 를 낸다."""
    if contrast.size == 0 or float(np.median(contrast)) < C.F0_MIN_CONTRAST:
        return float("nan"), False
    n = len(f0)
    good = np.isfinite(f0) & (f0 > 0)
    need = max(4, int(C.F0_MIN_STABLE_FRAC * n))
    if good.sum() < need:
        return float("nan"), False
    med = float(np.median(f0[good]))
    if not med > 0:
        return float("nan"), False
    y = fold_octave(f0[good] / med)
    t = np.nonzero(good)[0].astype(np.float64)
    ok = np.isfinite(y)
    if ok.sum() < need:
        return float("nan"), False
    y, t = y[ok], t[ok]
    p = np.polyfit(t - t.mean(), y, 1)
    r = y - np.polyval(p, t - t.mean())
    return dsp.robust_std(r) * 100.0, True


def _tone_segment(tk: np.ndarray, tp: np.ndarray, df: float, C):
    """One segment -> (max prominence of persistent peaks in dB, its Hz). 0 dB / None when nothing persists."""
    n = tk.shape[0]
    if n == 0:
        return 0.0, None
    ok = np.isfinite(tp) & (tp >= C.TONE_MIN_DB)
    if not ok.any():
        return 0.0, None
    kmax = int(tk.max()) + 3
    pres = np.zeros((n, kmax), bool)
    r, c = np.nonzero(ok)
    kb = tk[r, c]
    for dlt in (-1, 0, 1):
        pres[r, np.clip(kb + dlt, 0, kmax - 1)] = True
    cnt = pres.sum(axis=0)
    pers = cnt >= max(1, int(math.ceil(C.TONE_PERSIST * n)))
    if not pers.any():
        return 0.0, None
    d = np.diff(np.concatenate(([0], pers.view(np.int8), [0])))
    best, best_hz = 0.0, None
    tpo = np.where(ok, tp, -np.inf)
    for a, b in zip(np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]):
        m = (tk >= a) & (tk < b) & ok
        if not m.any():
            continue
        per_frame = np.where(m, tpo, -np.inf).max(axis=1)
        have = np.isfinite(per_frame)
        if have.sum() < max(1, int(math.ceil(C.TONE_PERSIST * n))):
            continue
        v = float(np.median(per_frame[have]))
        if v > best:
            best = v
            best_hz = float(np.median(tk[m])) * df
    return best, best_hz


def seg_table(ft: FrameTables, origin_s: float, T: Tables, C, nseg: int = None) -> SegTable:
    """Per-segment sums: `nseg` one-second segments from `origin_s` (a 10 s window: origin 0, nseg 10)."""
    seg_s = float(C.ENG_SEG_S)
    origin_s = max(0.0, float(origin_s))
    if nseg is None:
        nseg = n_segments(ft, origin_s, seg_s)
    st = SegTable()
    st.origin = origin_s
    st.nseg = nseg
    S = max(nseg, 0)
    # 판정 표 4096 frame
    k4 = _seg_ids(ft.c4, origin_s, S, seg_s)
    m4 = k4 >= 0
    cnt4 = np.maximum(np.bincount(k4[m4], minlength=S)[:S], 1).astype(np.float64)
    st.pb = np.zeros((S, ft.pb.shape[1]))
    if S:
        np.add.at(st.pb, k4[m4], ft.pb[m4])
    st.pb /= cnt4[:, None] if S else 1.0
    st.pa = np.bincount(k4[m4], weights=ft.pa[m4], minlength=S)[:S] / cnt4
    st.pah = np.bincount(k4[m4], weights=ft.pah[m4], minlength=S)[:S] / cnt4
    # 충격 행: 구간마다 crest = 10·log10(p99 / median)
    ki = _seg_ids(ft.ci, origin_s, S, seg_s)
    st.imp = np.zeros(S)
    for s in range(S):
        v = ft.pimp[ki == s]
        if v.size >= 4:
            med = float(np.median(v))
            st.imp[s] = 10 * math.log10(max(float(np.percentile(v, C.IMPACT_PCT)), 1e-30) / max(med, 1e-30)) \
                if med > 1e-30 else 0.0
    # 탁탁
    k5 = _seg_ids(ft.c5, origin_s, S, seg_s)
    m5 = k5 >= 0
    st.eh = np.bincount(k5[m5], weights=ft.eh[m5], minlength=S)[:S]
    st.ep = np.bincount(k5[m5], weights=ft.ep[m5], minlength=S)[:S]
    st.ep_frames = ft.ep
    st.ep_seg = k5
    # 회전 흔들림 · 튀는 음 (8192 frame)
    k8 = _seg_ids(ft.c8, origin_s, S, seg_s)
    st.wob = np.full(S, np.nan)
    st.wob_ok = np.zeros(S, bool)
    st.tone = np.zeros(S)
    st.tone_hz = np.full(S, np.nan)
    df = T.df8
    for s in range(S):
        m = k8 == s
        if not m.any():
            continue
        w, ok = _wobble_segment(ft.f0[m], ft.hs[m], C)
        st.wob[s], st.wob_ok[s] = w, ok
        v, hz = _tone_segment(ft.tk[m], ft.tp[m], df, C)
        st.tone[s] = v
        st.tone_hz[s] = hz if hz is not None else np.nan
    return st


def l_table(st: SegTable, pn: np.ndarray) -> np.ndarray:
    """(S × 31): 30 band levels with the room-noise floor added (10·log10(P + P_N)) + the impact row."""
    L = dsp.db(st.pb + pn[None, :])
    return np.concatenate([L, st.imp[:, None]], axis=1)


# ════════════════════════════════════════════════════════════════
# 5축
# ════════════════════════════════════════════════════════════════
def axis_segments(st: SegTable, pa_noise: float, C) -> dict:
    """Per-segment raw values of the five axes (np arrays, nan = not measurable)."""
    pa = np.maximum(st.pa, 1e-30)
    if pa_noise is not None and pa_noise > 0:
        sub = np.maximum(pa - pa_noise, pa * 10 ** (-C.LOUD_SUB_MAX_DB / 10.0))
    else:
        sub = pa
    with np.errstate(divide="ignore", invalid="ignore"):
        perc = np.where(st.eh + st.ep > 0, 100.0 * st.ep / np.maximum(st.eh + st.ep, 1e-30), np.nan)
    return {
        "wobble": np.where(st.wob_ok, st.wob, np.nan),
        "tone": st.tone.astype(np.float64),
        "loud": dsp.db(sub),
        "sharp": dsp.db(np.maximum(st.pah, 1e-30) / pa),
        "perc": perc,
    }


def rep_hz(st: SegTable, S: int, T: Tables, C):
    """Most distinct repetition of the percussive envelope (Hz) over the S segments, or None."""
    m = (st.ep_seg >= 0) & (st.ep_seg < S)
    e = st.ep_frames[m]
    if e.size < 64:
        return None
    e = e - e.mean()
    spec = np.abs(np.fft.rfft(e * np.hanning(len(e))))
    fr = np.fft.rfftfreq(len(e), T.h5 / T.sr)
    sel = np.nonzero((fr >= C.PERC_REP_FMIN) & (fr <= C.PERC_REP_FMAX))[0]
    if sel.size < 5:
        return None
    sp = spec[sel]
    i = int(np.argmax(sp))
    med = float(np.median(sp))
    if med <= 0 or float(sp[i]) / med < C.PERC_REP_MIN_RATIO:
        return None
    k = sel[i]
    if 1 <= k < len(spec) - 1:
        d = float(dsp.parabolic(np.log(spec[k - 1] + 1e-30), np.log(spec[k] + 1e-30), np.log(spec[k + 1] + 1e-30)))
    else:
        d = 0.0
    return float((k + d) * (fr[1] - fr[0]))

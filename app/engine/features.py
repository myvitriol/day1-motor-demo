"""Per-recording features: frame tables (computed once per recording), t0, segment tables, five axes, checks.

흐름:  audio ─► FrameTables (녹음 첫 sample 기준 frame 표, 방 소음 · t0 와 무관 → 녹음 id 로 cache)
             ─► find_t0 (방 소음 level 기준)  ─► SegTable (t0 + 미세 정렬 이동 뒤 1초 구간 합)
             ─► L 표 (S × 31: 30대역 + 충격 행) · 5축 구간 값 · 요약값
frame 표를 t0 와 떼어 둔 이유: 미세 정렬이 기준 정상에 따라 바뀌어도 STFT 를 다시 돌리지 않는다.
"""
import math
import warnings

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
        Mc = np.zeros((len(self.f4), len(C.ALIGN_BANDS)), np.float32)    # 정렬용 굵은 4대역
        for j, (lo, hi) in enumerate(C.ALIGN_BANDS):
            m = (self.f4 >= lo) & (self.f4 < hi)
            if not m.any():
                m[int(np.argmin(np.abs(self.f4 - math.sqrt(lo * hi))))] = True
            Mc[m, j] = 1.0
        self.Mc = Mc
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
        # t0 frame
        self.fl_n = max(1, int(round(C.T0_FRAME_S * sr)))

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
    """Noise-independent per-frame features of one recording (cached by recording id)."""
    __slots__ = ("n", "dur_s", "peak", "clip_runs", "fl_db",
                 "c4", "pb", "pa", "pah", "pc4",
                 "ci", "pimp",
                 "c8", "hs", "f0", "tk", "tp",
                 "c5", "eh", "ep", "key")

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


def clip_runs(x: np.ndarray, level: float, run: int) -> int:
    """Number of places where |x| >= level for at least `run` consecutive samples."""
    m = np.abs(x) >= level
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
    """All per-frame features of one recording. x = float32 mono at C.SR."""
    ft = FrameTables()
    sr = T.sr
    ft.n = int(len(x))
    ft.dur_s = ft.n / sr
    ft.peak = float(np.max(np.abs(x))) if len(x) else 0.0
    ft.clip_runs = clip_runs(x, C.CHECK_CLIP_LEVEL, C.CHECK_CLIP_RUN)
    ft.fl_db = t0_levels(x, T, C)
    # 1) 판정 표 STFT 4096/1024 — 대역 power · A-weighted · 정렬용 4대역
    X4 = dsp.stft(x, T.n4, T.h4, T.w4)
    P4 = (X4.real ** 2 + X4.imag ** 2) * np.float32(T.ps4)
    ft.c4 = dsp.frame_centres(P4.shape[0], T.n4, T.h4, sr)
    ft.pb = P4 @ T.M4
    ft.pa = P4 @ T.aw4
    ft.pah = P4 @ T.aw4_hi
    ft.pc4 = P4 @ T.Mc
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
# t0 · 녹음 체크
# ════════════════════════════════════════════════════════════════
def t0_levels(x: np.ndarray, T: Tables, C) -> np.ndarray:
    """10 ms frame levels for t0, the quiet check and 'level over room noise' — A-weighted by default.

    방 소음은 저역 웅 소리 · 우르릉이 broadband level 을 차지해서, A-weighted 로 방보다 20 dB 큰 모터도
    broadband 로는 +6–9 dB 뿐이다(합성 예시 실측: broadband 로는 t0 를 자주 놓치고 'head' 로 떨어졌다).
    capture trigger 와 같은 가중을 쓴다(config T0_WEIGHTING = TRIG_WEIGHTING)."""
    if str(getattr(C, "T0_WEIGHTING", "A")).upper() == "A" and len(x) > 32:
        y = signal.sosfilt(dsp.a_weight_sos(T.sr), x.astype(np.float64))
        return dsp.frame_levels_db(y, T.fl_n)
    return dsp.frame_levels_db(x, T.fl_n)


def find_t0(fl_db: np.ndarray, frame_s: float, pre_s: float, noise_db, C):
    """Motor start inside a recording -> (t0_s, mode, ref_db).

    pre-roll 안에서 방 소음 +T0_QUIET_DB 미만이 T0_QUIET_S 이상 이어진 뒤, 처음으로 +T0_ON_DB 를
    T0_ON_S 이상 넘는 frame. 조용한 머리가 없으면 t0 = 0, mode = "head".
    방 소음을 아직 안 쟀으면 pre-roll 의 낮은 백분위 level 을 기준으로 쓴다(ref_db 로 돌려준다).
    capture trigger(app/trigger.py)와 같은 숫자를 쓴다 — 두 구현이 어긋나면 모든 구간이 밀린다.
    """
    nf = len(fl_db)
    nq = max(1, int(math.ceil(C.T0_QUIET_S / frame_s)))
    non = max(1, int(math.ceil(C.T0_ON_S / frame_s)))
    npre = int(max(0.0, pre_s) / frame_s)
    ref = noise_db
    measured = ref is not None
    if ref is None:
        if npre >= nq:
            ref = float(np.percentile(fl_db[:npre], C.T0_NOISE_PCT))
        else:
            return 0.0, "head", None
    ref = float(ref)
    limit = min(nf, int((max(0.0, pre_s) + C.T0_SEARCH_EXTRA_S) / frame_s) + non)
    quiet = fl_db[:limit] < ref + C.T0_QUIET_DB
    over = fl_db[:limit] > ref + C.T0_ON_DB
    run = 0
    armed = False
    orun = 0
    for i in range(limit):
        if not armed:
            run = run + 1 if quiet[i] else 0
            if run >= nq:
                armed = True
            continue
        if over[i]:
            orun += 1
            if orun >= non:
                return (i - non + 1) * frame_s, "quiet", ref
        else:
            orun = 0
    # 방 소음을 안 잰 채로 조용한 머리도 못 찾았으면 pre-roll 추정은 모터 소리일 수 있다 → 기준 없음
    return 0.0, "head", (ref if measured else None)


def check_flags(ft: FrameTables, t0_s: float, mode: str, ref_db, nseg: int, frame_s: float, C) -> list:
    """Recording checks (ENGINE §8): silent · clip · short · quiet. A failed check never stops the computation."""
    if ft.peak < C.CHECK_SILENT:
        return ["silent"]
    flags = []
    if ft.clip_runs >= C.CHECK_CLIP_COUNT:
        flags.append("clip")
    if nseg < C.ENG_MIN_SEGS:
        flags.append("short")
    if ref_db is not None:
        i0 = int(t0_s / frame_s)
        motor = ft.fl_db[i0:] if i0 < len(ft.fl_db) else ft.fl_db[-1:]
        if float(np.median(motor)) - float(ref_db) < C.CHECK_QUIET_DB:
            flags.append("quiet")
    return flags


# ════════════════════════════════════════════════════════════════
# 구간 표 (t0 + 이동 뒤 1초씩)
# ════════════════════════════════════════════════════════════════
def n_segments(ft: FrameTables, origin_s: float, seg_s: float) -> int:
    """Whole segments after the origin; an origin before the first sample does not add a segment."""
    return max(0, int(math.floor((ft.dur_s - max(origin_s, 0.0)) / seg_s + 1e-9)))


def _seg_ids(centres: np.ndarray, origin: float, nseg: int, seg_s: float, start: float = None) -> np.ndarray:
    """Segment id per frame (-1 = outside). Segment 1 runs from `start` (t0) to origin + seg_s: the start
    sound always stays in segment 1, the fine-alignment shift moves only the later boundaries."""
    k = np.floor((centres - origin) / seg_s).astype(np.int64)
    if start is not None:
        k[(centres >= start) & (centres < origin + seg_s)] = 0
        k[centres < start] = -1
    k[(k < 0) | (k >= nseg)] = -1
    return k


class SegTable:
    """Per-segment sums of one recording at one origin (t0 + shift)."""
    __slots__ = ("origin", "nseg", "pb", "imp", "pa", "pah", "eh", "ep", "wob", "wob_ok",
                 "tone", "tone_hz", "ep_frames", "ep_seg")


def _wobble_segment(f0: np.ndarray, contrast: np.ndarray, C):
    """One segment -> (wobble %, ok). Step transitions (f0 moving > F0_STEP_JUMP inside a short window)
    are cut out, every stable run is detrended on its own (sweep · acceleration removed)."""
    if contrast.size == 0 or float(np.median(contrast)) < C.F0_MIN_CONTRAST:
        return float("nan"), False
    n = len(f0)
    good = np.isfinite(f0) & (f0 > 0)
    if good.sum() < max(4, int(C.F0_MIN_STABLE_FRAC * n)):
        return float("nan"), False
    wj = int(C.F0_JUMP_WIN) | 1
    trans = ~good
    if n >= wj:
        rr = np.where(good, f0, np.nan)
        win = np.lib.stride_tricks.sliding_window_view(rr, wj)
        with warnings.catch_warnings(), np.errstate(all="ignore"):
            warnings.simplefilter("ignore", RuntimeWarning)       # all-NaN windows are expected
            mx = np.nanmax(win, axis=1)
            mn = np.nanmin(win, axis=1)
            md = np.nanmedian(win, axis=1)
            rel = (mx - mn) / md
        jump = np.nonzero(np.nan_to_num(rel, nan=0.0) > C.F0_STEP_JUMP)[0]
        for s in jump:
            trans[s:s + wj] = True
    stable = good & ~trans
    if stable.sum() < max(4, int(C.F0_MIN_STABLE_FRAC * n)):
        return float("nan"), False
    res = []
    d = np.diff(np.concatenate(([0], stable.view(np.int8), [0])))
    for a, b in zip(np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]):
        if b - a < int(C.F0_MIN_RUN):
            continue
        y = f0[a:b]
        t = np.arange(b - a, dtype=np.float64)
        p = np.polyfit(t, y, 1)
        res.append((y - np.polyval(p, t)) / max(float(np.median(y)), 1e-9))
    if not res:
        return float("nan"), False
    r = np.concatenate(res)
    if r.size < max(4, int(C.F0_MIN_STABLE_FRAC * n)):
        return float("nan"), False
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


def seg_table(ft: FrameTables, origin_s: float, T: Tables, C, nseg: int = None, start_s: float = None) -> SegTable:
    """Per-segment sums at `origin_s` (t0 + alignment shift); segment 1 starts at `start_s` (t0) when given."""
    seg_s = float(C.ENG_SEG_S)
    origin_s = float(origin_s)
    if start_s is not None:
        start_s = float(np.clip(start_s, 0.0, origin_s + seg_s * 0.9))
    else:
        origin_s = max(0.0, origin_s)
    if nseg is None:
        nseg = n_segments(ft, origin_s, seg_s)
    st = SegTable()
    st.origin = origin_s
    st.nseg = nseg
    S = max(nseg, 0)
    # 판정 표 4096 frame
    k4 = _seg_ids(ft.c4, origin_s, S, seg_s, start_s)
    m4 = k4 >= 0
    cnt4 = np.maximum(np.bincount(k4[m4], minlength=S)[:S], 1).astype(np.float64)
    st.pb = np.zeros((S, ft.pb.shape[1]))
    if S:
        np.add.at(st.pb, k4[m4], ft.pb[m4])
    st.pb /= cnt4[:, None] if S else 1.0
    st.pa = np.bincount(k4[m4], weights=ft.pa[m4], minlength=S)[:S] / cnt4
    st.pah = np.bincount(k4[m4], weights=ft.pah[m4], minlength=S)[:S] / cnt4
    # 충격 행: 구간마다 crest = 10·log10(p99 / median)
    ki = _seg_ids(ft.ci, origin_s, S, seg_s, start_s)
    st.imp = np.zeros(S)
    for s in range(S):
        v = ft.pimp[ki == s]
        if v.size >= 4:
            med = float(np.median(v))
            st.imp[s] = 10 * math.log10(max(float(np.percentile(v, C.IMPACT_PCT)), 1e-30) / max(med, 1e-30)) \
                if med > 1e-30 else 0.0
    # 탁탁
    k5 = _seg_ids(ft.c5, origin_s, S, seg_s, start_s)
    m5 = k5 >= 0
    st.eh = np.bincount(k5[m5], weights=ft.eh[m5], minlength=S)[:S]
    st.ep = np.bincount(k5[m5], weights=ft.ep[m5], minlength=S)[:S]
    st.ep_frames = ft.ep
    st.ep_seg = k5
    # 회전 흔들림 · 튀는 음 (8192 frame)
    k8 = _seg_ids(ft.c8, origin_s, S, seg_s, start_s)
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


def summarise(seg_vals: dict, S: int) -> dict:
    """Recording summary = median over the first S (common) segments; 탁탁 drops segment 1 (start)."""
    out = {}
    for k in AXES:
        v = np.asarray(seg_vals[k][:S], dtype=np.float64)
        if k == "perc" and v.size > 1:
            v = v[1:]
        v = v[np.isfinite(v)]
        out[k] = float(np.median(v)) if v.size else None
    return out


def tone_hz(st: SegTable, seg_vals: dict, S: int):
    """Frequency of the most prominent persistent tone over the common segments."""
    v = np.asarray(seg_vals["tone"][:S], dtype=np.float64)
    hz = st.tone_hz[:S]
    good = np.isfinite(hz)
    if not good.any():
        return None
    i = int(np.argmax(np.where(good, v, -np.inf)))
    return float(hz[i])


def rep_hz(st: SegTable, S: int, T: Tables, C):
    """Most distinct repetition of the percussive envelope (Hz) over segments 2..S, or None."""
    m = (st.ep_seg >= 1) & (st.ep_seg < S)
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


# ════════════════════════════════════════════════════════════════
# 정렬 envelope
# ════════════════════════════════════════════════════════════════
def envelope50(ft: FrameTables, pn_coarse: np.ndarray, C) -> np.ndarray:
    """Absolute-time 4-band level envelope on the ALIGN_ENV_S grid -> [M, 4] dB."""
    step = float(C.ALIGN_ENV_S)
    M = max(1, int(math.floor(ft.dur_s / step)))
    k = np.floor(ft.c4 / step).astype(np.int64)
    m = (k >= 0) & (k < M)
    cnt = np.bincount(k[m], minlength=M)[:M].astype(np.float64)
    out = np.zeros((M, ft.pc4.shape[1]))
    np.add.at(out, k[m], ft.pc4[m])
    have = cnt > 0
    out[have] /= cnt[have, None]
    if (~have).any() and have.any():                          # 빈 칸은 이웃 값으로
        idx = np.arange(M)
        for j in range(out.shape[1]):
            out[~have, j] = np.interp(idx[~have], idx[have], out[have, j])
    return dsp.db(out + pn_coarse[None, :])

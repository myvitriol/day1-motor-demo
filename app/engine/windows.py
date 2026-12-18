"""One 10 s window = a function of its own samples (spec §17.2): features, checks, memory + disk cache.

    x (480 000 samples) ─► frame_tables ─► seg_table(origin 0, 10 one-second segments) ─► Win   (방 소음과 무관 → cache)
    Win + 방 소음 ─► WinFeat: band-61 (30대역 median · 30대역 IQR · 충격 crest median) · 5축 값 · 체크

- 실시간(window())과 사후(finish() · analyse() · apply())가 같은 함수를 같은 sample 에 쓴다 → 같은 숫자.
- cache: 메모리(sha → Win, LRU) + 디스크 `.cache/win/<sha 앞 2자>/<sha>_<sig>.npz`.
  sha = sha1(float32 sample — 특징 · embedding 이 실제로 읽는 값), sig = 엔진 판 + 단위 특징에 들어가는 config 값의 hash.
  파일 안에도 sha 를 같이 적어 두고 읽을 때 맞춰 본다(다른 단위의 파일이 그 이름으로 놓여 있어도 쓰지 않는다).
  디스크에는 방 소음과 무관한 값(구간 합 · 체크 재료 · embedding)만 둔다 — 방 소음 바닥은 읽을 때 더한다. 그래서
  방 소음을 다시 재도 cache 가 그대로 쓰인다(spec 의 'noise-floor key' 가 필요 없다).
- 깨진 cache 파일은 버리고 다시 계산한다.
- 같은 소리는 '소리 조각 번호'로 알아본다(audio_ids): 자르는 자리를 sample 값 자체가 정하므로, 한 원본에서 시작점을
  얼마를 옮겨 잘라 낸 파일이든 겹치는 부분의 조각 번호가 같다. 2.5초 격자에 맞을 필요가 없다. 조각마다 그 단위에서 차지하는
  시간을 같이 둔다 — 녹음끼리 '같은 소리인가'는 조각 수가 아니라 함께 가진 시간으로 정한다.
"""
import hashlib
import os
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np
from scipy import ndimage, sparse

from . import dsp
from .features import AXES, axis_segments, clip_mask, fold_octave, frame_tables, l_table, rep_hz, seg_table

WIN_FLAGS = ("silent", "clip", "quiet", "unsteady")       # window check codes (priority order for a take's hold)

# config values the cached numbers depend on (a change makes a new cache signature)
FEATURE_KEYS = (
    "SR", "ANA_WIN_S", "ENG_NFFT", "ENG_HOP", "ENG_FMIN", "ENG_FMAX", "ENG_NBANDS", "ENG_SEG_S",
    "IMPACT_FMIN", "IMPACT_FMAX", "IMPACT_FRAME_S", "IMPACT_PCT", "LEVEL_FRAME_S", "LEVEL_WEIGHTING",
    "CHECK_CLIP_LEVEL", "CHECK_CLIP_RUN", "CHECK_SILENT", "STEADY_F0_REL", "STEADY_LINE_MIN", "STEADY_LINE_MARGIN",
    "F0_NFFT", "F0_HOP", "F0_FMIN", "F0_FMAX", "F0_HARMONICS", "F0_MIN_CONTRAST", "F0_CAND_STEP", "F0_HARM_DECAY",
    "F0_SEARCH_REL", "F0_WHITEN_BINS", "F0_HPSS_TIME_MED", "F0_HPSS_FREQ_MED", "F0_MIN_STABLE_FRAC",
    "TONE_MIN_HALF_BINS", "TONE_PERSIST", "TONE_HALF_REL", "TONE_FLANK_BINS", "TONE_FLANK_REL", "TONE_TOPK",
    "TONE_MIN_DB", "SHARP_SPLIT_HZ", "PERC_FMIN", "PERC_NFFT", "PERC_HOP", "PERC_TIME_MED", "PERC_FREQ_MED",
    "PERC_MARGIN", "PERC_REP_FMIN", "PERC_REP_FMAX", "PERC_REP_MIN_RATIO",
)
_VEC = ("imp", "pa", "pah", "eh", "ep", "wob", "tone", "tone_hz")          # per-segment vectors, stored after pb
_SCALAR = ("peak", "clip_runs", "lvl_db", "lvl_med", "lvl_first", "lvl_last", "clip_frac", "drop_s", "drop_frac", "zero_frac",
           "ac_db", "f0_med", "speed_rel", "rep_hz", "lead_s", "drop_s_rest", "drop_frac_rest")
_N_FINITE = 11                                                           # the first 11 scalars are always finite


def win_n(C) -> int:
    return int(round(float(C.ANA_WIN_S) * int(C.SR)))


def hop_n(C) -> int:
    return int(round(float(C.ANA_HOP_S) * int(C.SR)))


def n_seg(C) -> int:
    return int(round(float(C.ANA_WIN_S) / float(C.ENG_SEG_S)))


def block_every(C) -> int:
    """Windows 0, k, 2k, … share no audio (k = window / hop)."""
    return int(round(float(C.ANA_WIN_S) / float(C.ANA_HOP_S)))


def n_windows(n_samples: int, C) -> int:
    w = win_n(C)
    return 0 if n_samples < w else (int(n_samples) - w) // hop_n(C) + 1


def n_blocks(n_samples: int, C) -> int:
    return int(n_samples) // win_n(C)


def sha_of(x: np.ndarray) -> str:
    """sha1 of the float32 samples — exactly what the features and the embedding read (two sounds that differ by less
    than one 16-bit step are different sounds: one may touch the clip level and the other not)."""
    return hashlib.sha1(np.ascontiguousarray(x, dtype="<f4").tobytes()).hexdigest()


# ════════════════════════════════════════════════════════════════
# 같은 소리 알아보기 (소리 조각 번호)
# ════════════════════════════════════════════════════════════════
_CUT_EVERY = 4800                  # a cut about every 4800 samples (0.1 s at 48 kHz): 2.5 s of shared sound hold ~25 pieces
_CUT_MIN = 64                      # shorter pieces are too short to prove anything
_LOOP_STEPS, _LOOP_IDS = 64, 64     # a sound without cut points: up to 64 of its stretches of 64 steps stand for it (step = one value
#                                    and how long it stays: one sample in ordinary sound, many in a square wave)
_STILL, _STILL_TOL = 240, 2e-5     # 5 ms (at 48 kHz) or longer of samples that differ by less than this (one 16-bit step is 3e-5)
#                                    hold one constant value
_TREAD_REACH, _TREAD_RISE = 4, 16.0  # a flat stretch is a tread of the wave when, a quarter of its length to either side, the
#                                    signal stays within 16 steps of its scale of the stretch's value (measured: treads of
#                                    quiet 16- and 24-bit motor recordings at most 9 and 14, holes in sound of -50 dBFS
#                                    and louder at least 56)
_LOUD_STEPS = 64.0                 # sound that moves more than this many steps (RMS, 16 bit: -54 dBFS) has no treads: around a
#                                    flat stretch it means a hole, however softly the sound fades into it
_FLOOR_STEPS = 4.0                 # a stretch that stays within this many steps of zero (16 bit: -78 dBFS) is a hole too when the
#                                    sound around it is that loud: digital silence with dither, a dropout down to the noise of the input
_FLOOR_SMOOTH = 0.5                # ... unless its samples follow each other (correlation of neighbours at or above this, around their
#                                    mean): that is the wave itself, turned down (a level that swings down to almost nothing and up
#                                    again). Dither and the noise of an input do not follow from one sample to the next (TPDF: 0)
_AROUND_MIN, _AROUND_MAX = 960, 24000   # the sound around a stretch is measured over 4 x its length to either side, 20-500 ms
_LONG_PIECE = 8 * _CUT_EVERY       # a piece of sound this long has no cut point inside (about 1 in 3000 in ordinary sound): what it
#                                    holds is a loop or a tone, known by its loop ids, not by one hash that includes its random ends
SAME_SOUND = 2 * 48000             # samples in common (two seconds) from which two RECORDINGS hold the same sound. Less (a start
#                                    beep, the same short intro in every file) says nothing about whose sound it is
_CUT_MUL = np.array([0x9E3779B1, 0x85EBCA77, 0xC2B2AE3D, 0x27D4EB2F, 0x165667B1, 0xFD7046C5, 0xB55A4F09, 0x8DA6B343],
                    dtype=np.uint32)
_LOOP_MUL = np.uint64(0x9E3779B97F4A7C15)


def _run_edges(m: np.ndarray) -> tuple:
    """(starts, ends) of the runs of True in m (end = one past the last)."""
    d = np.diff(np.concatenate(([0], np.asarray(m, dtype=bool).view(np.int8), [0])))
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def still(x: np.ndarray, n: int = _STILL) -> np.ndarray:
    """True for every sample of a stretch of n samples (5 ms at 48 kHz) or more whose values stay within _STILL_TOL of each
    other (digital silence, a stuck input with a DC offset, full scale, the flat top of a slow quantized wave), found sample by
    sample with its exact length: where it begins does not matter."""
    x = np.asarray(x, dtype=np.float32)
    N, n = x.size, max(1, int(n))
    out = np.zeros(N, dtype=bool)
    if N < n:
        return out
    h = n // 2                                   # the filters look at [i - h, i - h + n): the stretch from s = i - h
    rng = ndimage.maximum_filter1d(x, n, mode="nearest") - ndimage.minimum_filter1d(x, n, mode="nearest")
    ok = np.zeros(N, dtype=np.int32)
    ok[:N - n + 1] = rng[h:N - n + 1 + h] < _STILL_TOL        # samples s … s + n - 1 hold one value
    if not ok.any():
        return out
    c = np.concatenate(([0], np.cumsum(ok)))
    j = np.arange(N)
    return (c[j + 1] - c[np.maximum(j - n + 1, 0)]) > 0     # some such stretch covers sample j


def scale_step(x: np.ndarray):
    """Step of the scale the samples of x lie on: one step of 8, 16 or 24 bit, the coarsest that fits (a 16-bit recording
    kept in a 24-bit file is 16-bit), None when x lies on none of them (float data: an MP3, a file brought to 48 kHz)."""
    x = np.asarray(x, dtype=np.float32)
    for bits in (8, 16, 24):
        y = x * np.float32(2.0 ** (bits - 1))
        if np.array_equal(y, np.rint(y)):
            return 2.0 ** -(bits - 1)
    return None


def _around_loud(x: np.ndarray, a: int, z: int, loud: float) -> bool:
    """True when the sound on either side of x[a:z] (4 x its length, 20-500 ms; a side beyond the array is left out)
    moves more than `loud` (RMS around its mean)."""
    L = min(max(4 * (z - a), _AROUND_MIN), _AROUND_MAX)
    sides = [s for s in (x[max(0, a - L):a], x[z:z + L]) if s.size >= 2]
    return bool(sides) and all(float(np.std(s, dtype=np.float64)) > loud for s in sides)


def _hold_edges(x: np.ndarray, n: int = _STILL) -> tuple:
    """(starts, ends) of the stretches where the recording holds one value (see holds). The stretches of still() are cut
    where the value jumps by _STILL_TOL or more (a pulse train is one stretch per flat part, each at its own value).
    A slow wave recorded at a low level is a staircase of steps of its scale (16 bit: 3e-5) whose treads can be 5 ms and
    longer; it walks onto such a value and off it again. A dropout or a stuck input is entered or left by a jump, or the
    sound around it moves a lot. So a stretch stays out as a tread only when the sound around it is quiet (no more than
    _LOUD_STEPS steps u RMS: a wave that moves more than that never stands still for 5 ms, a hole cut into sound of normal
    level stays a hole however softly the sound fades into it) and, _TREAD_REACH-th of its length to either side, the signal
    stays within _TREAD_RISE steps of its value (u = scale_step(x), at least _STILL_TOL: one 16-bit step in a 16-bit
    recording; a pulse train of a few values has a step of its scale far below the jumps between its values). A stretch at
    either end of x counts as entered by a jump: what lies beyond is not known."""
    x = np.asarray(x, dtype=np.float32)
    N = x.size
    m = still(x, n)
    none = np.zeros(0, dtype=np.int64)
    if not m.any():
        return none, none
    u = max(scale_step(x) or 0.0, _STILL_TOL)
    lim, loud = _TREAD_RISE * u, _LOUD_STEPS * u
    jump = np.concatenate(([False], np.abs(np.diff(x.astype(np.float64))) >= _STILL_TOL))                    # x[i] differs from x[i - 1] by the tolerance or more
    first = m & (np.concatenate(([True], ~m[:-1])) | jump)
    last = m & (np.concatenate((~m[1:], [True])) | np.concatenate((jump[1:], [True])))
    starts, ends = np.flatnonzero(first), np.flatnonzero(last) + 1
    keep = np.ones(starts.size, dtype=bool)
    for i, (a, z) in enumerate(zip(starts.tolist(), ends.tolist())):
        if 0 < a and z < N and not _around_loud(x, a, z, loud):
            k = max(1, (z - a) // _TREAD_REACH)
            v = x[a]
            if max(float(np.max(np.abs(x[max(0, a - k):a] - v))), float(np.max(np.abs(x[z:z + k] - v)))) <= lim:
                keep[i] = False
    return starts[keep], ends[keep]


def _smooth(s: np.ndarray) -> bool:
    """True when the samples of s follow each other (neighbour correlation around their mean >= _FLOOR_SMOOTH): a wave."""
    d = np.asarray(s, dtype=np.float64)
    d = d - d.mean()
    e = float(np.dot(d, d))
    return e > 0.0 and float(np.dot(d[:-1], d[1:])) >= _FLOOR_SMOOTH * e


def _floor_edges(x: np.ndarray, n: int = _STILL) -> tuple:
    """(starts, ends) of the stretches of n samples or more that stay within _FLOOR_STEPS steps of zero - or of the mean of x,
    an input with a DC offset - inside sound that moves more than _LOUD_STEPS steps on either side, and whose samples do not
    follow each other: a digital silence with dither (it is not one value, but the sound is gone), a dropout down to the noise
    of the input. Quiet recordings are left alone (the gate is the sound around), and so is the wave of a sound whose level
    swings down to almost nothing and up again (_smooth: a motor recorded close to the floor of its scale)."""
    x = np.asarray(x, dtype=np.float32)
    none = np.zeros(0, dtype=np.int64)
    if x.size < 2:
        return none, none
    u = max(scale_step(x) or 0.0, _STILL_TOL)
    lim = np.float32(_FLOOR_STEPS * u)
    c = np.float32(np.mean(x, dtype=np.float64))
    a0, z0 = _run_edges((np.abs(x) <= lim) | (np.abs(x - c) <= lim))
    long = (z0 - a0) >= max(1, int(n))
    if not long.any():
        return none, none
    a0, z0 = a0[long], z0[long]
    ok = np.array([_around_loud(x, a, z, _LOUD_STEPS * u) and not _smooth(x[a:z]) for a, z in zip(a0.tolist(), z0.tolist())],
                  dtype=bool)
    return a0[ok], z0[ok]


def holds(x: np.ndarray, n: int = _STILL) -> np.ndarray:
    """True where the recording holds nothing for n samples (5 ms at 48 kHz) or more: one value that is not a tread of the
    wave itself (digital silence, a dropout, an input stuck at a value: _hold_edges), or, inside sound of normal level,
    hardly more than zero (dither, the noise of an input: _floor_edges)."""
    starts, ends = _hold_edges(x, n)
    fa, fz = _floor_edges(x, n)
    c = np.zeros(np.asarray(x).size + 1, dtype=np.int64)
    np.add.at(c, np.concatenate([starts, fa]), 1)
    np.add.at(c, np.concatenate([ends, fz]), -1)
    return np.cumsum(c[:-1]) > 0


def hold_runs(x: np.ndarray, sr: int) -> list:
    """[(start, end)] of the stretches of x (sample rate sr) that hold one value (holds() without the near-zero stretches),
    5 ms or longer, one per held value."""
    return [(int(a), int(z)) for a, z in zip(*_hold_edges(x, int(round(0.005 * float(sr)))))]


def _mix(h: np.ndarray) -> np.ndarray:
    h = h ^ (h >> np.uint64(29))
    h = h * _LOOP_MUL
    return h ^ (h >> np.uint64(32))


def _loop_ids(x: np.ndarray, sound: np.ndarray) -> tuple:
    """(ids, samples each stands for) of a sound without cut points (a loop of a few milliseconds, say): a sample of the
    hashes of its stretches of 64 steps. Wherever such a loop is cut, every window holds the same stretches, so the same
    ids come out; two independent noises, or two tones of different pitch, have none in common even when they run through
    the same few sample values. A constant value is one step, however long: it proves nothing.
    An id weighs the time with sound of the first steps of its stretches (sound = samples with sound before each position,
    counting only sound that no piece between two cut points stands for already: a common stretch of ordinary sound counts once).
    The ids kept are those of the largest weight / u (u = the hash as a number in (0, 1]: priority sampling), each
    standing for max(its weight, the next priority): a stretch that fills the window is always kept and stands for its own
    time, and a short sound in front of it (the same 80 ms start in every file) stands for its own few milliseconds - not
    for the whole window."""
    none = np.zeros(0, dtype=np.uint64), np.zeros(0, dtype=np.int64)
    x = x + np.float32(0)                                        # -0 and 0 are one value
    at = np.flatnonzero(x[1:] != x[:-1]) + 1
    if at.size <= _LOOP_STEPS:
        return none
    h = _mix(x[at[:-1]].view("<u4").astype(np.uint64) | (np.diff(at).astype(np.uint64) << np.uint64(32)))
    k = 1                                                        # (the first and the last step are cut short by the window: left out)
    while k < _LOOP_STEPS:                                       # hash of 2, 4, … 64 steps in a row
        h = _mix(h[:-k] * _LOOP_MUL + h[k:])
        k *= 2
    first = (sound[at[1:h.size + 1]] - sound[at[:h.size]]).astype(np.float64)
    ids, inv = np.unique(h, return_inverse=True)
    w = np.bincount(np.ravel(inv), weights=first, minlength=ids.size)
    pri = w / ((ids.astype(np.float64) + 1.0) / 2.0 ** 64)
    order = np.argsort(-pri, kind="stable")
    keep = order[:_LOOP_IDS]
    keep = keep[w[keep] > 0]
    if not keep.size:
        return none
    tau = float(pri[order[_LOOP_IDS]]) if ids.size > _LOOP_IDS else 0.0
    t = np.minimum(np.maximum(w[keep], tau), float(sound[-1]))
    return ids[keep], np.floor(t).astype(np.int64)


def audio_ids(x: np.ndarray, sha: str, held=None) -> tuple:
    """Content ids of a window -> (ids: uint64, sorted, unique; n: samples of the window each of them stands for): one per
    piece of sound between two cut points + one for the whole window. A cut point is a place where a hash of 8
    neighbouring samples is small, so the sound itself decides where it is cut (content-defined chunking): two files
    cut from one recording at ANY offset have the pieces of their common part in common. Stretches of one constant value
    give no cut point and do not count as time. A sound with hardly any cut point is known by _loop_ids instead, and so is
    the inside of a piece of _LONG_PIECE or more (a loop of a few milliseconds put into ordinary sound: one hash of the
    whole piece would include its random ends, and the same loop in two files would count as nothing in common).
    held = holds(x) when the caller has it already."""
    x = np.ascontiguousarray(x, dtype="<f4")
    b = x.view("<u4")
    k = _CUT_MUL.size
    time = {int(sha[:16], 16): 1}
    m = b.size - k + 1
    if m > 1:
        h = np.zeros(m, dtype=np.uint32)
        for j in range(k):
            v = b[j:j + m]
            h += (v ^ (v >> np.uint32(13))) * _CUT_MUL[j]
        h ^= h >> np.uint32(15)
        h *= np.uint32(0x2C1B3C6D)
        h ^= h >> np.uint32(16)
        cut = np.nonzero(h < np.uint32((1 << 32) // _CUT_EVERY))[0]
        if cut.size:
            same = np.ones(cut.size, dtype=bool)
            for j in range(1, k):
                same &= b[cut + j] == b[cut]
            cut = cut[~same]
        heard = ~(holds(x) if held is None else held)
        sound = np.concatenate(([0], np.cumsum(heard)))                    # samples with sound before each position
        raw = memoryview(b.tobytes())
        piece = np.zeros(b.size + 1, dtype=np.int64)
        longest = 0
        for a, z in zip(cut[:-1].tolist(), cut[1:].tolist()):
            longest = max(longest, z - a)
            if _CUT_MIN <= z - a < _LONG_PIECE:
                i = int.from_bytes(hashlib.blake2b(raw[4 * a:4 * z], digest_size=8).digest(), "little")
                time[i] = time.get(i, 0) + int(sound[z] - sound[a])
                piece[a] += 1
                piece[z] -= 1
        if 2 * sum(time.values()) < int(sound[-1]) or longest >= _LONG_PIECE:
            left = np.concatenate(([0], np.cumsum(heard & (np.cumsum(piece[:-1]) == 0))))   # sound no piece stands for
            loop, t = _loop_ids(x, left)
            for i, c in zip(loop.tolist(), t.tolist()):
                time[i] = time.get(i, 0) + int(c)
    ids = np.array(sorted(time), dtype=np.uint64)
    return ids, np.array([time[i] for i in ids.tolist()], dtype=np.int64)


def _piece_table(both: list):
    """(row number, column number, number of columns) of every content id in a list of id arrays."""
    u, inv = np.unique(np.concatenate(both), return_inverse=True)
    return np.repeat(np.arange(len(both)), [len(v) for v in both]), np.ravel(inv), len(u)


def shared_pieces(A: list, B: list) -> np.ndarray:
    """[len(A), len(B)] how many pieces of sound (content ids) each pair has in common."""
    na, nb = len(A), len(B)
    if na == 0 or nb == 0:
        return np.zeros((na, nb), dtype=np.int64)
    row, col, n = _piece_table(list(A) + list(B))
    M = sparse.csr_matrix((np.ones(len(row), dtype=np.int64), (row, col)), shape=(na + nb, n))
    return (M[:na] @ M[na:].T).toarray()


def shared_time(A: list, B: list) -> np.ndarray:
    """[len(A), len(B)] samples of sound each pair has in common; A, B = lists of (ids, n) as audio_ids gives them (piece by
    piece the smaller of the two sides: one of them may hold a piece more often)."""
    na, nb = len(A), len(B)
    if na == 0 or nb == 0:
        return np.zeros((na, nb), dtype=np.int64)
    both = list(A) + list(B)
    row, col, n = _piece_table([v[0] for v in both])
    time = np.zeros((na + nb, n), dtype=np.int64)
    time[row, col] = np.concatenate([np.asarray(v[1], dtype=np.int64) for v in both])
    return np.stack([np.minimum(t, time[na:]).sum(axis=1) for t in time[:na]])


def join_ids(parts: list) -> tuple:
    """(ids, n) of several windows together: a piece keeps the longest time it has in one of them."""
    if not parts:
        return np.zeros(0, dtype=np.uint64), np.zeros(0, dtype=np.int64)
    u, inv = np.unique(np.concatenate([p[0] for p in parts]), return_inverse=True)
    n = np.zeros(len(u), dtype=np.int64)
    np.maximum.at(n, np.ravel(inv), np.concatenate([p[1] for p in parts]))
    return u, n


def same_sound(A: list, B: list) -> np.ndarray:
    """[len(A), len(B)] True = the two recordings ((ids, n) of their usable windows) hold the same sound: about two
    seconds or more in common."""
    return shared_time(A, B) >= SAME_SOUND


def overlap_matrix(t, ids: list, win_s: float, take=None) -> np.ndarray:
    """[n, n] True = the two windows share sound: less than a window apart in one take, or pieces in common.
    take = take number per window (None = all from one take)."""
    t = np.asarray(t, dtype=np.float64)
    near = np.abs(t[:, None] - t[None, :]) < float(win_s) - 1e-9
    if take is not None:
        take = np.asarray(take)
        near &= take[:, None] == take[None, :]
    return near | (shared_pieces(ids, ids) > 0)


def pick_apart(ov: np.ndarray, order) -> list:
    """Windows that share no sound, as many as can be found, listed as they stand in `order`. They are picked one after
    the other in that order (inside a take without repeated sound nothing is better: windows 0, 4, 8, …), then once more
    with every other window as the first pick: a stretch that occurs twice can make the first choice a bad one. Two
    windows that share no sound are always found when there are two."""
    order = np.asarray([int(i) for i in order], dtype=np.int64)
    O = np.asarray(ov, dtype=bool)[np.ix_(order, order)]
    best = []
    for s in range(len(order)):
        got, free = [s], ~O[s]
        while free.any():
            i = int(np.argmax(free))
            got.append(i)
            free &= ~O[i]
        if len(got) > len(best):
            best = got
    return [int(i) for i in order[sorted(best)]]


# ════════════════════════════════════════════════════════════════
# 단위 기록 (방 소음과 무관)
# ════════════════════════════════════════════════════════════════
class Win:
    """Noise-independent record of one window: per-segment sums + check material + embedding."""
    __slots__ = ("sha", "ids", "ids_n", "pb", "imp", "pa", "pah", "eh", "ep", "wob", "tone", "tone_hz",
                 "peak", "clip_runs", "clip_frac", "drop_s", "drop_frac", "zero_frac", "ac_db", "lvl_db", "lvl_med", "lvl_first",
                 "lvl_last", "f0_med", "speed_rel", "rep_hz", "lead_s", "drop_s_rest", "drop_frac_rest", "emb", "emb_sig", "_feat",
                 "_unit")

    def __init__(self):
        self.sha = None
        self.ids = None            # content ids of its pieces of sound (audio_ids)
        self.ids_n = None          # samples of the window each of them stands for
        self.emb = None            # raw model output, float32 [E] (None = not computed)
        self.emb_sig = None
        self._feat = None          # WinFeat of the last noise context
        self._unit = None          # L2-normalised float64 embedding (lazy)

    @property
    def wob_ok(self):
        return np.isfinite(self.wob)

    def held(self, known) -> float:
        """Share of this window's sound (by time) whose pieces are in `known`."""
        n = self.ids_n.tolist()
        return sum(t for i, t in zip(self.ids.tolist(), n) if i in known) / max(1, sum(n))

    def unit_emb(self):
        """L2-normalised float64 embedding, or None."""
        if self.emb is None:
            return None
        if self._unit is None:
            v = np.asarray(self.emb, dtype=np.float64)
            nrm = float(np.sqrt(np.dot(v, v)))
            self._unit = v / nrm if nrm > 1e-12 and np.isfinite(nrm) else None
        return self._unit


def _f0_part(f0: np.ndarray, hs: np.ndarray, C) -> float:
    """Rotation-frequency estimate of a stretch of frames (Hz), nan when it is not trackable there."""
    if f0.size == 0 or float(np.median(hs)) < C.F0_MIN_CONTRAST:
        return float("nan")
    good = np.isfinite(f0) & (f0 > 0)
    if good.sum() < max(4, int(C.F0_MIN_STABLE_FRAC * f0.size)):
        return float("nan")
    med = float(np.median(f0[good]))
    y = fold_octave(f0[good] / med) * med
    y = y[np.isfinite(y)]
    return float(np.median(y)) if y.size else float("nan")


def _longest_run(m: np.ndarray) -> int:
    """Longest run of True."""
    if not m.any():
        return 0
    d = np.diff(np.concatenate(([0], m.view(np.int8), [0])))
    return int((np.nonzero(d == -1)[0] - np.nonzero(d == 1)[0]).max())


# 속도가 변했나: 회전 주파수 추정값끼리 견주지 않는다 — 추정은 2배 · 3/2배 · 1/3배로 미끄러져서, 정속으로 도는 공개 데이터
# 펌프의 10초 단위 15 % 를 '변했다'로 불렀다. 대신 spectrum 의 선들이 옆으로 옮겨 갔는지를 본다: 속도가 변하면 선들이 모두 같은
# 비율로 옮겨 가고, 추정이 미끄러진 것이면 제자리에 있다. (2026-12-18, MIMII fan · pump: 정속 1920 단위 중 0.8 %, 가운데에서
# 속도를 0.5–2배로 바꾼 1280 단위 중 99.8 % 가 걸린다.)
# 한계: 전원 웅 소리처럼 제자리에 있는 선이 모터의 선보다 많으면 속도 변화를 못 본다(그때는 보류가 아니라 점수로 드러난다).
# 또렷한 선이 하나뿐인 소리에서 그 선이 옆으로 뛰면 속도가 변한 것으로 본다.
_LINE_LO, _LINE_HI = 80.0, 5000.0  # Hz, where the lines are followed
_LINE_STEP = 0.002                 # grid step in log frequency (0.2 %)
_LINE_MAX = 2.5                    # largest speed ratio looked for, either way
_LINE_STAY = 3                     # grid steps that still count as "the same place"


def _line_curve(P: np.ndarray, T) -> np.ndarray:
    """How far the mean spectrum P stands out of its surroundings (0 … 20 dB) on a log-frequency grid: a change of speed
    moves this curve sideways; broadband sound and wide resonances hardly show in it. Every line counts the same: a line
    is a few bins wide wherever it is, so on this grid a low one covers more steps - the square root of the frequency
    makes up for it (otherwise one 120 Hz hum outweighs twenty harmonics of the motor)."""
    d = dsp.db(P)
    e = np.clip(d - ndimage.median_filter(d, size=25, mode="nearest"), 0.0, 20.0)
    g = np.exp(np.arange(np.log(_LINE_LO), np.log(_LINE_HI), _LINE_STEP))
    return np.interp(g / T.df8, np.arange(e.size), e) * np.sqrt(g / _LINE_LO)


def speed_change(Pa: np.ndarray, Pb: np.ndarray, T, C) -> float:
    """Relative change of the rotation speed between two stretches (mean power spectra Pa -> Pb): the sideways shift at
    which their line curves agree best (correlation over the common range). nan = no lines to follow. A shift beyond
    STEADY_F0_REL is believed only when it fits better than staying in place: harmonics also line up, less well, at
    other ratios."""
    a, b = _line_curve(Pa, T), _line_curve(Pb, T)
    n = a.size
    k = int(round(np.log(_LINE_MAX) / _LINE_STEP))
    lag = np.arange(-k, k + 1)
    xy = np.fft.irfft(np.conj(np.fft.rfft(a, 2 * n)) * np.fft.rfft(b, 2 * n), 2 * n)[lag]      # sum of a[i] b[i + lag]
    i0, i1 = np.maximum(0, -lag), n - np.maximum(0, lag)

    def sums(v, lo, hi):
        s, q = np.concatenate(([0.0], np.cumsum(v))), np.concatenate(([0.0], np.cumsum(v * v)))
        return s[hi] - s[lo], q[hi] - q[lo]

    (sa, qa), (sb, qb) = sums(a, i0, i1), sums(b, i0 + lag, i1 + lag)
    m = (i1 - i0).astype(np.float64)
    va, vb = np.maximum(qa - sa * sa / m, 0.0), np.maximum(qb - sb * sb / m, 0.0)
    den = np.sqrt(va * vb)
    r = np.where(den > 1e-9, (xy - sa * sb / m) / np.maximum(den, 1e-9), 0.0)
    rel = np.exp(lag * _LINE_STEP) - 1.0
    j = int(np.argmax(r))
    if r[j] < float(C.STEADY_LINE_MIN):
        return float("nan")
    if abs(rel[j]) > C.STEADY_F0_REL and r[j] <= r[np.abs(lag) <= _LINE_STAY].max() + float(C.STEADY_LINE_MARGIN):
        j = int(np.argmax(np.where(np.abs(rel) <= C.STEADY_F0_REL, r, -np.inf)))
    return float(rel[j])


def no_sound(x: np.ndarray, C, held=None) -> np.ndarray:
    """True where the recording holds nothing: digital silence, or one constant value for 5 ms or more (an input that is
    stuck, with or without a DC offset) that is not a flat top of the wave itself (holds: a real motor recording turned down
    to -80 dBFS in 16 bit has such treads in every window). A microphone never does that by itself: in 1,100 real recordings
    (3 hours, 16 and 24 bit) the only constant stretches of 5 ms or more were clipped peaks. A signal that sticks to full
    scale is clipped, not silent. held = holds(x) when the caller has it already."""
    return (holds(x) if held is None else held) & ~clip_mask(x, C)


def compute_window(x: np.ndarray, T, C, held=None) -> Win:
    """All noise-independent numbers of one window. x = float32 mono, exactly ANA_WIN_S long (held = holds(x) if known)."""
    S = n_seg(C)
    ft = frame_tables(x, T, C)
    st = seg_table(ft, 0.0, T, C, nseg=S)
    w = Win()
    w.pb = np.asarray(st.pb, dtype=np.float64)
    w.imp = np.asarray(st.imp, dtype=np.float64)
    w.pa = np.asarray(st.pa, dtype=np.float64)
    w.pah = np.asarray(st.pah, dtype=np.float64)
    w.eh = np.asarray(st.eh, dtype=np.float64)
    w.ep = np.asarray(st.ep, dtype=np.float64)
    w.wob = np.where(st.wob_ok, st.wob, np.nan).astype(np.float64)
    w.tone = np.asarray(st.tone, dtype=np.float64)
    w.tone_hz = np.asarray(st.tone_hz, dtype=np.float64)
    r = rep_hz(st, S, T, C)
    w.rep_hz = float(r) if r is not None else float("nan")
    w.peak = float(ft.peak)
    w.clip_runs = float(ft.clip_runs)
    w.clip_frac = float(np.mean(clip_mask(x, C)))
    gone = no_sound(x, C, held)
    w.drop_s = _longest_run(gone) / float(C.SR)
    w.drop_frac = float(np.mean(gone))
    lead = int(np.argmin(gone)) if not gone.all() else gone.size     # the stretch without sound the window begins with
    w.lead_s = lead / float(C.SR)
    rest = gone.copy()
    rest[:lead] = False
    w.drop_s_rest = _longest_run(rest) / float(C.SR)
    w.drop_frac_rest = float(np.mean(rest))
    w.zero_frac = float(np.mean(np.abs(x) < float(C.CHECK_SILENT)))
    w.ac_db = float(10 * np.log10(np.var(x, dtype=np.float64) + dsp.EPS))
    fl = ft.fl_db
    n3 = max(1, len(fl) // 3)
    w.lvl_db = float(10 * np.log10(np.mean(10.0 ** (fl / 10.0)) + dsp.EPS))
    w.lvl_med = float(np.median(fl))
    w.lvl_first = float(np.median(fl[:n3]))
    w.lvl_last = float(np.median(fl[-n3:]))
    third = ft.dur_s / 3.0
    a = ft.c8 < third
    b = ft.c8 >= 2.0 * third
    w.f0_med = _f0_part(ft.f0, ft.hs, C)
    w.speed_rel = speed_change(np.mean(ft.p8[a], axis=0, dtype=np.float64), np.mean(ft.p8[b], axis=0, dtype=np.float64), T, C)
    return w


# ════════════════════════════════════════════════════════════════
# 방 소음을 더한 값 (band-61 · 5축 · 체크)
# ════════════════════════════════════════════════════════════════
class WinFeat:
    """What the scoring reads from a window under one noise context."""
    __slots__ = ("key", "band", "seg", "axes", "flags", "f0_rel", "lvl_delta", "band_delta", "tone_hz")


def steadiness(win: Win):
    """(relative change of the rotation speed between the first and the last third | None = no lines to follow,
    A-level difference last − first in dB)."""
    return (float(win.speed_rel) if np.isfinite(win.speed_rel) else None), float(win.lvl_last - win.lvl_first)


def band_change(L: np.ndarray) -> float:
    """RMS over bands of the level change between the first and the last 3 s of a window (dB)."""
    k = max(1, L.shape[0] * 3 // 10)
    d = np.median(L[-k:], axis=0) - np.median(L[:k], axis=0)
    return float(np.sqrt(np.mean(d * d)))


def window_flags(win: Win, nctx, C, band_delta: float = 0.0, first: bool = False) -> list:
    """Window check (spec §17.10): silent (also when the sound stops for a moment inside, or only the own
    noise of an input nothing is connected to is there) · clip (also a signal that stays at full scale) · quiet · unsteady (speed,
    level or band shape). A flagged window is not used for a reference and does not vote.
    first = the first window of a take: a short stretch without sound it begins with (up to TAKE_LEAD_MAX_S: the start of a
    file decoded from mp3 or aac, an input that opens) is the start of the recording, not a dropout inside it."""
    if win.peak < C.CHECK_SILENT:
        return ["silent"]
    flags = []
    drop_s, drop_frac = win.drop_s, win.drop_frac
    if first and 0.0 < win.lead_s <= float(C.TAKE_LEAD_MAX_S):
        drop_s, drop_frac = win.drop_s_rest, win.drop_frac_rest
    if (drop_s > C.DROP_MAX_S or drop_frac > C.DROP_MAX_FRAC or win.zero_frac > C.ZERO_MAX_FRAC
            or (win.ac_db < C.CHECK_SILENT_DB and not win.clip_runs)):
        flags.append("silent")
    if win.clip_runs >= C.CHECK_CLIP_COUNT or win.clip_frac > C.CHECK_CLIP_FRAC:
        flags.append("clip")
    if nctx.frame_db is not None and win.lvl_med - float(nctx.frame_db) < C.CHECK_QUIET_DB:
        flags.append("quiet")
    f0_rel, dl = steadiness(win)
    if ((f0_rel is not None and abs(f0_rel) > C.STEADY_F0_REL) or abs(dl) > C.STEADY_LEVEL_DB
            or band_delta > C.STEADY_BAND_DB):
        flags.append("unsteady")
    return flags


def derive(win: Win, nctx, T, C) -> WinFeat:
    """band-61, the five axis values and the check of a window under the noise context (memoised on the window)."""
    f = win._feat
    if f is not None and f.key == nctx.key:
        return f
    nb = T.nb
    L = l_table(win, nctx.pn)                                   # [S, nb + 1], room-noise floor summed in
    med = np.median(L[:, :nb], axis=0)
    q75, q25 = np.percentile(L[:, :nb], [75.0, 25.0], axis=0)
    f = WinFeat()
    f.key = nctx.key
    f.band = np.concatenate([med, q75 - q25, [float(np.median(L[:, nb]))]])
    f.seg = axis_segments(win, nctx.pa, C)
    ax = np.full(len(AXES), np.nan)
    for i, k in enumerate(AXES):
        v = np.asarray(f.seg[k], dtype=np.float64)
        v = v[np.isfinite(v)]
        if v.size:
            ax[i] = float(np.median(v))
    f.axes = ax
    f.band_delta = band_change(L[:, :nb])
    f.flags = window_flags(win, nctx, C, f.band_delta)
    f.f0_rel, f.lvl_delta = steadiness(win)
    hz = win.tone_hz
    good = np.isfinite(hz)
    f.tone_hz = float(hz[int(np.argmax(np.where(good, win.tone, -np.inf)))]) if good.any() else None
    win._feat = f
    return f


# ════════════════════════════════════════════════════════════════
# cache (메모리 LRU + 디스크)
# ════════════════════════════════════════════════════════════════
def feature_sig(C) -> str:
    items = [("ENGINE_VERSION", str(getattr(C, "ENGINE_VERSION", "")))]
    items += [(k, repr(getattr(C, k, None))) for k in FEATURE_KEYS]
    return hashlib.sha1(repr(items).encode("utf-8")).hexdigest()[:10]


def _pack(win: Win) -> dict:
    seg = np.concatenate([win.pb] + [np.asarray(getattr(win, k), dtype=np.float64)[:, None] for k in _VEC], axis=1)
    sc = np.array([float(getattr(win, k)) for k in _SCALAR], dtype=np.float64)
    emb = np.asarray(win.emb, dtype=np.float32) if win.emb is not None else np.zeros(0, np.float32)
    return {"seg": seg, "sc": sc, "emb": emb, "emb_sig": np.array(str(win.emb_sig or "")), "sha": np.array(str(win.sha)),
            "ids": np.asarray(win.ids, dtype=np.uint64), "ids_n": np.asarray(win.ids_n, dtype=np.int64)}


def _unpack(d, sha: str, S: int, nb: int) -> Win:
    if str(d["sha"]) != sha:
        raise ValueError("cache entry belongs to another window")
    seg = np.asarray(d["seg"], dtype=np.float64)
    sc = np.asarray(d["sc"], dtype=np.float64)
    emb = np.asarray(d["emb"], dtype=np.float32)
    ids, ids_n = np.asarray(d["ids"]), np.asarray(d["ids_n"])
    if (seg.shape != (S, nb + len(_VEC)) or sc.shape != (len(_SCALAR),) or emb.ndim != 1 or ids.ndim != 1
            or ids.size == 0 or ids.dtype != np.uint64 or ids_n.shape != ids.shape or ids_n.dtype != np.int64):
        raise ValueError("unexpected shapes")
    if not np.isfinite(seg[:, :nb + 5]).all() or not np.isfinite(sc[:_N_FINITE]).all() or not np.isfinite(emb).all():
        raise ValueError("non-finite values")
    w = Win()
    w.sha, w.ids, w.ids_n = sha, ids, ids_n
    w.pb = np.ascontiguousarray(seg[:, :nb])
    for i, k in enumerate(_VEC):
        setattr(w, k, np.ascontiguousarray(seg[:, nb + i]))
    for i, k in enumerate(_SCALAR):
        setattr(w, k, float(sc[i]))
    sig = str(d["emb_sig"])
    if emb.size and sig:
        w.emb, w.emb_sig = emb, sig
    return w


class WinStore:
    """sha -> Win. Memory LRU in front of the disk cache; every failure falls back to computing again."""

    def __init__(self, C, T, log):
        self.C, self.T, self._log = C, T, log
        self.S, self.nb = n_seg(C), int(T.nb)
        self.sig = feature_sig(C)
        self.mem = OrderedDict()
        self.mem_max = int(getattr(C, "WIN_MEM_MAX", 2048))
        self.dir = None
        self.hits = {"mem": 0, "disk": 0, "miss": 0}
        if bool(getattr(C, "CACHE_DISK", True)) and getattr(C, "CACHE_DIR", None) is not None:
            try:
                d = Path(C.CACHE_DIR) / "win"
                d.mkdir(parents=True, exist_ok=True)
                self.dir = d
                self._prune()
            except Exception as e:
                self.dir = None
                self._log(f"WARN window cache folder unusable ({type(e).__name__}: {e}) - running without the disk cache")

    def _path(self, sha: str) -> Path:
        return self.dir / sha[:2] / f"{sha}_{self.sig}.npz"

    def get(self, sha: str):
        w = self.mem.get(sha)
        if w is not None:
            self.mem.move_to_end(sha)
            self.hits["mem"] += 1
            return w
        if self.dir is not None:
            p = self._path(sha)
            if p.is_file():
                try:
                    with np.load(p, allow_pickle=False) as d:
                        w = _unpack(d, sha, self.S, self.nb)
                    self._remember(w)
                    self.hits["disk"] += 1
                    return w
                except Exception:
                    pass                      # corrupt entry: ignored, recomputed and overwritten
        self.hits["miss"] += 1
        return None

    def _remember(self, w: Win):
        self.mem[w.sha] = w
        self.mem.move_to_end(w.sha)
        while len(self.mem) > self.mem_max:
            self.mem.popitem(last=False)

    def put(self, w: Win, disk: bool = True):
        self._remember(w)
        if disk and self.dir is not None:
            p = self._path(w.sha)
            tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp, "wb") as fh:
                    np.savez(fh, **_pack(w))
                os.replace(tmp, p)
            except Exception as e:
                self._log(f"WARN window cache write failed ({type(e).__name__}: {e}) - disk cache switched off")
                self.dir = None
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _prune(self):
        """Keep the folder under CACHE_MAX_MB: oldest files go first (checked once, at engine start)."""
        cap = float(getattr(self.C, "CACHE_MAX_MB", 512)) * 1e6
        files, total = [], 0
        for sub in os.scandir(self.dir):
            if not sub.is_dir():
                continue
            for f in os.scandir(sub.path):
                if f.is_file():
                    st = f.stat()
                    if f.name.endswith(".tmp") and time.time() - st.st_mtime > 3600:
                        os.unlink(f.path)       # left over from a killed run
                        continue
                    files.append((st.st_mtime, st.st_size, f.path))
                    total += st.st_size
        if total <= cap:
            return
        files.sort()
        n = 0
        for _mt, size, path in files:
            if total <= 0.8 * cap:
                break
            try:
                os.unlink(path)
                total -= size
                n += 1
            except OSError:
                pass
        self._log(f"window cache pruned: {n} old files removed (cap {cap / 1e6:.0f} MB)")

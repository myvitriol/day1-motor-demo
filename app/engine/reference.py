"""The APPLIED reference (spec §17.3–§17.8): takes, units of evidence, part distances, nested LOO, the threshold,
axis statistics, the dial proposal and the map of the applied set.

- 증거의 단위: 한 대 기준(scene S) = 그 모터의 겹치지 않는 10초 단위(block), 여러 대 기준(scene M) = 모터.
- 견줄 수 있는 기준 단위(comparable set): 쓸 수 있는 모든 기준 단위 − (a) 같은 소리를 나눠 가진 단위(같은 녹음의
  10초 안쪽, 그리고 같은 원본에서 잘라 낸 파일의 겹치는 부분) − (b) scene M 에서는 자기 모터의 단위.
- 판정 통계량 T = rms(G_emb, G_band) (embedding 이 없으면 G_band). G_p = 가장 가까운 기준 단위까지의 거리 ÷ U_p.
  녹음 하나의 값은 부분마다 단위들의 중앙값을 먼저 잡고 합친다(기준 모터의 값과 같은 순서).
- threshold = 기준 단위들의 nested LOO 값 중 최댓값. nested = 그 단위가 거리 · 척도 · 나눗값 어디에도 들어가지 않는다.
- 바닥: U_p 와 threshold 에 하한이 있다 — 기준이 아주 고르면(같은 소리의 되풀이) 아주 작은 차이가 몇십 배로 보이지 않게.
- 같은 소리는 소리 조각 번호로 알아본다(windows.audio_ids — sample 값이 정한 자리에서 자른 조각의 hash). 시작점을 얼마를
  옮겨 잘랐든 알아보고, 한 녹음 안에서 되풀이된 소리도 한 번만 센다. 단위끼리는 조각이 하나라도 같으면 견주지 않는다.
  녹음끼리는 2초 넘게 같아야 '같은 녹음에서 나온 것'으로 본다(파일마다 같은 시작음이 붙어 있어도 다른 모터로 남게).
  다른 녹음에 이미 다 들어 있는 녹음은 없는 셈 친다 — 소리가 적은 쪽부터 빼므로 원본이 남고 잘라 낸 조각이 빠진다(등록
  순서와 무관). 빠진 녹음의 이름표는 그 소리를 가진 녹음의 모터에 이어 둔다: 같은 녹음이 두 이름으로 들어왔으면 그 두 이름은
  한 모터다. 한계: sample 값이 달라진 사본(재표본화 · 볼륨 조절 · mp3)은 다른 소리로 본다. 두 모터를 이어 붙인 파일을 두
  원본과 함께 넣으면 '원본과 그 조각'과 구별되지 않으므로 이어 붙인 쪽이 남는다(모터를 많게가 아니라 적게 세는 쪽).
- 채점하는 단위도 같은 규칙을 따른다: 기준 단위와 소리를 나눠 가졌으면(기준 녹음을 다시 듣거나 그 조각을 들을 때) 그 기준
  단위를 거리 · 척도 · 나눗값에서 모두 뺀다. 그래서 기준 녹음의 어느 부분을 다시 넣어도 기준 단위의 값(LOO)과 같은 자로 잰다.
- 불량 견본은 기준에 넣지 않는다. 점수만 매기고 자리 제안 · 지도에 쓴다.
- 5축은 설명 층이다: T 에 들어가지 않는다.
"""
import hashlib
import itertools
import math
import warnings

import numpy as np

from . import dsp, scoring
from .features import AXES, _tone_candidates, clip_mask, clip_runs, level_frames
from .windows import (WIN_FLAGS, _longest_run, derive, join_ids, n_blocks, n_windows, no_sound, overlap_matrix, pick_apart,
                      same_sound, shared_pieces, shared_time, window_flags)

HOLD_ORDER = WIN_FLAGS + ("error",)       # window flags by priority (a take's hold names the commonest one)
_SERIAL = itertools.count(1)
_NO = frozenset()


def _nanmedian(v) -> float:
    v = np.asarray(v, dtype=np.float64)
    v = v[np.isfinite(v)]
    return float(np.median(v)) if v.size else float("nan")


def _nanmedian_rows(A: np.ndarray) -> np.ndarray:
    """Column-wise median over the finite values of each column (nan where a column has none)."""
    A = np.asarray(A, dtype=np.float64)
    if A.shape[0] == 0:
        return np.full(A.shape[1], np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmedian(A, axis=0)


# ════════════════════════════════════════════════════════════════
# 방 소음
# ════════════════════════════════════════════════════════════════
class NoiseProfile:
    __slots__ = ("level_db", "frame_db", "pn", "pa", "profile", "peaks", "ok", "flags", "dur_s")

    def info(self) -> dict:
        return {"level_db": scoring.rnd(self.level_db, 1),
                "profile": [scoring.rnd(v, 1) for v in self.profile],
                "peaks": self.peaks,
                "ok": bool(self.ok),
                "flags": list(self.flags),
                "dur_s": scoring.rnd(self.dur_s, 2)}


def noise_profile(x: np.ndarray, T, C) -> NoiseProfile:
    """Room noise (about 10 s) -> band floor P_N[b], level, tonal peaks, ok."""
    npf = NoiseProfile()
    npf.dur_s = len(x) / T.sr
    fl = level_frames(x, T, C)
    npf.frame_db = float(np.median(fl))
    npf.level_db = float(10 * np.log10(np.mean(10.0 ** (fl / 10.0)) + dsp.EPS)) if len(fl) else None
    floor = 10.0 ** (C.ENG_NOISE_FLOOR_DBFS / 10.0)
    X4 = dsp.stft(x, T.n4, T.h4, T.w4)
    P4 = (X4.real ** 2 + X4.imag ** 2) * np.float32(T.ps4)
    pb = np.mean(P4 @ T.M4, axis=0).astype(np.float64)
    npf.pn = np.maximum(pb, floor)
    npf.pa = float(np.mean(P4 @ T.aw4))
    npf.profile = [float(v) for v in dsp.db(pb)]
    # 방 소음의 튀는 음(웅 · 삐 소리): 평균 spectrum 의 prominence
    X8 = dsp.stft(x, T.n8, T.h8, T.w8)
    P8 = np.mean(X8.real ** 2 + X8.imag ** 2, axis=0, dtype=np.float64)[None, :] * T.ps8
    kb, prom = _tone_candidates(P8.astype(np.float32), T, C)
    peaks = []
    for k, p in zip(kb[0], prom[0]):
        if np.isfinite(p) and p >= C.NOISE_PEAK_MIN_DB:
            w = int(T.tone_w[k])
            lvl = float(dsp.db(P8[0, max(0, k - w):k + w + 1].sum()))
            peaks.append((float(p), float(k * T.df8), lvl))
    peaks.sort(key=lambda t: -t[0])
    npf.peaks = [{"hz": round(hz, 1), "db": round(lvl, 1), "prom": round(p, 1)}
                 for p, hz, lvl in sorted(peaks[:int(C.NOISE_PEAK_MAX)], key=lambda t: t[1])]
    flags = []
    gone = no_sound(x, C)
    # 절반 넘게 또는 길게 끊긴 방 소음은 silent. 아주 조용한 것 자체는 잘못이 아니다(gain 을 낮춘 조용한 방은 -90 dBFS 도 된다)
    if not len(x) or float(np.mean(gone)) > 0.5 or _longest_run(gone) > C.NOISE_DROP_MAX_S * T.sr:
        flags.append("silent")
    cm = clip_mask(x, C)
    if (clip_runs(cm, C.CHECK_CLIP_RUN) >= C.CHECK_CLIP_COUNT
            or (len(x) and float(np.mean(cm)) > C.CHECK_CLIP_FRAC)):
        flags.append("clip")
    if npf.dur_s < C.NOISE_MIN_S:
        flags.append("short")
    if len(fl) >= 10 and float(np.percentile(fl, 95) - np.percentile(fl, 5)) > C.NOISE_MAX_SPREAD_DB:
        flags.append("unsteady")
    npf.flags = flags
    npf.ok = not flags
    return npf


class NoiseCtx:
    """What every window needs from the room noise: band floor, A-power, level references, a content key."""

    def __init__(self, npf, C):
        floor = 10.0 ** (C.ENG_NOISE_FLOOR_DBFS / 10.0)
        self.npf = npf
        if npf is not None:
            self.pn = npf.pn
            self.pa = npf.pa
            self.frame_db = npf.frame_db
            self.level_db = npf.level_db
            h = hashlib.sha1(np.ascontiguousarray(npf.pn, dtype=np.float64).tobytes())
            h.update(np.array([npf.pa, npf.frame_db], dtype=np.float64).tobytes())
            self.key = h.hexdigest()[:12]
        else:
            self.pn = np.full(int(C.ENG_NBANDS), floor)
            self.pa = None
            self.frame_db = None
            self.level_db = None
            self.key = "none"


# ════════════════════════════════════════════════════════════════
# 녹음 한 건 (10초 단위들의 묶음)
# ════════════════════════════════════════════════════════════════
class Take:
    """One take with its windows and everything derived under the current noise context."""
    __slots__ = ("id", "label", "role", "meta", "motor", "mkey", "sr_orig", "n", "dur_s", "win_s", "idx", "t", "n_win",
                 "n_block", "wins", "feats", "flags", "ok", "band", "axes", "emb", "bmask", "edim", "imp_hi", "check", "vec",
                 "level_db", "_ids", "_apart", "_top")

    def ids(self) -> tuple:
        """Content ids of the sound in its usable windows, with the time each stands for (windows.join_ids)."""
        if self._ids is None:
            self._ids = join_ids([(w.ids, w.ids_n) for w, ok in zip(self.wins, self.ok) if ok])
        return self._ids

    def apart(self, vote=None) -> list:
        """Positions of usable windows that share no sound: as many as fit (vote = only among these windows)."""
        if vote is None and self._apart is not None:
            return self._apart
        use = np.nonzero(self.ok if vote is None else np.asarray(vote, dtype=bool))[0]
        ov = overlap_matrix(self.t[use], [self.wins[i].ids for i in use], self.win_s)
        out = [int(use[i]) for i in pick_apart(ov, range(len(use)))]
        if vote is None:
            self._apart = out
        return out


def band_mask(sr_orig, T, C) -> np.ndarray:
    """Valid band-61 entries of a take: bands whose centre is above BAND_VALID_REL × its original sample rate
    are invalid (median and IQR entry both); the crest entry is decided by impact_top."""
    nb = int(T.nb)
    ok = np.ones(nb, dtype=bool)
    if sr_orig:
        centres = np.sqrt(T.edges[:-1] * T.edges[1:])
        ok = centres <= float(C.BAND_VALID_REL) * float(sr_orig)
    return np.concatenate([ok, ok, [True]])


def impact_top(sr_orig, C) -> float:
    """Upper end (Hz) of the part of the impact band a recording really holds. The crest is one number for the whole band, so
    it is compared only between recordings for which this end is the same: what rings above it is in one of them only."""
    hi = float(C.IMPACT_FMAX)
    return min(hi, float(C.BAND_VALID_REL) * float(sr_orig)) if sr_orig else hi


def emb_dims(sr_orig, dim: int, C) -> int:
    """How many leading numbers of the embedding a take is compared by. ECHO answers for one slice of the spectrum after
    the other (EMB_PART_HZ wide, EMB_PART_DIM numbers each, the lowest first): for a recording made at a lower sample rate
    only the slices it really holds count - the empty ones above would make the same sound a different one."""
    per, hz = int(getattr(C, "EMB_PART_DIM", 0) or 0), float(getattr(C, "EMB_PART_HZ", 0) or 0)
    if not sr_orig or sr_orig >= int(C.EMB_SR) or per <= 0 or hz <= 0 or dim % per:
        return int(dim)
    return int(min(dim, max(1, int(float(C.EMB_VALID_REL) * float(sr_orig) / hz)) * per))


def unit_rows(X, dim=None) -> np.ndarray:
    """Rows of unit length over their first `dim` numbers (float64)."""
    X = np.asarray(X, dtype=np.float64)
    if dim is None or dim >= X.shape[1]:
        return X                                  # the whole vectors have unit length already (windows.unit_emb)
    X = X[:, :dim]
    return X / np.maximum(np.sqrt(np.einsum("ij,ij->i", X, X)), 1e-12)[:, None]


def take_check(n_samples: int, flags: list, T, C) -> dict:
    """Take check (spec §3 · §17.10 · §20.1): short (< one window) · the commonest flag when more than half of the
    windows are flagged (the rest does not speak for the take), and 'few' with it when fewer than TAKE_MIN_VALID
    windows are usable · few alone when there are simply too few windows · else ok. `flags[0]` is the hold code."""
    nw = len(flags)
    n_valid = sum(1 for f in flags if not f)
    n_bad = nw - n_valid
    counts = {}
    for f in flags:
        for c in f:
            counts[c] = counts.get(c, 0) + 1
    order = {c: i for i, c in enumerate(HOLD_ORDER)}
    major = max(counts, key=lambda c: (counts[c], -order.get(c, 99))) if (counts and n_bad * 2 > nw) else None
    out = []
    if n_windows(n_samples, C) == 0 or nw == 0:
        out = ["short"]
    else:
        out = ([major] if major else []) + (["few"] if n_valid < int(C.TAKE_MIN_VALID) else [])
    return {"ok": not out, "flags": out, "n_win": int(nw), "n_valid": int(n_valid),
            "counts": {k: int(v) for k, v in counts.items()}}


def make_take(tid, label, role, meta, n_samples, wins, idx, nctx, T, C, need_emb: bool) -> Take:
    """Assemble a take from its window records (wins[i] is window number idx[i])."""
    tk = Take()
    tk.id = str(tid)
    tk.label = str(label) if label is not None else str(tid)
    tk.role = str(role) if role is not None else "test"
    tk.meta = dict(meta or {})
    motor = tk.meta.get("motor")
    if motor is not None:
        try:
            hash(motor)
        except TypeError:
            motor = str(motor)
    tk.motor = motor
    tk.mkey = ("m", motor) if motor is not None else ("t", tk.id)
    sr = tk.meta.get("sr_orig")
    try:
        tk.sr_orig = int(sr) if sr is not None and float(sr) > 0 else None
    except (TypeError, ValueError):
        tk.sr_orig = None
    tk._ids = tk._apart = tk._top = None
    tk.n = int(n_samples)
    tk.dur_s = tk.n / T.sr
    tk.win_s = float(C.ANA_WIN_S)
    tk.idx = np.asarray(list(idx), dtype=np.int64)
    tk.t = tk.idx * float(C.ANA_HOP_S)
    tk.n_win = len(wins)
    tk.n_block = n_blocks(tk.n, C)
    tk.wins = list(wins)
    tk.feats = [derive(w, nctx, T, C) for w in tk.wins]
    nent = 2 * int(T.nb) + 1
    embs = [w.unit_emb() for w in tk.wins] if need_emb else []
    tk.flags = []
    for i, f in enumerate(tk.feats):
        fl = list(f.flags)
        if "silent" in fl and int(tk.idx[i]) == 0:      # the take's first window may begin with a short stretch without sound
            fl = window_flags(tk.wins[i], nctx, C, f.band_delta, first=True)
        if not np.isfinite(f.band).all() or (need_emb and embs[i] is None):
            fl.append("error")
        tk.flags.append(fl)
    tk.ok = np.array([not f for f in tk.flags], dtype=bool)
    tk.band = np.stack([f.band for f in tk.feats]) if tk.wins else np.zeros((0, nent))
    tk.axes = np.stack([f.axes for f in tk.feats]) if tk.wins else np.zeros((0, len(AXES)))
    tk.emb = tk.edim = None
    if need_emb and tk.wins:
        dim = next((e.size for e in embs if e is not None), 0)
        if dim:
            tk.emb = np.stack([e if e is not None else np.zeros(dim) for e in embs])
            tk.edim = emb_dims(tk.sr_orig, dim, C)
    tk.bmask = band_mask(tk.sr_orig, T, C)
    tk.imp_hi = impact_top(tk.sr_orig, C)
    tk.check = take_check(tk.n, tk.flags, T, C)
    tk.vec = np.median(tk.band[tk.ok], axis=0) if tk.ok.any() else None      # no usable window = no place on a map
    use = tk.ok if tk.ok.any() else np.ones(tk.n_win, dtype=bool)            # the level is shown for held takes too
    lv = np.array([w.lvl_db for w in tk.wins], dtype=np.float64)[use] if tk.n_win else np.zeros(0)
    tk.level_db = float(10 * np.log10(np.mean(10.0 ** (lv / 10.0)) + dsp.EPS)) if lv.size else None
    return tk


def take_axes(tk: Take) -> np.ndarray:
    """Take value per axis = median over its usable windows; nan = not measurable, or no usable window."""
    if not tk.ok.any():
        return np.full(len(AXES), np.nan)
    return _nanmedian_rows(tk.axes[tk.ok])


def axis_value(v, key: str, loud_c):
    """Displayed axis value: loudness is shown relative to the reference centre when there is one."""
    if v is None or not math.isfinite(v):
        return None
    if key == "loud" and loud_c is not None:
        return float(v) - float(loud_c)
    return float(v)


def pair_distance(a: Take, b: Take, floor: np.ndarray, T, C, top=None) -> float:
    """Take-level distance for the MDS map, the pairs and 'most similar sample': q between the takes' band-61
    medians with the fixed scale (the floors), over the entries valid in both. top = take -> the impact top its sound really
    holds (Reference.top_for); without it a take holds its own."""
    if a.vec is None or b.vec is None:
        return float("nan")
    valid = a.bmask & b.bmask
    valid[-1] = (top(a) == top(b)) if top is not None else (a.imp_hi == b.imp_hi)
    w = scoring.scale_w(None, floor, valid)
    return float(scoring.band_q(a.vec, b.vec, w, int(T.nb), C.BLOCK_LAMBDA, C.BLOCK_BANDS)[0, 0])


# ════════════════════════════════════════════════════════════════
# nested LOO (spec §17.5)
# ════════════════════════════════════════════════════════════════
class Nest:
    """Distances, divisors and nested LOO values of the reference over the part of the spectrum that is compared: one
    band-validity mask + the leading `edim` numbers of the embedding (both narrower when a take of a lower sample rate is
    involved).

    표기: Z = 빼 놓은 단위들의 집합(그 단위와 소리를 나눠 가진 기준 단위는 비교 대상에서 빠지고, 척도는 남은
    단위로 다시 잰다).
      d(v | Z ∋ v)  = 단위 v 의 행(scene S: 그 block 하나 · scene M: 그 모터의 단위들, median)에서 남은 기준 단위까지의 거리
      U(R)          = max(바닥, median over v ∉ R of d(v | R ∪ {v}))   — 나눗값(= spec 의 U_p(Units − R))
      T_u           = combine_p( d_p(u | {u}) / U_p({u}) )          — nested LOO: u 는 거리 · 척도 · 나눗값 어디에도 없다
      thr           = max(THR_FLOOR, max_u T_u)
      gmax_p        = max(THR_FLOOR, max_u G_p(u))                  — 부분마다의 '가장 벗어난 기준 단위'(근거 줄의 분모)
    채점하는 단위 x 도 같다: Z = x 와 소리를 나눠 가진 기준 단위(scene M 은 x 의 녹음이 속한 모터) → G_p(x) = d_p(x | Z) / U_p(Z).
    보통의 새 녹음은 Z 가 비어 있다.
    """

    def __init__(self, ref, mask, edim=None):
        C, T = ref.C, ref.T
        self.ref = ref
        self.mask = np.asarray(mask, dtype=bool)
        self.edim = ref.edim if edim is None else int(edim)
        self.E, self.cd = ref.emb, None
        if ref.use_emb and ref.emb is not None:
            self.E = unit_rows(ref.emb, self.edim)
            self.cd = np.clip(1.0 - self.E @ self.E.T, 0.0, None)
        self.floor = scoring.entry_floor(int(T.nb), C.SCALE_FLOOR_DB, C.SCALE_FLOOR_IQR_DB, C.SCALE_FLOOR_IMPACT_DB)
        self.parts = ("emb", "band") if ref.use_emb else ("band",)      # every part that can be measured
        self.u_floor = {"emb": float(C.EMB_U_FLOOR), "band": float(C.BAND_U_FLOOR)}
        self.floored = False        # True = a floor (divisor or threshold) was active: the reference is unusually even
        self.thr_fixed = False      # True = the threshold is THR_FLOOR itself, not the value of a reference unit
        self.gmax = None
        self.fixed = {}             # part -> True = its gmax is that minimum itself (the smallest width set in advance)
        self._w, self._d, self._U, self._wv = {}, {}, {}, {}
        self.T_unit = None
        self.G_unit = None
        self.thr = None
        self.U0 = None

    def emb_d(self, X) -> np.ndarray:
        """Cosine distance of embeddings (rows) to every reference window."""
        return np.clip(1.0 - unit_rows(X, self.edim) @ self.E.T, 0.0, None)

    def w(self, Z=_NO) -> np.ndarray:
        if Z not in self._w:
            ref = self.ref
            keep = [u for u in range(ref.K) if u not in Z]
            self._w[Z] = scoring.scale_w(ref.unit_vec[keep] if keep else None, self.floor, self.mask)
        return self._w[Z]

    def cols(self, Z=_NO) -> np.ndarray:
        """Reference windows that share no audio with the units in Z."""
        ref = self.ref
        if not Z:
            return np.ones(ref.N, dtype=bool)
        return ~ref.share[:, sorted(Z)].any(axis=1)

    def _mins(self, q, c, allowed):
        """Masked minima -> ({part: D [m]}, nearest column by band distance [m], -1 = none)."""
        ar = np.arange(q.shape[0])
        q = np.where(allowed, q, np.inf)
        j = q.argmin(axis=1)
        d = q[ar, j]
        fin = np.isfinite(d)
        D = {"band": np.where(fin, d, np.nan)}
        if c is not None:
            e = np.where(allowed, c, np.inf).min(axis=1)
            D["emb"] = np.where(np.isfinite(e), e, np.nan)
        return D, np.where(fin, j, -1)

    def d_rows(self, rows, Z):
        """Reference windows `rows` against the reference windows that share no audio with the units in Z
        (nor with the row itself), scale from the units outside Z."""
        ref, C = self.ref, self.ref.C
        rows = np.asarray(rows, dtype=np.int64)
        allowed = self.cols(Z)[None, :] & ~ref.block_pair[rows]
        q = scoring.band_q(ref.band[rows], ref.band, self.w(Z), int(ref.T.nb), C.BLOCK_LAMBDA, C.BLOCK_BANDS)
        c = self.cd[rows] if "emb" in self.parts else None
        D, near = self._mins(q, c, allowed)
        return D, near, allowed

    def d_unit(self, v: int, Z) -> dict:
        key = (v, Z)
        if key not in self._d:
            D, _near, _al = self.d_rows(self.ref.unit_rows[v], Z)
            self._d[key] = {p: _nanmedian(D[p]) for p in self.parts}
        return self._d[key]

    def U(self, R=_NO) -> dict:
        if R not in self._U:
            vals = {p: [] for p in self.parts}
            for v in range(self.ref.K):
                if v in R:
                    continue
                d = self.d_unit(v, R | {v})
                for p in self.parts:
                    vals[p].append(d[p])
            out = {}
            for p in self.parts:
                med = _nanmedian(vals[p])
                out[p] = max(med, self.u_floor[p]) if math.isfinite(med) else float("nan")
                if med < self.u_floor[p]:
                    self.floored = True
            self._U[R] = out
        return self._U[R]

    def combine(self, g: dict):
        return scoring.combine(g, self.ref.C.COMBINE, self.ref.use_emb)

    def solve(self):
        """Nested LOO value of every unit, the threshold and the divisors for test windows."""
        K = self.ref.K
        self.G_unit = {p: np.full(K, np.nan) for p in self.parts}
        self.T_unit = np.full(K, np.nan)
        for u in range(K):
            Z = frozenset((u,))
            d, U = self.d_unit(u, Z), self.U(Z)
            g = {p: d[p] / U[p] for p in self.parts}
            for p in self.parts:
                self.G_unit[p][u] = g[p]
            self.T_unit[u] = float(self.combine(g))
        fin = self.T_unit[np.isfinite(self.T_unit)]
        low = float(self.ref.C.THR_FLOOR)
        if fin.size:
            self.thr = max(float(fin.max()), low)
            if fin.max() < low:
                self.floored = self.thr_fixed = True
        self.gmax = {}
        for p in self.parts:
            g = self.G_unit[p][np.isfinite(self.G_unit[p])]
            self.gmax[p] = max(float(g.max()), low) if g.size else low
            self.fixed[p] = not (g.size and float(g.max()) >= low)
        self.U0 = self.U(_NO)
        return self

    @property
    def ok(self) -> bool:
        """Every reference unit got a value and every divisor exists (a threshold can be used)."""
        return bool(self.thr is not None and np.isfinite(self.T_unit).all()
                    and all(math.isfinite(v) for v in self.U0.values()))

    def units_of(self, i: int) -> frozenset:
        """Units that reference window i belongs to or shares sound with."""
        return frozenset(int(u) for u in np.nonzero(self.ref.share[i])[0])

    def allowed_row(self, i: int) -> np.ndarray:
        """Reference windows the nested LOO value of reference window i is compared with."""
        return self.cols(self.units_of(i)) & ~self.ref.block_pair[i]

    def window_value(self, i: int):
        """A reference window scored the nested way: the units it shares sound with are left out of the distance, the
        scale and the divisor. For a unit's own row this is the unit's LOO value (scene S).
        -> ({part: G}, nearest column)."""
        if i not in self._wv:
            Z = self.units_of(i)
            D, near, _allowed = self.d_rows([i], Z)
            U = self.U(Z)
            self._wv[i] = ({p: float(D[p][0]) / U[p] for p in self.parts}, int(near[0]))
        return self._wv[i]

    def test(self, Xb, Xe, allowed, Z=_NO):
        """Windows against the reference windows in `allowed`, on the scale of the units outside Z:
        -> ({part: D [m]}, nearest column [m])."""
        ref, C = self.ref, self.ref.C
        q = scoring.band_q(Xb, ref.band, self.w(Z), int(ref.T.nb), C.BLOCK_LAMBDA, C.BLOCK_BANDS)
        return self._mins(q, self.emb_d(Xe) if "emb" in self.parts else None, allowed)


class TakeScore:
    """Per-window and take-level scores of one take against the reference."""
    __slots__ = ("m", "vote", "G", "T", "r", "near", "allowed", "rows", "Z", "T_take", "r_take", "G_take", "thr",
                 "unit_based", "nest")

    def __init__(self, m: int):
        self.m = m
        self.vote = np.zeros(m, dtype=bool)          # windows that count (valid and comparable)
        self.G = {"emb": np.full(m, np.nan), "band": np.full(m, np.nan)}
        self.T = np.full(m, np.nan)
        self.r = np.full(m, np.nan)
        self.near = np.full(m, -1, dtype=np.int64)   # nearest reference window (row) by band distance
        self.allowed = None                          # [m, N] reference windows each window was compared with
        self.rows = np.full(m, -1, dtype=np.int64)   # the reference window each window stands for, -1 = none
        self.Z = [_NO] * m                           # reference units left out of the scale and the divisor of each window
        self.T_take = None
        self.r_take = None
        self.G_take = {"emb": None, "band": None}
        self.thr = None
        self.unit_based = False                      # take value = its reference unit's nested LOO value
        self.nest = None                             # the LOO numbers used (a take of a lower sample rate has its own)

    def part_r(self, p: str, j=None):
        """Part ratio on the scale of r: G_p ÷ the largest value of that part among the reference units
        (j = window position, None = the take); nan = not scored."""
        g = self.G_take[p] if j is None else self.G[p][j]
        if g is None or self.nest is None or not self.nest.gmax or p not in self.nest.gmax:
            return float("nan")
        return float(g) / self.nest.gmax[p]


# ════════════════════════════════════════════════════════════════
# 기준
# ════════════════════════════════════════════════════════════════
class Reference:
    """Built once per apply(); read-only while windows and takes are scored."""

    def __init__(self, C, T, nctx, use_emb: bool, log=None):
        self.C, self.T = C, T
        self.nctx = nctx
        self.use_emb = bool(use_emb)
        self._log = log or (lambda m: None)
        self.serial = next(_SERIAL)
        self.state, self.scene, self.struct = "s0", None, None
        self.normals, self.samples = [], []     # every take given, in order
        self.used = []                          # normals in the reference
        self.usable = []                        # samples that passed their check
        self.reason = {}                        # take id -> why it is not used (None = used)
        self.dup_of = {}                        # normal id -> id of the take that already holds the same audio
        self.take_motor = []                    # used take -> motor number
        self.motor_label, self.motor_takes = [], []
        self._root = {}                         # motor key -> motor number
        self.n_motor = 0
        self.N = 0
        self.w_take = self.w_idx = self.w_t = self.w_motor = np.zeros(0, dtype=np.int64)
        self.band = np.zeros((0, 2 * int(T.nb) + 1))
        self.axes = np.zeros((0, len(AXES)))
        self.emb = self.edim = None             # edim: leading numbers of the embedding that every used take can be compared by
        self.row_feat = []
        self.mask = np.ones(2 * int(T.nb) + 1, dtype=bool)
        self.imp_hi = impact_top(None, C)       # the part of the impact band the reference holds
        self.top_of = {}                        # take id -> the impact top its sound really holds (registered recordings)
        self._cand_top = []                     # (content ids, impact top) of every recording the reference was built from
        self.row_of_sha = {}                    # sample hash of a reference window -> its row
        self.row_ids = []                       # row -> content ids of its sound
        self.blocks = []                        # rows that share no sound (10 s units of evidence), any scene
        self.K = 0
        self.unit_rows, self.unit_label, self.unit_take, self.unit_t = [], [], [], []
        self.unit_vec = np.zeros((0, 2 * int(T.nb) + 1))
        self.unit_axes = np.zeros((0, len(AXES)))
        self.share = self.block_pair = None
        self.nest = None
        self._nests = {}
        self.floor = scoring.entry_floor(int(T.nb), C.SCALE_FLOOR_DB, C.SCALE_FLOOR_IQR_DB, C.SCALE_FLOOR_IMPACT_DB)
        self.stats, self.live_stats = {}, {}
        self.loud_c = None
        self.mz = [None] * len(AXES)
        self.sample_score = {}
        self.outlier = None
        self.proposal = {"pos": None, "reason": "few_normals"}
        self.points, self.layout, self.fixed_angles = [], {}, {}
        self._points = {}                       # (band mask, embedding numbers) -> map points under them
        self.pair_takes, self.pair_motors, self.pair_D, self.pairs = [], [], np.zeros((0, 0)), None
        self.pair_skip = np.zeros((0, 0), dtype=bool)

    # ── 읽기 ──────────────────────────────────────────────────
    @property
    def verdict(self) -> bool:
        return self.state in ("base", "range")

    @property
    def thr(self):
        return self.nest.thr if (self.verdict and self.nest is not None) else None

    @property
    def n_block(self) -> int:
        """10 s units of the reference that share no sound."""
        return len(self.blocks)

    def strict(self) -> float:
        return float(min(self.C.RANK_MARGIN.values()))

    def rings(self) -> dict:
        return {str(p): float(self.C.RANK_MARGIN[p]) for p in self.C.DIAL_POS}

    def span(self, take, under=None) -> tuple:
        """(band mask, leading numbers of the embedding) this take is compared by: what the reference and the take both
        hold (a take recorded at a lower sample rate narrows it), and what `under` (a Nest) holds when it is given."""
        mask, dim = self.mask & take.bmask, self.edim
        if self.top_for(take) != self.imp_hi:
            mask[-1] = False
        if dim is not None and take.edim is not None:
            dim = min(dim, take.edim)
        if under is not None:
            mask = mask & under.mask
            dim = under.edim if dim is None or under.edim is None else min(dim, under.edim)
        return mask, dim

    def top_for(self, take) -> float:
        """The impact top the sound of `take` really holds: its own, or the lower top of a recording the reference was
        built from that holds (all but AUDIO_HELD_FRAC of) its sound - the same samples analysed again under another name or
        saved again at 48 kHz, a piece of a 24 kHz recording. Decided by the sound, never by the name, and kept with the
        take for this reference."""
        got = take._top
        if got is not None and got[0] == self.serial:
            return got[1]
        top = float(take.imp_hi)
        lower = [(ids, t) for ids, t in self._cand_top if t < top]
        if lower:
            mine = take.ids()
            total = int(np.sum(mine[1]))
            if total > 0:
                n = shared_time([mine], [ids for ids, _ in lower])[0]
                for k, (_, t) in enumerate(lower):
                    if n[k] > float(self.C.AUDIO_HELD_FRAC) * total:
                        top = min(top, float(t))
        take._top = (self.serial, top)
        return top

    def nest_for(self, mask, edim=None) -> Nest:
        """The nested-LOO numbers for a narrower part of the spectrum (see span)."""
        mask, edim = np.asarray(mask, dtype=bool), self.edim if edim is None else edim
        if self.nest is not None and edim == self.nest.edim and np.array_equal(mask, self.nest.mask):
            return self.nest
        key = (mask.tobytes(), edim)
        if key not in self._nests:
            n = Nest(self, mask, edim)
            self._nests[key] = n.solve() if self.verdict else n
        return self._nests[key]

    # ── 만들기 ────────────────────────────────────────────────
    def _drop_copies(self, takes: list) -> tuple:
        """Recordings whose sound is all in the other recordings are not used. The one with the least sound goes first
        (of two equal ones the later), so a whole recording stays and the pieces cut from it go, in whatever order they
        were registered. -> (recordings in use, left-out recordings, [(motor key of a left-out recording, motor key of the
        one that holds all of its sound)]: one recording under two names means that the two names are one motor,
        {take id: the impact top its sound really holds}: a recording whose sound is (all but AUDIO_HELD_FRAC) in another one
        holds no more of the band than that one - the same samples saved again at 48 kHz, or a piece of a 24 kHz
        recording, hold what the 24 kHz recording holds. Every pair of the candidates counts, in use or not)."""
        count = {}
        sets = [set(tk.ids()[0].tolist()) for tk in takes]
        for st in sets:
            for i in st:
                count[i] = count.get(i, 0) + 1
        twice = {i for i, c in count.items() if c > 1}           # sound that (at least) one other recording holds too
        lim = float(self.C.AUDIO_HELD_FRAC)
        keep = [True] * len(takes)
        for p in sorted(range(len(takes)), key=lambda p: (len(sets[p]), -p)):
            tk = takes[p]
            if all(w.held(twice) > lim for w, ok in zip(tk.wins, tk.ok) if ok):
                keep[p] = False
                for i in sets[p]:
                    count[i] -= 1
                    if count[i] == 1:
                        twice.discard(i)
        used = [tk for tk, k in zip(takes, keep) if k]
        gone = [tk for tk, k in zip(takes, keep) if not k]
        links, top = [], {tk.id: tk.imp_hi for tk in takes}
        if gone:
            n = shared_time([tk.ids() for tk in gone], [tk.ids() for tk in used])
            for tk, row in zip(gone, n):
                j = int(np.argmax(row))
                self.reason[tk.id] = "dup"
                self.dup_of[tk.id] = used[j].id
                if row[j] > lim * int(tk.ids()[1].sum()):        # not a file joined from several of the others
                    links.append((tk.mkey, used[j].mkey))
        if len(takes) > 1 and len({tk.imp_hi for tk in takes}) > 1:
            ids = [tk.ids() for tk in takes]
            inside = shared_time(ids, ids) > lim * np.array([int(v[1].sum()) for v in ids], dtype=np.float64)[:, None]
            np.fill_diagonal(inside, False)                      # [a, b]: the sound of a is in b
            pairs = list(zip(*np.nonzero(inside)))
            for _ in range(len(takes)):                          # down a chain of pieces of pieces
                moved = False
                for a, b in pairs:
                    ta, tb = takes[int(a)].id, takes[int(b)].id
                    if top[tb] < top[ta]:
                        top[ta], moved = top[tb], True
                if not moved:
                    break
        return used, gone, links, top

    def build(self, normals: list, samples: list, prev_layout: dict):
        C, T = self.C, self.T
        self.normals, self.samples = list(normals), list(samples)
        hop_s, win_s = float(C.ANA_HOP_S), float(C.ANA_WIN_S)

        # 1) 쓸 수 있는 정상 녹음. 무음 · clip 단위는 누구의 소리인지 말해 주지 않으므로 쓸 수 있는 단위의 소리만 본다
        cand = []
        for tk in self.normals:
            why = tk.check["flags"][0] if tk.check["flags"] else None
            self.reason[tk.id] = why
            if why is None:
                cand.append(tk)
        used, gone, links, top = self._drop_copies(cand)
        self.used = used

        # 2) 모터(처음 나온 순서): 이름표가 같거나 2초 넘게 같은 소리를 가진 녹음은 한 모터. 사본이라 빠진 녹음의 이름표도 잇는다
        parent = {}

        def find(k):
            parent.setdefault(k, k)
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        common = same_sound([tk.ids() for tk in used], [tk.ids() for tk in used])
        for pos, tk in enumerate(used):
            r = find(tk.mkey)
            for q in np.nonzero(common[pos, :pos])[0]:
                parent[r] = find(used[int(q)].mkey)
                r = find(tk.mkey)
        for a, b in links:
            parent[find(a)] = find(b)
        for pos, tk in enumerate(used):
            r = find(tk.mkey)
            if r not in self._root:
                self._root[r] = len(self.motor_label)
                self.motor_label.append(tk.label)
                self.motor_takes.append([])
            u = self._root[r]
            self.take_motor.append(u)
            self.motor_takes[u].append(pos)
        for k in list(parent):
            r = find(k)
            if r in self._root:
                self._root[k] = self._root[r]
        self.n_motor = len(self.motor_label)

        # 3) 기준 단위 배열: 이미 있는 소리는 다시 넣지 않는다. 긴 녹음부터 훑으므로(길이가 같으면 소리 hash 순) 어느 단위가
        #    남고 어느 단위가 block 이 되는지는 등록 순서와 무관하다
        first = [int(np.nonzero(tk.ok)[0][0]) for tk in used]
        order = sorted(range(len(used)), key=lambda p: (-int(used[p].ok.sum()), used[p].wins[first[p]].sha))
        held, keep = set(), {}
        for p in order:
            tk, keep[p] = used[p], []
            for j in np.nonzero(tk.ok)[0]:
                if tk.wins[j].held(held) > float(C.AUDIO_HELD_FRAC):
                    continue
                keep[p].append(int(j))
                held.update(tk.wins[j].ids.tolist())
        wt, wi, wm, bands, axes, embs, feats = [], [], [], [], [], [], []
        mask = np.ones(2 * int(T.nb) + 1, dtype=bool)
        for tk in used + gone:                 # a left-out copy made at a lower rate tells how far up that sound really goes
            mask &= tk.bmask
        self.top_of = top
        self._cand_top = [(tk.ids(), float(top[tk.id])) for tk in used + gone]
        tops = {top[tk.id] for tk in used + gone} or {self.imp_hi}
        self.imp_hi = min(tops)
        mask[-1] = len(tops) == 1
        for pos, tk in enumerate(used):
            for j in keep[pos]:
                self.row_of_sha[tk.wins[j].sha] = len(wt)
                self.row_ids.append(tk.wins[j].ids)
                wt.append(pos)
                wi.append(int(tk.idx[j]))
                wm.append(self.take_motor[pos])
                bands.append(tk.band[j])
                axes.append(tk.axes[j])
                feats.append(tk.feats[j])
                if self.use_emb:
                    embs.append(tk.emb[j])
        self.mask = mask
        self.N = len(wt)

        # 4) 증거의 단위: 한 대 = block, 여러 대 = 모터
        if self.N:
            self.w_take = np.array(wt, dtype=np.int64)
            self.w_idx = np.array(wi, dtype=np.int64)
            self.w_t = self.w_idx * hop_s
            self.w_motor = np.array(wm, dtype=np.int64)
            self.band = np.stack(bands)
            self.axes = np.stack(axes)
            self.row_feat = feats
            if self.use_emb:
                self.emb = np.stack(embs)
                self.edim = min(tk.edim for tk in used + gone)
            self.struct = "S" if self.n_motor == 1 else "M"
            overlap = overlap_matrix(self.w_t, self.row_ids, win_s, self.w_take)
            rank = {p: i for i, p in enumerate(order)}
            by_len = sorted(range(self.N), key=lambda i: (rank[wt[i]], wi[i]))
            self.blocks = sorted(pick_apart(overlap, by_len))
            if self.struct == "S":
                rows = self.blocks
                self.unit_rows = [np.array([i], dtype=np.int64) for i in rows]
                self.unit_label = [f"{used[self.w_take[i]].label} {self.w_t[i]:g}s" for i in rows]
                self.unit_take = [int(self.w_take[i]) for i in rows]
                self.unit_t = [float(self.w_t[i]) for i in rows]
                self.block_pair = overlap
                self.share = overlap[:, rows]
            else:
                self.unit_rows = [np.nonzero(self.w_motor == u)[0] for u in range(self.n_motor)]
                self.unit_label = list(self.motor_label)
                self.unit_take = [self.motor_takes[u][0] for u in range(self.n_motor)]
                self.unit_t = [None] * self.n_motor
                own = self.w_motor[:, None] == self.w_motor[None, :]
                self.block_pair = overlap | own
                self.share = self.w_motor[:, None] == np.arange(self.n_motor)[None, :]
            self.K = len(self.unit_rows)
            self.unit_vec = np.stack([np.median(self.band[r], axis=0) for r in self.unit_rows])
            self.unit_axes = np.stack([_nanmedian_rows(self.axes[r]) for r in self.unit_rows])

        # 5) 상태 · nested LOO
        if self.n_motor == 1 and self.K >= int(C.BASE_MIN_BLOCKS):
            self.state, self.scene = "base", "S"
        elif self.n_motor >= int(C.N_FOR_VERDICT):
            self.state, self.scene = "range", "M"
        elif self.n_motor >= 1:
            self.state = "diff"
        if self.verdict:
            nest = Nest(self, self.mask).solve()
            if nest.ok:
                self.nest = nest
                self.outlier = self._find_outlier()
            else:
                self._log("WARN reference units cannot be scored against each other (threshold undefined) - "
                          "no verdict, differences only")
                self.state, self.scene = "diff", None
        if self.N and self.nest is None:
            self.nest = Nest(self, self.mask)

        # 6) 견본 (기준에 넣지 않는다)
        for tk in self.samples:
            why = tk.check["flags"][0] if tk.check["flags"] else None
            self.reason[tk.id] = why
            if why is not None:
                continue
            if self.verdict:
                sc = self.score_take(tk)
                if sc.T_take is None:
                    self.reason[tk.id] = "no_ref"
                    continue
                self.sample_score[tk.id] = sc
            self.usable.append(tk)
        if self.n_motor == 0 and self.usable:
            self.state = "faults"

        # 7) 5축 기준 · 자리 제안 · 지도
        self._axis_reference()
        self.proposal = self._propose()
        self._pair_table()
        self._applied_map(prev_layout or {})
        return self

    # ── 견줄 수 없는 기준 단위 ─────────────────────────────────
    def motor_of_key(self, mkey):
        return self._root.get(mkey)

    def copies_of(self, take: Take) -> list:
        """Positions of the used recordings this take is a complete copy of: the same windows in the same order. (What
        follows the last window is not analysed, so it cannot make a difference.)"""
        return [pos for pos, tk in enumerate(self.used)
                if take.n_win and take.n_win == tk.n_win and all(a.sha == b.sha for a, b in zip(take.wins, tk.wins))]

    def motors_of(self, take: Take) -> set:
        """Motors of the reference this take belongs to: those whose recordings hold the same sound as its usable windows,
        and the one it is marked with (meta motor)."""
        same = same_sound([take.ids()], [tk.ids() for tk in self.used])[0]
        out = {self.take_motor[int(p)] for p in np.nonzero(same)[0]}
        marked = self.motor_of_key(take.mkey) if take.motor is not None else None
        return out if marked is None else out | {marked}

    def comparable(self, take: Take):
        """What each window of a take may be compared with -> (allowed [m, N] reference windows, rows [m] row of the
        identical reference window or -1, Z [m] reference units left out of its scale and divisor).

        (a) 같은 소리를 나눠 가진 기준 단위: 소리 조각이 하나라도 겹치면 뺀다(같은 녹음이든, 같은 원본을 어디서 잘랐든).
        (b) scene M: 그 녹음이 속한 모터의 단위 전부.
        빠진 기준 단위(Z)는 척도와 나눗값에도 들어가지 않는다 — 기준 값(nested LOO)과 같은 자."""
        m, N = take.n_win, self.N
        rows = np.array([self.row_of_sha.get(w.sha, -1) for w in take.wins], dtype=np.int64)
        Z = [_NO] * m
        if N == 0 or m == 0:
            return np.zeros((m, N), dtype=bool), rows, Z
        allowed = shared_pieces([w.ids for w in take.wins], self.row_ids) == 0
        mine = frozenset(self.motors_of(take)) if self.struct == "M" else _NO
        if mine:
            allowed &= ~np.isin(self.w_motor, sorted(mine))[None, :]
        if self.verdict:
            nest = self.nest                                     # cols · units_of are the same under every part of the spectrum
            for k in range(m):
                Z[k] = mine if self.struct == "M" else frozenset(np.nonzero(~allowed[k, self.blocks])[0].tolist())
                if rows[k] >= 0:
                    Z[k] = Z[k] | nest.units_of(int(rows[k]))
                    allowed[k] &= ~self.block_pair[rows[k]]
                allowed[k] &= nest.cols(Z[k])
        return allowed, rows, Z

    # ── 채점 ─────────────────────────────────────────────────
    def score_take(self, take: Take, given=None, under=None) -> TakeScore:
        """Every window of the take against the reference, then the take statistic: the median over the windows that
        count, part by part, then the combination. A window that shares sound with the reference is scored without the
        units it shares it with (nested LOO); a take that IS a whole reference recording gets its units' LOO value
        (<= thr by construction).
        given = (allowed, rows, Z) of the take this one is a changed copy of (sensitivity ladder): the same comparable sets;
        under: a Nest whose part of the spectrum is kept to (the samples of a map drawn for a take of a lower sample rate)."""
        m = take.n_win
        sc = TakeScore(m)
        if self.N == 0 or m == 0:
            return sc
        allowed, rows, Z = self.comparable(take) if given is None else given
        verdict = self.verdict
        sc.allowed, sc.rows, sc.Z = allowed, rows, Z
        nest = self.nest_for(*self.span(take, under))
        sc.nest = nest
        if verdict and not nest.ok:                  # no threshold under this take's bands: nothing to compare with
            return sc
        whole = np.zeros(m, dtype=bool)              # windows that got exactly the LOO value of their reference window
        rest = {}                                    # Z -> the other windows
        for k in range(m):
            i = int(rows[k])
            if (verdict and i >= 0 and self.row_of_sha.get(take.wins[k].sha) == i and Z[k] == nest.units_of(i)
                    and np.array_equal(allowed[k], nest.allowed_row(i))):
                g, sc.near[k] = nest.window_value(i)
                for p in nest.parts:
                    sc.G[p][k] = g[p]
                whole[k] = True
            else:
                rest.setdefault(Z[k], []).append(k)
        if not self.use_emb or take.emb is not None:
            for z, ks in rest.items():
                D, sc.near[ks] = nest.test(take.band[ks], take.emb[ks] if self.use_emb else None, allowed[ks], z)
                if verdict:
                    U = nest.U(z)
                    for p in nest.parts:
                        sc.G[p][ks] = D[p] / U[p]
        if not verdict:
            sc.vote = take.ok & (sc.near >= 0)
            return sc
        sc.thr = nest.thr
        sc.T = np.asarray(nest.combine(sc.G), dtype=np.float64)
        sc.r = sc.T / nest.thr
        sc.vote = take.ok & np.isfinite(sc.T)
        v = sc.vote
        if not v.any():
            return sc
        us = []
        if whole[v].any() and whole[v & (rows >= 0)].all():
            for pos in self.copies_of(take)[:1]:
                us = ([self.take_motor[pos]] if self.struct == "M"
                      else [u for u in range(self.K) if self.unit_take[u] == pos])
        sc.unit_based = bool(us)
        for p in nest.parts:
            sc.G_take[p] = float(np.median(nest.G_unit[p][us] if us else sc.G[p][v]))
        sc.T_take = float(nest.combine(sc.G_take))
        sc.r_take = sc.T_take / nest.thr
        return sc

    # ── 5축 기준 ──────────────────────────────────────────────
    def _axis_reference(self):
        C = self.C
        li = AXES.index("loud")
        if self.N:
            base = self.unit_axes
            pooled_feats = self.row_feat
        elif self.usable:
            base = np.stack([take_axes(tk) for tk in self.usable])
            pooled_feats = [f for tk in self.usable for f, ok in zip(tk.feats, tk.ok) if ok]
        else:
            return
        lc = _nanmedian(base[:, li])
        self.loud_c = lc if math.isfinite(lc) else None
        edges = self.verdict
        for i, k in enumerate(AXES):
            vals = [axis_value(v, k, self.loud_c) for v in base[:, i]]
            self.stats[k] = scoring.axis_stat(vals, C.AXIS_FLOOR[k], C.AXIS_SIDE[k], C.AXIS_MARGIN_K, edges,
                                              C.AXIS_MIN_UNITS)
        self.mz = [scoring.margin_z(self.stats.get(k)) for k in AXES]
        # 실시간 1초 막대는 기준 단위들의 '구간 값' 전체와 견준다(1초 값은 10초 요약보다 더 흔들린다)
        for k in AXES:
            pooled = []
            for f in pooled_feats:
                v = np.asarray(f.seg[k], dtype=np.float64)
                if k == "loud" and self.loud_c is not None:
                    v = v - self.loud_c
                pooled.extend(float(t) for t in v if np.isfinite(t))
            self.live_stats[k] = scoring.axis_stat(pooled, C.AXIS_FLOOR[k], C.AXIS_SIDE[k], C.AXIS_MARGIN_K,
                                                   False, C.AXIS_MIN_UNITS)

    def axis_z(self, raw) -> list:
        """z of raw axis values [5] against the reference statistics (None = no statistic / not measurable)."""
        return [scoring.axis_z(axis_value(raw[i], k, self.loud_c), self.stats.get(k)) for i, k in enumerate(AXES)]

    # ── 혼자 튀는 기준 단위 · 자리 제안 ───────────────────────
    def _find_outlier(self):
        """The farthest reference unit when it stands out from the others (it alone then sets the threshold):
        {label, take_id, t_s, ratio = its value ÷ the median of the others'} or None. Only a hint for the setup."""
        tu = self.nest.T_unit
        i = int(np.argmax(tu))
        rest = np.delete(tu, i)
        ratio = float(tu[i]) / max(float(np.median(rest)), 0.5 * float(self.C.THR_FLOOR))
        if ratio <= float(self.C.REF_OUTLIER_RATIO):
            return None
        return {"label": self.unit_label[i], "take_id": self.used[self.unit_take[i]].id, "t_s": self.unit_t[i],
                "ratio": round(ratio, 1)}

    def unit_r(self) -> list:
        if not self.verdict:
            return []
        return [float(t) / self.nest.thr for t in self.nest.T_unit]

    def _propose(self) -> dict:
        """The loosest dial position among those that put the most usable samples out (every reference unit
        stays inside by construction). Only a proposal. Reasons:
          few_normals — not a verdict state      no_faults — no usable sample with a score
          none        — no position keeps every reference unit inside (cannot happen while margins >= 1)
          no_split    — no position puts a sample outside      ok — pos = the proposed position"""
        C = self.C
        if not self.verdict:
            return {"pos": None, "reason": "few_normals"}
        rs = [self.sample_score[tk.id].r_take for tk in self.usable if tk.id in self.sample_score]
        if not rs:
            return {"pos": None, "reason": "no_faults"}
        ur = self.unit_r()
        cands = []
        for p in C.DIAL_POS:
            mgn = float(C.RANK_MARGIN[p])
            if sum(1 for r in ur if r > mgn + 1e-12) == 0:
                cands.append((sum(1 for r in rs if r > mgn), mgn, p))
        if not cands:
            return {"pos": None, "reason": "none"}
        best = max(cands, key=lambda t: (t[0], t[1]))
        if best[0] == 0:
            return {"pos": None, "reason": "no_split"}
        return {"pos": int(best[2]), "reason": "ok"}

    # ── 지도(적용된 녹음들) ───────────────────────────────────
    def take_motors(self, take: Take) -> frozenset:
        """Every name of the motor a take is of: the reference motors it belongs to (by its mark or by its sound) and its own
        mark. Two takes that have one in common are never called a pair."""
        return frozenset(("M", u) for u in self.motors_of(take)) | {take.mkey}

    def _pair_table(self):
        """Take-level distances among the applied takes (used normals + usable samples), fixed scale."""
        takes = list(self.used) + list(self.usable)
        n = len(takes)
        D = np.zeros((n, n))
        for i in range(n):
            for j in range(i + 1, n):
                D[i, j] = D[j, i] = pair_distance(takes[i], takes[j], self.floor, self.T, self.C, self.top_for)
        motors = [self.take_motors(tk) for tk in takes]
        self.pair_takes, self.pair_motors, self.pair_D = takes, motors, D
        one = np.array([[bool(a & b) for b in motors] for a in motors], dtype=bool).reshape(n, n)
        ids = [t.ids() for t in takes]
        self.pair_skip = one | same_sound(ids, ids)                # one motor, or (partly) the same sound
        k = len(self.used)
        while k < n:                                               # samples: two halves are one recording when the whole is there too
            S = self.pair_skip[k:, k:]
            more = (S.astype(np.int64) @ S) > 0
            if np.array_equal(more, S):
                break
            self.pair_skip[k:, k:] = more
        self.pairs = scoring.extreme_pairs(D, [t.id for t in takes], self.pair_skip) if n >= 2 else None

    def _applied_map(self, prev_layout: dict):
        if self.state == "s0" or not self.pair_takes:
            return
        if self.verdict:
            self.points = self.points_for(self.nest)
            return
        ids = [t.id for t in self.pair_takes]
        lay = scoring.mds_layout(self.pair_D, ids, [t.label for t in self.pair_takes], prev_layout)
        self.layout = lay
        nn = len(self.used)
        for i, tk in enumerate(self.pair_takes):
            self.points.append(point(tk.id, tk.label, "normal" if i < nn else "sample", "take", tk.id, None,
                                     x=lay[tk.id][0], y=lay[tk.id][1]))

    def points_for(self, nest) -> list:
        """The applied units and samples on the polar map, every one scored under the bands of `nest` (a take of a
        lower sample rate uses fewer bands: then all points of its map do). The fixed angles do not depend on it."""
        C = self.C
        key = (nest.mask.tobytes(), nest.edim)
        if key in self._points:
            return self._points[key]
        ur = [float(t) / nest.thr for t in nest.T_unit]
        ents = []
        for u in range(self.K):
            tk = self.used[self.unit_take[u]]
            if self.struct == "S":
                pid = f"{tk.id}@{int(self.w_idx[self.unit_rows[u][0]])}"
                ents.append((pid, self.unit_label[u], "normal", "block", tk.id, self.unit_t[u], ur[u],
                             self.axis_z(self.unit_axes[u])))
            else:
                ents.append((tk.id, self.unit_label[u], "normal", "motor", tk.id, None, ur[u],
                             self.axis_z(self.unit_axes[u])))
        for tk in self.usable:
            sc = self.sample_score.get(tk.id)
            if sc is None:
                continue
            mask, edim = self.span(tk, nest)
            if sc.nest.edim != edim or not np.array_equal(sc.nest.mask, mask):
                sc = self.score_take(tk, under=nest)
            ents.append((tk.id, tk.label, "sample", "take", tk.id, None, sc.r_take, self.axis_z(take_axes(tk))))
        fixed = scoring.spread_angles([e[1] for e in ents], C.MAP_SPREAD_START_DEG)
        nbr = scoring.neighbours(C.AXES, C.MAP_AXIS_DEG)
        pts = []
        for i, (pid, label, role, kind, tid, t_s, r, z) in enumerate(ents):
            deg, has = None, False
            if r is not None and math.isfinite(r) and r > self.strict():
                deg, has = scoring.polar_dir(z, self.mz, C.AXES, C.MAP_AXIS_DEG, nbr, C.MAP_TILT_MAX_DEG)
            if not has:
                deg = fixed[i]
            self.fixed_angles[pid] = fixed[i]
            pts.append(point(pid, label, role, kind, tid, t_s, score=r, deg=deg, dirf=has))
        self._points[key] = pts
        return pts


def point(pid, label, role, kind, take_id, t_s=None, score=None, deg=None, dirf=False, x=None, y=None) -> dict:
    """One map point: polar uses r/deg/dir, mds uses x/y; the unused pair stays null.
    kind: motor (scene M unit) · block (scene S unit; take_id + t_s say where it is) · take."""
    return {"id": str(pid), "label": str(label), "role": role, "kind": kind, "take_id": str(take_id),
            "t_s": scoring.rnd(t_s, 2), "r": scoring.rnd(score, 3), "deg": scoring.rnd(deg, 1), "dir": bool(dirf),
            "x": scoring.rnd(x, 4), "y": scoring.rnd(y, 4)}

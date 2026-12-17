"""Reference statistics from the APPLIED normals / faults: noise profile, alignment, a_b, d_i, U,
axis statistics, dial proposal and the map of the applied set.

- 불량 녹음은 기준에 넣지 않는다. 견본으로 점수만 매기고 자리 제안에만 쓴다.
  검사였다면 보류됐을 견본(녹음 체크 실패 · 판정 기준이 있을 때 정렬 · 공통 구간 보류)은 점수를 매기지 않고
  상태 · 대수 · 가장 닮은 견본 · 자리 제안 · 지도에서 뺀다(듣기용으로만 남는다, r86 round 2 K2).
- 정상의 점수는 자기 제외(d_i = 다른 정상까지의 최소 거리)로 낸다 — 같은 모터(같은 이름 · 같은 motor
  meta · 똑같은 녹음)끼리는 서로 비교하지 않는다.
- 같은 모터의 정상 여러 녹음은 기준 계산(정렬 · 척도 · U · 5축 · 지도)에 한 번만 들어간다 — 먼저 넣은 녹음이
  대표, 나머지는 dup_of(K3). 최종 정렬 뒤 공통 구간이 ENG_MIN_SEGS 보다 적은 정상은 빼고 기준을 다시 만든다(K4).
- 판정(정상 N_FOR_VERDICT 대)은 녹음 수가 아니라 서로 다른 모터 수(n_motor)로 열고, U 가 있어야 한다.
"""
import math

import numpy as np
from scipy import ndimage, signal

from . import dsp, scoring
from .features import (AXES, _tone_candidates, axis_segments, check_flags, clip_runs, envelope50,
                       find_t0, l_table, n_segments, seg_table, summarise, t0_levels)

HOLD_ORDER = ("silent", "clip", "short", "quiet")      # 녹음 체크 보류 이름의 우선순위(판정 · 견본이 같이 쓴다)


# ════════════════════════════════════════════════════════════════
# 방 소음
# ════════════════════════════════════════════════════════════════
class NoiseProfile:
    __slots__ = ("level_db", "frame_db", "pn", "pn_coarse", "pa", "profile", "peaks", "ok", "flags", "dur_s")

    def info(self) -> dict:
        return {"level_db": scoring.rnd(self.level_db, 1),
                "profile": [scoring.rnd(v, 1) for v in self.profile],
                "peaks": self.peaks,
                "ok": bool(self.ok)}


def noise_profile(x: np.ndarray, T, C) -> NoiseProfile:
    """10 s of room noise -> band floor P_N[b], level, tonal peaks, ok."""
    npf = NoiseProfile()
    npf.dur_s = len(x) / T.sr
    fl = t0_levels(x, T, C)                      # same weighting as t0 / the trigger (A by default)
    npf.frame_db = float(np.median(fl))
    npf.level_db = float(10 * np.log10(np.mean(10.0 ** (fl / 10.0)) + dsp.EPS)) if len(fl) else None
    floor = 10.0 ** (C.ENG_NOISE_FLOOR_DBFS / 10.0)
    X4 = dsp.stft(x, T.n4, T.h4, T.w4)
    P4 = (X4.real ** 2 + X4.imag ** 2) * np.float32(T.ps4)
    pb = np.mean(P4 @ T.M4, axis=0).astype(np.float64)
    npf.pn = np.maximum(pb, floor)
    npf.pn_coarse = np.maximum(np.mean(P4 @ T.Mc, axis=0).astype(np.float64), floor)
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
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak < C.CHECK_SILENT:
        flags.append("silent")
    if clip_runs(x, C.CHECK_CLIP_LEVEL, C.CHECK_CLIP_RUN) >= C.CHECK_CLIP_COUNT:
        flags.append("clip")
    if npf.dur_s < C.NOISE_MIN_S:
        flags.append("short")
    if len(fl) >= 10 and float(np.percentile(fl, 95) - np.percentile(fl, 5)) > C.NOISE_MAX_SPREAD_DB:
        flags.append("unsteady")
    npf.flags = flags
    npf.ok = not flags
    return npf


class NoiseCtx:
    """What every recording needs from the noise: band floor, A-power, t0 reference, coarse floor."""

    def __init__(self, npf, C):
        floor = 10.0 ** (C.ENG_NOISE_FLOOR_DBFS / 10.0)
        nb = int(C.ENG_NBANDS)
        self.npf = npf
        if npf is not None:
            self.pn = npf.pn
            self.pn_coarse = npf.pn_coarse
            self.pa = npf.pa
            self.frame_db = npf.frame_db
            self.level_db = npf.level_db
            self.key = round(npf.frame_db, 2)
        else:
            self.pn = np.full(nb, floor)
            self.pn_coarse = np.full(len(C.ALIGN_BANDS), floor)
            self.pa = None
            self.frame_db = None
            self.level_db = None
            self.key = None


# ════════════════════════════════════════════════════════════════
# 녹음 한 건
# ════════════════════════════════════════════════════════════════
class Rec:
    """One recording with its frame tables and everything derived for the current reference."""

    def __init__(self, rid, label, role, ft, pre_s, meta=None):
        meta = meta or {}
        self.id = str(rid)
        self.label = str(label) if label is not None else str(rid)
        self.role = role
        self.ft = ft
        self.pre_s = float(pre_s)
        # 결과 모양(견본 목록 · 지도 점의 "stored" 칸)을 깨지 않으려고 칸만 남겼다 — 늘 False 다. meta 의 값은 읽지
        # 않는다(녹음에 그 표시를 다는 기능은 뺐다, 2026-12-16 피드백 E2).
        self.stored = False
        self.motor = meta.get("motor")
        self.t0 = 0.0
        self.mode = "head"
        self.ref_db = None
        self.shift = 0.0
        self.align = "none"
        self.ratio = None
        self.origin = 0.0
        self.nseg = 0
        self.st = None
        self.L = None
        self.seg = None
        self.flags = []
        self.env = None
        self.env_hp = None
        self.m0 = 0

    def check(self) -> dict:
        return {"ok": not self.flags, "flags": list(self.flags)}


def prepare(rec: Rec, nctx: NoiseCtx, T, C):
    """t0 against the room noise, checks, envelope; origin = t0 (alignment may move it later)."""
    rec.t0, rec.mode, rec.ref_db = find_t0(rec.ft.fl_db, T.fl_n / T.sr, rec.pre_s, nctx.frame_db, C)
    nseg0 = n_segments(rec.ft, rec.t0, C.ENG_SEG_S)
    rec.flags = check_flags(rec.ft, rec.t0, rec.mode, rec.ref_db, nseg0, T.fl_n / T.sr, C)
    rec.env = envelope50(rec.ft, nctx.pn_coarse, C)
    rec.env_hp = None
    rec.m0 = int(round(rec.t0 / C.ALIGN_ENV_S))
    set_origin(rec, rec.t0, nctx, T, C)


def set_origin(rec: Rec, origin: float, nctx: NoiseCtx, T, C):
    # origin(구간 2부터의 격자)은 녹음 시작 앞이어도 된다 — 구간 1은 t0 에 묶여 짧아질 뿐이다.
    rec.origin = float(max(float(origin), rec.t0 - 0.9 * C.ENG_SEG_S))
    rec.nseg = n_segments(rec.ft, rec.origin, C.ENG_SEG_S)
    rec.st = seg_table(rec.ft, rec.origin, T, C, rec.nseg, start_s=rec.t0)
    rec.L = l_table(rec.st, nctx.pn)
    rec.seg = axis_segments(rec.st, nctx.pa, C)


# ── 미세 정렬 ──────────────────────────────────────────────────
def _corr(a: np.ndarray, b: np.ndarray) -> float:
    """Mean Pearson correlation over the bands that move (flat bands carry no timing)."""
    am = a - a.mean(axis=0)
    bm = b - b.mean(axis=0)
    sa = np.sqrt((am * am).mean(axis=0))
    sb = np.sqrt((bm * bm).mean(axis=0))
    use = (sa > 0.1) & (sb > 0.1)
    if not use.any():
        return 0.0
    r = (am[:, use] * bm[:, use]).mean(axis=0) / (sa[use] * sb[use])
    return float(r.mean())


def env_hp(rec: "Rec", C) -> np.ndarray:
    """Level envelope minus its ALIGN_HP_FRAMES moving average: the slow rise of the run is removed,
    the speed-step edges stay (they are what the 1 s segments must line up on)."""
    if rec.env_hp is None:
        w = int(C.ALIGN_HP_FRAMES)
        E = rec.env
        rec.env_hp = E - ndimage.uniform_filter1d(E, size=w, axis=0, mode="nearest") if w > 1 else E
    return rec.env_hp


def _skip(C) -> int:
    return int(round(C.ALIGN_SKIP_S / C.ALIGN_ENV_S))


def rel_env(rec: "Rec", K: int, C, lag: int = 0) -> np.ndarray:
    """K frames of the high-passed envelope from t0 + ALIGN_SKIP_S (+ lag), edge padded."""
    E = env_hp(rec, C)
    k0 = _skip(C)
    pad = K + abs(lag) + k0 + 2
    Ep = np.pad(E, ((pad, pad + K), (0, 0)), mode="edge")
    a = rec.m0 + k0 + lag + pad
    return Ep[a:a + K]


def align_lag(rec: "Rec", renv: np.ndarray, C):
    """Cross-correlate the recording's envelope with the reference within ±ALIGN_MAX_S.
    Move only when best / second peak >= ALIGN_PEAK_RATIO. -> (lag_frames, ratio|None, ok).

    시작 뒤 ALIGN_SKIP_S 는 비교에서 뺀다 — 시작 '툭' · 회전자 정렬 멈춤이 가장 큰 변화라서 그대로 두면
    상관이 계단이 아니라 시작 소리에 맞춰진다(합성 예시 실측: 계단 시작이 녹음마다 0.2–0.6초 달라
    시작 소리에 맞추면 구간이 어긋난다)."""
    L = int(round(C.ALIGN_MAX_S / C.ALIGN_ENV_S))
    # 비교 창은 이 녹음에 실제로 있는 frame 안에서만(끝을 늘려 붙인 값으로 상관을 재지 않는다)
    K = int(min(len(renv), len(rec.env) - rec.m0 - _skip(C) - L))
    if K < max(4, int(C.ALIGN_MIN_FRAMES)):
        return 0, None, False
    renv = renv[:K]
    c = np.array([_corr(rel_env(rec, K, C, l), renv) for l in range(-L, L + 1)])
    b = int(np.argmax(c))
    best = float(c[b])
    if b == 0 or b == len(c) - 1 or best < C.ALIGN_MIN_CORR:
        return 0, (None if best <= 0 else 1.0), False
    # 둘째 봉우리 = 최고점이 아닌 '진짜' 봉우리(prominence ≥ ALIGN_PEAK_PROM). 최고점 어깨의 잔물결은
    # 봉우리가 아니다(실측: 어깨 위 잔물결 때문에 뚜렷한 최고점이 weak 로 떨어졌다).
    pk, _ = signal.find_peaks(c, prominence=C.ALIGN_PEAK_PROM)
    second = max((float(c[i]) for i in pk if abs(int(i) - b) > 1), default=None)
    ratio = math.inf if (second is None or second <= 1e-3) else best / second
    return b - L, ratio, bool(ratio >= C.ALIGN_PEAK_RATIO)


def ref_env_length(recs, C) -> int:
    L = int(round(C.ALIGN_MAX_S / C.ALIGN_ENV_S))
    if not recs:
        return 0
    return int(min(len(r.env) - r.m0 for r in recs) - L - _skip(C))


def first_row(a: "Rec", b: "Rec") -> int:
    """0 when both takes caught the motor start (quiet head), else 1: segment 1 holds the start sound,
    and a take that began with the motor already running has nothing comparable there."""
    return 0 if (a.mode == "quiet" and b.mode == "quiet") else 1


def q_recs(a: "Rec", b: "Rec", scale: np.ndarray, C, S: int = None) -> float:
    """q between two prepared recordings over their common segments (segment 1 only if both have a start)."""
    S = int(min(len(a.L), len(b.L)) if S is None else min(S, len(a.L), len(b.L)))
    r0 = first_row(a, b)
    if S - r0 <= 0:
        return float("nan")
    return scoring.q_pair(a.L[r0:S], b.L[r0:S], scale, C.BLOCK_LAMBDA, C.BLOCK_SEGS, C.BLOCK_BANDS)


# ════════════════════════════════════════════════════════════════
# 같은 모터 판정
# ════════════════════════════════════════════════════════════════
def same_motor(a: Rec, b: Rec, C) -> bool:
    """Same recording id, same motor name (label or meta 'motor'), or literally the same audio
    (band table identical within DUP_RMS_DB — e.g. an example file played twice)."""
    if a.id == b.id:
        return True
    if a.label and b.label and a.label == b.label:
        return True
    if a.motor is not None and b.motor is not None and str(a.motor) == str(b.motor):
        return True
    S = min(len(a.L), len(b.L))
    if S >= 1:
        d = a.L[:S, :-1] - b.L[:S, :-1]
        if float(np.sqrt(np.mean(d * d))) < C.DUP_RMS_DB:
            return True
    return False


def motor_count(recs: list, C) -> int:
    """Distinct motors among recordings: same_motor pairs are joined (union-find), groups are counted.
    같은 파일을 여러 번 넣은 것 · 같은 motor meta 는 한 대다. 마이크로 같은 모터를 다시 녹음한 것은
    소리가 달라 구분할 수 없다(서버가 알 수 있는 이름이 없다)."""
    parent = list(range(len(recs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(recs)):
        for j in range(i + 1, len(recs)):
            if find(i) != find(j) and same_motor(recs[i], recs[j], C):
                parent[find(i)] = find(j)
    return len({find(i) for i in range(len(recs))})


def representatives(recs: list, C):
    """One recording per motor for the reference math: same_motor groups (union-find); the first recording
    of a group in `recs` (the order apply() got = the setup order) stands for it.
    -> (representatives in order, {copy id: representative id}).
    같은 파일을 여러 번 넣어도 정렬 중앙값 · 척도 · U 에는 한 표만 준다(r86 round 2 K3: 복사본마다 한 표를 주면
    U 가 그 모터 쪽으로 끌리고 다른 녹음의 정렬이 보류로 바뀌었다)."""
    parent = list(range(len(recs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(recs)):
        for j in range(i + 1, len(recs)):
            a, b = find(i), find(j)
            if a != b and same_motor(recs[i], recs[j], C):
                parent[max(a, b)] = min(a, b)          # 뿌리 = 무리에서 가장 앞의 녹음
    reps = [r for i, r in enumerate(recs) if find(i) == i]
    dup_of = {r.id: recs[find(i)].id for i, r in enumerate(recs) if find(i) != i}
    return reps, dup_of


# ════════════════════════════════════════════════════════════════
# 기준
# ════════════════════════════════════════════════════════════════
def demo_state(n_normal: int, n_fault: int, C) -> str:
    """n_normal = distinct normal motors that can open the verdict (build_reference passes the gated count)."""
    if n_normal == 0:
        return "s0" if n_fault == 0 else "s1f"
    if n_normal < C.N_FOR_VERDICT:
        return "diff"
    return "s1n" if n_fault == 0 else "s2"


class Reference:
    """The applied reference (built once per apply(); read-only while analysing)."""

    def __init__(self):
        self.state = "s0"
        self.nctx = None
        self.n_motor = 0           # distinct motors among the used normals (the N_FOR_VERDICT gate counts these)
        self.normals = []          # used normals (one per motor, enough segments after the final alignment)
        self.rejected = []         # normals that failed a check or kept too few segments (shown, never used)
        self.dup_of = {}           # normal id -> id of the normal that stands for the same motor (never used)
        self.faults = []           # usable fault samples (state count, map, nearest fault, proposal)
        self.faults_all = []       # every fault sample, in the order given (listening list)
        self.fault_reason = {}     # fault id -> why an inspection of it would be held (None = usable)
        self.S = None
        self.a = None
        self.a0 = None
        self.renv = None
        self.align_ok_frac = 0.0
        self.dmat = None
        self.d = []
        self.U = None
        self.s_norm = []
        self.s_fault = []
        self.D_fault = []
        self.stats = {}
        self.live_stats = {}       # live(): pooled per-segment values of the base recordings
        self.loud_c = None
        self.summ = {}             # rec id -> axis summary (raw; loud in dBFS)
        self.zs = {}               # rec id -> [5 z]
        self.proposal = {"pos": None, "reason": "few_normals"}
        self.points = []           # map points of the applied set
        self.layout = {}           # mds layout id -> (x, y)
        self.fixed_angles = {}     # polar: id -> fixed angle (used for inside-ring points)
        self.margin_z = [None] * 5
        self.boxes = {}            # normal id -> box against the other normals

    @property
    def n_normal(self):
        return len(self.normals)

    @property
    def n_fault(self):
        return len(self.faults)


def build_reference(nctx: NoiseCtx, normals: list, faults: list, prev_layout: dict, T, C) -> Reference:
    ref = Reference()
    ref.nctx = nctx
    for r in normals:
        prepare(r, nctx, T, C)
    for r in faults:
        prepare(r, nctx, T, C)
    ref.rejected = [r for r in normals if r.flags]
    ref.faults_all = list(faults)
    # ref.state 는 U 와 쓸 수 있는 견본을 정한 뒤에 정한다(아래 '판정 상태')
    nb1 = int(C.ENG_NBANDS) + 1
    ref.a0 = scoring.fixed_scale(nb1, C.SCALE_FLOOR_DB, C.SCALE_FLOOR_IMPACT_DB)

    # ── 기준에 들어갈 정상: 모터마다 한 녹음(K3) → 미세 정렬 → 구간이 모자라면 빼고 다시(K4) ──
    # 정렬은 구간 격자를 뒤로 밀 수 있어서, 녹음 체크(t0 기준 구간 수)를 통과한 정상도 정렬 뒤에는
    # ENG_MIN_SEGS 보다 짧아질 수 있다. 그런 정상 하나가 S 를 줄여 모든 판정을 'segments' 로 막지 않게
    # 그 정상만 빼고(체크 실패 'segments') 남은 정상으로 처음부터 다시 맞춘다.
    cands = [r for r in normals if not r.flags]
    while True:
        ref.normals, ref.dup_of = representatives(cands, C)
        align_normals(ref, T, C)
        short = [r for r in ref.normals if r.nseg < C.ENG_MIN_SEGS]
        if not short:
            break
        for r in short:
            r.flags.append("segments")
            ref.rejected.append(r)
        cands = [r for r in cands if all(r is not s for s in short)]
        for r in cands:
            reset_alignment(r, nctx, T, C)
    n = ref.n_normal
    # 견본도 같은 기준으로 정렬한다
    if ref.renv is not None:
        for r in faults:
            align_to_reference(r, ref, T, C)

    # ── 척도 · 정상 자기 제외 거리 · U ───────────────────────────
    if n >= 1:
        ref.S = int(min(r.nseg for r in ref.normals))
        S = max(ref.S, 0)
        meds = np.stack([np.median(r.L[:S], axis=0) if S > 0 else r.L.mean(axis=0) for r in ref.normals]) \
            if S > 0 else np.zeros((n, nb1))
        ref.a = scoring.scale_vector(meds, n, C.SCALE_FLOOR_DB, C.SCALE_FLOOR_IMPACT_DB)
    else:
        ref.a = ref.a0
    lam, bs, bb = C.BLOCK_LAMBDA, C.BLOCK_SEGS, C.BLOCK_BANDS
    if n >= 2 and ref.S and ref.S > 0:
        S = ref.S
        dm = np.full((n, n), np.inf)
        for i in range(n):
            for j in range(i + 1, n):
                if same_motor(ref.normals[i], ref.normals[j], C):
                    continue
                q = q_recs(ref.normals[i], ref.normals[j], ref.a, C, S)
                dm[i, j] = dm[j, i] = q if math.isfinite(q) else np.inf
        ref.dmat = dm
        d = dm.min(axis=1)
        ref.d = [float(x) if math.isfinite(x) else None for x in d]
        fin = [x for x in ref.d if x is not None]
        ref.U = max(float(np.median(fin)), C.U_FLOOR) if fin else None
    else:
        ref.d = [None] * n
        ref.U = None
    ref.s_norm = [(x / ref.U) if (x is not None and ref.U) else None for x in ref.d]

    # ── 판정 상태 ─────────────────────────────────────────────
    # 정상 녹음 수가 아니라 서로 다른 정상 모터 수로 연다(같은 파일 다섯 번 = 한 대).
    # U 가 없으면(서로 견줄 수 있는 정상 쌍이 없으면) 판정 상태가 아니다 → 정상이 있으면 diff.
    ref.n_motor = motor_count(ref.normals, C) if n else 0
    n_gate = ref.n_motor if ref.U is not None else min(ref.n_motor, int(C.N_FOR_VERDICT) - 1)

    # 견본 — 검사였다면 보류됐을 견본(녹음 체크 실패, 판정 기준이 있으면 공통 구간 부족 · 정렬 보류)은
    # 듣기용으로만 남기고 점수 · 상태 대수 · 가장 닮은 견본 · 자리 제안 · 지도에서 뺀다(K2: 같은 녹음이
    # 검사로는 '견줄 수 없음' 인데 견본으로는 '범위 밖' 으로 세어지지 않게)
    verdict_ref = n_gate >= int(C.N_FOR_VERDICT)
    usable, ref.D_fault, ref.fault_reason = [], [], {}
    for f in faults:
        D = distance_to_normals(f, ref, C, exclude=())[0] if (n >= 1 and ref.S and not f.flags) else None
        why = fault_hold(f, D, ref, verdict_ref, C)
        ref.fault_reason[f.id] = why
        if why is None:
            usable.append(f)
            ref.D_fault.append(D)
    ref.faults = usable
    ref.s_fault = [(D / ref.U) if (D is not None and ref.U) else None for D in ref.D_fault]
    ref.state = demo_state(n_gate, ref.n_fault, C)

    # ── 5축 기준 ──────────────────────────────────────────────
    _axis_reference(ref, C)

    # ── 자리 제안 ─────────────────────────────────────────────
    ref.proposal = propose(ref, C)

    # ── 정상끼리 견준 '다른 부분'(셋업 카드) ───────────────────
    if n >= 2 and ref.S:
        for i, r in enumerate(ref.normals):
            others = [o for j, o in enumerate(ref.normals) if j != i and not same_motor(r, o, C)]
            if not others:
                continue
            qs = [q_recs(r, o, ref.a, C, ref.S) for o in others]
            near = others[int(np.argmin(qs))]
            _, box = scoring.diff_map(r.L[:ref.S], [o.L[:ref.S] for o in others], near.L[:ref.S],
                                      T.edges, C.DIFF_MARGIN_DB)
            ref.boxes[r.id] = box

    # ── 지도 ─────────────────────────────────────────────────
    ref.points, ref.layout, ref.fixed_angles = applied_map(ref, prev_layout, T, C)
    return ref


def align_normals(ref: Reference, T, C):
    """Fine alignment of ref.normals among themselves -> ref.renv, ref.align_ok_frac and each normal's origin.
    정상마다 '나머지 정상들의 중앙 envelope' 에 맞추고, 맞춘 결과로 중앙을 다시 만들어 몇 번 되풀이한다
    (처음 중앙은 서로 어긋난 envelope 의 중앙이라 계단 모서리가 뭉개져 있다)."""
    ref.renv = None
    ref.align_ok_frac = 0.0
    n = ref.n_normal
    if n < 1:
        return
    K = ref_env_length(ref.normals, C)
    if K < C.ALIGN_MIN_FRAMES:
        return
    if n >= 2:
        lags = [0] * n
        for _ in range(int(C.ALIGN_ITER)):
            new = []
            for i, r in enumerate(ref.normals):
                others = np.median(np.stack([rel_env(o, K, C, lags[j]) for j, o in enumerate(ref.normals)
                                             if j != i]), axis=0)
                lag, ratio, ok = align_lag(r, others, C)
                r.ratio = ratio
                r.align = "ok" if ok else "weak"
                new.append(lag if ok else 0)
            if new == lags:
                break
            lags = new
        for r, lg in zip(ref.normals, lags):
            r.shift = lg * C.ALIGN_ENV_S
            if lg:
                set_origin(r, r.t0 + r.shift, ref.nctx, T, C)
        ref.renv = np.median(np.stack([rel_env(r, K, C, lg) for r, lg in zip(ref.normals, lags)]), axis=0)
        ref.align_ok_frac = float(np.mean([r.align == "ok" for r in ref.normals]))
    else:
        ref.renv = rel_env(ref.normals[0], K, C)
        ref.normals[0].align = "none"


def reset_alignment(rec: Rec, nctx: NoiseCtx, T, C):
    """Undo a previous alignment (origin back to t0, as prepare() left it) before the normals are aligned again."""
    rec.shift = 0.0
    rec.align = "none"
    rec.ratio = None
    set_origin(rec, rec.t0, nctx, T, C)


def fault_hold(f: Rec, D, ref: Reference, verdict_ref: bool, C):
    """Why an inspection of this fault sample's audio would be held, by the verdict's own rules
    (engine._verdict, same order): a failed recording check; with a verdict reference (s1n · s2) also no
    comparable normal or too few common segments ('segments') and a weak alignment while the normals align
    well ('align'). None = usable sample."""
    why = next((k for k in HOLD_ORDER if k in f.flags), None) or (f.flags[0] if f.flags else None)
    if why is not None or not verdict_ref:
        return why
    if D is None or int(min(f.nseg, ref.S or 0)) < C.ENG_MIN_SEGS:
        return "segments"
    if f.align == "weak" and ref.align_ok_frac >= C.ALIGN_HOLD_OK_FRAC:
        return "align"
    return None


def align_to_reference(rec: Rec, ref: Reference, T, C):
    """Fine alignment of one recording (test or fault sample) onto the reference envelope."""
    if ref.renv is None:
        rec.align = "none"
        rec.shift = 0.0
        return
    lag, ratio, ok = align_lag(rec, ref.renv, C)
    rec.ratio = ratio
    rec.align = "ok" if ok else "weak"
    rec.shift = lag * C.ALIGN_ENV_S if ok else 0.0
    if ok and lag:
        set_origin(rec, rec.t0 + rec.shift, ref.nctx, T, C)


def eligible_normals(rec: Rec, ref: Reference, C, exclude=()) -> list:
    ex = set(str(e) for e in exclude)
    return [i for i, nrm in enumerate(ref.normals)
            if nrm.id not in ex and not same_motor(rec, nrm, C)]


def distance_to_normals(rec: Rec, ref: Reference, C, exclude=()):
    """D(x) = min_i q(x, i) over eligible normals -> (D | None, i* | None, S, eligible indices)."""
    elig = eligible_normals(rec, ref, C, exclude)
    if not elig or not ref.S:
        return None, None, 0, elig
    S = int(min(rec.nseg, ref.S))
    if S <= 0:
        return None, None, 0, elig
    q = np.full(len(elig), np.inf)
    for r0 in (0, 1):                               # 구간 1(시작)은 둘 다 시작을 잡았을 때만 견준다
        grp = [k for k, i in enumerate(elig) if first_row(rec, ref.normals[i]) == r0]
        if not grp or S - r0 <= 0:
            continue
        Ls = np.stack([ref.normals[elig[k]].L[r0:S] for k in grp])
        q[grp] = scoring.q_many(rec.L[r0:S], Ls, ref.a, C.BLOCK_LAMBDA, C.BLOCK_SEGS, C.BLOCK_BANDS)
    if not np.isfinite(q).any():
        return None, None, S, elig
    k = int(np.argmin(q))
    return float(q[k]), elig[k], S, elig


# ── 5축 기준 ──────────────────────────────────────────────────
def rec_summary(rec: Rec, S: int) -> dict:
    return summarise(rec.seg, S)


def _axis_reference(ref: Reference, C):
    n = ref.n_normal
    if n >= 1 and ref.S:
        base = ref.normals
        S = ref.S
        edges = ref.state in ("s1n", "s2")         # 점선은 판정 상태에서만(서로 다른 정상 모터 수 기준)
    elif ref.n_fault >= 1:
        base = ref.faults
        S = None
        edges = False
    else:
        base, S, edges = [], None, False
    for r in ref.normals + ref.faults:
        Sr = min(r.nseg, ref.S) if (ref.S and r.nseg) else r.nseg
        ref.summ[r.id] = rec_summary(r, Sr)
    ref.stats = {}
    ref.loud_c = None
    if not base:
        return
    louds = [ref.summ[r.id]["loud"] for r in base if ref.summ[r.id]["loud"] is not None]
    ref.loud_c = float(np.median(louds)) if louds else None
    for k in AXES:
        vals = [axis_value(ref.summ[r.id], k, ref.loud_c) for r in base]
        ref.stats[k] = scoring.axis_stat(vals, C.AXIS_FLOOR[k], C.AXIS_SIDE[k], C.AXIS_MARGIN_K, edges)
    ref.margin_z = [(ref.stats[k]["margin"] / ref.stats[k]["spread"]) if ref.stats.get(k) else None
                    for k in AXES]
    # 실시간 1초 막대는 녹음 요약값이 아니라 기준 녹음들의 '구간 값' 전체와 견준다 — 계단마다 소리가
    # 달라지는 것까지 정상 변동으로 쳐야 정상 모터의 실시간 막대가 가운데 근처에 머문다.
    for k in AXES:
        pooled = []
        for r in base:
            Sr = min(r.nseg, S) if S else r.nseg
            v = np.asarray(r.seg[k][:Sr], dtype=np.float64)
            if k == "loud" and ref.loud_c is not None:
                v = v - ref.loud_c
            pooled.extend(float(t) for t in v if np.isfinite(t))
        ref.live_stats[k] = scoring.axis_stat(pooled, C.AXIS_FLOOR[k], C.AXIS_SIDE[k], C.AXIS_MARGIN_K, False)
    for r in ref.normals + ref.faults:
        ref.zs[r.id] = [scoring.axis_z(axis_value(ref.summ[r.id], k, ref.loud_c), ref.stats.get(k))
                        for k in AXES]


def axis_value(summary: dict, key: str, loud_c):
    v = summary.get(key)
    if v is None:
        return None
    if key == "loud" and loud_c is not None:
        return v - loud_c
    return v


# ── 자리 제안 ─────────────────────────────────────────────────
def propose(ref: Reference, C) -> dict:
    """Among dial positions that leave every normal (self-excluded score) inside, the one that puts the
    most fault samples outside; tie -> the looser one. Only a proposal. Reasons:
      few_normals — not a verdict state (fewer than N_FOR_VERDICT distinct normal motors, or no U)
      no_faults   — no usable sample with a score (none registered, or an inspection would hold every one)
      none        — no position keeps every normal inside
      no_split    — the positions that keep every normal inside put no sample outside
      ok          — pos = the proposed position"""
    if ref.state not in ("s1n", "s2") or ref.U is None:
        return {"pos": None, "reason": "few_normals"}
    if not any(s is not None for s in ref.s_fault):
        return {"pos": None, "reason": "no_faults"}
    cands = []
    for p in C.DIAL_POS:
        ring = float(C.DIAL_RINGS[p])
        n_out = sum(1 for s in ref.s_norm if s is not None and s > ring)
        f_out = sum(1 for s in ref.s_fault if s is not None and s > ring)
        if n_out == 0:
            cands.append((f_out, ring, p))
    if not cands:
        return {"pos": None, "reason": "none"}
    best = max(cands, key=lambda t: (t[0], t[1]))
    if best[0] == 0:
        return {"pos": None, "reason": "no_split"}
    return {"pos": int(best[2]), "reason": "ok"}


# ── 지도(적용된 녹음들) ───────────────────────────────────────
def map_rings(C) -> dict:
    return {str(p): float(C.DIAL_RINGS[p]) for p in C.DIAL_POS}


def strict_ring(C) -> float:
    return float(min(C.DIAL_RINGS.values()))


def applied_map(ref: Reference, prev_layout: dict, T, C):
    """Points of the applied set. polar (verdict states s1n · s2: distinct normal motors >= N_FOR_VERDICT
    and a finite U): r = score, angle from the axes; mds (diff · faults only): classical MDS of the
    pairwise distance; empty otherwise."""
    recs = ref.normals + ref.faults
    if ref.state == "s0" or not recs:
        return [], {}, {}
    if ref.state in ("s1n", "s2"):
        labels = [r.label for r in recs]
        fixed = scoring.spread_angles(labels, C.MAP_SPREAD_START_DEG)
        fixed_by_id = {recs[i].id: a for i, a in fixed.items()}
        nbr = scoring.neighbours(C.AXES, C.MAP_AXIS_DEG)
        pts = []
        s_all = list(ref.s_norm) + list(ref.s_fault)
        for i, r in enumerate(recs):
            s = s_all[i]
            deg, has = None, False
            if s is not None and s > strict_ring(C):
                deg, has = scoring.polar_dir(ref.zs.get(r.id, [None] * 5), ref.margin_z, C.AXES,
                                             C.MAP_AXIS_DEG, nbr, C.MAP_TILT_MAX_DEG)
            if not has:
                deg = fixed_by_id[r.id]
            pts.append(point(r, "normal" if i < ref.n_normal else "fault", score=s, deg=deg, dirf=has))
        return pts, {}, fixed_by_id
    # mds
    D = pair_matrix(recs, ref.a0, C)
    lay = scoring.mds_layout(D, [r.id for r in recs], [r.label for r in recs], prev_layout)
    pts = [point(r, "normal" if i < ref.n_normal else "fault", x=lay[r.id][0], y=lay[r.id][1])
           for i, r in enumerate(recs)]
    return pts, lay, {}


def pair_matrix(recs: list, a: np.ndarray, C) -> np.ndarray:
    """d(x, y) = (q(x,y) + q(y,x)) / 2 with the fixed scale a0 (q is symmetric already)."""
    n = len(recs)
    D = np.zeros((n, n))
    for i in range(n):
        for j in range(i + 1, n):
            q = q_recs(recs[i], recs[j], a, C)
            # 잴 수 없으면 NaN 으로 둔다 — 0 이면 '가장 닮은 쌍' 으로 잘못 뽑히고 지도에서 겹친다.
            # (mds_layout 이 MDS 에만 중앙값으로 채운다)
            D[i, j] = D[j, i] = q if math.isfinite(q) else np.nan
    return D


def same_motor_matrix(recs: list, C) -> np.ndarray:
    """skip[i][j] = same motor (same id/label/motor meta, or identical audio) — never a 'pair' on the map."""
    n = len(recs)
    S = np.zeros((n, n), dtype=bool)
    for i in range(n):
        for j in range(i + 1, n):
            S[i, j] = S[j, i] = same_motor(recs[i], recs[j], C)
    return S


def point(rec: Rec, role: str, score=None, deg=None, dirf=False, x=None, y=None) -> dict:
    """One map point (ARCH §5.4): polar uses r/deg/dir, mds uses x/y; the unused pair stays null."""
    return {"id": rec.id, "label": rec.label, "role": role, "stored": bool(rec.stored),
            "r": scoring.rnd(score, 3), "deg": scoring.rnd(deg, 1), "dir": bool(dirf),
            "x": scoring.rnd(x, 4), "y": scoring.rnd(y, 4)}

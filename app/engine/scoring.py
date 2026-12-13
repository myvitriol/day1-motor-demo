"""Scoring and placement: q / D / s, difference map + box, axis statistics, polar direction, MDS layout.

판정은 점수 하나(s = D / U)다. 5축 · 차이 지도 · 지도 방향은 설명일 뿐 판정에 들어가지 않는다.
"""
import math

import numpy as np

from . import dsp

UNITS = {"wobble": "%", "tone": "dB", "loud": "dB", "sharp": "dB", "perc": "%"}
ROUND = {"wobble": 3, "tone": 2, "loud": 2, "sharp": 2, "perc": 2}


def rnd(x, nd=3):
    """float with nd decimals, or None for missing / non-finite (JSON never sees NaN)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, nd)


# ════════════════════════════════════════════════════════════════
# 거리 q
# ════════════════════════════════════════════════════════════════
def _block_max(e2: np.ndarray, bs: int, bb: int) -> np.ndarray:
    """max over sliding (bs segments × bb rows) blocks of the block RMS. e2 [n, S, R] -> [n]."""
    n, S, R = e2.shape
    bs = max(1, min(bs, S))
    bb = max(1, min(bb, R))
    c = np.zeros((n, S + 1, R + 1))
    c[:, 1:, 1:] = e2.cumsum(axis=1).cumsum(axis=2)
    blk = c[:, bs:, bb:] - c[:, :-bs, bb:] - c[:, bs:, :-bb] + c[:, :-bs, :-bb]
    return np.sqrt(np.maximum(blk, 0.0) / (bs * bb)).reshape(n, -1).max(axis=1)


def q_many(Lx: np.ndarray, Ls: np.ndarray, a: np.ndarray, lam: float, bs: int, bb: int) -> np.ndarray:
    """q(x, i) for a stack of tables. Lx [S, 31], Ls [n, S, 31] (same S), a [31] -> [n].

    q = RMS_{t,b}(e) + λ · max_C RMS_C(e),  e = (L_x − L_i) / a_b.
    블록 C = 연속 bs 구간 × bb 대역(30대역 위에서 겹치게) + 충격 행은 연속 bs 구간 × 1행.
    한 정상과 통째로 비교한다(대역마다 다른 정상을 고르지 않는다).
    """
    Ls = np.asarray(Ls, dtype=np.float64)
    if Ls.ndim == 2:
        Ls = Ls[None]
    e = (np.asarray(Lx, dtype=np.float64)[None] - Ls) / a[None, None, :]
    e2 = e * e
    glob = np.sqrt(e2.reshape(e2.shape[0], -1).mean(axis=1))
    nbands = e2.shape[2] - 1
    blk = _block_max(e2[:, :, :nbands], bs, bb)
    imp = _block_max(e2[:, :, nbands:], bs, 1)
    return glob + lam * np.maximum(blk, imp)


def q_pair(La: np.ndarray, Lb: np.ndarray, a: np.ndarray, lam: float, bs: int, bb: int) -> float:
    S = min(len(La), len(Lb))
    if S <= 0:
        return float("nan")
    return float(q_many(La[:S], Lb[:S][None], a, lam, bs, bb)[0])


def scale_vector(Ls_med: np.ndarray, n: int, a0: float, a0_imp: float) -> np.ndarray:
    """a_b = max(1.4826 · MAD_i(median_t L_i[t,b]), a0_b) · sqrt(1 + 1/n).  Ls_med [n, 31]."""
    nb = Ls_med.shape[1]
    floor = np.full(nb, float(a0))
    floor[-1] = float(a0_imp)
    if n >= 2:
        med = np.median(Ls_med, axis=0)
        mad = 1.4826 * np.median(np.abs(Ls_med - med[None, :]), axis=0)
    else:
        mad = np.zeros(nb)
    return np.maximum(mad, floor) * math.sqrt(1.0 + 1.0 / max(n, 1))


def fixed_scale(nb: int, a0: float, a0_imp: float) -> np.ndarray:
    a = np.full(nb, float(a0))
    a[-1] = float(a0_imp)
    return a


# ════════════════════════════════════════════════════════════════
# 차이 지도 · '기준 정상과 다른 부분'
# ════════════════════════════════════════════════════════════════
def diff_map(Lx: np.ndarray, Lrefs: list, Lnear: np.ndarray, edges: np.ndarray, margin: float,
             skip_first: bool = False):
    """Cells (segment t, band b): x > max_i L_i + margin -> +1, x < min_i L_i − margin -> −1.
    Value = x − L_{i*} (nearest normal). Returns (diff dict, box dict | None). Row 0 = lowest band.
    skip_first: the take has no captured start, so segment 1 is left unflagged."""
    S = min([len(Lx), len(Lnear)] + [len(L) for L in Lrefs])
    nb = len(edges) - 1
    if S <= 0 or not Lrefs:
        return None, None
    X = Lx[:S, :nb]
    R = np.stack([L[:S, :nb] for L in Lrefs])
    hi = R.max(axis=0) + margin
    lo = R.min(axis=0) - margin
    val = X - Lnear[:S, :nb]
    flag = np.where(X > hi, 1, np.where(X < lo, -1, 0)).astype(np.int64)
    if skip_first and S > 1:
        flag[0, :] = 0
    diff = {"rows": int(nb), "cols": int(S),
            "f_edges": [round(float(f), 1) for f in edges],
            "val": [[round(float(v), 1) for v in row] for row in val.T],
            "flag": [[int(v) for v in row] for row in flag.T]}
    return diff, _box(val, flag, edges)


def _box(val: np.ndarray, flag: np.ndarray, edges: np.ndarray):
    """Largest 4-connected group of flagged cells (by Σ|value|), one sign per group."""
    best = None
    for sgn in (1, -1):
        lab, n = dsp.components_4(flag == sgn)
        for k in range(1, n + 1):
            m = lab == k
            score = float(np.abs(val[m]).sum())
            if best is None or score > best[0]:
                best = (score, sgn, m)
    if best is None:
        return None
    _, sgn, m = best
    ts, bs = np.nonzero(m)
    return {"f_lo": int(round(float(edges[bs.min()]))), "f_hi": int(round(float(edges[bs.max() + 1]))),
            "seg_lo": int(ts.min()) + 1, "seg_hi": int(ts.max()) + 1,
            "mean_db": round(float(val[m].mean()), 1), "sign": int(sgn)}


# ════════════════════════════════════════════════════════════════
# 5축 기준 통계
# ════════════════════════════════════════════════════════════════
def axis_stat(vals, floor: float, side: str, k_margin: float, edges: bool):
    """Centre = median, spread = max(1.4826·MAD, floor)·sqrt(1+1/n), band = min–max,
    margin = max(k·spread, floor), dashed edges only when `edges` (verdict state s1n · s2: distinct normal
    motors ≥ N_FOR_VERDICT and a finite U)."""
    v = np.array([x for x in vals if x is not None and math.isfinite(x)], dtype=np.float64)
    n = int(v.size)
    if n == 0:
        return None
    c = float(np.median(v))
    spread = max(1.4826 * float(np.median(np.abs(v - c))), float(floor)) * math.sqrt(1.0 + 1.0 / n)
    margin = max(float(k_margin) * spread, float(floor))
    lo, hi = float(v.min()), float(v.max())
    e_hi = hi + margin if edges else None
    e_lo = lo - margin if (edges and side == "both") else None
    return {"center": c, "spread": spread, "band": [lo, hi], "margin": margin,
            "edge": [e_lo, e_hi], "n": n, "side": side}


def axis_z(v, stat):
    if v is None or stat is None or not math.isfinite(v):
        return None
    return (float(v) - stat["center"]) / stat["spread"]


def axis_out(v, stat) -> bool:
    if v is None or stat is None:
        return False
    lo, hi = stat["edge"]
    if hi is not None and v > hi:
        return True
    if lo is not None and v < lo:
        return True
    return False


def axis_object(key, value, aux, stat, ref_vals, trace, side, allow_out=True):
    """One entry of result["axes"] (ARCH §5), all Python types, None for missing."""
    nd = ROUND[key]
    valid = value is not None and math.isfinite(value)
    z = axis_z(value, stat) if valid else None
    st = stat or {}
    band = st.get("band")
    edge = st.get("edge") or [None, None]
    return {"key": key,
            "value": rnd(value, nd) if valid else None,
            "valid": bool(valid),
            "unit": UNITS[key],
            "aux": aux,
            "z": rnd(z, 2),
            "center": rnd(st.get("center"), nd + 1) if stat else None,
            "spread": rnd(st.get("spread"), nd + 1) if stat else None,
            "band": [rnd(band[0], nd), rnd(band[1], nd)] if band else None,
            "edge": [rnd(edge[0], nd), rnd(edge[1], nd)],
            "side": side,
            "out": bool(allow_out and valid and axis_out(value, stat)),
            "ref": [rnd(x, nd) for x in ref_vals],
            "trace": [rnd(x, nd) for x in trace]}


# ════════════════════════════════════════════════════════════════
# 지도: 극좌표 방향
# ════════════════════════════════════════════════════════════════
def neighbours(axes, axis_deg: dict) -> dict:
    """The two spokes next to each axis around the circle (computed from the angles, not hard-coded)."""
    order = sorted(range(len(axes)), key=lambda i: dsp.wrap_deg(axis_deg[axes[i]]))
    n = len(order)
    out = {}
    for p, i in enumerate(order):
        out[i] = (order[(p - 1) % n], order[(p + 1) % n])
    return out


def raised_axes(z, margin_z):
    return [i for i in range(len(z))
            if z[i] is not None and margin_z[i] is not None and z[i] > margin_z[i]]


def polar_dir(z, margin_z, axes, axis_deg: dict, nbr: dict, tilt_max: float):
    """Direction of a point outside the strict ring: spoke of the largest raised axis (z above its margin),
    tilted at most tilt_max toward the larger raised neighbour. (deg, True) or (None, False)."""
    up = raised_axes(z, margin_z)
    if not up:
        return None, False
    k = max(up, key=lambda i: z[i])
    a = float(axis_deg[axes[k]])
    cand = [j for j in nbr[k] if j in up]
    if cand:
        j = max(cand, key=lambda i: z[i])
        tilt = tilt_max * min(1.0, z[j] / max(z[k], 1e-9))
        d = dsp.ang_diff(a, axis_deg[axes[j]])
        a += tilt if d > 0 else -tilt
    return dsp.wrap_deg(a), True


def spread_angles(labels, start: float) -> dict:
    """Fixed angles in name order (inside the strict ring the angle means nothing — only avoid overlap)."""
    order = sorted(range(len(labels)), key=lambda i: dsp.natural_key(labels[i]))
    n = max(1, len(labels))
    return {i: dsp.wrap_deg(start + p * 360.0 / n) for p, i in enumerate(order)}


def gap_angle(angles, start: float) -> float:
    """Middle of the largest empty arc between the given angles (where a new fixed-angle point goes)."""
    if not angles:
        return dsp.wrap_deg(start)
    a = sorted((x % 360.0) for x in angles)
    gaps = [((a[(i + 1) % len(a)] - a[i]) % 360.0 or 360.0, a[i]) for i in range(len(a))]
    g, a0 = max(gaps, key=lambda t: (round(t[0], 6), -t[1]))
    return dsp.wrap_deg(a0 + g / 2.0)


# ════════════════════════════════════════════════════════════════
# 지도: 녹음끼리 (classical MDS + Procrustes)
# ════════════════════════════════════════════════════════════════
def mds_layout(D: np.ndarray, ids: list, labels: list, prev: dict):
    """Classical MDS 2D of the pairwise distance, normalised to the unit disc, then turned (rotation /
    reflection, Procrustes on the shared ids) onto the previous layout so it never flips when a
    recording is added. Returns {id: (x, y)}."""
    n = len(ids)
    if n == 0:
        return {}
    if n == 1:
        return {ids[0]: (0.0, 0.0)}
    if n == 2:
        order = sorted(range(2), key=lambda i: dsp.natural_key(labels[i]))
        X = np.zeros((2, 2))
        X[order[0]] = (-1.0, 0.0)
        X[order[1]] = (1.0, 0.0)
    else:
        # 잴 수 없는 쌍(NaN — 공통 구간 부족 등)은 MDS 에만 '유한한 거리의 중앙값'으로 채운다.
        # 0 으로 채우면 두 점이 겹쳐 '같은 소리' 처럼 보인다.
        D = np.asarray(D, dtype=np.float64)
        if not np.isfinite(D).all():
            fin = D[np.isfinite(D) & (D > 0)]
            D = np.where(np.isfinite(D), D, float(np.median(fin)) if fin.size else 1.0)
            np.fill_diagonal(D, 0.0)
        X = dsp.normalise_layout(dsp.classical_mds(D, 2))
    if prev:
        shared = [i for i, k in enumerate(ids) if k in prev]
        if len(shared) >= 2:
            A = X[shared]
            B = np.array([prev[ids[i]] for i in shared], dtype=np.float64)
            R = dsp.procrustes_rotation(A, B)
            X = X @ R
        elif len(shared) == 1:
            i = shared[0]
            b = np.array(prev[ids[i]], dtype=np.float64)
            if np.linalg.norm(X[i]) > 1e-9 and np.linalg.norm(b) > 1e-9:
                X = X @ dsp.rotation_to(X[i], b)
    return {k: (float(X[i, 0]), float(X[i, 1])) for i, k in enumerate(ids)}


def extreme_pairs(D: np.ndarray, ids: list, skip=None):
    """Most similar and most different pair, read on the distance matrix before projection.
    skip[i][j] = True → that pair is never chosen (same motor — e.g. the same example file inspected
    again; nearest() excludes it too, so the map text and the comparison tabs name the same partner)."""
    n = len(ids)
    if n < 2:
        return None
    iu = np.triu_indices(n, 1)
    d = np.asarray(D, dtype=np.float64)[iu]
    good = np.isfinite(d)
    if skip is not None:
        good &= ~np.asarray(skip, dtype=bool)[iu]
    if not good.any():
        return None
    dn = np.where(good, d, np.inf)
    dx = np.where(good, d, -np.inf)
    i_near, i_far = int(np.argmin(dn)), int(np.argmax(dx))
    return {"near": [ids[iu[0][i_near]], ids[iu[1][i_near]]],
            "far": [ids[iu[0][i_far]], ids[iu[1][i_far]]]}

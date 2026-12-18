"""Scoring and placement helpers: band distance q, part combination, difference view + box, axis statistics,
polar direction, MDS layout, pairs. Pure functions (numpy only, no state).

판정은 통계량 하나(T = rms(G_emb, G_band), embedding 이 없으면 G_band)다. 5축 · 차이 지도 · 지도 방향은 설명일 뿐
판정에 들어가지 않는다(spec §6 · §17).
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
# band-61 거리 q  (30대역 median · 30대역 IQR · 충격 crest median)
# ════════════════════════════════════════════════════════════════
def entry_floor(nb: int, a0: float, a0_iqr: float, a0_imp: float) -> np.ndarray:
    """Scale floors per band-61 entry: band medians · band IQRs · crest."""
    return np.concatenate([np.full(nb, float(a0)), np.full(nb, float(a0_iqr)), [float(a0_imp)]])


def scale_w(unit_vecs, floor: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """w_b = 1 / a_b² on valid entries, 0 elsewhere.
    a_b = max(1.4826 · MAD_b, floor_b) · sqrt(1 + 1/n) over the n unit vectors in force (blocks or motor
    medians). n = 0 (no units: fixed scale) -> a = floor; n = 1 -> MAD = 0."""
    floor = np.asarray(floor, dtype=np.float64)
    n = 0 if unit_vecs is None else int(len(unit_vecs))
    if n >= 2:
        V = np.asarray(unit_vecs, dtype=np.float64)
        med = np.median(V, axis=0)
        mad = 1.4826 * np.median(np.abs(V - med[None, :]), axis=0)
        a = np.maximum(mad, floor) * math.sqrt(1.0 + 1.0 / n)
    elif n == 1:
        a = floor * math.sqrt(2.0)
    else:
        a = floor.copy()
    return np.where(np.asarray(valid, dtype=bool), 1.0 / (a * a), 0.0)


def band_q(X, R, w: np.ndarray, nb: int, lam: float, bb: int, chunk: int = 3_000_000) -> np.ndarray:
    """q(x, r) for every pair. X [m, 2nb+1], R [n, 2nb+1], w = scale_w(...) -> [m, n].

    e_b = (x_b − r_b) / a_b;  q = RMS over the valid entries + λ · max over the blocks of `bb` adjacent
    bands (band-median part only, blocks that hold only valid bands) of the block RMS.
    한 기준 단위와 통째로 견준다(대역마다 다른 단위를 고르지 않는다)."""
    X = np.atleast_2d(np.asarray(X, dtype=np.float64))
    R = np.atleast_2d(np.asarray(R, dtype=np.float64))
    m, n = X.shape[0], R.shape[0]
    out = np.full((m, n), np.nan)
    nvalid = int(np.count_nonzero(w > 0))
    if nvalid == 0 or m == 0 or n == 0:
        return out
    bb = int(max(1, min(bb, nb)))
    vb = (w[:nb] > 0).astype(np.int64)
    cv = np.concatenate([[0], np.cumsum(vb)])
    blk_ok = (cv[bb:] - cv[:-bb]) == bb                      # blocks made of valid bands only
    step = max(1, int(chunk) // max(1, n * X.shape[1]))
    for a in range(0, m, step):
        d = X[a:a + step, None, :] - R[None, :, :]
        e2 = d * d * w[None, None, :]
        q = np.sqrt(e2.sum(axis=-1) / nvalid)
        if blk_ok.any():
            c = np.zeros(e2.shape[:2] + (nb + 1,))
            np.cumsum(e2[:, :, :nb], axis=-1, out=c[:, :, 1:])
            blk = (c[:, :, bb:] - c[:, :, :-bb])[:, :, blk_ok] / bb
            q = q + float(lam) * np.sqrt(np.maximum(blk.max(axis=-1), 0.0))
        out[a:a + step] = q
    return out


def parts_in_use(mode: str, use_emb: bool) -> tuple:
    """Which part distances enter T (spec §17.5): (emb, band) with the embedding, (band) without."""
    if not use_emb or mode == "band":
        return ("band",)
    if mode == "emb":
        return ("emb",)
    return ("emb", "band")


def combine(g: dict, mode: str, use_emb: bool):
    """T from the part ratios g = {"emb": G_emb, "band": G_band} (floats or arrays)."""
    parts = parts_in_use(mode, use_emb)
    if len(parts) == 1:
        return g[parts[0]]
    if mode == "max_emb_band":
        return np.maximum(g["emb"], g["band"])
    return np.sqrt((np.square(g["emb"]) + np.square(g["band"])) / 2.0)


# ════════════════════════════════════════════════════════════════
# 차이 지도 · '기준과 다른 부분'
# ════════════════════════════════════════════════════════════════
def diff_view(X, near, hi, lo, vote, idx, edges: np.ndarray, margin: float, hop_s: float, win_s: float):
    """Rows = bands (row 0 = lowest), columns = the take's windows (idx = their window numbers).
    X [m, nb] band medians of the take's windows, near [m, nb] band medians of each window's nearest
    reference window, hi / lo [m, nb] max / min over the reference windows it may be compared with
    (nan = nothing to compare / band not valid), vote [m] = windows that count (a flagged window is never
    flagged here). Value = x − nearest; flag +1 above hi + margin, −1 below lo − margin.
    -> (diff dict, box | None)."""
    X = np.asarray(X, dtype=np.float64)
    m, nb = X.shape
    idx = [int(i) for i in idx]
    val = X - np.asarray(near, dtype=np.float64)
    val = np.where(np.isfinite(hi) & np.isfinite(lo), val, np.nan)     # band not valid for this comparison -> null
    okc = np.isfinite(val) & np.asarray(vote, dtype=bool)[:, None]
    flag = np.zeros((m, nb), dtype=np.int64)
    with np.errstate(invalid="ignore"):
        flag[okc & (X > hi + margin)] = 1
        flag[okc & (X < lo - margin)] = -1
    diff = {"rows": int(nb), "cols": int(m), "idx": idx,
            "f_edges": [round(float(f), 1) for f in edges],
            "val": [[rnd(v, 1) for v in row] for row in val.T],
            "flag": [[int(v) for v in row] for row in flag.T]}
    return diff, _box(np.nan_to_num(val, nan=0.0), flag, idx, edges, hop_s, win_s)


def _box(val: np.ndarray, flag: np.ndarray, idx: list, edges: np.ndarray, hop_s: float, win_s: float):
    """Largest 4-connected group of flagged cells (by Σ|value|), one sign per group. val/flag [windows, bands].
    win_lo / win_hi are window numbers (not column positions); t_lo_s – t_hi_s is the audio they cover."""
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
    ws, bs = np.nonzero(m)
    w_lo, w_hi = idx[int(ws.min())], idx[int(ws.max())]
    return {"f_lo": int(round(float(edges[bs.min()]))), "f_hi": int(round(float(edges[bs.max() + 1]))),
            "win_lo": w_lo, "win_hi": w_hi,
            "t_lo_s": round(w_lo * float(hop_s), 2), "t_hi_s": round(w_hi * float(hop_s) + float(win_s), 2),
            "mean_db": round(float(val[m].mean()), 1), "sign": int(sgn)}


# ════════════════════════════════════════════════════════════════
# 5축 기준 통계 (설명 층)
# ════════════════════════════════════════════════════════════════
def axis_stat(vals, floor: float, side: str, k_margin: float, edges: bool, min_units: int):
    """Over the units' values (blocks, or motor medians): centre = median, spread = max(1.4826·MAD, floor)
    ·sqrt(1+1/n) with n = finite values, band = min–max, margin = max(k·spread, floor).
    Fewer than `min_units` finite values: centre only (no spread, no band, no z).
    Dashed edges only when `edges` (verdict states): upper edge always, lower edge when side = both."""
    v = np.array([x for x in vals if x is not None and math.isfinite(x)], dtype=np.float64)
    n = int(v.size)
    if n == 0:
        return None
    c = float(np.median(v))
    if n < int(min_units):
        return {"center": c, "spread": None, "band": None, "margin": None, "edge": [None, None],
                "n": n, "side": side}
    spread = max(1.4826 * float(np.median(np.abs(v - c))), float(floor)) * math.sqrt(1.0 + 1.0 / n)
    margin = max(float(k_margin) * spread, float(floor))
    lo, hi = float(v.min()), float(v.max())
    e_hi = hi + margin if edges else None
    e_lo = lo - margin if (edges and side == "both") else None
    return {"center": c, "spread": spread, "band": [lo, hi], "margin": margin,
            "edge": [e_lo, e_hi], "n": n, "side": side}


def axis_z(v, stat):
    if v is None or stat is None or stat.get("spread") is None or not math.isfinite(v):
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


def margin_z(stat):
    """Margin in z units (how far above the centre an axis must sit to count as raised), or None."""
    if not stat or stat.get("spread") is None or stat.get("margin") is None:
        return None
    return stat["margin"] / stat["spread"]


def axis_object(key, value, aux, stat, ref_vals, dist, side, allow_out=True):
    """One entry of result["axes"]: all Python types, None for missing."""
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
            "dist": [rnd(x, nd) for x in dist]}


def top_axis(z, sides, axes):
    """The most deviating axis on its counted side (wobble · tone · perc upward only, loud · sharp both ways).
    -> (key | None, scaled deviation | None)."""
    best_k, best_v = None, None
    for k, zi in zip(axes, z):
        if zi is None or not math.isfinite(zi):
            continue
        dev = abs(zi) if sides.get(k) == "both" else zi
        if best_v is None or dev > best_v:
            best_k, best_v = k, dev
    return best_k, best_v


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


def raised_axes(z, mz):
    return [i for i in range(len(z))
            if z[i] is not None and mz[i] is not None and z[i] > mz[i]]


def polar_dir(z, mz, axes, axis_deg: dict, nbr: dict, tilt_max: float):
    """Direction of a point outside the strict ring: spoke of the largest raised axis (z above its margin),
    tilted at most tilt_max toward the larger raised neighbour. (deg, True) or (None, False)."""
    up = raised_axes(z, mz)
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
        # 잴 수 없는 쌍(NaN)은 MDS 에만 '유한한 거리의 중앙값'으로 채운다. 0 으로 채우면 두 점이 겹쳐
        # '같은 소리' 처럼 보인다.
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
    skip[i][j] = True → that pair is never chosen (same motor, or a take and the reference copy of it)."""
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

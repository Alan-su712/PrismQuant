"""Topological Data Analysis: Takens Delay Embedding & Exact Z_2 Vietoris-Rips H0/H1 Persistence.

Implements Group A.4 of the AI Quant V4.5 Experimental Mathematical Finance Suite:
  1. Causal Takens time-delay phase-space embedding from univariate or multivariate
     market observables;
  2. Exact H_0 connected-component persistence via Prim's Minimum Spanning Tree on the
     pairwise Euclidean distance matrix;
  3. Exact H_1 1-cycle simplicial persistent homology over Z_2 via standard column
     reduction (pivot = max(col), XOR ^= elimination) of the boundary operators d_1 and d_2
     in Vietoris-Rips filtration order (Edelsbrunner-Letscher-Zomorodian);
  4. Persistent L^2 norms, Rucco/Chintakunta persistent Shannon entropy, combined topological
     instability index, and strictly causal day-by-day rolling TDA phase-space monitor.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np


def takens_delay_embedding(
    series_list: Sequence[np.ndarray],
    end_idx: int,
    window: int = 16,
    delay: int = 1,
    embed_dim: int | None = None,
) -> np.ndarray:
    """Construct a strictly causal Takens delay point cloud ending at `end_idx` (inclusive).

    Args:
        series_list: Non-empty sequence of 1D arrays, each of length > end_idx.
        end_idx: Inclusive causal ending index (never accesses any index > end_idx).
        window: Maximum number of embedded points in the returned cloud.
        delay: Time delay tau >= 1 between successive lagged coordinates.
        embed_dim: Number of delay lags per channel (defaults to 3 for a single series,
            2 for multivariate series so phase-space loops are captured cleanly).

    Returns:
        Float64 array of shape (n_points, len(series_list) * m), where
        n_points <= window and strictly zero future samples (> end_idx) are read.
    """
    if len(series_list) == 0:
        raise ValueError("series_list must contain at least one 1D array")
    tau = int(delay)
    win = int(window)
    if tau < 1:
        raise ValueError(f"delay must be >= 1, got {delay}")
    if win < 1:
        raise ValueError(f"window must be >= 1, got {window}")

    arrays = [np.asarray(s, dtype=np.float64).ravel() for s in series_list]
    n_channels = len(arrays)
    m = int(embed_dim) if embed_dim is not None else (3 if n_channels == 1 else 2)
    if m < 1:
        raise ValueError(f"embed_dim must be >= 1, got {m}")

    e_idx = int(end_idx)
    if e_idx < 0:
        return np.empty((0, n_channels * m), dtype=np.float64)
    for idx_s, arr in enumerate(arrays):
        if e_idx >= arr.shape[0]:
            raise ValueError(
                f"end_idx={e_idx} out of bounds for series[{idx_s}] of length {arr.shape[0]}"
            )

    min_anchor = (m - 1) * tau
    start_anchor = max(min_anchor, e_idx - win + 1)
    if start_anchor > e_idx:
        return np.empty((0, n_channels * m), dtype=np.float64)

    anchors = np.arange(start_anchor, e_idx + 1, dtype=np.intp)
    n_pts = anchors.shape[0]
    cloud = np.empty((n_pts, n_channels * m), dtype=np.float64)

    col_idx = 0
    for lag in range(m):
        lag_indices = anchors - lag * tau
        for arr in arrays:
            vals = arr[lag_indices]
            cloud[:, col_idx] = np.where(np.isfinite(vals), vals, 0.0)
            col_idx += 1

    return cloud


def _pairwise_euclidean(points: np.ndarray) -> np.ndarray:
    """Exact symmetric pairwise Euclidean distance matrix with zero diagonal."""
    diff = points[:, None, :] - points[None, :, :]
    dist = np.sqrt(np.sum(diff * diff, axis=-1))
    dist = 0.5 * (dist + dist.T)
    np.fill_diagonal(dist, 0.0)
    return dist


def _prims_mst_h0(dist: np.ndarray) -> list[tuple[float, float]]:
    """Exact H_0 persistence intervals (0.0, death) via Prim's Minimum Spanning Tree."""
    n = dist.shape[0]
    if n < 2:
        return []

    in_mst = [False] * n
    min_edge = [math.inf] * n
    min_edge[0] = 0.0
    deaths: list[float] = []

    for step in range(n):
        u = -1
        best = math.inf
        for v in range(n):
            if not in_mst[v] and min_edge[v] < best:
                best = min_edge[v]
                u = v
        if u < 0:
            break
        in_mst[u] = True
        if step > 0:
            deaths.append(float(best))
        row_u = dist[u]
        for v in range(n):
            if not in_mst[v]:
                d_uv = float(row_u[v])
                if d_uv < min_edge[v]:
                    min_edge[v] = d_uv

    deaths.sort()
    return [(0.0, d) for d in deaths]


def vietoris_rips_h0_h1_persistence(
    point_cloud: np.ndarray,
    max_edge_quantile: float = 0.65,
) -> dict[str, Any]:
    """Compute exact Vietoris-Rips H_0 (Prim MST) and H_1 (Z_2 boundary reduction) persistence.

    Args:
        point_cloud: Array of shape (N, d) representing N points in R^d.
        max_edge_quantile: Quantile in [0.0, 1.0] of pairwise distances used as the
            filtration threshold eps_max for building 1- and 2-simplices.

    Returns:
        Dictionary containing:
            - "h0_intervals": list of (birth, death) pairs for finite H_0 components
            - "h1_intervals": list of (birth, death) pairs for non-trivial H_1 1-cycles
            - "h0_l2_norm": float L^2 norm of H_0 lifetimes
            - "h1_l2_norm": float L^2 norm of H_1 lifetimes
            - "persistent_entropy": float Shannon entropy across H_0 + H_1 lifetimes
            - "instability": float combined topological instability index
    """
    pts = np.asarray(point_cloud, dtype=np.float64)
    if pts.ndim == 1:
        pts = pts[:, None]
    if pts.ndim != 2:
        raise ValueError(f"point_cloud must be 2D (N, d), got shape {pts.shape}")

    n = pts.shape[0]
    if n < 2 or pts.shape[1] == 0:
        return {
            "h0_intervals": [],
            "h1_intervals": [],
            "h0_l2_norm": 0.0,
            "h1_l2_norm": 0.0,
            "persistent_entropy": 0.0,
            "instability": 0.0,
        }

    pts = np.where(np.isfinite(pts), pts, 0.0)
    dist = _pairwise_euclidean(pts)

    # 1. Exact H_0 persistence via Prim's MST
    h0_intervals = _prims_mst_h0(dist)
    h0_lifetimes = [d - b for b, d in h0_intervals if (d - b) > 1e-12]
    h0_l2_norm = float(math.sqrt(sum(x * x for x in h0_lifetimes))) if h0_lifetimes else 0.0

    # 2. Exact H_1 simplicial persistence over Z_2 via standard column reduction on d_1 and d_2
    iu, iv = np.triu_indices(n, k=1)
    upper_dists = dist[iu, iv]
    if upper_dists.size == 0 or float(np.max(upper_dists)) <= 1e-12:
        return {
            "h0_intervals": h0_intervals,
            "h1_intervals": [],
            "h0_l2_norm": h0_l2_norm,
            "h1_l2_norm": 0.0,
            "persistent_entropy": 0.0,
            "instability": h0_l2_norm,
        }

    q = float(np.clip(max_edge_quantile, 0.0, 1.0))
    eps_max = float(np.quantile(upper_dists, q))

    # Filtration-sorted 1-simplices (edges) with length <= eps_max (+ tiny tolerance for quantile rounding)
    edge_tol = eps_max + 1e-12
    edges: list[tuple[float, int, int]] = []
    for idx_pair in range(upper_dists.size):
        w = float(upper_dists[idx_pair])
        if w <= edge_tol:
            edges.append((w, int(iu[idx_pair]), int(iv[idx_pair])))
    edges.sort()

    edge_id: dict[tuple[int, int], int] = {}
    edge_weight: list[float] = []
    adj_mask = [0] * n

    # Standard Z_2 boundary matrix d_1 reduction (columns = 1-simplices, rows = 0-simplices)
    pivots_d1: dict[int, int] = {}
    positive_edges: list[int] = []

    for e_idx, (w, u, v) in enumerate(edges):
        edge_id[(u, v)] = e_idx
        edge_weight.append(w)
        adj_mask[u] |= 1 << v

        col = (1 << u) | (1 << v)
        while col:
            piv = col.bit_length() - 1
            prev = pivots_d1.get(piv)
            if prev is not None:
                col ^= prev
            else:
                pivots_d1[piv] = col
                break
        else:
            # Column reduced to 0 mod 2 => edge closes a new 1-cycle (birth = w)
            positive_edges.append(e_idx)

    # Enumerate all 2-simplices (triangles i < j < k) with all 3 edges present using bitmasks
    triangles: list[tuple[float, int, int, int]] = []
    for i in range(n):
        mi = adj_mask[i]
        m_j = mi
        while m_j:
            lsb_j = m_j & -m_j
            j = lsb_j.bit_length() - 1
            m_j ^= lsb_j

            common = mi & adj_mask[j]
            if not common:
                continue
            e_ij = edge_id[(i, j)]
            w_ij = edge_weight[e_ij]

            while common:
                lsb_k = common & -common
                k = lsb_k.bit_length() - 1
                common ^= lsb_k

                e_ik = edge_id[(i, k)]
                e_jk = edge_id[(j, k)]
                w_tri = max(w_ij, edge_weight[e_ik], edge_weight[e_jk])
                triangles.append((w_tri, e_ij, e_ik, e_jk))

    # Filtration order for 2-simplices
    triangles.sort()

    # Standard Z_2 boundary matrix d_2 reduction (columns = 2-simplices, rows = 1-simplices)
    # Pivot = max(col) = col.bit_length() - 1 enforces the exact Elder Rule!
    pivots_d2: dict[int, int] = {}
    killed_edges: dict[int, float] = {}

    for w_tri, e1, e2, e3 in triangles:
        col = (1 << e1) | (1 << e2) | (1 << e3)
        while col:
            piv = col.bit_length() - 1
            prev = pivots_d2.get(piv)
            if prev is not None:
                col ^= prev
            else:
                pivots_d2[piv] = col
                killed_edges[piv] = w_tri
                break

    # Extract true H_1 persistence intervals (birth, death)
    # Cycles alive past eps_max are truncated at the filtration horizon eps_max.
    h1_intervals: list[tuple[float, float]] = []
    for e_idx in positive_edges:
        birth = edge_weight[e_idx]
        death = killed_edges.get(e_idx, eps_max)
        if death - birth > 1e-12:
            h1_intervals.append((float(birth), float(death)))

    h1_lifetimes = [d - b for b, d in h1_intervals]
    h1_l2_norm = float(math.sqrt(sum(x * x for x in h1_lifetimes))) if h1_lifetimes else 0.0

    # Persistent Shannon entropy over all finite H_0 and H_1 lifetimes
    all_lifetimes = h0_lifetimes + h1_lifetimes
    total_life = sum(all_lifetimes)
    if total_life > 1e-12 and len(all_lifetimes) > 0:
        inv_tot = 1.0 / total_life
        p_ent = 0.0
        for life in all_lifetimes:
            p = life * inv_tot
            if p > 0.0:
                p_ent -= p * math.log(p)
        persistent_entropy = float(max(0.0, p_ent))
    else:
        persistent_entropy = 0.0

    instability = float(math.sqrt(h0_l2_norm * h0_l2_norm + 2.0 * h1_l2_norm * h1_l2_norm))

    return {
        "h0_intervals": h0_intervals,
        "h1_intervals": h1_intervals,
        "h0_l2_norm": h0_l2_norm,
        "h1_l2_norm": h1_l2_norm,
        "persistent_entropy": persistent_entropy,
        "instability": instability,
    }


def compute_rolling_tda_instability(
    q_ret: np.ndarray,
    ret_mat: np.ndarray,
    active_mat: np.ndarray,
    window: int = 16,
) -> dict[str, np.ndarray]:
    """Strictly causal day-by-day Vietoris-Rips H_0/H_1 topological instability monitor.

    Constructs 3 causal market observables (q_ret, 10d rolling benchmark vol,
    cross-sectional active return dispersion), standardizes causally against a
    trailing 63-day baseline, embeds via Takens delay coordinates, and extracts
    exact Z_2 H_0 and H_1 persistent homology summaries.

    Args:
        q_ret: (T,) benchmark return series.
        ret_mat: (T, M) asset return matrix.
        active_mat: (T, M) boolean/numeric tradability mask.
        window: Point-cloud window size (default 16).

    Returns:
        Dictionary with (T,) float64 arrays:
            - "instability": combined topological instability
            - "h0_norm": H_0 persistence L^2 norm
            - "h1_loop_norm": H_1 1-cycle loop persistence L^2 norm
            - "persistent_entropy": persistent Shannon entropy
    """
    q = np.asarray(q_ret, dtype=np.float64).ravel()
    rets = np.asarray(ret_mat, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)

    t_len = q.shape[0]
    if rets.ndim != 2 or rets.shape[0] != t_len or active.shape != rets.shape:
        raise ValueError(
            f"Shape mismatch: q_ret={q.shape}, ret_mat={rets.shape}, active_mat={active.shape}"
        )

    win = max(4, int(window))

    instab_out = np.zeros(t_len, dtype=np.float64)
    h0_out = np.zeros(t_len, dtype=np.float64)
    h1_out = np.zeros(t_len, dtype=np.float64)
    ent_out = np.zeros(t_len, dtype=np.float64)

    if t_len == 0:
        return {
            "instability": instab_out,
            "h0_norm": h0_out,
            "h1_loop_norm": h1_out,
            "persistent_entropy": ent_out,
        }

    q_clean = np.where(np.isfinite(q), q, 0.0)
    valid_r = active & np.isfinite(rets)

    # Strictly causal 3-channel market observable series
    s_ret = q_clean
    s_vol = np.zeros(t_len, dtype=np.float64)
    s_disp = np.zeros(t_len, dtype=np.float64)

    for t in range(t_len):
        w10_start = max(0, t - 9)
        s_vol[t] = float(np.std(q_clean[w10_start : t + 1])) if t > 0 else abs(float(q_clean[t]))
        act_mask = valid_r[t]
        if int(np.sum(act_mask)) >= 2:
            s_disp[t] = float(np.std(rets[t, act_mask]))
        else:
            s_disp[t] = 0.0

    raw_obs = np.column_stack([s_ret, s_vol, s_disp])
    scale_floors = np.array([0.004, 0.0025, 0.004], dtype=np.float64)
    base_win = 63

    # Delay=1, multivariate embed_dim=2 => need at least win + 1 bars so cloud has `win` points
    for t in range(win, t_len):
        b_start = max(0, t - base_win + 1)
        # Strictly causal slice [b_start .. t]
        hist_slice = raw_obs[b_start : t + 1]
        mu = np.mean(hist_slice, axis=0)
        sd = np.maximum(np.std(hist_slice, axis=0), scale_floors)

        # Standardize only the causal window needed for Takens embedding [t - win .. t]
        sub_start = t - win
        sub_std = np.clip((raw_obs[sub_start : t + 1] - mu) / sd, -8.0, 8.0)

        cloud = takens_delay_embedding(
            [sub_std[:, 0], sub_std[:, 1], sub_std[:, 2]],
            end_idx=win,
            window=win,
            delay=1,
            embed_dim=2,
        )
        res = vietoris_rips_h0_h1_persistence(cloud, max_edge_quantile=0.65)
        instab_out[t] = res["instability"]
        h0_out[t] = res["h0_l2_norm"]
        h1_out[t] = res["h1_l2_norm"]
        ent_out[t] = res["persistent_entropy"]

    return {
        "instability": instab_out,
        "h0_norm": h0_out,
        "h1_loop_norm": h1_out,
        "persistent_entropy": ent_out,
    }

"""Gamma analysis and beam parameter calculations."""
from __future__ import annotations

import math

import numpy as np
from scipy.interpolate import interp1d

from .parser import ScanData
from .normalization import normalize


def auto_align_pdd(
    reference: ScanData,
    evaluated: ScanData,
    search_range_mm: float = 20.0,
) -> float:
    """Find the depth shift (mm) to apply to *evaluated* so it best matches *reference*.

    Searches ±search_range_mm in 0.1 mm steps by minimising RMSE over the
    overlapping region.  Returns the shift (positive = deeper / downstream).
    """
    if reference.curve_type != "PDD" or evaluated.curve_type != "PDD":
        return 0.0

    _, ref_doses = normalize(reference)
    _, eval_doses = normalize(evaluated)

    ref_interp = interp1d(
        reference.positions, ref_doses, kind="linear",
        bounds_error=False, fill_value=np.nan,
    )
    eval_interp = interp1d(
        evaluated.positions, eval_doses, kind="linear",
        bounds_error=False, fill_value=np.nan,
    )

    # Fine grid anchored to the reference scan
    fine_grid = np.arange(reference.positions.min(), reference.positions.max(), 0.1)
    ref_fine = ref_interp(fine_grid)

    shifts = np.arange(-search_range_mm, search_range_mm + 0.05, 0.1)
    best_shift = 0.0
    best_rmse = np.inf

    for shift in shifts:
        # Shift evaluated by +shift: query evaluated at (fine_grid - shift)
        eval_fine = eval_interp(fine_grid - shift)
        valid = ~(np.isnan(ref_fine) | np.isnan(eval_fine))
        if valid.sum() < 10:
            continue
        rmse = float(np.sqrt(np.mean((ref_fine[valid] - eval_fine[valid]) ** 2)))
        if rmse < best_rmse:
            best_rmse = rmse
            best_shift = float(shift)

    return round(best_shift, 1)


def pdd_point(scan: ScanData, depth_mm: float, depth_offset: float = 0.0) -> float:
    """Normalised dose (%) at *depth_mm* for a PDD scan.

    *depth_offset* (mm) shifts the position axis before sampling — should match
    whatever shift is applied on the plot so the reported value is consistent
    with what the user sees.
    """
    if scan.curve_type != "PDD" or len(scan.positions) < 2:
        return float("nan")
    _, doses = normalize(scan)
    positions = scan.positions + depth_offset
    f = interp1d(positions, doses, kind="linear", bounds_error=False, fill_value=np.nan)
    return float(f(depth_mm))


def _edge_crossing(pos: np.ndarray, dose: np.ndarray, level: float, side: str) -> float:
    """Interpolated position (mm) where *dose* crosses *level*.

    side='left'  → first crossing left-to-right (rising beam edge).
    side='right' → last crossing left-to-right (falling beam edge).
    """
    crossings: list[float] = []
    above = dose >= level
    for i in range(len(dose) - 1):
        if above[i] != above[i + 1]:
            x0, x1 = float(pos[i]), float(pos[i + 1])
            y0, y1 = float(dose[i]), float(dose[i + 1])
            crossings.append(x0 + (level - y0) / (y1 - y0) * (x1 - x0))
    if not crossings:
        return float("nan")
    return crossings[0] if side == "left" else crossings[-1]


def penumbra(scan: ScanData, low_pct: float = 20.0, high_pct: float = 80.0) -> dict:
    """Left and right penumbra widths (mm) for a profile scan (AAPM TG-45).

    Penumbra = distance between the high_pct% and low_pct% dose crossings on
    each beam edge.  Returns {'left': mm, 'right': mm} — NaN on failure.
    """
    nan = float("nan")
    result = {"left": nan, "right": nan}
    if scan.curve_type == "PDD" or len(scan.positions) < 4:
        return result

    pos, doses = normalize(scan)

    left_low  = _edge_crossing(pos, doses, low_pct,  "left")
    left_high = _edge_crossing(pos, doses, high_pct, "left")
    right_high = _edge_crossing(pos, doses, high_pct, "right")
    right_low  = _edge_crossing(pos, doses, low_pct,  "right")

    if not (math.isnan(left_low) or math.isnan(left_high)):
        result["left"] = round(abs(left_high - left_low), 2)
    if not (math.isnan(right_high) or math.isnan(right_low)):
        result["right"] = round(abs(right_low - right_high), 2)

    return result


def field_size(scan: ScanData, pct: float = 50.0) -> float:
    """Field width (mm) at *pct*% dose level (default 50% → FWHM)."""
    if scan.curve_type == "PDD" or len(scan.positions) < 4:
        return float("nan")
    pos, doses = normalize(scan)
    left  = _edge_crossing(pos, doses, pct, "left")
    right = _edge_crossing(pos, doses, pct, "right")
    if math.isnan(left) or math.isnan(right):
        return float("nan")
    return round(right - left, 2)


def gamma_analysis(
    reference: ScanData,
    evaluated: ScanData,
    dose_criterion: float = 3.0,   # %
    dist_criterion: float = 3.0,   # mm
    dose_threshold: float = 10.0,  # % of max dose
    global_norm: bool = True,
    eval_start_pos: float | None = None,  # restrict evaluation to positions >= this value
) -> dict:
    """1D Gamma analysis comparing reference vs evaluated scan.

    eval_start_pos : if provided, gamma is only evaluated at positions >= this
                     depth (mm).  Used for electron PDDs to exclude the build-up
                     region (pass dMax so only the descending slope is analysed).
                     The full reference curve is still used for DTA searching.

    Returns a dict with: positions, gamma, passing_rate, and summary keys.
    On error returns {'error': message}.
    """
    _, ref_doses = normalize(reference)
    _, eval_doses = normalize(evaluated)
    ref_pos  = reference.positions
    eval_pos = evaluated.positions

    # Overlapping position range
    pos_min = max(ref_pos.min(), eval_pos.min())
    pos_max = min(ref_pos.max(), eval_pos.max())
    if pos_min >= pos_max:
        return {"error": "Scans have no overlapping position range."}

    full_grid = np.arange(pos_min, pos_max, 0.1)

    ref_interp  = interp1d(ref_pos,  ref_doses,  kind="linear", bounds_error=False, fill_value=np.nan)
    eval_interp = interp1d(eval_pos, eval_doses, kind="linear", bounds_error=False, fill_value=np.nan)

    # Reference uses the full grid (needed for DTA search)
    ref_full  = ref_interp(full_grid)
    ref_valid = ~np.isnan(ref_full)
    ref_grid  = full_grid[ref_valid]
    ref_fine  = ref_full[ref_valid]

    # Evaluation grid: optionally restricted to >= eval_start_pos
    if eval_start_pos is not None:
        eval_grid_candidate = full_grid[full_grid >= eval_start_pos]
    else:
        eval_grid_candidate = full_grid

    eval_fine_all = eval_interp(eval_grid_candidate)
    eval_valid    = ~np.isnan(eval_fine_all)
    eval_grid     = eval_grid_candidate[eval_valid]
    eval_fine     = eval_fine_all[eval_valid]

    if len(ref_grid) == 0 or len(eval_grid) == 0:
        return {"error": "No valid overlapping data after interpolation."}

    ref_max = np.max(ref_fine)
    dd  = dose_criterion / 100.0
    dta = dist_criterion

    # Dose threshold mask (applied to evaluated points only)
    threshold_mask = eval_fine >= (dose_threshold / 100.0 * ref_max)

    # Vectorised gamma: shape (N_eval, N_ref)
    if global_norm:
        dose_diff_sq = ((eval_fine[:, None] - ref_fine[None, :]) / (dd * ref_max)) ** 2
    else:
        ref_local    = np.where(ref_fine > 0, ref_fine, 1e-10)
        dose_diff_sq = ((eval_fine[:, None] - ref_fine[None, :]) / (dd * ref_local[None, :])) ** 2

    dist_diff_sq = ((eval_grid[:, None] - ref_grid[None, :]) / dta) ** 2

    gamma = np.sqrt(np.min(dose_diff_sq + dist_diff_sq, axis=1))

    # Mask points below threshold
    gamma[~threshold_mask] = np.nan

    valid_gamma  = gamma[~np.isnan(gamma)]
    n_evaluated  = len(valid_gamma)
    n_passing    = int(np.sum(valid_gamma <= 1.0))
    passing_rate = n_passing / n_evaluated * 100.0 if n_evaluated > 0 else 0.0

    return {
        "positions":      eval_grid,
        "gamma":          gamma,
        "passing_rate":   passing_rate,
        "dose_criterion": dose_criterion,
        "dist_criterion": dist_criterion,
        "dose_threshold": dose_threshold,
        "n_evaluated":    n_evaluated,
        "n_passing":      n_passing,
    }


def symmetry(scan: ScanData, method: str = "IEC") -> float:
    """Symmetry (%) for a profile scan over 80% field interior.

    method='IEC'  : max|D(+x) - D(-x)| / D(CAX) * 100
    method='Ratio': max(D(+x)/D(-x), D(-x)/D(+x)) - 1) * 100
    """
    if scan.curve_type == "PDD":
        return float("nan")

    pos, doses = normalize(scan)
    half_field = min(scan.field_inplane, scan.field_crossplane) / 2.0 * 0.8

    mask = np.abs(pos) <= half_field
    pos_m = pos[mask]
    dose_m = doses[mask]

    if len(pos_m) < 4:
        return float("nan")

    dose_interp = interp1d(pos_m, dose_m, kind="linear", bounds_error=False, fill_value=np.nan)

    positive_pos = pos_m[pos_m > 0]
    if len(positive_pos) == 0:
        return float("nan")

    d_pos = dose_interp(positive_pos)
    d_neg = dose_interp(-positive_pos)

    valid = ~(np.isnan(d_pos) | np.isnan(d_neg))
    if not np.any(valid):
        return float("nan")

    if method == "Ratio":
        d_p = d_pos[valid]
        d_n = d_neg[valid]
        # Avoid division by zero
        safe_n = np.where(d_n != 0, d_n, 1e-10)
        safe_p = np.where(d_p != 0, d_p, 1e-10)
        ratio = np.maximum(d_p / safe_n, d_n / safe_p)
        return float(np.max(ratio - 1.0) * 100.0)

    # IEC (default)
    cax = dose_interp(np.array([0.0]))[0]
    if np.isnan(cax) or cax == 0:
        return float("nan")

    return float(np.max(np.abs(d_pos[valid] - d_neg[valid])) / cax * 100.0)


def flatness(scan: ScanData, method: str = "IEC") -> float:
    """Flatness (%) for a profile scan.

    method='IEC': (Dmax - Dmin) / (Dmax + Dmin) * 100
    method='CAX': (Dmax - Dmin) / D(CAX) * 100
    """
    if scan.curve_type == "PDD":
        return float("nan")

    pos, doses = normalize(scan)
    half_field = min(scan.field_inplane, scan.field_crossplane) / 2.0 * 0.8

    mask = np.abs(pos) <= half_field
    pos_interior = pos[mask]
    dose_interior = doses[mask]

    if len(dose_interior) < 2:
        return float("nan")

    d_max = np.max(dose_interior)
    d_min = np.min(dose_interior)

    if method == "CAX":
        dose_interp = interp1d(pos_interior, dose_interior, kind="linear",
                               bounds_error=False, fill_value=np.nan)
        cax = float(dose_interp(np.array([0.0]))[0])
        if np.isnan(cax) or cax == 0:
            return float("nan")
        return float((d_max - d_min) / cax * 100.0)

    # IEC (default)
    denom = d_max + d_min
    if denom == 0:
        return float("nan")

    return float((d_max - d_min) / denom * 100.0)

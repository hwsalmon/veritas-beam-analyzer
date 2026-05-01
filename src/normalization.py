"""Normalization routines for scan data."""
from __future__ import annotations

import numpy as np
from .parser import ScanData


def normalize(scan: ScanData) -> tuple[np.ndarray, np.ndarray]:
    """Return (positions, normalized_doses).

    PDD: max dose = 100%.
    Profile: central axis (position closest to 0.0) = 100%.
    """
    positions = scan.positions.copy()
    doses = scan.doses.copy()

    if scan.curve_type == "PDD":
        max_dose = np.max(doses) if len(doses) > 0 else 1.0
        if max_dose > 0:
            doses = doses / max_dose * 100.0
    else:
        idx = int(np.argmin(np.abs(positions)))
        cax_dose = doses[idx]
        if cax_dose > 0:
            doses = doses / cax_dose * 100.0

    return positions, doses


def get_dmax(scan: ScanData) -> float:
    """Return depth (mm) at maximum dose for a PDD, sub-mm interpolated."""
    if scan.curve_type != "PDD" or len(scan.positions) < 4:
        return float("nan")

    positions = scan.positions
    doses = scan.doses

    # Only consider non-negative depths for Dmax search
    mask = positions >= 0
    if not np.any(mask):
        mask = np.ones(len(positions), dtype=bool)

    pos_m = positions[mask]
    dose_m = doses[mask]
    idx_max = int(np.argmax(dose_m))

    lo = max(0, idx_max - 5)
    hi = min(len(pos_m) - 1, idx_max + 5)

    if hi - lo < 3:
        return float(pos_m[idx_max])

    try:
        from scipy.interpolate import UnivariateSpline
        k = min(3, hi - lo)
        spl = UnivariateSpline(pos_m[lo : hi + 1], dose_m[lo : hi + 1], s=0, k=k)
        fine = np.linspace(pos_m[lo], pos_m[hi], 1000)
        return float(fine[np.argmax(spl(fine))])
    except Exception:
        return float(pos_m[idx_max])

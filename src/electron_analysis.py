"""
Electron beam depth-ionization to percent depth dose conversion.

Implements:
  - TG-51 / Ding et al. (1995) I50 → R50 formula
  - Burns et al. (1996) water-to-air stopping-power ratio polynomial
  - TG-51 addendum pcav perturbation factor for cylindrical chambers

All positions are in mm (application convention).
"""
from __future__ import annotations

import numpy as np
from scipy.interpolate import CubicSpline

from .parser import ScanData
from .normalization import normalize


# ---------------------------------------------------------------------------
# Physical conversion functions
# ---------------------------------------------------------------------------

def r50_from_i50(i50_mm: float) -> float:
    """Convert I50 (ionization 50% depth) to R50 (dose 50% depth), both in mm.

    Formula: Ding et al., Med. Phys. 22(9), 1995, referenced in TG-51.
        If I50 ≤ 100 mm:  R50 = 1.029 * I50 - 0.6  [in mm]
        If I50 >  100 mm: R50 = 1.059 * I50 - 3.7   [in mm]
    """
    if i50_mm <= 100.0:
        return 1.029 * i50_mm - 0.6
    else:
        return 1.059 * i50_mm - 3.7


def stopping_power_ratio(depth_mm: np.ndarray, r50_mm: float) -> np.ndarray:
    """Depth-dependent water-to-air stopping-power ratio sw,air(z, R50).

    Burns et al. (1996), Med. Phys. 23(3), 383–388.
    Rational polynomial in the dimensionless scaled depth z_r = z / R50.

    Coefficients (Table I, valid for 1 ≤ R50 ≤ 20 cm):
        a0 =  1.0752,  a1 = -0.50279,  a2 =  0.14565,  a3 = -0.026398
        b1 = -0.44566, b2 =  0.13060,  b3 = -0.023580
    """
    z_r = depth_mm / r50_mm   # dimensionless; ratio is unit-independent
    num = (1.0752
           + (-0.50279) * z_r
           + ( 0.14565) * z_r**2
           + (-0.026398) * z_r**3)
    den = (1.0
           + (-0.44566) * z_r
           + ( 0.13060) * z_r**2
           + (-0.023580) * z_r**3)
    return np.clip(num / den, 0.9, 1.15)


def pcav_cylindrical(depth_mm: np.ndarray, r50_mm: float,
                     rcav_mm: float = 3.0) -> np.ndarray:
    """Cavity perturbation correction for a cylindrical ion chamber.

    TG-51 addendum / Ma & Nahum (1993).  For a PTW Semiflex 31010 (rcav = 3 mm):
        pcav(z) ≈ 1 + 0.005 * (z/R50 - 1)

    The scale factor is proportional to rcav.
    """
    scale = 0.005 * (rcav_mm / 3.0)
    z_r = depth_mm / r50_mm
    return np.clip(1.0 + scale * (z_r - 1.0), 0.985, 1.015)


# ---------------------------------------------------------------------------
# Main conversion
# ---------------------------------------------------------------------------

def ionization_to_pdd(
    scan: ScanData,
    apply_pcav: bool = True,
    rcav_mm: float = 3.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Convert a depth-ionization scan to percent depth dose.

    If ``scan.is_pre_converted_pdd`` is True (e.g. AGL reference data that is
    already in dose units), the conversion is skipped and pi == pdd (both are
    just the max-normalised scan).

    Parameters
    ----------
    scan       : ScanData with curve_type == 'PDD' and modality == 'ELECTRONS'
    apply_pcav : apply cylindrical chamber perturbation correction
    rcav_mm    : cavity radius in mm (default 3 mm for PTW Semiflex 31010)

    Returns
    -------
    positions : 1-D ndarray, mm
    pi        : percent ionization (%), max-normalised raw ionization
                (equals pdd when scan is already pre-converted)
    pdd       : percent depth dose (%), after stopping-power conversion
    """
    positions, pi = normalize(scan)   # simple max-normalise → PI curve

    # AGL or otherwise pre-converted data — already in dose units, skip physics
    if scan.is_pre_converted_pdd:
        return positions, pi, pi.copy()

    # Estimate I50 from the raw PI curve for the R50 calculation
    i50_mm = _descending_crossing(positions, pi, 50.0)
    r50_mm = r50_from_i50(i50_mm)

    sw   = stopping_power_ratio(positions, r50_mm)
    pcav = pcav_cylindrical(positions, r50_mm, rcav_mm) if apply_pcav \
           else np.ones_like(positions)

    dose_raw = (pi / 100.0) * sw * pcav
    max_d = dose_raw.max()
    pdd = dose_raw / max_d * 100.0 if max_d > 0 else dose_raw.copy()

    return positions, pi, pdd


# ---------------------------------------------------------------------------
# Metric extraction
# ---------------------------------------------------------------------------

def electron_pdd_metrics(
    scan: ScanData,
    apply_pcav: bool = True,
    rcav_mm: float = 3.0,
) -> dict:
    """Extract all electron beam depth-dose metrics.

    Works on both raw ionization scans (applies Burns et al. conversion) and
    pre-converted PDD scans (AGL data — skips conversion, metrics from PDD directly).

    Returns a dict with:
        i50, r50_analytical       — from TG-51 formula (mm); NaN if pre-converted
        dmax                      — depth of max dose (mm)
        r90, r80, r50             — dose depth crossings on descending side (mm)
        rp                        — practical range via tangent (mm)
        _z_inf, _pdd_inf, _slope  — tangent line parameters for plotting
        positions, pi, pdd        — full curves (arrays, mm / %)
    """
    positions, pi, pdd = ionization_to_pdd(scan, apply_pcav, rcav_mm)

    # Build fine interpolation grids
    cs_pi  = CubicSpline(positions, pi)
    cs_pdd = CubicSpline(positions, pdd)
    fine      = np.linspace(positions[0], positions[-1], 10_000)
    pi_fine   = cs_pi(fine)
    pdd_fine  = cs_pdd(fine)

    # I50 and analytical R50 — only meaningful for raw ionization scans
    if scan.is_pre_converted_pdd:
        i50_mm         = float("nan")
        r50_analytical = float("nan")
    else:
        i50_mm         = _descending_crossing_fine(fine, pi_fine, 50.0)
        r50_analytical = r50_from_i50(i50_mm)

    # dMax (PDD)
    dmax = float(fine[np.argmax(pdd_fine)])

    # R90, R80, R50 from corrected PDD
    r90 = _descending_crossing_fine(fine, pdd_fine, 90.0, dmax)
    r80 = _descending_crossing_fine(fine, pdd_fine, 80.0, dmax)
    r50 = _descending_crossing_fine(fine, pdd_fine, 50.0, dmax)

    # Rp: practical range via tangent at inflection (steepest descent point)
    mask_desc = fine > dmax
    z_desc    = fine[mask_desc]
    pdd_desc  = pdd_fine[mask_desc]
    grad      = np.gradient(pdd_desc, z_desc)
    inf_idx   = int(np.argmin(grad))       # maximum negative slope
    z_inf     = float(z_desc[inf_idx])
    pdd_inf   = float(pdd_desc[inf_idx])
    slope     = float(grad[inf_idx])
    # Tangent intercept with dose = 0:  0 = slope*(Rp - z_inf) + pdd_inf
    rp = z_inf - pdd_inf / slope if slope != 0 else float("nan")

    return {
        "i50":            i50_mm,
        "r50_analytical": r50_analytical,
        "dmax":           dmax,
        "r90":            r90,
        "r80":            r80,
        "r50":            r50,
        "rp":             rp,
        "_z_inf":         z_inf,
        "_pdd_inf":       pdd_inf,
        "_slope":         slope,
        "positions":      positions,
        "pi":             pi,
        "pdd":            pdd,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _descending_crossing(pos: np.ndarray, dose: np.ndarray,
                          target_pct: float) -> float:
    """First descending crossing of *target_pct* past the dose maximum."""
    idx_max  = int(np.argmax(dose))
    dmax_pos = float(pos[idx_max])
    mask = pos > dmax_pos
    z = pos[mask]
    v = dose[mask] - target_pct
    sign_changes = np.where(np.diff(np.sign(v)))[0]
    if len(sign_changes) == 0:
        return float(pos[-1])
    i = sign_changes[0]
    z0, z1 = float(z[i]), float(z[i + 1])
    v0, v1 = float(v[i]), float(v[i + 1])
    return z0 - v0 * (z1 - z0) / (v1 - v0)


def _descending_crossing_fine(fine: np.ndarray, values: np.ndarray,
                               target_pct: float = 50.0,
                               dmax_pos: float | None = None) -> float:
    if dmax_pos is None:
        dmax_pos = float(fine[np.argmax(values)])
    mask = fine > dmax_pos
    z = fine[mask]
    v = values[mask] - target_pct
    sign_changes = np.where(np.diff(np.sign(v)))[0]
    if len(sign_changes) == 0:
        return float("nan")
    i = sign_changes[0]
    z0, z1 = float(z[i]), float(z[i + 1])
    v0, v1 = float(v[i]), float(v[i + 1])
    return z0 - v0 * (z1 - z0) / (v1 - v0)

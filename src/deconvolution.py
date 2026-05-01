"""
Volume-averaging deconvolution for ion chamber beam profile correction.

Background
----------
A large ion chamber (e.g. PTW 31010 Semiflex, cavity diameter ≈ 5.5 mm)
integrates dose over its sensitive volume.  In the penumbra region, where
dose changes rapidly over a few mm, this spatial integration smears the
profile — the measured penumbra is artificially broader than the true one.

Mathematical model
------------------
The measured profile y is modelled as a convolution of the true profile x
with the chamber point-spread function (PSF) h, plus noise n:

    y(r) = (x ⊛ h)(r) + n(r)

A Gaussian PSF is a standard, well-validated approximation for cylindrical
ion chambers:

    h(r) = exp(-r² / (2σ²)) / (σ√(2π)),  with σ = FWHM / (2√(2 ln 2))

Recovery — Wiener deconvolution
--------------------------------
Naive inverse filtering (dividing Y(f) by H(f) in the frequency domain)
amplifies high-frequency noise catastrophically.  The optimal linear
estimator that minimises mean-square error is the Wiener filter:

    X̂(f) = [H*(f) / (|H(f)|² + NSR)] · Y(f)

where NSR = σ_noise² / σ_signal² ≈ 1/SNR is the noise-to-signal power
ratio and acts as Tikhonov regularisation.

Post-smoothing
--------------
Residual ringing from deconvolution is suppressed with a Savitzky-Golay
filter (polynomial least-squares fit over a sliding window), which
preserves peak position and broad shape while attenuating high-frequency
artefacts.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
from scipy.fft import fft, ifft
from scipy.interpolate import interp1d
from scipy.signal import savgol_filter

from .parser import ScanData

# ── Chamber presets (display_name, FWHM mm) ──────────────────────────────────

CHAMBER_PRESETS: list[tuple[str, Optional[float]]] = [
    ("PTW 31010 Semiflex 3D  (FWHM 6.0 mm)",  6.0),
    ("PTW 31013 Semiflex     (FWHM 5.0 mm)",  5.0),
    ("PTW 31014 PinPoint     (FWHM 2.0 mm)",  2.0),
    ("PTW 31016 PinPoint 3D  (FWHM 2.8 mm)",  2.8),
    ("PTW 31021 Semiflex 3D  (FWHM 4.2 mm)",  4.2),
    ("Custom…",                               None),
]


# ── CorrectedScanData ─────────────────────────────────────────────────────────

class CorrectedScanData(ScanData):
    """ScanData subclass carrying a chamber volume-averaging correction."""

    @property
    def short_label(self) -> str:
        return super().short_label + " [corr]"

    @property
    def label(self) -> str:
        return super().label + " [corr]"


class MirrorFilledScanData(ScanData):
    """ScanData subclass where an artifact region has been mirror-filled."""

    @property
    def short_label(self) -> str:
        return super().short_label + " [fill]"

    @property
    def label(self) -> str:
        return super().label + " [fill]"


# ── Internal helpers ──────────────────────────────────────────────────────────

def _gaussian_kernel(grid_step_mm: float, fwhm_mm: float) -> np.ndarray:
    """Return a normalised 1-D Gaussian kernel sampled at *grid_step_mm* mm/sample.

    The kernel is long enough to capture > 99.99 % of the Gaussian (±4σ).
    """
    sigma_mm      = fwhm_mm / (2.0 * math.sqrt(2.0 * math.log(2.0)))
    sigma_samples = sigma_mm / grid_step_mm
    half_w        = int(math.ceil(4.0 * sigma_samples))
    x             = np.arange(-half_w, half_w + 1, dtype=float)
    k             = np.exp(-0.5 * (x / sigma_samples) ** 2)
    k            /= k.sum()
    return k


def _wiener_deconvolve(signal: np.ndarray, kernel: np.ndarray, snr: float) -> np.ndarray:
    """Wiener deconvolution in the frequency domain.

    Parameters
    ----------
    signal : 1-D measured dose profile (uniform grid)
    kernel : chamber PSF, same grid spacing, *not* zero-padded
    snr    : signal-to-noise power ratio (regularisation; higher = less damping)

    Returns
    -------
    Deconvolved profile, same length as *signal*.
    """
    n   = len(signal)
    nsr = 1.0 / snr       # noise-to-signal ratio = Tikhonov regulariser

    # Circularly shift kernel so it is centred on index 0 (FFT convention)
    k_padded = np.zeros(n)
    half = len(kernel) // 2
    k_len = len(kernel)
    k_padded[:k_len - half] = kernel[half:]   # right half → front
    k_padded[-half:]        = kernel[:half]   # left half  → back

    Y     = fft(signal)
    H     = fft(k_padded)
    H_sq  = (H * np.conj(H)).real            # |H(f)|²  (always real)
    X_hat = (np.conj(H) / (H_sq + nsr)) * Y  # Wiener filter

    return np.real(ifft(X_hat))


# ── Public API ────────────────────────────────────────────────────────────────

def correct_profile(
    scan: ScanData,
    chamber_fwhm_mm: float = 6.0,
    snr: float = 200.0,
    sg_window_mm: float = 1.0,
    sg_order: int = 3,
) -> CorrectedScanData:
    """Apply Wiener deconvolution to recover the volume-averaging-free profile.

    Algorithm
    ---------
    1. Resample the raw dose profile onto a uniform 0.1 mm grid.
    2. Build a Gaussian kernel representing the chamber PSF.
    3. Wiener-deconvolve to recover the true profile estimate.
    4. Savitzky-Golay smooth to suppress high-frequency ringing.
    5. Clip any negative artefacts to zero.
    6. Interpolate back to the original measurement positions.

    Parameters
    ----------
    scan            : Source ScanData (profile or PDD).
    chamber_fwhm_mm : Chamber PSF FWHM in mm (e.g. 6.0 for PTW 31010).
    snr             : Wiener SNR parameter.  Higher → sharper but noisier
                      correction.  Typical range: 50–500.
    sg_window_mm    : Savitzky-Golay window width in mm for post-smoothing.
    sg_order        : Savitzky-Golay polynomial order (2–4 recommended).

    Returns
    -------
    CorrectedScanData with corrected doses on the original position grid.
    """
    positions = scan.positions.astype(float)
    doses     = scan.doses.astype(float)

    # 1. Resample to uniform 0.1 mm grid ─────────────────────────────────
    GRID = 0.1  # mm
    uni_pos   = np.arange(positions.min(), positions.max() + GRID * 0.5, GRID)
    interp_in = interp1d(positions, doses, kind="linear",
                         bounds_error=False,
                         fill_value=(doses[0], doses[-1]))
    uni_doses = interp_in(uni_pos)

    # 2. Build Gaussian kernel ─────────────────────────────────────────────
    kernel = _gaussian_kernel(GRID, chamber_fwhm_mm)

    # 3. Wiener deconvolution ─────────────────────────────────────────────
    corrected_uni = _wiener_deconvolve(uni_doses, kernel, snr)

    # 4. Savitzky-Golay post-smoothing ─────────────────────────────────────
    #    Window length must be odd and > polynomial order.
    sg_samples = max(sg_order + 2, int(round(sg_window_mm / GRID)))
    if sg_samples % 2 == 0:
        sg_samples += 1
    corrected_uni = savgol_filter(corrected_uni, sg_samples, sg_order)

    # 5. Clip negative artefacts ──────────────────────────────────────────
    corrected_uni = np.clip(corrected_uni, 0.0, None)

    # 6. Interpolate back to original positions ────────────────────────────
    interp_out = interp1d(
        uni_pos, corrected_uni, kind="linear",
        bounds_error=False,
        fill_value=(float(corrected_uni[0]), float(corrected_uni[-1])),
    )
    corrected_doses = interp_out(positions)

    return CorrectedScanData(
        scan_index             = scan.scan_index,
        curve_type             = scan.curve_type,
        modality               = scan.modality,
        energy                 = scan.energy,
        field_inplane          = scan.field_inplane,
        field_crossplane       = scan.field_crossplane,
        ssd                    = scan.ssd,
        scan_depth             = scan.scan_depth,
        meas_date              = scan.meas_date,
        linac                  = scan.linac,
        detector_name          = scan.detector_name,
        positions              = positions.copy(),
        doses                  = corrected_doses,
        source_file            = scan.source_file,
        is_pre_converted_pdd   = scan.is_pre_converted_pdd,
    )


def mirror_fill_correction(
    scan: ScanData,
    x_start: float,
    x_end: float,
) -> "CorrectedScanData":
    """Replace artifact region [x_start, x_end] with mirrored data from the opposite side.

    The mirrored data is scaled linearly so dose is continuous at both
    boundaries, matching the last-good measured values on either side.

    Parameters
    ----------
    scan    : Source profile ScanData.
    x_start : Inner boundary of the artifact region (mm).
    x_end   : Outer boundary of the artifact region (mm).

    Returns
    -------
    CorrectedScanData with the artifact region replaced.
    """
    positions = scan.positions.astype(float)
    doses     = scan.doses.astype(float)

    dose_interp = interp1d(
        positions, doses, kind="cubic",
        bounds_error=False, fill_value=(float(doses[0]), float(doses[-1])),
    )

    corrected_doses = doses.copy()
    mask = (positions >= x_start) & (positions <= x_end)

    if not mask.any():
        # Nothing to replace — return copy unchanged
        pass
    else:
        # Use an interpolator built ONLY from clean data outside the artifact,
        # so the cubic spline is never influenced by the spike.
        clean_mask = (positions < x_start) | (positions > x_end)
        clean_positions = positions[clean_mask]
        clean_doses     = doses[clean_mask]

        if len(clean_positions) < 2:
            # Fallback: use all data with linear interpolation
            clean_positions = positions
            clean_doses     = doses

        clean_interp = interp1d(
            clean_positions, clean_doses, kind="linear",
            bounds_error=False,
            fill_value=(float(clean_doses[0]), float(clean_doses[-1])),
        )

        # Mirror doses from the clean interpolator (no artifact contamination)
        mirror_doses = clean_interp(-positions[mask])

        # Compute a SINGLE global scale from symmetric good positions well
        # outside the artifact (|x| > outer boundary + 10 mm, away from penumbra).
        margin    = max(10.0, abs(x_end - x_start))
        ref_outer = abs(x_end) + margin
        ref_inner = ref_outer + 20.0  # 20 mm window of symmetric good data
        sym_mask  = (positions >= ref_outer) & (positions <= ref_inner)

        if sym_mask.sum() >= 2:
            sym_pos        = positions[sym_mask]
            sym_measured   = doses[sym_mask]          # measured right-side data
            sym_mirrored   = clean_interp(-sym_pos)   # mirror of right from clean left
            valid          = sym_mirrored > 1e-10
            if valid.any():
                global_scale = float(np.median(sym_measured[valid] / sym_mirrored[valid]))
            else:
                global_scale = 1.0
        else:
            global_scale = 1.0

        corrected_doses[mask] = mirror_doses * global_scale

    return MirrorFilledScanData(
        scan_index             = scan.scan_index,
        curve_type             = scan.curve_type,
        modality               = scan.modality,
        energy                 = scan.energy,
        field_inplane          = scan.field_inplane,
        field_crossplane       = scan.field_crossplane,
        ssd                    = scan.ssd,
        scan_depth             = scan.scan_depth,
        meas_date              = scan.meas_date,
        linac                  = scan.linac,
        detector_name          = scan.detector_name,
        positions              = positions.copy(),
        doses                  = corrected_doses,
        source_file            = scan.source_file,
        is_pre_converted_pdd   = scan.is_pre_converted_pdd,
    )

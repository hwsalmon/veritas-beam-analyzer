"""Central matplotlib plot widget."""
from __future__ import annotations

import io
from typing import Optional

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ..parser import ScanData
from ..normalization import normalize
from ..electron_analysis import ionization_to_pdd, electron_pdd_metrics

_COLORS = [
    "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
    "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
]


def _profile_center(pos: np.ndarray, dose: np.ndarray) -> float:
    """Return the CAX position (mm) as the midpoint of the left/right 50%-dose edges."""
    half = 0.5 * np.max(dose)
    above = np.where(dose >= half)[0]
    if len(above) == 0:
        return 0.0

    # Left 50% crossing — interpolate between point just below and just above half
    li = above[0]
    if li == 0:
        left_pos = float(pos[0])
    else:
        x0, x1 = pos[li - 1], pos[li]
        y0, y1 = dose[li - 1], dose[li]
        left_pos = float(x0 + (half - y0) / (y1 - y0) * (x1 - x0))

    # Right 50% crossing
    ri = above[-1]
    if ri == len(pos) - 1:
        right_pos = float(pos[-1])
    else:
        x0, x1 = pos[ri], pos[ri + 1]
        y0, y1 = dose[ri], dose[ri + 1]
        right_pos = float(x0 + (half - y0) / (y1 - y0) * (x1 - x0))

    return (left_pos + right_pos) / 2.0


class PlotWidget(QWidget):
    auto_align_requested = Signal()
    depth_nudge_requested = Signal(float)   # delta in mm

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._fig = Figure(figsize=(9, 6), constrained_layout=True)
        self._canvas = FigureCanvasQTAgg(self._fig)
        self._toolbar = NavigationToolbar2QT(self._canvas, self)

        # ── Option bar below the matplotlib toolbar ───────────────────────
        opt_bar = QHBoxLayout()
        opt_bar.setContentsMargins(6, 2, 6, 2)
        opt_bar.setSpacing(6)

        self._center_cb = QCheckBox("Auto-center profiles")
        self._center_cb.setToolTip(
            "Shift each profile so its 50%-dose midpoint aligns with 0 mm"
        )
        self._center_cb.setChecked(True)   # on by default for correct analysis
        self._center_cb.toggled.connect(self._on_center_toggled)
        opt_bar.addWidget(self._center_cb)

        # Vertical separator
        sep = QFrame()
        sep.setFrameShape(QFrame.VLine)
        sep.setFrameShadow(QFrame.Sunken)
        opt_bar.addWidget(sep)

        # PDD depth-shift controls (hidden when no PDD scans shown)
        self._pdd_shift_widget = QWidget()
        pdd_row = QHBoxLayout(self._pdd_shift_widget)
        pdd_row.setContentsMargins(0, 0, 0, 0)
        pdd_row.setSpacing(4)

        align_btn = QPushButton("Auto-align Dmax")
        align_btn.setToolTip("Shift the measured PDD to align its Dmax with the reference Dmax")
        align_btn.setFixedHeight(24)
        align_btn.clicked.connect(self.auto_align_requested)
        pdd_row.addWidget(align_btn)

        for text, delta in [("-1.0", -1.0), ("-0.1", -0.1), ("+0.1", 0.1), ("+1.0", 1.0)]:
            btn = QPushButton(text)
            btn.setFixedHeight(24)
            btn.setFixedWidth(44)
            btn.setToolTip(f"Shift measured depth axis by {text} mm")
            btn.clicked.connect(lambda checked=False, d=delta: self.depth_nudge_requested.emit(d))
            pdd_row.addWidget(btn)

        self._shift_offset_lbl = QLabel("0.0 mm")
        self._shift_offset_lbl.setStyleSheet("color: #555; font-size: 10px; min-width: 52px;")
        self._shift_offset_lbl.setToolTip("Current depth offset applied to measured scan")
        pdd_row.addWidget(self._shift_offset_lbl)

        reset_btn = QPushButton("Reset")
        reset_btn.setFixedHeight(24)
        reset_btn.setFixedWidth(44)
        reset_btn.setToolTip("Reset depth offset to 0 mm")
        reset_btn.clicked.connect(lambda: self.depth_nudge_requested.emit(float("nan")))
        pdd_row.addWidget(reset_btn)

        self._pdd_shift_widget.setVisible(False)
        opt_bar.addWidget(self._pdd_shift_widget)

        opt_bar.addStretch()

        self._show_pi_cb = QCheckBox("Show PI curve")
        self._show_pi_cb.setToolTip(
            "Overlay the raw percent-ionization curve (dashed) on electron PDD plots"
        )
        self._show_pi_cb.setChecked(False)   # off by default — cleaner AGL vs PDD comparison
        self._show_pi_cb.toggled.connect(self._on_show_pi_toggled)
        self._show_pi_cb.setVisible(False)   # only shown when electron PDDs are loaded
        opt_bar.addWidget(self._show_pi_cb)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.VLine)
        sep2.setFrameShadow(QFrame.Sunken)
        self._pi_sep = sep2
        self._pi_sep.setVisible(False)
        opt_bar.addWidget(self._pi_sep)

        self._focus_cb = QCheckBox("Focus: Ref/Eval only")
        self._focus_cb.setToolTip(
            "Show only the Reference and Evaluated scans on the plot"
        )
        self._focus_cb.toggled.connect(self._on_focus_toggled)
        opt_bar.addWidget(self._focus_cb)

        layout.addWidget(self._toolbar)
        layout.addLayout(opt_bar)
        layout.addWidget(self._canvas)

        self._ax_dose: Optional[object] = None
        self._ax_gammas: list = []                  # one axes per gamma subplot
        self._gamma_results: list[tuple[str, dict]] = []  # (depth_label, result)
        self._current_scans: list[ScanData] = []
        self._color_map: dict[int, str] = {}
        self._center_profiles: bool = True
        self._show_pi: bool = False
        self._depth_offsets: dict[int, float] = {}
        self._focus_mode: bool = False
        self._focus_pair: tuple = (None, None)

        self._init_axes(n_gamma=0)

    # ── Public API ───────────────────────────────────────────────────────

    def set_color_map(self, color_map: dict[int, str]) -> None:
        self._color_map = color_map

    def set_depth_offsets(self, offsets: dict[int, float]) -> None:
        self._depth_offsets = offsets

    def set_pdd_shift_controls(self, visible: bool, offset: float = 0.0) -> None:
        """Show or hide the PDD depth-shift toolbar and update the offset display."""
        self._pdd_shift_widget.setVisible(visible)
        self._shift_offset_lbl.setText(f"{offset:+.1f} mm")

    def _on_center_toggled(self, checked: bool) -> None:
        self._center_profiles = checked
        self.plot_scans(self._current_scans)

    def _on_show_pi_toggled(self, checked: bool) -> None:
        self._show_pi = checked
        self.plot_scans(self._current_scans)

    def _on_focus_toggled(self, checked: bool) -> None:
        self._focus_mode = checked
        self.plot_scans(self._current_scans)

    def set_focus_pair(self, ref, eval_scan) -> None:
        self._focus_pair = (ref, eval_scan)

    def get_adjusted_positions(self, scan: ScanData) -> np.ndarray:
        """Return the position array with the same shift/centering applied as on the plot."""
        if scan.is_electron and scan.curve_type == "PDD":
            try:
                pos, _pi, _pdd = ionization_to_pdd(scan)
            except Exception:
                pos, _ = normalize(scan)
        else:
            pos, dose = normalize(scan)
            if scan.curve_type not in ("PDD",) and self._center_profiles and scan.curve_type in (
                "INPLANE_PROFILE", "CROSSPLANE_PROFILE"
            ):
                pos = pos - _profile_center(pos, dose)

        if scan.curve_type == "PDD":
            offset = self._depth_offsets.get(id(scan), 0.0)
            if offset != 0.0:
                pos = pos + offset
        return pos

    def plot_scans(self, scans: list[ScanData], color_map: dict[int, str] | None = None) -> None:
        self._current_scans = scans
        if color_map is not None:
            self._color_map = color_map

        if self._focus_mode:
            pair = [s for s in [self._focus_pair[0], self._focus_pair[1]] if s is not None]
            scans = pair if pair else scans

        self._init_axes(n_gamma=len(self._gamma_results))
        self._draw_scans(scans)

        for i, (label, result) in enumerate(self._gamma_results):
            self._render_gamma_on_axes(self._ax_gammas[i], result, title_label=label)

        self._canvas.draw_idle()

    def plot_gamma(self, gamma_result: dict, label: str = "") -> None:
        """Show a single gamma subplot (manual run)."""
        self._gamma_results = [(label, gamma_result)]
        self._init_axes(n_gamma=1)
        self._draw_scans(self._current_scans)
        self._render_gamma_on_axes(self._ax_gammas[0], gamma_result, title_label=label)
        self._canvas.draw_idle()

    def plot_multi_gamma(
        self,
        results: list[tuple[str, dict]],
        scans: list[ScanData] | None = None,
        color_map: dict[int, str] | None = None,
    ) -> None:
        """Show one gamma subplot per depth pair; also redraws the dose plot."""
        self._gamma_results = results
        self.plot_scans(
            scans if scans is not None else self._current_scans,
            color_map,
        )

    def clear_gamma(self) -> None:
        self._gamma_results = []
        self.plot_scans(self._current_scans)

    def get_plot_image(self) -> Optional[bytes]:
        buf = io.BytesIO()
        self._fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
        buf.seek(0)
        return buf.read()

    def get_dose_plot_image(self) -> Optional[bytes]:
        """Return a dose-curves-only PNG (no gamma subplots) for PDF embedding."""
        scans = self._current_scans
        if not scans:
            return None

        fig2 = Figure(figsize=(9, 6.5), constrained_layout=True)
        ax2  = fig2.add_subplot(111)

        for i, scan in enumerate(scans):
            color  = self._color_map.get(id(scan), _COLORS[i % len(_COLORS)])
            offset = self._depth_offsets.get(id(scan), 0.0)
            label  = scan.short_label

            if scan.is_electron and scan.curve_type == "PDD":
                try:
                    pos, pi, pdd = ionization_to_pdd(scan)
                except Exception:
                    pos, pdd = normalize(scan)
                    pi = None
                if offset != 0.0:
                    pos = pos + offset
                pdd_label = label if scan.is_pre_converted_pdd else label + " [PDD]"
                ax2.plot(pos, pdd, color=color, linewidth=1.6, label=pdd_label)
                if pi is not None and not scan.is_pre_converted_pdd:
                    ax2.plot(pos, pi, color=color, linewidth=1.0,
                             linestyle="--", alpha=0.45, label=label + " [PI]")
                try:
                    m = electron_pdd_metrics(scan)
                    alpha_scale = 0.4 if scan.is_pre_converted_pdd else 1.0
                    _draw_electron_markers(ax2, m, color, offset,
                                          alpha_scale=alpha_scale)
                except Exception:
                    pass
            else:
                pos, dose = normalize(scan)
                if scan.curve_type == "PDD":
                    if offset != 0.0:
                        pos = pos + offset
                elif self._center_profiles:
                    pos = pos - _profile_center(pos, dose)
                ax2.plot(pos, dose, color=color, linewidth=1.6, label=label)

        types = {s.curve_type for s in scans}
        ct = next(iter(types))
        ax2.set_ylabel("Relative Dose (%)")
        ax2.grid(True, alpha=0.3)
        if ct == "PDD":
            ax2.set_xlabel("Depth (mm)")
            ax2.set_title("Percentage Depth Dose (PDD)")
        else:
            ax2.set_xlabel("Off-axis Distance (mm)")
            ax2.set_title("Inplane Beam Profile" if ct == "INPLANE_PROFILE"
                          else "Crossplane Beam Profile")
            ax2.axvline(0, color="#95a5a6", linestyle=":", linewidth=1.0)
        ax2.legend(fontsize=8, loc="best")

        buf = io.BytesIO()
        fig2.savefig(buf, format="png", dpi=150, bbox_inches="tight")
        buf.seek(0)
        return buf.read()

    def get_gamma_image(self) -> Optional[bytes]:
        if not self._ax_gammas or not self._gamma_results:
            return None

        n = len(self._gamma_results)
        fig2 = Figure(figsize=(9 * n, 3), constrained_layout=True)
        for i, (label, result) in enumerate(self._gamma_results):
            ax = fig2.add_subplot(1, n, i + 1)
            self._render_gamma_on_axes(ax, result, title_label=label)

        buf = io.BytesIO()
        fig2.savefig(buf, format="png", dpi=150, bbox_inches="tight")
        buf.seek(0)
        return buf.read()

    # ── Drawing helpers ──────────────────────────────────────────────────

    def _init_axes(self, n_gamma: int = 0) -> None:
        # Only tear down and rebuild when the subplot layout changes.
        layout_changed = (
            self._ax_dose is None
            or len(self._ax_gammas) != n_gamma
        )

        if layout_changed:
            # Resize figure height: dose row + 1.5" per gamma row
            new_h = 5.0 + 1.8 * n_gamma
            self._fig.set_figheight(new_h)
            self._fig.clear()
            if n_gamma == 0:
                self._ax_dose = self._fig.add_subplot(111)
                self._ax_gammas = []
            elif n_gamma == 1:
                gs = self._fig.add_gridspec(2, 1, height_ratios=[3, 1], hspace=0.45)
                self._ax_dose  = self._fig.add_subplot(gs[0])
                self._ax_gammas = [self._fig.add_subplot(gs[1])]
            else:
                # Stack all gammas vertically below the dose plot
                height_ratios = [3] + [1] * n_gamma
                gs = self._fig.add_gridspec(
                    1 + n_gamma, 1, height_ratios=height_ratios, hspace=0.55,
                )
                self._ax_dose  = self._fig.add_subplot(gs[0])
                self._ax_gammas = [self._fig.add_subplot(gs[i + 1]) for i in range(n_gamma)]
        else:
            self._ax_dose.cla()
            for ax in self._ax_gammas:
                ax.cla()

        self._ax_dose.set_ylabel("Relative Dose (%)")
        self._ax_dose.grid(True, alpha=0.3)

    def _draw_scans(self, scans: list[ScanData]) -> None:
        if not scans:
            self._ax_dose.text(
                0.5, 0.5, "No scans selected.\nLoad .mcc files and check scans to display.",
                transform=self._ax_dose.transAxes,
                ha="center", va="center", color="#7f8c8d", fontsize=11,
            )
            return

        types = {s.curve_type for s in scans}
        if len(types) > 1:
            self._ax_dose.text(
                0.5, 0.5,
                "Cannot overlay PDD and Profile scans.\nSelect scans of the same type.",
                transform=self._ax_dose.transAxes,
                ha="center", va="center", color="#e74c3c", fontsize=11,
            )
            return

        curve_type = next(iter(types))
        has_electron_pdd = any(s.is_electron and s.curve_type == "PDD" for s in scans)

        # Show/hide the PI overlay toggle only when electron PDDs are on screen
        self._show_pi_cb.setVisible(has_electron_pdd)
        self._pi_sep.setVisible(has_electron_pdd)

        for i, scan in enumerate(scans):
            color  = self._color_map.get(id(scan), _COLORS[i % len(_COLORS)])
            offset = self._depth_offsets.get(id(scan), 0.0)
            label  = scan.short_label

            if scan.is_electron and scan.curve_type == "PDD":
                # Electron PDD: plot corrected PDD (solid).
                # For raw ionization scans also overlay PI (dashed).
                try:
                    pos, pi, pdd = ionization_to_pdd(scan)
                except Exception:
                    pos, pdd = normalize(scan)
                    pi = None

                if offset != 0.0:
                    pos = pos + offset

                pdd_label = label if scan.is_pre_converted_pdd else label + " [PDD]"
                self._ax_dose.plot(pos, pdd, color=color, linewidth=1.6,
                                   label=pdd_label)
                # PI overlay only for measured (raw ionization) scans and only when toggled on
                if pi is not None and not scan.is_pre_converted_pdd and self._show_pi:
                    self._ax_dose.plot(pos, pi, color=color, linewidth=1.0,
                                       linestyle="--", alpha=0.45,
                                       label=scan.short_label + " [PI]")

                # Metric markers — always draw for measured scans; AGL reference gets
                # lighter markers so the measured scan's values stand out
                try:
                    m = electron_pdd_metrics(scan)
                    alpha_scale = 0.4 if scan.is_pre_converted_pdd else 1.0
                    _draw_electron_markers(self._ax_dose, m, color, offset,
                                          alpha_scale=alpha_scale)
                except Exception:
                    pass

            else:
                pos, dose = normalize(scan)
                if scan.curve_type == "PDD":
                    if offset != 0.0:
                        pos = pos + offset
                elif self._center_profiles:
                    pos = pos - _profile_center(pos, dose)
                self._ax_dose.plot(pos, dose, color=color, linewidth=1.6, label=label)

        if curve_type == "PDD":
            self._ax_dose.set_xlabel("Depth (mm)")
            if has_electron_pdd:
                self._ax_dose.set_title("Electron Beam — Percent Depth Dose (PDD)")
            else:
                self._ax_dose.set_title("Percentage Depth Dose (PDD)")
        else:
            self._ax_dose.set_xlabel("Off-axis Distance (mm)")
            type_label = "Inplane" if curve_type == "INPLANE_PROFILE" else "Crossplane"
            self._ax_dose.set_title(f"{type_label} Beam Profile")
            self._ax_dose.axvline(0, color="#95a5a6", linestyle=":", linewidth=1.0)

        self._ax_dose.legend(fontsize=8, loc="best")

    def _render_gamma_on_axes(self, ax, result: dict, title_label: str = "") -> None:
        positions = result["positions"]
        gamma = result["gamma"]

        pass_mask = (gamma <= 1.0) & ~np.isnan(gamma)
        fail_mask = (gamma > 1.0) & ~np.isnan(gamma)

        if np.any(pass_mask):
            ax.plot(positions[pass_mask], gamma[pass_mask], ".",
                    color="#27ae60", markersize=2, label="Pass")
        if np.any(fail_mask):
            ax.plot(positions[fail_mask], gamma[fail_mask], ".",
                    color="#e74c3c", markersize=2, label="Fail")

        ax.axhline(1.0, color="#e74c3c", linestyle="--", linewidth=0.9, alpha=0.7)

        valid = gamma[~np.isnan(gamma)]
        ymax = float(np.nanmax(gamma)) * 1.2 if len(valid) > 0 else 2.0
        ax.set_ylim(0, min(3.0, max(ymax, 1.5)))

        ax.set_xlabel("Position (mm)")
        ax.set_ylabel("Gamma Index")
        ax.grid(True, alpha=0.3)

        rate = result["passing_rate"]
        crit = f"{result['dose_criterion']}%/{result['dist_criterion']}mm"
        prefix = f"{title_label}  —  " if title_label else ""
        ax.set_title(
            f"{prefix}γ ({crit}, thr {result['dose_threshold']}%)  {rate:.1f}%",
            fontsize=8,
        )

        if np.any(pass_mask) or np.any(fail_mask):
            ax.legend(fontsize=7, loc="upper right", markerscale=4)


# ---------------------------------------------------------------------------
# Electron beam plot helpers
# ---------------------------------------------------------------------------

def _draw_electron_markers(ax, metrics: dict, color: str, offset: float = 0.0,
                           alpha_scale: float = 1.0) -> None:
    """Draw R90 / R80 / R50 / Rp vertical markers and Rp tangent line on *ax*.

    alpha_scale < 1 dims all markers (used for AGL reference scans so the
    measured scan's markers remain visually dominant).
    """
    import math

    base_alpha = 0.6 * alpha_scale
    marker_defs = [
        ("r90",  90.0,  "--"),
        ("r80",  80.0,  "--"),
        ("r50",  50.0,  "--"),
    ]
    for key, pct, ls in marker_defs:
        z = metrics.get(key)
        if z is None or (isinstance(z, float) and math.isnan(z)):
            continue
        z_plot = z + offset
        ax.axvline(z_plot, color=color, linewidth=0.8, linestyle=ls, alpha=base_alpha)
        ax.scatter(z_plot, pct, color=color, s=30, zorder=5, alpha=0.8 * alpha_scale)
        ax.annotate(
            f"R{int(pct)}\n{z_plot:.1f}",
            xy=(z_plot, pct), xytext=(4, 2),
            textcoords="offset points",
            fontsize=6, color=color, alpha=0.85 * alpha_scale,
        )

    # Rp tangent line
    rp      = metrics.get("rp")
    z_inf   = metrics.get("_z_inf")
    pdd_inf = metrics.get("_pdd_inf")
    slope   = metrics.get("_slope")

    if None in (rp, z_inf, pdd_inf, slope):
        return
    if any(isinstance(v, float) and math.isnan(v) for v in (rp, z_inf, pdd_inf, slope)):
        return

    rp_plot    = rp + offset
    z_inf_plot = z_inf + offset
    z_tang     = np.array([z_inf_plot - 8.0, rp_plot + 3.0])
    pdd_tang   = slope * (z_tang - z_inf_plot) + pdd_inf
    ax.plot(z_tang, pdd_tang, color=color, linewidth=0.9, linestyle="-.",
            alpha=0.55 * alpha_scale)
    ax.axvline(rp_plot, color=color, linewidth=0.8, linestyle=":", alpha=base_alpha)
    ax.annotate(
        f"Rp\n{rp_plot:.1f}",
        xy=(rp_plot, 0), xytext=(4, 4),
        textcoords="offset points",
        fontsize=6, color=color, alpha=0.85 * alpha_scale,
    )

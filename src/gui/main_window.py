"""Main application window."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from PySide6.QtCore import Qt, QSettings, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QMainWindow, QMessageBox,
    QRadioButton, QSplitter, QVBoxLayout, QWidget,
)

from ..parser import ScanData, parse_mcc_file
from ..analysis import gamma_analysis, symmetry, flatness, penumbra, pdd_point
from ..normalization import get_dmax
from ..electron_analysis import electron_pdd_metrics
from ..reporting import generate_report, default_pdf_filename
from ..agl_database import AglDatabase
from ..deconvolution import correct_profile, mirror_fill_correction, CHAMBER_PRESETS
from .scan_panel import ScanPanel
from .plot_widget import PlotWidget
from .results_panel import ResultsPanel


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Veritas Beam Analyzer")
        self.setMinimumSize(1280, 760)

        self._reference_scan: Optional[ScanData] = None
        self._evaluated_scan: Optional[ScanData] = None
        self._gamma_result: Optional[dict] = None
        self._beam_method = {"symmetry": "IEC", "flatness": "IEC"}

        # AGL reference library
        self._agl_db = AglDatabase.create()

        self._build_ui()
        self._build_menu()

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(40)   # 40 ms debounce
        self._refresh_timer.timeout.connect(self._do_refresh_plot)

        # Auto-rebuild index on startup if already configured
        if self._agl_db.is_configured:
            count = self._agl_db.rebuild()
            self._update_agl_status_action()
            self.statusBar().showMessage(
                f"Ready — AGL library loaded ({count} scans). "
                "Open .mcc files via File > Open or the Load Files button."
            )
        else:
            self.statusBar().showMessage(
                "Ready — open .mcc files via File > Open or the Load Files button."
            )

    # ── UI construction ──────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        splitter = QSplitter(Qt.Horizontal)

        self._scan_panel = ScanPanel()
        self._scan_panel.setMinimumWidth(260)
        self._scan_panel.setMaximumWidth(360)
        self._scan_panel.visibility_changed.connect(self._refresh_plot)
        self._scan_panel.reference_set.connect(self._on_reference_set)
        self._scan_panel.evaluated_set.connect(self._on_evaluated_set)
        self._scan_panel.scan_removed.connect(self._on_scan_removed)
        self._scan_panel.scans_loaded.connect(self._auto_match_agl)
        self._scan_panel.mirror_fill_requested.connect(self._show_mirror_fill_dialog)

        self._plot_widget = PlotWidget()
        self._plot_widget.auto_align_requested.connect(self._auto_align_pdd)
        self._plot_widget.depth_nudge_requested.connect(self._on_depth_nudge)

        splitter.addWidget(self._scan_panel)
        splitter.addWidget(self._plot_widget)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, stretch=1)

        self._results_panel = ResultsPanel()
        self._results_panel.setMaximumHeight(220)
        self._results_panel.gamma_requested.connect(self._show_gamma_dialog)
        self._results_panel.report_requested.connect(self._export_pdf)
        layout.addWidget(self._results_panel)

    def _build_menu(self) -> None:
        mb = self.menuBar()

        # File
        file_menu = mb.addMenu("&File")
        open_act = QAction("&Open .mcc Files…", self)
        open_act.setShortcut("Ctrl+O")
        open_act.triggered.connect(self._open_files)
        file_menu.addAction(open_act)
        file_menu.addSeparator()
        quit_act = QAction("&Quit", self)
        quit_act.setShortcut("Ctrl+Q")
        quit_act.triggered.connect(self.close)
        file_menu.addAction(quit_act)

        # Analysis
        analysis_menu = mb.addMenu("&Analysis")
        gamma_act = QAction("Run &Gamma Analysis…", self)
        gamma_act.setShortcut("Ctrl+G")
        gamma_act.triggered.connect(self._show_gamma_dialog)
        analysis_menu.addAction(gamma_act)

        align_pdd_act = QAction("Auto-Align PDD Curves", self)
        align_pdd_act.setToolTip(
            "Shift the Evaluated PDD curve to best match the Reference (±20 mm search)"
        )
        align_pdd_act.triggered.connect(self._auto_align_pdd)
        analysis_menu.addAction(align_pdd_act)

        analysis_menu.addSeparator()

        settings_act = QAction("Settings…", self)
        settings_act.triggered.connect(self._show_settings_dialog)
        analysis_menu.addAction(settings_act)

        chamber_act = QAction("Chamber &Volume Correction…", self)
        chamber_act.setShortcut("Ctrl+Shift+C")
        chamber_act.setToolTip(
            "Deconvolve volume-averaging effect of a large ion chamber "
            "to recover the true beam profile"
        )
        chamber_act.triggered.connect(self._show_chamber_correction_dialog)
        analysis_menu.addAction(chamber_act)

        analysis_menu.addSeparator()

        clear_gamma_act = QAction("&Clear Gamma Plot", self)
        clear_gamma_act.triggered.connect(self._clear_gamma)
        analysis_menu.addAction(clear_gamma_act)

        # Library
        library_menu = mb.addMenu("&Library")

        configure_agl_act = QAction("Configure AGL Folder…", self)
        configure_agl_act.triggered.connect(self._configure_agl_folder)
        library_menu.addAction(configure_agl_act)

        rebuild_agl_act = QAction("Rebuild Index", self)
        rebuild_agl_act.triggered.connect(self._rebuild_agl_index)
        library_menu.addAction(rebuild_agl_act)

        library_menu.addSeparator()

        self._agl_status_action = QAction("Index: not configured", self)
        self._agl_status_action.setEnabled(False)
        library_menu.addAction(self._agl_status_action)

        # Report
        report_menu = mb.addMenu("&Report")
        pdf_act = QAction("&Export PDF Report…", self)
        pdf_act.setShortcut("Ctrl+P")
        pdf_act.triggered.connect(self._export_pdf)
        report_menu.addAction(pdf_act)

    # ── File loading ─────────────────────────────────────────────────────

    def _open_files(self) -> None:
        settings = QSettings("Medical Physics", "Veritas Beam Analyzer")
        last_dir = settings.value("last_open_dir", str(Path.home()))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open MCC Files",
            last_dir,
            "MCC Files (*.mcc);;All Files (*)",
        )
        if paths:
            settings.setValue("last_open_dir", str(Path(paths[0]).parent))
        if not paths:
            return

        loaded = 0
        errors: list[str] = []
        new_scans: list[ScanData] = []
        for path in paths:
            try:
                scans = parse_mcc_file(path)
                for scan in scans:
                    self._scan_panel.add_scan(scan)
                    new_scans.append(scan)
                loaded += len(scans)
            except Exception as e:
                errors.append(f"{Path(path).name}: {e}")

        if errors:
            QMessageBox.warning(self, "Load Errors", "\n".join(errors))

        self.statusBar().showMessage(
            f"Loaded {loaded} scan(s) from {len(paths)} file(s)."
        )
        self._refresh_plot()
        if new_scans:
            self._auto_match_agl(new_scans)

    # ── Slots ─────────────────────────────────────────────────────────────

    def _on_reference_set(self, scan: ScanData) -> None:
        self._reference_scan = scan
        self._results_panel.set_reference_label(scan.label)
        self.statusBar().showMessage(f"Reference set: {scan.label}")

    def _on_evaluated_set(self, scan: ScanData) -> None:
        self._evaluated_scan = scan
        self._results_panel.set_evaluated_label(scan.label)
        self.statusBar().showMessage(f"Evaluated set: {scan.label}")

    def _on_scan_removed(self, scan: ScanData) -> None:
        if self._reference_scan is scan:
            self._reference_scan = None
            self._results_panel.set_reference_label("")
        if self._evaluated_scan is scan:
            self._evaluated_scan = None
            self._results_panel.set_evaluated_label("")
        self._refresh_plot()

    def _refresh_plot(self) -> None:
        self._refresh_timer.start()

    def _do_refresh_plot(self) -> None:
        visible = self._scan_panel.get_visible_scans()
        color_map = self._scan_panel.get_color_map()
        offsets = self._scan_panel.get_depth_offsets()
        self._plot_widget.set_depth_offsets(offsets)
        self._plot_widget.set_focus_pair(self._reference_scan, self._evaluated_scan)
        self._update_beam_params(visible)

        # Show PDD shift controls only when the evaluated scan is a measured PDD
        measured = self._get_measured_pdd()
        if measured is not None:
            offset = offsets.get(id(measured), 0.0)
            self._plot_widget.set_pdd_shift_controls(True, offset)
        else:
            self._plot_widget.set_pdd_shift_controls(False)

        # Auto-compute profile gammas (one per depth pair) and display them
        agl_ids = {id(s) for s in visible if self._scan_panel.is_agl_scan(s)}
        profile_scans = [s for s in visible if s.curve_type != "PDD"]
        has_profiles = bool(profile_scans)
        multi_gamma: list[tuple[str, dict]] = []

        if has_profiles and agl_ids:
            last = self._gamma_result or {}
            g_dose = last.get("dose_criterion",  2.0)
            g_dist = last.get("dist_criterion",  2.0)
            g_thr  = last.get("dose_threshold", 10.0)

            depth_to_agl: dict  = {}
            depth_to_meas: dict = {}
            for s in profile_scans:
                d = s.scan_depth
                if id(s) in agl_ids:
                    depth_to_agl[d]  = s
                else:
                    depth_to_meas[d] = s

            for depth in sorted(depth_to_meas, key=lambda d: (d is None, d or 0)):
                meas_scan = depth_to_meas[depth]
                ref_scan  = depth_to_agl.get(depth)
                if ref_scan is None:
                    for agl_d, agl_s in depth_to_agl.items():
                        if agl_d is not None and depth is not None and abs(agl_d - depth) <= 2.0:
                            ref_scan = agl_s
                            break
                if ref_scan is None:
                    continue
                # Apply the same centering the plot uses so app and report match
                ref_adj  = self._apply_plot_adjustments(ref_scan)
                meas_adj = self._apply_plot_adjustments(meas_scan)
                res = gamma_analysis(ref_adj, meas_adj, g_dose, g_dist, g_thr)
                if "error" not in res:
                    lbl = _depth_short_label(depth)
                    multi_gamma.append((lbl, res))

        if has_profiles:
            # Always pass multi_gamma (may be empty → clears stale gammas)
            self._plot_widget.plot_multi_gamma(multi_gamma, visible, color_map)
        else:
            # PDD: keep existing manual gamma results intact
            self._plot_widget.plot_scans(visible, color_map)

    def _update_beam_params(self, scans: list[ScanData]) -> None:
        import math as _math
        offsets = self._scan_panel.get_depth_offsets()
        results: list[dict] = []
        for scan in scans:
            entry: dict = {
                "label":      scan.label,
                "curve_type": scan.curve_type,
                "modality":   scan.modality,
            }
            offset = offsets.get(id(scan), 0.0)
            if scan.curve_type == "PDD" and scan.is_electron:
                try:
                    m = electron_pdd_metrics(scan)
                    def _shift(v):
                        return v + offset if not _math.isnan(v) else v
                    entry["dmax"] = _shift(m["dmax"])
                    entry["r90"]  = _shift(m["r90"])
                    entry["r80"]  = _shift(m["r80"])
                    entry["r50"]  = _shift(m["r50"])
                    entry["rp"]   = _shift(m["rp"])
                except Exception:
                    for k in ("dmax", "r90", "r80", "r50", "rp"):
                        entry[k] = float("nan")
            elif scan.curve_type == "PDD":
                raw_dmax = get_dmax(scan)
                entry["dmax"] = raw_dmax + offset if not _math.isnan(raw_dmax) else raw_dmax
                entry["d10"] = pdd_point(scan, 100.0, depth_offset=offset)
                entry["d20"] = pdd_point(scan, 200.0, depth_offset=offset)
                d10 = entry["d10"]
                d20 = entry["d20"]
                if not (_math.isnan(d10) or _math.isnan(d20) or d10 == 0):
                    entry["d20_d10"] = d20 / d10
                else:
                    entry["d20_d10"] = float("nan")
            else:
                adj = self._apply_plot_adjustments(scan)
                entry["symmetry"] = symmetry(adj, method=self._beam_method["symmetry"])
                entry["flatness"] = flatness(adj, method=self._beam_method["flatness"])
                pen = penumbra(adj)
                entry["penumbra_left"]  = pen["left"]
                entry["penumbra_right"] = pen["right"]
            results.append(entry)
        self._results_panel.update_beam_params(results)

    # ── AGL library ───────────────────────────────────────────────────────

    def _update_agl_status_action(self) -> None:
        if self._agl_db.is_configured:
            self._agl_status_action.setText(
                f"Index: {self._agl_db.scan_count} scans"
            )
        else:
            self._agl_status_action.setText("Index: not configured")

    def _configure_agl_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select PTW AGL DATA Folder",
            self._agl_db.folder or str(Path.home()),
        )
        if not folder:
            return
        count = self._agl_db.set_folder(folder)
        self._update_agl_status_action()
        self.statusBar().showMessage(
            f"AGL library configured: {folder} — {count} scan(s) indexed."
        )

    def _rebuild_agl_index(self) -> None:
        if not self._agl_db.is_configured:
            QMessageBox.information(
                self, "AGL Library",
                "No AGL folder configured.\n\nUse Library > Configure AGL Folder… first.",
            )
            return
        count = self._agl_db.rebuild()
        self._update_agl_status_action()
        self.statusBar().showMessage(f"AGL index rebuilt — {count} scan(s) indexed.")

    def _auto_match_agl(self, new_scans: list[ScanData]) -> None:
        """For each newly loaded scan find the best AGL match and auto-load it.

        If exactly one QA scan was loaded and exactly one AGL match found,
        auto-assign Reference (AGL) and Evaluated (QA scan).
        """
        if not self._agl_db.is_configured:
            return

        matched_pairs: list[tuple[ScanData, ScanData]] = []  # (agl, qa)

        for scan in new_scans:
            matches = self._agl_db.find_matches(scan)
            if not matches:
                self.statusBar().showMessage(
                    f"No AGL match found for {scan.short_label}"
                )
                continue

            best_agl = matches[0]
            added = self._scan_panel.add_agl_scan(best_agl)
            if added:
                self._refresh_plot()
            self.statusBar().showMessage(
                f"AGL match found: {best_agl.label}"
            )
            # Record the pairing so checking the measured scan auto-checks AGL
            self._scan_panel.set_scan_pair(scan, best_agl)
            matched_pairs.append((best_agl, scan))

        # Auto-assign the FIRST matched pair as Reference (AGL) / Evaluated (QA scan)
        if matched_pairs:
            agl_scan, qa_scan = matched_pairs[0]
            self._scan_panel.reference_set.emit(agl_scan)
            self._scan_panel.evaluated_set.emit(qa_scan)

    # ── PDD alignment ─────────────────────────────────────────────────────

    def _get_measured_pdd(self):
        """Return the evaluated scan if it is a non-AGL PDD, else None."""
        evl = self._evaluated_scan
        if evl is None or evl.curve_type != "PDD":
            return None
        if self._scan_panel.is_agl_scan(evl):
            return None
        return evl

    def _auto_align_pdd(self) -> None:
        ref = self._reference_scan
        measured = self._get_measured_pdd()

        if ref is None or measured is None:
            QMessageBox.information(
                self, "Auto-Align Dmax",
                "Set a Reference (AGL) PDD scan and an Evaluated (measured) PDD scan first.\n\n"
                "Right-click scans in the list to assign roles.",
            )
            return

        if ref.curve_type != "PDD":
            QMessageBox.warning(
                self, "Auto-Align Dmax",
                "The Reference scan must also be a PDD curve.",
            )
            return

        ref_dmax = get_dmax(ref)
        meas_dmax = get_dmax(measured)
        shift = round(ref_dmax - meas_dmax, 1)

        self._scan_panel.set_depth_offset(measured, shift)
        self.statusBar().showMessage(
            f"Auto-aligned Dmax: {shift:+.1f} mm applied to {measured.short_label} "
            f"(ref Dmax={ref_dmax:.2f} mm, measured Dmax={meas_dmax:.2f} mm)"
        )
        self._refresh_plot()

    def _on_depth_nudge(self, delta: float) -> None:
        measured = self._get_measured_pdd()
        if measured is None:
            return
        offsets = self._scan_panel.get_depth_offsets()
        current = offsets.get(id(measured), 0.0)
        import math
        new_val = 0.0 if math.isnan(delta) else round(current + delta, 1)
        self._scan_panel.set_depth_offset(measured, new_val)
        self._refresh_plot()

    # ── Gamma analysis ────────────────────────────────────────────────────

    def _show_gamma_dialog(self) -> None:
        if self._reference_scan is None or self._evaluated_scan is None:
            QMessageBox.information(
                self, "Gamma Analysis",
                "Please set a Reference scan and an Evaluated scan first.\n\n"
                "Right-click a scan in the list on the left to assign roles.",
            )
            return

        dlg = _GammaDialog(self)
        if dlg.exec() == QDialog.Accepted:
            self._run_gamma(dlg.dose_criterion, dlg.dist_criterion, dlg.dose_threshold)

    def _apply_plot_adjustments(self, scan: ScanData) -> ScanData:
        """Return a shallow copy of *scan* with positions (and doses for electron PDDs)
        matching the current plot display — i.e., ionization→dose corrected."""
        import copy
        from ..electron_analysis import ionization_to_pdd as _e_pdd
        adjusted = copy.copy(scan)
        adjusted.positions = self._plot_widget.get_adjusted_positions(scan)
        if scan.is_electron and scan.curve_type == "PDD":
            try:
                _pos, _pi, pdd = _e_pdd(scan)
                adjusted.doses = pdd   # replace raw ionization with corrected PDD
            except Exception:
                pass
        return adjusted

    def _run_gamma(self, dose_criterion: float, dist_criterion: float, dose_threshold: float) -> None:
        if self._reference_scan is None or self._evaluated_scan is None:
            return

        ref = self._apply_plot_adjustments(self._reference_scan)
        evl = self._apply_plot_adjustments(self._evaluated_scan)

        # For electron PDDs, restrict gamma evaluation to depth > dMax
        # (build-up region excluded — only the descending PDD slope is compared)
        eval_start = None
        if self._evaluated_scan.is_electron and self._evaluated_scan.curve_type == "PDD":
            dmax_pos = float(evl.positions[np.argmax(evl.doses)]) if len(evl.doses) > 0 else None
            if dmax_pos is not None:
                eval_start = dmax_pos

        result = gamma_analysis(
            ref,
            evl,
            dose_criterion=dose_criterion,
            dist_criterion=dist_criterion,
            dose_threshold=dose_threshold,
            eval_start_pos=eval_start,
        )

        if "error" in result:
            QMessageBox.warning(self, "Gamma Analysis Error", result["error"])
            return

        self._gamma_result = result
        color_map = self._scan_panel.get_color_map()
        self._plot_widget.set_color_map(color_map)
        self._plot_widget.plot_gamma(result)
        self._results_panel.update_gamma(result)
        self.statusBar().showMessage(
            f"Gamma ({result['dose_criterion']}%/{result['dist_criterion']}mm): "
            f"{result['passing_rate']:.1f}% passing  "
            f"({result['n_passing']}/{result['n_evaluated']} points)"
        )

    def _clear_gamma(self) -> None:
        self._gamma_result = None
        self._plot_widget.clear_gamma()
        self._results_panel.clear_gamma()

    # ── Chamber volume correction ──────────────────────────────────────────

    def _show_chamber_correction_dialog(self) -> None:
        all_scans = self._scan_panel.get_all_scans()
        candidates = [
            s for s in all_scans
            if not self._scan_panel.is_agl_scan(s)
        ]
        if not candidates:
            QMessageBox.information(
                self, "Chamber Volume Correction",
                "Load at least one measured scan before applying chamber correction.",
            )
            return

        dlg = _ChamberCorrectionDialog(candidates, self)
        if dlg.exec() != QDialog.Accepted:
            return

        target = dlg.selected_scan
        fwhm   = dlg.fwhm_mm
        snr    = dlg.snr
        sg_win = dlg.sg_window_mm
        sg_ord = dlg.sg_order

        try:
            corrected = correct_profile(target, fwhm, snr, sg_win, sg_ord)
        except Exception as e:
            QMessageBox.critical(
                self, "Chamber Correction Error",
                f"Deconvolution failed:\n{e}"
            )
            return

        self._scan_panel.add_scan(corrected)
        self._refresh_plot()
        self.statusBar().showMessage(
            f"Chamber correction applied to {target.short_label}  "
            f"(FWHM {fwhm:.1f} mm, SNR {snr:.0f}) → added as [corr]"
        )

    # ── Mirror fill correction ─────────────────────────────────────────────

    def _show_mirror_fill_dialog(self, scan: ScanData) -> None:
        pos = scan.positions
        pos_min, pos_max = float(pos.min()), float(pos.max())

        dlg = _MirrorFillDialog(scan, pos_min, pos_max, self)
        if dlg.exec() != QDialog.Accepted:
            return

        try:
            corrected = mirror_fill_correction(scan, dlg.x_start, dlg.x_end)
        except Exception as e:
            QMessageBox.critical(
                self, "Mirror Fill Error",
                f"Correction failed:\n{e}"
            )
            return

        self._scan_panel.add_scan(corrected)

        # Inherit the original scan's AGL pair so auto-check/assign works on [fill]
        agl_scan = self._scan_panel.get_paired_agl(scan)
        if agl_scan is not None:
            self._scan_panel.set_scan_pair(corrected, agl_scan)

        self._refresh_plot()
        self.statusBar().showMessage(
            f"Mirror fill applied to {scan.short_label}  "
            f"(region {dlg.x_start:+.1f}…{dlg.x_end:+.1f} mm) → added as [fill]"
        )

    def _show_settings_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Beam Parameter Settings")
        dlg.setFixedWidth(380)

        outer = QVBoxLayout(dlg)
        outer.setSpacing(10)

        # Symmetry group
        sym_group = QGroupBox("Symmetry Method")
        sym_layout = QVBoxLayout(sym_group)
        sym_iec_rb = QRadioButton("IEC  —  max|D(+x)−D(−x)| / D₀")
        sym_ratio_rb = QRadioButton("Ratio  —  max(D(+x)/D(−x)) − 1")
        sym_layout.addWidget(sym_iec_rb)
        sym_layout.addWidget(sym_ratio_rb)
        if self._beam_method["symmetry"] == "IEC":
            sym_iec_rb.setChecked(True)
        else:
            sym_ratio_rb.setChecked(True)
        outer.addWidget(sym_group)

        # Flatness group
        flat_group = QGroupBox("Flatness Method")
        flat_layout = QVBoxLayout(flat_group)
        flat_iec_rb = QRadioButton("IEC  —  (Dmax−Dmin)/(Dmax+Dmin)")
        flat_cax_rb = QRadioButton("CAX  —  (Dmax−Dmin)/D₀")
        flat_layout.addWidget(flat_iec_rb)
        flat_layout.addWidget(flat_cax_rb)
        if self._beam_method["flatness"] == "IEC":
            flat_iec_rb.setChecked(True)
        else:
            flat_cax_rb.setChecked(True)
        outer.addWidget(flat_group)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        outer.addWidget(buttons)

        if dlg.exec() == QDialog.Accepted:
            self._beam_method["symmetry"] = "IEC" if sym_iec_rb.isChecked() else "Ratio"
            self._beam_method["flatness"] = "IEC" if flat_iec_rb.isChecked() else "CAX"
            self._refresh_plot()

    # ── PDF export ────────────────────────────────────────────────────────

    def _export_pdf(self) -> None:
        visible = self._scan_panel.get_visible_scans()
        if not visible:
            QMessageBox.information(self, "Export PDF", "No scans are currently visible.")
            return

        # ── Validate session setup ─────────────────────────────────────
        machine_name, machine_short = self._scan_panel.get_machine()
        physicist_name = self._scan_panel.get_physicist()
        missing = []
        if not machine_name:
            missing.append("• Machine (in Session Setup)")
        if not physicist_name:
            missing.append("• Physicist name (in Session Setup)")
        if missing:
            QMessageBox.warning(
                self, "Export PDF — Setup Incomplete",
                "Please fill in the following before exporting:\n\n"
                + "\n".join(missing)
                + "\n\nThe Session Setup panel is at the top of the left sidebar.",
            )
            return

        # ── Default filename ───────────────────────────────────────────
        settings = QSettings("Medical Physics", "Veritas Beam Analyzer")
        last_dir = settings.value("last_open_dir", str(Path.home()))
        default_name = default_pdf_filename(machine_short, visible)
        path, _ = QFileDialog.getSaveFileName(
            self, "Export PDF Report",
            str(Path(last_dir) / default_name),
            "PDF Files (*.pdf)",
        )
        if not path:
            return

        try:
            import math as _math
            offsets = self._scan_panel.get_depth_offsets()
            agl_ids = {
                id(s) for s in visible if self._scan_panel.is_agl_scan(s)
            }
            beam_params: list[dict] = []
            for scan in visible:
                offset = offsets.get(id(scan), 0.0)
                entry: dict = {
                    "label":      scan.label,
                    "curve_type": scan.curve_type,
                    "modality":   scan.modality,
                    "scan_depth": scan.scan_depth,
                    "_scan_id":   id(scan),
                    "_is_agl":    id(scan) in agl_ids,
                }
                if scan.curve_type == "PDD" and scan.is_electron:
                    try:
                        m = electron_pdd_metrics(scan)
                        def _shift(v):
                            return v + offset if not _math.isnan(v) else v
                        entry["dmax"] = _shift(m["dmax"])
                        entry["r90"]  = _shift(m["r90"])
                        entry["r80"]  = _shift(m["r80"])
                        entry["r50"]  = _shift(m["r50"])
                        entry["rp"]   = _shift(m["rp"])
                    except Exception:
                        for k in ("dmax", "r90", "r80", "r50", "rp"):
                            entry[k] = float("nan")
                elif scan.curve_type == "PDD":
                    raw_dmax = get_dmax(scan)
                    entry["dmax"] = raw_dmax + offset if not _math.isnan(raw_dmax) else raw_dmax
                    entry["d10"] = pdd_point(scan, 100.0, depth_offset=offset)
                    entry["d20"] = pdd_point(scan, 200.0, depth_offset=offset)
                    d10, d20 = entry["d10"], entry["d20"]
                    entry["d20_d10"] = (
                        d20 / d10
                        if not (_math.isnan(d10) or _math.isnan(d20) or d10 == 0)
                        else float("nan")
                    )
                else:
                    adj = self._apply_plot_adjustments(scan)
                    entry["symmetry"] = symmetry(adj, method=self._beam_method["symmetry"])
                    entry["flatness"]  = flatness(adj,  method=self._beam_method["flatness"])
                    pen = penumbra(adj)
                    entry["penumbra_left"]  = pen["left"]
                    entry["penumbra_right"] = pen["right"]
                beam_params.append(entry)

            # ── Auto-gamma for every profile depth pair ────────────────
            # Use last manual gamma criteria, or fall back to 1%/1mm/10%
            last = self._gamma_result or {}
            g_dose  = last.get("dose_criterion",  2.0)
            g_dist  = last.get("dist_criterion",  2.0)
            g_thr   = last.get("dose_threshold", 10.0)
            gamma_criteria = {
                "dose_criterion": g_dose,
                "dist_criterion": g_dist,
                "dose_threshold": g_thr,
            }

            profile_gamma_results: dict = {}   # keyed by scan_depth (float)
            profile_scans = [s for s in visible if s.curve_type != "PDD"]
            if profile_scans:
                depth_to_agl: dict  = {}
                depth_to_meas: dict = {}
                for scan in profile_scans:
                    d = scan.scan_depth
                    if id(scan) in agl_ids:
                        depth_to_agl[d]  = scan
                    else:
                        depth_to_meas[d] = scan
                for depth, meas_scan in depth_to_meas.items():
                    # Match by exact depth first, then nearest within 5 mm
                    ref_scan = depth_to_agl.get(depth)
                    if ref_scan is None:
                        for agl_d, agl_s in depth_to_agl.items():
                            if agl_d is not None and depth is not None and abs(agl_d - depth) <= 2.0:
                                ref_scan = agl_s
                                break
                    if ref_scan is None:
                        continue
                    # Apply same centering as the plot so report matches app display
                    ref_adj  = self._apply_plot_adjustments(ref_scan)
                    meas_adj = self._apply_plot_adjustments(meas_scan)
                    result = gamma_analysis(ref_adj, meas_adj, g_dose, g_dist, g_thr)
                    if "error" not in result:
                        profile_gamma_results[depth] = result

            generate_report(
                path=path,
                scans=visible,
                beam_params=beam_params,
                gamma_result=self._gamma_result,
                reference_scan=self._reference_scan,
                evaluated_scan=self._evaluated_scan,
                plot_image=self._plot_widget.get_dose_plot_image(),
                gamma_image=self._plot_widget.get_gamma_image(),
                machine_name=machine_name,
                agl_scan_ids=agl_ids,
                physicist_name=physicist_name,
                profile_gamma_results=profile_gamma_results,
                gamma_criteria=gamma_criteria,
            )
            self.statusBar().showMessage(f"Report saved: {path}")
            QMessageBox.information(self, "Export PDF", f"Report saved to:\n{path}")

        except Exception as e:
            QMessageBox.critical(self, "Export Error", f"Failed to generate report:\n{e}")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _depth_short_label(depth_mm) -> str:
    if depth_mm is None:
        return "?"
    if depth_mm < 30:
        return f"Dmax ({depth_mm:.1f}mm)"
    if 90 <= depth_mm <= 110:
        return "d=10cm"
    if 190 <= depth_mm <= 210:
        return "d=20cm"
    return f"{depth_mm:.0f}mm"


# ── Chamber volume correction dialog ──────────────────────────────────────────

class _ChamberCorrectionDialog(QDialog):
    """Configure and apply Wiener deconvolution for chamber volume averaging."""

    def __init__(self, scans: list[ScanData], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Chamber Volume Correction")
        self.setFixedWidth(430)
        self._scans = scans

        layout = QFormLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(12, 12, 12, 12)

        # Target scan ─────────────────────────────────────────────────────
        from PySide6.QtWidgets import QComboBox
        self._scan_combo = QComboBox()
        for s in scans:
            self._scan_combo.addItem(s.short_label)
        layout.addRow("Apply to scan:", self._scan_combo)

        layout.addRow(_form_separator())

        # Chamber preset ──────────────────────────────────────────────────
        self._preset_combo = QComboBox()
        for name, _ in CHAMBER_PRESETS:
            self._preset_combo.addItem(name)
        self._preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        layout.addRow("Chamber preset:", self._preset_combo)

        self._fwhm_spin = QDoubleSpinBox()
        self._fwhm_spin.setRange(0.5, 20.0)
        self._fwhm_spin.setValue(6.0)
        self._fwhm_spin.setSuffix("  mm")
        self._fwhm_spin.setSingleStep(0.5)
        self._fwhm_spin.setDecimals(1)
        layout.addRow("Chamber FWHM:", self._fwhm_spin)

        layout.addRow(_form_separator())

        # Wiener SNR ──────────────────────────────────────────────────────
        self._snr_spin = QDoubleSpinBox()
        self._snr_spin.setRange(10.0, 2000.0)
        self._snr_spin.setValue(200.0)
        self._snr_spin.setSingleStep(50.0)
        self._snr_spin.setDecimals(0)
        self._snr_spin.setToolTip(
            "Wiener regularisation parameter.\n"
            "Higher = sharper correction, may amplify noise.\n"
            "Lower = smoother, may under-correct.\n"
            "Typical range: 50–500."
        )
        layout.addRow("Wiener SNR:", self._snr_spin)

        layout.addRow(_form_separator())

        # Savitzky-Golay smoothing ─────────────────────────────────────────
        self._sg_win_spin = QDoubleSpinBox()
        self._sg_win_spin.setRange(0.2, 5.0)
        self._sg_win_spin.setValue(1.0)
        self._sg_win_spin.setSuffix("  mm")
        self._sg_win_spin.setSingleStep(0.2)
        self._sg_win_spin.setDecimals(1)
        self._sg_win_spin.setToolTip(
            "Savitzky-Golay post-smoothing window width.\n"
            "Suppresses high-frequency ringing after deconvolution.\n"
            "Keep ≤ 2 mm to preserve penumbra sharpness."
        )
        layout.addRow("SG window:", self._sg_win_spin)

        self._sg_ord_spin = QDoubleSpinBox()
        self._sg_ord_spin.setRange(2, 5)
        self._sg_ord_spin.setValue(3)
        self._sg_ord_spin.setDecimals(0)
        self._sg_ord_spin.setSingleStep(1)
        layout.addRow("SG polynomial order:", self._sg_ord_spin)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

        # Set initial FWHM from first preset
        self._on_preset_changed(0)

    def _on_preset_changed(self, idx: int) -> None:
        _, fwhm = CHAMBER_PRESETS[idx]
        if fwhm is not None:
            self._fwhm_spin.setValue(fwhm)
            self._fwhm_spin.setEnabled(False)
        else:
            self._fwhm_spin.setEnabled(True)

    @property
    def selected_scan(self) -> ScanData:
        return self._scans[self._scan_combo.currentIndex()]

    @property
    def fwhm_mm(self) -> float:
        return self._fwhm_spin.value()

    @property
    def snr(self) -> float:
        return self._snr_spin.value()

    @property
    def sg_window_mm(self) -> float:
        return self._sg_win_spin.value()

    @property
    def sg_order(self) -> int:
        return int(self._sg_ord_spin.value())


def _form_separator():
    """Thin horizontal rule for use inside a QFormLayout row."""
    from PySide6.QtWidgets import QFrame
    sep = QFrame()
    sep.setFrameShape(QFrame.HLine)
    sep.setFrameShadow(QFrame.Sunken)
    sep.setStyleSheet("color: #bdc3c7;")
    return sep


# ── Gamma criteria dialog ─────────────────────────────────────────────────────

class _GammaDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Gamma Analysis Criteria")
        self.setFixedWidth(320)

        layout = QFormLayout(self)
        layout.setSpacing(10)

        self._dose_spin = QDoubleSpinBox()
        self._dose_spin.setRange(0.5, 10.0)
        self._dose_spin.setValue(2.0)
        self._dose_spin.setSuffix("  %")
        self._dose_spin.setSingleStep(0.5)
        layout.addRow("Dose criterion:", self._dose_spin)

        self._dist_spin = QDoubleSpinBox()
        self._dist_spin.setRange(0.5, 10.0)
        self._dist_spin.setValue(2.0)
        self._dist_spin.setSuffix("  mm")
        self._dist_spin.setSingleStep(0.5)
        layout.addRow("Distance criterion:", self._dist_spin)

        self._threshold_spin = QDoubleSpinBox()
        self._threshold_spin.setRange(1.0, 50.0)
        self._threshold_spin.setValue(10.0)
        self._threshold_spin.setSuffix("  % of max")
        self._threshold_spin.setSingleStep(1.0)
        layout.addRow("Dose threshold:", self._threshold_spin)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    @property
    def dose_criterion(self) -> float:
        return self._dose_spin.value()

    @property
    def dist_criterion(self) -> float:
        return self._dist_spin.value()

    @property
    def dose_threshold(self) -> float:
        return self._threshold_spin.value()


# ── Mirror fill correction dialog ─────────────────────────────────────────────

class _MirrorFillDialog(QDialog):
    """Specify the artifact region to replace with mirrored data."""

    def __init__(
        self,
        scan: ScanData,
        pos_min: float,
        pos_max: float,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Mirror Fill Correction")
        self.setFixedWidth(380)

        layout = QFormLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(12, 12, 12, 12)

        from PySide6.QtWidgets import QLabel as _QLabel
        note = _QLabel(
            f"<small>Profile range: <b>{pos_min:.1f}</b> to <b>{pos_max:.1f}</b> mm.<br>"
            "Enter the start and end of the artifact region to replace.<br>"
            "The region will be filled with mirrored data from the opposite side,<br>"
            "scaled to match at both boundaries.</small>"
        )
        note.setWordWrap(True)
        layout.addRow(note)

        self._start_spin = QDoubleSpinBox()
        self._start_spin.setRange(pos_min, pos_max)
        self._start_spin.setValue(0.0)
        self._start_spin.setSuffix("  mm")
        self._start_spin.setSingleStep(1.0)
        self._start_spin.setDecimals(1)
        layout.addRow("Artifact start (mm):", self._start_spin)

        self._end_spin = QDoubleSpinBox()
        self._end_spin.setRange(pos_min, pos_max)
        self._end_spin.setValue(min(pos_max, 50.0))
        self._end_spin.setSuffix("  mm")
        self._end_spin.setSingleStep(1.0)
        self._end_spin.setDecimals(1)
        layout.addRow("Artifact end (mm):", self._end_spin)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    @property
    def x_start(self) -> float:
        return self._start_spin.value()

    @property
    def x_end(self) -> float:
        return self._end_spin.value()


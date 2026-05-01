"""Bottom panel: beam parameters and gamma analysis results."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

# ── Parameter row definitions ────────────────────────────────────────────────

_PDD_ROWS = [
    ("Dmax",    "mm"),
    ("D10",     "%"),
    ("D20",     "%"),
    ("D20/D10", ""),
]

_ELECTRON_PDD_ROWS = [
    ("dMax",  "mm"),
    ("R90",   "mm"),
    ("R80",   "mm"),
    ("R50",   "mm"),
    ("Rp",    "mm"),
]

_PROFILE_ROWS = [
    ("Symmetry",     "%"),
    ("Flatness",     "%"),
    ("L-Penumbra",   "mm"),
    ("R-Penumbra",   "mm"),
]


class ResultsPanel(QFrame):
    gamma_requested = Signal()
    report_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet("background: #fafafa;")

        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 4, 8, 4)
        outer.setSpacing(8)

        # ── Beam parameters table ──────────────────────────────────────
        bp_group = QGroupBox("Beam Parameters")
        bp_inner = QVBoxLayout(bp_group)
        bp_inner.setContentsMargins(4, 4, 4, 4)
        bp_inner.setSpacing(0)

        self._bp_table = QTableWidget(0, 0)
        self._bp_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._bp_table.setSelectionMode(QTableWidget.NoSelection)
        self._bp_table.setFocusPolicy(Qt.NoFocus)
        self._bp_table.setAlternatingRowColors(True)
        self._bp_table.verticalHeader().setDefaultSectionSize(20)
        self._bp_table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self._bp_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self._bp_table.setStyleSheet("font-size: 10px;")
        self._bp_table.setShowGrid(True)
        bp_inner.addWidget(self._bp_table)

        outer.addWidget(bp_group, stretch=3)

        # ── Gamma results ──────────────────────────────────────────────
        gamma_group = QGroupBox("Gamma Analysis")
        g_layout = QGridLayout(gamma_group)
        g_layout.setSpacing(3)

        g_layout.addWidget(_bold("Reference:"), 0, 0)
        self._ref_lbl = QLabel("—")
        self._ref_lbl.setStyleSheet("font-size: 10px; color: #2980b9;")
        g_layout.addWidget(self._ref_lbl, 0, 1)

        g_layout.addWidget(_bold("Evaluated:"), 1, 0)
        self._eval_lbl = QLabel("—")
        self._eval_lbl.setStyleSheet("font-size: 10px; color: #c0392b;")
        g_layout.addWidget(self._eval_lbl, 1, 1)

        g_layout.addWidget(_bold("Criteria:"), 2, 0)
        self._criteria_lbl = QLabel("—")
        self._criteria_lbl.setStyleSheet("font-size: 10px;")
        g_layout.addWidget(self._criteria_lbl, 2, 1)

        g_layout.addWidget(_bold("Passing Rate:"), 3, 0)
        self._passing_lbl = QLabel("—")
        self._passing_lbl.setStyleSheet("font-weight: bold; font-size: 15px;")
        g_layout.addWidget(self._passing_lbl, 3, 1)

        outer.addWidget(gamma_group, stretch=2)

        # ── Buttons ────────────────────────────────────────────────────
        btn_col = QVBoxLayout()
        btn_col.setSpacing(4)

        self._run_btn = QPushButton("Run Gamma\nAnalysis…")
        self._run_btn.setFixedWidth(110)
        self._run_btn.setMinimumHeight(45)
        self._run_btn.clicked.connect(self.gamma_requested)
        btn_col.addWidget(self._run_btn)

        self._report_btn = QPushButton("Print Report…")
        self._report_btn.setFixedWidth(110)
        self._report_btn.setMinimumHeight(35)
        self._report_btn.clicked.connect(self.report_requested)
        btn_col.addWidget(self._report_btn)

        btn_col.addStretch()
        outer.addLayout(btn_col)

    # ── Public API ───────────────────────────────────────────────────────

    def set_reference_label(self, label: str) -> None:
        self._ref_lbl.setText(_truncate(label, 55))

    def set_evaluated_label(self, label: str) -> None:
        self._eval_lbl.setText(_truncate(label, 55))

    def update_beam_params(self, results: list[dict]) -> None:
        if not results:
            self._bp_table.setRowCount(0)
            self._bp_table.setColumnCount(0)
            return

        # Determine table structure from first scan
        curve_type = results[0].get("curve_type", "PDD")
        modality   = results[0].get("modality", "XRAYS")
        if curve_type == "PDD" and modality == "ELECTRONS":
            row_defs = _ELECTRON_PDD_ROWS
        elif curve_type == "PDD":
            row_defs = _PDD_ROWS
        else:
            row_defs = _PROFILE_ROWS

        n_scans = len(results)
        n_rows = len(row_defs)

        # Build row-header labels
        v_labels = [f"{name}  ({unit})" if unit else name for name, unit in row_defs]

        self._bp_table.setRowCount(n_rows)
        self._bp_table.setColumnCount(n_scans)
        self._bp_table.setVerticalHeaderLabels(v_labels)
        self._bp_table.setHorizontalHeaderLabels(
            [_truncate(r.get("label", ""), 22) for r in results]
        )

        for col, r in enumerate(results):
            ct  = r.get("curve_type", "")
            mod = r.get("modality", "XRAYS")
            if ct == "PDD" and mod == "ELECTRONS":
                values = [
                    _fmt(r.get("dmax"),  ".2f"),
                    _fmt(r.get("r90"),   ".2f"),
                    _fmt(r.get("r80"),   ".2f"),
                    _fmt(r.get("r50"),   ".2f"),
                    _fmt(r.get("rp"),    ".2f"),
                ]
            elif ct == "PDD":
                values = [
                    _fmt(r.get("dmax"),      ".2f"),
                    _fmt(r.get("d10"),       ".2f"),
                    _fmt(r.get("d20"),       ".2f"),
                    _fmt(r.get("d20_d10"),   ".4f"),
                ]
            else:
                values = [
                    _fmt(r.get("symmetry"),       ".3f"),
                    _fmt(r.get("flatness"),       ".3f"),
                    _fmt(r.get("penumbra_left"),  ".2f"),
                    _fmt(r.get("penumbra_right"), ".2f"),
                ]

            for row, val in enumerate(values):
                if row >= n_rows:
                    break
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignCenter)
                self._bp_table.setItem(row, col, item)

    def update_gamma(self, result: dict) -> None:
        rate = result["passing_rate"]
        crit = f"{result['dose_criterion']}% / {result['dist_criterion']} mm"
        self._criteria_lbl.setText(f"{crit}, threshold {result['dose_threshold']}%")
        self._passing_lbl.setText(f"{rate:.1f}%")
        color = "#27ae60" if rate >= 95 else ("#f39c12" if rate >= 90 else "#e74c3c")
        self._passing_lbl.setStyleSheet(
            f"font-weight: bold; font-size: 15px; color: {color};"
        )

    def clear_gamma(self) -> None:
        self._criteria_lbl.setText("—")
        self._passing_lbl.setText("—")
        self._passing_lbl.setStyleSheet("font-weight: bold; font-size: 15px;")


# ── Helpers ──────────────────────────────────────────────────────────────────

def _bold(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("font-weight: bold; font-size: 10px;")
    return lbl


def _truncate(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1] + "…"


def _fmt(value, fmt: str) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    try:
        return format(value, fmt)
    except (TypeError, ValueError):
        return "n/a"

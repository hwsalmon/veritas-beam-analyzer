"""Left panel: loaded scan list with checkboxes and context menu."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QSettings, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMenu, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..parser import ScanData, parse_mcc_file
from ..reporting import MACHINES

# Matplotlib default color cycle
_COLORS = [
    "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
    "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
]

_AGL_COLOR = "#DAA520"  # goldenrod — all AGL library scans share this color
_AGL_GROUP_LABEL = "AGL Library"


class ScanPanel(QWidget):
    visibility_changed = Signal()
    reference_set = Signal(ScanData)
    evaluated_set = Signal(ScanData)
    scan_removed = Signal(ScanData)
    scans_loaded = Signal(list)  # emitted by the Load Files button with list[ScanData]
    mirror_fill_requested = Signal(ScanData)

    def __init__(self) -> None:
        super().__init__()
        self._scans: list[ScanData] = []
        self._visible: set[int] = set()           # id(scan)
        self._color_map: dict[int, str] = {}      # id(scan) -> hex color
        self._color_idx = 0
        self._items: dict[int, QTreeWidgetItem] = {}    # id(scan) -> item
        self._file_items: dict[str, QTreeWidgetItem] = {}  # path -> group item

        # AGL library tracking
        self._agl_loaded: set[tuple[str, int]] = set()   # (source_file, scan_index)
        self._agl_group_item: QTreeWidgetItem | None = None

        # PDD depth offsets: id(scan) -> mm shift applied to the depth axis
        self._depth_offsets: dict[int, float] = {}

        # Measured → AGL pairing: id(measured) → id(agl)
        self._scan_pairs: dict[int, int] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # ── Session setup (machine + physicist) ───────────────────────
        setup_group = QGroupBox("Session Setup")
        setup_layout = QVBoxLayout(setup_group)
        setup_layout.setContentsMargins(6, 6, 6, 6)
        setup_layout.setSpacing(4)

        machine_lbl = QLabel("Machine:")
        machine_lbl.setStyleSheet("font-size: 10px;")
        setup_layout.addWidget(machine_lbl)

        self._machine_combo = QComboBox()
        self._machine_combo.setStyleSheet("font-size: 10px;")
        for display_name, _ in MACHINES:
            self._machine_combo.addItem(display_name)
        setup_layout.addWidget(self._machine_combo)

        physicist_lbl = QLabel("Physicist:")
        physicist_lbl.setStyleSheet("font-size: 10px;")
        setup_layout.addWidget(physicist_lbl)

        self._physicist_edit = QLineEdit()
        self._physicist_edit.setPlaceholderText("Enter physicist name…")
        self._physicist_edit.setStyleSheet("font-size: 10px;")
        setup_layout.addWidget(self._physicist_edit)

        layout.addWidget(setup_group)

        # Restore persisted values
        _s = QSettings("Medical Physics", "Veritas Beam Analyzer")
        self._machine_combo.setCurrentIndex(
            max(0, min(int(_s.value("setup_machine_idx", 0)), len(MACHINES) - 1))
        )
        self._physicist_edit.setText(str(_s.value("setup_physicist", "")))

        # Persist on change
        self._machine_combo.currentIndexChanged.connect(self._save_setup)
        self._physicist_edit.textChanged.connect(self._save_setup)

        # ── Scan list ─────────────────────────────────────────────────
        lbl = QLabel("Loaded Scans")
        lbl.setStyleSheet("font-weight: bold; padding: 2px;")
        layout.addWidget(lbl)

        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._show_context_menu)
        self._tree.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._tree, stretch=1)

        btn_row = QHBoxLayout()
        self._load_btn = QPushButton("Load Files…")
        self._load_btn.clicked.connect(self._load_files)
        btn_row.addWidget(self._load_btn)

        self._close_btn = QPushButton("Close Data")
        self._close_btn.clicked.connect(self._close_all_scans)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._ref_lbl = QLabel("Reference: —")
        self._ref_lbl.setStyleSheet("color: #2980b9; font-size: 10px;")
        layout.addWidget(self._ref_lbl)

        self._eval_lbl = QLabel("Evaluated: —")
        self._eval_lbl.setStyleSheet("color: #c0392b; font-size: 10px;")
        layout.addWidget(self._eval_lbl)

    # ── Public API ───────────────────────────────────────────────────────

    def get_machine(self) -> tuple[str, str]:
        """Return (display_name, short_name) for the selected machine."""
        idx = self._machine_combo.currentIndex()
        return MACHINES[max(0, min(idx, len(MACHINES) - 1))]

    def get_physicist(self) -> str:
        return self._physicist_edit.text().strip()

    def add_scan(self, scan: ScanData) -> None:
        self._scans.append(scan)
        self._visible.add(id(scan))

        color = _COLORS[self._color_idx % len(_COLORS)]
        self._color_map[id(scan)] = color
        self._color_idx += 1

        # Group by source file
        src = scan.source_file
        if src not in self._file_items:
            file_item = QTreeWidgetItem(self._tree)
            file_item.setText(0, Path(src).name)
            file_item.setFlags(file_item.flags() | Qt.ItemIsAutoTristate)
            self._file_items[src] = file_item
            self._tree.expandItem(file_item)

        child = QTreeWidgetItem(self._file_items[src])
        child.setData(0, Qt.UserRole, id(scan))
        child.setText(0, scan.short_label)
        child.setToolTip(0, scan.label)
        child.setCheckState(0, Qt.Unchecked)
        child.setForeground(0, QColor(color))
        self._items[id(scan)] = child

    def add_agl_scan(self, scan: ScanData) -> bool:
        """Add *scan* to the 'AGL Library' group at the top of the tree.

        Returns False (and does nothing) if an identical scan is already loaded,
        identified by the (source_file, scan_index) tuple.
        """
        key = (scan.source_file, scan.scan_index)
        if key in self._agl_loaded:
            return False
        self._agl_loaded.add(key)

        self._scans.append(scan)
        self._visible.add(id(scan))
        self._color_map[id(scan)] = _AGL_COLOR

        # Ensure the AGL group header exists and is always at the top
        if self._agl_group_item is None:
            self._agl_group_item = QTreeWidgetItem()
            self._agl_group_item.setText(0, _AGL_GROUP_LABEL)
            self._agl_group_item.setFlags(
                self._agl_group_item.flags() | Qt.ItemIsAutoTristate
            )
            self._agl_group_item.setForeground(0, QColor(_AGL_COLOR))
            self._tree.insertTopLevelItem(0, self._agl_group_item)
            self._tree.expandItem(self._agl_group_item)

        child = QTreeWidgetItem(self._agl_group_item)
        child.setData(0, Qt.UserRole, id(scan))
        child.setText(0, scan.short_label)
        child.setToolTip(0, scan.label)
        child.setCheckState(0, Qt.Unchecked)
        child.setForeground(0, QColor(_AGL_COLOR))
        self._items[id(scan)] = child

        return True

    def get_visible_scans(self) -> list[ScanData]:
        return [s for s in self._scans if id(s) in self._visible]

    def get_all_scans(self) -> list[ScanData]:
        return list(self._scans)

    def get_color_map(self) -> dict[int, str]:
        return dict(self._color_map)

    def get_depth_offsets(self) -> dict[int, float]:
        return dict(self._depth_offsets)

    def is_agl_scan(self, scan: ScanData) -> bool:
        return (scan.source_file, scan.scan_index) in self._agl_loaded

    def set_scan_pair(self, measured: ScanData, agl: ScanData) -> None:
        """Record that *agl* is the reference for *measured*.

        When *measured* is checked in the tree, *agl* will be auto-checked too.
        """
        self._scan_pairs[id(measured)] = id(agl)

    def get_paired_agl(self, scan: ScanData) -> ScanData | None:
        """Return the AGL scan paired with *scan*, or None if no pair exists."""
        agl_id = self._scan_pairs.get(id(scan))
        if agl_id is None:
            return None
        return self._find_scan(agl_id)

    def set_depth_offset(self, scan: ScanData, value: float) -> None:
        """Apply *value* (mm) as the depth offset for *scan* and refresh the UI."""
        value = round(value, 1)
        if value == 0.0:
            self._depth_offsets.pop(id(scan), None)
        else:
            self._depth_offsets[id(scan)] = value
        item = self._items.get(id(scan))
        if item:
            suffix = f"  ({value:+.1f}mm)" if value != 0.0 else ""
            item.setText(0, scan.short_label + suffix)
        self.visibility_changed.emit()

    # ── Slots ────────────────────────────────────────────────────────────

    def _save_setup(self) -> None:
        s = QSettings("Medical Physics", "Veritas Beam Analyzer")
        s.setValue("setup_machine_idx", self._machine_combo.currentIndex())
        s.setValue("setup_physicist", self._physicist_edit.text().strip())

    def _on_item_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        scan_id = item.data(0, Qt.UserRole)
        if scan_id is None:
            return

        checked = item.checkState(0) == Qt.Checked
        if checked:
            self._visible.add(scan_id)
            # Auto-check the paired AGL reference scan (if any)
            agl_id = self._scan_pairs.get(scan_id)
            if agl_id is not None:
                agl_item = self._items.get(agl_id)
                if agl_item and agl_item.checkState(0) != Qt.Checked:
                    # Block signals to avoid re-entrance, then set check state
                    self._tree.blockSignals(True)
                    agl_item.setCheckState(0, Qt.Checked)
                    self._visible.add(agl_id)
                    self._tree.blockSignals(False)
                # Auto-assign Reference (AGL) and Evaluated (measured) roles
                agl_scan = self._find_scan(agl_id)
                meas_scan = self._find_scan(scan_id)
                if agl_scan is not None and meas_scan is not None:
                    self._ref_lbl.setText(f"Ref: {agl_scan.short_label}")
                    self.reference_set.emit(agl_scan)
                    self._eval_lbl.setText(f"Eval: {meas_scan.short_label}")
                    self.evaluated_set.emit(meas_scan)
        else:
            self._visible.discard(scan_id)
            # Auto-uncheck the paired AGL reference scan (if any)
            agl_id = self._scan_pairs.get(scan_id)
            if agl_id is not None:
                agl_item = self._items.get(agl_id)
                if agl_item and agl_item.checkState(0) == Qt.Checked:
                    self._tree.blockSignals(True)
                    agl_item.setCheckState(0, Qt.Unchecked)
                    self._visible.discard(agl_id)
                    self._tree.blockSignals(False)
        self.visibility_changed.emit()

    def _show_context_menu(self, pos) -> None:
        item = self._tree.itemAt(pos)
        if item is None:
            return
        scan_id = item.data(0, Qt.UserRole)
        if scan_id is None:
            return
        scan = self._find_scan(scan_id)
        if scan is None:
            return

        menu = QMenu(self)
        ref_action = menu.addAction("Set as Reference")
        eval_action = menu.addAction("Set as Evaluated")
        menu.addSeparator()

        shift_action = None
        mirror_action = None
        if scan.curve_type == "PDD":
            current_offset = self._depth_offsets.get(id(scan), 0.0)
            label = f"Shift Depth Axis…  (current: {current_offset:+.1f} mm)"
            shift_action = menu.addAction(label)
            menu.addSeparator()
        elif scan.curve_type in ("INPLANE_PROFILE", "CROSSPLANE_PROFILE"):
            mirror_action = menu.addAction("Mirror Fill Correction…")
            menu.addSeparator()

        remove_action = menu.addAction("Remove")

        action = menu.exec(self._tree.mapToGlobal(pos))
        if action == ref_action:
            self._ref_lbl.setText(f"Ref: {scan.short_label}")
            self.reference_set.emit(scan)
        elif action == eval_action:
            self._eval_lbl.setText(f"Eval: {scan.short_label}")
            self.evaluated_set.emit(scan)
        elif shift_action is not None and action == shift_action:
            self._shift_depth(scan)
        elif mirror_action is not None and action == mirror_action:
            self.mirror_fill_requested.emit(scan)
        elif action == remove_action:
            self._remove_scan(scan)

    def _close_all_scans(self) -> None:
        for scan in list(self._scans):
            self._remove_scan(scan)

    def _load_files(self) -> None:
        settings = QSettings("Medical Physics", "Veritas Beam Analyzer")
        last_dir = settings.value("last_open_dir", str(Path.home()))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open MCC Files", last_dir, "MCC Files (*.mcc);;All Files (*)"
        )
        if paths:
            settings.setValue("last_open_dir", str(Path(paths[0]).parent))
        new_scans: list[ScanData] = []
        for path in paths:
            try:
                for scan in parse_mcc_file(path):
                    self.add_scan(scan)
                    new_scans.append(scan)
            except Exception as e:
                print(f"Error loading {path}: {e}")
        self.visibility_changed.emit()
        if new_scans:
            self.scans_loaded.emit(new_scans)

    def _shift_depth(self, scan: ScanData) -> None:
        current = self._depth_offsets.get(id(scan), 0.0)
        value, ok = QInputDialog.getDouble(
            self, "Shift Depth Axis",
            f"Depth offset for:\n{scan.short_label}\n\n"
            "Positive values shift the curve deeper (right).\n"
            "Negative values shift it shallower (left).",
            current, -20.0, 20.0, 1,  # decimals=1
        )
        if not ok:
            return
        self.set_depth_offset(scan, value)

    # ── Internals ────────────────────────────────────────────────────────

    def _find_scan(self, scan_id: int) -> ScanData | None:
        for s in self._scans:
            if id(s) == scan_id:
                return s
        return None

    def _remove_scan(self, scan: ScanData) -> None:
        scan_id = id(scan)
        if scan in self._scans:
            self._scans.remove(scan)
        self._visible.discard(scan_id)
        self._color_map.pop(scan_id, None)
        self._depth_offsets.pop(scan_id, None)

        # Remove from AGL tracking if applicable
        agl_key = (scan.source_file, scan.scan_index)
        self._agl_loaded.discard(agl_key)

        item = self._items.pop(scan_id, None)
        if item:
            parent = item.parent()
            if parent:
                parent.removeChild(item)
                if parent.childCount() == 0:
                    idx = self._tree.indexOfTopLevelItem(parent)
                    if idx >= 0:
                        self._tree.takeTopLevelItem(idx)
                    # Remove from file_items map if it's a file group
                    for k, v in list(self._file_items.items()):
                        if v is parent:
                            del self._file_items[k]
                            break
                    # Clear the AGL group reference if it was the AGL group
                    if parent is self._agl_group_item:
                        self._agl_group_item = None

        self.scan_removed.emit(scan)

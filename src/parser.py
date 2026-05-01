"""PTW CC-Export V1.9 .mcc file parser."""
from __future__ import annotations

import numpy as np
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class ScanData:
    scan_index: int
    curve_type: str          # 'PDD', 'INPLANE_PROFILE', 'CROSSPLANE_PROFILE'
    modality: str            # 'XRAYS' or 'ELECTRONS'
    energy: float            # MV or MeV
    field_inplane: float     # mm
    field_crossplane: float  # mm
    ssd: float               # mm
    scan_depth: Optional[float]  # mm; None for PDD
    meas_date: str
    linac: str
    detector_name: str
    positions: np.ndarray    # mm
    doses: np.ndarray        # raw dose (A.U.) — or pre-converted PDD if is_pre_converted_pdd
    source_file: str
    is_pre_converted_pdd: bool = False  # True for AGL electron data (already dose, not ionization)

    @property
    def is_electron(self) -> bool:
        return self.modality == "ELECTRONS"

    @property
    def energy_unit(self) -> str:
        return "MeV" if self.is_electron else "MV"

    @property
    def short_label(self) -> str:
        curve_short = {
            "PDD": "PDD",
            "INPLANE_PROFILE": "IN",
            "CROSSPLANE_PROFILE": "CR",
        }.get(self.curve_type, self.curve_type)
        depth_str = f" d={self.scan_depth:.0f}mm" if self.scan_depth is not None else ""
        return f"Scan {self.scan_index}: {self.energy:.0f}{self.energy_unit} {curve_short}{depth_str}"

    @property
    def label(self) -> str:
        curve_short = {
            "PDD": "PDD",
            "INPLANE_PROFILE": "IN",
            "CROSSPLANE_PROFILE": "CR",
        }.get(self.curve_type, self.curve_type)
        field = f"{self.field_inplane / 10:.0f}x{self.field_crossplane / 10:.0f}cm"
        depth_str = f" d={self.scan_depth:.0f}mm" if self.scan_depth is not None else ""
        date = self.meas_date[:11] if self.meas_date else ""
        return f"{self.linac} {self.energy:.0f}{self.energy_unit} {field} {curve_short}{depth_str} [{date}]"


def parse_mcc_file(filepath: str) -> list[ScanData]:
    """Parse a PTW CC-Export V1.9 .mcc file.

    Returns a list of ScanData (one per BEGIN_SCAN block).
    """
    scans: list[ScanData] = []

    with open(filepath, "r", encoding="latin-1") as f:
        lines = f.readlines()

    in_scan = False
    in_data = False
    current_meta: dict[str, str] = {}
    current_positions: list[float] = []
    current_doses: list[float] = []
    current_scan_index = 0

    for line in lines:
        stripped = line.strip()

        if stripped.startswith("BEGIN_SCAN ") and not stripped.startswith("BEGIN_SCAN_DATA"):
            in_scan = True
            parts = stripped.split()
            current_scan_index = int(parts[1]) if len(parts) > 1 else 0
            current_meta = {}
            current_positions = []
            current_doses = []
            continue

        if stripped.startswith("END_SCAN ") and not stripped.startswith("END_SCAN_DATA"):
            if in_scan and current_positions:
                scan = _build_scan(
                    current_scan_index, current_meta,
                    current_positions, current_doses, filepath
                )
                if scan is not None:
                    scans.append(scan)
            in_scan = False
            in_data = False
            continue

        if stripped == "BEGIN_DATA":
            in_data = True
            continue

        if stripped == "END_DATA":
            in_data = False
            continue

        if in_data:
            parts = stripped.split()
            if len(parts) >= 2:
                try:
                    current_positions.append(float(parts[0]))
                    current_doses.append(float(parts[1]))
                except ValueError:
                    pass
            continue

        if in_scan and "=" in stripped:
            key, _, value = stripped.partition("=")
            current_meta[key.strip()] = value.strip()

    return scans


def _build_scan(
    scan_index: int,
    meta: dict[str, str],
    positions: list[float],
    doses: list[float],
    filepath: str,
) -> Optional[ScanData]:
    try:
        curve_type = meta.get("SCAN_CURVETYPE", "")
        # PTW modality codes: 'X' = X-rays, 'E'/'EL' = electrons, 'P' = protons
        _modality_raw = meta.get("MODALITY", "X").upper().strip()
        modality = {
            "X":  "XRAYS",
            "E":  "ELECTRONS",
            "EL": "ELECTRONS",
            "P":  "PROTONS",
        }.get(_modality_raw, _modality_raw)
        energy = float(meta.get("ENERGY", 0))
        field_inplane = float(meta.get("FIELD_INPLANE", 100))
        field_crossplane = float(meta.get("FIELD_CROSSPLANE", 100))
        ssd = float(meta.get("SSD", 1000))
        scan_depth_str = meta.get("SCAN_DEPTH", "")
        scan_depth = float(scan_depth_str) if scan_depth_str else None
        meas_date = meta.get("MEAS_DATE", "")
        linac = meta.get("LINAC", "Unknown")
        detector_name = meta.get("DETECTOR_NAME", meta.get("DETECTOR", "Unknown"))

        return ScanData(
            scan_index=scan_index,
            curve_type=curve_type,
            modality=modality,
            energy=energy,
            field_inplane=field_inplane,
            field_crossplane=field_crossplane,
            ssd=ssd,
            scan_depth=scan_depth,
            meas_date=meas_date,
            linac=linac,
            detector_name=detector_name,
            positions=np.array(positions, dtype=float),
            doses=np.array(doses, dtype=float),
            source_file=str(filepath),
        )
    except Exception as e:
        print(f"Error building scan {scan_index} from {Path(filepath).name}: {e}")
        return None

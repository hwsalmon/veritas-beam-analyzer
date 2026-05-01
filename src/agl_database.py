"""PTW AGL DATA reference beam library index and matcher."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .parser import ScanData, parse_mcc_file


def _config_path() -> Path:
    """Return the platform-appropriate config file path."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home()))
        return base / "Veritas Beam Analyzer" / "config.json"
    return Path.home() / ".config" / "veritas_beam_analyzer.json"


_CONFIG_PATH = _config_path()

_AGL_COLOR = "#DAA520"  # goldenrod — used for all AGL scans


def _is_fff(scan: ScanData) -> bool:
    """Return True when the scan's source file path contains 'FFF' (case-insensitive)."""
    return "fff" in scan.source_file.lower()


def _score(candidate: ScanData, query: ScanData) -> float:
    """Compute a match score between *candidate* (AGL) and *query* (loaded scan).

    Lower is better.  Returns float('inf') when a hard filter fails.
    """
    # Hard filters
    if candidate.curve_type != query.curve_type:
        return float("inf")
    if candidate.modality != query.modality:
        return float("inf")
    if abs(candidate.energy - query.energy) > 0.5:
        return float("inf")
    if _is_fff(candidate) != _is_fff(query):
        return float("inf")

    field_in_diff = abs(candidate.field_inplane - query.field_inplane)
    field_cr_diff = abs(candidate.field_crossplane - query.field_crossplane)
    ssd_diff = abs(candidate.ssd - query.ssd)

    if field_in_diff > 15 or field_cr_diff > 15:
        return float("inf")
    if ssd_diff > 50:
        return float("inf")

    score = field_in_diff + field_cr_diff + ssd_diff * 0.1

    if query.curve_type in ("INPLANE_PROFILE", "CROSSPLANE_PROFILE"):
        if candidate.scan_depth is None or query.scan_depth is None:
            depth_diff = 0.0
        else:
            depth_diff = abs(candidate.scan_depth - query.scan_depth)
        if depth_diff > 10:
            return float("inf")
        score += depth_diff

    return score


@dataclass
class AglDatabase:
    """Indexes .mcc files from a PTW AGL DATA folder and finds reference matches."""

    _folder: Optional[str] = field(default=None, repr=False)
    _scans: list[ScanData] = field(default_factory=list, repr=False)

    # ── Persistence ──────────────────────────────────────────────────────────

    def _load_config(self) -> None:
        """Load the configured folder path from the JSON config file."""
        if not _CONFIG_PATH.exists():
            return
        try:
            data = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
            self._folder = data.get("agl_folder") or None
        except Exception as e:
            print(f"AglDatabase: could not read config: {e}")

    def _save_config(self) -> None:
        """Persist the configured folder path to the JSON config file."""
        try:
            _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            existing: dict = {}
            if _CONFIG_PATH.exists():
                try:
                    existing = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
                except Exception:
                    pass
            existing["agl_folder"] = self._folder
            _CONFIG_PATH.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"AglDatabase: could not save config: {e}")

    # ── Public API ───────────────────────────────────────────────────────────

    @classmethod
    def create(cls) -> "AglDatabase":
        """Factory: create and auto-load config (but do NOT index yet)."""
        db = cls()
        db._load_config()
        return db

    def set_folder(self, folder: str) -> int:
        """Set the AGL folder, index all .mcc files, and persist.

        Returns the total number of scans indexed.
        """
        self._folder = folder
        self._save_config()
        return self.rebuild()

    def rebuild(self) -> int:
        """Re-index the configured folder.  Returns total scan count."""
        self._scans = []
        if not self._folder:
            return 0
        root = Path(self._folder)
        if not root.is_dir():
            print(f"AglDatabase: folder does not exist: {root}")
            return 0

        for mcc_file in sorted(root.rglob("*.mcc")):
            try:
                scans = parse_mcc_file(str(mcc_file))
                # AGL electron scans are already converted to PDD (not raw ionization)
                for s in scans:
                    if s.is_electron:
                        s.is_pre_converted_pdd = True
                self._scans.extend(scans)
            except Exception as e:
                print(f"AglDatabase: error parsing {mcc_file.name}: {e}")

        return len(self._scans)

    def find_matches(self, scan: ScanData) -> list[ScanData]:
        """Return AGL scans that match *scan*, sorted best-first (score < 300)."""
        scored: list[tuple[float, ScanData]] = []
        for candidate in self._scans:
            s = _score(candidate, scan)
            if s < 300:
                scored.append((s, candidate))
        scored.sort(key=lambda t: t[0])
        return [c for _, c in scored]

    @property
    def is_configured(self) -> bool:
        return bool(self._folder)

    @property
    def folder(self) -> Optional[str]:
        return self._folder

    @property
    def scan_count(self) -> int:
        return len(self._scans)

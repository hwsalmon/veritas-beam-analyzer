# Veritas Beam Analyzer - Project Instructions

## Project Overview

A Python GUI application to process, visualize, and analyze PTW `.mcc` water tank scan files used in medical physics (radiotherapy linac commissioning and QA).

**Application name:** Veritas Beam Analyzer
**GUI framework:** PySide6 (preferred) or Tkinter
**Plotting:** matplotlib with interactive backends
**PDF export:** reportlab or fpdf2

---

## Repository Structure

```
Scanning Tank Analysis/
├── CLAUDE.md                        # This file
├── main.py                          # Application entry point
├── src/
│   ├── parser.py                    # MCC file parser
│   ├── analysis.py                  # Gamma analysis, symmetry/flatness
│   ├── normalization.py             # Data normalization routines
│   ├── gui/
│   │   ├── main_window.py           # Main application window
│   │   ├── scan_panel.py            # Left panel: file list with checkboxes
│   │   ├── plot_widget.py           # Central matplotlib plot area
│   │   └── results_panel.py        # Bottom results summary panel
│   └── reporting.py                 # PDF report generation
├── Test Data/
│   ├── Acceptance Data/06 MV/       # Reference/commissioning scans
│   └── Annual Scan Data (to be compaired)/06 MV/  # QA scans to compare
└── requirements.txt
```

---

## PTW MCC File Format (CC-Export V1.9)

### File Skeleton

```
BEGIN_SCAN_DATA
    FORMAT=CC-Export V1.9
    FILE_CREATION_DATE=...
    LAST_MODIFIED=...
    BEGIN_SCAN  1
        <metadata key=value pairs>
        BEGIN_DATA
            <position>    <dose>    [<reference_dosemeter>]
            ...
        END_DATA
    END_SCAN  1
    BEGIN_SCAN  2
        ...
    END_SCAN  2
END_SCAN_DATA
```

### Key Points

- A single `.mcc` file can contain **multiple scans** (BEGIN_SCAN 1, 2, 3...).
- The CRIN test file contains 4 scans: 2x INPLANE_PROFILE + 2x CROSSPLANE_PROFILE.
- Metadata fields are indented with tabs and use `KEY=VALUE` format.
- Data lines inside `BEGIN_DATA`/`END_DATA` blocks are tab-separated.
- Values use scientific notation (e.g., `45.140E+00`, `272.26E-03`) — Python `float()` parses these directly.

### Critical Metadata Fields to Extract Per Scan

| Field | Description |
|---|---|
| `SCAN_CURVETYPE` | `PDD`, `INPLANE_PROFILE`, or `CROSSPLANE_PROFILE` |
| `ENERGY` | Beam energy in MV (e.g., `6.00`) |
| `FIELD_INPLANE` | Inplane field size in mm |
| `FIELD_CROSSPLANE` | Crossplane field size in mm |
| `SSD` | Source-to-surface distance in mm |
| `MEAS_DATE` | Measurement date/time |
| `LINAC` | Machine name (e.g., `STANDARD`, `VERSAHD`) |
| `SCAN_DEPTH` | Depth for profile scans (mm) — absent for PDD |
| `NOMINAL_DMAX` | Nominal depth of dose maximum in mm |
| `DETECTOR_NAME` | Detector identifier |

### Data Columns

- **Older files (2-column):** `Position/Depth` `Dose`
- **Newer files (3-column):** `Position/Depth` `Dose` `Reference_Dosemeter`

For analysis, use only the **Dose** column (column index 1). The reference dosemeter (column 2) is used for normalization by the scanner software and can be ignored for downstream analysis.

### Coordinate Convention

- **PDD scans:** Position = depth in mm (positive, increasing into phantom). Independent axis.
- **INPLANE_PROFILE scans:** Position = inplane off-axis distance in mm (negative = gun side, positive = target side).
- **CROSSPLANE_PROFILE scans:** Position = crossplane off-axis distance in mm (negative = left, positive = right).
- Data origin (0.0) = central axis / isocenter projection.

---

## Test Data Reference

### Acceptance (Reference) Data — `Test Data/Acceptance Data/06 MV/`

| File | SCAN_CURVETYPE | Field Size | SSD | LINAC | Notes |
|---|---|---|---|---|---|
| `X06 OPEN 10X10 PDD TBA...mcc` | PDD | 10x10 cm | 900 mm | STANDARD | 357 data points, 2-col |
| `X06 OPEN 30X30 IN TBA...mcc` | INPLANE_PROFILE | 30x30 cm | 900 mm | STANDARD | depth=100mm, 2-col |
| `X06 OPEN 30X30 CR TBA...mcc` | CROSSPLANE_PROFILE | 30x30 cm | 900 mm | STANDARD | depth=100mm, 2-col |

### Annual QA Data — `Test Data/Annual Scan Data (to be compaired)/06 MV/`

| File | Scans | Content | LINAC | Notes |
|---|---|---|---|---|
| `X06 OPEN 10X10 PDD TBA...mcc` | 1 | PDD 10x10 | VERSAHD | 3-col data, depth starts at -1.20 mm |
| `X06 OPEN 30X30 CRIN TBA...mcc` | 4 | 2x IN + 2x CR profiles | VERSAHD | 3-col data, different depths |

### Observed Quirks in Test Data

- Annual PDD scan starts at depth `-1.20 mm` (negative depths possible due to surface detection — handle gracefully).
- The `CORRECTIONS` field may include `SHIFT_DEPTH_AXIS` for newer scans.
- Older files use `INPLANE_AXIS_DIR=TARGET_GUN`; newer use `GUN_TARGET` — axis direction may be reversed.
- The `BLOCK` key appears in newer format files but not older ones — parser must be tolerant of unknown keys.

---

## Parser Implementation Guide (`src/parser.py`)

```python
@dataclass
class ScanData:
    scan_index: int          # Which BEGIN_SCAN N block
    curve_type: str          # 'PDD', 'INPLANE_PROFILE', 'CROSSPLANE_PROFILE'
    energy: float            # MV
    field_inplane: float     # mm
    field_crossplane: float  # mm
    ssd: float               # mm
    scan_depth: float | None # mm, None for PDD
    meas_date: str
    linac: str
    detector_name: str
    positions: np.ndarray    # mm
    doses: np.ndarray        # raw dose values (A.U.)
    source_file: str         # absolute path of .mcc file
```

**Parsing strategy:**
1. Read file line-by-line.
2. Track state: inside `BEGIN_SCAN` block, inside `BEGIN_DATA` block.
3. Parse `KEY=VALUE` metadata lines by splitting on first `=`.
4. Parse data lines by splitting on whitespace; take columns 0 and 1.
5. One `.mcc` file → returns a `list[ScanData]`.

---

## Normalization Rules (`src/normalization.py`)

- **PDD:** Normalize so that the maximum dose = 100%. Find `Dmax` as the position where dose is maximum.
- **Profiles (INPLANE/CROSSPLANE):** Normalize to the central axis value (position closest to 0.0 mm) = 100%.
- Apply normalization before plotting and before gamma analysis.
- Store both raw and normalized doses in the data model (normalize on demand, not destructively).

---

## Gamma Analysis (`src/analysis.py`)

### 1D Gamma Formula

For each evaluated point `r_e`:

```
gamma(r_e) = min over all r_r of: sqrt(
    (dose_e(r_e) - dose_r(r_r))^2 / (dose_criterion * dose_r_max)^2
    + (r_e - r_r)^2 / distance_criterion^2
)
```

Where:
- `dose_criterion`: fractional dose tolerance (e.g., 0.03 for 3%)
- `distance_criterion`: distance-to-agreement in mm (e.g., 3 mm)
- `dose_r_max`: maximum dose of the reference scan (for global normalization)

### Implementation Steps

1. Interpolate both reference and evaluated scans onto a fine common grid (0.1 mm spacing).
2. Apply dose threshold: only evaluate points where evaluated dose > threshold% of max dose.
3. Compute gamma index for each evaluated point.
4. Passing rate = (count of points with gamma <= 1.0) / (total evaluated points) * 100%.

### User-Configurable Parameters

- Dose criterion: % (default 3%)
- Distance criterion: mm (default 3 mm)
- Dose threshold: % of max dose (default 10%)
- Global vs local normalization option

---

## Beam Parameter Calculations (`src/analysis.py`)

### Symmetry (for profiles)

```
Symmetry (%) = max(|D(+x) - D(-x)|) / D(0) * 100
```
Evaluated over the field interior (within 80% of field width).

### Flatness (for profiles)

```
Flatness (%) = (Dmax - Dmin) / (Dmax + Dmin) * 100
```
Evaluated over the field interior (within 80% of field width, IEC definition).

### Dmax (for PDD)

Depth in mm at which the maximum dose occurs. Find by interpolation for sub-mm accuracy.

---

## GUI Architecture

### Layout

```
+---------------------------------------------------+
| Menu Bar (File, Analysis, Report)                 |
+----------------+----------------------------------+
| Scan Panel     | Plot Area (matplotlib canvas)    |
| (left ~25%)    |                                  |
|                | Toolbar (zoom/pan/home)           |
| [ ] Scan 1     |                                  |
| [ ] Scan 2     | [Compare Scans] [Clear]          |
|                |                                  |
| [Load Files]   |                                  |
| [Remove]       |                                  |
+----------------+----------------------------------+
| Results Panel (bottom): Gamma%, Dmax, Sym, Flat  |
+---------------------------------------------------+
```

### Scan Panel (Left)

- QTreeWidget or QListWidget with checkboxes.
- Each item shows: `[LINAC] [Energy]MV [FieldSize] [CurveType] [Date]`
- Toggle visibility on plot by checking/unchecking.
- Right-click context menu: "Set as Reference", "Set as Evaluated", "Remove".
- Group by file; show sub-items for each scan within a file.

### Plot Area (Center)

- Embedded matplotlib FigureCanvas.
- Navigation toolbar (zoom, pan, reset).
- Legend showing scan labels.
- Separate subplot for Gamma Index when analysis is run.
- Auto-color assignment per scan (use matplotlib color cycle).
- PDD and profile scans should NOT be mixed on the same plot — show a warning if attempted.

### Results Panel (Bottom)

- QTableWidget or labels showing:
  - Gamma Passing Rate (%)
  - Gamma criteria used (e.g., "3%/3mm")
  - Dmax depth (mm) for PDD
  - Symmetry (%) for profiles
  - Flatness (%) for profiles

---

## PDF Report (`src/reporting.py`)

### Content

1. **Header:** Application name, report date, Linac, Energy, Field Size, SSD, Detector
2. **Scan Comparison Plot:** Embedded PNG of the matplotlib figure
3. **Gamma Analysis Plot:** Embedded PNG of the gamma index plot
4. **Results Table:**
   - Reference scan: file, date, curve type
   - Evaluated scan: file, date, curve type
   - Gamma criteria, threshold, passing rate
   - Dmax / Symmetry / Flatness values

### Implementation

- Use `matplotlib.figure.Figure.savefig()` to export plots as PNG to a `BytesIO` buffer.
- Use `reportlab` (preferred) or `fpdf2` for PDF assembly.
- Prompt user for save path via `QFileDialog`.

---

## Dependencies (requirements.txt)

```
PySide6>=6.5
matplotlib>=3.7
numpy>=1.24
scipy>=1.10        # For interpolation in gamma analysis
reportlab>=4.0     # PDF generation
```

---

## Development & Testing Notes

- Run with: `python main.py`
- The test data directory contains both 2-column and 3-column `.mcc` files — the parser must handle both.
- Test the parser against all 5 files in `Test Data/` before building the GUI.
- The gamma analysis is primarily useful when comparing the same curve type (PDD vs PDD, or matching profile type vs same profile type) at the same field size.
- Ensure the application does not crash on files with unexpected metadata keys (use `dict.get()` with defaults).

# Veritas Beam Analyzer

A Python desktop application for processing, visualizing, and analyzing PTW `.mcc` water tank scan files used in medical physics — radiotherapy linac commissioning and routine QA.

## Features

- **Load `.mcc` files** — supports PTW CC-Export V1.9 format; 2-column and 3-column data; multiple scans per file
- **Curve types** — PDD (depth-dose), inplane profile, and crossplane profile
- **Modalities** — photon (X-ray) and electron beams
- **Normalization** — automatic normalization to Dmax (PDD) or central-axis value (profiles)
- **Beam parameters** — Dmax, D10, D20, D20/D10 (PDD); symmetry, flatness, left/right penumbra (profiles); electron R90, R80, R50, Rp
- **Gamma analysis** — configurable dose/distance criteria (default 2%/2 mm), vectorised NumPy implementation
- **AGL reference library** — index your PTW AGL DATA folder; auto-match reference curves to loaded QA scans
- **Pass/Fail grading** — AAPM TG-142 / Elekta annual QA tolerances applied automatically
- **PDF reports** — ReportLab-generated multi-page reports with embedded plots, parameter tables, and fit-for-service summary
- **Deconvolution** — optional detector response correction for profiles (Gaussian finite-size correction)

---

## Requirements

| Component | Version |
|-----------|---------|
| Python    | 3.10 or later |
| PySide6   | ≥ 6.5 |
| matplotlib | ≥ 3.7 |
| NumPy     | ≥ 1.24 |
| SciPy     | ≥ 1.10 |
| ReportLab | ≥ 4.0 |

---

## Installation

### Windows

1. **Install Python 3.10+**

   Download the installer from [python.org](https://www.python.org/downloads/). During installation, check **"Add Python to PATH"**.

   Verify in a Command Prompt:
   ```cmd
   python --version
   ```

2. **Download or clone the repository**

   If you have Git installed:
   ```cmd
   git clone https://github.com/hwsalmon/veritas-beam-analyzer.git
   cd veritas-beam-analyzer
   ```

   Or download the ZIP from GitHub and extract it.

3. **Create a virtual environment** (recommended)

   ```cmd
   python -m venv .venv
   .venv\Scripts\activate
   ```

   You should see `(.venv)` at the start of your prompt.

4. **Install dependencies**

   ```cmd
   pip install -r requirements.txt
   ```

5. **Run the application**

   ```cmd
   python main.py
   ```

   > **Tip:** Create a shortcut. Right-click the desktop → New → Shortcut. Set the target to:
   > ```
   > "C:\Path\To\.venv\Scripts\python.exe" "C:\Path\To\veritas-beam-analyzer\main.py"
   > ```

---

### Linux

1. **Install Python 3.10+** (most distros ship with this; check with `python3 --version`)

   On Fedora/RHEL:
   ```bash
   sudo dnf install python3 python3-venv
   ```
   On Ubuntu/Debian:
   ```bash
   sudo apt install python3 python3-venv
   ```

2. **Clone the repository**

   ```bash
   git clone https://github.com/hwsalmon/veritas-beam-analyzer.git
   cd veritas-beam-analyzer
   ```

3. **Create a virtual environment**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

4. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

5. **Run**

   ```bash
   python3 main.py
   ```

---

### macOS

1. Install Python 3.10+ via [python.org](https://www.python.org/downloads/) or Homebrew:
   ```bash
   brew install python@3.12
   ```

2. Follow the same steps as Linux (steps 2–5), using `python3` and `source .venv/bin/activate`.

---

## Quick Start

### 1. Load scan files

- Click **File → Open MCC Files…** (or the **Load Files** button in the left panel).
- Select one or more `.mcc` files. All scans contained in each file are listed in the panel with checkboxes.

### 2. Set reference and evaluated scans

- **Right-click** a scan in the list and choose **Set as Reference** or **Set as Evaluated**.
- Alternatively, configure the **AGL Library** (see below) for automatic matching.

### 3. Run analysis

- Click **Analysis → Run Gamma Analysis…** to open the gamma criteria dialog.
- Beam parameters (Dmax, symmetry, flatness, etc.) are computed automatically whenever scans are displayed.

### 4. Export a report

- Click **File → Export PDF Report…** (or `Ctrl+P`).
- Choose a save location. The PDF includes plots, beam parameter tables, pass/fail grading, and a physicist sign-off section.

---

## AGL Reference Library

The AGL library lets you compare measured QA scans against your commissioning (acceptance) reference data automatically.

1. Click **Library → Configure AGL Folder…**
2. Browse to the root of your **PTW AGL DATA** folder (the folder that contains subfolders like `X06`, `X10`, `X06FFF`, `E6`, etc.).
3. Click **Library → Rebuild Index** — the status bar shows the number of scans indexed.
4. Load a QA `.mcc` file. If a unique matching AGL curve is found, it is automatically set as the Reference scan and your measured scan as Evaluated.

The AGL folder path is saved per-user so you only need to configure it once:
- **Windows:** `%APPDATA%\Veritas Beam Analyzer\config.json`
- **Linux/macOS:** `~/.config/veritas_beam_analyzer.json`

---

## Configuration

User preferences (last-opened directory, window state) are stored via Qt's native settings mechanism:
- **Windows:** Registry under `HKCU\Software\Medical Physics\Veritas Beam Analyzer`
- **Linux:** `~/.config/Medical Physics/Veritas Beam Analyzer.conf`
- **macOS:** `~/Library/Preferences/com.Medical Physics.Veritas Beam Analyzer.plist`

---

## Test Data

The `Test Data/` folder contains sample `.mcc` files that exercise the parser:

| Directory | Content |
|-----------|---------|
| `Test Data/Acceptance Data/06 MV/` | 3 reference scans — PDD + inplane + crossplane (10×10 and 30×30 cm, 2-column format) |
| `Test Data/Annual Scan Data (to be compaired)/06 MV/` | 2 annual QA scan files — PDD and a CRIN file with 4 scans (3-column format) |

---

## Project Layout

```
veritas-beam-analyzer/
├── main.py                        # Entry point
├── requirements.txt
├── assets/                        # Application icons
└── src/
    ├── parser.py                  # .mcc file parser → ScanData dataclass
    ├── normalization.py           # Dmax, normalize()
    ├── analysis.py                # gamma_analysis(), symmetry(), flatness(), penumbra()
    ├── electron_analysis.py       # R90, R80, R50, Rp for electron PDDs
    ├── deconvolution.py           # Detector response correction
    ├── agl_database.py            # AGL reference library index and matcher
    ├── reporting.py               # ReportLab PDF generation
    └── gui/
        ├── main_window.py         # Main window, menus, gamma dialog
        ├── scan_panel.py          # Left panel — scan list, machine/physicist setup
        ├── plot_widget.py         # Matplotlib canvas + navigation toolbar
        └── results_panel.py       # Bottom results summary
```

---

## Troubleshooting

**PySide6 fails to install on Windows**
> Ensure you have a 64-bit Python 3.10+ installation. Run `python -m pip install --upgrade pip` first.

**`No module named 'PySide6'` when running `python main.py`**
> Make sure your virtual environment is activated (`.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on Linux/macOS).

**Blank plot area on Linux**
> Verify that the Qt platform plugins are available: `pip install PySide6` installs them, but some minimal Linux environments may need `sudo apt install libxcb-cursor0` or equivalent.

**Application icon missing on Windows**
> This is cosmetic only — the app will run normally. Icon support requires `PySide6` ≥ 6.5 which is already listed in requirements.

---

## For Medical Physics Use

This application is intended as a **quality assurance tool** to assist qualified medical physicists. All analysis results must be reviewed by a qualified medical physicist before being used to make clinical decisions. The PDF report includes a physicist sign-off section for documentation purposes.

---

## License

For internal departmental use. Contact the author for redistribution rights.

"""PDF report generation using ReportLab."""
from __future__ import annotations

import io
import math
from datetime import datetime
from typing import Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm, inch
from reportlab.platypus import (
    Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

# Usable content width: US Letter (8.5") − 2×0.75" margins = 7.0"
_W = 7.0 * inch

from .parser import ScanData

# ── Machine registry ─────────────────────────────────────────────────────────

MACHINES: list[tuple[str, str]] = [
    ("VersaHD (1)  SN 153991",  "VersaHD_1"),
    ("VersaHD (2)  SN 156724",  "VersaHD_2"),
    ("VersaHD (MV) SN 154613",  "VersaHD_MV"),
]

# ── Parameter row definitions ─────────────────────────────────────────────────

_PDD_PARAMS = [
    ("dmax",           "Dmax",        "mm", ".2f"),
    ("d10",            "D10",         "%",  ".2f"),
    ("d20",            "D20",         "%",  ".2f"),
    ("d20_d10",        "D20/D10",     "",   ".4f"),
]

_ELECTRON_PDD_PARAMS = [
    ("dmax",   "dMax",  "mm", ".2f"),
    ("r90",    "R90",   "mm", ".2f"),
    ("r80",    "R80",   "mm", ".2f"),
    ("r50",    "R50",   "mm", ".2f"),
    ("rp",     "Rp",    "mm", ".2f"),
]

_PROFILE_PARAMS = [
    ("symmetry",       "Symmetry",    "%",  ".3f"),
    ("flatness",       "Flatness",    "%",  ".3f"),
    ("penumbra_left",  "L-Penumbra",  "mm", ".2f"),
    ("penumbra_right", "R-Penumbra",  "mm", ".2f"),
]

# ── AAPM TG-142 / Elekta annual QA tolerances ────────────────────────────────
# (key, tolerance_value, mode)
# mode 'abs_val'  → |measured| ≤ tol          (for symmetry: ref is ~0)
# mode 'abs_diff' → |measured − ref| ≤ tol
# mode 'rel_diff' → |(measured−ref)/ref|×100 ≤ tol  (%)

_TOLERANCES: dict[str, tuple] = {
    # Photon PDD
    "symmetry":       (2.0,  "abs_val"),   # |sym %| ≤ 2 %
    "flatness":       (1.0,  "abs_diff"),  # within 1 % point of ref
    "penumbra_left":  (2.0,  "abs_diff"),  # within 2 mm
    "penumbra_right": (2.0,  "abs_diff"),  # within 2 mm
    "dmax":           (2.0,  "abs_diff"),  # within 2 mm
    "d10":            (1.0,  "abs_diff"),  # within 1 % point
    "d20":            (1.0,  "abs_diff"),  # within 1 % point
    "d20_d10":        (0.5,  "rel_diff"),  # within 0.5 % relative
    # Electron PDD (AAPM TG-40 / TG-142 electron beam tolerances)
    "r90":            (2.0,  "abs_diff"),  # within 2 mm
    "r80":            (2.0,  "abs_diff"),  # within 2 mm
    "r50":            (1.0,  "abs_diff"),  # within 1 mm — R50 is energy indicator
    "rp":             (2.0,  "abs_diff"),  # within 2 mm
}


# ── Public API ────────────────────────────────────────────────────────────────

def default_pdf_filename(machine_short: str, scans: list[ScanData]) -> str:
    """Build a sensible default filename from machine + scan metadata."""
    if not scans:
        return f"{machine_short}_beam_report.pdf"
    s = scans[0]
    energy   = f"{s.energy:.0f}{s.energy_unit}"
    type_str = {"PDD": "PDD", "INPLANE_PROFILE": "InPlane",
                "CROSSPLANE_PROFILE": "CrossPlane"}.get(s.curve_type, "Profile")
    field    = f"{s.field_inplane / 10:.0f}x{s.field_crossplane / 10:.0f}"
    return f"{machine_short}_{energy}_{type_str}_{field}.pdf"


def generate_report(
    path: str,
    scans: list[ScanData],
    beam_params: list[dict],
    gamma_result: Optional[dict],
    reference_scan: Optional[ScanData],
    evaluated_scan: Optional[ScanData],
    plot_image: Optional[bytes],
    gamma_image: Optional[bytes],
    machine_name: str = "",
    agl_scan_ids: Optional[set] = None,
    physicist_name: str = "",
    profile_gamma_results: Optional[dict] = None,  # {scan_depth: gamma_result}
    gamma_criteria: Optional[dict] = None,
) -> None:
    if agl_scan_ids is None:
        agl_scan_ids = set()
    if profile_gamma_results is None:
        profile_gamma_results = {}
    if gamma_criteria is None:
        gamma_criteria = {"dose_criterion": 2.0, "dist_criterion": 2.0, "dose_threshold": 10.0}

    doc = SimpleDocTemplate(
        path, pagesize=letter,
        rightMargin=0.75 * inch, leftMargin=0.75 * inch,
        topMargin=0.75 * inch,   bottomMargin=0.75 * inch,
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "AppTitle",
        parent=styles["Normal"],
        fontSize=12,
        fontName="Helvetica-Bold",
        textColor=colors.HexColor("#2c3e50"),
        spaceAfter=1 * mm,
    )
    sub_style = ParagraphStyle(
        "AppSub",
        parent=styles["Normal"],
        fontSize=8,
        textColor=colors.HexColor("#7f8c8d"),
        spaceAfter=2 * mm,
    )
    h3_style = ParagraphStyle(
        "H3Compact",
        parent=styles["Normal"],
        fontSize=9,
        fontName="Helvetica-Bold",
        textColor=colors.HexColor("#2c3e50"),
        spaceBefore=2 * mm,
        spaceAfter=1 * mm,
    )
    body_style = ParagraphStyle(
        "Body9", parent=styles["Normal"], fontSize=9, spaceAfter=1 * mm,
    )

    story: list = []

    # ── Title ──────────────────────────────────────────────────────────────
    story.append(Paragraph("Veritas Beam Analyzer", title_style))
    story.append(Paragraph("Water Tank Scan Analysis Report", sub_style))
    story.append(_hline())
    story.append(Spacer(1, 1 * mm))

    # ── Header info block (2-column layout) ───────────────────────────────
    first = scans[0] if scans else None
    curve_label = {
        "PDD":              "PDD",
        "INPLANE_PROFILE":  "Inplane Profile",
        "CROSSPLANE_PROFILE": "Crossplane Profile",
    }.get(first.curve_type if first else "", "—")
    is_pdd = (first.curve_type == "PDD") if first else False

    info_rows = [
        ["Machine:",    machine_name or "—",
         "Report Date:", datetime.now().strftime("%d-%b-%Y  %H:%M")],
        ["Physicist:",  physicist_name or "—",
         "Energy:",     f"{first.energy:.0f} {first.energy_unit}" if first else "—"],
        ["Curve Type:", curve_label,
         "SSD:",        f"{first.ssd:.0f} mm" if first else "—"],
        ["Detector:",   first.detector_name if first else "—", "", ""],
    ]
    _hw = (_W - 4 * mm) / 2
    info_table = Table(info_rows, colWidths=[28*mm, _hw - 28*mm, 28*mm, _hw - 28*mm])
    info_table.setStyle(TableStyle([
        ("FONTNAME",       (0, 0), (-1, -1), "Helvetica"),
        ("FONTNAME",       (0, 0), (0, -1),  "Helvetica-Bold"),
        ("FONTNAME",       (2, 0), (2, -1),  "Helvetica-Bold"),
        ("FONTSIZE",       (0, 0), (-1, -1), 8),
        ("TOPPADDING",     (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING",  (0, 0), (-1, -1), 1),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1),
         [colors.white, colors.HexColor("#f4f6f7")]),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 2 * mm))

    # ── Measurement details ────────────────────────────────────────────────
    story.append(Paragraph("Measurement Details", h3_style))

    def _scan_role(scan: ScanData) -> str:
        return "AGL Reference" if id(scan) in agl_scan_ids else "Measured"

    if is_pdd:
        scan_hdr  = ["Role", "Curve Type", "Meas. Date", "Detector"]
        col_widths = [34*mm, 22*mm, 28*mm, _W - 34*mm - 22*mm - 28*mm]
        scan_rows  = [scan_hdr]
        for scan in scans:
            ct = {"PDD": "PDD", "INPLANE_PROFILE": "Inplane",
                  "CROSSPLANE_PROFILE": "Crossplane"}.get(scan.curve_type, scan.curve_type)
            scan_rows.append([_scan_role(scan), ct,
                               scan.meas_date[:11], scan.detector_name])
    else:
        scan_hdr  = ["Role", "Type", "Depth (mm)", "Date", "Detector"]
        col_widths = [32*mm, 20*mm, 20*mm, 24*mm, _W - 32*mm - 20*mm - 20*mm - 24*mm]
        scan_rows  = [scan_hdr]
        for scan in scans:
            ct    = {"PDD": "PDD", "INPLANE_PROFILE": "Inplane",
                     "CROSSPLANE_PROFILE": "Crossplane"}.get(scan.curve_type, scan.curve_type)
            depth = f"{scan.scan_depth:.1f}" if scan.scan_depth is not None else "—"
            scan_rows.append([_scan_role(scan), ct, depth,
                               scan.meas_date[:11], scan.detector_name])

    scan_table = Table(scan_rows, colWidths=col_widths)
    scan_table.setStyle(_base_table_style())
    story.append(scan_table)
    story.append(Spacer(1, 2 * mm))

    # ── Dose comparison plot ───────────────────────────────────────────────
    if plot_image:
        story.append(Image(io.BytesIO(plot_image), width=_W, height=_W * 0.58))

    story.append(PageBreak())

    # ── Page 2: Beam parameters ────────────────────────────────────────────
    if beam_params:
        story.append(Paragraph("Beam Parameters", h3_style))
        _append_beam_params_table(
            story, beam_params, scans, agl_scan_ids, evaluated_scan,
            profile_gamma_results, gamma_criteria,
        )
        story.append(Spacer(1, 2 * mm))

    # ── Gamma analysis — compact horizontal layout (PDD only) ─────────────
    if gamma_result and is_pdd:
        story.append(Paragraph("Gamma Analysis", h3_style))

        rate       = gamma_result["passing_rate"]
        pass_color = (
            colors.HexColor("#27ae60") if rate >= 95
            else colors.HexColor("#f39c12") if rate >= 90
            else colors.HexColor("#e74c3c")
        )

        ref_lbl  = ("AGL Reference"
                    if reference_scan and id(reference_scan) in agl_scan_ids
                    else (reference_scan.short_label if reference_scan else "—"))
        eval_lbl = "Measured" if evaluated_scan else "—"

        g_hdr  = ["Reference", "Evaluated", "Criteria",
                  "Threshold", "Evaluated pts", "Passing", "Pass Rate"]
        g_data = [
            ref_lbl,
            eval_lbl,
            f"{gamma_result['dose_criterion']}% / {gamma_result['dist_criterion']} mm",
            f"{gamma_result['dose_threshold']} %",
            str(gamma_result["n_evaluated"]),
            str(gamma_result["n_passing"]),
            f"{rate:.1f} %",
        ]
        g_rows = [g_hdr, g_data]
        cw     = _W / 7
        g_table = Table(g_rows, colWidths=[cw] * 7)
        g_style = _base_table_style()
        g_style.add("BACKGROUND", (-1, 1), (-1, 1), pass_color)
        g_style.add("TEXTCOLOR",  (-1, 1), (-1, 1), colors.white)
        g_style.add("FONTNAME",   (-1, 1), (-1, 1), "Helvetica-Bold")
        g_table.setStyle(g_style)
        story.append(g_table)
        story.append(Spacer(1, 1 * mm))

        if gamma_image:
            story.append(Image(io.BytesIO(gamma_image), width=_W, height=_W * 0.23))

        story.append(Spacer(1, 1 * mm))

    # ── Analysis summary / fit-for-service ────────────────────────────────
    _append_summary(
        story, beam_params, agl_scan_ids, profile_gamma_results,
        scans, machine_name, is_pdd,
    )

    # ── Physicist sign-off ─────────────────────────────────────────────────
    story.append(Spacer(1, 3 * mm))
    story.append(_hline())
    story.append(Spacer(1, 2 * mm))

    sign_name = physicist_name if physicist_name else "___________________________"
    sign_date = datetime.now().strftime("%d-%b-%Y")
    sign_rows = [
        ["Electronically reviewed and signed by Physicist:", sign_name],
        ["Review date:", sign_date],
    ]
    sign_table = Table(sign_rows, colWidths=[80 * mm, 90 * mm])
    sign_table.setStyle(TableStyle([
        ("FONTNAME",      (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 9),
        ("TOPPADDING",    (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LINEBELOW",     (1, 0), (1, 0), 0.5, colors.HexColor("#2c3e50")),
    ]))
    story.append(sign_table)
    story.append(Spacer(1, 3 * mm))
    story.append(_hline())
    story.append(
        Paragraph(
            "Generated by Veritas Beam Analyzer — For Quality Assurance purposes only.",
            styles["Italic"],
        )
    )

    doc.build(story)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _depth_label(depth_mm: Optional[float]) -> str:
    if depth_mm is None:
        return "Unknown depth"
    if depth_mm < 30:
        return f"Dmax  ({depth_mm:.1f} mm)"
    if 90 <= depth_mm <= 110:
        return f"d = 10 cm  ({depth_mm:.1f} mm)"
    if 190 <= depth_mm <= 210:
        return f"d = 20 cm  ({depth_mm:.1f} mm)"
    return f"Depth {depth_mm:.1f} mm"


def _append_beam_params_table(
    story: list,
    beam_params: list[dict],
    scans: list[ScanData],
    agl_scan_ids: set,
    evaluated_scan: Optional[ScanData],
    profile_gamma_results: dict,
    gamma_criteria: dict,
) -> None:
    """Render beam parameters.

    PDD  : one transposed table (Param | AGL Ref | Measured | Pass/Fail).
    Profile: one section per depth (same 4-col table + mini gamma block),
             sorted shallowest → deepest.
    """
    if not beam_params:
        return

    is_pdd     = beam_params[0].get("curve_type", "PDD") == "PDD"
    is_electron = beam_params[0].get("modality", "XRAYS") == "ELECTRONS"

    if is_pdd:
        pdd_params = _ELECTRON_PDD_PARAMS if is_electron else _PDD_PARAMS
        _render_param_table(story, beam_params, scans, agl_scan_ids,
                            evaluated_scan, pdd_params, None, gamma_criteria)
    else:
        # Pair AGL and measured scans whose depths are within 2 mm of each other.
        # Keyed by the measured scan's depth so gamma_results lookup works.
        _DEPTH_TOL = 2.0
        agl_bps  = [bp for bp in beam_params if bp.get("_is_agl")]
        meas_bps = [bp for bp in beam_params if not bp.get("_is_agl")]

        paired: dict[Optional[float], list[dict]] = {}
        used_agl_ids: set = set()

        for meas_bp in meas_bps:
            meas_d = meas_bp.get("scan_depth")
            best_agl, best_diff = None, float("inf")
            for agl_bp in agl_bps:
                agl_d = agl_bp.get("scan_depth")
                if meas_d is None or agl_d is None:
                    continue
                diff = abs(meas_d - agl_d)
                if diff <= _DEPTH_TOL and diff < best_diff:
                    best_agl, best_diff = agl_bp, diff
            group: list[dict] = []
            if best_agl is not None:
                group.append(best_agl)
                used_agl_ids.add(best_agl.get("_scan_id"))
            group.append(meas_bp)
            paired.setdefault(meas_d, []).extend(group)

        # AGL scans with no measured partner within 2 mm — show alone
        for agl_bp in agl_bps:
            if agl_bp.get("_scan_id") not in used_agl_ids:
                paired.setdefault(agl_bp.get("scan_depth"), []).append(agl_bp)

        styles      = getSampleStyleSheet()
        depth_style = ParagraphStyle(
            "DepthLbl", parent=styles["Normal"],
            fontSize=8, fontName="Helvetica-Bold",
            textColor=colors.HexColor("#2c3e50"),
            spaceAfter=1 * mm, spaceBefore=3 * mm,
        )

        for depth in sorted(paired, key=lambda d: (d is None, d or 0)):
            group       = paired[depth]
            gamma_res   = profile_gamma_results.get(depth)
            block: list = [Paragraph(_depth_label(depth), depth_style)]
            _render_param_table(block, group, scans, agl_scan_ids,
                                evaluated_scan, _PROFILE_PARAMS,
                                gamma_res, gamma_criteria)
            # Embed gamma plot image for this depth
            if gamma_res is not None and "positions" in gamma_res:
                gamma_bytes = _gamma_plot_bytes(gamma_res)
                if gamma_bytes:
                    block.append(Spacer(1, 1 * mm))
                    block.append(Image(io.BytesIO(gamma_bytes), width=_W, height=_W * 0.18))
            story.append(KeepTogether(block))


def _render_param_table(
    story: list,
    beam_params: list[dict],
    scans: list[ScanData],
    agl_scan_ids: set,
    evaluated_scan: Optional[ScanData],
    param_defs: list[tuple],
    gamma_res: Optional[dict],
    gamma_criteria: dict,
) -> None:
    """Build a single 4-column param table (Param | AGL Ref | Measured | Pass/Fail)."""
    id_to_scan = {id(s): s for s in scans}

    agl_col: Optional[int]  = None
    meas_col: Optional[int] = None
    col_labels: list[str]   = []

    for i, bp in enumerate(beam_params):
        if bp.get("_is_agl") or (id_to_scan.get(bp.get("_scan_id")) is not None
                                  and bp.get("_scan_id") in {id(s) for s in scans
                                                              if id(s) in agl_scan_ids}):
            col_labels.append("AGL Reference")
            if agl_col is None:
                agl_col = i
        else:
            col_labels.append("Measured")
            if meas_col is None:
                meas_col = i

    can_judge = agl_col is not None and meas_col is not None
    header    = ["Parameter"] + col_labels + (["Pass/Fail"] if can_judge else [])

    rows        = [header]
    pf_row_data = []   # (agl_val, meas_val, key) for colouring later

    for key, name, unit, fmt in param_defs:
        label = f"{name}  ({unit})" if unit else name
        row   = [label]
        vals  = []
        for bp in beam_params:
            v = bp.get(key)
            vals.append(v)
            row.append(_fmtv(v, fmt))

        pf_cell = "—"
        av = vals[agl_col]  if agl_col  is not None else None
        mv = vals[meas_col] if meas_col is not None else None

        if can_judge and av is not None and mv is not None:
            pf_cell = _pass_fail(key, av, mv)

        if can_judge:
            row.append(pf_cell)

        pf_row_data.append(pf_cell)
        rows.append(row)

    n_data    = len(beam_params)
    pf_w      = 22 * mm if can_judge else 0
    param_w   = 40 * mm
    data_w    = (_W - param_w - pf_w) / max(n_data, 1)
    col_ws    = [param_w] + [data_w] * n_data + ([pf_w] if can_judge else [])

    tbl       = Table(rows, colWidths=col_ws)
    tbl_style = _base_table_style()
    tbl_style.add("ALIGN", (0, 0), (0, -1), "LEFT")

    if can_judge:
        pf_col = n_data + 1
        for row_idx, pf in enumerate(pf_row_data, start=1):
            if pf == "PASS":
                c = colors.HexColor("#d5f5e3")
                tbl_style.add("BACKGROUND", (pf_col, row_idx), (pf_col, row_idx), c)
                tbl_style.add("TEXTCOLOR",  (pf_col, row_idx), (pf_col, row_idx),
                              colors.HexColor("#1e8449"))
                tbl_style.add("FONTNAME",   (pf_col, row_idx), (pf_col, row_idx),
                              "Helvetica-Bold")
            elif pf == "FAIL":
                c = colors.HexColor("#fadbd8")
                tbl_style.add("BACKGROUND", (pf_col, row_idx), (pf_col, row_idx), c)
                tbl_style.add("TEXTCOLOR",  (pf_col, row_idx), (pf_col, row_idx),
                              colors.HexColor("#c0392b"))
                tbl_style.add("FONTNAME",   (pf_col, row_idx), (pf_col, row_idx),
                              "Helvetica-Bold")

    tbl.setStyle(tbl_style)
    story.append(tbl)

    # ── Mini gamma block ───────────────────────────────────────────────────
    if gamma_res is not None and "passing_rate" in gamma_res:
        _render_mini_gamma(story, gamma_res, gamma_criteria)


def _render_mini_gamma(
    story: list,
    gamma_res: dict,
    criteria: dict,
) -> None:
    """Compact gamma result row beneath a param table."""
    styles     = getSampleStyleSheet()
    rate       = gamma_res["passing_rate"]
    dose_crit  = criteria.get("dose_criterion",  gamma_res.get("dose_criterion",  1.0))
    dist_crit  = criteria.get("dist_criterion",  gamma_res.get("dist_criterion",  1.0))
    thr        = criteria.get("dose_threshold",  gamma_res.get("dose_threshold", 10.0))

    pass_color = (
        colors.HexColor("#27ae60") if rate >= 95
        else colors.HexColor("#f39c12") if rate >= 90
        else colors.HexColor("#e74c3c")
    )

    crit_str = (f"Gamma  {dose_crit:.1f}% / {dist_crit:.1f} mm  "
                f"(threshold {thr:.0f}%)")
    g_rows = [
        [crit_str, f"Points evaluated: {gamma_res['n_evaluated']}",
         f"Passing: {gamma_res['n_passing']}",
         f"{rate:.1f} %"],
    ]
    col_ws = [_W * 0.40, _W * 0.22, _W * 0.18, _W * 0.20]
    g_tbl  = Table(g_rows, colWidths=col_ws)
    g_style = TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), colors.HexColor("#eaf4fb")),
        ("BACKGROUND",    (-1, 0), (-1, -1), pass_color),
        ("TEXTCOLOR",     (-1, 0), (-1, -1), colors.white),
        ("FONTNAME",      (-1, 0), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 8),
        ("GRID",          (0, 0), (-1, -1), 0.4, colors.HexColor("#bdc3c7")),
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING",    (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ])
    g_tbl.setStyle(g_style)
    story.append(Spacer(1, 1 * mm))
    story.append(g_tbl)
    story.append(Spacer(1, 2 * mm))


def _append_summary(
    story: list,
    beam_params: list[dict],
    agl_scan_ids: set,
    profile_gamma_results: dict,
    scans: list[ScanData],
    machine_name: str,
    is_pdd: bool,
) -> None:
    """Append a fit-for-service summary block before the sign-off."""
    styles = getSampleStyleSheet()
    summary_heading = ParagraphStyle(
        "SumHead", parent=styles["Normal"],
        fontSize=9, fontName="Helvetica-Bold",
        textColor=colors.HexColor("#2c3e50"),
        spaceBefore=2 * mm, spaceAfter=1 * mm,
    )
    summary_body = ParagraphStyle(
        "SumBody", parent=styles["Normal"],
        fontSize=9, leading=12, spaceAfter=1 * mm,
    )

    first = scans[0] if scans else None
    energy_str  = f"{first.energy:.0f} {first.energy_unit}" if first else "?"
    is_electron = first.is_electron if first else False
    ct_str = {
        "PDD":              "PDD",
        "INPLANE_PROFILE":  "Inplane Profile",
        "CROSSPLANE_PROFILE": "Crossplane Profile",
    }.get(first.curve_type if first else "", "Profile")
    # Determine overall pass status ─────────────────────────────────────
    gamma_fails = [
        d for d, gr in profile_gamma_results.items()
        if gr.get("passing_rate", 0) < 95
    ]
    param_fails: list[str] = []
    if not is_pdd:
        depth_groups: dict = {}
        for bp in beam_params:
            depth_groups.setdefault(bp.get("scan_depth"), []).append(bp)
        for depth, group in depth_groups.items():
            agl_bp  = next((b for b in group if b.get("_is_agl")), None)
            meas_bp = next((b for b in group if not b.get("_is_agl")), None)
            if agl_bp and meas_bp:
                for key, name, _, _ in _PROFILE_PARAMS:
                    if _pass_fail(key, agl_bp.get(key), meas_bp.get(key)) == "FAIL":
                        param_fails.append(name)
    else:
        pdd_check = _ELECTRON_PDD_PARAMS if is_electron else _PDD_PARAMS
        agl_bp  = next((b for b in beam_params if b.get("_is_agl")), None)
        meas_bp = next((b for b in beam_params if not b.get("_is_agl")), None)
        if agl_bp and meas_bp:
            for key, name, _, _ in pdd_check:
                if _pass_fail(key, agl_bp.get(key), meas_bp.get(key)) == "FAIL":
                    param_fails.append(name)

    all_pass = (not gamma_fails) and (not param_fails)

    # Build summary text ────────────────────────────────────────────────
    story.append(_hline())
    story.append(Paragraph("Analysis Summary", summary_heading))

    if all_pass:
        body_text = (
            f"All measured {ct_str} scans for <b>{machine_name}</b> ({energy_str}) "
            f"have been analysed against the AGL commissioning "
            f"reference data. All beam parameters and gamma analysis results are within "
            f"AAPM TG-142 / Elekta annual QA tolerances.<br/><br/>"
            f"The <b>{energy_str}</b> beam energy is considered <b>fit for clinical service</b>."
        )
        box_color = colors.HexColor("#d5f5e3")
        txt_color = colors.HexColor("#1e8449")
    else:
        issues: list[str] = []
        if gamma_fails:
            issues.append(f"Gamma analysis below 95% at {len(gamma_fails)} depth(s)")
        if param_fails:
            unique_fails = list(dict.fromkeys(param_fails))
            issues.append(f"Parameters outside tolerance: {', '.join(unique_fails)}")
        body_text = (
            f"Analysis of {ct_str} scans for <b>{machine_name}</b> ({energy_str}) "
            f"identified the following issues:<br/>"
            + "".join(f"&nbsp;&nbsp;• {i}<br/>" for i in issues)
            + "<br/>Review the highlighted results above before clinical use. "
            f"The <b>{energy_str}</b> beam energy requires further assessment before "
            f"clinical service."
        )
        box_color = colors.HexColor("#fadbd8")
        txt_color = colors.HexColor("#c0392b")

    box_rows = [[Paragraph(body_text, summary_body)]]
    box_tbl  = Table(box_rows, colWidths=[_W])
    box_tbl.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), box_color),
        ("TOPPADDING",    (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING",   (0, 0), (-1, -1), 8),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
        ("BOX",           (0, 0), (-1, -1), 0.8, txt_color),
    ]))
    story.append(box_tbl)
    story.append(Spacer(1, 3 * mm))


def _gamma_plot_bytes(result: dict) -> Optional[bytes]:
    """Render a compact gamma index plot to PNG bytes (for embedding in PDF)."""
    try:
        import numpy as np
        from matplotlib.figure import Figure
        positions = result["positions"]
        gamma     = result["gamma"]
        fig = Figure(figsize=(7.0, 1.1), constrained_layout=True)
        ax  = fig.add_subplot(111)

        pass_mask = (gamma <= 1.0) & ~np.isnan(gamma)
        fail_mask = (gamma >  1.0) & ~np.isnan(gamma)
        if np.any(pass_mask):
            ax.plot(positions[pass_mask], gamma[pass_mask], ".",
                    color="#27ae60", markersize=1.5, label="Pass")
        if np.any(fail_mask):
            ax.plot(positions[fail_mask], gamma[fail_mask], ".",
                    color="#e74c3c", markersize=1.5, label="Fail")

        ax.axhline(1.0, color="#e74c3c", linestyle="--", linewidth=0.7, alpha=0.7)
        valid = gamma[~np.isnan(gamma)]
        ymax  = float(np.nanmax(gamma)) * 1.15 if len(valid) > 0 else 2.0
        ax.set_ylim(0, min(3.0, max(ymax, 1.2)))
        ax.set_xlabel("Position (mm)", fontsize=7)
        ax.set_ylabel("γ", fontsize=7)
        ax.tick_params(labelsize=6)
        ax.grid(True, alpha=0.3)

        rate = result["passing_rate"]
        crit = f"{result['dose_criterion']}%/{result['dist_criterion']}mm"
        ax.set_title(
            f"Gamma  ({crit}, threshold {result['dose_threshold']}%)  —  "
            f"Passing Rate: {rate:.1f}%",
            fontsize=7,
        )
        if np.any(pass_mask) or np.any(fail_mask):
            ax.legend(fontsize=6, loc="upper right", markerscale=3)

        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=150, bbox_inches="tight")
        buf.seek(0)
        return buf.read()
    except Exception:
        return None


def _pass_fail(key: str, ref_val, meas_val) -> str:
    """Return 'PASS', 'FAIL' or '—' for a parameter against AAPM/Elekta tolerances."""
    tol_info = _TOLERANCES.get(key)
    if tol_info is None:
        return "—"
    tol, mode = tol_info
    try:
        av = float(ref_val)
        mv = float(meas_val)
        if math.isnan(av) or math.isnan(mv):
            return "—"
        if mode == "abs_val":
            ok = abs(mv) <= tol
        elif mode == "abs_diff":
            ok = abs(mv - av) <= tol
        else:  # rel_diff
            ok = (abs(mv - av) / abs(av) * 100 <= tol) if av != 0 else False
    except (TypeError, ValueError):
        return "—"
    return "PASS" if ok else "FAIL"


def _fmtv(value, fmt: str) -> str:
    """Format a numeric value or return 'n/a'."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "n/a"
    try:
        return format(float(value), fmt)
    except (TypeError, ValueError):
        return "n/a"


def _hline() -> Table:
    t = Table([[""]], colWidths=[_W])
    t.setStyle(TableStyle([
        ("LINEABOVE",     (0, 0), (-1, 0), 1, colors.HexColor("#bdc3c7")),
        ("TOPPADDING",    (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return t


def _base_table_style() -> TableStyle:
    return TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0),  colors.HexColor("#2c3e50")),
        ("TEXTCOLOR",     (0, 0), (-1, 0),  colors.white),
        ("FONTNAME",      (0, 0), (-1, 0),  "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, -1), 8),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f7")]),
        ("GRID",          (0, 0), (-1, -1), 0.4, colors.HexColor("#bdc3c7")),
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING",    (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ])

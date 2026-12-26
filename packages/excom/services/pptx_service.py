"""
pptx_service — EXCOM Dashboard PowerPoint export (GAP-04 / ROAD-04, v0.22)

Generates a board-ready PPTX with 5 slides:
  1. Cover
  2. BT Alignment
  3. Roadmap Exposure
  4. Budget & Risk
  5. Signal Tensions

Requires: pip install python-pptx
"""
from core.timeutil import utcnow

import io
import logging

logger = logging.getLogger("strada.excom.pptx")


# ── Design tokens ─────────────────────────────────────────────────────────────
_NAVY   = "1E2D5A"
_ACCENT = "3B6FE8"
_GREEN  = "0F9B7E"
_AMBER  = "C47B0C"
_RED    = "C0392B"
_GRAY1  = "F4F6FB"
_GRAY3  = "9498AE"
_WHITE  = "FFFFFF"
_TEXT   = "1A1C2E"

# EXCOM score thresholds — green/amber/red colouring (mirrors pdf_service constants)
_SCORE_GREEN_THRESHOLD = 0.7   # global_score >= this → green


def _rgb(hex_str: str):
    from pptx.dml.color import RGBColor
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _add_slide(prs, layout_idx=6):
    """Add a blank slide."""
    layout = prs.slide_layouts[layout_idx]
    return prs.slides.add_slide(layout)


def _rect(slide, left, top, width, height, fill_hex=None, line_hex=None):
    shape = slide.shapes.add_shape(1, left, top, width, height)  # MSO_SHAPE_TYPE.RECTANGLE
    shape.line.fill.background()
    if fill_hex:
        shape.fill.solid()
        shape.fill.fore_color.rgb = _rgb(fill_hex)
    else:
        shape.fill.background()
    if line_hex:
        shape.line.color.rgb = _rgb(line_hex)
        shape.line.width = 12700  # 1pt
    else:
        shape.line.fill.background()
    return shape


def _text_box(slide, left, top, width, height, text, font_size=18,
              bold=False, color_hex=_TEXT, align="left", wrap=True):
    from pptx.util import Pt
    from pptx.enum.text import PP_ALIGN
    txBox = slide.shapes.add_textbox(left, top, width, height)
    tf = txBox.text_frame
    tf.word_wrap = wrap
    p = tf.paragraphs[0]
    p.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER,
                   "right": PP_ALIGN.RIGHT}.get(align, PP_ALIGN.LEFT)
    run = p.add_run()
    run.text = text
    run.font.size = Pt(font_size)
    run.font.bold = bold
    run.font.color.rgb = _rgb(color_hex)
    run.font.name = "Calibri"
    return txBox


def _table(slide, left, top, width, rows_data, col_widths, header_bg=_NAVY):
    """Add a styled table. rows_data[0] = header row."""
    from pptx.util import Emu, Pt
    from pptx.enum.text import PP_ALIGN

    n_rows = len(rows_data)
    n_cols = len(rows_data[0])
    row_height = Emu(381000)  # ~0.4 inch

    tbl = slide.shapes.add_table(
        n_rows, n_cols, left, top, width, row_height * n_rows
    ).table

    # Set column widths
    for ci, cw in enumerate(col_widths):
        tbl.columns[ci].width = cw

    for ri, row_vals in enumerate(rows_data):
        is_header = ri == 0
        bg = header_bg if is_header else (_GRAY1 if ri % 2 == 0 else _WHITE)
        for ci, val in enumerate(row_vals):
            cell = tbl.cell(ri, ci)
            # Background
            fill = cell.fill
            fill.solid()
            fill.fore_color.rgb = _rgb(bg)
            # Text
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if ci > 0 or is_header else PP_ALIGN.LEFT
            run = p.add_run()
            run.text = str(val) if val is not None else "—"
            run.font.name = "Calibri"
            run.font.size = Pt(9 if is_header else 8)
            run.font.bold = is_header
            run.font.color.rgb = _rgb(_WHITE if is_header else _TEXT)
    return tbl


# ── Slide builders ────────────────────────────────────────────────────────────

def _slide_cover(prs, payload):
    from pptx.util import Emu
    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)  # 0.5 inch margin

    # Navy background bar (left third)
    _rect(slide, 0, 0, W // 3, H, fill_hex=_NAVY)
    # Accent stripe
    _rect(slide, W // 3, 0, Emu(114300), H, fill_hex=_ACCENT)

    # STRADA label
    _text_box(slide, m, Emu(1200000), W // 3 - m * 2, Emu(400000),
              "STRADA", font_size=11, bold=True, color_hex=_GRAY3, align="left")
    # Title
    _text_box(slide, m, Emu(1600000), W // 3 - m * 2, Emu(900000),
              "EXCOM\nDashboard", font_size=36, bold=True, color_hex=_WHITE, align="left")
    # Project name
    _text_box(slide, m, Emu(2700000), W // 3 - m * 2, Emu(500000),
              payload.get("project_name", ""), font_size=14, color_hex="A0B4E8", align="left")
    # Date
    now = utcnow().strftime("%d %B %Y")
    _text_box(slide, m, Emu(3300000), W // 3 - m * 2, Emu(300000),
              f"Generated {now} — Confidential", font_size=9, color_hex=_GRAY3, align="left")

    # SDRI gauge (right area)
    x0 = W // 3 + Emu(228600)
    sdri = payload.get("sdri_current")
    delta = payload.get("sdri_delta")
    if sdri is not None:
        _text_box(slide, x0, Emu(1800000), W - x0 - m, Emu(300000),
                  "Current SDRI", font_size=11, color_hex=_GRAY3, align="center")
        score_color = _RED if sdri >= 60 else (_AMBER if sdri >= 35 else _GREEN)
        _text_box(slide, x0, Emu(2100000), W - x0 - m, Emu(700000),
                  f"{sdri:.0f}", font_size=72, bold=True, color_hex=score_color, align="center")
        if delta is not None:
            arrow = "▲" if delta > 0 else ("▼" if delta < 0 else "–")
            dcol = _RED if delta > 0 else (_GREEN if delta < 0 else _GRAY3)
            _text_box(slide, x0, Emu(2900000), W - x0 - m, Emu(300000),
                      f"{arrow} {abs(delta):.1f} vs previous", font_size=10,
                      color_hex=dcol, align="center")


def _slide_bt_alignment(prs, payload):
    from pptx.util import Emu
    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)

    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000),
              "1 — Business Target Alignment", font_size=20, bold=True,
              color_hex=_WHITE, align="left")

    bt_items = payload.get("bt_alignment", [])
    if not bt_items:
        _text_box(slide, m, Emu(700000), W - m * 2, Emu(400000),
                  "No Business Targets defined.", font_size=12, color_hex=_GRAY3)
        return

    headers = ["Business Target", "CCs", "BPs", "DCs", "Alignment"]
    total_w = W - m * 2
    col_widths = [int(total_w * 0.5), int(total_w * 0.1),
                  int(total_w * 0.1), int(total_w * 0.1), int(total_w * 0.2)]

    rows = [headers]
    for bt in bt_items[:12]:
        score = bt.get("alignment_score", 0)
        score_str = f"{score:.0f}%"
        rows.append([
            bt.get("bt_name", "")[:55] + (" ◐" if bt.get("coarse") else ""),
            str(bt.get("cc_count", 0)),
            str(bt.get("bp_count", 0)),
            str(bt.get("dc_count", 0)),
            score_str,
        ])

    _table(slide, m, Emu(650000), W - m * 2, rows, col_widths)
    if any(bt.get("coarse") for bt in bt_items[:12]):
        _text_box(slide, m, H - Emu(420000), W - m * 2, Emu(300000),
                  "◐ Coarse attachment: reached through a placeholder CC or BP; the chain below is provisional.",
                  font_size=9, color_hex=_GRAY3, align="left")


def _slide_readiness(prs, payload):
    """F-06: uncovered and accepted risks; a regulatory acceptance stays visible."""
    from pptx.util import Emu
    rd = payload.get("readiness") or {}
    if not rd or not (rd.get("accepted") or rd.get("uncovered")):
        return
    slide = _add_slide(prs)
    W = prs.slide_width
    m = Emu(457200)
    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000), "Readiness — uncovered and accepted risks",
              font_size=20, bold=True, color_hex=_WHITE, align="left")
    total_w = W - m * 2
    rows = [["Capability", "Status", "Detail", "Exposed targets"]]
    for u in (rd.get("uncovered") or [])[:6]:
        rows.append([u["label"][:40], "uncovered" + (" (inherited)" if u.get("inherited") else ""),
                     f"{u.get('attained') or '—'} / {u.get('required') or '—'}", ", ".join(u.get("bts", [])[:2]) or "—"])
    for a in (rd.get("accepted") or [])[:6]:
        rows.append([a["label"][:40], "ACCEPTED — REGULATORY" if a["nature"] == "regulatory" else f"accepted ({a['nature']})",
                     f"until {a['until']}", ", ".join(a.get("bts", [])[:2]) or "—"])
    _table(slide, m, Emu(650000), total_w, rows,
           [int(total_w * 0.32), int(total_w * 0.22), int(total_w * 0.18), int(total_w * 0.28)])


def _slide_roadmap(prs, payload):
    from pptx.util import Emu
    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)

    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000),
              "2 — Roadmap Exposure", font_size=20, bold=True,
              color_hex=_WHITE, align="left")

    exposures = payload.get("roadmap_exposure", [])
    if not exposures:
        _text_box(slide, m, Emu(700000), W - m * 2, Emu(400000),
                  "No in-progress roadmap items with DC exposure detected.",
                  font_size=12, color_hex=_GRAY3)
        return

    headers = ["Data Capability", "Exposed Nodes", "Tensions", "Degrad.", "Risk"]
    total_w = W - m * 2
    col_widths = [int(total_w * 0.30), int(total_w * 0.35),
                  int(total_w * 0.10), int(total_w * 0.10), int(total_w * 0.15)]

    rows = [headers]
    for e in exposures[:14]:
        nodes = ", ".join(n.get("node_name", "")[:20]
                          for n in e.get("exposed_nodes", [])[:2])
        rows.append([
            e.get("dc_name", "")[:35],
            nodes or "—",
            str(e.get("tension_count", 0)),
            str(e.get("degradation_signals", 0)),
            (e.get("risk_level") or "low").upper(),
        ])

    _table(slide, m, Emu(650000), W - m * 2, rows, col_widths)


def _slide_budget(prs, payload):
    from pptx.util import Emu
    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)

    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000),
              "3 — Budget & Risk Portfolio", font_size=20, bold=True,
              color_hex=_WHITE, align="left")

    br = payload.get("budget_risk", {})
    if not br:
        _text_box(slide, m, Emu(700000), W - m * 2, Emu(400000),
                  "No active Data Capabilities.", font_size=12, color_hex=_GRAY3)
        return

    # KPI tiles
    kpis = [
        ("Total DCs",  br.get("total_dcs", 0),      _TEXT),
        ("Funded",     br.get("funded_count", 0),    _GREEN),
        ("Partial",    br.get("partial_count", 0),   _AMBER),
        ("Unfunded",   br.get("unfunded_count", 0),  _RED),
        ("High Risk",  br.get("high_risk_count", 0), _RED),
    ]
    tile_w = (W - m * 2) // 5
    for i, (label, val, col) in enumerate(kpis):
        x = m + i * tile_w
        _rect(slide, x, Emu(650000), tile_w - Emu(60000), Emu(380000),
              fill_hex=_GRAY1, line_hex="D5D8E0")
        _text_box(slide, x, Emu(670000), tile_w - Emu(60000), Emu(220000),
                  str(val), font_size=24, bold=True, color_hex=col, align="center")
        _text_box(slide, x, Emu(890000), tile_w - Emu(60000), Emu(140000),
                  label, font_size=8, color_hex=_GRAY3, align="center")

    dcs = br.get("dcs", [])
    if dcs:
        headers = ["Data Capability", "Budget", "Commitments met", "Risk", "DO Cycle"]
        total_w = W - m * 2
        col_widths = [int(total_w * 0.35), int(total_w * 0.15),
                      int(total_w * 0.15), int(total_w * 0.15), int(total_w * 0.20)]
        rows = [headers]
        for dc in dcs[:12]:
            risk = dc.get("risk_score")
            rows.append([
                dc.get("dc_name", "")[:40],
                (dc.get("budget_status") or "unknown"),
                f"{dc.get('commitment_met_pct') or 0}%",
                "—" if risk is None else f"{risk:.0f}",
                (dc.get("do_cycle_state") or "—")[:22],
            ])
        _table(slide, m, Emu(1100000), W - m * 2, rows, col_widths)


def _slide_tensions(prs, payload):
    from pptx.util import Emu
    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)

    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000),
              "4 — Active Signal Tensions", font_size=20, bold=True,
              color_hex=_WHITE, align="left")

    tensions = payload.get("tensions_excom", [])
    if not tensions:
        _rect(slide, m, Emu(700000), W - m * 2, Emu(400000), fill_hex="D3F9D8")
        _text_box(slide, m + Emu(60000), Emu(760000), W - m * 2 - Emu(120000), Emu(280000),
                  "✓ No active signal tensions — evidence base is coherent.",
                  font_size=12, color_hex=_GREEN)
        return

    headers = ["DC Anchor", "Signal A", "Signal B", "Exposed BTs", "Business Impact"]
    total_w = W - m * 2
    col_widths = [int(total_w * 0.18), int(total_w * 0.10),
                  int(total_w * 0.10), int(total_w * 0.20), int(total_w * 0.42)]
    rows = [headers]
    for t in tensions[:12]:
        bts = ", ".join(b.get("bt_name", "")[:18]
                        for b in t.get("exposed_bts", [])[:2]) or "—"
        rows.append([
            t.get("dc_name", "")[:22],
            f"#{t.get('signal_a_id', '?')}",
            (f"RE #{t.get('re_node_id')}" if t.get("kind") == "expired_promise"
             else f"#{t.get('signal_b_id', '?')}"),
            bts,
            (t.get("business_impact") or "")[:80],
        ])
    _table(slide, m, Emu(650000), W - m * 2, rows, col_widths)


def _slide_ppsd_health(prs, payload):
    """Slide 3b — PPSD Health Scores per DC with weighted composite score."""
    from pptx.util import Emu
    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)

    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000),
              "3b — PPSD Health Scores", font_size=20, bold=True,
              color_hex=_WHITE, align="left")

    ppsd_data = payload.get("ppsd_health", [])
    weights   = payload.get("hs_weights", {"people": 0.25, "process": 0.25, "system": 0.25, "data": 0.25})

    _LVL = {"unknown": 0, "not_met": 0, "partially_met": 2, "met": 4}
    _LBL = {"unknown": "—", "not_met": "Not met", "partially_met": "Partly met", "met": "Met"}

    if not ppsd_data:
        _text_box(slide, m, Emu(700000), W - m * 2, Emu(400000),
                  "No PPSD data recorded yet — set commitment levels and statuses in the DC Dashboard.",
                  font_size=11, color_hex="888888")
        return

    headers = ["Data Capability", "People", "Process", "System", "Data", "HS Score"]
    total_w = W - m * 2
    col_widths = [
        int(total_w * 0.30),
        int(total_w * 0.13), int(total_w * 0.13),
        int(total_w * 0.13), int(total_w * 0.13),
        int(total_w * 0.18),
    ]
    rows = [headers]
    for dc in ppsd_data[:18]:
        ppsd = dc.get("ppsd", {})
        raw = sum(
            _LVL.get(ppsd.get(d, "unknown"), 0) * weights.get(d, 0.25)
            for d in ("people", "process", "system", "data")
        )
        hs_pct = round(raw / 4 * 100)
        rows.append([
            dc["dc_name"][:35],
            _LBL.get(ppsd.get("people", "unknown"), "—"),
            _LBL.get(ppsd.get("process", "unknown"), "—"),
            _LBL.get(ppsd.get("system", "unknown"), "—"),
            _LBL.get(ppsd.get("data", "unknown"), "—"),
            f"{hs_pct}%",
        ])

    _table(slide, m, Emu(640000), W - m * 2, rows, col_widths)

    # Weight legend at bottom
    w_txt = "  ·  ".join(
        f"{d.capitalize()} {int(weights.get(d, 0.25) * 100)}%"
        for d in ("people", "process", "system", "data")
    )
    _text_box(slide, m, H - Emu(450000), W - m * 2, Emu(350000),
              f"Weights — {w_txt}", font_size=8, color_hex="888888", align="left")


# ── Public entry point ────────────────────────────────────────────────────────

def _slide_realizations(prs, payload):
    """Slide 7 — Realization portfolio (plan, slippage, budget, verification)."""
    from pptx.util import Emu
    slide = _add_slide(prs)
    W = prs.slide_width
    m = Emu(457200)
    _rect(slide, 0, 0, W, Emu(600000), fill_hex=_NAVY)
    _text_box(slide, m, Emu(180000), W - m * 2, Emu(300000), "7 — Realizations",
              font_size=20, bold=True, color_hex=_WHITE, align="left")

    pf = payload.get("re_portfolio") or {}
    rows_in = pf.get("realizations") or []
    if not rows_in:
        _text_box(slide, m, Emu(760000), W - m * 2, Emu(300000),
                  "No realization plan has been entered yet.", font_size=12)
        return

    ind = pf.get("indicators") or {}
    kpi = (f"Declared effect on changed DCs: {ind.get('dcs_with_declared_effect', 0)}/{ind.get('dcs_changed', 0)}   |   "
           f"Forecasts updated this quarter: {ind.get('forecast_updated_last_quarter', 0)}/{ind.get('active_realizations', 0)}   |   "
           f"Delivered with effects verified: {ind.get('effect_verified', 0)}/{ind.get('delivered_realizations', 0)}")
    _text_box(slide, m, Emu(650000), W - m * 2, Emu(260000), kpi, font_size=10, bold=True)
    top = Emu(950000)
    alerts = []
    if pf.get("at_risk"):
        alerts.append("At risk by dependency: " + ", ".join(str(r.get("re_name") or "?")[:24] for r in pf["at_risk"][:5]))
    if pf.get("running_cost_alerts"):
        alerts.append("Running cost above estimate: " + ", ".join(str(a.get("re_name") or "?")[:24]
                                                                  for a in pf["running_cost_alerts"][:5]))
    if alerts:
        _text_box(slide, m, top, W - m * 2, Emu(260000), "  ·  ".join(alerts), font_size=9, color_hex=_RED)
        top = Emu(1230000)

    headers = ["Realization", "Status", "Forecast window", "Slippage", "Build budget", "Running / yr", "Verified"]
    total_w = W - m * 2
    col_widths = [int(total_w * f) for f in (0.24, 0.12, 0.18, 0.13, 0.12, 0.12, 0.09)]
    rows = [headers]
    for r in rows_in[:9]:
        win = r.get("window") or {}
        sl = r.get("slippage") or {}
        slip = "–" if sl.get("days") is None else ("on track" if sl["days"] <= 0 else f"{sl['days']} d")
        cur = r.get("currency") or ""
        eff = r.get("effects") or {}
        rows.append([
            (str(r.get("re_name") or "?")[:28]) + (" ⛓" if r.get("at_risk_by_dependency") else ""),
            str(r.get("lifecycle", "")).replace("_", " "),
            f"{win['start']} → {win['end']}" if win.get("start") else "–",
            slip,
            f"{r['build_budget']:,.0f} {cur}".strip() if r.get("build_budget") is not None else "–",
            f"{r['running_cost_per_year']:,.0f} {cur}".strip() if r.get("running_cost_per_year") is not None else "–",
            f"{eff.get('verified', 0)}/{eff.get('declared', 0)}",
        ])
    _table(slide, m, top, W - m * 2, rows, col_widths)
    if len(rows_in) > 9:
        _text_box(slide, m, Emu(4800000), W - m * 2, Emu(250000),
                  f"+ {len(rows_in) - 9} more realizations — see the dashboard.", font_size=9, color_hex=_GRAY3)


def generate_excom_pptx(payload: dict) -> bytes:
    """
    Generate EXCOM PPTX from excom_service payload.
    Returns bytes of the .pptx file.
    """
    from pptx import Presentation
    from pptx.util import Emu

    prs = Presentation()
    # 16:9 widescreen
    prs.slide_width  = Emu(9144000)
    prs.slide_height = Emu(5143500)

    _slide_cover(prs, payload)
    _slide_bt_alignment(prs, payload)
    _slide_roadmap(prs, payload)
    _slide_budget(prs, payload)
    _slide_ppsd_health(prs, payload)
    _slide_readiness(prs, payload)
    _slide_tensions(prs, payload)
    _slide_evolution(prs, payload)
    _slide_realizations(prs, payload)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _slide_evolution(prs, payload):
    """Slide 6 — DOM Evolution (P4 temporal enrichment)."""
    from pptx.util import Emu
    t = payload.get("temporal", {})
    if not t:
        return

    slide = _add_slide(prs)
    W, H = prs.slide_width, prs.slide_height
    m = Emu(457200)

    # Section header bar
    _rect(slide, 0, 0, W, Emu(685800), fill_hex=_NAVY)
    _text_box(slide, m, Emu(152400), W - m*2, Emu(380000),
              "5. DOM Evolution", font_size=18, bold=True, color_hex=_WHITE, align="left")

    # Period labels
    baseline = t.get("baseline_run") or {}
    active   = t.get("active_run") or {}
    period_text = ""
    if baseline and active:
        period_text = f"Baseline: {baseline.get('period_label','')}  →  Active period: {active.get('period_label','')}"
    elif baseline:
        period_text = f"Baseline : {baseline.get('period_label','')}"
    if period_text:
        _text_box(slide, m, Emu(800000), W - m*2, Emu(300000),
                  period_text, font_size=10, color_hex=_GRAY3, align="left")

    # KPI boxes row
    ne = t.get("node_evolution", {})
    sd = t.get("score_delta_summary", {})
    sp = t.get("signal_persistence", [])
    op = t.get("open_projections", [])
    dm = t.get("dm_profile", {})

    kpis = [
        (f"+{ne.get('new',0)}", "New objects", _GREEN),
        (f"{sd.get('changed',0)+sd.get('new',0)}", "Modified scores", _AMBER),
        (str(len(sp)), "DCs, persistent signals", _RED if len(sp) > 3 else _GRAY3),
        (str(len(op)), "Projections TIF", _ACCENT),
    ]
    if dm.get("computed") and dm.get("global_score") is not None:
        kpis.append((f"{round(dm['global_score']*100)}%", "DM Performance", _GREEN if dm['global_score'] >= _SCORE_GREEN_THRESHOLD else _AMBER))

    box_w = Emu(int((W - m*2) / len(kpis)))
    for idx, (val, lbl, col) in enumerate(kpis):
        x = m + box_w * idx
        _rect(slide, x + Emu(57150), Emu(1200000), box_w - Emu(114300), Emu(600000),
              fill_hex="1A2240", line_hex=col)
        _text_box(slide, x + Emu(57150), Emu(1280000), box_w - Emu(114300), Emu(300000),
                  val, font_size=24, bold=True, color_hex=col, align="center")
        _text_box(slide, x + Emu(57150), Emu(1600000), box_w - Emu(114300), Emu(200000),
                  lbl, font_size=8, color_hex=_GRAY3, align="center")

    # Persistent signals table
    y_start = Emu(1900000)
    if sp:
        _text_box(slide, m, y_start, W - m*2, Emu(280000),
                  "Persistent signals — Unresolved Data Capabilities",
                  font_size=11, bold=True, color_hex=_NAVY, align="left")
        rows = [["Data Capability", "Signals", "Since (days)", "Direction"]]
        for s in sp[:6]:
            rows.append([
                s.get("dc_label", s.get("dc_anchor_id", ""))[:35],
                str(s.get("signal_count", 0)),
                str(s.get("oldest_days", 0)),
                s.get("direction", "—"),
            ])
        _table(slide, m, y_start + Emu(320000), W - m*2, rows,
               col_widths=[Emu(3200000), Emu(800000), Emu(900000), Emu(1200000)])

    # Forward projections
    if op:
        y2 = y_start + Emu(320000) + Emu(len(sp[:6]+[0]) * 340000)
        if y2 < H - Emu(1000000):
            _text_box(slide, m, y2, W - m*2, Emu(280000),
                      "Forward Outlook — open TIF projections",
                      font_size=11, bold=True, color_hex=_NAVY, align="left")
            rows2 = [["Data Capability", "Horizon", "Target date", "Projected state"]]
            for p in op[:4]:
                state_str = " · ".join(f"{k}:{v}" for k,v in (p.get("projected_state") or {}).items())
                rows2.append([
                    p.get("dc_label", "")[:30],
                    f"H+{p.get('horizon_periods','')}",
                    p.get("horizon_date", "—")[:10],
                    state_str[:40],
                ])
            _table(slide, m, y2 + Emu(320000), W - m*2, rows2,
                   col_widths=[Emu(2800000), Emu(700000), Emu(1000000), Emu(1600000)])

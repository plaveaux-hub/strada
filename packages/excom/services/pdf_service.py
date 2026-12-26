"""
pdf_service — EXCOM Dashboard PDF export (GAP-04, v0.21)

Uses reportlab (confirmed available). Produces a professional A4 PDF
with 4 sections matching the 4 EXCOM views.
"""
from core.timeutil import utcnow

import io
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("strada.excom.pdf")

# STRADA design tokens
C_NAVY   = (0.118, 0.176, 0.353)   # #1E2D5A
C_ACCENT = (0.231, 0.435, 0.910)   # #3B6FE8
C_GREEN  = (0.059, 0.608, 0.494)   # #0F9B7E
C_AMBER  = (0.769, 0.482, 0.047)   # #C47B0C
C_RED    = (0.910, 0.333, 0.259)   # #E85542
C_GRAY1  = (0.957, 0.965, 0.984)   # #F4F6FB
C_GRAY3  = (0.580, 0.596, 0.682)   # #9498AE
C_WHITE  = (1, 1, 1)
C_TEXT   = (0.102, 0.110, 0.180)   # #1A1C2E

# EXCOM score thresholds — used for green/amber/red colouring throughout the PDF
SCORE_GREEN_THRESHOLD = 0.7   # score >= this → green
SCORE_AMBER_THRESHOLD = 0.4   # score >= this → amber (else red)


# ── PDF rendering context ─────────────────────────────────────────────────────

@dataclass
class _PdfCtx:
    """
    Immutable bundle of reportlab styles and helpers shared across all section builders.
    Avoids threading these as individual parameters through every call.
    """
    # Helpers
    rl_color: Any
    rule: Any
    header_table: Any
    risk_color: Any
    # Styles
    s_title: Any
    s_sub: Any
    s_h1: Any
    s_h2: Any
    s_body: Any
    s_small: Any
    s_center: Any
    # Units
    mm: float
    W: float        # usable page width in points


def _make_ctx(mm_unit: float) -> "_PdfCtx":
    """Build the rendering context after reportlab is imported."""
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_CENTER
    from reportlab.platypus import HRFlowable, Table, TableStyle

    def rl_color(rgb):
        return colors.Color(*rgb)

    def rule():
        return HRFlowable(width="100%", thickness=0.5,
                          color=rl_color(C_ACCENT), spaceAfter=8)

    def header_table(cols, data, col_widths=None):
        """Styled table with navy header row."""
        rows = [cols] + data
        t = Table(rows, colWidths=col_widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0,0), (-1,0), rl_color(C_NAVY)),
            ("TEXTCOLOR",  (0,0), (-1,0), rl_color(C_WHITE)),
            ("FONTNAME",   (0,0), (-1,0), "Helvetica-Bold"),
            ("FONTSIZE",   (0,0), (-1,0), 8),
            ("ALIGN",      (0,0), (-1,0), "CENTER"),
            ("FONTNAME",   (0,1), (-1,-1), "Helvetica"),
            ("FONTSIZE",   (0,1), (-1,-1), 8),
            ("ROWBACKGROUNDS", (0,1), (-1,-1), [rl_color(C_GRAY1), rl_color(C_WHITE)]),
            ("GRID",       (0,0), (-1,-1), 0.25, rl_color(C_GRAY3)),
            ("VALIGN",     (0,0), (-1,-1), "MIDDLE"),
            ("TOPPADDING", (0,0), (-1,-1), 3),
            ("BOTTOMPADDING", (0,0), (-1,-1), 3),
            ("LEFTPADDING",   (0,0), (-1,-1), 4),
            ("RIGHTPADDING",  (0,0), (-1,-1), 4),
        ]))
        return t

    def risk_color(level_or_score):
        if isinstance(level_or_score, str):
            return {"high": rl_color(C_RED), "medium": rl_color(C_AMBER),
                    "low": rl_color(C_GREEN)}.get(level_or_score, rl_color(C_GRAY3))
        if level_or_score >= 60: return rl_color(C_RED)
        if level_or_score >= 35: return rl_color(C_AMBER)
        return rl_color(C_GREEN)

    return _PdfCtx(
        rl_color=rl_color, rule=rule, header_table=header_table, risk_color=risk_color,
        s_title=ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=22,
                                textColor=rl_color(C_NAVY), spaceAfter=4),
        s_sub  =ParagraphStyle("sub",   fontName="Helvetica",      fontSize=11,
                                textColor=rl_color(C_GRAY3), spaceAfter=12),
        s_h1   =ParagraphStyle("h1",    fontName="Helvetica-Bold", fontSize=14,
                                textColor=rl_color(C_NAVY), spaceBefore=12, spaceAfter=6),
        s_h2   =ParagraphStyle("h2",    fontName="Helvetica-Bold", fontSize=11,
                                textColor=rl_color(C_ACCENT), spaceBefore=8, spaceAfter=4),
        s_body =ParagraphStyle("body",  fontName="Helvetica",      fontSize=9,
                                textColor=rl_color(C_TEXT), spaceAfter=3),
        s_small=ParagraphStyle("small", fontName="Helvetica",      fontSize=8,
                                textColor=rl_color(C_GRAY3), spaceAfter=2),
        s_center=ParagraphStyle("center", fontName="Helvetica",    fontSize=9,
                                 textColor=rl_color(C_TEXT), alignment=TA_CENTER),
        mm=mm_unit,
        W=170 * mm_unit,
    )


# ── Section builders ──────────────────────────────────────────────────────────

def _build_cover(story: list, payload: dict, ctx: _PdfCtx,
                 now_str: str, project_name: str) -> None:
    """Append the cover block to the story."""
    from reportlab.platypus import Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle

    story += [
        Paragraph("STRADA", ParagraphStyle(
            "brand_label", fontName="Helvetica", fontSize=9,
            textColor=ctx.rl_color(C_GRAY3), spaceAfter=4)),
        Paragraph("EXCOM Dashboard", ctx.s_title),
        Spacer(1, 3 * ctx.mm),
        Paragraph(project_name, ctx.s_h1),
        Paragraph(f"Generated {now_str} — Confidential", ctx.s_small),
        Spacer(1, 4 * ctx.mm),
        ctx.rule(),
        Spacer(1, 6 * ctx.mm),
    ]

    # WP-D-02: inject annotation governance context on cover if available
    ann_ctx = payload.get("annotation_context", {})
    excom_ann = ann_ctx.get("excom") or ann_ctx.get("node")
    if excom_ann and excom_ann.get("section"):
        story += [
            Paragraph("Analyst Governance Notes", ParagraphStyle(
                "ann_head", fontName="Helvetica-Bold", fontSize=9,
                textColor=ctx.rl_color(C_NAVY), spaceBefore=4, spaceAfter=3)),
            Paragraph(excom_ann["section"][:600],  # cap at 600 chars for cover
                      ctx.s_small),
            Spacer(1, 4 * ctx.mm),
        ]


def _build_section1_bt_alignment(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 1: Business Target Alignment table."""
    from reportlab.platypus import Paragraph, Spacer, PageBreak
    from reportlab.lib.styles import ParagraphStyle

    story += [Paragraph("1 — Business Target Alignment", ctx.s_h1), ctx.rule()]

    bt_items = payload.get("bt_alignment", [])
    if not bt_items:
        story.append(Paragraph("No Business Targets defined.", ctx.s_body))
    else:
        cols = ["Business Target", "CCs", "BPs", "DCs", "Alignment", "Critical DCs"]
        cw   = [70*ctx.mm, 12*ctx.mm, 12*ctx.mm, 12*ctx.mm, 20*ctx.mm, 44*ctx.mm]
        data = []
        for bt in bt_items:
            score = bt.get("alignment_score", 0)
            crit  = ", ".join(d["dc_name"][:20] for d in bt.get("critical_dcs", [])[:3])
            name = _esc(bt["bt_name"][:60]) + (" ◐" if bt.get("coarse") else "")
            data.append([
                Paragraph(name, ctx.s_body),
                str(bt["cc_count"]),
                str(bt["bp_count"]),
                str(bt["dc_count"]),
                Paragraph(f"{score:.0f}%", ParagraphStyle(
                    "score", fontName="Helvetica-Bold", fontSize=9,
                    textColor=ctx.risk_color(100 - score),
                    alignment=__import__("reportlab.lib.enums", fromlist=["TA_CENTER"]).TA_CENTER)),
                Paragraph(crit or "—", ctx.s_small),
            ])
        story.append(ctx.header_table(cols, data, cw))
        if any(bt.get("coarse") for bt in bt_items):
            story.append(Paragraph("◐ Coarse attachment: reached through a placeholder CC or BP; the chain "
                                   "below that target is provisional.", ctx.s_small))

    story += [Spacer(1, 6*ctx.mm), PageBreak()]


def _build_section3c_readiness(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """F-06: capabilities used under uncovered risk and accepted risks (regulatory ones flagged, never scored)."""
    from reportlab.platypus import Paragraph, Spacer
    rd = payload.get("readiness") or {}
    if not rd or not (rd.get("accepted") or rd.get("uncovered")):
        return
    story += [Paragraph("Readiness — uncovered and accepted risks", ctx.s_h1), ctx.rule()]
    if rd.get("uncovered"):
        rows = [[Paragraph(_esc(u["label"][:50]), ctx.s_body), u.get("attained") or "—", u.get("required") or "—",
                 "inherited" if u.get("inherited") else "own",
                 Paragraph(_esc(", ".join(u.get("bts", [])[:3]) or "—"), ctx.s_small)] for u in rd["uncovered"][:15]]
        story.append(Paragraph("Used below the required readiness, with no valid acceptance", ctx.s_body))
        story.append(ctx.header_table(["Capability", "Attained", "Required", "Risk", "Exposed targets"], rows,
                                      [55*ctx.mm, 20*ctx.mm, 20*ctx.mm, 18*ctx.mm, 57*ctx.mm]))
        story.append(Spacer(1, 4*ctx.mm))
    if rd.get("accepted"):
        rows = [[Paragraph(_esc(a["label"][:45]), ctx.s_body),
                 Paragraph(("<b>REGULATORY</b>" if a["nature"] == "regulatory" else _esc(a["nature"])), ctx.s_small),
                 a["until"], Paragraph(_esc(a.get("by") or "—"), ctx.s_small),
                 Paragraph(_esc(a["statement"][:90]), ctx.s_small)] for a in rd["accepted"][:15]]
        story.append(Paragraph("Accepted risks (valid acceptances; a regulatory acceptance stays visible)", ctx.s_body))
        story.append(ctx.header_table(["Capability", "Nature", "Valid until", "Accepted by", "Risk"], rows,
                                      [45*ctx.mm, 22*ctx.mm, 22*ctx.mm, 28*ctx.mm, 53*ctx.mm]))
    story.append(Spacer(1, 6*ctx.mm))


def _build_section2_roadmap_exposure(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 2: Roadmap Exposure table."""
    from reportlab.platypus import Paragraph, Spacer, PageBreak
    from reportlab.lib.styles import ParagraphStyle

    story += [
        Paragraph("2 — Roadmap Exposure", ctx.s_h1),
        Paragraph("Data Capabilities anchored to in-progress nodes with tensions or degradation signals.", ctx.s_small),
        ctx.rule(),
    ]

    exposures = payload.get("roadmap_exposure", [])
    if not exposures:
        story.append(Paragraph("No in-progress roadmap items with DC exposure detected.", ctx.s_body))
    else:
        cols = ["Data Capability", "Exposed Nodes", "Tensions", "Degradation", "Risk"]
        cw   = [55*ctx.mm, 55*ctx.mm, 18*ctx.mm, 22*ctx.mm, 20*ctx.mm]
        data = []
        for e in exposures:
            nodes = ", ".join(n["node_name"][:20] for n in e.get("exposed_nodes", [])[:3])
            rl = e.get("risk_level", "low")
            data.append([
                Paragraph(e["dc_name"][:40], ctx.s_body),
                Paragraph(nodes or "—", ctx.s_small),
                str(e.get("tension_count", 0)),
                str(e.get("degradation_signals", 0)),
                Paragraph(rl.upper(), ParagraphStyle(
                    "rl", fontName="Helvetica-Bold", fontSize=8,
                    textColor=ctx.risk_color(rl),
                    alignment=__import__("reportlab.lib.enums", fromlist=["TA_CENTER"]).TA_CENTER)),
            ])
        story.append(ctx.header_table(cols, data, cw))

    story += [Spacer(1, 6*ctx.mm), PageBreak()]


def _build_section3_budget_risk(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 3: Budget & Risk Portfolio — KPI summary + DC table."""
    from reportlab.platypus import Paragraph, Spacer, Table, PageBreak
    from reportlab.platypus import TableStyle
    from reportlab.lib.styles import ParagraphStyle

    story += [Paragraph("3 — Budget & Risk Portfolio", ctx.s_h1), ctx.rule()]

    br = payload.get("budget_risk", {})
    W  = ctx.W

    # KPI row
    kpi_data = [[
        Paragraph(f"{br.get('total_dcs', 0)}\nTotal DCs", ctx.s_center),
        Paragraph(f"{br.get('funded_count', 0)}\nFunded", ParagraphStyle(
            "kpi_g", fontName="Helvetica-Bold", fontSize=9,
            textColor=ctx.rl_color(C_GREEN), alignment=ctx.s_center.alignment)),
        Paragraph(f"{br.get('partial_count', 0)}\nPartial", ParagraphStyle(
            "kpi_a", fontName="Helvetica-Bold", fontSize=9,
            textColor=ctx.rl_color(C_AMBER), alignment=ctx.s_center.alignment)),
        Paragraph(f"{br.get('unfunded_count', 0)}\nUnfunded", ParagraphStyle(
            "kpi_r", fontName="Helvetica-Bold", fontSize=9,
            textColor=ctx.rl_color(C_RED), alignment=ctx.s_center.alignment)),
        Paragraph(f"{br.get('high_risk_count', 0)}\nHigh Risk", ParagraphStyle(
            "kpi_hr", fontName="Helvetica-Bold", fontSize=9,
            textColor=ctx.rl_color(C_RED), alignment=ctx.s_center.alignment)),
    ]]
    kpi_t = Table(kpi_data, colWidths=[W/5]*5)
    kpi_t.setStyle(TableStyle([
        ("BOX",          (0,0), (-1,-1), 0.5, ctx.rl_color(C_ACCENT)),
        ("INNERGRID",    (0,0), (-1,-1), 0.25, ctx.rl_color(C_GRAY3)),
        ("BACKGROUND",   (0,0), (-1,-1), ctx.rl_color(C_GRAY1)),
        ("TOPPADDING",   (0,0), (-1,-1), 8),
        ("BOTTOMPADDING",(0,0), (-1,-1), 8),
    ]))
    story += [kpi_t, Spacer(1, 4*ctx.mm)]

    dcs = br.get("dcs", [])
    if dcs:
        cols = ["Data Capability", "Budget", "Allocated (k€)", "Commitments met", "Risk Score", "DO Cycle"]
        cw   = [55*ctx.mm, 18*ctx.mm, 22*ctx.mm, 18*ctx.mm, 22*ctx.mm, 35*ctx.mm]
        data = []
        for dc in dcs:
            budget = dc.get("budget_status") or "unknown"      # the key may be present with no value
            alloc  = dc.get("budget_allocated")
            risk   = dc.get("risk_score") or 0
            data.append([
                Paragraph(dc["dc_name"][:40], ctx.s_body),
                Paragraph(budget, ParagraphStyle(
                    "bs", fontName="Helvetica", fontSize=8,
                    textColor={"funded": ctx.rl_color(C_GREEN),
                               "partial": ctx.rl_color(C_AMBER),
                               "unfunded": ctx.rl_color(C_RED)}.get(budget, ctx.rl_color(C_GRAY3)))),
                str(alloc) if alloc else "—",
                f"{dc.get('commitment_met_pct') or 0}%",
                Paragraph(f"{risk:.0f}", ParagraphStyle(
                    "rs", fontName="Helvetica-Bold", fontSize=9,
                    textColor=ctx.risk_color(risk),
                    alignment=ctx.s_center.alignment)),
                Paragraph((dc.get("do_cycle_state") or "—")[:25], ctx.s_small),
            ])
        story.append(ctx.header_table(cols, data, cw))

    story += [Spacer(1, 6*ctx.mm), PageBreak()]


def _build_section3b_ppsd_health(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 3b: PPSD Health Scores — per DC, per dimension."""
    from reportlab.platypus import Paragraph, Spacer, PageBreak
    from reportlab.lib.styles import ParagraphStyle

    ppsd_data = payload.get("ppsd_health", [])
    if not ppsd_data:
        return  # skip silently if not computed

    story += [
        Paragraph("3b — PPSD Health Scores", ctx.s_h1),
        Paragraph(
            "Whether the commitment wanted by management is met on People · Process · System · Data, weighted into a composite health score.",
            ctx.s_small,
        ),
        ctx.rule(),
    ]

    # Commitment status → score and colour
    _LVL = {"unknown": 0, "not_met": 0, "partially_met": 2, "met": 4}
    _LBL = {"unknown": "—", "not_met": "Not met", "partially_met": "Partly met", "met": "Met"}
    _C_LVL = {
        "unknown":       C_GRAY3,
        "not_met":       C_RED,
        "partially_met": C_AMBER,
        "met":           C_GREEN,
    }

    def _ppsd_cell(level: str) -> "Paragraph":
        label = _LBL.get(level, level)
        color = _C_LVL.get(level, C_GRAY3)
        return Paragraph(label, ParagraphStyle(
            "ppsd_lv", fontName="Helvetica-Bold", fontSize=7,
            textColor=ctx.rl_color(color),
            alignment=__import__(
                "reportlab.lib.enums", fromlist=["TA_CENTER"]
            ).TA_CENTER,
        ))

    weights = payload.get("hs_weights", {"people": 0.25, "process": 0.25, "system": 0.25, "data": 0.25})
    dims = ("people", "process", "system", "data")

    cols = ["Data Capability", "People", "Process", "System", "Data", "HS Score"]
    cw   = [55*ctx.mm, 20*ctx.mm, 20*ctx.mm, 20*ctx.mm, 20*ctx.mm, 20*ctx.mm + ctx.W - 155*ctx.mm]
    # Clamp last column
    cw[-1] = max(10*ctx.mm, ctx.W - sum(cw[:-1]))

    rows = []
    for dc in ppsd_data:
        ppsd = dc.get("ppsd", {})
        # Weighted composite health score (0–100)
        raw_score = sum(
            _LVL.get(ppsd.get(d, "unknown"), 0) * weights.get(d, 0.25)
            for d in dims
        )
        hs_pct = round(raw_score / 4 * 100)  # 4 = max level
        hs_color = C_GREEN if hs_pct >= 70 else (C_AMBER if hs_pct >= 40 else C_RED)
        rows.append([
            Paragraph(dc["dc_name"][:38], ctx.s_body),
            _ppsd_cell(ppsd.get("people", "unknown")),
            _ppsd_cell(ppsd.get("process", "unknown")),
            _ppsd_cell(ppsd.get("system", "unknown")),
            _ppsd_cell(ppsd.get("data", "unknown")),
            Paragraph(f"{hs_pct}%", ParagraphStyle(
                "hs_pct", fontName="Helvetica-Bold", fontSize=9,
                textColor=ctx.rl_color(hs_color),
                alignment=__import__(
                    "reportlab.lib.enums", fromlist=["TA_CENTER"]
                ).TA_CENTER,
            )),
        ])

    if rows:
        story.append(ctx.header_table(cols, rows, cw))

    # Weight legend
    w_txt = "  ·  ".join(f"{d.capitalize()} {int(weights.get(d,0.25)*100)}%" for d in dims)
    story += [
        Spacer(1, 2*ctx.mm),
        Paragraph(f"Weights — {w_txt}", ctx.s_small),
        Spacer(1, 6*ctx.mm),
        PageBreak(),
    ]


def _build_section4_tensions(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 4: Active Signal Tensions table."""
    from reportlab.platypus import Paragraph

    story += [
        Paragraph("4 — Active Signal Tensions", ctx.s_h1),
        Paragraph("Contradictory signals requiring analyst resolution before roadmap decisions.", ctx.s_small),
        ctx.rule(),
    ]

    tensions = payload.get("tensions_excom", [])
    if not tensions:
        story.append(Paragraph("No active signal tensions detected.", ctx.s_body))
        return

    cols = ["Data Capability", "Signals", "Exposed BTs", "Business Impact"]
    cw   = [40*ctx.mm, 22*ctx.mm, 35*ctx.mm, 73*ctx.mm]
    data = []
    for t in tensions:
        sigs = (f"#{t['signal_a_id']} ⌛ RE #{t.get('re_node_id')}" if t.get("kind") == "expired_promise"
                else f"#{t['signal_a_id']} ↔ #{t['signal_b_id']}")
        bts  = ", ".join(b["bt_name"][:18] for b in t.get("exposed_bts", [])[:2]) or "—"
        data.append([
            Paragraph(t["dc_name"][:35], ctx.s_body),
            Paragraph(sigs, ctx.s_small),
            Paragraph(bts, ctx.s_small),
            Paragraph(t.get("business_impact", "")[:200], ctx.s_small),
        ])
    story.append(ctx.header_table(cols, data, cw))


def _build_section5_evolution(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 5 (optional): DOM Evolution — temporal KPIs, persistent signals, TIF projections, DM profile."""
    from reportlab.platypus import Paragraph, Spacer, Table, PageBreak
    from reportlab.platypus import TableStyle
    from reportlab.lib.styles import ParagraphStyle

    temporal = payload.get("temporal", {})
    if not temporal:
        return

    story += [PageBreak(), Paragraph("5. DOM Evolution", ctx.s_h1), ctx.rule()]

    # Period header
    baseline = temporal.get("baseline_run") or {}
    active   = temporal.get("active_run") or {}
    if baseline or active:
        if baseline and active:
            period_line = (f"Baseline: {baseline.get('period_label','')}  →  "
                           f"Active period: {active.get('period_label','')}")
        elif baseline:
            period_line = f"Baseline : {baseline.get('period_label','')}"
        else:
            period_line = ""
        if period_line:
            story += [Paragraph(period_line, ctx.s_small), Spacer(1, 4*ctx.mm)]

    # KPI tiles
    ne = temporal.get("node_evolution", {})
    sd = temporal.get("score_delta_summary", {})
    sp = temporal.get("signal_persistence", [])
    op = temporal.get("open_projections", [])

    kpi_data = [
        [
            Paragraph(f"+{ne.get('new',0)}", ParagraphStyle(
                "kv", fontName="Helvetica-Bold", fontSize=16,
                textColor=ctx.rl_color(C_GREEN), alignment=ctx.s_center.alignment)),
            Paragraph(f"{sd.get('changed',0)+sd.get('new',0)}", ParagraphStyle(
                "kv2", fontName="Helvetica-Bold", fontSize=16,
                textColor=ctx.rl_color(C_AMBER), alignment=ctx.s_center.alignment)),
            Paragraph(str(len(sp)), ParagraphStyle(
                "kv3", fontName="Helvetica-Bold", fontSize=16,
                textColor=ctx.rl_color(C_RED if len(sp) > 3 else C_GRAY3),
                alignment=ctx.s_center.alignment)),
            Paragraph(str(len(op)), ParagraphStyle(
                "kv4", fontName="Helvetica-Bold", fontSize=16,
                textColor=ctx.rl_color(C_ACCENT), alignment=ctx.s_center.alignment)),
        ],
        [
            Paragraph("New objects",      ctx.s_center),
            Paragraph("Modified scores",      ctx.s_center),
            Paragraph("DCs, persistent signals", ctx.s_center),
            Paragraph("Projections TIF",      ctx.s_center),
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[42*ctx.mm]*4)
    kpi_table.setStyle(TableStyle([
        ("BOX",          (0,0), (-1,-1), 0.5, ctx.rl_color(C_ACCENT)),
        ("INNERGRID",    (0,0), (-1,-1), 0.3, ctx.rl_color(C_GRAY3)),
        ("TOPPADDING",   (0,0), (-1,-1), 4),
        ("BOTTOMPADDING",(0,0), (-1,-1), 4),
    ]))
    story += [kpi_table, Spacer(1, 6*ctx.mm)]

    # Persistent signals
    if sp:
        story += [Paragraph("Persistent signals — Unresolved Data Capabilities", ctx.s_h2),
                  Spacer(1, 2*ctx.mm)]
        cols_sp = ["Data Capability", "Signals", "Since (days)", "Direction", "Description"]
        cw_sp   = [42*ctx.mm, 18*ctx.mm, 18*ctx.mm, 22*ctx.mm, 60*ctx.mm]
        data_sp = []
        for sig in sp[:8]:
            data_sp.append([
                Paragraph(sig.get("dc_label", "")[:35], ctx.s_body),
                Paragraph(str(sig.get("signal_count", 0)), ctx.s_center),
                Paragraph(str(sig.get("oldest_days", 0)), ctx.s_center),
                Paragraph(sig.get("direction", "—"), ctx.s_small),
                Paragraph(sig.get("description", "")[:100], ctx.s_small),
            ])
        story += [ctx.header_table(cols_sp, data_sp, cw_sp), Spacer(1, 6*ctx.mm)]

    # Forward projections
    if op:
        story += [Paragraph("Forward Outlook — Open TIF projections", ctx.s_h2),
                  Spacer(1, 2*ctx.mm)]
        cols_op = ["Data Capability", "Horizon", "Target date", "Projected state"]
        cw_op   = [50*ctx.mm, 20*ctx.mm, 25*ctx.mm, 65*ctx.mm]
        data_op = []
        for p in op[:6]:
            state_str = " · ".join(f"{k}:{v}" for k, v in (p.get("projected_state") or {}).items())
            data_op.append([
                Paragraph(p.get("dc_label", "")[:35], ctx.s_body),
                Paragraph(f"H+{p.get('horizon_periods','')}", ctx.s_small),
                Paragraph(p.get("horizon_date", "—")[:10], ctx.s_small),
                Paragraph(state_str[:60], ctx.s_small),
            ])
        story += [ctx.header_table(cols_op, data_op, cw_op), Spacer(1, 6*ctx.mm)]

    # DM Performance Profile
    dm = temporal.get("dm_profile", {})
    if dm.get("computed") and dm.get("dimensions"):
        story += [Paragraph("DM Performance Profile", ctx.s_h2), Spacer(1, 2*ctx.mm)]
        dim_labels = {
            "analytical_depth":      "Analytical depth",
            "operational_agility":   "Operational agility",
            "strategic_impact":      "Strategic impact",
            "operational_control":   "Operational control",
            "governance_discipline": "Governance discipline",
            "analytical_maturity":   "Analytical maturity",
            "risk_awareness":        "Risk awareness",
        }
        dm_rows = []
        for key, label in dim_labels.items():
            d   = dm["dimensions"].get(key, {})
            val = d.get("score")
            pct = f"{round(val*100)}%" if val is not None else "—"
            col_score = C_GREEN if (val and val >= SCORE_GREEN_THRESHOLD) else (
                        C_AMBER if (val and val >= SCORE_AMBER_THRESHOLD) else C_RED)
            dm_rows.append([
                Paragraph(label, ctx.s_body),
                Paragraph(pct, ParagraphStyle(
                    "pct", fontName="Helvetica-Bold", fontSize=9,
                    textColor=ctx.rl_color(col_score),
                    alignment=ctx.s_center.alignment)),
            ])
        dm_table = Table(dm_rows, colWidths=[100*ctx.mm, 30*ctx.mm], repeatRows=0)
        dm_table.setStyle(TableStyle([
            ("ROWBACKGROUNDS", (0,0), (-1,-1), [ctx.rl_color(C_WHITE),
                                                ctx.rl_color((0.96, 0.97, 0.99))]),
            ("GRID",          (0,0), (-1,-1), 0.3, ctx.rl_color(C_GRAY3)),
            ("TOPPADDING",    (0,0), (-1,-1), 3),
            ("BOTTOMPADDING", (0,0), (-1,-1), 3),
        ]))
        story += [dm_table, Spacer(1, 4*ctx.mm)]


def _build_section6_realizations(story: list, payload: dict, ctx: _PdfCtx) -> None:
    """Section 6: Realization portfolio (plan, slippage, budget, verification)."""
    from reportlab.platypus import Paragraph, PageBreak

    pf = payload.get("re_portfolio") or {}
    rows = pf.get("realizations") or []
    story += [
        PageBreak(),
        Paragraph("6 — Realizations", ctx.s_h1),
        Paragraph("What is in flight against the capabilities: plan, slippage, dependencies, "
                  "budget, and whether delivered changes were verified.", ctx.s_small),
        ctx.rule(),
    ]
    if not rows:
        story.append(Paragraph("No realization plan has been entered yet.", ctx.s_body))
        return

    ind = pf.get("indicators") or {}
    kcols = ["Changed DCs with a declared effect", "Active forecasts updated this quarter",
             "Delivered with effects verified"]
    kvals = [
        f"{ind.get('dcs_with_declared_effect', 0)}/{ind.get('dcs_changed', 0)}",
        f"{ind.get('forecast_updated_last_quarter', 0)}/{ind.get('active_realizations', 0)}",
        f"{ind.get('effect_verified', 0)}/{ind.get('delivered_realizations', 0)}",
    ]
    story.append(ctx.header_table([Paragraph(c, ctx.s_small) for c in kcols],
                                  [[Paragraph(f"<b>{v}</b>", ctx.s_center) for v in kvals]],
                                  [56*ctx.mm, 57*ctx.mm, 57*ctx.mm]))

    if pf.get("at_risk"):
        names = ", ".join(str(r.get("re_name") or "?")[:30] for r in pf["at_risk"])
        story.append(Paragraph(f"<b>At risk by dependency:</b> {_esc(names)}", ctx.s_body))
    if pf.get("running_cost_alerts"):
        bits = []
        for a in pf["running_cost_alerts"]:
            drift = f", {a['drift_pct']}%" if a.get("drift_pct") is not None else ""
            bits.append(f"{a.get('re_name') or '?'} ({str(a.get('status', '')).replace('_', ' ')}{drift})")
        story.append(Paragraph(f"<b>Running cost above estimate:</b> {_esc('; '.join(bits))}", ctx.s_body))

    cols = ["Realization", "Status", "Forecast window", "Slippage", "Build budget",
            "Running / yr", "Effects verified"]
    cw = [36*ctx.mm, 20*ctx.mm, 31*ctx.mm, 22*ctx.mm, 21*ctx.mm, 21*ctx.mm, 19*ctx.mm]
    data = []
    for r in rows:
        win = r.get("window") or {}
        window = f"{win['start']} → {win['end']}" if win.get("start") else "–"
        sl = r.get("slippage") or {}
        if sl.get("days") is None:
            slip = "–"
        elif sl["days"] <= 0:
            slip = "on track"
        else:
            slip = f"{sl['days']} d ({str(sl.get('status', '')).replace('_', ' ')})"
        cur = r.get("currency") or ""
        build = f"{r['build_budget']:,.0f} {cur}".strip() if r.get("build_budget") is not None else "–"
        run = (f"{r['running_cost_per_year']:,.0f} {cur}".strip()
               if r.get("running_cost_per_year") is not None else "–")
        eff = r.get("effects") or {}
        name = f"{r.get('re_name') or '?'}{' ⛓' if r.get('at_risk_by_dependency') else ''}"
        data.append([Paragraph(_esc(name[:60]), ctx.s_body),
                     Paragraph(str(r.get("lifecycle", "")).replace("_", " "), ctx.s_small),
                     Paragraph(window, ctx.s_small), Paragraph(_esc(slip), ctx.s_small),
                     Paragraph(build, ctx.s_small), Paragraph(run, ctx.s_small),
                     f"{eff.get('verified', 0)}/{eff.get('declared', 0)}"])
    story.append(ctx.header_table(cols, data, cw))


def _esc(text: str) -> str:
    from xml.sax.saxutils import escape
    return escape(str(text))


def _build_footer(story: list, ctx: _PdfCtx, project_name: str, now_str: str) -> None:
    """Append the confidential footer line."""
    from reportlab.platypus import Spacer
    from reportlab.platypus import HRFlowable, Paragraph
    from reportlab.lib.styles import ParagraphStyle

    story += [
        Spacer(1, 8*ctx.mm),
        HRFlowable(width="100%", thickness=0.5, color=ctx.rl_color(C_ACCENT)),
        Paragraph(
            f"STRADA EXCOM Dashboard — {project_name} — {now_str} — Confidential",
            ParagraphStyle("footer", fontName="Helvetica", fontSize=7,
                           textColor=ctx.rl_color(C_GRAY3),
                           alignment=ctx.s_center.alignment),
        ),
    ]


# ── Public entry point ────────────────────────────────────────────────────────

def generate_excom_pdf(payload: dict) -> bytes:
    """
    Generate EXCOM dashboard PDF from excom_service payload.
    Returns bytes of the PDF file.

    Delegates rendering to focused section builders:
      _build_cover                — title page block
      _build_section1_bt_alignment
      _build_section2_roadmap_exposure
      _build_section3_budget_risk
      _build_section3c_readiness  — F-06 uncovered / accepted risks (only when there are some)
      _build_section4_tensions
      _build_section5_evolution   — optional (only if payload contains 'temporal')
      _build_section6_realizations — realization portfolio (plan, slippage, budget, verification)
      _build_footer
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20*mm, rightMargin=20*mm,
        topMargin=20*mm,  bottomMargin=20*mm,
        title=f"EXCOM Dashboard — {payload.get('project_name', '')}",
    )

    ctx          = _make_ctx(mm)
    story        = []
    now_str      = utcnow().strftime("%d %B %Y, %H:%M UTC")
    project_name = payload.get("project_name", "—")

    _build_cover(story, payload, ctx, now_str, project_name)
    _build_section1_bt_alignment(story, payload, ctx)
    _build_section2_roadmap_exposure(story, payload, ctx)
    _build_section3_budget_risk(story, payload, ctx)
    _build_section3b_ppsd_health(story, payload, ctx)
    _build_section3c_readiness(story, payload, ctx)
    _build_section4_tensions(story, payload, ctx)
    _build_section5_evolution(story, payload, ctx)
    _build_section6_realizations(story, payload, ctx)
    _build_footer(story, ctx, project_name, now_str)

    doc.build(story)
    return buffer.getvalue()

"""
decision_pdf_service — DOM-DL Decision Pack PDF export

Generates a professional A4 PDF from a CadencedReview Decision Pack.

Sections:
  1. Cover — review label, period, status, recommendation summary
  2. Portfolio Overview — SDRI, tension count, BT count
  3. Critical Cases — authority level, severity, no-option flag
  4. Candidate Options — trade-off table (U × F × R × Pareto)
  5. Reversibility Flags — low-reversibility options needing ExCom attention
  6. Budget Envelope — if populated
  7. No-Option Cases — cases requiring ExCom arbitration
  8. Agenda — if populated

Uses reportlab (confirmed available in STRADA environment).
"""
from core.timeutil import utcnow

from packages.decisions.services.decision_pptx_service import _safe, _truncate
import io
import logging

logger = logging.getLogger("strada.decisions.pdf")

# ── STRADA design tokens (matching existing excom pdf_service) ─────────────────
C_NAVY   = (0.118, 0.176, 0.353)   # #1E2D5A
C_ACCENT = (0.231, 0.435, 0.910)   # #3B6FE8
C_PURPLE = (0.486, 0.361, 0.831)   # #7C3AEF (DOM-DL accent)
C_GREEN  = (0.059, 0.608, 0.494)   # #0F9B7E
C_AMBER  = (0.769, 0.482, 0.047)   # #C47B0C
C_RED    = (0.910, 0.333, 0.259)   # #E85542
C_GRAY1  = (0.957, 0.965, 0.984)   # #F4F6FB
C_GRAY3  = (0.580, 0.596, 0.682)   # #9498AE
C_WHITE  = (1, 1, 1)
C_TEXT   = (0.102, 0.110, 0.180)   # #1A1C2E


def generate_decision_pack_pdf(pack: dict, project_name: str = "") -> bytes:
    """
    Generate a Decision Pack PDF from get_decision_pack() output.
    Returns raw bytes of the PDF.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
        HRFlowable, PageBreak,
    )

    buffer = io.BytesIO()

    review = pack.get("review", {})
    label  = review.get("label", "Decision Pack")
    period = ""
    if review.get("period_start"):
        period = review["period_start"]
        if review.get("period_end"):
            period += f" → {review['period_end']}"

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20*mm, rightMargin=20*mm,
        topMargin=20*mm, bottomMargin=20*mm,
        title=f"Decision Pack — {label}",
        author="STRADA",
    )

    ctx = _build_pdf_context(Paragraph, Spacer, Table, TableStyle, HRFlowable, PageBreak)

    story = []
    story += _pdf_cover(pack, review, label, period, project_name, ctx)
    story += _pdf_portfolio(pack, ctx)
    story += _pdf_critical_cases(pack, ctx)
    story += _pdf_options(pack, ctx)
    story += _pdf_reversibility(pack, ctx)
    story += _pdf_no_option(pack, ctx)
    story += _pdf_agenda(pack, ctx)
    story += _pdf_footer(pack, ctx)

    doc.build(story)
    return buffer.getvalue()


def _build_pdf_context(Paragraph, Spacer, Table, TableStyle, HRFlowable, PageBreak) -> "_PDFCtx":
    """Build ReportLab helpers and styles bundled into a _PDFCtx instance."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors

    def rl(rgb):
        return colors.Color(*rgb)

    def rule():
        return HRFlowable(width="100%", thickness=0.5, color=rl(C_PURPLE), spaceAfter=6)

    def sp(n=6):
        return Spacer(1, n)

    def nav_table(cols, data, col_widths=None):
        rows = [cols] + data
        t = Table(rows, colWidths=col_widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND",     (0, 0), (-1, 0),  rl(C_NAVY)),
            ("TEXTCOLOR",      (0, 0), (-1, 0),  rl(C_WHITE)),
            ("FONTNAME",       (0, 0), (-1, 0),  "Helvetica-Bold"),
            ("FONTSIZE",       (0, 0), (-1, 0),  8),
            ("FONTNAME",       (0, 1), (-1, -1), "Helvetica"),
            ("FONTSIZE",       (0, 1), (-1, -1), 8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [rl(C_WHITE), rl(C_GRAY1)]),
            ("GRID",           (0, 0), (-1, -1), 0.3, rl(C_GRAY3)),
            ("VALIGN",         (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING",    (0, 0), (-1, -1), 5),
            ("RIGHTPADDING",   (0, 0), (-1, -1), 5),
            ("TOPPADDING",     (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING",  (0, 0), (-1, -1), 4),
        ]))
        return t

    def ps(name, font, size, color, **kw):
        return ParagraphStyle(name, fontName=font, fontSize=size, textColor=rl(color), **kw)

    return _PDFCtx(
        sp=sp, rule=rule, nav_table=nav_table, rl=rl,
        Paragraph=Paragraph, Spacer=Spacer, Table=Table,
        TableStyle=TableStyle, PageBreak=PageBreak,
        s_title  = ps("title",  "Helvetica-Bold", 22, C_NAVY,   spaceAfter=4),
        s_sub    = ps("sub",    "Helvetica",       11, C_GRAY3,  spaceAfter=3),
        s_period = ps("period", "Helvetica",       10, C_GRAY3,  spaceAfter=14),
        s_h1     = ps("h1",     "Helvetica-Bold",  13, C_NAVY,   spaceBefore=14, spaceAfter=6),
        s_h2     = ps("h2",     "Helvetica-Bold",  10, C_PURPLE, spaceBefore=8,  spaceAfter=3),
        s_body   = ps("body",   "Helvetica",        9, C_TEXT,   spaceAfter=3),
        s_small  = ps("small",  "Helvetica",        8, C_GRAY3,  spaceAfter=2),
        s_rec    = ps("rec",    "Helvetica",        10, C_TEXT,  spaceAfter=4, leading=14, leftIndent=8),
    )


# ── PDF story section helpers ──────────────────────────────────────────────────

class _PDFCtx:
    """Bundles ReportLab helpers/styles for passing into section sub-functions."""
    __slots__ = ('sp','rule','nav_table','rl','s_h1','s_h2','s_body','s_small',
                 's_sub','s_title','s_period','s_rec','Paragraph','Spacer',
                 'Table','TableStyle','PageBreak')
    def __init__(self, **kw):
        for k, v in kw.items():
            object.__setattr__(self, k, v)


def _pdf_cover(pack, review, label, period, project_name, c) -> list:
    out = []
    out.append(c.sp(20))
    out.append(c.Paragraph("ExCom Decision Pack", c.s_sub))
    out.append(c.Paragraph(label, c.s_title))
    if period:
        out.append(c.Paragraph(period, c.s_period))
    out.append(c.Paragraph(
        f"Frequency: {_safe(review.get('frequency','—')).title()}  ·  "
        f"Status: {_safe(review.get('status','—')).replace('_',' ').title()}",
        c.s_small,
    ))
    out.append(c.sp(8))
    rec = pack.get("recommendation_summary", "")
    if rec:
        out.append(c.rule())
        out.append(c.Paragraph("Recommendation Summary", c.s_h2))
        out.append(c.Paragraph(rec, c.s_rec))
    exec_notes = pack.get("executive_notes", "")
    if exec_notes:
        out.append(c.sp(4))
        out.append(c.Paragraph(f"<i>Executive notes: {exec_notes}</i>", c.s_body))
    out.append(c.sp(10))
    out.append(c.Paragraph(
        f"Generated by STRADA  ·  {utcnow().strftime('%Y-%m-%d %H:%M')} UTC  ·  {project_name}",
        c.s_small,
    ))
    out.append(c.PageBreak())
    return out


def _pdf_portfolio(pack, c) -> list:
    portfolio = pack.get("portfolio") or {}
    if not portfolio:
        return []
    out = [c.Paragraph("Portfolio Overview", c.s_h1), c.rule()]
    kpis = [
        ("SDRI",             _safe(portfolio.get("sdri_current"))),
        ("Tensions",         _safe(portfolio.get("tensions_count"))),
        ("Business Targets", _safe(portfolio.get("bt_count"))),
        ("Roadmap exposed",  _safe(portfolio.get("roadmap_exposed"))),
    ]
    kpi_data = [[k, v] for k, v in kpis if v != "—"]
    if kpi_data:
        t = c.Table(kpi_data, colWidths=[80*_MM, 40*_MM])
        t.setStyle(c.TableStyle([
            ("FONTNAME",  (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME",  (1, 0), (1, -1), "Helvetica"),
            ("FONTSIZE",  (0, 0), (-1, -1), 10),
            ("TEXTCOLOR", (0, 0), (0, -1), c.rl(C_NAVY)),
            ("TEXTCOLOR", (1, 0), (1, -1), c.rl(C_TEXT)),
        ]))
        out.append(t)
    out.append(c.sp(8))
    return out


def _pdf_critical_cases(pack, c) -> list:
    cases = pack.get("critical_cases") or []
    if not cases:
        return []
    out = [c.Paragraph("Critical Cases", c.s_h1), c.rule()]
    out.append(c.Paragraph(
        f"{len(cases)} case(s) require ExCom attention.", c.s_body
    ))
    out.append(c.sp(4))
    cols = ["Case", "DC", "Urgency", "Rec."]
    rows = [[
        _truncate(ca.get("title", ca.get("label", "—")), 35),
        _truncate(ca.get("dc_anchor_id", "—"), 12),
        _safe(ca.get("urgency", "—")),
        _truncate(_safe(ca.get("recommendation", "")), 40),
    ] for ca in cases[:10]]
    if rows:
        out.append(c.nav_table(cols, rows, col_widths=[70*_MM, 22*_MM, 20*_MM, 58*_MM]))
    out.append(c.sp(8))
    return out


def _pdf_options(pack, c) -> list:
    opts = pack.get("candidate_options") or pack.get("trade_offs") or []
    if not opts:
        return []
    out = [c.Paragraph("Candidate Options — Trade-off View", c.s_h1), c.rule()]
    cols = ["Option", "Benefit", "Risk", "Reversible"]
    rows = [[
        _truncate(_safe(o.get("title", o.get("label", "—"))), 30),
        _truncate(_safe(o.get("benefit", "")), 40),
        _truncate(_safe(o.get("risk", "")), 40),
        "Yes" if o.get("reversible") else "No",
    ] for o in opts[:8]]
    if rows:
        out.append(c.nav_table(cols, rows, col_widths=[50*_MM, 50*_MM, 50*_MM, 20*_MM]))
    out.append(c.sp(8))
    return out


def _pdf_reversibility(pack, c) -> list:
    flags = pack.get("reversibility_flags") or []
    if not flags:
        return []
    out = [c.Paragraph("Reversibility Flags", c.s_h1), c.rule()]
    cols = ["Case", "Flag", "Notes"]
    rows = [[
        _truncate(_safe(f.get("case_label", f.get("title", "—"))), 35),
        _safe(f.get("flag", f.get("reversibility_flag", "—"))),
        _truncate(_safe(f.get("notes", "")), 50),
    ] for f in flags[:10]]
    if rows:
        out.append(c.nav_table(cols, rows, col_widths=[60*_MM, 25*_MM, 85*_MM]))
    out.append(c.sp(8))
    return out


def _pdf_no_option(pack, c) -> list:
    no_opts = pack.get("no_option_cases") or []
    if not no_opts:
        return []
    out = [c.Paragraph("No-Option Cases — ExCom Arbitration Required", c.s_h1), c.rule()]
    cols = ["Case", "Constraint", "Recommendation"]
    rows = [[
        _truncate(_safe(n.get("title", n.get("label", "—"))), 35),
        _truncate(_safe(n.get("constraint", "")), 35),
        _truncate(_safe(n.get("recommendation", "")), 40),
    ] for n in no_opts[:8]]
    if rows:
        out.append(c.nav_table(cols, rows, col_widths=[55*_MM, 55*_MM, 60*_MM]))
    out.append(c.sp(8))
    return out


def _pdf_agenda(pack, c) -> list:
    agenda = pack.get("agenda_items") or []
    if not agenda:
        return []
    out = [c.Paragraph("Agenda", c.s_h1), c.rule()]
    cols = ["#", "Item", "Owner", "Decision?"]
    rows = [[
        str(i + 1),
        _truncate(_safe(a.get("item", "—")), 55),
        _safe(a.get("owner", "—")),
        "Yes" if a.get("decision_required") else "—",
    ] for i, a in enumerate(agenda[:12])]
    if rows:
        out.append(c.nav_table(cols, rows, col_widths=[10*_MM, 100*_MM, 35*_MM, 25*_MM]))
    out.append(c.sp(8))
    return out


def _pdf_footer(pack, c) -> list:
    budget = pack.get("budget_envelope") or {}
    out = []
    if budget:
        out.append(c.rule())
        blines = [f"{k}: {v}" for k, v in budget.items() if v]
        out.append(c.Paragraph("Budget Envelope: " + "  ·  ".join(blines), c.s_small))
    out.append(c.sp(6))
    out.append(c.Paragraph(
        "CONFIDENTIAL — STRADA DOM-DL  ·  ExCom Decision Pack  ·  For internal use only.",
        c.s_small,
    ))
    return out


# expose _MM for section helpers
try:
    from reportlab.lib.units import mm as _MM
except ImportError:
    _MM = 2.8346  # approx mm in points

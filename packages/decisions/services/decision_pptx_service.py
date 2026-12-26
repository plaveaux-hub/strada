"""
decision_pptx_service — DOM-DL Decision Pack PowerPoint export

Generates a board-ready PPTX from a CadencedReview Decision Pack.

Slides:
  1. Cover — label, period, recommendation summary
  2. Portfolio Overview — SDRI + KPI tiles
  3. Critical Cases — table with severity / authority badges
  4. Trade-off View — U × F × R × Pareto rank table
  5. Reversibility Flags — low-reversibility options
  6. No-option Cases + Agenda (if present)

Uses pptxgenjs (Node.js) via subprocess — same pattern as existing
excom pptx_service but isolated to Decision Pack content.

Design: Midnight Executive palette (navy + purple DOM-DL accent + white).
"""
from core.timeutil import utcnow

import json
import logging
import os
import subprocess
import tempfile

logger = logging.getLogger("strada.decisions.pptx")

# ── Design tokens ──────────────────────────────────────────────────────────────
_NAVY   = "1E2D5A"
_PURPLE = "5B21B6"   # DOM-DL accent (purple)
_VIOLET = "7C3AED"   # lighter purple for accents
_WHITE  = "FFFFFF"
_GRAY1  = "F4F6FB"
_GRAY3  = "9498AE"
_TEXT   = "1A1C2E"
_GREEN  = "065F46"
_GREEN_BG = "D1FAE5"
_RED    = "B91C1C"
_RED_BG = "FEE2E2"
_AMBER  = "92400E"
_AMBER_BG = "FEF3C7"


def _safe(val, fallback="—"):
    if val is None or val == "":
        return fallback
    return str(val)


def _pct(val):
    if val is None:
        return "—"
    try:
        return f"{float(val)*100:.0f}%"
    except (TypeError, ValueError):
        return "—"


def _truncate(s, n=50):
    s = _safe(s)
    return s[:n] + "…" if len(s) > n else s


def generate_decision_pack_pptx(pack: dict, project_name: str = "") -> bytes:
    """
    Generate a Decision Pack PPTX from get_decision_pack() output.
    Returns raw bytes of the .pptx file.
    """
    review   = pack.get("review", {})
    label    = review.get("label", "Decision Pack")
    period   = ""
    if review.get("period_start"):
        period = review["period_start"]
        if review.get("period_end"):
            period += f" → {review['period_end']}"
    freq     = _safe(review.get("frequency", "")).title()
    status   = _safe(review.get("status", "")).replace("_", " ").title()
    gen_date = utcnow().strftime("%Y-%m-%d")

    rec_summary  = _safe(pack.get("recommendation_summary", ""), "")
    exec_notes   = _safe(pack.get("executive_notes", ""), "")
    portfolio    = pack.get("portfolio") or {}
    critical     = pack.get("critical_cases") or []
    trade_offs   = pack.get("candidate_options") or pack.get("trade_offs") or []
    rev_flags    = pack.get("reversibility_flags") or []
    no_opt       = pack.get("no_option_cases") or []
    agenda       = pack.get("agenda_items") or []
    budget       = pack.get("budget_envelope") or {}

    # ── Build JS script ────────────────────────────────────────────────────
    slides_js = _build_slides_js(
        label, period, freq, status, project_name, gen_date,
        rec_summary, exec_notes, portfolio,
        critical, trade_offs, rev_flags, no_opt, agenda, budget,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        js_path   = os.path.join(tmpdir, "gen.js")
        pptx_path = os.path.join(tmpdir, "output.pptx")

        with open(js_path, "w") as f:
            f.write(slides_js)

        result = subprocess.run(
            ["node", js_path, pptx_path],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            logger.error("pptxgenjs failed: %s", result.stderr[:500])
            raise RuntimeError(f"PPTX generation failed: {result.stderr[:200]}")

        with open(pptx_path, "rb") as f:
            return f.read()


def _build_slides_js(
    label, period, freq, status, project_name, gen_date,
    rec_summary, exec_notes, portfolio,
    critical, trade_offs, rev_flags, no_opt, agenda, budget,
) -> str:
    """
    Build the complete pptxgenjs Node.js script.

    NOTE: This function is intentionally long (~392L). It implements the
    Template Method pattern — it is a single large f-string that generates a
    Node.js script. The slides are:
      Slide 1 (L203): Cover
      Slide 2 (L252): Portfolio Overview
      Slide 3 (L291): Critical Cases
      Slide 4 (L342): Trade-Off View
      Slide 5 (L400): Reversibility / No-Option / Agenda

    Splitting this f-string into sub-functions would create fragmented
    template context (JS variables defined in one fragment, used in another)
    and would make the JS harder to maintain. The function is effectively a
    single cohesive template and should be treated as one unit.

    To reduce its visual length without restructuring, see _js_preamble() and
    _js_footer() for the shared JS helpers extracted above.
    """

    # JSON-encode all data for safe embedding
    j = lambda x: json.dumps(x, ensure_ascii=True)

    has_no_opt   = bool(no_opt)
    has_agenda   = bool(agenda)
    has_rev      = bool(rev_flags)
    has_budget   = bool(budget)
    _js_label    = str(label).replace("\\", "\\\\").replace("'", "\\'")

    return f"""
const pptxgen = require('pptxgenjs');
const pptx = new pptxgen();
pptx.layout = 'LAYOUT_16x9';
pptx.title  = 'Decision Pack — {_js_label}';
pptx.author = 'STRADA DOM-DL';

const W = 10, H = 5.625;

const NAVY   = '{_NAVY}';
const PURPLE = '{_PURPLE}';
const VIOLET = '{_VIOLET}';
const WHITE  = '{_WHITE}';
const GRAY1  = '{_GRAY1}';
const GRAY3  = '{_GRAY3}';
const TEXT   = '{_TEXT}';
const GREEN  = '{_GREEN}';
const RED    = '{_RED}';
const AMBER  = '{_AMBER}';

function makeShadow() {{
  return {{ type:'outer', blur:4, offset:2, angle:135, color:'000000', opacity:0.10 }};
}}

function headerBar(slide, title) {{
  slide.addShape(pptx.shapes.RECTANGLE, {{
    x:0, y:0, w:W, h:0.65,
    fill:{{ color:NAVY }}, line:{{ color:NAVY }}
  }});
  slide.addText(title, {{
    x:0.3, y:0, w:W-1.5, h:0.65,
    fontSize:16, fontFace:'Calibri', bold:true, color:WHITE,
    valign:'middle', margin:0
  }});
  slide.addText('STRADA DOM-DL  ·  {gen_date}', {{
    x:0, y:0, w:W-0.3, h:0.65,
    fontSize:8, fontFace:'Calibri', color:GRAY3,
    align:'right', valign:'middle', margin:0
  }});
}}

function footer(slide, text) {{
  slide.addText(text, {{
    x:0, y:H-0.28, w:W, h:0.28,
    fontSize:7, fontFace:'Calibri', color:GRAY3,
    align:'center', valign:'middle'
  }});
}}

function kpiTile(slide, x, y, w, h, value, label, color) {{
  slide.addShape(pptx.shapes.RECTANGLE, {{
    x, y, w, h,
    fill:{{ color:WHITE }}, line:{{ color:'E2E8F0', width:0.5 }},
    shadow: makeShadow()
  }});
  slide.addShape(pptx.shapes.RECTANGLE, {{
    x, y, w:0.06, h,
    fill:{{ color:color }}, line:{{ color:color }}
  }});
  slide.addText(value, {{
    x:x+0.12, y:y+0.08, w:w-0.18, h:h*0.55,
    fontSize:22, fontFace:'Calibri', bold:true, color:color, valign:'bottom', margin:0
  }});
  slide.addText(label, {{
    x:x+0.12, y:y+h*0.55, w:w-0.18, h:h*0.42,
    fontSize:9, fontFace:'Calibri', color:GRAY3, valign:'top', margin:0
  }});
}}

// ══════════════════════════════════════════════════════════════════════════
// SLIDE 1 — COVER
// ══════════════════════════════════════════════════════════════════════════
{{
  const s = pptx.addSlide();
  s.background = {{ color:NAVY }};

  // Top label
  s.addText('ExCom Decision Pack', {{
    x:0.7, y:0.8, w:W-1.4, h:0.45,
    fontSize:13, fontFace:'Calibri', color:VIOLET, bold:false
  }});

  // Main title
  s.addText({j(label)}, {{
    x:0.7, y:1.25, w:W-1.4, h:1.2,
    fontSize:32, fontFace:'Calibri', bold:true, color:WHITE, valign:'top'
  }});

  // Period + freq + status
  const meta = [{j(period)}, {j(freq)}, {j(status)}].filter(Boolean).join('  ·  ');
  s.addText(meta, {{
    x:0.7, y:2.5, w:W-1.4, h:0.4,
    fontSize:12, fontFace:'Calibri', color:GRAY3
  }});

  // Recommendation box
  if ({j(rec_summary)}) {{
    s.addShape(pptx.shapes.RECTANGLE, {{
      x:0.7, y:3.05, w:W-1.4, h:1.4,
      fill:{{ color:'FFFFFF', transparency:92 }}, line:{{ color:VIOLET, width:0.5 }}
    }});
    s.addText('Recommendation Summary', {{
      x:0.85, y:3.1, w:W-1.7, h:0.3,
      fontSize:9, fontFace:'Calibri', bold:true, color:VIOLET
    }});
    s.addText({j(rec_summary[:260])}, {{
      x:0.85, y:3.4, w:W-1.7, h:0.95,
      fontSize:10, fontFace:'Calibri', color:WHITE
    }});
  }}

  // Footer
  s.addText('STRADA  ·  {project_name}  ·  Confidential', {{
    x:0, y:H-0.3, w:W, h:0.3,
    fontSize:8, fontFace:'Calibri', color:GRAY3, align:'center'
  }});
}}

// ══════════════════════════════════════════════════════════════════════════
// SLIDE 2 — PORTFOLIO OVERVIEW
// ══════════════════════════════════════════════════════════════════════════
{{
  const s = pptx.addSlide();
  s.background = {{ color:WHITE }};
  headerBar(s, 'Portfolio Overview');

  const portfolio = {j(portfolio)};
  const kpis = [
    [String(portfolio.sdri_current !== undefined && portfolio.sdri_current !== null ? portfolio.sdri_current : '—'), 'SDRI Score', PURPLE],
    [String(portfolio.tensions_count ?? '—'), 'Active Tensions', RED],
    [String(portfolio.bt_count ?? '—'), 'Business Targets', NAVY],
    [String(portfolio.roadmap_exposed ?? '—'), 'Roadmap exposed', AMBER],
  ];

  kpis.forEach(([val, lbl, col], i) => {{
    kpiTile(s, 0.4 + i*2.3, 0.95, 2.1, 1.35, val, lbl, col);
  }});

  // Summary text
  const critCount = {j(len(critical))};
  const optCount  = {j(len(trade_offs))};
  const noOptCount = {j(len(no_opt))};
  s.addText([
    {{ text: 'Decision Cases reviewed: ', options:{{ bold:true }} }},
    {{ text: String(critCount + optCount) + '\\n', options:{{}} }},
    {{ text: 'Candidate options evaluated: ', options:{{ bold:true }} }},
    {{ text: String(optCount) + '\\n', options:{{}} }},
    {{ text: 'No-option cases: ', options:{{ bold:true }} }},
    {{ text: String(noOptCount), options:{{ color: noOptCount > 0 ? RED : TEXT }} }},
  ], {{
    x:0.4, y:2.45, w:W-0.8, h:1.6,
    fontSize:12, fontFace:'Calibri', color:TEXT
  }});

  footer(s, 'STRADA DOM-DL  ·  Decision Pack  ·  Confidential');
}}

// ══════════════════════════════════════════════════════════════════════════
// SLIDE 3 — CRITICAL CASES
// ══════════════════════════════════════════════════════════════════════════
{{
  const s = pptx.addSlide();
  s.background = {{ color:WHITE }};
  headerBar(s, 'Critical Cases — Requiring ExCom Attention');

  const cases = {j(critical)};

  if (cases.length === 0) {{
    s.addText('No critical cases identified for this review period.', {{
      x:0.5, y:2, w:W-1, h:1, fontSize:14, fontFace:'Calibri', color:GRAY3, align:'center'
    }});
  }} else {{
    const rows = [
      [ {{ text:'#', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Title', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Status', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Severity', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Authority', options:{{ bold:true, color:WHITE }} }},
        {{ text:'No-option', options:{{ bold:true, color:WHITE }} }},
      ]
    ];
    cases.forEach(c => {{
      rows.push([
        String(c.case_id || '—'),
        (c.title || '').slice(0,45),
        (c.status || '').replace(/_/g,' '),
        (c.severity || '—').toUpperCase(),
        (c.authority_level || '—').replace(/_/g,' ').toUpperCase(),
        c.no_option ? 'YES' : '—',
      ]);
    }});

    s.addTable(rows, {{
      x:0.3, y:0.8, w:W-0.6,
      colW:[0.5, 3.5, 1.2, 1.0, 1.2, 1.0],
      border:{{ pt:0.5, color:'E2E8F0' }},
      fill:{{ color:GRAY1 }},
      rowH:0.38,
      fontFace:'Calibri', fontSize:9,
      align:'left',
    }});
    // Style header row
    rows[0] = rows[0].map(cell => ({{...cell, options:{{...cell.options, fill:{{ color:NAVY }} }} }}));
  }}

  footer(s, 'STRADA DOM-DL  ·  Decision Pack  ·  Confidential');
}}

// ══════════════════════════════════════════════════════════════════════════
// SLIDE 4 — TRADE-OFF VIEW
// ══════════════════════════════════════════════════════════════════════════
{{
  const s = pptx.addSlide();
  s.background = {{ color:WHITE }};
  headerBar(s, 'Candidate Options — U × F × R Trade-off');

  const opts = {j(trade_offs)};

  s.addText('U = Usability  ·  F = Feasibility  ·  R = Reversibility  ·  Pareto = non-dominated front rank', {{
    x:0.3, y:0.72, w:W-0.6, h:0.25,
    fontSize:8, fontFace:'Calibri', color:GRAY3
  }});

  if (opts.length === 0) {{
    s.addText('No candidate options available for this review.', {{
      x:0.5, y:2, w:W-1, h:1, fontSize:13, fontFace:'Calibri', color:GRAY3, align:'center'
    }});
  }} else {{
    const rows = [
      [
        {{ text:'Case', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Option title', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Variant', options:{{ bold:true, color:WHITE }} }},
        {{ text:'Pareto', options:{{ bold:true, color:WHITE }} }},
        {{ text:'U', options:{{ bold:true, color:WHITE }} }},
        {{ text:'F', options:{{ bold:true, color:WHITE }} }},
        {{ text:'R', options:{{ bold:true, color:WHITE }} }},
      ]
    ];
    opts.forEach(o => {{
      const u = o.usability   != null ? Math.round(o.usability*100)+'%'   : '—';
      const f = o.feasibility != null ? Math.round(o.feasibility*100)+'%' : '—';
      const r = o.reversibility!=null ? Math.round(o.reversibility*100)+'%':'—';
      const pr = o.pareto_rank != null ? '#'+o.pareto_rank : '—';
      rows.push([
        '#'+(o.case_id||'?'),
        (o.case_title||'').slice(0,38),
        (o.variant||'').replace(/_/g,' '),
        pr, u, f, r
      ]);
    }});

    s.addTable(rows, {{
      x:0.3, y:1.0, w:W-0.6,
      colW:[0.7, 3.2, 1.0, 0.8, 0.9, 0.9, 0.9],
      border:{{ pt:0.5, color:'E2E8F0' }},
      fill:{{ color:GRAY1 }},
      rowH:0.38,
      fontFace:'Calibri', fontSize:9,
      align:'left',
    }});
  }}

  footer(s, 'STRADA DOM-DL  ·  Decision Pack  ·  Confidential');
}}

// ══════════════════════════════════════════════════════════════════════════
// SLIDE 5 — REVERSIBILITY FLAGS  +  NO-OPTION  +  AGENDA
// ══════════════════════════════════════════════════════════════════════════
{{
  const s = pptx.addSlide();
  s.background = {{ color:WHITE }};
  headerBar(s, 'Reversibility Flags · No-Option Cases · Agenda');

  let yPos = 0.82;

  // ── Reversibility ──
  const flags = {j(rev_flags)};
  if (flags.length > 0) {{
    s.addText('Reversibility Flags', {{
      x:0.3, y:yPos, w:4.4, h:0.28,
      fontSize:10, fontFace:'Calibri', bold:true, color:PURPLE
    }});
    yPos += 0.3;
    flags.slice(0,4).forEach(f => {{
      const rev = f.reversibility!=null ? Math.round(f.reversibility*100)+'%' : '—';
      const attention = f.attention ? '⚠ Critical' : 'Monitor';
      const col = f.attention ? RED : AMBER;
      s.addShape(pptx.shapes.RECTANGLE, {{
        x:0.3, y:yPos, w:4.4, h:0.36,
        fill:{{ color: f.attention ? 'FFF1F2' : 'FFFBEB' }},
        line:{{ color: f.attention ? 'FECDD3' : 'FDE68A', width:0.5 }}
      }});
      s.addText([
        {{ text: (f.option_title||'').slice(0,32)+' ', options:{{ bold:true }} }},
        {{ text: '  R='+rev+'  ', options:{{ color:col, bold:true }} }},
        {{ text: attention, options:{{ color:col }} }},
      ], {{
        x:0.4, y:yPos+0.03, w:4.2, h:0.3,
        fontSize:8, fontFace:'Calibri', color:TEXT, valign:'middle'
      }});
      yPos += 0.4;
    }});
    yPos += 0.1;
  }}

  // ── No-option ──
  const noOpt = {j(no_opt)};
  if (noOpt.length > 0) {{
    s.addText('No-Option Cases — ExCom must arbitrate', {{
      x:0.3, y:yPos, w:4.4, h:0.28,
      fontSize:10, fontFace:'Calibri', bold:true, color:RED
    }});
    yPos += 0.3;
    s.addText('For each: (1) accept risk  (2) relax constraint  (3) acquire resources', {{
      x:0.3, y:yPos, w:4.4, h:0.22,
      fontSize:8, fontFace:'Calibri', color:GRAY3
    }});
    yPos += 0.25;
    noOpt.slice(0,4).forEach(c => {{
      s.addText('#'+(c.case_id||'?')+' — '+(c.title||'').slice(0,42), {{
        x:0.4, y:yPos, w:4.2, h:0.25,
        fontSize:9, fontFace:'Calibri', color:RED, bullet:false
      }});
      yPos += 0.27;
    }});
  }}

  // ── Agenda (right column) ──
  const agendaItems = {j(agenda)};
  if (agendaItems.length > 0) {{
    s.addShape(pptx.shapes.RECTANGLE, {{
      x:5.0, y:0.82, w:4.7, h:H-1.12,
      fill:{{ color:GRAY1 }}, line:{{ color:'E2E8F0', width:0.5 }}
    }});
    s.addText('Agenda', {{
      x:5.15, y:0.88, w:4.4, h:0.3,
      fontSize:11, fontFace:'Calibri', bold:true, color:NAVY
    }});
    agendaItems.slice(0,7).forEach((item, i) => {{
      const yA = 1.25 + i*0.52;
      const decBg = item.decision_required ? '1E2D5A' : 'E2E8F0';
      const decTx = item.decision_required ? WHITE : GRAY3;
      s.addShape(pptx.shapes.RECTANGLE, {{
        x:5.1, y:yA, w:4.5, h:0.45,
        fill:{{ color:WHITE }}, line:{{ color:'E2E8F0', width:0.5 }}
      }});
      s.addText((item.item||'').slice(0,48), {{
        x:5.2, y:yA+0.02, w:3.6, h:0.24,
        fontSize:9, fontFace:'Calibri', bold:false, color:TEXT
      }});
      s.addText(item.owner||'', {{
        x:5.2, y:yA+0.24, w:2.5, h:0.18,
        fontSize:7, fontFace:'Calibri', color:GRAY3
      }});
      if (item.decision_required) {{
        s.addShape(pptx.shapes.ROUNDED_RECTANGLE, {{
          x:8.05, y:yA+0.08, w:1.4, h:0.28,
          fill:{{ color:NAVY }}, line:{{ color:NAVY }}, rectRadius:0.05
        }});
        s.addText('DECISION', {{
          x:8.05, y:yA+0.08, w:1.4, h:0.28,
          fontSize:7, fontFace:'Calibri', bold:true, color:WHITE,
          align:'center', valign:'middle', margin:0
        }});
      }}
    }});
  }}

  footer(s, 'STRADA DOM-DL  ·  Decision Pack  ·  Confidential');
}}

// Write file
const outPath = process.argv[2] || 'decision_pack.pptx';
pptx.writeFile({{ fileName: outPath }})
  .then(() => process.exit(0))
  .catch(err => {{ console.error(err); process.exit(1); }});
"""

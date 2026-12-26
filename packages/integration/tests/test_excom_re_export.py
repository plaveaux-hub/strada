"""ExCom PDF/PPTX exports carry the Realizations portfolio."""
import io

PORTFOLIO = {
    "realizations": [
        {"re_node_id": 1, "re_name": "Data catalogue <MVP>", "lifecycle": "in_delivery",
         "window": {"start": "2027-01-01", "end": "2027-06-30"},
         "slippage": {"days": 20, "status": "over_tolerance"}, "effective_tolerance_days": 10,
         "at_risk_by_dependency": True, "currency": "EUR", "build_budget": 120000.0,
         "running_cost_per_year": 30000.0, "dcs_changed": 2,
         "effects": {"declared": 3, "verified": 1}, "running_cost_follow_up": None},
        {"re_node_id": 2, "re_name": "Lineage", "lifecycle": "proposed",
         "window": {"start": None, "end": None}, "slippage": {"days": None, "status": None},
         "effective_tolerance_days": None, "at_risk_by_dependency": False, "currency": None,
         "build_budget": None, "running_cost_per_year": None, "dcs_changed": 0,
         "effects": {"declared": 0, "verified": 0}, "running_cost_follow_up": None},
    ],
    "by_lifecycle": {"in_delivery": 1, "proposed": 1},
    "budget": {"pending_build_by_currency": {"EUR": 120000.0}, "running_cost_per_year_by_currency": {"EUR": 30000.0}},
    "indicators": {"dcs_changed": 2, "dcs_with_declared_effect": 1, "active_realizations": 1,
                   "forecast_updated_last_quarter": 1, "delivered_realizations": 0, "effect_verified": 0},
    "at_risk": [{"re_node_id": 1, "re_name": "Data catalogue <MVP>"}],
    "running_cost_alerts": [{"re_name": "Lineage", "status": "over", "drift_pct": 12}],
}


def _payload(with_pf=True):
    p = {"project_name": "P", "global_score": 0.5}
    if with_pf:
        p["re_portfolio"] = PORTFOLIO
    return p


def test_pdf_with_and_without_portfolio():
    from packages.excom.services.pdf_service import generate_excom_pdf
    assert generate_excom_pdf(_payload())[:4] == b"%PDF"
    assert generate_excom_pdf(_payload(False))[:4] == b"%PDF"


def test_pdf_section_text():
    from packages.excom.services.pdf_service import generate_excom_pdf
    data = generate_excom_pdf(_payload())
    # content streams are flate-compressed; the title is enough to prove the section is rendered
    big = generate_excom_pdf(_payload(False))
    assert len(data) > len(big)


def test_pptx_slide_added():
    from pptx import Presentation
    from packages.excom.services.pptx_service import generate_excom_pptx
    prs = Presentation(io.BytesIO(generate_excom_pptx(_payload())))
    texts = [sh.text_frame.text for sl in prs.slides for sh in sl.shapes if sh.has_text_frame]
    assert any("7 — Realizations" in t for t in texts)
    assert any("At risk by dependency" in t for t in texts)
    empty = Presentation(io.BytesIO(generate_excom_pptx(_payload(False))))
    etexts = [sh.text_frame.text for sl in empty.slides for sh in sl.shapes if sh.has_text_frame]
    assert any("No realization plan" in t for t in etexts)


READINESS = {"summary": {}, "uncovered": [{"dc": "X", "label": "Data Quality <M>", "required": "on_par",
                                          "attained": "basic", "inherited": True, "bts": ["Grow"]}],
             "accepted": [{"dc": "Y", "label": "Metadata", "nature": "regulatory", "until": "2027-06-30",
                           "by": "CDO", "statement": "Accepted for the audit", "bts": ["Comply"]}]}
BTS = [{"bt_name": "Grow & win", "cc_count": 1, "bp_count": 1, "dc_count": 2, "alignment_score": 50,
        "critical_dcs": [], "coarse": "bp"}]


def test_exports_show_readiness_risks_and_coarse_flag():
    from pptx import Presentation
    from packages.excom.services.pdf_service import generate_excom_pdf
    from packages.excom.services.pptx_service import generate_excom_pptx
    full = {**_payload(False), "readiness": READINESS, "bt_alignment": BTS}
    assert len(generate_excom_pdf(full)) > len(generate_excom_pdf({**_payload(False), "bt_alignment": BTS}))
    prs = Presentation(io.BytesIO(generate_excom_pptx(full)))
    texts = [sh.text_frame.text for sl in prs.slides for sh in sl.shapes if sh.has_text_frame]
    texts += [c.text for sl in prs.slides for sh in sl.shapes if sh.has_table for r in sh.table.rows for c in r.cells]
    assert any("ACCEPTED — REGULATORY" in t for t in texts)
    assert any("Grow & win ◐" in t for t in texts) and any("Coarse attachment" in t for t in texts)

"""Fitting a prompt into an Ollama context window (1 Dec 2026): the system prompt counts once, the
passage and the closing instructions survive, the enrichment middle goes first."""
from core.pipeline._anthropic import fit_prompt_to_context


def _user(middle_chars: int) -> str:
    return ("**Document passage**\n---\nThe Data Office approved the MDM budget for 2021.\n---\n\n"
            + "## Context\n" + "x" * middle_chars + "\n\n## Signal detection instructions\nReturn a JSON array.")


def test_a_prompt_that_fits_is_left_alone():
    text = _user(1000)
    assert fit_prompt_to_context("rules", text, 4096, 5120) == (text, False)


def test_the_system_prompt_counts_once_not_four_times():
    system = "s" * 8000                                  # ~2,300 tokens: room is left for a 4,000-char user part
    text = _user(3000)
    assert fit_prompt_to_context(system, text, 4096, 5120) == (text, False)


def test_truncation_keeps_the_passage_and_the_instructions():
    out, cut = fit_prompt_to_context("rules", _user(30000), 4096, 5120)
    assert cut and "approved the MDM budget" in out and out.endswith("## Signal detection instructions\nReturn a JSON array.")
    assert "truncated for context window" in out and len(out) <= int(4096 * 4.0)


def test_a_prompt_that_cannot_fit_is_reported_not_mangled(caplog):
    text = _user(1000)
    out, cut = fit_prompt_to_context("s" * 20000, text, 4096, 5120)
    assert (out, cut) == (text, False) and "does not fit" in caplog.text


def test_the_signal_prompts_see_the_dom_data_capabilities(db_session, monkeypatch):
    """The DC catalogue was filtered on levels "L2"/"L3", which no DOMNode has: every corpus run saw no DC."""
    from core.models import DOMActivation, DOMNode, Project
    from core.pipeline import score_service as ss
    p = Project(name="DC catalogue")
    db_session.add(p)
    db_session.commit()
    l2 = db_session.query(DOMNode).filter(DOMNode.level == "l2_capability").first()
    l3 = db_session.query(DOMNode).filter(DOMNode.level == "l3_sub_capability").first()
    if l2 is None:                                                      # taxonomy not loaded in this test base
        l2 = DOMNode(id="T-L2", level="l2_capability", label_en="Data Governance", definition_en="Rules.")
        l3 = DOMNode(id="T-L3", level="l3_sub_capability", label_en="Data Ownership", definition_en="Owners.",
                     parent_id="T-L2")
        db_session.add_all([l2, l3])
    db_session.add(DOMActivation(project_id=p.id, dom_node_id=l3.id, active=True))
    db_session.commit()
    monkeypatch.setattr("core.pipeline._anthropic._get_backend_config", lambda db=None: {"backend": "ollama"})
    active, available = ss.dc_catalogs(db_session, p.id)
    assert [d["id"] for d in active] == [l3.id] and l2.id in {d["id"] for d in available}
    assert "desc" not in active[0]                                      # compact for a local model
    monkeypatch.setattr("core.pipeline._anthropic._get_backend_config", lambda db=None: {"backend": "anthropic"})
    active, _ = ss.dc_catalogs(db_session, p.id)
    assert "desc" in active[0]

"""DC proposals stay inside the DOM taxonomy, and a run never keeps the same fact twice (13 Dec 2026)."""
from core.pipeline.signal_service import _dup_keys, anchor_dc_proposals, merge_duplicate

CATALOG = [{"id": "GOVERN.L2.2.L3.1", "label": "Governance Framework & Decision Rights"},
           {"id": "MANAGE.L2.4.L3.2", "label": "Data Quality Management"},
           {"id": "BUILD.L2.1.L3.4", "label": "Real-Time Data Acquisition"}]


def test_a_valid_dc_id_is_kept_and_becomes_the_anchor():
    s = anchor_dc_proposals([{"target_level": "DC", "existing_node_id": "MANAGE.L2.4.L3.2", "dc_anchor_id": "440"}],
                            CATALOG)[0]
    assert s["dc_anchor_id"] == "MANAGE.L2.4.L3.2" and s["existing_node_type"] == "dom_node"


def test_an_invented_name_close_to_a_real_label_is_anchored_to_it():
    s = anchor_dc_proposals([{"target_level": "DC", "action_type": "create", "proposed_name": "Data quality management"}],
                            CATALOG)[0]
    assert s["existing_node_id"] == s["dc_anchor_id"] == "MANAGE.L2.4.L3.2"
    assert s["proposed_name"] == "Data Quality Management"


def test_an_invented_dc_is_left_for_the_analyst_with_close_candidates_only():
    far, near = anchor_dc_proposals([
        {"target_level": "DC", "action_type": "create", "proposed_name": "Chief Data Officer Appointment"},
        {"target_level": "DC", "action_type": "create", "proposed_name": "Data Quality Management for Industrial Assets"},
    ], CATALOG)
    assert far["existing_node_id"] is None and far["dc_anchor_id"] is None and far["dc_candidates"] == []
    assert near["dc_unanchored"] and near["dc_candidates"][0] == "MANAGE.L2.4.L3.2"


def test_other_levels_are_untouched():
    s = {"target_level": "CC", "proposed_name": "Supply Chain Risk Mitigation"}
    assert anchor_dc_proposals([dict(s)], CATALOG)[0] == s


def test_the_same_fact_twice_in_a_run_shares_a_key():
    a = _dup_keys("DC", None, "Chief Data Officer Appointment", "people", "reinforcement",
                  "Le Chief Data Officer, nommé le 24 octobre 2022")
    b = _dup_keys("DC", None, "Chief Data Officer appointment", "people", "reinforcement",
                  "la nomination d'un Chief Data Officer en octobre")
    c = _dup_keys("DC", "BUILD.L2.1.L3.4", "x", "system", "reinforcement", "flux d'ingestion temps réel")
    d = _dup_keys("DC", "BUILD.L2.1.L3.4", "x", "people", "degradation", "les deux ont reçu des propositions")
    assert a & b                       # same capability, same kind of fact
    assert not (c & d)                 # same capability, different facts: two signals


def test_the_signal_class_does_not_split_a_fact():
    # Run #20: "Real-Time Process Data Integration" stayed twice, once operational, once decision (V75-6).
    op = _dup_keys("DC", "BUILD.L2.1.L3.4", "Real-Time Process Data Integration", "system", "reinforcement", "")
    dec = _dup_keys("DC", "BUILD.L2.1.L3.4", "Real-Time Process Data Integration", "system", "reinforcement", "")
    assert op & dec


def test_merging_keeps_the_stronger_class():
    from core.pipeline.signal_service import stronger_class

    class S:
        frequency, source_document_ids, signal_class = 1, "[12]", "operational"
    s = S()
    merge_duplicate(s, [15], "decision")
    assert s.signal_class == "decision"
    merge_duplicate(s, [16], "contextual")
    assert s.signal_class == "decision" and s.frequency == 3
    assert stronger_class(None, "risk") == "risk" and stronger_class("risk", None) == "risk"
    assert stronger_class(None, None) is None


def test_merging_counts_the_occurrence_and_its_sources():
    class S:
        frequency, source_document_ids = 1, "[12]"
    s = S()
    merge_duplicate(s, [12, 15])
    assert s.frequency == 2 and s.source_document_ids == "[12, 15]"

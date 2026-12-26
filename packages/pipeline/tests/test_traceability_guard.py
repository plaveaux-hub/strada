"""A signal whose excerpt is not a quote of its passage is dropped (13 Dec 2026): in runs 41-42, 7 of 45
signals quoted catalogue definitions instead of the document."""
from core.pipeline.signal_service import excerpt_in_source, keep_traceable

PASSAGE = ("Le COMEX a confié au CDO la préparation d’un cadre de gouvernance des données industrielles, "
           "à présenter en mars 2023.\nAucune règle de qualité n’est formalisée.")


def test_a_quote_of_the_passage_is_kept_despite_case_spacing_quotes_and_ellipsis():
    assert excerpt_in_source("le COMEX a confié au CDO   la préparation d'un cadre de gouvernance", PASSAGE)
    assert excerpt_in_source("Le COMEX a confié au CDO… à présenter en mars 2023.", PASSAGE)
    assert excerpt_in_source("“Aucune règle de qualité n’est formalisée.”", PASSAGE)


def test_text_not_in_the_passage_is_not_a_quote():
    assert not excerpt_in_source("Manages the enterprise knowledge layer: data standards, semantic models", PASSAGE)
    assert not excerpt_in_source("The COMEX entrusted the CDO with a governance framework", PASSAGE)   # a translation
    assert not excerpt_in_source("Le COMEX a confié au CDO... enables AI applications in refineries", PASSAGE)
    assert not excerpt_in_source("", PASSAGE) and not excerpt_in_source("COMEX", PASSAGE)                 # too short


def test_only_traceable_signals_are_kept():
    signals = [{"raw_excerpt": "Aucune règle de qualité n’est formalisée", "proposed_name": "Data Quality"},
               {"raw_excerpt": "compliance with regulations like GDPR and CSRD", "proposed_name": "Compliance"},
               {"proposed_name": "No excerpt"}, "not a dict"]
    assert [s["proposed_name"] for s in keep_traceable(signals, PASSAGE)] == ["Data Quality"]
    assert keep_traceable(None, PASSAGE) == []


def test_a_cut_answer_keeps_its_complete_signals():
    """16 Dec 2026: an answer cut inside a nested object lost all its signals ("Unterminated string")."""
    import json
    from core.ai_json import complete_objects
    whole = json.dumps([{"action_type": "enrich", "meta": {"a": 1}}, {"action_type": "create", "meta": {"b": 2}}],
                       indent=2)
    cut = whole[:whole.rindex('"b"') + 4]
    assert [o["action_type"] for o in complete_objects(cut)] == ["enrich"]
    assert len(complete_objects(whole)) == 2 and complete_objects("no json") == []

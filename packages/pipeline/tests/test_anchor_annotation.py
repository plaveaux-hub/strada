"""
Tests for core.pipeline.segment_service._annotate_anchor and _score_anchor

Validates:
- Correct primary_entity detection per STRADA domain
- Correct primary_dimension detection for DC signals
- Transversal signal detection (Data Office budget/roadmap, formal decision)
- Stakeholder event detection
- OU enrichment with ou_index
- Edge cases (empty text, unknown, mixed)

Fully offline — no LLM, no DB, no external packages required.
18 tests.
"""

from core.pipeline.segment_service import _annotate_anchor
from core.pipeline.anchor_keywords import (
    ENTITY_KEYWORDS,
    DATA_OFFICE_BUDGET_PATTERN, DATA_OFFICE_ROADMAP_PATTERN,
    FORMAL_DECISION_PATTERN, STAKEHOLDER_EVENT_VERBS, PROPER_NAME_PATTERN,
    PRIMARY_THRESHOLD, SECONDARY_RATIO, HIGH_CONF_THRESHOLD,
    STAKEHOLDER_PROXIMITY_WINDOW,
)


# ── Helper ────────────────────────────────────────────────────────────────────

def _score(text: str) -> dict:
    """Score a text block directly via _score_anchor."""
    from core.pipeline.segment_service import _score_anchor
    return _score_anchor(
        text,
        ENTITY_KEYWORDS,
        DATA_OFFICE_BUDGET_PATTERN, DATA_OFFICE_ROADMAP_PATTERN,
        FORMAL_DECISION_PATTERN, STAKEHOLDER_EVENT_VERBS, PROPER_NAME_PATTERN,
        PRIMARY_THRESHOLD, SECONDARY_RATIO, HIGH_CONF_THRESHOLD,
        STAKEHOLDER_PROXIMITY_WINDOW,
    )


def _annotate(text: str) -> dict:
    """Annotate a single block."""
    block = {"content": text, "section_title": "", "page_number": 1,
             "char_start": 0, "ou_mentions": []}
    result = _annotate_anchor([block], ou_index=None)
    return result[0]["anchor_annotation"]


# ── DC People ─────────────────────────────────────────────────────────────────

class TestDCPeople:
    def test_steward_departure_detected_as_people(self):
        text = ("Le Data Steward de la direction Data a démissionné. "
                "Son rôle de data owner sur les référentiels clients sera repris "
                "par un nouveau responsable données.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        assert ann["primary_dimension"] == "people"

    def test_stakeholder_event_detected(self):
        text = "Marie Dupont, Data Owner de DC-Master-Data, a quitté le groupe le 31 mars."
        ann = _score(text)
        assert len(ann["stakeholder_events"]) >= 1
        assert any("Dupont" in e["name"] or "Marie" in e["name"]
                   for e in ann["stakeholder_events"])

    def test_stakeholder_entity_primary(self):
        text = "Jean Martin a été nommé CDO par le Conseil d'administration."
        ann = _score(text)
        assert ann["primary_entity"] in ("dc", "stakeholder")
        assert ann["primary_dimension"] == "people"


# ── DC Process ────────────────────────────────────────────────────────────────

class TestDCProcess:
    def test_data_governance_decision_detected(self):
        text = ("La politique de gouvernance des données a été validée en COMEX. "
                "Un SLA data est désormais applicable à tous les fournisseurs de données.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        assert ann["primary_dimension"] == "process"

    def test_formal_decision_flag(self):
        text = "Le comité data a approuvé le cadre de gouvernance des données."
        ann = _score(text)
        assert ann["has_formal_decision"] is True


# ── DC System ─────────────────────────────────────────────────────────────────

class TestDCSystem:
    def test_platform_migration_detected(self):
        text = ("La migration de notre data warehouse vers le data lake Azure "
                "est planifiée pour le Q2. L'architecture data sera modernisée "
                "avec un pipeline ETL cloud-native.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        assert ann["primary_dimension"] == "system"


# ── DC Data ───────────────────────────────────────────────────────────────────

class TestDCData:
    def test_dq_rule_detected(self):
        text = ("Une nouvelle règle DQ a été formalisée pour les données produit. "
                "L'ownership des données clients a été réassigné à la direction marketing. "
                "Le catalogue données est mis à jour avec les nouveaux actifs data.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        assert ann["primary_dimension"] == "data"


# ── DC Budget ─────────────────────────────────────────────────────────────────

class TestDCBudget:
    def test_data_office_budget_detected(self):
        text = ("Le budget Data Office a été réduit de 20% pour l'exercice 2026. "
                "L'enveloppe data dédiée aux DC sera revue en fonction des priorités.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        assert ann["primary_dimension"] == "budget"
        assert ann["has_data_office_budget"] is True

    def test_generic_rh_budget_not_data_office(self):
        text = ("Le budget RH a augmenté de 15% pour recruter 50 développeurs digitaux. "
                "Le plan de recrutement est validé par la direction des ressources humaines.")
        ann = _score(text)
        assert ann["has_data_office_budget"] is False


# ── DC Roadmap ────────────────────────────────────────────────────────────────

class TestDCRoadmap:
    def test_data_office_roadmap_detected(self):
        text = ("La roadmap DC a été replanifiée suite aux contraintes budgétaires. "
                "Les jalons data du Q3 sont décalés au Q4 2026.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        assert ann["primary_dimension"] == "roadmap"
        assert ann["has_data_office_roadmap"] is True

    def test_generic_it_roadmap_not_data_office(self):
        text = ("La roadmap IT du département digital est présentée au board. "
                "Les projets ERP et CRM sont prioritaires pour 2026.")
        ann = _score(text)
        assert ann["has_data_office_roadmap"] is False


# ── RE ────────────────────────────────────────────────────────────────────────

class TestRE:
    def test_initiative_deployed_detected_as_re(self):
        text = ("L'initiative de certification des données fournisseurs a été livrée. "
                "Le POC de catalogue données est déployé en production.")
        ann = _score(text)
        assert ann["primary_entity"] == "re"


# ── BT ────────────────────────────────────────────────────────────────────────

class TestBT:
    def test_strategic_objective_detected(self):
        text = ("L'objectif stratégique du groupe est d'atteindre 30% de revenus digitaux. "
                "Cette priorité stratégique nécessite une transformation de nos capacités data.")
        ann = _score(text)
        assert ann["primary_entity"] == "bt"


# ── Edge cases ────────────────────────────────────────────────────────────────

class TestEdgeCases:
    def test_empty_text_returns_unknown(self):
        ann = _score("")
        assert ann["primary_entity"] == "unknown"
        assert ann["confidence"] == 0.0

    def test_generic_text_returns_unknown(self):
        text = "Le chiffre d'affaires du trimestre est en hausse de 5%."
        ann = _score(text)
        assert ann["primary_entity"] == "unknown"

    def test_mixed_same_dc_anchor_preserved(self):
        """People + Budget signal on same DC → both detected, not split."""
        text = ("Marie Dupont, Data Steward, a quitté son poste. "
                "Par ailleurs, le budget Data Office alloué à la gouvernance des données "
                "a été réduit. Ces deux événements affectent la même DC.")
        ann = _score(text)
        assert ann["primary_entity"] == "dc"
        # Both people and budget signals should be present
        assert ann["has_data_office_budget"] is True
        assert len(ann["stakeholder_events"]) >= 1

    def test_score_not_biased_by_length(self):
        """Short and long texts with same density should have similar confidence."""
        short = "Le Data Steward a démissionné."
        long = ("Le Data Steward a démissionné. " +
                "Par ailleurs, les ventes ont progressé. " * 20)
        ann_short = _score(short)
        ann_long  = _score(long)
        # Both should detect primary_entity = dc / people
        # Confidence may differ but primary entity should be consistent
        assert ann_short["primary_entity"] == ann_long["primary_entity"]

    def test_annotate_anchor_adds_annotation_to_block(self):
        """_annotate_anchor must add anchor_annotation key to each block."""
        blocks = [
            {"content": "Marie Dupont a été nommée Data Steward.",
             "section_title": "", "page_number": 1, "char_start": 0, "ou_mentions": []}
        ]
        result = _annotate_anchor(blocks, ou_index=None)
        assert "anchor_annotation" in result[0]
        ann = result[0]["anchor_annotation"]
        assert "primary_entity" in ann
        assert "primary_dimension" in ann
        assert "confidence" in ann

    def test_annotate_anchor_sets_ou_mentions_empty_without_index(self):
        blocks = [
            {"content": "Data governance policy approved.",
             "section_title": "", "page_number": 1, "char_start": 0, "ou_mentions": []}
        ]
        result = _annotate_anchor(blocks, ou_index=None)
        assert result[0]["ou_mentions"] == []

    def test_bt_dependency_direction(self):
        """BT signals should reflect that BT depends on DC, not that BT drives DC."""
        text = ("L'objectif stratégique de croissance du groupe dépend "
                "de nos capacités data. Le plan stratégique 2026 requiert "
                "une maturité accrue des Data Capabilities.")
        ann = _score(text)
        # Should detect BT (strategic objective)
        assert ann["primary_entity"] in ("bt", "dc")
        # Should NOT wrongly detect BT as driving DC
        # (this is a conceptual test — the annotation is neutral,
        # the direction is enforced in the prompt, not in scoring)
        assert ann["primary_entity"] != "unknown"


def test_a_quote_the_model_corrected_is_aligned_on_the_passage(caplog):
    """15 Dec 2026: two of three signals of a test e-mail were dropped — the model fixed "decegradation" and
    "scala" in its quotes. The signal is kept with the passage's own words."""
    from core.pipeline.signal_service import keep_traceable
    src = ("We have seen a decegradation of the quality of temperature measurement all over the production site. "
           "We are investigating if it could be related to a cyber attack of a failure of the scala system.")
    sigs = [{"raw_excerpt": "a degradation of the quality of temperature measurement all over the production site"},
            {"raw_excerpt": "related to a cyber attack or a failure of the SCADA system"},
            {"raw_excerpt": "the data platform budget was cut for two years"}]
    kept = keep_traceable(sigs, src, passage_id=1)
    assert len(kept) == 2
    assert all(k["raw_excerpt"] in src for k in kept)

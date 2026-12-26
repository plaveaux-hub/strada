"""
Tests for core.pipeline.anchor_keywords

Validates that patterns and vocabularies are correctly scoped:
- Budget/Roadmap patterns match Data Office terms but NOT generic business terms
- STAKEHOLDER_EVENT_VERBS catches RH events
- PROPER_NAME_PATTERN catches person names but not acronyms
- ENTITY_KEYWORDS contains expected terms per dimension

Fully offline — no API, no DB, no external packages.
8 tests.
"""

from core.pipeline.anchor_keywords import (
    ENTITY_KEYWORDS,
    DATA_OFFICE_BUDGET_PATTERN,
    DATA_OFFICE_ROADMAP_PATTERN,
    FORMAL_DECISION_PATTERN,
    STAKEHOLDER_EVENT_VERBS,
    PROPER_NAME_PATTERN,
    PRIMARY_THRESHOLD,
    SECONDARY_RATIO,
    HIGH_CONF_THRESHOLD,
)


class TestDataOfficeBudgetPattern:
    def test_matches_data_office_budget(self):
        assert DATA_OFFICE_BUDGET_PATTERN.search("Le budget Data Office a été réduit de 20%.")
        assert DATA_OFFICE_BUDGET_PATTERN.search("Le budget data pour les DC est approuvé.")
        assert DATA_OFFICE_BUDGET_PATTERN.search("DC funding has been confirmed for Q2.")

    def test_does_not_match_generic_budget(self):
        # Generic business budget without Data Office context
        assert not DATA_OFFICE_BUDGET_PATTERN.search("Le budget RH est de 2 millions d'euros.")
        assert not DATA_OFFICE_BUDGET_PATTERN.search("The marketing budget has been cut by 15%.")
        assert not DATA_OFFICE_BUDGET_PATTERN.search("Le budget de recrutement des développeurs est validé.")


class TestDataOfficeRoadmapPattern:
    def test_matches_data_office_roadmap(self):
        assert DATA_OFFICE_ROADMAP_PATTERN.search("La roadmap DC a été replanifiée pour le Q3.")
        assert DATA_OFFICE_ROADMAP_PATTERN.search("Le roadmap data office est revu trimestriellement.")
        assert DATA_OFFICE_ROADMAP_PATTERN.search("The DC roadmap milestones have been pushed back.")

    def test_does_not_match_generic_roadmap(self):
        # Generic IT/business roadmap without DC context
        assert not DATA_OFFICE_ROADMAP_PATTERN.search("La roadmap IT du département digital est validée.")
        assert not DATA_OFFICE_ROADMAP_PATTERN.search("The product roadmap for 2026 has been published.")
        assert not DATA_OFFICE_ROADMAP_PATTERN.search("Notre roadmap commerciale est ambitieuse.")


class TestFormalDecisionPattern:
    def test_matches_comex_decision(self):
        assert FORMAL_DECISION_PATTERN.search("La décision a été validée en COMEX.")
        assert FORMAL_DECISION_PATTERN.search("The board approved the data governance policy.")
        assert FORMAL_DECISION_PATTERN.search("Le plan a été approuvé par le Conseil d'administration.")

    def test_matches_generic_formal_verbs(self):
        assert FORMAL_DECISION_PATTERN.search("Le budget a été signé par le directeur.")
        assert FORMAL_DECISION_PATTERN.search("The steering committee endorsed the initiative.")


class TestStakeholderEventVerbs:
    def test_matches_fr_rh_events(self):
        assert STAKEHOLDER_EVENT_VERBS.search("Marie Dupont a été nommée Data Steward.")
        assert STAKEHOLDER_EVENT_VERBS.search("Jean Martin a démissionné de son poste.")
        assert STAKEHOLDER_EVENT_VERBS.search("Sophie Leroy a été promue Data Owner.")

    def test_matches_en_rh_events(self):
        assert STAKEHOLDER_EVENT_VERBS.search("John Smith was appointed as CDO.")
        assert STAKEHOLDER_EVENT_VERBS.search("Alice Johnson resigned from her data governance role.")
        assert STAKEHOLDER_EVENT_VERBS.search("Bob Williams was promoted to Data Lead.")

    def test_does_not_match_non_rh_text(self):
        # These should not trigger as stakeholder events
        assert not STAKEHOLDER_EVENT_VERBS.search("The data quality score improved significantly.")
        assert not STAKEHOLDER_EVENT_VERBS.search("Le budget a augmenté de 10%.")


class TestProperNamePattern:
    def test_matches_person_names(self):
        assert PROPER_NAME_PATTERN.search("Marie Dupont a quitté son poste.")
        assert PROPER_NAME_PATTERN.search("Jean-Pierre Martin est le nouveau CDO.")
        assert PROPER_NAME_PATTERN.search("Alice Johnson was appointed data steward.")

    def test_does_not_match_all_caps_acronyms(self):
        # Acronyms like "COMEX", "CDO", "ERP" should not match (they're not two-token names)
        assert not PROPER_NAME_PATTERN.search("COMEX a validé la décision.")

    def test_does_not_match_single_word(self):
        assert not PROPER_NAME_PATTERN.search("Marie a été nommée.")


class TestEntityKeywordsStructure:
    def test_all_required_categories_present(self):
        required = {"dc_people", "dc_process", "dc_system", "dc_data",
                    "dc_budget", "dc_roadmap", "re", "bp", "cc", "bt"}
        assert required.issubset(set(ENTITY_KEYWORDS.keys()))

    def test_dc_people_contains_core_terms(self):
        fr = ENTITY_KEYWORDS["dc_people"]["fr"]
        en = ENTITY_KEYWORDS["dc_people"]["en"]
        assert "steward" in fr or "steward" in en
        assert "data owner" in fr or "data owner" in en
        assert "accountability" in fr or "accountability" in en

    def test_dc_budget_scoped_to_data_office(self):
        fr = ENTITY_KEYWORDS["dc_budget"]["fr"]
        en = ENTITY_KEYWORDS["dc_budget"]["en"]
        # Must contain "data" context — not generic budget terms alone
        assert any("data" in term or "dc" in term.lower()
                   for term in (fr | en))
        # Must NOT contain generic RH budget terms
        assert "budget rh" not in fr
        assert "hr budget" not in en

    def test_dc_roadmap_scoped_to_data_office(self):
        fr = ENTITY_KEYWORDS["dc_roadmap"]["fr"]
        en = ENTITY_KEYWORDS["dc_roadmap"]["en"]
        # Must reference DC or data office context
        assert any("data" in term or "dc" in term.lower()
                   for term in (fr | en))
        # Must NOT match generic IT roadmap
        assert "roadmap it" not in fr
        assert "product roadmap" not in en

    def test_bt_expresses_dependency_direction(self):
        """BT vocab must NOT suggest BT drives DC — only that BT depends on DC."""
        fr = ENTITY_KEYWORDS["bt"]["fr"]
        en = ENTITY_KEYWORDS["bt"]["en"]
        # These terms should be in BT (strategic objectives)
        assert "objectif stratégique" in fr or "strategic objective" in en
        # These terms should NOT be in BT (they describe the DC→BT direction incorrectly)
        assert "pilote les dc" not in fr
        assert "drives dc" not in en

    def test_constants_are_reasonable(self):
        assert 0.0 < PRIMARY_THRESHOLD < 0.20
        assert 0.3 < SECONDARY_RATIO < 0.8
        assert 0.1 < HIGH_CONF_THRESHOLD < 0.6

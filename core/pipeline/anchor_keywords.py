"""
anchor_keywords.py — STRADA vocabularies for signal anchor annotation.

Used by segment_service._annotate_anchor() to determine the main STRADA
entity of each text block, without any LLM call.

Covers the 6 DC anchoring dimensions + 4 non-DC entities + transversal signals:

    DC dimensions   : people | process | system | data | budget | roadmap
    Non-DC entities : re | bp | cc | bt
    Special entity  : stakeholder (detected via proper-noun + HR-verb pattern)
    Transversal     : Data Office budget | Data Office roadmap | formal decision

The STRADA dependency direction is ascending:
    DC ← depends on ← BP ← depends on ← CC ← depends on ← BT
    A signal on a DC has an ascending impact on the BTs that depend on it.

Multilingual: FR + EN (priority). DE and NL extensible via VOCAB-01.
The keyword sets below intentionally contain French terms — they are
matching data for French corpora, not UI strings.

Maintained by the CDO — editable without touching the scoring logic.
v0.44-revised (SPEC-semantic-segmentation v1.1)
"""

import re

# ── Vocabularies per DC dimension and entity ──────────────────────────────────
#
# Structure: ENTITY_KEYWORDS[category] = {"fr": set(), "en": set()}
# DC categories: "dc_people", "dc_process", "dc_system", "dc_data",
#                 "dc_budget", "dc_roadmap"
# Entity categories: "re", "bp", "cc", "bt"

ENTITY_KEYWORDS: dict[str, dict[str, set]] = {

    # ── DC / People ──────────────────────────────────────────────────────────
    # Data roles, accountability, Data Citizenship, HR events on data roles
    "dc_people": {
        "fr": {
            # Named data roles
            "steward", "data steward", "intendant données", "data owner",
            "propriétaire données", "cdo", "chief data officer",
            "data officer", "responsable données", "data manager",
            "data lead", "data architect", "architecte données",
            "data scientist", "data engineer", "data analyst", "analyste données",
            "responsable qualité données", "gestionnaire données",
            # Accountability et RACI
            "accountable", "responsible", "consulted", "informed", "raci",
            "accountability", "responsabilisation",
            # Data Citizenship
            "data citizenship", "citoyenneté données", "data citizen",
            # Structure Data Office
            "équipe data", "bureau data", "data office", "data team",
            "comité de gouvernance", "data council", "squad data",
            "chapter data", "guild data",
            # HR governance of data roles
            "organigramme data", "rattachement data", "hiérarchie data",
            "reporting data", "nomination data", "recrutement data",
            "formation data", "montée en compétences", "data literacy",
            "certification data", "compétences data",
        },
        "en": {
            # Named data roles
            "steward", "data steward", "data owner", "owner",
            "cdo", "chief data officer", "data officer",
            "data manager", "data lead", "data architect",
            "data scientist", "data engineer", "data analyst",
            "data quality manager", "data governance manager",
            # Accountability and RACI
            "accountable", "responsible", "consulted", "informed", "raci",
            "accountability",
            # Data Citizenship
            "data citizenship", "data citizen",
            # Data Office structure
            "data team", "data office", "governance committee",
            "data council", "data squad", "data chapter",
            # Data role HR governance
            "data org chart", "data reporting line",
            "data recruitment", "data training", "data literacy",
            "data certification", "data skills", "upskilling",
        },
    },

    # ── DC / Process ─────────────────────────────────────────────────────────
    # Data governance, procedures, SLAs, compliance, formal data decisions
    # NB: generic decisions (COMEX) without data context are transversal
    "dc_process": {
        "fr": {
            # Data governance
            "gouvernance données", "gouvernance data", "politique données",
            "politique data", "cadre gouvernance", "framework gouvernance",
            "charte données", "charte data", "directive données",
            "règlement données", "norme données",
            # Data committees and cycles
            "comité data", "comité de données", "comité gouvernance données",
            "revue data", "cycle data", "revue qualité données",
            "revue mensuelle data", "revue trimestrielle data",
            # Data procedures and SLAs
            "procédure données", "procédure data", "sla données", "sla data",
            "engagement service données", "contrat service données",
            # Data compliance
            "conformité données", "conformité data", "audit données",
            "audit data", "contrôle qualité données",
            # Data lifecycle
            "cycle de vie données", "politique rétention", "archivage données",
        },
        "en": {
            # Data governance
            "data governance", "data policy", "governance framework",
            "data charter", "data directive", "data regulation",
            # Data committees and cycles
            "data committee", "data council meeting", "data review",
            "data cycle", "data quality review",
            "monthly data review", "quarterly data review",
            # Data procedures and SLA
            "data procedure", "data sla", "data service level",
            "data service agreement",
            # Data compliance
            "data compliance", "data audit", "data quality control",
            # Data lifecycle
            "data lifecycle", "retention policy", "data archiving",
        },
    },

    # ── DC / System ──────────────────────────────────────────────────────────
    # Data platforms, architecture, tools, migrations, integrations
    "dc_system": {
        "fr": {
            # Plateformes data
            "plateforme data", "plateforme données", "data lake", "data warehouse",
            "lakehouse", "data mesh", "data fabric", "data hub",
            "entrepôt données", "lac données",
            # Architecture data
            "architecture data", "architecture données",
            "architecture plateforme données", "urbanisme données",
            # Data integrations and flows
            "intégration données", "connecteur données", "pipeline données",
            "pipeline data", "flux données", "api données",
            "ingestion données", "orchestration données",
            # Specific data tools
            "outil data", "outil données", "solution data", "etl données",
            "elt données", "catalogue données", "outil qualité données",
            # Technical data events
            "migration données", "migration data", "migration plateforme",
            "décommissionnement données", "arrêt outil data",
            "déploiement plateforme data", "mise en production données",
        },
        "en": {
            # Data platforms
            "data platform", "data lake", "data warehouse",
            "lakehouse", "data mesh", "data fabric", "data hub",
            # Data architecture
            "data architecture", "platform architecture",
            # Data integrations and flows
            "data integration", "data connector", "data pipeline",
            "data flow", "data api", "data ingestion", "data orchestration",
            # Data tools
            "data tool", "data solution", "data etl", "data elt",
            "data catalog", "data quality tool",
            # Technical data events
            "data migration", "platform migration", "data decommission",
            "data tool shutdown", "data platform deployment",
            "data production release",
        },
    },

    # ── DC / Data ────────────────────────────────────────────────────────────
    # Data assets, quality, ownership, models, rules, lineage
    "dc_data": {
        "fr": {
            # Actifs data
            "actif data", "actif données", "asset données", "dataset",
            "jeu de données", "données maîtres", "master data",
            "données de référence", "données référentielles",
            "référentiel", "mdm", "catalogue données",
            # Data quality
            "qualité données", "qualité data", "dq", "règle qualité",
            "règle dq", "contrôle qualité données", "indicateur qualité données",
            "taux qualité", "score qualité", "criticité données",
            # Ownership et gouvernance des actifs
            "ownership données", "propriété données", "data ownership",
            "stewardship données", "intendance données",
            # Modelling and structure
            "modèle données", "modélisation données", "schéma données",
            "entité données", "dictionnaire données", "data dictionary",
            "métadonnées", "metadata",
            # Lineage and traceability
            "lineage données", "lignage données", "traçabilité données",
            "impact données", "dépendance données",
            # Classification and access
            "classification données", "sensibilité données",
            "confidentialité données", "données personnelles",
            "anonymisation", "pseudonymisation", "chiffrement données",
            # Asset compliance
            "rgpd données", "gdpr données", "consentement données",
        },
        "en": {
            # Data assets
            "data asset", "dataset", "master data", "reference data",
            "mdm", "data catalog",
            # Data quality
            "data quality", "dq", "quality rule", "dq rule",
            "data quality control", "quality score", "data criticality",
            # Ownership and asset governance
            "data ownership", "data stewardship",
            # Modelling and structure
            "data model", "data modelling", "data schema",
            "data entity", "data dictionary", "metadata",
            # Lineage and traceability
            "data lineage", "data traceability", "data impact",
            "data dependency",
            # Classification and access
            "data classification", "data sensitivity",
            "data confidentiality", "personal data",
            "anonymisation", "pseudonymisation", "data encryption",
            # Asset compliance
            "gdpr", "data consent", "data residency",
        },
    },

    # ── DC / Budget ──────────────────────────────────────────────────────────
    # Operating and evolution budget of the DCs, managed by the Data Office.
    # IMPORTANT: ≠ business project budgets with no DC link.
    "dc_budget": {
        "fr": {
            "budget data", "budget données", "budget data office",
            "budget du data office", "enveloppe data", "enveloppe données",
            "financement data", "financement dc", "financement des dc",
            "financement data office", "coût run dc", "coût fonctionnement dc",
            "coût opérationnel data", "investissement data",
            "capex data", "opex data", "plan financier data",
            "plan financier data office", "ressources financières data",
            "allocation budget data", "dotation data",
        },
        "en": {
            "data budget", "data office budget", "data envelope",
            "dc funding", "dc financing", "data financing",
            "data office funding", "dc run cost", "dc operating cost",
            "data operating cost", "data investment",
            "data capex", "data opex", "data financial plan",
            "data office financial plan", "data financial resources",
            "data budget allocation",
        },
    },

    # ── DC / Roadmap ─────────────────────────────────────────────────────────
    # Implementation and improvement calendar of the DCs, managed by the Data Office.
    # IMPORTANT: ≠ generic IT/business roadmap with no DC link via DC-RE.
    "dc_roadmap": {
        "fr": {
            "roadmap data", "roadmap dc", "roadmap des dc",
            "roadmap data office", "feuille de route data",
            "feuille de route data office", "feuille de route des dc",
            "plan évolution dc", "plan d'évolution des dc",
            "programme data", "programme dc", "jalons data", "jalons dc",
            "calendrier dc", "calendrier data office",
            "replanification dc", "replanification data",
            "prioritisation dc", "priorisation data",
        },
        "en": {
            "data roadmap", "dc roadmap", "data office roadmap",
            "dc evolution plan", "dc improvement plan",
            "data programme", "dc programme", "data milestones", "dc milestones",
            "dc schedule", "data office schedule",
            "dc replanning", "data replanning",
            "dc prioritisation", "data prioritisation",
        },
    },

    # ── Realization (RE) ─────────────────────────────────────────────────────
    # Initiatives, deliverables, concrete tools that implement DCs.
    # DC link via the DC-RE matrix → level-2 transitivity source.
    "re": {
        "fr": {
            "initiative", "livrable", "livré", "livrée", "déployé", "déployée",
            "mise en production", "mise en œuvre", "implémentation",
            "proof of concept", "poc", "pilote", "projet pilote",
            "mvp", "prototype", "solution déployée", "outil livré",
            "programme livré", "release", "go-live",
            "déploiement", "rollout", "lancement",
        },
        "en": {
            "initiative", "deliverable", "delivered", "deployed",
            "in production", "implementation", "rollout",
            "proof of concept", "poc", "pilot", "pilot project",
            "mvp", "prototype", "deployed solution", "delivered tool",
            "delivered programme", "release", "go-live",
            "deployment", "launch",
        },
    },

    # ── Business Process (BP) ────────────────────────────────────────────────
    # Operational processes that consume / feed DCs.
    # DC link via CC→BP→DC → level-3 transitivity.
    "bp": {
        "fr": {
            "processus métier", "processus opérationnel",
            "workflow métier", "flux métier", "flux de travail",
            "procédure opérationnelle", "opérations métier",
            "chaîne de valeur", "value stream",
            "fonctionnement opérationnel", "activité métier",
        },
        "en": {
            "business process", "operational process",
            "business workflow", "business flow", "work stream",
            "operational procedure", "business operations",
            "value chain", "value stream",
            "operational functioning", "business activity",
        },
    },

    # ── Critical Capability (CC) ─────────────────────────────────────────────
    # Organisational capabilities required to reach the BTs.
    # BTs depend on CCs, CCs depend on DCs.
    "cc": {
        "fr": {
            "capacité critique", "capacité organisationnelle",
            "compétence clé", "compétence organisationnelle",
            "capability", "aptitude organisationnelle",
            "capacité stratégique", "compétence stratégique",
        },
        "en": {
            "critical capability", "organisational capability",
            "key competency", "core competency", "capability",
            "organisational aptitude", "strategic capability",
            "strategic competency",
        },
    },

    # ── Business Target (BT) ─────────────────────────────────────────────────
    # Strategic objectives with a dependency on one or more DCs.
    # BTs depend on DCs (via CC→BP→DC) — not the other way round.
    "bt": {
        "fr": {
            "objectif stratégique", "cible stratégique", "objectif groupe",
            "ambition stratégique", "vision stratégique",
            "priorité stratégique", "priorité groupe", "priorité entreprise",
            "plan stratégique", "plan à long terme", "plan à moyen terme",
            "transformation stratégique", "axe stratégique",
        },
        "en": {
            "strategic objective", "strategic target", "group objective",
            "strategic ambition", "strategic vision",
            "strategic priority", "group priority", "corporate priority",
            "strategic plan", "long-term plan", "medium-term plan",
            "strategic transformation", "strategic axis",
        },
    },
}


# ── Regex transversaux (multilingues) ─────────────────────────────────────────

# Budget managed by the Data Office (≠ generic business project budget)
# Terms must be accompanied by "data", "DC" or "Data Office" context
DATA_OFFICE_BUDGET_PATTERN = re.compile(
    r"\b(?:"
    r"budget\s+(?:du\s+)?data(?:\s+office)?|"
    r"budget\s+(?:des\s+)?(?:DC|data\s+capabilities?)|"
    r"enveloppe\s+(?:du\s+)?data(?:\s+office)?|"
    r"financement\s+(?:des\s+)?(?:DC|data(?:\s+capabilities?)?)|"
    r"co[uû]t\s+(?:run|fonctionnement|op[eé]rationnel)\s+(?:des\s+)?(?:DC|data)|"
    r"investissement\s+data(?:\s+office)?|"
    r"(?:CAPEX|OPEX)\s+data(?:\s+office)?|"
    r"plan\s+financier\s+data(?:\s+office)?|"
    r"data(?:\s+office)?\s+budget|"
    r"(?:DC|data\s+capabilities?)\s+funding|"
    r"data\s+(?:CAPEX|OPEX)|"
    r"data\s+(?:financial|investment)\s+plan"
    r")\b",
    re.IGNORECASE,
)

# Roadmap managed by the Data Office (≠ generic IT/business roadmap)
DATA_OFFICE_ROADMAP_PATTERN = re.compile(
    r"\b(?:"
    r"roadmap\s+(?:des\s+)?(?:DC|data(?:\s+capabilities?)?)|"
    r"roadmap\s+(?:du\s+)?data(?:\s+office)?|"
    r"feuille\s+de\s+route\s+(?:des\s+)?(?:DC|data(?:\s+office)?)|"
    r"plan\s+(?:d['''])?[eé]volution\s+(?:des\s+)?(?:DC|data(?:\s+capabilities?)?)|"
    r"jalons?\s+(?:des\s+)?(?:DC|data)|"
    r"programme\s+(?:des\s+)?(?:DC|data(?:\s+office)?)|"
    r"calendrier\s+(?:des\s+)?(?:DC|data(?:\s+office)?)|"
    r"priorit(?:é|isation)\s+(?:des\s+)?(?:DC|data(?:\s+capabilities?)?)|"
    r"(?:DC|data(?:\s+office)?)\s+roadmap|"
    r"(?:DC|data)\s+milestones?|"
    r"(?:DC|data(?:\s+office)?)\s+schedule|"
    r"data\s+programme\s+(?:de\s+)?(?:DC|gouvernance|qualit[eé])"
    r")\b",
    re.IGNORECASE,
)

# Formal decision (transversal — reinforces primary_dimension "process" or "budget"/"roadmap")
FORMAL_DECISION_PATTERN = re.compile(
    r"\b(?:"
    r"d[eé]cid[eé]|d[eé]cision|valid[eé]|approuv[eé]|arbitr[eé]|"
    r"d[eé]lib[eé]r[eé]|adopt[eé]|sign[eé]|entérin[eé]|"
    r"COMEX|CODIR|conseil\s+d[''']administration|"
    r"decided|decision|validated|approved|signed\s+off|endorsed|"
    r"board(?:\s+approved)?|steering\s+committee|"
    r"exec(?:utive)?\s+committee|management\s+committee"
    r")\b",
    re.IGNORECASE,
)

# HR event verbs on data roles (strong People signal triggers)
STAKEHOLDER_EVENT_VERBS = re.compile(
    r"\b(?:"
    r"nomm[eé](?:e)?|nomination|"
    r"d[eé]mission(?:n[eé])?|d[eé]part|quitt[eé]|"
    r"rejoint|recruit[eé]|embauche?|embauch[eé]|"
    r"promu?e?|promotion|"
    r"transf[eé]r[eé]|mut[eé]|mutation|"
    r"absent(?:e)?|absence|arr[eê]t\s+(?:de\s+)?travail|"
    r"remplac[eé]|pris(?:e)?\s+en\s+charge|"
    r"appointed|nomination|resigned|resignation|"
    r"departed|left|quit|joined|"
    r"recruited|hired|onboarded|"
    r"promoted|promotion|"
    r"transferred|rotated|"
    r"absent|on\s+leave|replaced|taking\s+over|took\s+over"
    r")\b",
    re.IGNORECASE,
)

# Proper noun: two consecutive Capitalised tokens (light heuristic)
# Excludes acronyms (2+ consecutive uppercase letters)
PROPER_NAME_PATTERN = re.compile(
    r"\b([A-ZÀÂÄÉÈÊËÎÏÔÙÛÜŸÆŒ][a-zàâäéèêëîïôùûüÿæœ\-]{1,30})"
    r"\s+"
    r"([A-ZÀÂÄÉÈÊËÎÏÔÙÛÜŸÆŒ][a-zàâäéèêëîïôùûüÿæœ\-]{1,30})\b"
)

# ── Constantes de scoring ─────────────────────────────────────────────────────

# Minimum score for an entity to be considered primary
PRIMARY_THRESHOLD = 0.05

# Ratio of the max score for an entity to be considered secondary
SECONDARY_RATIO = 0.50

# Score pour lequel confidence = 1.0
HIGH_CONF_THRESHOLD = 0.30

# Proximity window (tokens) between proper noun and HR verb
STAKEHOLDER_PROXIMITY_WINDOW = 10

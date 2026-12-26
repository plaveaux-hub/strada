from migrations._dialect import pk_col
"""
m011 — Document Type Catalog (v0.16.0)

Creates a managed document_type_catalog table to replace the hard-coded
DOCUMENT_TYPES tuple in core/models.py.

Each row defines a document category with:
  - slug          : machine key used in project_documents.document_type
  - label         : human-readable display name
  - origin        : Internal | Regulatory | External
  - relevance     : 1-3 (★☆☆ to ★★★)
  - description   : short description for tooltip / help text
  - sort_order    : display ordering
  - is_active     : soft-delete / disable without data loss
  - is_system     : True = seeded by STRADA, can be edited but not deleted
  - tenant_id     : multi-tenant isolation (default "default")

Seeds the 20 categories defined in the STRADA Document Taxonomy.
Existing documents using old slugs are remapped to the nearest new slug.
"""

from sqlalchemy import text

# ── 20 canonical document categories ────────────────────────────────────────
SEED_TYPES = [
    # slug, label, origin, relevance, sort_order, description
    ("annual_report",        "Annual Reports",                    "Internal",   3, 10,
     "Annual company reports: financial statements, strategy, key performance data."),
    ("executive_committee",  "Executive Committee Reports",       "Internal",   3, 20,
     "COMEX / ExCom reports: strategic decisions, priorities, governance."),
    ("strategic_document",   "Strategic Documents",               "Internal",   3, 30,
     "Strategic plans, roadmaps, transformation programmes, and pivot documents."),
    ("financial_statement",  "Financial Statements & Budgets",    "Internal",   3, 40,
     "P&L, balance sheets, budgets, CAPEX trackers, financial forecasts."),
    ("performance_report",   "Performance Reports",               "Internal",   3, 50,
     "Quarterly and monthly performance reports, KPI dashboards, variance analysis."),
    ("project_charter",      "Project Charters & Plans",          "Internal",   3, 60,
     "Project charters, initiation documents, project plans, PMO reports."),
    ("meeting_minutes",      "Meeting Minutes",                   "Internal",   3, 70,
     "Board minutes, committee minutes, steering committee records."),
    ("internal_communication","Internal Communications",          "Internal",   3, 80,
     "Internal emails, memos, alerts, executive announcements."),
    ("operations_document",  "Operations Documents",              "Internal",   3, 90,
     "Operating models, process maps, value chain descriptions, SOP documents."),
    ("it_architecture",      "IT Architecture & Systems",         "Internal",   3, 100,
     "IT architecture diagrams, system cartography, application portfolios."),
    ("data_governance",      "Data Governance & Analytics",       "Internal",   3, 110,
     "Data governance frameworks, data management policies, analytics platforms."),
    ("audit_report",         "Audit & Compliance Reports",        "Internal",   3, 120,
     "Internal and external audit reports, compliance assessments, control reviews."),
    ("incident_report",      "Incident & Accident Reports",       "Internal",   3, 130,
     "HSE incidents, IT incidents, near-miss reports, root cause analyses."),
    ("hr_document",          "Human Resources Documents",         "Internal",   2, 140,
     "GPEC plans, recruitment plans, training strategies, skills assessments."),
    ("ot_industrial",        "OT & Industrial Systems",           "Internal",   2, 150,
     "SCADA architecture, ICS/OT documentation, industrial process systems."),
    ("structured_data",      "Structured Data Files",             "Internal",   2, 160,
     "Excel/CSV data files: trackers, models, datasets requiring specific pipeline treatment."),
    ("technical_standard",   "Technical Standards & Procedures",  "Internal",   2, 170,
     "Technical standards, operating procedures, work instructions, quality manuals."),
    ("contract",             "Contracts & Agreements",            "Internal",   2, 180,
     "Supplier contracts, partnership agreements, SLAs, NDAs."),
    ("regulatory_document",  "Regulatory & Legal Documents",      "Regulatory", 2, 190,
     "Regulatory filings, legal opinions, compliance mandates, permits."),
    ("market_intelligence",  "Market & Competitive Intelligence", "External",   2, 200,
     "Market research, competitor analysis, industry reports, external benchmarks."),
]

# ── Remap old hard-coded slugs → new canonical slugs ────────────────────────
SLUG_REMAP = {
    "strategic_plan":      "strategic_document",
    "governance_charter":  "executive_committee",
    "architecture_document": "it_architecture",
    "process_map":         "operations_document",
    "policy":              "technical_standard",
    "capability_model":    "strategic_document",
    "organization_chart":  "hr_document",
    "kpi_framework":       "performance_report",
    "budget_document":     "financial_statement",
    "meeting_minutes":     "meeting_minutes",    # already a match
    "presentation":        "strategic_document",
    "other":               "strategic_document",
}


def run(engine):
    with engine.connect() as conn:
        # ── Create table ────────────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS document_type_catalog (
                id          {pk_col(engine)},
                tenant_id   TEXT     NOT NULL DEFAULT 'default',
                slug        TEXT     NOT NULL,
                label       TEXT     NOT NULL,
                origin      TEXT     NOT NULL DEFAULT 'Internal',
                relevance   INTEGER  NOT NULL DEFAULT 2,
                description TEXT,
                sort_order  INTEGER  NOT NULL DEFAULT 0,
                is_active   INTEGER  NOT NULL DEFAULT 1,
                is_system   INTEGER  NOT NULL DEFAULT 0,
                created_at  TEXT     NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at  TEXT     NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (tenant_id, slug)
            )
        """))

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_dtc_tenant_active
                ON document_type_catalog (tenant_id, is_active, sort_order)
        """))

        # ── Seed system types (idempotent: INSERT OR IGNORE) ────────────────
        for slug, label, origin, relevance, sort_order, description in SEED_TYPES:
            conn.execute(text("""
                INSERT INTO document_type_catalog
                    (tenant_id, slug, label, origin, relevance,
                     description, sort_order, is_active, is_system)
                VALUES
                    ('default', :slug, :label, :origin, :relevance,
                     :desc, :sort, 1, 1) ON CONFLICT DO NOTHING
            """), {
                "slug": slug, "label": label, "origin": origin,
                "relevance": relevance, "sort": sort_order, "desc": description,
            })

        # ── Remap legacy document_type values in project_documents ──────────
        for old_slug, new_slug in SLUG_REMAP.items():
            if old_slug != new_slug:
                conn.execute(text("""
                    UPDATE project_documents
                    SET    document_type = :new_slug
                    WHERE  document_type = :old_slug
                """), {"old_slug": old_slug, "new_slug": new_slug})

        conn.commit()

    return f"Created document_type_catalog, seeded {len(SEED_TYPES)} types, remapped legacy slugs"

"""
m027 — App settings seed for v0.20 governance defaults.

No schema change. Seeds AppSettings with two new keys:
    governance.default_model  = "centralized"
    dc_dashboard.enabled      = "1"

Both are upserted (INSERT OR IGNORE) — safe to re-run.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    seeds = [
        ("governance.default_model", "centralized",
         "general", "Default governance model for new projects (centralized/federated/hybrid)"),
        ("dc_dashboard.enabled", "1",
         "features", "Enable DC State Dashboard (v0.20)"),
        ("dc_dashboard.do_cycle_visible", "1",
         "features", "Show DO Cycle progress bar on DC dashboard"),
        ("glossary.grounding_enabled_default", "1",
         "features", "Enable glossary grounding in AI analysis runs by default"),
    ]

    inserted = []
    with engine.connect() as conn:
        for key, value, category, description in seeds:
            result = conn.execute(
                text("""
                    INSERT INTO app_settings
                        (key, tenant_id, value, category, description, updated_at)
                    VALUES
                        (:key, 'default', :value, :category, :description, CURRENT_TIMESTAMP) ON CONFLICT DO NOTHING
                """),
                {"key": key, "value": value, "category": category, "description": description}
            )
            if result.rowcount:
                inserted.append(key)
        conn.commit()

    if inserted:
        return f"seeded {len(inserted)} settings: {', '.join(inserted)}"
    return "settings already present — skipped"

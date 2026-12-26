"""
m055 — DOM Taxonomy upgrade: V2.0 → V2.1

Applies an incremental update of the DOM ontology taxonomy
from dom-v2_0-complete.owl to dom-v2_1-complete.owl.

What this migration does (via load_taxonomy_incremental):
  - ADDs   new DOMNodes present in V2.1 but absent in DB
  - UPDATEs label / definition changes on existing nodes
  - DEPRECATEs nodes absent from V2.1 (prefixes level with 'superseded_',
              preserves signal anchors, flags them with needs_review=True)
  - Leaves all existing Signal / Matrix / GlossaryTerm data intact

Non-destructive and idempotent — safe to run multiple times.
"""

import os
import logging

logger = logging.getLogger("strada.migrations")

OWL_FILENAME = "dom-v2_1-complete.owl"


def _find_owl(engine) -> str | None:
    """
    Resolve the OWL file path relative to the project root.
    Tries several common layouts.
    """
    # The migrations/ dir sits at project root level
    migrations_dir = os.path.dirname(os.path.abspath(__file__))
    project_root   = os.path.dirname(migrations_dir)

    candidates = [
        os.path.join(project_root, "data", OWL_FILENAME),
        os.path.join(project_root, OWL_FILENAME),
    ]

    # Also honour STRADA_DATA_DIR env override
    data_dir_env = os.environ.get("STRADA_DATA_DIR")
    if data_dir_env:
        candidates.insert(0, os.path.join(data_dir_env, OWL_FILENAME))

    for path in candidates:
        if os.path.exists(path):
            return path

    return None


def run(engine) -> str:
    messages: list[str] = []

    # ── 1. Locate OWL file ────────────────────────────────────────────────────
    owl_path = _find_owl(engine)
    if not owl_path:
        msg = (
            f"m055: OWL file '{OWL_FILENAME}' not found — "
            "copy it to data/ and re-run migrations."
        )
        logger.warning(msg)
        return msg

    logger.info("m055: OWL file found at %s", owl_path)

    # ── 2. Check whether taxonomy is already loaded ───────────────────────────
    from sqlalchemy import text
    with engine.connect() as conn:
        node_count = conn.execute(text("SELECT COUNT(*) FROM dom_nodes")).scalar()

    if node_count == 0:
        # Fresh install — run the full initial loader instead
        logger.info("m055: dom_nodes is empty — running full load_taxonomy()")
        from sqlalchemy.orm import Session
        from core.taxonomy import load_taxonomy

        with Session(engine) as session:
            loaded = load_taxonomy(session, owl_path)
            session.commit()

        msg = f"m055: fresh install — loaded {loaded} DOM nodes from {OWL_FILENAME}"
        logger.info(msg)
        return msg

    # ── 3. Incremental update ─────────────────────────────────────────────────
    logger.info("m055: %d existing dom_nodes — running incremental update", node_count)
    from sqlalchemy.orm import Session
    from core.taxonomy import load_taxonomy_incremental

    with Session(engine) as session:
        result = load_taxonomy_incremental(session, owl_path)
        session.commit()

    added      = result.get("added", 0)
    updated    = result.get("updated", 0)
    deprecated = result.get("deprecated", 0)
    flagged    = result.get("signals_flagged", 0)
    owl_total  = result.get("total_owl_nodes", "?")

    messages.append(f"owl_nodes={owl_total}")
    messages.append(f"added={added}")
    messages.append(f"updated={updated}")
    messages.append(f"deprecated={deprecated}")

    if flagged:
        messages.append(f"signals_flagged={flagged} (review anchoring)")
        logger.warning(
            "m055: %d signal(s) anchored to deprecated nodes — "
            "review them in the analyst workspace.",
            flagged,
        )

    summary = "m055: DOM taxonomy V2.0→V2.1 — " + ", ".join(messages)
    logger.info(summary)
    return summary

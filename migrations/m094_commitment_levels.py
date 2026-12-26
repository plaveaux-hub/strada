"""
m094_commitment_levels.py
=========================
Leading / On Par / Basic now express the level of commitment wanted by management on a Data
Capability, and nothing else (see IA Markdowns/CONTEXT-commitment-levels.md).

1. dc_state_indicators.commitment_level (leading / on_par / basic / absent, NULL = not set).
2. PPSD indicators: ``current_value`` used to hold an observed level. It becomes the commitment
   status (met / partially_met / not_met / unknown):
     - commitment level = highest ``target_level`` on the BP->DC edges of that capability;
     - status = former observed level compared with it.
   One journal row per converted indicator keeps the former observed level.

3. Seeded glossary terms "Leading (maturity)" ... are renamed "... (commitment level)" and their
   definitions replaced where they still hold the seeded text.

Idempotent: only rows still holding a level word, or a former term name, are converted.
"""
from datetime import datetime

from sqlalchemy import text

from migrations._dialect import add_column

MIGRATION_ID = "m094_commitment_levels"
DEPENDS_ON = ["m093_must_change_password"]

_RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}


def _status(observed, level):
    if level not in _RANK or observed not in _RANK:
        return "unknown"
    gap = _RANK[level] - _RANK[observed]
    if gap <= 0:
        return "met"
    if gap == 1 and observed != "absent":
        return "partially_met"
    return "not_met"


_GLOSSARY = {   # former seeded term -> (new term, {language: (former definition, new definition)})
    "Leading (maturity)": ("Leading (commitment level)", {
        "en": ("Highest PPSD maturity level. The capability dimension is industry-leading, proactive, and continuously optimised. Serves as a reference for other organisations.",
               "Highest level of commitment on a Data Capability wanted by management: the organisation commits to being a reference on this capability dimension."),
        "fr": ("Niveau de maturité PPSD le plus élevé. La dimension est de référence et continuellement optimisée.",
               "Niveau d'engagement le plus élevé voulu par le management sur une Data Capability : l'organisation s'engage à être une référence sur cette dimension.")}),
    "On par (maturity)": ("On Par (commitment level)", {
        "en": ("PPSD maturity level 3/4. The capability dimension meets industry standards and is consistently applied across the organisation.",
               "Level of commitment on a Data Capability wanted by management: the organisation commits to meeting the standards of its market on this capability dimension, consistently."),
        "fr": ("Niveau de maturité PPSD 3/4. La dimension respecte les standards du marché.",
               "Niveau d'engagement voulu par le management sur une Data Capability : l'organisation s'engage à tenir les standards de son marché sur cette dimension, de façon constante.")}),
    "Basic (maturity)": ("Basic (commitment level)", {
        "en": ("PPSD maturity level 2/4. The capability dimension exists but is inconsistent, ad-hoc, or partially implemented.",
               "Lowest level of commitment on a Data Capability wanted by management: the organisation commits to the essentials on this capability dimension, and no more."),
        "fr": ("Niveau de maturité PPSD 2/4. La dimension existe mais est incohérente ou partiellement implémentée.",
               "Niveau d'engagement minimal voulu par le management sur une Data Capability : l'organisation s'engage sur l'essentiel de cette dimension, sans plus.")}),
    "Absent (maturity)": ("Absent (commitment level)", {
        "en": ("Lowest PPSD maturity level. The capability dimension does not exist or has not been addressed by the organisation.",
               "No commitment: management does not commit the organisation on this capability dimension."),
        "fr": ("Niveau de maturité PPSD le plus bas. La dimension n'existe pas ou n'a pas été adressée.",
               "Aucun engagement : le management n'engage pas l'organisation sur cette dimension.")}),
}


def _convert_glossary(conn, done: list) -> None:
    from migrations._dialect import table_names
    if not {"glossary_terms", "glossary_definitions"} <= table_names(conn):
        return
    renamed = 0
    for old, (new, defs) in _GLOSSARY.items():
        ids = [r[0] for r in conn.execute(text("SELECT id FROM glossary_terms WHERE term = :t"), {"t": old})]
        for term_id in ids:
            conn.execute(text("UPDATE glossary_terms SET term = :n, term_type = 'commitment_level' WHERE id = :id"),
                         {"n": new, "id": term_id})
            for lang, (former, replacement) in defs.items():
                conn.execute(text("UPDATE glossary_definitions SET definition = :r WHERE term_id = :id "
                                  "AND language = :l AND definition = :f"),
                             {"r": replacement, "id": term_id, "l": lang, "f": former})
            renamed += 1
    if renamed:
        done.append(f"{renamed} glossary term(s) renamed to commitment levels")


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if add_column(conn, "dc_state_indicators", "commitment_level", "VARCHAR(20)"):
            done.append("dc_state_indicators.commitment_level")
        _convert_glossary(conn, done)

        rows = conn.execute(text(
            "SELECT id, project_id, dc_anchor_id, ppsd_sub, current_value FROM dc_state_indicators "
            "WHERE dimension = 'ppsd' AND current_value IN ('leading', 'on_par', 'basic', 'absent')"
        )).fetchall()
        if not rows:
            return {"migration": MIGRATION_ID, "done": done}

        targets: dict = {}
        for pid, dc_id, level in conn.execute(text(
            "SELECT project_id, target_id, target_level FROM project_edges "
            "WHERE matrix_type = 'ICT' AND target_type = 'dom_node' AND target_level IS NOT NULL"
        )):
            if level in _RANK and _RANK[level] > _RANK.get(targets.get((pid, dc_id)), -1):
                targets[(pid, dc_id)] = level

        now = datetime.utcnow()
        for ind_id, pid, dc_id, sub, observed in rows:
            level = targets.get((pid, dc_id))
            status = _status(observed, level)
            conn.execute(text(
                "UPDATE dc_state_indicators SET current_value = :s, commitment_level = :l WHERE id = :id"
            ), {"s": status, "l": level, "id": ind_id})
            version = conn.execute(text(
                "SELECT COALESCE(MAX(version), 0) FROM dc_state_history WHERE project_id = :p "
                "AND dc_anchor_id = :d AND dimension = 'ppsd' AND "
                + ("ppsd_sub = :s" if sub is not None else "ppsd_sub IS NULL")
            ), {"p": pid, "d": dc_id, "s": sub}).scalar() or 0
            conn.execute(text(
                "INSERT INTO dc_state_history (project_id, dc_anchor_id, dimension, ppsd_sub, version, "
                "previous_value, new_value, change_reason, changed_by, changed_at, tenant_id) "
                "VALUES (:p, :d, 'ppsd', :s, :v, :prev, :new, :why, 'migration m094', :ts, 'default')"
            ), {"p": pid, "d": dc_id, "s": sub, "v": version + 1, "prev": observed, "new": status, "ts": now,
                "why": (f"Levels now express the commitment wanted by management. Former observed level "
                        f"'{observed}' compared with commitment level '{level or 'not set'}'.")})
        done.append(f"{len(rows)} PPSD indicator(s) converted to commitment status")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run

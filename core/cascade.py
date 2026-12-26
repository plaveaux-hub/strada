"""
core/cascade.py — delete rows together with whatever references them, driven by the database's own
foreign keys.

Hand-written cascades (the list of child tables to clear before a delete) go stale each time a
migration adds a table that points at an existing one: the delete then fails with
"FOREIGN KEY constraint failed" (document delete-all, 25 November 2026: signals were referenced by
decision cases, causal nodes, calibration logs and golden signals that the list did not know).

``delete_rows`` reads the foreign keys from the live schema (SQLite and PostgreSQL alike), so a new
table is handled the day it is created:
  - a nullable reference is set to NULL (the referencing row survives, it just loses the link);
  - a NOT NULL reference, or one declared ON DELETE CASCADE, means the referencing row cannot exist
    without its parent: it is deleted, recursively, with the same rules.

``delete_object`` does the same for a loaded ORM object. Use it instead of ``db.delete`` for any table that
others reference: the ORM only knows the relationships it was told about, and the delete then fails for the
rows that have one of the others (a run whose score had been applied, 24 December 2026).
The caller commits.
"""
from __future__ import annotations

import logging
from collections import defaultdict

from sqlalchemy import bindparam, inspect, text
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.cascade")

_CHUNK = 500   # SQLite caps bound parameters per statement


class ForeignKeyMap:
    """Who references whom, read once from the live schema."""

    def __init__(self, db: Session):
        # the session's own connection: a separate one would not see this transaction's work,
        # and with a shared pool its release would roll that work back
        insp = inspect(db.connection())
        self.children = defaultdict(list)   # parent table -> [(child table, child column, nullable, parent column)]
        self.pk = {}
        for table in insp.get_table_names():
            cols = {c["name"]: c for c in insp.get_columns(table)}
            pk_cols = insp.get_pk_constraint(table).get("constrained_columns") or []
            self.pk[table] = pk_cols[0] if len(pk_cols) == 1 else None
            on_delete = {}
            if db.get_bind().dialect.name == "sqlite":     # reflection misses the action of a column-level REFERENCES
                on_delete = {r[3]: r[6] for r in db.execute(text(f'PRAGMA foreign_key_list("{table}")'))}
            for fk in insp.get_foreign_keys(table):
                if len(fk.get("constrained_columns") or []) != 1:
                    continue
                col = fk["constrained_columns"][0]
                parent_col = (fk.get("referred_columns") or ["id"])[0]
                nullable = (bool(cols.get(col, {}).get("nullable", True))
                            and (on_delete.get(col) or (fk.get("options") or {}).get("ondelete") or "").upper()
                            != "CASCADE")
                self.children[fk["referred_table"]].append((table, col, nullable, parent_col))


def _chunks(values):
    values = list(values)
    for i in range(0, len(values), _CHUNK):
        yield values[i:i + _CHUNK]


def _select(db, table, column, wanted, values):
    out = []
    for part in _chunks(values):
        stmt = text(f'SELECT "{wanted}" FROM "{table}" WHERE "{column}" IN :v').bindparams(bindparam("v", expanding=True))
        out.extend(r[0] for r in db.execute(stmt, {"v": part}))
    return out


def delete_rows(db: Session, table: str, ids, fkmap: ForeignKeyMap | None = None, counts: dict | None = None,
                _depth: int = 0) -> dict:
    """Delete ``table`` rows whose primary key is in ``ids``, handling every reference to them.

    Returns {table: rows deleted} (references set to NULL are counted under "<table>.<column> (nulled)").
    """
    ids = [i for i in dict.fromkeys(ids) if i is not None]
    counts = {} if counts is None else counts
    if not ids:
        return counts
    if _depth > 25:
        raise RuntimeError(f"cascade too deep at table {table}")
    fkmap = fkmap or ForeignKeyMap(db)
    pk = fkmap.pk.get(table) or "id"

    for child, col, nullable, parent_col in fkmap.children.get(table, []):
        keys = ids if parent_col == pk else _select(db, table, parent_col, parent_col, ids)
        if not keys:
            continue
        if nullable:
            n = 0
            for part in _chunks(keys):
                stmt = text(f'UPDATE "{child}" SET "{col}" = NULL WHERE "{col}" IN :v').bindparams(
                    bindparam("v", expanding=True))
                n += db.execute(stmt, {"v": part}).rowcount or 0
            if n:
                counts[f"{child}.{col} (nulled)"] = counts.get(f"{child}.{col} (nulled)", 0) + n
            continue
        child_pk = fkmap.pk.get(child)
        if child_pk:
            child_ids = _select(db, child, col, child_pk, keys)
            if child == table:
                child_ids = [c for c in child_ids if c not in set(ids)]
            delete_rows(db, child, child_ids, fkmap, counts, _depth + 1)
        else:
            # No single-column primary key: nothing can reference these rows by key; delete directly.
            n = 0
            for part in _chunks(keys):
                stmt = text(f'DELETE FROM "{child}" WHERE "{col}" IN :v').bindparams(bindparam("v", expanding=True))
                n += db.execute(stmt, {"v": part}).rowcount or 0
            counts[child] = counts.get(child, 0) + n

    n = 0
    for part in _chunks(ids):
        stmt = text(f'DELETE FROM "{table}" WHERE "{pk}" IN :v').bindparams(bindparam("v", expanding=True))
        n += db.execute(stmt, {"v": part}).rowcount or 0
    counts[table] = counts.get(table, 0) + n
    return counts


def delete_object(db: Session, obj) -> dict:
    """Delete a loaded ORM object with every reference to it (see delete_rows). The caller commits."""
    table, ident = obj.__tablename__, inspect(obj).identity[0]
    db.flush()
    db.expunge(obj)
    if "fk_map" not in db.info:          # read once per session: the schema only changes at start-up
        db.info["fk_map"] = ForeignKeyMap(db)
    counts = delete_rows(db, table, [ident], db.info["fk_map"])
    db.expire_all()          # rows loaded before the raw deletes are stale
    return counts

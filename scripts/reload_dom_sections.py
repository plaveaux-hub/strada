"""
reload_dom_sections.py
======================
Rebuild the 15-section content of every DOM capability (dom_sections / dom_section_items)
from the current OWL file and data/dom_sections.json.

At start-up STRADA loads the taxonomy only into an empty database, so a corrected OWL file
(for example v2.1.1, which makes sections S05 and S08 readable for 69 specifications) is not
picked up by an existing database. This script replaces the section content only: DOM nodes,
signals, matrices and every analytical object keep their ids and links (nothing references
dom_sections outside the section tables).

Usage
-----
  python scripts/reload_dom_sections.py --dry-run     # counts only, no change
  python scripts/reload_dom_sections.py               # replace the sections
  python scripts/reload_dom_sections.py --owl data/dom-v2_1-complete.owl
"""
import argparse
import collections
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    from rdflib import Graph
    from core.database import SessionLocal
    from core.models.dom import DOMSection, DOMSectionItem
    import core.taxonomy as taxonomy
    from packages.core.config.settings import get_config

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--owl", default=get_config().owl_path)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    db = SessionLocal()
    try:
        def counts():
            num = {s.id: s.section_number for s in db.query(DOMSection).all()}
            return len(num), collections.Counter(num.get(i.section_id) for i in db.query(DOMSectionItem).all())

        n_sec, before = counts()
        print(f"Current: {n_sec} sections, {sum(before.values())} items")
        g = Graph()
        g.parse(a.owl, format="xml")
        db.query(DOMSectionItem).delete(synchronize_session=False)
        db.query(DOMSection).delete(synchronize_session=False)
        db.flush()
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(a.owl)))
        taxonomy._load_sections(g, db, base_dir)
        db.flush()
        n_sec2, after = counts()
        print(f"From {a.owl}: {n_sec2} sections, {sum(after.values())} items")
        for k in sorted(set(before) | set(after), key=lambda x: (x is None, x)):
            if before[k] != after[k]:
                print(f"  S{k:02d}: {before[k]} → {after[k]} items")
        if a.dry_run:
            db.rollback()
            print("Dry run: nothing written.")
        else:
            db.commit()
            print("Sections reloaded.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())

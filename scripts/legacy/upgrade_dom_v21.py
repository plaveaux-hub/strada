#!/usr/bin/env python3
"""
upgrade_dom_v21.py
==================
Standalone script to upgrade the DOM taxonomy from V2.0 to V2.1.

Can be run independently of the migration runner — useful for testing
or for targeted execution on a running instance.

Usage
-----
  # Dry-run: show what would change without touching the DB
  python scripts/upgrade_dom_v21.py --dry-run

  # Real run
  python scripts/upgrade_dom_v21.py

  # Custom OWL path
  python scripts/upgrade_dom_v21.py --owl /path/to/dom-v2_1-complete.owl

  # Verbose
  python scripts/upgrade_dom_v21.py -v
"""

import argparse
import logging
import os
import sys

# ── Project root on path ─────────────────────────────────────────────────────
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)



def main():
    parser = argparse.ArgumentParser(
        description="Upgrade DOM taxonomy from V2.0 to V2.1"
    )
    parser.add_argument(
        "--owl",
        default=None,
        help="Path to dom-v2_1-complete.owl (default: data/dom-v2_1-complete.owl)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without writing to the database",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Show DEBUG output",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)-8s  %(message)s",
    )
    log = logging.getLogger("upgrade_dom_v21")

    # ── Resolve OWL path ──────────────────────────────────────────────────────
    owl_path = args.owl or os.path.join(ROOT, "data", "dom-v2_1-complete.owl")
    if not os.path.exists(owl_path):
        print(f"ERROR: OWL file not found: {owl_path}")
        sys.exit(1)

    log.info("OWL file : %s  (%.1f MB)", owl_path, os.path.getsize(owl_path) / 1e6)
    log.info("Dry-run  : %s", args.dry_run)

    # ── Connect to DB ─────────────────────────────────────────────────────────
    from core.database import SessionLocal
    from core.models import DOMNode

    db = SessionLocal()
    try:
        node_count = db.query(DOMNode).count()
        log.info("Existing dom_nodes: %d", node_count)

        if node_count == 0:
            # ── Fresh DB: full load ───────────────────────────────────────────
            print("\nFresh database — running full taxonomy load.")
            if not args.dry_run:
                from core.taxonomy import load_taxonomy
                loaded = load_taxonomy(db, owl_path)
                print(f"  Loaded {loaded} nodes.")
            else:
                print("  [DRY-RUN] Would run load_taxonomy().")
        else:
            # ── Existing DB: incremental update ──────────────────────────────
            print(f"\nExisting database ({node_count} nodes) — running incremental update.")

            if not args.dry_run:
                from core.taxonomy import load_taxonomy_incremental
                result = load_taxonomy_incremental(db, owl_path)
                db.commit()

                print("\n" + "─" * 55)
                print(f"  OWL nodes total     : {result.get('total_owl_nodes', '?')}")
                print(f"  DB nodes before     : {result.get('total_db_nodes', '?')}")
                print(f"  Added               : {result.get('added', 0)}")
                print(f"  Updated             : {result.get('updated', 0)}")
                print(f"  Deprecated          : {result.get('deprecated', 0)}")
                flagged = result.get("signals_flagged", 0)
                if flagged:
                    print(f"  ⚠ Signals flagged   : {flagged}  ← review in analyst workspace")
                print("─" * 55)
                print("\nDone. Taxonomy upgraded to V2.1.")
            else:
                # Dry-run: parse OWL and compare without writing
                import xml.etree.ElementTree as ET

                DOM_NS = "http://strategic-advisory.com/ontology/dom/2.0#"
                RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"

                tree = ET.parse(owl_path)
                root = tree.getroot()
                owl_cap_ids = set()
                for desc in root.findall(f'{{{RDF_NS}}}Description'):
                    for cap in desc.findall(f'{{{DOM_NS}}}capabilityId'):
                        if cap.text:
                            owl_cap_ids.add(cap.text.strip())

                db_cap_ids = {n.id for n in db.query(DOMNode).all()}

                added    = owl_cap_ids - db_cap_ids
                removed  = db_cap_ids - owl_cap_ids

                print("\n" + "─" * 55)
                print(f"  OWL capability nodes : {len(owl_cap_ids)}")
                print(f"  DB capability nodes  : {len(db_cap_ids)}")
                print(f"  Would ADD            : {len(added)}")
                print(f"  Would DEPRECATE      : {len(removed)}")
                print("─" * 55)

                if added:
                    print("\nNew IDs to add:")
                    for i in sorted(added):
                        print(f"  + {i}")
                if removed:
                    print("\nIDs to deprecate (data preserved):")
                    for i in sorted(removed):
                        print(f"  ~ {i}")

                print("\n[DRY-RUN] No changes written.")

    except Exception as e:
        db.rollback()
        log.error("Error: %s", e, exc_info=args.verbose)
        print(f"\nERROR: {e}")
        sys.exit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()

"""Create the illustrative roadmap project used to try the critical path at UAT volume.

    python scripts/seed_roadmap_demo.py
    python scripts/seed_roadmap_demo.py --name "Roadmap demo" --owner admin

It creates a NEW project (33 realizations, 43 Data Capabilities, plans, effects, needs) and never
changes an existing one. Start STRADA once before, so that the DOM taxonomy is loaded.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="Petronor — roadmap demo")
    ap.add_argument("--owner", default="admin", help="username that owns the project (default: admin)")
    args = ap.parse_args()
    from core.database import SessionLocal
    from packages.matrices.services.roadmap_demo_seed import seed
    db = SessionLocal()
    try:
        pid = seed(db, name=args.name, owner=args.owner)
    except ValueError as exc:
        print(f"Not created: {exc}")
        return 1
    finally:
        db.close()
    print(f"Project {pid} created: open /projects/{pid}/critical-path")
    return 0


if __name__ == "__main__":
    sys.exit(main())

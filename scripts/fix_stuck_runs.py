"""Mark analysis runs stuck in "running" as failed (after a crash, when a run's thread died).

Stop STRADA first, then from the STRADA folder:  python scripts/fix_stuck_runs.py
"""
import sqlite3
import os

db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'db', 'strada.db')
db_path = os.path.normpath(db_path)
print(f"DB: {db_path}")

conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Show stuck runs
cur.execute("SELECT id, status, created_at, label FROM analysis_runs WHERE status='running' ORDER BY created_at DESC")
rows = cur.fetchall()

if not rows:
    print("No stuck runs found.")
    conn.close()
else:
    print(f"\nFound {len(rows)} stuck run(s):")
    for r in rows:
        print(f"  id={r[0]}  status={r[1]}  created_at={r[2]}  label={r[3]}")

    confirm = input("\nMark all as 'failed'? (yes/no): ").strip().lower()
    if confirm == 'yes':
        cur.execute(
            "UPDATE analysis_runs SET status='failed', error_message='Thread died — status corrected by fix_stuck_runs.py' WHERE status='running'"
        )
        conn.commit()
        print(f"Done — {cur.rowcount} run(s) updated to 'failed'.")
    else:
        print("Cancelled — no changes made.")

    conn.close()
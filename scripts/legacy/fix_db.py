"""
fix_db.py - Adds the analysis_mode column directly in SQLite.
Run from the STRADA root directory (where strada.db lives).
STRADA must be STOPPED.

    python fix_db.py
"""
import sqlite3, os, sys, glob

# Locate the SQLite database
candidates = glob.glob("*.db") + glob.glob("**/*.db", recursive=False)
candidates += ["strada.db", "data/strada.db", "instance/strada.db"]
db_path = next((p for p in candidates if os.path.exists(p)), None)

if not db_path:
    print("ERROR: strada.db not found. Run from the STRADA root directory.")
    sys.exit(1)

print(f"Database found: {db_path}")
con = sqlite3.connect(db_path)
cur = con.cursor()

# Check whether the column already exists
cur.execute("PRAGMA table_info(analysis_runs)")
cols = [r[1] for r in cur.fetchall()]
if "analysis_mode" in cols:
    print("OK - analysis_mode already exists, nothing to do.")
    con.close(); sys.exit(0)

# Add the column
cur.execute("ALTER TABLE analysis_runs ADD COLUMN analysis_mode TEXT DEFAULT NULL")
con.commit()
print("OK - Column analysis_mode added.")

# Fix the migration history
try:
    cur.execute("DELETE FROM _migration_history WHERE name='m062_analysis_mode'")
    cur.execute("INSERT INTO _migration_history(name) VALUES('m062_analysis_mode')")
    con.commit()
    print("OK - Migration m062 marked as applied.")
except Exception as e:
    print(f"WARN - Migration history: {e}")

con.close()
print("\nDone. Restart STRADA.")

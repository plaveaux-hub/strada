"""
reset_admin.py — Resets the STRADA admin password.

Usage (from the STRADA directory):
    python scripts/reset_admin.py
    python scripts/reset_admin.py --username admin --password MyNewPassword

If the admin user does not exist, it is created.
"""

import sys
import os
import argparse
import secrets

# The project root, one level above scripts/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.database import SessionLocal, init_database
from core.models import User
from core.auth import hash_password

DEFAULT_USERNAME = "admin"
# Password resolved from STRADA_ADMIN_PASSWORD env var — never hardcoded.
# Falls back to a generated one if env var is absent.
DEFAULT_PASSWORD = os.environ.get("STRADA_ADMIN_PASSWORD", "")


def reset_admin(username: str, password: str):
    init_database()
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()

        if user:
            user.password_hash = hash_password(password)
            user.role          = "admin"
            user.active        = True
            db.commit()
            print(f"[STRADA] ✓ Password reset for '{username}'")
        else:
            user = User(
                username     = username,
                display_name = "Administrator",
                password_hash= hash_password(password),
                role         = "admin",
                active       = True,
            )
            db.add(user)
            db.commit()
            print(f"[STRADA] ✓ User '{username}' created with admin role")

        print(f"\n  Login    : {username}")
        print(f"  Password : {password}")
        print(f"\n  → Start STRADA and log in at http://localhost:8000/login\n")

    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Reset STRADA admin password")
    parser.add_argument("--username", default=DEFAULT_USERNAME,
                        help=f"Username (default: {DEFAULT_USERNAME})")
    parser.add_argument("--password", default=DEFAULT_PASSWORD,
                        help="New password (default: STRADA_ADMIN_PASSWORD, else a generated one)")
    args = parser.parse_args()

    reset_admin(args.username, args.password or secrets.token_urlsafe(12))

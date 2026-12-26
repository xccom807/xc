"""Additive P1 upgrade, independent of the incomplete historical Alembic chain.

CLI is restricted to this copy's instance/.test-output directories. Never run
against the original project. Rehearse on synthetic legacy data before adoption.
"""
import argparse
from pathlib import Path
import sqlite3


def upgrade(connection):
    connection.execute("BEGIN IMMEDIATE")
    try:
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"users", "password_reset_tokens", "help_requests"} <= tables:
            raise ValueError("Unsupported baseline: required tables missing")
        user_cols = {r[1] for r in connection.execute("PRAGMA table_info(users)")}
        token_cols = {r[1] for r in connection.execute("PRAGMA table_info(password_reset_tokens)")}
        if not {"id", "password_hash"} <= user_cols or not {"token", "used", "user_id"} <= token_cols:
            raise ValueError("Unsupported baseline columns")
        if "auth_version" not in user_cols:
            connection.execute("ALTER TABLE users ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 1")
        if "disabled_at" not in user_cols:
            connection.execute("ALTER TABLE users ADD COLUMN disabled_at DATETIME")
        if "token_format" not in token_cols:
            connection.execute("ALTER TABLE password_reset_tokens ADD COLUMN token_format VARCHAR(24) NOT NULL DEFAULT 'legacy-disabled'")
            connection.execute("UPDATE password_reset_tokens SET used=1")
        connection.execute("""CREATE TABLE IF NOT EXISTS admin_resolution_notes (
            id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES help_requests(id),
            admin_id INTEGER NOT NULL REFERENCES users(id), request_key VARCHAR(64) NOT NULL UNIQUE,
            outcome VARCHAR(24) NOT NULL, reason VARCHAR(1000) NOT NULL, created_at DATETIME NOT NULL)""")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Foreign key violations; upgrade rolled back")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    target = Path(args.database).resolve()
    root = Path(__file__).resolve().parent
    allowed = [root / "instance", root / ".test-output"]
    if not target.is_file() or not any(target.is_relative_to(d) for d in allowed):
        parser.error("Only an existing database inside THIS COPY's instance/.test-output is allowed")
    with sqlite3.connect(target) as conn:
        upgrade(conn)
    print("P1 additive upgrade complete for the explicitly selected copy")

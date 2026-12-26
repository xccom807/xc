"""Add new provenance/challenge tables to a first-batch COPY, never infer bindings."""
from pathlib import Path
import argparse
import sqlite3


def upgrade(connection):
    from models import WalletChallenge, EscrowBinding, EscrowSyncEvent
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.dialects.sqlite import dialect
    connection.execute("BEGIN IMMEDIATE")
    try:
        user_cols = {r[1] for r in connection.execute("PRAGMA table_info(users)")}
        if not {"auth_version", "disabled_at"} <= user_cols:
            raise ValueError("First-batch schema required")
        for model in [WalletChallenge, EscrowBinding, EscrowSyncEvent]:
            name = model.__tablename__
            cols = {r[1] for r in connection.execute(f"PRAGMA table_info({name})")}
            if cols:
                if name == "escrow_bindings":
                    # The accepted P1 copy already has escrow provenance, but
                    # predates the lock-intent recovery fields. Upgrade only
                    # that exact known shape; never guess at other drift.
                    current = {c.name for c in model.__table__.columns}
                    prior = current - {"lock_state", "lock_tx_hash"}
                    if cols == prior:
                        connection.execute(
                            "ALTER TABLE escrow_bindings ADD COLUMN "
                            "lock_state VARCHAR(20) NOT NULL DEFAULT 'confirmed'"
                        )
                        connection.execute(
                            "ALTER TABLE escrow_bindings ADD COLUMN lock_tx_hash VARCHAR(66)"
                        )
                        cols = {r[1] for r in connection.execute("PRAGMA table_info(escrow_bindings)")}
                if cols != {c.name for c in model.__table__.columns}:
                    raise ValueError("Incompatible existing provenance table")
            else:
                connection.execute(str(CreateTable(model.__table__).compile(dialect=dialect())))
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Foreign key violations")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    file = Path(args.database).resolve()
    root = Path(__file__).resolve().parent
    if not file.is_file() or not any(file.is_relative_to(root / p) for p in ["instance", ".test-output"]):
        parser.error("Only an existing database inside THIS copy is permitted")
    with sqlite3.connect(file) as conn:
        upgrade(conn)
    print("P2 schema added to the selected copy; no historical binding invented")

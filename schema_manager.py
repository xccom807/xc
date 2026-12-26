"""Explicit SQLite v3 install/upgrade for this isolated copy only.

Frozen prior schema is required. Historical Alembic scripts are not invoked.
The fingerprint deliberately includes defaults, checks, collations, all index
forms, triggers and views so an unknown database is rejected before mutation.
"""
import argparse
import json
from pathlib import Path
import re
import sqlite3

ROOT = Path(__file__).resolve().parent
SCHEMAS = ROOT / "schema_v3"


def _quote_identifier(name):
    return '"' + str(name).replace('"', '""') + '"'


def _normalize_sql(sql):
    return re.sub(r"\s+", " ", (sql or "").strip()).rstrip(";").strip()


def _matching_paren(text, opening):
    depth = 0
    quote = None
    i = opening
    while i < len(text):
        char = text[i]
        if quote:
            if char == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif char in ("'", '"', "`", "["):
            quote = "]" if char == "[" else char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("Malformed CREATE TABLE statement")


def _split_top_level(text):
    parts, start, depth, quote, i = [], 0, 0, None, 0
    while i < len(text):
        char = text[i]
        if quote:
            if char == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif char in ("'", '"', "`", "["):
            quote = "]" if char == "[" else char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
        i += 1
    parts.append(text[start:].strip())
    return [part for part in parts if part]


def _extract_keyword_calls(sql, keyword):
    found = []
    pattern = re.compile(r"\b" + re.escape(keyword) + r"\s*\(", re.IGNORECASE)
    for match in pattern.finditer(sql or ""):
        opening = sql.find("(", match.start())
        closing = _matching_paren(sql, opening)
        found.append(_normalize_sql(sql[match.start():closing + 1]))
    return tuple(sorted(found))


def _table_ddl_signature(sql):
    sql = sql or ""
    opening = sql.find("(")
    closing = _matching_paren(sql, opening)
    body = sql[opening + 1:closing]
    items = _split_top_level(body)
    table_constraints = []
    column_ddl = []
    for item in items:
        if re.match(r"\s*(?:CONSTRAINT\b|PRIMARY\s+KEY\b|UNIQUE\b|CHECK\s*\(|FOREIGN\s+KEY\b)", item, re.I):
            table_constraints.append(_normalize_sql(item))
        else:
            identifier = re.match(r'\s*(?:"((?:""|[^"])*)"|`([^`]*)`|\[([^\]]*)\]|([A-Za-z_][\w$]*))', item)
            if identifier:
                name = next(group for group in identifier.groups() if group is not None).replace('""', '"')
                column_ddl.append((name, _normalize_sql(item)))
    collations = tuple(sorted(_normalize_sql(m.group(0)) for m in re.finditer(
        r"\bCOLLATE\s+(?:\[[^\]]+\]|`[^`]+`|\"[^\"]+\"|[A-Za-z_][\w$]*)", sql, re.I)))
    conflict_rules = tuple(sorted(_normalize_sql(m.group(0)) for m in re.finditer(
        r"\bON\s+CONFLICT\s+(?:ROLLBACK|ABORT|FAIL|IGNORE|REPLACE)\b", sql, re.I)))
    suffix = _normalize_sql(sql[closing + 1:])
    return (tuple(sorted(column_ddl)), tuple(sorted(table_constraints)), _extract_keyword_calls(sql, "CHECK"),
            collations, conflict_rules, bool(re.search(r"\bAUTOINCREMENT\b", sql, re.I)), suffix)


def signature(conn):
    tables = {}
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ):
        qname = _quote_identifier(name)
        columns = sorted(
            (r[1], (r[2] or "").upper(), int(r[3]), _normalize_sql(r[4]), int(r[5]), int(r[6]))
            for r in conn.execute(f"PRAGMA table_xinfo({qname})")
        )
        fks = sorted(tuple(r) for r in conn.execute(f"PRAGMA foreign_key_list({qname})"))
        indexes = []
        for row in conn.execute(f"PRAGMA index_list({qname})").fetchall():
            index_name = row[1]
            index_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (index_name,)
            ).fetchone()
            xinfo = tuple(tuple(r) for r in conn.execute(
                f"PRAGMA index_xinfo({_quote_identifier(index_name)})"
            ))
            indexes.append((index_name, int(row[2]), row[3], int(row[4]), xinfo,
                            _normalize_sql(index_sql[0] if index_sql else "")))
        create_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()[0]
        tables[name] = (tuple(columns), tuple(fks), tuple(sorted(indexes)), _table_ddl_signature(create_sql))

    other_objects = tuple(sorted(
        (kind, name, table_name, _normalize_sql(sql))
        for kind, name, table_name, sql in conn.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE type IN ('trigger','view') AND name NOT LIKE 'sqlite_%'"
        )
    ))
    return {"tables": tables, "objects": other_objects}


def execute_sql(conn, text):
    # Executes each frozen statement separately so the surrounding transaction
    # controls rollback; executescript() would implicitly commit.
    for statement in text.split(";"):
        if statement.strip():
            conn.execute(statement)


def expected(filename):
    with sqlite3.connect(":memory:") as model:
        execute_sql(model, (SCHEMAS / filename).read_text(encoding="utf-8"))
        return signature(model)


def _upgrade_prior_schema(conn):
    conn.execute("ALTER TABLE blocks ADD COLUMN hash_version INTEGER NOT NULL DEFAULT 1")
    conn.execute("ALTER TABLE dispute_evidences ADD COLUMN storage_key VARCHAR(64)")
    conn.execute("CREATE UNIQUE INDEX uq_evidence_storage_key ON dispute_evidences (storage_key)")
    conn.execute("ALTER TABLE escrow_bindings ADD COLUMN lock_state VARCHAR(20) NOT NULL DEFAULT 'confirmed'")
    conn.execute("ALTER TABLE escrow_bindings ADD COLUMN lock_tx_hash VARCHAR(66)")
    try:
        conn.execute("CREATE UNIQUE INDEX uq_reviews_request_reviewer ON reviews (request_id, reviewer_id)")
    except sqlite3.IntegrityError as error:
        raise ValueError("Legacy duplicate reviews prevent safe uniqueness migration; no changes applied") from error
    for statement in (SCHEMAS / "0001.sql").read_text(encoding="utf-8").split(";"):
        sql = statement.strip()
        if any(sql.startswith("CREATE TABLE " + name + " ") or sql.startswith("CREATE TABLE " + name + "\n")
               for name in ["merkle_snapshots", "wallet_claim_quarantine", "schema_state"]):
            conn.execute(sql)


def expected_migrated_prior():
    """Exact accepted shape produced by upgrading frozen previous.sql."""
    with sqlite3.connect(":memory:") as model:
        execute_sql(model, (SCHEMAS / "previous.sql").read_text(encoding="utf-8"))
        _upgrade_prior_schema(model)
        return signature(model)


def upgrade(conn):
    if conn.in_transaction:
        raise ValueError("Commit or rollback caller transaction first")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN IMMEDIATE")
    quarantined = 0
    try:
        current, prior = expected("0001.sql"), expected("previous.sql")
        migrated_prior = expected_migrated_prior()
        actual = signature(conn)
        if not actual["tables"] and not actual["objects"]:
            execute_sql(conn, (SCHEMAS / "0001.sql").read_text(encoding="utf-8"))
        elif actual == prior:
            _upgrade_prior_schema(conn)
        elif actual == migrated_prior:
            pass
        elif actual != current:
            raise ValueError("Unknown or partial schema; no changes applied")
        if signature(conn) not in (current, migrated_prior):
            raise ValueError("Schema verification failed")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Foreign key violations")
        # Preserve every historical claim as evidence; do not quarantine ambiguous active bindings.
        names = [r[1] for r in conn.execute("PRAGMA table_info(wallet_links)")]
        for row in conn.execute("SELECT * FROM wallet_links WHERE verified_at IS NULL").fetchall():
            record = dict(zip(names, row))
            if conn.execute("SELECT 1 FROM escrow_bindings WHERE requester_id=? OR helper_id=? LIMIT 1",
                            (record["user_id"], record["user_id"])).fetchone():
                raise ValueError("Unverified claim has frozen binding; manual review required")
            conn.execute("INSERT INTO wallet_claim_quarantine(original_id,user_id,address,reason,original_record) VALUES(?,?,?,?,?)",
                         (record["id"], record["user_id"], record["address"], "legacy_unverified_claim", json.dumps(record, ensure_ascii=False)))
            conn.execute("DELETE FROM wallet_links WHERE id=?", (record["id"],))
            quarantined += 1
        versions = conn.execute("SELECT version FROM schema_state").fetchall()
        if versions and versions != [(3,)]:
            raise ValueError("Unexpected schema version")
        if not versions:
            conn.execute("INSERT INTO schema_state(id,version) VALUES(1,3)")
        conn.commit()
        return {"version": 3, "quarantined_claims": quarantined, "foreign_keys": "valid"}
    except Exception:
        conn.rollback()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    target = Path(args.database).resolve()
    if not any(target.is_relative_to(ROOT / part) for part in ["instance", ".test-output"]):
        parser.error("Only a database inside THIS copy is permitted")
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target) as connection:
        print(json.dumps(upgrade(connection)))

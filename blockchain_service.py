import json
import hashlib
from datetime import datetime, timezone
from typing import List, Optional

from flask import current_app

from extensions import db
from models import Block, Statement
from web3_service import submit_anchor_transaction

# Configuration: how many statements per block
DEFAULT_BLOCK_SIZE = 10


def _canonical_time(value):
    # SQLite's naive values are stored UTC, never local machine time.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _calc_block_hash(index: int, prev_hash: Optional[str], statements: List[Statement], created_at: datetime, version=2) -> str:
    fmt = _canonical_time if version == 2 else lambda d: d.isoformat()
    payload = {
        "index": index,
        "prev_hash": prev_hash or "",
        "created_at": fmt(created_at),
        "statements": [
            {
                "id": s.id,
                "kind": s.kind,
                "user_id": s.user_id,
                "created_at": fmt(s.created_at),
                "payload": s.payload,
            }
            for s in statements
        ],
    }
    if version == 2:
        payload["hash_version"] = 2
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def verify_block(block):
    statements = Statement.query.filter_by(block_id=block.id).order_by(Statement.id).all()
    if block.hash_version == 2:
        matches = _calc_block_hash(block.index, block.prev_hash, statements, block.created_at, 2) == block.hash
        return {"hash_version": 2, "matches": matches, "method": "canonical_utc_microseconds"}
    # Legacy compatibility is explicit and read-only. Never rewrite sealed data.
    raw = _calc_block_hash(block.index, block.prev_hash, statements, block.created_at, 1)
    restored = _calc_block_hash(block.index, block.prev_hash, statements, block.created_at.replace(tzinfo=timezone.utc), 1)
    return {"hash_version": 1, "matches": block.hash in (raw, restored),
        "method": "legacy_raw" if raw == block.hash else "legacy_block_utc_compatibility",
        "direct_matches": raw == block.hash}


def _get_next_index_and_prev_hash() -> (int, Optional[str]):
    last: Optional[Block] = (
        db.session.query(Block).order_by(Block.index.desc()).limit(1).one_or_none()
    )
    if last is None:
        return 0, None
    return last.index + 1, last.hash


def stage_statement(kind: str, payload: dict, user_id: Optional[int] = None) -> Statement:
    """Stage audit data in the caller's transaction; never commit or anchor."""
    st = Statement(kind=kind, payload=payload, user_id=user_id)
    db.session.add(st)
    return st


def append_statement(kind: str, payload: dict, user_id: Optional[int] = None) -> Statement:
    """Create a new statement record. Does not immediately create a block.
    After appending, call maybe_seal_block().
    """
    st = stage_statement(kind, payload, user_id)
    db.session.commit()
    return st


def anchor_block(block: Block, statement_count: int) -> Optional[dict]:
    if not bool(current_app.config.get("BLOCKCHAIN_ANCHOR_AUTO", False)):
        return None

    payload = {
        "source": "dailyhelper_internal_block",
        "block_id": block.id,
        "block_index": block.index,
        "block_hash": block.hash,
        "statement_count": statement_count,
        "sealed_at": _canonical_time(block.created_at),
    }
    anchor_text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    try:
        tx_result = submit_anchor_transaction(anchor_text)
        append_statement(
            kind="block_anchor_submitted",
            payload={
                **payload,
                "tx_hash": tx_result.get("tx_hash"),
                "chain_id": tx_result.get("chain_id"),
                "tx_status": tx_result.get("status"),
                "tx_url": tx_result.get("tx_url"),
                "tx_block_number": tx_result.get("block_number"),
            },
            user_id=None,
        )
        return tx_result
    except Exception as e:
        append_statement(
            kind="block_anchor_failed",
            payload={
                **payload,
                "error": str(e)[:500],
            },
            user_id=None,
        )
        return None


def maybe_seal_block(limit: Optional[int] = None) -> Optional[Block]:
    """Seal a new block if there are at least `limit` unsealed statements.
    Returns the new Block or None if not enough statements.
    """
    size = limit or int(current_app.config.get("BLOCK_SIZE", DEFAULT_BLOCK_SIZE))

    # Unsealed statements
    unsealed: List[Statement] = (
        db.session.query(Statement).filter(Statement.block_id.is_(None)).order_by(Statement.id.asc()).limit(size).all()
    )
    if len(unsealed) < size:
        return None

    index, prev_hash = _get_next_index_and_prev_hash()
    created_at = datetime.now(timezone.utc)
    digest = _calc_block_hash(index, prev_hash, unsealed, created_at)

    block = Block(index=index, prev_hash=prev_hash, hash=digest, hash_version=2, created_at=created_at)
    db.session.add(block)
    db.session.flush()  # get block.id

    for s in unsealed:
        s.block_id = block.id
    db.session.commit()
    anchor_block(block, statement_count=len(unsealed))
    return block

"""Pending signature challenges never mutate the verified wallet binding."""
import json
import logging
import secrets
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from flask import current_app, request, session
from flask_login import current_user
from sqlalchemy import func, update, or_
from sqlalchemy.exc import IntegrityError
from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3
from extensions import db
from models import User, WalletLink, WalletChallenge, HelpRequest, HelpOffer, EscrowBinding
from blockchain_service import stage_statement

# Stable, filterable channel for wallet security diagnostics.
SECURITY_LOG = logging.getLogger("wallet_security")


def _failure(user_id, action, status, code, message, exc=None):
    """Return a coded failure plus a server-generated correlation id.

    The log line is deliberately restricted to the current user id, action,
    HTTP status, stable code and correlation id. It must never carry the wallet
    address, nonce, challenge text, signature, tokens, cookies, credentials or
    another account's identity. For 5xx only the exception class name is added,
    never ``str(exc)`` which may contain SQL, paths or other internals.
    """
    request_id = secrets.token_hex(16)
    record = {"event": "wallet_security", "action": action,
              "outcome": "denied" if status < 500 else "error",
              "status": status, "code": code, "request_id": request_id,
              "user_id": user_id}
    if exc is not None:
        record["exception_type"] = type(exc).__name__
    line = json.dumps(record, sort_keys=True, separators=(",", ":"))
    (SECURITY_LOG.error if status >= 500 else SECURITY_LOG.warning)(line)
    return {"ok": False, "error": message, "code": code, "request_id": request_id}, status


def _origin_failure(action):
    """Reject foreign browser origins in addition to the endpoint's CSRF check.

    Non-browser clients also require the real session CSRF token.
    Scheme/host/port are compared as origins, including default port equivalence.
    Never trust a forwarded host/protocol header without trusted proxy setup.
    """
    def origin(value):
        parsed=urlsplit(value)
        if parsed.scheme not in ("http","https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Invalid origin")
        return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme=="https" else 80)
    try:
        expected=origin(request.host_url)
        supplied=request.headers.get("Origin")
        if supplied is not None:
            parsed=urlsplit(supplied)
            if parsed.path not in ("", "/") or parsed.query or parsed.fragment or origin(supplied)!=expected:
                raise ValueError("Origin mismatch")
        else:
            referer=request.headers.get("Referer")
            if referer is not None and origin(referer)!=expected:
                raise ValueError("Referer mismatch")
        if request.headers.get("Sec-Fetch-Site", "").lower() in ("cross-site", "same-site"):
            raise ValueError("Foreign fetch origin")
    except ValueError:
        return _failure(current_user.id,action,403,"wallet_origin_mismatch","Wallet requests must use the same origin.")
    return None


def active_paid(user_id):
    if EscrowBinding.query.filter(
        or_(EscrowBinding.requester_id == user_id, EscrowBinding.helper_id == user_id),
        or_(EscrowBinding.chain_status.in_((1, 3)), EscrowBinding.lock_state != "confirmed")).first():
        return True
    tasks = HelpRequest.query.filter(HelpRequest.status.in_(("in_progress", "disputed")),
        HelpRequest.is_volunteer.is_(False), HelpRequest.price > 0)
    return bool(tasks.filter(HelpRequest.user_id == user_id).first() or tasks.join(
        HelpOffer, HelpOffer.request_id == HelpRequest.id).filter(
        HelpOffer.helper_id == user_id, HelpOffer.status == "accepted").first())


def lock_user():
    version = current_user.auth_version
    locked = db.session.execute(update(User).where(User.id == current_user.id,
        User.disabled_at.is_(None), User.auth_version == version).values(auth_version=User.auth_version))
    if locked.rowcount != 1:
        raise RuntimeError("Account authorization changed")
    db.session.expire_all()


def frozen_address_error(link, address):
    if active_paid(current_user.id):
        if not link or not link.verified_at or link.address.lower() != address.lower():
            return "存在活动付费托管，钱包保持冻结；缺失历史绑定时须人工核对。"
    return None


def address_conflict(address):
    return WalletLink.query.filter(func.lower(WalletLink.address) == address.lower(),
        WalletLink.user_id != current_user.id).first() is not None


def challenge(payload):
    blocked=_origin_failure("challenge")
    if blocked:return blocked
    user_id = current_user.id
    raw = str(payload.get("address", "")).strip()
    if not Web3.is_address(raw):
        return {"ok": False, "error": "Invalid wallet address."}, 400
    address = Web3.to_checksum_address(raw)
    try:
        lock_user()
        link = WalletLink.query.filter_by(user_id=current_user.id).first()
        error = frozen_address_error(link, address)
        if error or address_conflict(address):
            db.session.rollback()
            code = "wallet_frozen_active_paid" if error else "wallet_address_conflict"
            return _failure(user_id, "challenge", 409, code,
                error or "Wallet already belongs to another account.")
        nonce, now = secrets.token_hex(16), datetime.now(timezone.utc)
        chain = int(current_app.config["ETH_CHAIN_ID"])
        message = ("DailyHelper Wallet Verification\n\n"
            f"User ID: {current_user.id}\nAddress: {address}\nNonce: {nonce}\n"
            f"Issued At: {now.isoformat()}\nChain ID: {chain}\nDomain: {request.host}")
        row = db.session.get(WalletChallenge, current_user.id)
        if row is None:
            row = WalletChallenge(user_id=current_user.id)
            db.session.add(row)
        row.address, row.nonce, row.message, row.issued_at = address, nonce, message, now
        db.session.commit()
        return {"ok": True, "message": message, "chain_id": chain}, 200
    except Exception as exc:
        db.session.rollback()
        return _failure(user_id, "challenge", 503, "wallet_challenge_unavailable",
            "Cannot issue wallet challenge.", exc)


def verify(payload):
    blocked=_origin_failure("verify")
    if blocked:return blocked
    user_id = current_user.id
    raw, signature = str(payload.get("address", "")).strip(), str(payload.get("signature", "")).strip()
    if not Web3.is_address(raw) or not signature:
        return {"ok": False, "error": "Address and signature required."}, 400
    address = Web3.to_checksum_address(raw)
    row = db.session.get(WalletChallenge, current_user.id)
    if row is None or row.address.lower() != address.lower():
        return {"ok": False, "error": "No matching pending challenge."}, 400
    nonce = row.nonce
    issued = row.issued_at.replace(tzinfo=timezone.utc) if row.issued_at.tzinfo is None else row.issued_at
    if (datetime.now(timezone.utc) - issued > timedelta(minutes=10)
        or not row.message.endswith(f"Domain: {request.host}")
        or f"\nChain ID: {int(current_app.config['ETH_CHAIN_ID'])}\n" not in row.message):
        return {"ok": False, "error": "Challenge expired or domain/chain changed."}, 400
    try:
        recovered = Account.recover_message(encode_defunct(text=row.message), signature=signature)
    except Exception:
        return {"ok": False, "error": "Invalid signature."}, 400
    if recovered.lower() != address.lower():
        return {"ok": False, "error": "Signature does not match address."}, 400
    try:
        lock_user()
        row = db.session.get(WalletChallenge, current_user.id)
        if row is None or row.nonce != nonce:
            db.session.rollback()
            return _failure(user_id, "verify", 409, "wallet_challenge_consumed",
                "Challenge already consumed or replaced.")
        issued = row.issued_at.replace(tzinfo=timezone.utc) if row.issued_at.tzinfo is None else row.issued_at
        if datetime.now(timezone.utc) - issued > timedelta(minutes=10):
            db.session.rollback()
            return {"ok": False, "error": "Challenge expired while verification was pending."}, 400
        # A task may have become active while the user was signing.
        link = WalletLink.query.filter_by(user_id=current_user.id).first()
        error = frozen_address_error(link, address)
        if error or address_conflict(address):
            db.session.rollback()
            code = "wallet_frozen_active_paid" if error else "wallet_address_conflict"
            return _failure(user_id, "verify", 409, code,
                error or "Wallet already belongs to another account.")
        if link is None:
            link = WalletLink(user_id=current_user.id, address=address)
            db.session.add(link)
        link.address, link.verified_at = address, datetime.now(timezone.utc)
        link.challenge_nonce, link.challenge_issued_at = None, None
        db.session.delete(row)
        stage_statement("wallet_linked", {"address": address, "chain_id": int(current_app.config["ETH_CHAIN_ID"])}, current_user.id)
        db.session.commit()
        session["wallet_reverified"] = True
        return {"ok": True, "address": address, "verified_at": link.verified_at.isoformat()}, 200
    except IntegrityError:
        db.session.rollback()
        return _failure(user_id, "verify", 409, "wallet_binding_conflict",
            "Wallet binding changed concurrently.")
    except Exception as exc:
        db.session.rollback()
        return _failure(user_id, "verify", 503, "wallet_verify_unavailable",
            "Wallet verification could not be committed.", exc)


def disconnect():
    blocked=_origin_failure("disconnect")
    if blocked:return blocked
    user_id = current_user.id
    try:
        lock_user()
        if active_paid(current_user.id):
            db.session.rollback()
            return _failure(user_id, "disconnect", 409, "wallet_disconnect_active_paid",
                "存在活动付费托管，暂不能解绑钱包。")
        link = WalletLink.query.filter_by(user_id=current_user.id).first()
        if link:
            stage_statement("wallet_unlinked", {"address": link.address}, current_user.id)
            db.session.delete(link)
        WalletChallenge.query.filter_by(user_id=current_user.id).delete()
        db.session.commit()
        session.pop("wallet_reverified", None)
        return {"ok": True, "address": None}, 200
    except Exception as exc:
        db.session.rollback()
        return _failure(user_id, "disconnect", 503, "wallet_disconnect_unavailable",
            "Wallet disconnection could not be committed.", exc)

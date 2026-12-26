"""Wallet diagnostics: stable 409 codes, server request ids, redacted security logs.

Every fixture here is synthetic. No wallet address, nonce or signature below is
a real credential, and only personal-message signing is exercised.
"""
import json
import logging
import re
from datetime import datetime, timezone

from eth_account import Account
from eth_account.messages import encode_defunct
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import HelpRequest, Statement, WalletChallenge, WalletLink
from tests.test_p1_security import login

REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")
FROZEN = "存在活动付费托管，钱包保持冻结；缺失历史绑定时须人工核对。"
DISCONNECT_FROZEN = "存在活动付费托管，暂不能解绑钱包。"


def security_records(caplog):
    records = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("event") == "wallet_security":
            records.append(payload)
    return records


def only_record(caplog):
    records = security_records(caplog)
    assert len(records) == 1, records
    return records[0]


def assert_absent(text, values):
    lowered = text.lower()
    for value in values:
        assert value.lower() not in lowered, value


def signed_challenge(client, account):
    response = client.post("/wallet/challenge", json={"address": account.address})
    assert response.status_code == 200, response.get_json()
    message = response.get_json()["message"]
    signature = Account.sign_message(encode_defunct(text=message), account.key).signature.hex()
    return message, {"address": account.address, "signature": signature}


def conflicting_address(app):
    with app.app_context():
        return db.session.get(WalletLink, 1).address


# ── 409: every branch has a stable code, a fresh server id and one log line ──

def test_remaining_wallet_409_challenge_frozen(app, client, caplog):
    login(client)
    caplog.set_level(logging.WARNING)
    account = Account.create("Synthetic frozen challenge")

    response = client.post("/wallet/challenge", json={"address": account.address})
    body = response.get_json()
    assert response.status_code == 409
    assert body["ok"] is False and body["code"] == "wallet_frozen_active_paid"
    assert body["error"] == FROZEN and REQUEST_ID.match(body["request_id"])
    record = only_record(caplog)
    assert record["action"] == "challenge" and record["outcome"] == "denied"
    assert record["status"] == 409 and record["user_id"] == 2
    assert record["code"] == body["code"] and record["request_id"] == body["request_id"]
    assert "exception_type" not in record
    assert_absent(caplog.text, [account.address])


def test_remaining_wallet_409_challenge_conflict_is_stable(app, client, caplog):
    login(client, "other")
    caplog.set_level(logging.WARNING)
    taken = conflicting_address(app)

    first = client.post("/wallet/challenge", json={"address": taken})
    second = client.post("/wallet/challenge", json={"address": taken})
    assert first.status_code == second.status_code == 409
    assert first.get_json()["code"] == second.get_json()["code"] == "wallet_address_conflict"
    assert first.get_json()["error"] == "Wallet already belongs to another account."
    assert first.get_json()["request_id"] != second.get_json()["request_id"]
    assert REQUEST_ID.match(first.get_json()["request_id"])
    records = security_records(caplog)
    assert len(records) == 2 and {r["request_id"] for r in records} == {
        first.get_json()["request_id"], second.get_json()["request_id"]}
    assert {r["code"] for r in records} == {"wallet_address_conflict"}
    assert_absent(caplog.text, [taken, "alice@example.com"])


def test_remaining_wallet_409_verify_frozen_after_task_activation(app, client, caplog):
    login(client, "other")
    _, payload = signed_challenge(client, Account.create("Synthetic verify frozen"))
    with app.app_context():
        db.session.add(HelpRequest(user_id=4, title="Synthetic activated", description="Only fixture",
                                   price=1, status="in_progress"))
        db.session.commit()
    caplog.set_level(logging.WARNING)

    response = client.post("/wallet/verify", json=payload)
    body = response.get_json()
    assert response.status_code == 409 and body["code"] == "wallet_frozen_active_paid"
    assert body["error"] == FROZEN
    record = only_record(caplog)
    assert record["action"] == "verify" and record["status"] == 409 and record["user_id"] == 4
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count() == 0
        assert db.session.get(WalletChallenge, 4) is not None


def test_remaining_wallet_409_verify_conflict(app, client, caplog):
    login(client, "other")
    account = Account.create("Synthetic verify conflict")
    _, payload = signed_challenge(client, account)
    with app.app_context():
        db.session.get(WalletLink, 1).address = account.address
        db.session.commit()
    caplog.set_level(logging.WARNING)

    response = client.post("/wallet/verify", json=payload)
    body = response.get_json()
    assert response.status_code == 409 and body["code"] == "wallet_address_conflict"
    assert body["error"] == "Wallet already belongs to another account."
    assert only_record(caplog)["request_id"] == body["request_id"]
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count() == 0


def test_remaining_wallet_409_verify_consumed_nonce(app, client, caplog, monkeypatch):
    login(client, "other")
    account = Account.create("Synthetic consumed challenge")
    _, payload = signed_challenge(client, account)
    original = Account.recover_message
    caplog.set_level(logging.WARNING)

    def replace_while_signing(*args, **kwargs):
        row = db.session.get(WalletChallenge, 4)
        row.nonce = "f" * 32
        db.session.commit()
        return original(*args, **kwargs)

    monkeypatch.setattr(Account, "recover_message", replace_while_signing)
    response = client.post("/wallet/verify", json=payload)
    body = response.get_json()
    assert response.status_code == 409 and body["code"] == "wallet_challenge_consumed"
    assert body["error"] == "Challenge already consumed or replaced."
    record = only_record(caplog)
    assert record["code"] == "wallet_challenge_consumed" and record["request_id"] == body["request_id"]
    with app.app_context():
        row = db.session.get(WalletChallenge, 4)
        assert row is not None and row.nonce == "f" * 32
        assert WalletLink.query.filter_by(user_id=4).count() == 0


def test_remaining_wallet_409_verify_integrity_conflict_rolls_back(app, client, caplog, monkeypatch):
    login(client, "other")
    _, payload = signed_challenge(client, Account.create("Synthetic integrity conflict"))
    caplog.set_level(logging.WARNING)

    def duplicate(*args, **kwargs):
        raise IntegrityError("INSERT INTO wallet_links", {}, RuntimeError("Synthetic unique violation"))

    monkeypatch.setattr("wallet_service.stage_statement", duplicate)
    response = client.post("/wallet/verify", json=payload)
    body = response.get_json()
    assert response.status_code == 409 and body["code"] == "wallet_binding_conflict"
    assert body["error"] == "Wallet binding changed concurrently."
    record = only_record(caplog)
    assert record["code"] == "wallet_binding_conflict" and "exception_type" not in record
    assert_absent(caplog.text, ["Synthetic unique violation", "INSERT INTO wallet_links"])
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count() == 0
        assert db.session.get(WalletChallenge, 4) is not None


def test_remaining_wallet_409_disconnect_active_paid(app, client, caplog):
    login(client)
    caplog.set_level(logging.WARNING)
    response = client.post("/wallet/disconnect")
    body = response.get_json()
    assert response.status_code == 409 and body["code"] == "wallet_disconnect_active_paid"
    assert body["error"] == DISCONNECT_FROZEN
    record = only_record(caplog)
    assert record["action"] == "disconnect" and record["status"] == 409 and record["user_id"] == 2
    with app.app_context():
        assert db.session.get(WalletLink, 1) is not None


# ── 503: safe exception type, coded response, transaction rolled back ────────

def test_remaining_wallet_503_challenge_logs_type_and_rolls_back(app, client, caplog, monkeypatch):
    login(client, "other")
    caplog.set_level(logging.WARNING)

    def broken(*args, **kwargs):
        raise RuntimeError("Synthetic commit failure TOP-SECRET-SQL C:/private/app.db")

    monkeypatch.setattr(db.session, "commit", broken)
    account = Account.create("Synthetic challenge unavailable")
    response = client.post("/wallet/challenge", json={"address": account.address})
    body = response.get_json()
    assert response.status_code == 503 and body["code"] == "wallet_challenge_unavailable"
    assert body["error"] == "Cannot issue wallet challenge."
    record = only_record(caplog)
    assert record["outcome"] == "error" and record["exception_type"] == "RuntimeError"
    assert record["request_id"] == body["request_id"] and record["user_id"] == 4
    assert_absent(caplog.text, ["TOP-SECRET-SQL", "C:/private/app.db", account.address])
    with app.app_context():
        assert db.session.get(WalletChallenge, 4) is None


def test_remaining_wallet_503_verify_keeps_challenge_and_binding(app, client, caplog, monkeypatch):
    login(client, "other")
    account = Account.create("Synthetic verify unavailable")
    message, payload = signed_challenge(client, account)
    with app.app_context():
        nonce = db.session.get(WalletChallenge, 4).nonce
    caplog.set_level(logging.WARNING)

    def broken(*args, **kwargs):
        raise RuntimeError("Synthetic audit failure TOP-SECRET-SQL C:/private/wallet.py")

    monkeypatch.setattr("wallet_service.stage_statement", broken)
    response = client.post("/wallet/verify", json=payload)
    body = response.get_json()
    assert response.status_code == 503 and body["code"] == "wallet_verify_unavailable"
    record = only_record(caplog)
    assert record["exception_type"] == "RuntimeError" and record["request_id"] == body["request_id"]
    assert_absent(caplog.text, ["TOP-SECRET-SQL", "C:/private/wallet.py", account.address,
                                nonce, message, payload["signature"]])
    with app.app_context():
        row = db.session.get(WalletChallenge, 4)
        assert row is not None and row.nonce == nonce
        assert WalletLink.query.filter_by(user_id=4).count() == 0
        assert Statement.query.filter_by(kind="wallet_linked", user_id=4).count() == 0


def test_remaining_wallet_503_disconnect_restores_link(app, client, caplog, monkeypatch):
    with app.app_context():
        db.session.add(WalletLink(user_id=4, address="0x" + "44" * 20,
                                  verified_at=datetime.now(timezone.utc)))
        db.session.commit()
    login(client, "other")
    caplog.set_level(logging.WARNING)

    def broken(*args, **kwargs):
        raise RuntimeError("Synthetic disconnect failure")

    monkeypatch.setattr(db.session, "commit", broken)
    response = client.post("/wallet/disconnect")
    body = response.get_json()
    assert response.status_code == 503 and body["code"] == "wallet_disconnect_unavailable"
    record = only_record(caplog)
    assert record["exception_type"] == "RuntimeError" and record["request_id"] == body["request_id"]
    assert_absent(caplog.text, ["Synthetic disconnect failure"])
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count() == 1
        assert Statement.query.filter_by(kind="wallet_unlinked", user_id=4).count() == 0


# ── Correlation id provenance, redaction and unchanged happy path ────────────

def test_remaining_wallet_request_id_is_server_generated(app, client, caplog):
    login(client, "other")
    caplog.set_level(logging.WARNING)
    forged = "client-chosen-request-id"
    response = client.post("/wallet/challenge",
                           json={"address": conflicting_address(app), "request_id": forged},
                           headers={"X-Request-ID": forged})
    body = response.get_json()
    assert response.status_code == 409
    assert REQUEST_ID.match(body["request_id"]) and body["request_id"] != forged
    assert forged not in response.get_data(as_text=True)
    assert forged not in caplog.text
    assert only_record(caplog)["request_id"] == body["request_id"]


def test_remaining_wallet_logs_redact_wallet_and_account_material(app, client, caplog, monkeypatch):
    login(client, "other")
    account = Account.create("Synthetic redaction check")
    message, payload = signed_challenge(client, account)
    with app.app_context():
        nonce = db.session.get(WalletChallenge, 4).nonce
    original = Account.recover_message
    caplog.set_level(logging.WARNING)

    def replace_while_signing(*args, **kwargs):
        db.session.get(WalletChallenge, 4).nonce = "e" * 32
        db.session.commit()
        return original(*args, **kwargs)

    monkeypatch.setattr(Account, "recover_message", replace_while_signing)
    assert client.post("/wallet/verify", json=payload).status_code == 409
    assert_absent(caplog.text, [account.address, nonce, message, payload["signature"],
                                "DailyHelper Wallet Verification", "Nonce:",
                                "other@example.com", "alice@example.com", "before123"])
    record = only_record(caplog)
    assert set(record) == {"event", "action", "outcome", "status", "code", "request_id", "user_id"}


def test_remaining_wallet_normal_flow_and_400_unchanged(app, client, caplog):
    login(client, "other")
    caplog.set_level(logging.WARNING)
    account = Account.create("Synthetic happy path")
    message, payload = signed_challenge(client, account)
    assert REQUEST_ID.match(message.split("Nonce: ")[1].split("\n")[0])

    verified = client.post("/wallet/verify", json=payload)
    assert verified.status_code == 200 and verified.get_json()["ok"] is True
    with app.app_context():
        link = WalletLink.query.filter_by(user_id=4).one()
        assert link.address == account.address and link.verified_at is not None
        assert db.session.get(WalletChallenge, 4) is None

    assert client.post("/wallet/verify", json=payload).status_code == 400
    assert client.post("/wallet/challenge", json={"address": "not-an-address"}).status_code == 400
    assert client.post("/wallet/disconnect").status_code == 200
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count() == 0
    assert security_records(caplog) == []

import hashlib
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import re
import secrets
import sqlite3
import socket

import pytest
from extensions import db
from models import (User, PasswordResetToken, HelpRequest, HelpOffer, Payment,
                    WalletLink, Block, Statement, Notification, AdminResolutionNote)


def login(client, name="alice", remember=False):
    return client.post("/login", data={"email": f"{name}@example.com", "password": "before123", "remember_me": "y" if remember else ""})


def recovery(app):
    deliveries = []
    app.config.update(PASSWORD_RESET_ENABLED=True,
        PASSWORD_RESET_ORIGIN="https://recovery.example.com",
        PASSWORD_RESET_DELIVERY=lambda email, link: deliveries.append((email, link)))
    return deliveries


def issue(app, client):
    delivery = recovery(app)
    response = client.post("/forgot-password", data={"email": "alice@example.com"}, follow_redirects=True)
    assert len(delivery) == 1
    raw = delivery[0][1].rsplit("/", 1)[1]
    assert raw not in response.get_data(as_text=True)
    return raw


def reset(client, raw, password="after123"):
    return client.post("/reset-password/" + raw, data={"password": password, "confirm_password": password})


def money_snapshot(app):
    with app.app_context():
        return {model.__tablename__: [tuple(getattr(row, c.name) for c in model.__table__.columns)
                for row in model.query.order_by(model.id).all()]
                for model in [HelpRequest, HelpOffer, Payment, WalletLink]}


def note_data(key=None):
    return {"outcome": "pay_helper", "admin_reason": "Synthetic manual opinion; no settlement",
            "request_key": key or secrets.token_hex(32)}


def csrf(client, path):
    body = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token"[^>]*value="([^"]+)"', body).group(1)


def test_isolation_guards_and_explicit_config(app, monkeypatch):
    assert ".test-output" in app.config["SQLALCHEMY_DATABASE_URI"]
    assert not app.config["ETH_RPC_URL"] and not app.config["ETH_SIGNER_PRIVATE_KEY"]
    with pytest.raises(RuntimeError, match="Network disabled"):
        socket.create_connection(("127.0.0.1", 9))
    from tests import conftest as guards
    import secrets
    protected = guards.TEST_ROOT / ("synthetic-canary-" + secrets.token_hex(8))
    protected.mkdir()
    canary = protected / "synthetic.sqlite"
    canary.write_bytes(b"Synthetic protected file; never original database bytes")
    with monkeypatch.context() as patch:
        patch.setattr(guards, "CANARY_ROOT", protected)
        with pytest.raises(RuntimeError, match="Protected project access"):
            open(canary, "rb")
    with pytest.raises(RuntimeError, match="Database must"):
        sqlite3.connect(guards.ROOT / ("synthetic-outside-allowed-db-root-" + secrets.token_hex(8) + ".sqlite"))


def test_factory_overrides_before_dotenv_db_and_rpc(app, monkeypatch):
    import app as factory_module
    def fail_dotenv(*a, **kw):
        raise AssertionError("dotenv must not run")
    monkeypatch.setattr("dotenv.load_dotenv", fail_dotenv)
    seen = []
    monkeypatch.setattr(factory_module, "init_web3", lambda url: seen.append(url))
    cfg = dict(app.config)
    cfg["AUTO_CREATE_SCHEMA"] = False
    isolated = factory_module.create_app(cfg, load_env=False)
    assert seen == [""]
    with isolated.app_context():
        db.engine.dispose()


def test_f01_default_closed_uniform_no_token(app, client):
    app.config["WTF_CSRF_ENABLED"] = True
    a = client.post("/forgot-password", data={"email": "alice@example.com", "csrf_token": csrf(client, "/forgot-password")}, follow_redirects=True)
    b = client.post("/forgot-password", data={"email": "missing@example.com", "csrf_token": csrf(client, "/forgot-password")}, follow_redirects=True)
    assert a.status_code == b.status_code == 200
    assert a.data == b.data
    with app.app_context():
        assert PasswordResetToken.query.count() == 0
    assert b"/reset-password/" not in a.data


def test_f01_delivery_digest_and_legitimate_reset(app, client):
    raw = issue(app, client)
    with app.app_context():
        row = PasswordResetToken.query.one()
        assert row.token == hashlib.sha256(raw.encode()).hexdigest()
        assert row.token != raw and row.token_format == "sha256-v1"
    result = reset(client, raw)
    assert result.status_code == 302 and result.location.endswith("/login")
    with app.app_context():
        user = db.session.get(User, 2)
        assert user.check_password("after123") and user.auth_version == 2
        assert PasswordResetToken.query.one().used


@pytest.mark.parametrize("mode", ["expired", "replay", "legacy"])
def test_f01_invalid_tokens(app, client, mode):
    raw = issue(app, client)
    if mode == "replay":
        assert reset(client, raw).location.endswith("/login")
    else:
        with app.app_context():
            row = PasswordResetToken.query.one()
            if mode == "expired":
                row.created_at = datetime.now(timezone.utc) - timedelta(hours=2)
            else:
                row.token = raw
                row.token_format = "legacy-disabled"
            db.session.commit()
    response = reset(client, raw, "attacker456")
    assert response.location.endswith("/forgot-password")
    with app.app_context():
        assert not db.session.get(User, 2).check_password("attacker456")


def test_f01_host_delivery_failure_and_throttle(app, client):
    calls = recovery(app)
    client.post("/forgot-password", data={"email": "alice@example.com"}, headers={"Host": "hostile.example.com"})
    assert calls[0][1].startswith("https://recovery.example.com/reset-password/")
    client.post("/forgot-password", data={"email": "alice@example.com"})
    assert len(calls) == 1
    def broken(email, link):
        raise RuntimeError(link)
    app.config["PASSWORD_RESET_DELIVERY"] = broken
    client.post("/forgot-password", data={"email": "bob@example.com"})
    with app.app_context():
        assert PasswordResetToken.query.filter_by(user_id=3).one().used


def test_f01_reset_invalidates_sessions_remember_and_outstanding_tokens(app, client):
    old = app.test_client()
    login(old, remember=True)
    remember = old.get_cookie("remember_token").value
    raw = issue(app, client)
    assert reset(client, raw).location.endswith("/login")
    assert old.get("/dashboard").status_code == 302
    restored = app.test_client()
    restored.set_cookie("remember_token", remember)
    assert restored.get("/dashboard").status_code == 302
    legacy = app.test_client()
    with legacy.session_transaction() as sess:
        sess["_user_id"] = "2"
        sess["_fresh"] = True
    assert legacy.get("/dashboard").status_code == 302


def test_f01_concurrent_consumption_once(app, client):
    raw = issue(app, client)
    def consume(password):
        with app.test_client() as c:
            return reset(c, raw, password).location
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(consume, ["parallel111", "parallel222"]))
    assert sum(url.endswith("/login") for url in results) == 1
    with app.app_context():
        user = db.session.get(User, 2)
        assert user.auth_version == 2
        assert user.check_password("parallel111") != user.check_password("parallel222")


def test_f01_reset_revokes_other_outstanding_digest_tokens(app, client):
    raw = issue(app, client)
    second = secrets.token_urlsafe(32)
    with app.app_context():
        db.session.add(PasswordResetToken(user_id=2, token=hashlib.sha256(second.encode()).hexdigest(), token_format="sha256-v1"))
        db.session.commit()
    assert reset(client, raw).location.endswith("/login")
    assert reset(client, second, "shouldFail123").location.endswith("/forgot-password")
    with app.app_context():
        assert PasswordResetToken.query.filter_by(used=False).count() == 0


@pytest.mark.parametrize("origin", ["", "http://unsafe.example.com", "https://user@unsafe.example.com", "https://safe.example.com/path"])
def test_f01_missing_or_unsafe_delivery_config_stays_closed(app, client, origin):
    calls = recovery(app)
    app.config["PASSWORD_RESET_ORIGIN"] = origin
    assert client.post("/forgot-password", data={"email": "alice@example.com"}).status_code == 302
    assert calls == []
    with app.app_context():
        assert PasswordResetToken.query.count() == 0


def test_f05_state_race_returns_conflict_without_partial_audit(app, client, monkeypatch):
    from sqlalchemy.sql.dml import Update
    login(client, "admin")
    with app.app_context():
        engine = db.engine
    original_execute = db.session.execute
    def racing_execute(stmt, *args, **kwargs):
        if isinstance(stmt, Update) and stmt.table.name == "help_requests":
            with engine.begin() as conn:
                conn.execute(HelpRequest.__table__.update().where(HelpRequest.id == 1).values(status="completed"))
        return original_execute(stmt, *args, **kwargs)
    monkeypatch.setattr(db.session, "execute", racing_execute)
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=note_data()).status_code == 409
    with app.app_context():
        assert AdminResolutionNote.query.count() == 0
        assert Statement.query.filter_by(kind="admin_resolution_note").count() == 0
        assert Notification.query.filter_by(kind="admin_resolution_note").count() == 0


def test_change_password_revokes_all_old_sessions(app, client):
    peer = app.test_client()
    login(peer, remember=True)
    login(client)
    response = client.post("/settings/password", data={"current_password": "before123", "new_password": "after456", "confirm_password": "after456"})
    assert response.location.endswith("/login")
    assert peer.get("/dashboard").status_code == 302
    assert client.get("/dashboard").status_code == 302
    with app.app_context():
        assert db.session.get(User, 2).check_password("after456")


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_f02_stored_name_in_accept_flash_is_text(app, client):
    payload = '<img src=x onerror="window.pwned=1">'
    with app.app_context():
        db.session.get(User, 3).full_name = payload
        task = db.session.get(HelpRequest, 1)
        task.price, task.is_volunteer, task.status = 0, True, "open"
        db.session.get(HelpOffer, 1).status = "pending"
        db.session.commit()
    login(client)
    r = client.post("/requests/1", data={"submit": "接受帮助", "offer_id": "1"}, follow_redirects=True)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "&lt;img" in body and payload not in body
    assert "已接受来自 &lt;img" in body
    parser = Tags(); parser.feed(body)
    assert not any(attrs.get("onerror") == "window.pwned=1" for tag, attrs in parser.tags)
    with app.app_context():
        assert db.session.get(HelpOffer, 1).status == "accepted"


def test_f02_blacklist_link_still_usable(app, client):
    with app.app_context():
        db.session.get(User, 2).is_blacklisted = True
        db.session.commit()
    body = login(client).headers["Location"]
    r = client.get(body, follow_redirects=True)
    assert 'href="/appeal"' in r.get_data(as_text=True)


@pytest.mark.parametrize("name", [None, "alice", "admin"])
def test_f03_public_anchor_closed_even_with_valid_csrf(app, client, name, monkeypatch):
    import eth_account
    def forbidden(*args, **kwargs):
        pytest.fail("No signing is allowed")
    monkeypatch.setattr(eth_account.Account, "sign_transaction", forbidden)
    if name:
        login(client, name)
    app.config["WTF_CSRF_ENABLED"] = True
    token = csrf(client, "/forgot-password")
    response = client.post("/web3", data={"anchor_text": "arbitrary", "csrf_token": token})
    assert response.status_code == 405
    assert 'name="anchor_text"' not in client.get("/web3").get_data(as_text=True)


def test_f03_all_server_signers_fail_before_rpc(app, monkeypatch):
    import web3_service
    from merkle_service import update_merkle_root_onchain
    def forbidden(*args, **kwargs):
        pytest.fail("RPC/key access reached from a closed signer")
    monkeypatch.setattr(web3_service, "get_web3", forbidden)
    monkeypatch.setattr(web3_service.Account, "from_key", forbidden)
    with app.app_context():
        app.config.update(ETH_SIGNER_PRIVATE_KEY="not-a-real-key", BLOCKCHAIN_ANCHOR_AUTO=True)
        with pytest.raises(RuntimeError, match="平台代付签名已关闭"):
            web3_service.submit_anchor_transaction("anything")
        assert update_merkle_root_onchain(app)["success"] is False


def test_f03_business_paths_still_close_under_auto_override(app, client, monkeypatch):
    import web3_service
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected signer/RPC path")
    monkeypatch.setattr(web3_service.Account, "sign_transaction", forbidden)
    app.config["BLOCKCHAIN_ANCHOR_AUTO"] = True
    login(client)
    assert client.post("/blockchain/reputation/anchor").status_code == 302
    with app.app_context():
        from blockchain_service import anchor_block
        block = Block(index=0, hash="a"*64)
        db.session.add(block); db.session.commit()
        assert anchor_block(block, 1) is None
    admin = app.test_client(); login(admin, "admin")
    assert admin.post("/admin/sbt").status_code == 200


def test_f03_free_completion_works_without_attempting_sponsored_anchor(app, client, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Disabled anchoring must not be attempted")
    monkeypatch.setattr("routes.features.submit_anchor_transaction", forbidden)
    with app.app_context():
        req = db.session.get(HelpRequest, 1)
        req.status, req.price, req.is_volunteer = "in_progress", 0, True
        db.session.commit()
    login(client)
    result = client.post("/requests/1", data={"submit": "标记为已完成"}, follow_redirects=True)
    assert result.status_code == 200
    assert "平台代付存证已暂停" in result.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(HelpRequest, 1).status == "completed"
        assert db.session.get(HelpOffer, 1).status == "completed"
        record = Statement.query.filter_by(kind="task_completed").one()
        assert record.payload["onchain_anchor_state"] == "disabled"
        assert record.payload["onchain_tx_hash"] is None


def test_paid_completion_still_requires_escrow_result(app, client):
    with app.app_context():
        db.session.get(HelpRequest, 1).status = "in_progress"
        db.session.commit()
    login(client)
    before = money_snapshot(app)
    assert client.post("/requests/1", data={"submit": "标记为已完成"}).status_code == 302
    assert money_snapshot(app) == before


@pytest.mark.parametrize("outcome", ["pay_helper", "refund_requester"])
@pytest.mark.parametrize("existing_payment", [True, False])
def test_f05_manual_note_atomic_idempotent_no_money_changes(app, client, outcome, existing_payment):
    if not existing_payment:
        with app.app_context():
            Payment.query.delete(); db.session.commit()
    login(client, "admin")
    before = money_snapshot(app)
    payload = note_data()
    payload["outcome"] = outcome
    payload["admin_reason"] = 'Synthetic <img src=x onerror="pwned=2"> opinion'
    for _ in range(2):
        assert client.post("/admin/escrow-monitor/1/force-resolve", data=payload).status_code == 302
    assert money_snapshot(app) == before
    with app.app_context():
        assert AdminResolutionNote.query.count() == 1
        assert Statement.query.filter_by(kind="admin_resolution_note").count() == 1
        assert Notification.query.filter_by(kind="admin_resolution_note").count() == 2
        assert Statement.query.filter_by(kind="admin_resolution_note").one().payload["settlement_confirmed"] is False
    for name in ["admin", "alice", "bob"]:
        viewer = app.test_client(); login(viewer, name)
        body = viewer.get("/requests/1").get_data(as_text=True)
        assert "管理员人工处理意见" in body and "不代表打款" in body
        assert "Synthetic &lt;img" in body
        assert payload["admin_reason"] not in body
    stranger = app.test_client(); login(stranger, "other")
    assert "Synthetic &lt;img" not in stranger.get("/requests/1").get_data(as_text=True)


@pytest.mark.parametrize("failure", ["audit", "notification", "commit"])
def test_f05_failure_rolls_back_all(app, client, monkeypatch, failure):
    login(client, "admin")
    before = money_snapshot(app)
    def broken(*a, **kw):
        raise RuntimeError("Injected synthetic failure")
    if failure == "audit":
        monkeypatch.setattr("routes.admin.stage_statement", broken)
    elif failure == "notification":
        monkeypatch.setattr("routes.admin.notify", broken)
    else:
        monkeypatch.setattr(db.session, "commit", broken)
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=note_data()).status_code == 503
    assert money_snapshot(app) == before
    with app.app_context():
        assert AdminResolutionNote.query.count() == 0
        assert Statement.query.filter_by(kind="admin_resolution_note").count() == 0
        assert Notification.query.filter_by(kind="admin_resolution_note").count() == 0


def test_f05_conflicting_key_and_missing_offer_leave_no_effect(app, client):
    login(client, "admin")
    payload = note_data()
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=payload).status_code == 302
    payload["outcome"] = "refund_requester"
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=payload).status_code == 409
    with app.app_context():
        db.session.get(HelpOffer, 1).status = "rejected"; db.session.commit()
    before = money_snapshot(app)
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=note_data()).status_code == 409
    assert money_snapshot(app) == before
    with app.app_context():
        assert AdminResolutionNote.query.count() == 1


def test_f05_concurrent_same_submission_one_atomic_effect(app):
    clients = [app.test_client(), app.test_client()]
    for client in clients:
        login(client, "admin")
    payload = note_data()
    before = money_snapshot(app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda c: c.post("/admin/escrow-monitor/1/force-resolve", data=payload).status_code, clients))
    assert codes == [302, 302]
    assert money_snapshot(app) == before
    with app.app_context():
        assert AdminResolutionNote.query.count() == 1
        assert Notification.query.filter_by(kind="admin_resolution_note").count() == 2


def test_admin_permissions_and_csrf(app, client):
    assert client.post("/admin/users/2/delete").status_code == 302
    login(client)
    assert client.post("/admin/users/3/delete").status_code == 302
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=note_data()).status_code == 302
    client.get("/logout"); login(client, "admin")
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post("/admin/users/2/delete").status_code == 400
    assert client.post("/admin/escrow-monitor/1/force-resolve", data=note_data()).status_code == 400


def test_f08_deactivate_preserves_paid_task_wallet_and_sealed_evidence(app, client):
    owner = app.test_client(); login(owner, remember=True)
    remember = owner.get_cookie("remember_token").value
    with app.app_context():
        from blockchain_service import _calc_block_hash
        stamp = datetime(2026, 1, 1, 0, 0, 0)
        block = Block(index=0, hash="c"*64, prev_hash=None, created_at=stamp)
        db.session.add(block); db.session.flush()
        st = Statement(kind="preserved", user_id=2, payload={"proof": "synthetic"}, block_id=block.id, created_at=stamp)
        db.session.add(st); db.session.flush()
        block.hash = _calc_block_hash(block.index, block.prev_hash, [st], block.created_at)
        db.session.commit()
        old_statement = tuple(getattr(st, c.name) for c in Statement.__table__.columns)
        old_block = tuple(getattr(block, c.name) for c in Block.__table__.columns)
    before = money_snapshot(app)
    login(client, "admin")
    assert client.post("/admin/users/2/delete").status_code == 302
    assert client.post("/admin/users/2/delete").status_code == 302
    assert money_snapshot(app) == before
    with app.app_context():
        u = db.session.get(User, 2)
        assert u.disabled_at is not None and u.auth_version == 2
        st = Statement.query.filter_by(kind="preserved").one()
        assert tuple(getattr(st, c.name) for c in Statement.__table__.columns) == old_statement
        block = db.session.get(Block, st.block_id)
        assert tuple(getattr(block, c.name) for c in Block.__table__.columns) == old_block
        assert _calc_block_hash(block.index, block.prev_hash, [st], block.created_at) == block.hash
        assert Statement.query.filter_by(kind="admin_deactivate_user").count() == 1
    assert owner.get("/dashboard").status_code == 302
    restored = app.test_client(); restored.set_cookie("remember_token", remember)
    assert restored.get("/dashboard").status_code == 302
    fresh = app.test_client(); login(fresh)
    assert fresh.get("/dashboard").status_code == 302
    helper = app.test_client(); login(helper, "bob")
    assert helper.get("/requests/1").status_code == 200


def test_f08_deactivation_audit_failure_rolls_back(app, client, monkeypatch):
    login(client, "admin")
    def broken(*a, **kw):
        raise RuntimeError("Injected audit failure")
    monkeypatch.setattr("routes.admin.stage_statement", broken)
    assert client.post("/admin/users/2/delete").status_code == 503
    with app.app_context():
        assert db.session.get(User, 2).disabled_at is None
        assert db.session.get(User, 2).auth_version == 1
    assert client.post("/admin/users/1/delete").status_code == 400


def test_wallet_conflict_is_distinct_from_positive_challenge(app, client):
    with app.app_context():
        db.session.get(WalletLink, 1).verified_at = datetime.now(timezone.utc)
        db.session.commit()
    login(client)
    result = client.post("/wallet/challenge", json={"address": "0x"+"33"*20})
    assert result.status_code == 409
    unbound = app.test_client(); login(unbound, "other")
    assert unbound.post("/wallet/challenge", json={"address": "0x"+"44"*20}).status_code == 200


def test_additive_upgrade_invalidates_legacy_preserves_rows_and_repeats(app):
    from tests.conftest import TEST_ROOT
    from schema_upgrade_p1 import upgrade
    path = TEST_ROOT / (secrets.token_hex(12) + "-legacy.sqlite")
    with sqlite3.connect(path) as conn:
        conn.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY,password_hash TEXT NOT NULL);
            CREATE TABLE help_requests(id INTEGER PRIMARY KEY,user_id INTEGER REFERENCES users(id),status TEXT);
            CREATE TABLE password_reset_tokens(id INTEGER PRIMARY KEY,user_id INTEGER REFERENCES users(id),token TEXT,used BOOL);
            INSERT INTO users VALUES(1,'synthetic-password-hash');
            INSERT INTO help_requests VALUES(1,1,'disputed');
            INSERT INTO password_reset_tokens VALUES(1,1,'old-public-token',0);""")
        upgrade(conn); upgrade(conn)
        assert conn.execute("SELECT auth_version,disabled_at,password_hash FROM users").fetchone() == (1,None,'synthetic-password-hash')
        assert conn.execute("SELECT used,token_format FROM password_reset_tokens").fetchone() == (1,'legacy-disabled')
        assert conn.execute("SELECT status FROM help_requests").fetchone() == ('disputed',)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_full_frozen_legacy_schema_upgrade_and_application_read(app):
    """Rebuild schema from the frozen ORIGINAL models, using synthetic rows only."""
    from tests.conftest import TEST_ROOT, ROOT
    from flask_sqlalchemy import SQLAlchemy
    from sqlalchemy import create_engine, inspect
    from schema_upgrade_p1 import upgrade
    from app import create_app
    import types
    import sys

    legacy = types.ModuleType("frozen_legacy_models")
    legacy.db = SQLAlchemy()
    sys.modules[legacy.__name__] = legacy
    frozen = ROOT / "tests" / "fixtures" / "reference" / "pre-first-batch-models.py"
    source = frozen.read_text(encoding="utf-8").replace("from extensions import db", "")
    exec(compile(source, str(frozen), "exec"), legacy.__dict__)
    target = TEST_ROOT / (secrets.token_hex(12) + "-full-legacy.sqlite")
    uri = "sqlite:///" + target.as_posix()
    engine = create_engine(uri)
    legacy.db.metadata.create_all(engine)
    with app.app_context(), engine.begin() as dest:
        for table in legacy.db.metadata.sorted_tables:
            current = db.metadata.tables[table.name]
            rows = [{k: v for k, v in row._mapping.items() if k in table.c}
                    for row in db.session.execute(current.select()).all()]
            if rows:
                dest.execute(table.insert(), rows)
        dest.execute(legacy.PasswordResetToken.__table__.insert(), {
            "user_id": 2, "token": "old-public-link", "used": False})
    engine.dispose()
    with sqlite3.connect(target) as conn:
        preserved = {name: conn.execute("SELECT * FROM " + name).fetchall()
                     for name in ["help_requests", "help_offers", "payments", "wallet_links", "statements", "blocks"]}
        upgrade(conn)
        upgrade(conn)
        for name, before in preserved.items():
            assert conn.execute("SELECT * FROM " + name).fetchall() == before
    cfg = dict(app.config)
    cfg.update(SQLALCHEMY_DATABASE_URI=uri, AUTO_CREATE_SCHEMA=False)
    upgraded = create_app(cfg, load_env=False)
    with upgraded.app_context():
        assert db.session.get(User, 2).auth_version == 1
        assert PasswordResetToken.query.one().used
        assert AdminResolutionNote.query.count() == 0
        db.session.remove(); db.engine.dispose()
    c = upgraded.test_client()
    assert login(c).status_code == 302
    assert c.get("/dashboard").status_code == 200


def test_schema_upgrade_rolls_back_on_inconsistent_legacy_foreign_key(app):
    from tests.conftest import TEST_ROOT
    from schema_upgrade_p1 import upgrade
    path = TEST_ROOT / (secrets.token_hex(12) + "-invalid.sqlite")
    with sqlite3.connect(path) as conn:
        conn.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY,password_hash TEXT);
            CREATE TABLE help_requests(id INTEGER PRIMARY KEY,user_id INTEGER REFERENCES users(id));
            CREATE TABLE password_reset_tokens(id INTEGER PRIMARY KEY,user_id INTEGER REFERENCES users(id),token TEXT,used BOOL);
            INSERT INTO password_reset_tokens VALUES(1,999,'synthetic-invalid-fk',0);""")
        with pytest.raises(ValueError, match="Foreign key violations"):
            upgrade(conn)
        assert "auth_version" not in {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        assert conn.execute("SELECT used FROM password_reset_tokens").fetchone() == (0,)

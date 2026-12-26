"""All tests use synthetic data; install guards before importing application code."""
import json
import os
from pathlib import Path
import sys
import uuid

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = ROOT / ".test-output"
TEST_ROOT.mkdir(exist_ok=True)
ORIGINAL = Path("D:/bise/xccom").resolve()
CANARY_ROOT = None  # Tests may protect a synthetic file without probing the original.
EVENTS = {"network_denied": 0, "original_access_denied": 0, "database_connections": [],
          "guard_canary_denied": 0, "network_denial_events": [], "transaction_sign_attempts": 0, "broadcast_attempts": 0}

for key in ("ETH_RPC_URL", "ETH_SIGNER_PRIVATE_KEY", "KIMI_API_KEY"):
    os.environ[key] = ""
os.environ["SECRET_KEY"] = "isolated-synthetic-secret-only"
os.environ["DATABASE_URL"] = "sqlite:///" + (TEST_ROOT / "unconfigured.sqlite").as_posix()
os.environ["BLOCKCHAIN_ANCHOR_AUTO"] = "false"


def audit(event, args):
    if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo", "socket.sendto", "socket.bind"}:
        EVENTS["network_denied"] += 1
        EVENTS["network_denial_events"].append(event)
        raise RuntimeError("Network disabled in isolated tests")
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        path = Path(os.fsdecode(args[0])).resolve()
        # Keep original protection continuously active, including during the
        # synthetic canary test. Both use the same predicate and rejection path.
        for root, counter in [(ORIGINAL, "original_access_denied"), (CANARY_ROOT, "guard_canary_denied")]:
            if root is not None and path.is_relative_to(root):
                EVENTS[counter] += 1
                raise RuntimeError("Protected project access disabled in isolated tests")
    if event == "sqlite3.connect":
        raw = str(args[0])
        if raw == ":memory:":
            return
        if raw.startswith("file:"):
            from urllib.parse import unquote, urlsplit
            raw = unquote(urlsplit(raw).path).lstrip("/")
        path = Path(raw).resolve()
        if not path.is_relative_to(TEST_ROOT):
            raise RuntimeError("Database must be inside the copy's .test-output")
        EVENTS["database_connections"].append(str(path))


sys.addaudithook(audit)
import dotenv
dotenv.load_dotenv = lambda *a, **kw: False

import pytest
from app import create_app
from extensions import db


@pytest.fixture(autouse=True)
def forbid_transaction_signing_and_broadcast(monkeypatch):
    from eth_account import Account
    from web3.eth import Eth
    def no_sign(*args, **kwargs):
        EVENTS["transaction_sign_attempts"] += 1
        pytest.fail("Transaction signing is forbidden in isolated tests")
    def no_broadcast(*args, **kwargs):
        EVENTS["broadcast_attempts"] += 1
        pytest.fail("Transaction broadcasting is forbidden in isolated tests")
    monkeypatch.setattr(Account, "sign_transaction", no_sign)
    monkeypatch.setattr(Eth, "send_raw_transaction", no_broadcast)
    monkeypatch.setattr(Eth, "send_transaction", no_broadcast)


def new_app():
    return create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False,
        "AUTO_CREATE_SCHEMA": True,
        "EVIDENCE_STORAGE_DIR": str(TEST_ROOT / ("evidence-" + uuid.uuid4().hex)),
        "SQLALCHEMY_DATABASE_URI": "sqlite:///" + (TEST_ROOT / (uuid.uuid4().hex + ".sqlite")).as_posix(),
        "SECRET_KEY": "isolated-synthetic-secret-only", "ETH_RPC_URL": "",
        "ETH_SIGNER_PRIVATE_KEY": "", "KIMI_API_KEY": "", "BLOCKCHAIN_ANCHOR_AUTO": False,
        "PASSWORD_RESET_ENABLED": False, "PASSWORD_RESET_DELIVERY": None,
        "PASSWORD_RESET_ORIGIN": "", "BLOCK_SIZE": 10000,
    }, load_env=False)


@pytest.fixture(scope="module")
def demo_app():
    application = new_app()
    import seed_demo_data
    old_factory = seed_demo_data.create_app
    try:
        seed_demo_data.create_app = lambda: application
        seed_demo_data.seed()
    finally:
        seed_demo_data.create_app = old_factory
    with application.app_context():
        from models import User
        user = User(username="unbound", email="unbound@test.com")
        user.set_password("test123")
        db.session.add(user)
        db.session.commit()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture()
def app():
    application = new_app()
    from models import User, HelpRequest, HelpOffer, Payment, WalletLink
    with application.app_context():
        for name in ["admin", "alice", "bob", "other"]:
            user = User(username=name, email=f"{name}@example.com", user_type="admin" if name == "admin" else "user")
            user.set_password("before123")
            db.session.add(user)
        db.session.flush()
        task = HelpRequest(user_id=2, title="Synthetic paid task", description="Only test data", price=0.1, status="disputed")
        db.session.add(task)
        db.session.flush()
        db.session.add(HelpOffer(request_id=task.id, helper_id=3, status="accepted"))
        db.session.add(Payment(request_id=task.id, requester_id=2, helper_id=3, recipient_address="0x"+"11"*20, amount=0.1))
        db.session.add(WalletLink(user_id=2, address="0x"+"22"*20))
        db.session.commit()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture()
def client(app):
    return app.test_client()


def pytest_sessionfinish(session, exitstatus):
    EVENTS["exitstatus"] = int(exitstatus)
    EVENTS["source_root"] = str(ROOT)
    EVENTS["imported_project_files"] = sorted({
        str(Path(m.__file__).resolve()) for m in list(sys.modules.values())
        if getattr(m, "__file__", None) and Path(m.__file__).resolve().is_relative_to(ROOT)})
    (TEST_ROOT / "isolation-evidence.json").write_text(json.dumps(EVENTS, ensure_ascii=False, indent=2), encoding="utf-8")

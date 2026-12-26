"""All receipts, addresses, block hashes and amounts here are synthetic fixtures."""
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import secrets
import sqlite3
from types import SimpleNamespace
import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_abi import encode
from hexbytes import HexBytes
from eth_utils import event_abi_to_log_topic
from web3 import Web3
from extensions import db
from models import (WalletLink, WalletChallenge, HelpRequest, HelpOffer, User,
                    Payment, EscrowBinding, EscrowSyncEvent, Statement, Notification)
from escrow_service import contract_abi, escrow_key
from tests.test_p1_security import login

CONTRACT = Web3.to_checksum_address("0x" + "a1"*20)
REQUESTER = Web3.to_checksum_address("0x" + "b1"*20)
HELPER = Web3.to_checksum_address("0x" + "c1"*20)
OTHER = Web3.to_checksum_address("0x" + "d1"*20)
CHAIN = 11155111
AMOUNT = 10**17


def snapshot(app):
    with app.app_context():
        return {m.__tablename__: [tuple(getattr(row, c.name) for c in m.__table__.columns) for row in m.query.order_by(list(m.__table__.primary_key)[0]).all()]
                for m in [HelpRequest, HelpOffer, Payment, EscrowBinding, EscrowSyncEvent, Statement, Notification]}


class FakeChain:
    def __init__(self):
        self.eth = self
        self.chain_id, self.block_number, self.version = CHAIN, 1000, 3
        self.receipts, self.transactions, self.states, self.blocks, self.outcomes = {}, {}, {}, {}, {}
        self.terms, self.timestamps = {}, {}
        self.real = Web3().eth.contract(address=CONTRACT, abi=contract_abi())
        self.events = self.real.events
        self.functions = self
        self.key = escrow_key(CHAIN, CONTRACT, REQUESTER, 1)
        self.counter = 0
    def is_connected(self): return True
    def contract(self, **kwargs): return self
    def protocolVersion(self): return SimpleNamespace(call=lambda: self.version)
    def getEscrow(self, key): return SimpleNamespace(call=lambda block_identifier=None: self.states[(key, block_identifier)])
    def getEscrowTerms(self, key): return SimpleNamespace(call=lambda block_identifier=None: self.terms[(key, block_identifier)])
    def settlementOutcomes(self, key): return SimpleNamespace(call=lambda block_identifier=None: self.outcomes[(key, block_identifier)])
    def get_transaction_receipt(self, tx): return self.receipts[tx]
    def get_transaction(self, tx): return self.transactions[tx]
    def get_block(self, number): return {"hash": self.blocks[number], "timestamp":self.timestamps.get(number,100)}
    def event(self, action, outcome=1, votes=(0,0), key=None, helper=HELPER, requester=REQUESTER, amount=AMOUNT, fee_bps=0, payout=None, disputed=False):
        self.counter += 1
        block = 200 + self.counter
        key = self.key if key is None else key
        tx_hash = "0x" + hashlib.sha256(f"synthetic-tx-{self.counter}".encode()).hexdigest()
        block_hash = HexBytes(hashlib.sha256(f"synthetic-block-{block}".encode()).digest())
        payout = amount-amount*fee_bps//10000 if payout is None and action!='timeout' else amount if payout is None else payout
        terms = [fee_bps, 1+7*86400, 2+14*86400 if action in ('dispute','resolve') or disputed else 0]
        event_name = {"lock":"EscrowCreated", "dispute":"DisputeRaised", "release":"EscrowReleased", "resolve":"DisputeResolved", "timeout":"EscrowTimedOut"}[action]
        args = {"lock":{"escrowId":key,"requester":requester,"helper":helper,"amount":amount,"taskId":1},
                "dispute":{"taskId":key,"raisedBy":requester},
                "release":{"taskId":key,"helper":helper,"amount":payout},
                "resolve":{"taskId":key,"outcome":outcome,"payoutAmount":payout},
                "timeout":{"taskId":key,"requester":requester,"payoutAmount":payout,"disputed":disputed,"deadline":terms[2 if disputed else 1]}}[action]
        abi = next(a for a in contract_abi() if a.get("type")=="event" and a["name"]==event_name)
        indexed = [a for a in abi["inputs"] if a["indexed"]]
        plain = [a for a in abi["inputs"] if not a["indexed"]]
        topics = [HexBytes(event_abi_to_log_topic(abi))] + [HexBytes(encode([a["type"]],[args[a["name"]]])) for a in indexed]
        log = {"address":CONTRACT,"topics":topics,"data":HexBytes(encode([a["type"] for a in plain],[args[a["name"]] for a in plain])),
            "transactionHash":HexBytes(tx_hash),"transactionIndex":0,"blockHash":block_hash,"blockNumber":block,"logIndex":0,"removed":False}
        receipt = {"status":1,"transactionHash":HexBytes(tx_hash),"to":CONTRACT,"blockNumber":block,"blockHash":block_hash,"logs":[log]}
        self.receipts[tx_hash] = receipt
        self.transactions[tx_hash] = {"hash":HexBytes(tx_hash),"to":CONTRACT,"from":requester if action!="resolve" else OTHER,"value":amount if action=="lock" else 0,"chainId":CHAIN}
        self.states[(key, block)] = [requester,helper,amount,{"lock":1,"release":2,"dispute":3,"resolve":4,"timeout":5}[action],1,2,*votes]
        self.terms[(key,block)] = terms
        self.timestamps[block] = terms[2 if disputed else 1] if action=='timeout' else 100
        self.outcomes[(key,block)] = 2 if action=='timeout' else outcome
        self.blocks[block] = block_hash
        return {"task_id":1,"action":action,"tx_hash":tx_hash, **({"offer_id":1} if action=="lock" else {})}


@pytest.fixture()
def chain(app, monkeypatch):
    app.config["ESCROW_CONTRACT_ADDRESS"] = CONTRACT
    with app.app_context():
        Payment.query.delete()
        req = db.session.get(HelpRequest, 1); req.status = "open"
        db.session.get(HelpOffer,1).status = "pending"
        w = db.session.get(WalletLink,1); w.address, w.verified_at = REQUESTER, datetime.now(timezone.utc)
        db.session.add(WalletLink(user_id=3,address=HELPER,verified_at=datetime.now(timezone.utc)))
        db.session.commit()
    fake = FakeChain()
    monkeypatch.setattr("web3_service.get_web3", lambda: fake)
    return fake


def post(client, payload): return client.post("/api/escrow/sync",json=payload)


def prepare_lock_intent(client, payload, amount_wei=AMOUNT):
    prepared=client.post("/api/escrow/lock-intent",json={"task_id":payload["task_id"],
        "offer_id":payload["offer_id"],"expected_amount_wei":str(amount_wei)})
    assert prepared.status_code==200,prepared.get_json()
    recorded=client.post(f"/api/escrow/lock-intent/{payload['task_id']}/broadcast",
        json={"tx_hash":payload["tx_hash"]})
    assert recorded.status_code==200,recorded.get_json()


def bind(client, chain):
    payload = chain.event("lock")
    prepare_lock_intent(client,payload)
    result = post(client,payload)
    assert result.status_code == 200, result.get_json()
    return payload


def test_f06_rechallenge_same_then_different_cannot_erase_verified_binding(app,client):
    with app.app_context():
        w = db.session.get(WalletLink,1); w.verified_at = datetime.now(timezone.utc); address = w.address; stamp = w.verified_at
        db.session.commit()
        stamp = db.session.get(WalletLink,1).verified_at
    login(client)
    assert client.post("/wallet/challenge",json={"address":address}).status_code == 200
    assert client.post("/wallet/challenge",json={"address":OTHER}).status_code == 409
    assert client.post("/wallet/disconnect").status_code == 409
    with app.app_context():
        w = db.session.get(WalletLink,1)
        assert w.address == address and w.verified_at == stamp
        assert db.session.get(WalletChallenge,2).address == address


def signed_challenge(client, account):
    response = client.post("/wallet/challenge",json={"address":account.address})
    assert response.status_code == 200
    signature = Account.sign_message(encode_defunct(text=response.get_json()["message"]),account.key).signature.hex()
    return {"address":account.address,"signature":signature}


def test_f06_normal_reconnect_replay_and_pending_does_not_reserve(app,client):
    login(client,"other")
    account = Account.create("Synthetic personal-message-only test")
    payload = signed_challenge(client,account)
    with app.app_context():
        assert WalletLink.query.filter_by(address=account.address).count() == 0
    assert client.post("/wallet/verify",json=payload).status_code == 200
    assert client.post("/wallet/verify",json=payload).status_code == 400
    again = signed_challenge(client,account)
    assert client.post("/wallet/verify",json=again).status_code == 200


def test_f06_verify_rechecks_task_activated_while_signing(app,client):
    login(client,"other")
    account = Account.create("Synthetic changed-state challenge")
    payload = signed_challenge(client,account)
    with app.app_context():
        db.session.add(HelpRequest(user_id=4,title="Synthetic activated",description="Only fixture",price=1,status="in_progress")); db.session.commit()
    assert client.post("/wallet/verify",json=payload).status_code == 409
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count() == 0


@pytest.mark.parametrize("failure",["expired","domain","replaced"])
def test_f06_expiry_domain_and_nonce(app,client,failure):
    login(client,"other")
    account = Account.create("Synthetic nonce tests")
    payload = signed_challenge(client,account)
    if failure=="expired":
        with app.app_context():
            db.session.get(WalletChallenge,4).issued_at = datetime.now(timezone.utc)-timedelta(minutes=11);db.session.commit()
    elif failure=="replaced":
        signed_challenge(client,account)
    if failure=="domain":
        # Keep the same authenticated session so the domain check is reached.
        with app.test_request_context():
            signer=app.session_interface.get_signing_serializer(app)
        with client.session_transaction() as session:
            cookie=signer.dumps(dict(session))
        client.set_cookie(app.config["SESSION_COOKIE_NAME"],cookie,domain="other.example.com")
    result = client.post("/wallet/verify",json=payload,headers={"Host":"other.example.com"} if failure=="domain" else {})
    assert result.status_code == 400


def test_f07_lock_release_exact_binding_and_idempotency(app,client,chain):
    login(client)
    payload = bind(client,chain)
    assert post(client,payload).get_json()["idempotent"]
    with app.app_context():
        b = EscrowBinding.query.one()
        assert b.offer_id == 1 and b.helper_id == 3 and b.escrow_key == str(chain.key)
        # Historical settlement must not depend on current wallet rows.
        WalletLink.query.delete(); db.session.commit()
    terminal = chain.event("release")
    assert post(client,terminal).status_code == 200
    assert post(client,terminal).get_json()["idempotent"]
    with app.app_context():
        pay = Payment.query.one()
        assert pay.helper_id == 3 and pay.recipient_address == HELPER and pay.status == "paid"
        assert pay.tx_hash == terminal["tx_hash"]
        assert EscrowSyncEvent.query.count() == 2
        assert db.session.get(HelpRequest,1).status == "completed"
        assert Statement.query.filter_by(kind="escrow_release").count() == 1
    receipt=client.get("/api/escrow/receipt/1")
    assert receipt.status_code==200 and receipt.get_json()["recipient"]==HELPER
    assert receipt.get_json()["payout_wei"]==str(AMOUNT)


def test_f07_prebroadcast_intent_blocks_cancel_and_waits_for_hash(app,client,chain):
    login(client)
    payload=chain.event("lock")
    prepared=client.post("/api/escrow/lock-intent",json={"task_id":1,"offer_id":1,
        "expected_amount_wei":str(AMOUNT)})
    assert prepared.status_code==200 and prepared.get_json()["lock_state"]=="prepared"
    before=snapshot(app)
    assert post(client,payload).status_code==409
    assert snapshot(app)==before
    assert client.post("/requests/1/cancel",data={"submit":"取消求助"}).status_code==302
    assert client.post("/wallet/disconnect").status_code==409
    with app.app_context():
        task=db.session.get(HelpRequest,1);binding=EscrowBinding.query.one()
        assert task.status=="open" and binding.lock_state=="prepared" and binding.lock_tx_hash is None
    recorded=client.post("/api/escrow/lock-intent/1/broadcast",json={"tx_hash":payload["tx_hash"]})
    assert recorded.status_code==200 and recorded.get_json()["lock_state"]=="broadcast"
    assert post(client,payload).status_code==200


@pytest.mark.parametrize("outcome",[1,2])
def test_f20_resolve_uses_executed_event_not_votes_or_client_claim(app,client,chain,outcome):
    login(client);bind(client,chain)
    assert post(client,chain.event("dispute")).status_code == 200
    payload = chain.event("resolve",outcome=outcome,votes=(2,3) if outcome==1 else (9,1))
    payload.update(outcome="requester" if outcome==1 else "helper",recipient_address=OTHER)
    assert post(client,payload).status_code == 200
    with app.app_context():
        payment = Payment.query.one()
        assert payment.recipient_address == (HELPER if outcome==1 else REQUESTER)
        assert payment.status == ("paid" if outcome==1 else "refunded")
        assert EscrowSyncEvent.query.filter_by(action="resolve").one().outcome == ("helper" if outcome==1 else "requester")


@pytest.mark.parametrize("defect",["requester","helper","amount","event-key","missing-event","failed-receipt","other-contract","wrong-chain","reorg","unconfirmed","protocol-v1","offer","unverified-helper"])
def test_f07_bad_lock_proofs_have_no_side_effects(app,client,chain,defect):
    login(client)
    if defect=="unverified-helper":
        before=snapshot(app)
        with app.app_context():
            WalletLink.query.filter_by(user_id=3).one().verified_at=None;db.session.commit()
        payload=chain.event("lock")
        result=client.post("/api/escrow/lock-intent",json={"task_id":1,"offer_id":1,"expected_amount_wei":str(AMOUNT)})
        assert result.status_code==409
        assert len(snapshot(app)["escrow_bindings"])==len(before["escrow_bindings"])
        return
    kwargs = {"requester":OTHER} if defect=="requester" else {"helper":OTHER} if defect=="helper" else {"amount":AMOUNT+1} if defect=="amount" else {"key":chain.key+1} if defect=="event-key" else {}
    payload = chain.event("lock",**kwargs)
    prepare_lock_intent(client,payload)
    receipt = chain.receipts[payload["tx_hash"]]
    if defect=="missing-event":receipt["logs"]=[]
    if defect=="failed-receipt":receipt["status"]=0
    if defect=="other-contract":receipt["to"]=OTHER
    if defect=="wrong-chain":chain.chain_id=1
    if defect=="reorg":chain.blocks[receipt["blockNumber"]]=HexBytes("0x"+"f1"*32)
    if defect=="unconfirmed":chain.block_number=receipt["blockNumber"]
    if defect=="protocol-v1":chain.version=1
    if defect=="offer":payload["offer_id"]=999
    before = snapshot(app)
    assert post(client,payload).status_code == 409
    assert snapshot(app) == before


@pytest.mark.parametrize("action",["release","dispute","resolve"])
def test_f07_no_terminal_or_dispute_import_without_legal_lock(app,client,chain,action):
    login(client)
    before=snapshot(app)
    assert post(client,chain.event(action)).status_code == 409
    assert snapshot(app)==before


def test_f07_pending_only_does_not_rescue_changed_offer(app,client,chain):
    login(client);bind(client,chain)
    with app.app_context():
        db.session.get(HelpOffer,1).status="pending";db.session.commit()
    before=snapshot(app)
    assert post(client,chain.event("release")).status_code == 409
    assert snapshot(app)==before


@pytest.mark.parametrize("failure",["audit","notification","commit"])
def test_f07_atomic_rollback(app,client,chain,monkeypatch,failure):
    login(client)
    payload=chain.event("lock");prepare_lock_intent(client,payload);before=snapshot(app)
    def broken(*a,**kw):raise RuntimeError("Synthetic injected failure")
    if failure=="audit":monkeypatch.setattr("escrow_service.stage_statement",broken)
    elif failure=="notification":monkeypatch.setattr("escrow_service.notify",broken)
    else:monkeypatch.setattr(db.session,"commit",broken)
    assert post(client,payload).status_code == 503
    assert snapshot(app)==before


def test_f07_concurrent_same_receipt_one_booking(app,chain):
    clients=[app.test_client(),app.test_client()]
    for client in clients:login(client)
    payload=chain.event("lock")
    prepare_lock_intent(clients[0],payload)
    with ThreadPoolExecutor(max_workers=2) as pool:codes=list(pool.map(lambda c:post(c,payload).status_code,clients))
    assert all(code in (200,409) for code in codes) and 200 in codes
    with app.app_context():
        assert EscrowBinding.query.count()==1 and EscrowSyncEvent.query.count()==1
        assert Statement.query.filter_by(kind="escrow_lock").count()==1


def test_f07_binding_freezes_wallet_even_if_task_status_is_stale(app,client,chain):
    login(client);bind(client,chain)
    with app.app_context():
        db.session.get(HelpRequest,1).status="completed";db.session.commit()
    assert client.post("/wallet/challenge",json={"address":OTHER}).status_code==409
    assert client.post("/wallet/disconnect").status_code==409


def test_f07_no_empty_receipt_and_context_domains(app,client,chain):
    login(client)
    assert client.get("/api/escrow/context/1").get_json()["escrow_id"]==str(chain.key)
    payload=chain.event("lock");prepare_lock_intent(client,payload);payload["tx_hash"]=""
    assert post(client,payload).status_code==400
    assert escrow_key(CHAIN+1,CONTRACT,REQUESTER,1)!=chain.key
    assert escrow_key(CHAIN,OTHER,REQUESTER,1)!=chain.key
    assert escrow_key(CHAIN,CONTRACT,OTHER,1)!=chain.key


def test_f20_inconsistent_outcome_rejected(app,client,chain):
    login(client);bind(client,chain)
    assert post(client,chain.event("dispute")).status_code==200
    payload=chain.event("resolve",outcome=1)
    block=chain.receipts[payload["tx_hash"]]["blockNumber"]
    chain.outcomes[(chain.key,block)]=2
    before=snapshot(app)
    assert post(client,payload).status_code==409 and snapshot(app)==before


def test_f06_active_same_address_reverification_and_pending_other_rejected(app,client):
    old,new=Account.create("Synthetic verified A"),Account.create("Synthetic pending B")
    with app.app_context():
        w=db.session.get(WalletLink,1);w.address=old.address;w.verified_at=datetime.now(timezone.utc)
        db.session.get(HelpRequest,1).status="completed";db.session.commit()
    login(client)
    pending=signed_challenge(client,new)
    with app.app_context():
        db.session.get(HelpRequest,1).status="in_progress";db.session.commit()
    assert client.post("/wallet/verify",json=pending).status_code==409
    same=signed_challenge(client,old)
    assert client.post("/wallet/verify",json=same).status_code==200
    with app.app_context():
        assert db.session.get(WalletLink,1).address==old.address


def test_f06_pending_claims_do_not_reserve_and_verified_claim_wins(app,client):
    with app.app_context():
        user=User(username="free",email="free@example.com");user.set_password("before123")
        db.session.add(user);db.session.commit()
    login(client,"other")
    other=app.test_client();login(other,"free")
    account=Account.create("Synthetic competing claims")
    first=signed_challenge(client,account)
    second=signed_challenge(other,account)
    assert other.post("/wallet/verify",json=second).status_code==200
    assert client.post("/wallet/verify",json=first).status_code==409
    with app.app_context():
        assert WalletLink.query.filter_by(address=account.address).count()==1


def test_f06_concurrent_signature_consumed_once(app):
    clients=[app.test_client(),app.test_client()]
    for c in clients:login(c,"other")
    account=Account.create("Synthetic concurrent personal signature")
    payload=signed_challenge(clients[0],account)
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes=list(pool.map(lambda c:c.post("/wallet/verify",json=payload).status_code,clients))
    assert codes.count(200)==1 and all(c in (200,400,409) for c in codes)
    with app.app_context():
        assert WalletLink.query.filter_by(user_id=4).count()==1
        assert Statement.query.filter_by(kind="wallet_linked",user_id=4).count()==1


def test_f07_other_users_and_legacy_payment_writer_cannot_modify_booking(app,client,chain):
    login(client);bind(client,chain)
    stranger=app.test_client();login(stranger,"other")
    before=snapshot(app)
    payload=chain.event("release")
    assert post(stranger,payload).status_code==403
    assert snapshot(app)==before
    assert post(client,payload).status_code==200
    before=snapshot(app)
    assert client.post("/api/record-payment",data={"request_id":1,"tx_hash":"0x"+"aa"*32}).status_code==409
    assert snapshot(app)==before


def test_p2_additive_upgrade_on_complete_p1_schema_and_repeat(app):
    from tests.conftest import ROOT,TEST_ROOT
    from sqlalchemy import create_engine
    from flask_sqlalchemy import SQLAlchemy
    from schema_upgrade_p2 import upgrade
    from app import create_app
    import types,sys
    legacy=types.ModuleType("frozen_p1_models");legacy.db=SQLAlchemy();sys.modules[legacy.__name__]=legacy
    frozen=ROOT/"tests/fixtures/baseline/models.py"
    exec(compile(frozen.read_text(encoding="utf-8").replace("from extensions import db",""),str(frozen),"exec"),legacy.__dict__)
    path=TEST_ROOT/(secrets.token_hex(12)+"-p1-upgrade.sqlite");uri="sqlite:///"+path.as_posix()
    engine=create_engine(uri);legacy.db.metadata.create_all(engine)
    with app.app_context(),engine.begin() as dest:
        for table in legacy.db.metadata.sorted_tables:
            rows=[{k:v for k,v in row._mapping.items() if k in table.c} for row in db.session.execute(db.metadata.tables[table.name].select()).all()]
            if rows:dest.execute(table.insert(),rows)
        # Preserve a frozen P1 binding while adding only the two known recovery fields.
        binding=legacy.db.metadata.tables["escrow_bindings"]
        dest.execute(binding.insert().values(
            id=1,task_id=1,offer_id=1,requester_id=2,helper_id=3,chain_id=11155111,
            contract_address="0x"+"33"*20,escrow_key="0x"+"44"*32,
            requester_address="0x"+"22"*20,helper_address="0x"+"11"*20,
            amount_wei=str(10**18),chain_status=1,payment_id=None))
    engine.dispose()
    with sqlite3.connect(path) as conn:
        before={t.name:conn.execute("SELECT * FROM "+t.name).fetchall() for t in legacy.db.metadata.sorted_tables}
        prior_binding_columns=[c.name for c in legacy.db.metadata.tables["escrow_bindings"].columns]
        upgrade(conn);upgrade(conn)
        for name,rows in before.items():
            cols=prior_binding_columns if name=="escrow_bindings" else [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]
            selected=", ".join('"'+col.replace('"','""')+'"' for col in cols)
            assert conn.execute(f"SELECT {selected} FROM \"{name}\"").fetchall()==rows
        assert conn.execute("SELECT lock_state,lock_tx_hash FROM escrow_bindings WHERE id=1").fetchone()==("confirmed",None)
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    cfg=dict(app.config);cfg.update(SQLALCHEMY_DATABASE_URI=uri,AUTO_CREATE_SCHEMA=False)
    upgraded=create_app(cfg,load_env=False)
    with upgraded.app_context():
        assert WalletChallenge.query.count()==EscrowSyncEvent.query.count()==0
        migrated=EscrowBinding.query.one()
        assert migrated.lock_state=="confirmed" and migrated.lock_tx_hash is None
        db.session.remove();db.engine.dispose()


def test_admin_setup_uses_explicit_local_database_and_password():
    from tests.conftest import ROOT,TEST_ROOT
    from schema_manager import upgrade as install_schema
    from create_admin import create_admin_user
    from app import create_app

    path=TEST_ROOT/(secrets.token_hex(12)+"-admin.sqlite")
    with sqlite3.connect(path) as conn:
        install_schema(conn)
    with pytest.raises(ValueError,match="12 characters"):
        create_admin_user(database_path=path,username="owner",email="owner@example.test",
                          password="short",password_confirmation="short")
    assert create_admin_user(database_path=path,username="owner",email="owner@example.test",
                             password="synthetic-admin-password",password_confirmation="synthetic-admin-password")
    cfg={"SQLALCHEMY_DATABASE_URI":"sqlite:///"+path.as_posix(),"AUTO_CREATE_SCHEMA":False,
         "TESTING":True,"SECRET_KEY":"isolated-synthetic-secret-only","ETH_RPC_URL":"",
         "ETH_SIGNER_PRIVATE_KEY":"","KIMI_API_KEY":"","BLOCKCHAIN_ANCHOR_AUTO":False}
    check=create_app(cfg,load_env=False)
    with check.app_context():
        user=User.query.filter_by(username="owner",user_type="admin").one()
        assert user.check_password("synthetic-admin-password")
        assert not user.check_password("short")
        db.session.remove();db.engine.dispose()
    with pytest.raises(ValueError,match="inside this copy"):
        create_admin_user(database_path=ROOT/"README.md",username="other",email="other@example.test",
                          password="synthetic-admin-password",password_confirmation="synthetic-admin-password")


@pytest.mark.parametrize("case,task_id,actions,payout",[("refund",7,["lock","dispute","resolve"],95*10**16),("locked",8,["lock","timeout"],10**18),("disputed",9,["lock","dispute","timeout"],10**18)])
def test_native_v3_events_flow_through_binding_and_refund_booking(app,client,chain,case,task_id,actions,payout):
    """Real V3 offline EVM receipts/storage, explicitly synthetic RPC identities."""
    from tests.native_v3_fixtures import load_case
    from tests.conftest import ROOT
    cases=json.loads((ROOT/"tests/fixtures/native-v3/cases.json").read_text())
    requester=Web3.to_checksum_address(cases['actors']['requester'])
    helper=Web3.to_checksum_address(cases['actors']['helper'])
    address=Web3.to_checksum_address(cases['escrow'])
    app.config['ESCROW_CONTRACT_ADDRESS']=address
    with app.app_context():
        WalletLink.query.filter_by(user_id=2).one().address=requester
        WalletLink.query.filter_by(user_id=3).one().address=helper
        db.session.add(HelpRequest(id=task_id,user_id=2,title="Offline V3 linked fixture",description="Synthetic only",price=1,status="open"));db.session.flush()
        db.session.add(HelpOffer(id=task_id,request_id=task_id,helper_id=3,status="pending"));db.session.commit()
    key=escrow_key(CHAIN,address,requester,task_id)
    chain.real=Web3().eth.contract(address=address,abi=contract_abi());chain.events=chain.real.events
    login(client)
    for action in actions:
        payload=load_case(chain,case+'_'+action,task_id,key)
        if action=="lock":
            prepare_lock_intent(client,payload,10**18)
        response=post(client,payload)
        assert response.status_code==200,response.get_json()
    assert post(client,payload).get_json()['idempotent']
    with app.app_context():
        payment=Payment.query.one()
        assert payment.status=='refunded' and payment.recipient_address==requester
        event=EscrowSyncEvent.query.filter_by(action=actions[-1]).one()
        assert event.outcome=='requester' and event.payout_wei==str(payout)
        assert db.session.get(HelpRequest,task_id).status=='cancelled'
    view=client.get(f'/api/escrow/receipt/{task_id}').get_json()
    assert view['payout_wei']==str(payout) and view['action']==actions[-1]


def test_schema_upgrade_rollback_for_incompatible_existing_table(app):
    from tests.conftest import TEST_ROOT
    from schema_upgrade_p2 import upgrade
    path=TEST_ROOT/(secrets.token_hex(12)+"-incompatible.sqlite")
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY,auth_version INTEGER,disabled_at DATETIME); CREATE TABLE escrow_bindings(id INTEGER);")
        with pytest.raises(ValueError,match="Incompatible"):upgrade(conn)
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='wallet_challenges'").fetchall()


def test_payment_view_has_no_vote_inference_or_empty_receipt_sync(app,client,chain):
    login(client);bind(client,chain)
    assert post(client,chain.event("release")).status_code==200
    body=client.get("/requests/1").get_data(as_text=True)
    assert "renderVerifiedPayment(1" in body
    assert "votesHelper > votesRequester" not in body and 'tx_hash: ""' not in body
    other=app.test_client();login(other,"other")
    assert other.get("/api/escrow/receipt/1").status_code==403


@pytest.mark.parametrize("url",["/wallet/challenge","/wallet/verify","/api/escrow/sync"])
def test_mutation_endpoints_reject_non_object_json(app,client,url):
    login(client,"other")
    assert client.post(url,json=["invalid"]).status_code==400


def test_f06_expiration_rechecked_after_signature_recovery(app,client,monkeypatch):
    login(client,"other")
    account=Account.create("Synthetic expires while waiting")
    payload=signed_challenge(client,account)
    original=Account.recover_message
    def expire(*args,**kwargs):
        row=db.session.get(WalletChallenge,4);row.issued_at=datetime.now(timezone.utc)-timedelta(minutes=11)
        db.session.commit()
        return original(*args,**kwargs)
    monkeypatch.setattr(Account,"recover_message",expire)
    assert client.post("/wallet/verify",json=payload).status_code==400
    with app.app_context():assert WalletLink.query.filter_by(user_id=4).count()==0

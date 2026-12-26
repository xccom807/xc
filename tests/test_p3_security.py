"""P2 acceptance: synthetic SQLite, mocked RPC, no deployed addresses or network."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import secrets
import sqlite3
from types import SimpleNamespace
import pytest
from web3 import Web3
from hexbytes import HexBytes
from eth_abi import encode
from eth_utils import event_abi_to_log_topic
from werkzeug.exceptions import Conflict
from extensions import db
from models import (Block, Statement, User, WalletLink, HelpRequest, HelpOffer,
                    DisputeEvidence, MerkleSnapshot, Payment, Notification)
from tests.test_p1_security import login
from tests.conftest import ROOT, TEST_ROOT

ADDRESS = Web3.to_checksum_address('0x'+'a7'*20)
TX = '0x'+'13'*32
BH = '0x'+'24'*32


def test_f09_persist_reload_canonical_and_tamper(app):
    from blockchain_service import append_statement, maybe_seal_block, verify_block
    with app.app_context():
        append_statement('synthetic', {'value':'original'}, 2)
        block = maybe_seal_block(1)
        stored = block.hash
        db.session.remove()
        block = Block.query.one()
        assert verify_block(block)['matches'] and block.hash_version == 2
        Statement.query.one().payload = {'value':'tampered'}
        db.session.commit()
        assert not verify_block(block)['matches']
        assert block.hash == stored


def test_f09_legacy_compatibility_keeps_original_hash(app):
    from blockchain_service import _calc_block_hash, verify_block
    with app.app_context():
        statement=Statement(kind='legacy synthetic', payload={}, user_id=2, created_at=datetime(2026,1,1))
        db.session.add(statement);db.session.flush()
        stamp=datetime(2026,1,2,tzinfo=timezone.utc)
        digest=_calc_block_hash(0,None,[statement],stamp,1)
        block=Block(index=0,hash=digest,hash_version=1,created_at=stamp)
        db.session.add(block);db.session.flush();statement.block_id=block.id;db.session.commit();db.session.remove()
        result=verify_block(Block.query.one())
        assert result['matches'] and not result['direct_matches']
        assert result['method']=='legacy_block_utc_compatibility'
        assert Block.query.one().hash==digest


@pytest.mark.parametrize('token_case', ['valid','missing','forged','expired','nonparty'])
def test_f10_ajax_real_csrf(app,client,monkeypatch,token_case):
    with app.app_context():
        db.session.get(HelpRequest,1).status='in_progress';db.session.commit()
    login(client,'other' if token_case=='nonparty' else 'alice')
    app.config['WTF_CSRF_ENABLED']=True
    from flask_wtf.csrf import generate_csrf
    from flask import session
    import time
    with app.test_request_context():
        if token_case=='expired':
            with monkeypatch.context() as patch:
                patch.setattr(time,'time',lambda:1000000000)
                token=generate_csrf()
        else: token=generate_csrf()
        raw=session['csrf_token']
    with client.session_transaction() as state: state['csrf_token']=raw
    data={'reason':'Synthetic reason'}
    if token_case!='missing':data['csrf_token']='forged' if token_case=='forged' else token
    result=client.post('/requests/1/raise-dispute', data=data, headers={'X-Requested-With':'XMLHttpRequest'})
    assert result.status_code==({'valid':200,'nonparty':403}.get(token_case,400)),result.get_data(as_text=True)
    with app.app_context(): assert DisputeEvidence.query.count()==int(token_case=='valid')


@pytest.mark.parametrize('endpoint',['record-payment','submit-payment-address'])
@pytest.mark.parametrize('hash_value',['0x'+'ab'*32,'not-a-transaction',''])
def test_f11_legacy_never_marks_paid(app,client,endpoint,hash_value):
    login(client)
    with app.app_context():
        before=[(p.id,p.status,p.tx_hash) for p in Payment.query.all()]
    result=client.post('/api/'+endpoint,data={'request_id':1,'tx_hash':hash_value,'recipient_address':ADDRESS})
    assert result.status_code==410
    with app.app_context(): assert [(p.id,p.status,p.tx_hash) for p in Payment.query.all()]==before


def eligible(app):
    app.config['SBT_CONTRACT_ADDRESS']=ADDRESS
    with app.app_context():
        w=WalletLink.query.one();w.verified_at=datetime.now(timezone.utc)
        db.session.get(User,2).reputation_score=25;db.session.commit()


def test_f12_only_verified_active_members(app):
    from merkle_service import build_merkle_tree_from_db
    with app.app_context():
        db.session.get(User,2).reputation_score=85;db.session.commit()
        assert build_merkle_tree_from_db(app)==(None,[])
        WalletLink.query.one().verified_at=datetime.now(timezone.utc);db.session.commit()
        assert len(build_merkle_tree_from_db(app)[1])==1
        db.session.get(User,2).disabled_at=datetime.now(timezone.utc);db.session.commit()
        assert build_merkle_tree_from_db(app)==(None,[])


class RootChain:
    def __init__(self,root):
        self.eth=self;self.functions=self;self.chain_id=11155111;self.block_number=101
        self.root=root;self.historical=root;self.version=3
        self.root_version=1;self.historical_version=1;self.revoked_version=0
        self.events=Web3().eth.contract(address=ADDRESS,abi=json.loads((ROOT/'contracts/abi/ReputationSBTV3.json').read_text())).events
        abi=next(a for a in json.loads((ROOT/'contracts/abi/ReputationSBTV3.json').read_text()) if a.get('name')=='MerkleRootUpdated')
        self.receipt={'status':1,'transactionHash':HexBytes(TX),'to':ADDRESS,'blockNumber':100,'blockHash':HexBytes(BH),
            'logs':[{'address':ADDRESS,'topics':[HexBytes(event_abi_to_log_topic(abi)),HexBytes(root)],'data':HexBytes(encode(['uint256'],[123])),
              'transactionHash':HexBytes(TX),'transactionIndex':0,'blockHash':HexBytes(BH),'blockNumber':100,'logIndex':0,'removed':False}]}
        version_abi=next(a for a in json.loads((ROOT/'contracts/abi/ReputationSBTV3.json').read_text()) if a.get('name')=='RootVersionPublished')
        self.receipt['logs'].append({'address':ADDRESS,'topics':[HexBytes(event_abi_to_log_topic(version_abi)),HexBytes(root),HexBytes(encode(['uint64'],[1]))],
              'data':HexBytes(b''),'transactionHash':HexBytes(TX),'transactionIndex':0,'blockHash':HexBytes(BH),'blockNumber':100,'logIndex':1,'removed':False})
    def is_connected(self):return True
    def contract(self,**kwargs):return self
    def protocolVersion(self):return SimpleNamespace(call=lambda:self.version)
    def merkleRoot(self):return SimpleNamespace(call=lambda block_identifier=None:HexBytes(self.historical if block_identifier else self.root))
    def rootVersion(self):return SimpleNamespace(call=lambda block_identifier=None:self.historical_version if block_identifier else self.root_version)
    def revokedAtRootVersion(self,address):return SimpleNamespace(call=lambda:self.revoked_version)
    def get_transaction_receipt(self,tx):return self.receipt
    def get_transaction(self,tx):return {'hash':HexBytes(TX),'to':ADDRESS}
    def get_block(self,height):return {'hash':HexBytes(BH)}


@pytest.mark.parametrize('case',['confirmed','reverted','pending','unknown','missing_event','wrong_root','superseded','wrong_version','no_wait'])
def test_f13_f16_publication_requires_receipt_and_root(app,monkeypatch,case):
    from snapshot_service import prepare_snapshot, verify_publication, confirmed_user_proof
    eligible(app)
    with app.app_context():
        snapshot=prepare_snapshot(1);chain=RootChain(snapshot.root)
        monkeypatch.setattr('web3_service.get_web3',lambda:chain)
        if case=='reverted':chain.receipt['status']=0
        if case=='pending':chain.block_number=100
        if case=='unknown':monkeypatch.setattr(chain,'get_transaction_receipt',lambda tx: (_ for _ in ()).throw(TimeoutError()))
        if case=='missing_event':chain.receipt['logs']=[]
        if case=='wrong_root':chain.historical='0x'+'ff'*32
        if case=='superseded':chain.root='0x'+'ff'*32
        if case=='wrong_version':chain.version=1
        result=verify_publication(snapshot.id,TX,1,wait=case!='no_wait')
        expected={'confirmed':'confirmed','reverted':'reverted','pending':'pending','superseded':'superseded','no_wait':'pending'}.get(case,'unknown')
        assert result['status']==expected and result['success']==(case=='confirmed')
        proof=confirmed_user_proof(2)
        assert bool(proof)==(case=='confirmed')
        if proof:
            assert proof['root']==snapshot.root and proof['score']==25
            members=json.dumps(snapshot.members,sort_keys=True)
            db.session.get(User,2).reputation_score=85;db.session.commit()
            assert confirmed_user_proof(2) is None
            assert json.dumps(snapshot.members,sort_keys=True)==members
            # A confirmed historical record cannot be rewritten by another import.
            assert verify_publication(snapshot.id,'0x'+'12'*32,1)['status']=='conflict'
            assert snapshot.status=='confirmed'


@pytest.mark.parametrize('status',['completed','cancelled','disputed','in_progress'])
def test_f15_terminal_tasks_reject_submit_and_accept(app,status):
    from offer_service import submit,accept
    with app.test_request_context():
        task=db.session.get(HelpRequest,1);task.status=status;task.price=0
        db.session.get(HelpOffer,1).status='pending';db.session.commit()
        for operation in [lambda:submit(1,4,'Synthetic'),lambda:accept(1,1,2)]:
            with pytest.raises(Conflict):operation()
        assert task.status==status and HelpOffer.query.count()==1
        assert Notification.query.count()==0 and Statement.query.count()==0


def test_f15_concurrent_accept_one_winner(app):
    from offer_service import accept
    with app.app_context():
        task=db.session.get(HelpRequest,1);task.status='open';task.price=0
        db.session.get(HelpOffer,1).status='pending'
        db.session.add(HelpOffer(request_id=1,helper_id=4,status='pending'));db.session.commit()
    def attempt(offer):
        with app.test_request_context():
            try:accept(1,offer,2);return 'accepted'
            except Conflict:return 'conflict'
            finally:db.session.remove()
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(attempt,[1,2]))
    assert sorted(results)==['accepted','conflict']
    with app.app_context():
        assert HelpOffer.query.filter_by(status='accepted').count()==1
        assert HelpOffer.query.filter_by(status='rejected').count()==1
        assert Statement.query.filter_by(kind='offer_accepted').count()==1


def test_f15_audit_failure_rolls_back_business_and_notification(app,monkeypatch):
    from offer_service import submit
    with app.test_request_context():
        task=db.session.get(HelpRequest,1);task.status='open';db.session.commit()
        monkeypatch.setattr('offer_service.stage_statement',lambda *a: (_ for _ in ()).throw(RuntimeError('synthetic failure')))
        with pytest.raises(RuntimeError):submit(1,4,'synthetic')
        assert HelpOffer.query.count()==1 and Notification.query.count()==0


@pytest.mark.parametrize('actor,expected',[('alice',200),('bob',200),('admin',200),('other',403)])
def test_f19_private_upload_authorization(app,client,actor,expected):
    login(client,'bob')
    result=client.post('/requests/1/submit-evidence',data={'content':'synthetic file','evidence_file':(BytesIO(b'private synthetic bytes'),'secret.txt')})
    assert result.status_code==302
    with app.app_context():
        evidence=DisputeEvidence.query.one();key=evidence.storage_key;eid=evidence.id
        assert evidence.file_path is None and key and '/' not in key
    client.get('/logout');login(client,actor)
    response=client.get(f'/evidence/{eid}/attachment')
    assert response.status_code==expected
    if expected==200:
        assert response.data==b'private synthetic bytes'
        assert response.headers['X-Content-Type-Options']=='nosniff'
        assert 'attachment;' in response.headers['Content-Disposition']
    assert client.get('/static/uploads/'+key).status_code==404


def test_f19_legacy_paths_and_traversal_never_read(app,client):
    login(client)
    with app.app_context():
        evidence=DisputeEvidence(task_id=1,user_id=3,content='historical',file_path='D:/bise/xccom/.env')
        db.session.add(evidence);db.session.commit();eid=evidence.id
    assert client.get(f'/evidence/{eid}/attachment').status_code==404
    with app.app_context():
        db.session.get(DisputeEvidence,eid).storage_key='../.env';db.session.commit()
    assert client.get(f'/evidence/{eid}/attachment').status_code==404
    assert b'D:/bise/xccom' not in client.get('/requests/1').data


def test_f18_empty_install_and_repeat(app):
    from schema_manager import upgrade,signature,expected
    with sqlite3.connect(TEST_ROOT/(secrets.token_hex(8)+'.sqlite')) as conn:
        assert upgrade(conn)['version']==3
        assert upgrade(conn)['quarantined_claims']==0
        assert signature(conn)==expected('0001.sql')


def test_f18_prior_upgrade_quarantine_preserves_verified_and_sealed(app):
    from schema_manager import upgrade,execute_sql,SCHEMAS,signature,expected_migrated_prior
    with app.app_context():
        # Export synthetic fixtures into frozen prior schema, excluding added columns.
        rows={table.name:[dict(zip(result.keys(),row)) for row in result.fetchall()]
              for table in db.metadata.sorted_tables for result in [db.session.execute(table.select())]}
    with sqlite3.connect(TEST_ROOT/(secrets.token_hex(8)+'.sqlite')) as conn:
        execute_sql(conn,(SCHEMAS/'previous.sql').read_text())
        for table,records in rows.items():
            cols={r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            if not cols:continue
            for record in records:
                values={k:v for k,v in record.items() if k in cols}
                conn.execute('INSERT INTO '+table+' ('+','.join(values)+') VALUES('+','.join('?' for _ in values)+')',list(values.values()))
        conn.execute("INSERT INTO blocks(id,\"index\",hash,created_at) VALUES(9,0,'historical-hash','2026-01-01')")
        conn.execute("INSERT INTO wallet_links(user_id,address,verified_at,created_at,updated_at) VALUES(3,?,'2026-01-01','2026-01-01','2026-01-01')",(ADDRESS,));conn.commit()
        assert upgrade(conn)['quarantined_claims']==1
        assert conn.execute('SELECT address FROM wallet_links').fetchall()==[(ADDRESS,)]
        record=json.loads(conn.execute('SELECT original_record FROM wallet_claim_quarantine').fetchone()[0])
        assert record['user_id']==2 and record['verified_at'] is None
        assert conn.execute('SELECT hash,hash_version FROM blocks').fetchone()==('historical-hash',1)
        assert signature(conn)==expected_migrated_prior()
        assert upgrade(conn)['quarantined_claims']==0


def test_f18_unknown_schema_unchanged(app):
    from schema_manager import upgrade
    with sqlite3.connect(TEST_ROOT/(secrets.token_hex(8)+'.sqlite')) as conn:
        conn.execute('CREATE TABLE unexpected(id INTEGER)');conn.commit()
        before=conn.execute('SELECT sql FROM sqlite_master').fetchall()
        with pytest.raises(ValueError,match='Unknown'):upgrade(conn)
        assert conn.execute('SELECT sql FROM sqlite_master').fetchall()==before


def test_f18_duplicate_legacy_reviews_refuse_unique_index_migration():
    from schema_manager import upgrade,execute_sql,SCHEMAS
    with sqlite3.connect(TEST_ROOT/(secrets.token_hex(8)+'.sqlite')) as conn:
        execute_sql(conn,(SCHEMAS/'previous.sql').read_text())
        conn.execute("INSERT INTO reviews(id,request_id,reviewer_id,reviewee_id,rating,created_at) VALUES(1,7,2,3,5,'2026-01-01')")
        conn.execute("INSERT INTO reviews(id,request_id,reviewer_id,reviewee_id,rating,created_at) VALUES(2,7,2,3,4,'2026-01-02')")
        conn.commit()
        before_schema=conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall()
        with pytest.raises(ValueError,match='duplicate reviews'):
            upgrade(conn)
        assert conn.execute('SELECT count(*) FROM reviews').fetchone()==(2,)
        assert conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall()==before_schema


@pytest.mark.parametrize('baseline_ddl,changed_ddl', [
    ("CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT DEFAULT 'base')",
     "CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT DEFAULT 'different')"),
    ("CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT)",
     "CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT CHECK(length(value)>0))"),
    ("CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT)",
     "CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT COLLATE NOCASE)"),
])
def test_schema_fingerprint_detects_column_contract_drift(baseline_ddl, changed_ddl):
    from schema_manager import signature
    baseline=sqlite3.connect(':memory:');baseline.execute(baseline_ddl)
    changed=sqlite3.connect(':memory:');changed.execute(changed_ddl)
    assert signature(baseline) != signature(changed)


@pytest.mark.parametrize('index_sql', [
    "CREATE UNIQUE INDEX sample_ix ON sample(value)",
    "CREATE INDEX sample_ix ON sample(value) WHERE value IS NOT NULL",
    "CREATE INDEX sample_ix ON sample(lower(value))",
    "CREATE INDEX sample_ix ON sample(value COLLATE NOCASE DESC)",
])
def test_schema_fingerprint_detects_index_shape(index_sql):
    from schema_manager import signature
    baseline=sqlite3.connect(':memory:');baseline.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT)')
    baseline.execute('CREATE INDEX sample_ix ON sample(value)')
    changed=sqlite3.connect(':memory:');changed.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT)');changed.execute(index_sql)
    assert signature(baseline) != signature(changed)


def test_schema_fingerprint_detects_trigger_and_view():
    from schema_manager import signature
    baseline=sqlite3.connect(':memory:');baseline.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT)')
    changed=sqlite3.connect(':memory:');changed.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY,value TEXT)')
    changed.execute('CREATE VIEW sample_view AS SELECT id,value FROM sample')
    changed.execute('CREATE TRIGGER sample_trigger AFTER INSERT ON sample BEGIN UPDATE sample SET value=value WHERE id=NEW.id; END')
    assert signature(baseline) != signature(changed)


def test_f19_old_static_upload_route_is_denied_even_if_file_exists(app,client):
    # Use a synthetic static root under test output, never original static files.
    directory=TEST_ROOT/secrets.token_hex(8);(directory/'uploads').mkdir(parents=True)
    (directory/'uploads/private.txt').write_text('synthetic private')
    app.static_folder=str(directory)
    for casing in ['uploads','UPLOADS','Uploads']:
        assert client.get('/static/'+casing+'/private.txt').status_code==404


def test_f19_avatar_is_validated_and_served_from_private_instance_path(app,client):
    from models import User
    storage=TEST_ROOT/('avatars-'+secrets.token_hex(8))
    app.config['USER_MEDIA_DIR']=str(storage)
    login(client)
    png=b'\x89PNG\r\n\x1a\n'+b'\x00'*24
    response=client.post('/settings/profile',data={'submit':'保存更改',
        'avatar':(BytesIO(png),'avatar.png')},content_type='multipart/form-data')
    assert response.status_code==302
    with app.app_context():
        avatar_url=db.session.get(User,2).avatar_url
    assert avatar_url.startswith('/media/avatars/')
    served=client.get(avatar_url)
    assert served.status_code==200 and served.mimetype=='image/png'
    assert served.headers['X-Content-Type-Options']=='nosniff'
    assert len(list(storage.iterdir()))==1
    rejected=client.post('/settings/profile',data={'submit':'保存更改',
        'avatar':(BytesIO(b'<html>not an image</html>'),'avatar.png')},content_type='multipart/form-data')
    assert rejected.status_code==400 and len(list(storage.iterdir()))==1


def test_f19_failed_stream_leaves_no_partial_file(app,monkeypatch):
    from evidence_storage import store,root
    with app.app_context():
        before=set(root().glob('*'))
        def fail(source,destination):
            destination.write(b'partial');raise OSError('synthetic interrupted stream')
        monkeypatch.setattr('evidence_storage.shutil.copyfileobj',fail)
        upload=SimpleNamespace(filename='synthetic.txt',stream=BytesIO(b'synthetic'))
        with pytest.raises(OSError):store(upload)
        assert set(root().glob('*'))==before


def test_f18_ambiguous_binding_rolls_back_added_columns(app):
    from schema_manager import upgrade,execute_sql,SCHEMAS
    with sqlite3.connect(TEST_ROOT/(secrets.token_hex(8)+'.sqlite')) as conn:
        execute_sql(conn,(SCHEMAS/'previous.sql').read_text())
        # Invalid legacy FK is deliberate; migration must refuse before any commit.
        conn.execute("INSERT INTO wallet_links(user_id,address,created_at,updated_at) VALUES(999,?,'2026-01-01','2026-01-01')",(ADDRESS,))
        conn.commit()
        before=conn.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()
        with pytest.raises(ValueError,match='Foreign key'):upgrade(conn)
        assert conn.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()==before


def test_f16_admin_prepare_and_confirm_render(app,client,monkeypatch):
    eligible(app);login(client,'admin')
    response=client.post('/admin/sbt',data={'action':'prepare'})
    assert response.status_code==200
    with app.app_context():
        snapshot=MerkleSnapshot.query.one();chain=RootChain(snapshot.root);sid=snapshot.id
    monkeypatch.setattr('web3_service.get_web3',lambda:chain)
    result=client.post('/admin/sbt',data={'action':'verify','snapshot_id':sid,'tx_hash':TX})
    assert result.status_code==200 and '已核验成功回执'.encode() in result.data

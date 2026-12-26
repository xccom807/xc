"""Financial state transitions with synthetic DB/RPC; no external RPC or signing."""
import pytest
from hexbytes import HexBytes
from extensions import db
from models import Payment, EscrowBinding, EscrowSyncEvent, HelpRequest, HelpOffer, Statement
from tests.test_p1_security import login
from tests.test_p2_security import chain, bind, post, prepare_lock_intent, snapshot, AMOUNT, OTHER, REQUESTER


@pytest.mark.parametrize('disputed',[False,True])
def test_timeout_full_refund_and_idempotent_atomic_booking(app,client,chain,disputed):
    login(client);bind(client,chain)
    if disputed: assert post(client,chain.event('dispute',fee_bps=500)).status_code==200
    payload=chain.event('timeout',disputed=disputed,fee_bps=500,votes=(1,0))
    assert post(client,payload).status_code==200
    before=snapshot(app)
    assert post(client,payload).get_json()['idempotent']
    assert snapshot(app)==before
    with app.app_context():
        pay=Payment.query.one();binding=EscrowBinding.query.one()
        assert pay.status=='refunded' and pay.recipient_address==REQUESTER and pay.amount==0.1
        assert binding.chain_status==5 and binding.payment_id==pay.id
        assert db.session.get(HelpRequest,1).status=='cancelled'
        assert db.session.get(HelpOffer,1).status=='rejected'
        assert EscrowSyncEvent.query.filter_by(action='timeout',payout_wei=str(AMOUNT),outcome='requester').count()==1
        assert Statement.query.filter_by(kind='escrow_timeout').count()==1
    receipt=client.get('/api/escrow/receipt/1').get_json()
    assert receipt['action']=='timeout' and receipt['payout_wei']==str(AMOUNT)
    assert client.post('/wallet/disconnect').status_code==200


@pytest.mark.parametrize('defect',['early','recipient','payout','wrong-outcome','missing-event','duplicate-event','reverted','reorg','one-confirmation','protocol2','bad-fee','bad-lock-deadline','bad-timeout-deadline','missing-dispute','wrong-local-state','changed-party'])
def test_bad_timeout_evidence_never_changes_database(app,client,chain,defect):
    login(client);bind(client,chain)
    payload=chain.event('timeout',requester=OTHER if defect=='recipient' else REQUESTER,
                        payout=AMOUNT-1 if defect=='payout' else AMOUNT,
                        disputed=defect=='missing-dispute')
    receipt=chain.receipts[payload['tx_hash']];block=receipt['blockNumber']
    if defect=='early': chain.timestamps[block]-=1
    if defect=='wrong-outcome': chain.outcomes[(chain.key,block)]=1
    if defect=='missing-event': receipt['logs']=[]
    if defect=='duplicate-event': receipt['logs']*=2
    if defect=='reverted': receipt['status']=0
    if defect=='reorg': chain.blocks[block]=HexBytes('0x'+'ed'*32)
    if defect=='one-confirmation': chain.block_number=block
    if defect=='protocol2': chain.version=2
    if defect=='bad-fee': chain.terms[(chain.key,block)][0]=1001
    if defect=='bad-lock-deadline': chain.terms[(chain.key,block)][1]+=1
    if defect=='bad-timeout-deadline': chain.terms[(chain.key,block)][1]-=1;chain.states[(chain.key,block)][4]-=1
    if defect in ('wrong-local-state','changed-party'):
        with app.app_context():
            if defect=='wrong-local-state': db.session.get(HelpRequest,1).status='completed'
            else: EscrowBinding.query.one().requester_address=OTHER
            db.session.commit()
    before=snapshot(app)
    assert post(client,payload).status_code==409
    assert snapshot(app)==before


@pytest.mark.parametrize('failure',['audit','notification','commit'])
def test_timeout_failure_rolls_back_all_booking(app,client,chain,monkeypatch,failure):
    login(client);bind(client,chain);payload=chain.event('timeout');before=snapshot(app)
    def fail(*a,**kw):raise RuntimeError('Synthetic timeout booking failure')
    if failure=='audit':monkeypatch.setattr('escrow_service.stage_statement',fail)
    elif failure=='notification':monkeypatch.setattr('escrow_service.notify',fail)
    else:monkeypatch.setattr(db.session,'commit',fail)
    assert post(client,payload).status_code==503 and snapshot(app)==before


@pytest.mark.parametrize('action',['release','resolve'])
@pytest.mark.parametrize('payout',[AMOUNT*95//100,AMOUNT,AMOUNT*90//100])
def test_normal_settlement_uses_exact_frozen_fee(app,client,chain,action,payout):
    login(client);lock=chain.event('lock',fee_bps=500);prepare_lock_intent(client,lock);assert post(client,lock).status_code==200
    if action=='resolve': assert post(client,chain.event('dispute',fee_bps=500)).status_code==200
    before=snapshot(app)
    response=post(client,chain.event(action,fee_bps=500,payout=payout))
    assert response.status_code==(200 if payout==AMOUNT*95//100 else 409)
    if response.status_code==409: assert snapshot(app)==before
    else:
        assert client.get('/api/escrow/receipt/1').get_json()['payout_wei']==str(payout)


def test_nonparty_timeout_sync_denied_without_mutation(app,client,chain):
    login(client);bind(client,chain);stranger=app.test_client();login(stranger,'other');before=snapshot(app)
    assert post(stranger,chain.event('timeout')).status_code==403
    assert snapshot(app)==before


def test_no_release_or_second_timeout_after_refund(app,client,chain):
    login(client);bind(client,chain);assert post(client,chain.event('timeout')).status_code==200
    before=snapshot(app)
    for action in ['release','dispute','timeout']:
        assert post(client,chain.event(action)).status_code==409
        assert snapshot(app)==before


def test_protocol_three_config_and_disputed_page_show_timeout_entry(app,client,chain):
    login(client);bind(client,chain);assert post(client,chain.event('dispute')).status_code==200
    config=client.get('/api/contracts/config').get_json()
    assert config['escrow_protocol']==3
    page=client.get('/requests/1')
    assert page.status_code==200
    body=page.get_data(as_text=True)
    assert 'renderEscrowLifecycle(1' in body and '超时免手续费' in body
    from tests.conftest import ROOT
    arbitration=(ROOT/'templates/features/arbitration.html').read_text(encoding='utf-8')
    assert 'arbitration-v3.js' in arbitration and 'arbitration-v2.js' not in arbitration




def test_public_contract_config_never_exposes_internal_rpc_url(app,client):
    app.config['ETH_RPC_URL']='https://rpc.invalid/private-test-token'
    login(client)
    response=client.get('/api/contracts/config')
    assert response.status_code==200
    assert 'rpc_url' not in response.get_json()
    assert b'private-test-token' not in response.data

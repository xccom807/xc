"""Synthetic browser-origin protections; no network or transaction signing."""
import json
import pytest
from extensions import db
from models import WalletChallenge, WalletLink
from tests.test_p1_security import login


@pytest.mark.parametrize('endpoint',['challenge','verify','disconnect'])
@pytest.mark.parametrize('headers',[
    {'Origin':'https://attacker.invalid'},
    {'Origin':'null'},
    {'Origin':'http://localhost:bad'},
    {'Origin':'http://localhost.attacker.invalid'},
    {'Origin':'http://localhost','Sec-Fetch-Site':'same-site'},
    {'Referer':'https://attacker.invalid/forged-form'},
    {'Sec-Fetch-Site':'cross-site'},
])
def test_foreign_browser_wallet_mutation_has_no_effect(app,client,caplog,endpoint,headers):
    login(client,'other')
    with app.app_context():
        before=[(w.id,w.user_id,w.address,w.verified_at) for w in WalletLink.query.all()]
    response=client.post('/wallet/'+endpoint,json={'address':'0x'+'44'*20,'signature':'synthetic'},headers=headers)
    assert response.status_code==403
    payload=response.get_json()
    assert payload['code']=='wallet_origin_mismatch'
    logs=[json.loads(r.getMessage()) for r in caplog.records if r.name=='wallet_security']
    assert logs[-1]['request_id']==payload['request_id']
    assert 'attacker.invalid' not in caplog.text
    with app.app_context():
        assert WalletChallenge.query.count()==0
        assert [(w.id,w.user_id,w.address,w.verified_at) for w in WalletLink.query.all()]==before


@pytest.mark.parametrize('headers',[
    {},{'Origin':'http://localhost'}, {'Origin':'http://localhost:80'},
    {'Referer':'http://localhost/connect-wallet'},
    {'Origin':'http://localhost','Sec-Fetch-Site':'same-origin'},
])
def test_same_origin_and_nonbrowser_challenges_remain_available(app,client,headers):
    login(client,'other')
    result=client.post('/wallet/challenge',json={'address':'0x'+'44'*20},headers=headers)
    assert result.status_code==200
    with app.app_context():assert db.session.get(WalletChallenge,4) is not None

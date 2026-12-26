"""Synthetic legacy-address spelling, never a chain transaction."""
from datetime import datetime,timezone
from extensions import db
from models import WalletLink,WalletChallenge
from tests.test_p1_security import login


def test_legacy_case_variant_address_cannot_be_challenged_by_another_account(app,client):
    address='0x742d35Cc6634C0532925a3b844Bc9e7595f2bD18'
    with app.app_context():
        link=WalletLink.query.one();link.address=address;link.verified_at=datetime.now(timezone.utc);db.session.commit()
    login(client,'other')
    response=client.post('/wallet/challenge',json={'address':address})
    assert response.status_code==409
    assert response.get_json()['code']=='wallet_address_conflict'
    with app.app_context():
        assert WalletLink.query.one().address==address
        assert WalletChallenge.query.count()==0

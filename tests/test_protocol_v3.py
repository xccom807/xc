"""V3 RPC evidence fixtures only. No public RPC or wallet transaction."""
import pytest
from extensions import db
from tests.test_p3_security import eligible,RootChain,TX,BH


@pytest.mark.parametrize('case',['revoked_current_version','same_hash_later_version','missing_version_event','wrong_version_event','reorganized_publication','legacy_v2'])
def test_sbt_v3_proof_needs_current_publication_and_nonrevoked_eligibility(app,monkeypatch,case):
    from snapshot_service import prepare_snapshot,verify_publication,confirmed_user_proof
    eligible(app)
    with app.app_context():
        snapshot=prepare_snapshot(1);chain=RootChain(snapshot.root)
        monkeypatch.setattr('web3_service.get_web3',lambda:chain)
        if case=='missing_version_event':chain.receipt['logs']=chain.receipt['logs'][:1]
        if case=='wrong_version_event':chain.historical_version=2
        if case=='legacy_v2':chain.version=2
        result=verify_publication(snapshot.id,TX,1)
        if case in ['missing_version_event','wrong_version_event','legacy_v2']:
            assert result['status']=='unknown' and not result['success']
        else:
            assert result['success']
            assert confirmed_user_proof(2)['root_version']=='1'
            if case=='revoked_current_version':chain.revoked_version=1
            if case=='same_hash_later_version':chain.root_version=2
            if case=='reorganized_publication':monkeypatch.setattr(chain,'get_block',lambda h:{'hash':'0x'+'ab'*32})
        assert confirmed_user_proof(2) is None

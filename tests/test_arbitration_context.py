"""Read-only arbitration context and verified settlement using synthetic V3 receipts."""
import pytest

from extensions import db
from models import EscrowBinding, EscrowSyncEvent, HelpRequest, Payment, User
from tests.test_p1_security import login
from tests.test_p2_security import CHAIN, CONTRACT, HELPER, REQUESTER, bind, chain, post, snapshot


@pytest.fixture
def dispute(app, client, chain):
    login(client)
    bind(client, chain)
    assert post(client, chain.event("dispute")).status_code == 200
    with app.app_context():
        db.session.get(User, 4).reputation_score = 80
        db.session.commit()
    reviewer = app.test_client()
    login(reviewer, "other")
    return reviewer, chain


def test_hall_and_read_only_context_agree(app, dispute):
    reviewer, chain = dispute
    page = reviewer.get("/arbitration")
    assert page.status_code == 200 and b'id="dispute-1"' in page.data
    before = snapshot(app)
    response = reviewer.get("/api/escrow/context/1")
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {
        "protocol": 3, "bound": True, "chain_id": CHAIN,
        "contract_address": CONTRACT, "escrow_id": str(chain.key),
    }
    assert reviewer.get("/api/escrow/receipt/1").status_code == 403
    assert snapshot(app) == before


@pytest.mark.parametrize("name", ["alice", "bob", "admin"])
def test_full_view_remains_available_to_existing_roles(app, dispute, name):
    party = app.test_client()
    login(party, name)
    data = party.get("/api/escrow/context/1").get_json()
    assert data["requester_address"] == REQUESTER and data["helper_address"] == HELPER
    assert data["lock_state"] == "confirmed" and data["lock_tx_hash"] and data["offer_id"] == 1


def test_hall_score_boundary(app, dispute):
    reviewer, _ = dispute
    with app.app_context():
        db.session.get(User, 4).reputation_score = 79.99
        db.session.commit()
    assert reviewer.get("/arbitration").status_code == 302
    assert reviewer.get("/api/escrow/context/1").status_code == 403
    assert app.test_client().get("/api/escrow/context/1").status_code == 302


@pytest.mark.parametrize("field,value", [
    ("status", "in_progress"), ("status", "completed"), ("status", "cancelled"),
    ("chain_status", 1), ("chain_status", 4), ("lock_state", "prepared"),
    ("lock_state", "broadcast"), ("is_volunteer", True), ("price", 0),
])
def test_only_a_confirmed_paid_dispute_has_a_review_view(app, dispute, field, value):
    reviewer, _ = dispute
    with app.app_context():
        target = EscrowBinding.query.one() if field in {"chain_status", "lock_state"} else db.session.get(HelpRequest, 1)
        setattr(target, field, value)
        db.session.commit()
    assert reviewer.get("/api/escrow/context/1").status_code == 403


def test_context_still_checks_chain_configuration(app, dispute):
    reviewer, _ = dispute
    app.config["ETH_CHAIN_ID"] = CHAIN + 1
    assert reviewer.get("/api/escrow/context/1").status_code == 409


@pytest.mark.parametrize("outcome,expected", [(1, "paid"), (2, "refunded")])
def test_verified_resolution_closes_the_review_view(app, dispute, outcome, expected):
    reviewer, chain = dispute
    assert reviewer.get("/api/escrow/context/1").status_code == 200
    event = chain.event("resolve", outcome=outcome)
    assert post(reviewer, event).status_code == 200
    assert reviewer.get("/api/escrow/context/1").status_code == 403
    assert b'id="dispute-1"' not in reviewer.get("/arbitration").data
    assert post(reviewer, event).get_json()["idempotent"] is True
    with app.app_context():
        assert Payment.query.one().status == expected
        assert EscrowSyncEvent.query.filter_by(action="resolve").count() == 1

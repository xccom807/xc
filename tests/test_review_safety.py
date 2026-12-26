"""Review uniqueness and score serialization use synthetic task records only."""
from extensions import db
from models import HelpRequest, HelpOffer, Review, User
from tests.test_p1_security import login


def test_repeated_review_does_not_apply_reputation_twice(app, client):
    with app.app_context():
        task = db.session.get(HelpRequest, 1)
        task.status = "completed"
        offer = HelpOffer.query.filter_by(request_id=task.id).one()
        offer.status = "completed"
        helper = db.session.get(User, offer.helper_id)
        helper.reputation_score = 0
        db.session.commit()

    login(client, "alice")
    data = {"rating": "5", "comment": "完成很好", "submit": "提交评价"}
    assert client.post("/requests/1", data=data).status_code == 302
    with app.app_context():
        score_after_first = db.session.get(User, 3).reputation_score
        assert Review.query.filter_by(request_id=1, reviewer_id=2).count() == 1
    assert client.post("/requests/1", data=data).status_code == 302
    with app.app_context():
        assert Review.query.filter_by(request_id=1, reviewer_id=2).count() == 1
        assert db.session.get(User, 3).reputation_score == score_after_first

"""Serialize task transitions; audit and notifications share the business transaction."""
from sqlalchemy import update
from werkzeug.exceptions import Conflict
from flask import url_for
from extensions import db
from models import HelpRequest, HelpOffer, EscrowBinding
from blockchain_service import stage_statement
from routes.helpers import notify


def lock_open(task_id):
    result = db.session.execute(update(HelpRequest).where(HelpRequest.id == task_id,
        HelpRequest.status == "open").values(status=HelpRequest.status))
    if result.rowcount != 1:
        db.session.rollback()
        raise Conflict("任务已经不处于开放状态。")
    db.session.expire_all()
    assert_no_active_lock(task_id)
    return db.session.get(HelpRequest, task_id)


def assert_no_active_lock(task_id):
    active = EscrowBinding.query.filter_by(task_id=task_id).filter(
        EscrowBinding.lock_state != "confirmed"
    ).first()
    if active:
        raise Conflict("该任务已有待核验的锁款交易，完成人工核对前不能修改、取消或接受其他申请。")


def submit(task_id, helper_id, message):
    try:
        task = lock_open(task_id)
        if task.user_id == helper_id or HelpOffer.query.filter_by(request_id=task_id, helper_id=helper_id).first():
            raise Conflict("不能重复申请或申请自己的任务。")
        offer = HelpOffer(request_id=task_id, helper_id=helper_id, message=message, status="pending")
        db.session.add(offer); db.session.flush()
        stage_statement("offer_submit", {"request_id": task_id, "offer_id": offer.id, "message_length": len(message)}, helper_id)
        notify(task.user_id, "offer_received", f"任务「{task.title[:40]}」收到新的帮助申请。", url_for("features.request_detail", request_id=task_id))
        db.session.commit()
        return offer
    except Exception:
        db.session.rollback()
        raise


def accept(task_id, offer_id, requester_id):
    try:
        task = lock_open(task_id)
        offer = db.session.get(HelpOffer, offer_id)
        if task.user_id != requester_id or (task.price and not task.is_volunteer):
            raise Conflict("此任务不能通过普通接受流程处理。")
        if not offer or offer.request_id != task_id or offer.status != "pending":
            raise Conflict("该申请已经被处理。")
        rejected = HelpOffer.query.filter_by(request_id=task_id, status="pending").filter(HelpOffer.id != offer_id).all()
        for other in rejected:
            other.status = "rejected"
            notify(other.helper_id, "offer_rejected", f"求助「{task.title[:40]}」已接受其他申请。", url_for("features.request_detail", request_id=task_id))
        offer.status, task.status = "accepted", "in_progress"
        stage_statement("offer_accepted", {"request_id": task_id, "offer_id": offer_id, "helper_id": offer.helper_id, "requester_id": requester_id}, requester_id)
        notify(offer.helper_id, "offer_accepted", f"您对「{task.title[:40]}」的帮助申请已被接受。", url_for("features.request_detail", request_id=task_id))
        name = offer.helper.full_name or offer.helper.username
        db.session.commit()
        return name
    except Exception:
        db.session.rollback()
        raise

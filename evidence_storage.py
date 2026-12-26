"""Opaque private attachments. Legacy absolute paths are never interpreted."""
from pathlib import Path
import secrets
import shutil
import re
from flask import current_app, abort, send_file
from flask_login import current_user
from models import HelpRequest, HelpOffer, EscrowBinding
from extensions import db


def root():
    configured = current_app.config.get("EVIDENCE_STORAGE_DIR")
    return Path(configured or (Path(current_app.instance_path) / "private-evidence")).resolve()


def store(upload):
    extension = Path(upload.filename).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", extension):
        abort(400)
    directory = root(); directory.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(16) + extension
    try:
        with (directory / key).open("xb") as output:
            shutil.copyfileobj(upload.stream, output)
    except Exception:
        (directory / key).unlink(missing_ok=True)
        raise
    return key


def discard(key):
    if key and re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,8}", key):
        (root() / key).unlink(missing_ok=True)


def download(evidence):
    task = db.session.get(HelpRequest, evidence.task_id)
    binding = EscrowBinding.query.filter_by(task_id=task.id).first()
    party = current_user.id in (task.user_id, evidence.user_id) or (binding and current_user.id in (binding.requester_id, binding.helper_id))
    party = party or HelpOffer.query.filter_by(request_id=task.id, helper_id=current_user.id).filter(HelpOffer.status.in_(("accepted", "completed"))).first()
    arbiter = task.status == "disputed" and current_user.reputation_score >= 80 and not current_user.is_blacklisted
    if not (party or arbiter or current_user.user_type == "admin"):
        abort(403)
    key = evidence.storage_key
    if not key or not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,8}", key):
        abort(404)
    path = (root() / key).resolve()
    if not path.is_relative_to(root()) or not path.is_file():
        abort(404)
    response = send_file(path, mimetype="application/octet-stream", as_attachment=True, download_name=f"evidence-{evidence.id}{path.suffix}", conditional=False)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response

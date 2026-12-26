"""Profile routes: view and edit user profiles."""

import uuid
import re
from pathlib import Path

from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app, send_from_directory, abort
from flask_login import login_required, current_user

from extensions import db
from blockchain_service import append_statement, maybe_seal_block

profile_bp = Blueprint("profile", __name__)

AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_TYPES = {
    "png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    "jpg": ("image/jpeg", b"\xff\xd8\xff"),
    "webp": ("image/webp", b"RIFF"),
}


def _avatar_root():
    configured = current_app.config.get("USER_MEDIA_DIR")
    root = Path(configured) if configured else Path(current_app.instance_path) / "user-media" / "avatars"
    root.mkdir(parents=True, exist_ok=True)
    return root


@profile_bp.get("/media/avatars/<string:filename>")
def avatar_media(filename):
    if not re.fullmatch(r"[a-f0-9]{32}\.(?:png|jpg|webp)", filename):
        abort(404)
    path = _avatar_root() / filename
    if not path.is_file():
        abort(404)
    response = send_from_directory(_avatar_root(), filename, conditional=True, max_age=3600)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-site"
    return response


def _store_avatar(upload):
    content = upload.stream.read(AVATAR_MAX_BYTES + 1)
    if len(content) > AVATAR_MAX_BYTES:
        raise ValueError("头像文件不能超过 2 MiB")
    if not content:
        raise ValueError("头像文件为空")
    extension = None
    for candidate, (mime, signature) in AVATAR_TYPES.items():
        if content.startswith(signature) and (candidate != "webp" or content[8:12] == b"WEBP"):
            if upload.mimetype and upload.mimetype.lower() not in (mime, "application/octet-stream"):
                raise ValueError("头像声明类型与文件内容不一致")
            extension = candidate
            break
    if extension is None:
        raise ValueError("头像仅支持经过签名核验的 PNG、JPEG 或 WebP 图片")
    filename = f"{uuid.uuid4().hex}.{extension}"
    target = _avatar_root() / filename
    target.write_bytes(content)
    return filename


def _remove_previous_avatar(value):
    if not isinstance(value, str) or not value.startswith("/media/avatars/"):
        return
    filename = value.rsplit("/", 1)[-1]
    if re.fullmatch(r"[a-f0-9]{32}\.(?:png|jpg|webp)", filename):
        try:
            (_avatar_root() / filename).unlink(missing_ok=True)
        except OSError:
            current_app.logger.warning("Unable to remove replaced avatar file")


@profile_bp.route("/u/<string:username>")
def profile_view(username: str):
    from models import User, HelpRequest, HelpOffer, Review, Statement

    user = User.query.filter_by(username=username).first_or_404()
    requests_completed = HelpRequest.query.filter_by(user_id=user.id, status="completed").count()
    helps_completed = HelpOffer.query.filter_by(helper_id=user.id, status="completed").count()
    total_offers_attempted = HelpOffer.query.filter(
        HelpOffer.helper_id == user.id, HelpOffer.status.in_(["accepted", "completed", "rejected"])
    ).count()
    success_rate = int((helps_completed / total_offers_attempted) * 100) if total_offers_attempted else 0

    score = float(getattr(user, "reputation_score", 0.0) or 0.0)
    if score >= 80:
        tier = "专家"
    elif score >= 50:
        tier = "可信赖"
    elif score >= 20:
        tier = "帮助者"
    else:
        tier = "新手"

    page = int(request.args.get("page", 1) or 1)
    per_page = 5
    reviews = Review.query.filter_by(reviewee_id=user.id).order_by(Review.created_at.desc()).paginate(page=page, per_page=per_page, error_out=False)
    latest_reputation_anchor = Statement.query.filter_by(user_id=user.id, kind="reputation_snapshot_anchored").order_by(Statement.created_at.desc()).first()

    return render_template(
        "profile/view.html",
        profile_user=user,
        stats={"requests_completed": requests_completed, "helps_completed": helps_completed, "success_rate": success_rate},
        tier=tier, reviews=reviews, latest_reputation_anchor=latest_reputation_anchor,
        can_anchor_reputation=(current_user.is_authenticated and current_user.id == user.id),
    )


@profile_bp.route("/settings/profile", methods=["GET", "POST"])
@login_required
def profile_edit():
    from forms import ProfileForm

    user = current_user
    form = ProfileForm(obj=user)
    if form.validate_on_submit():
        user.full_name = form.full_name.data or None
        user.phone = form.phone.data or None
        user.location = form.location.data or None
        user.bio = form.bio.data or None
        user.skills = form.skills.data or None

        previous_avatar = user.avatar_url
        new_avatar_name = None
        if form.avatar.data:
            file = form.avatar.data
            if hasattr(file, 'filename') and file.filename:
                try:
                    new_avatar_name = _store_avatar(file)
                except ValueError as error:
                    flash(str(error), "error")
                    db.session.rollback()
                    return render_template("profile/edit.html", form=form), 400
                user.avatar_url = url_for("profile.avatar_media", filename=new_avatar_name)

        try:
            user.latitude = float(form.latitude.data) if form.latitude.data is not None else None
        except Exception:
            user.latitude = None
        try:
            user.longitude = float(form.longitude.data) if form.longitude.data is not None else None
        except Exception:
            user.longitude = None
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            if new_avatar_name:
                try:
                    (_avatar_root() / new_avatar_name).unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        if new_avatar_name and previous_avatar != user.avatar_url:
            _remove_previous_avatar(previous_avatar)

        try:
            append_statement(
                kind="profile_update",
                payload={"updated_fields": [field for field in ["full_name", "phone", "location", "bio", "skills", "avatar", "latitude", "longitude"] if getattr(form, field).data is not None]},
                user_id=current_user.id,
            )
            maybe_seal_block()
        except Exception:  # noqa: BLE001
            pass

        flash("个人资料已更新。", "success")
        return redirect(url_for("profile.profile_view", username=user.username))

    if request.method == "POST" and form.errors:
        for field, errs in form.errors.items():
            for e in errs:
                flash(f"{field}: {e}", "error")
    return render_template("profile/edit.html", form=form)

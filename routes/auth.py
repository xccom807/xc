"""Authentication routes: signup, login, logout, password reset/change."""

import secrets
import hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_required, login_user, logout_user, current_user

from extensions import db
from blockchain_service import append_statement, maybe_seal_block

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/signup", methods=["GET", "POST"])
def signup():
    from models import User
    from forms import SignUpForm

    form = SignUpForm()
    if form.validate_on_submit():
        existing_email = User.query.filter_by(email=form.email.data.lower()).first()
        existing_user = User.query.filter_by(username=form.username.data).first()
        if existing_email:
            flash("该邮箱已被注册。", "error")
            return render_template("auth/signup.html", form=form)
        if existing_user:
            flash("该用户名已被占用。", "error")
            return render_template("auth/signup.html", form=form)

        user = User(
            username=form.username.data,
            email=form.email.data.lower(),
            full_name=form.full_name.data or None,
            phone=form.phone.data or None,
            location=form.location.data or None,
        )
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        try:
            append_statement(
                kind="signup",
                payload={"username": user.username, "email": user.email},
                user_id=user.id,
            )
            maybe_seal_block()
        except Exception:  # noqa: BLE001
            pass
        flash("账号创建成功，请登录。", "success")
        return redirect(url_for("auth.login"))

    if request.method == "POST" and form.errors:
        for field, errs in form.errors.items():
            for e in errs:
                flash(f"{field}: {e}", "error")
    return render_template("auth/signup.html", form=form)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.post_login_redirect"))

    from models import User
    from forms import LoginForm

    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data.lower()).first()
        if user and user.is_active and user.check_password(form.password.data):
            session.clear()
            login_user(user, remember=form.remember_me.data)
            try:
                append_statement(
                    kind="login",
                    payload={"remember": bool(form.remember_me.data)},
                    user_id=user.id,
                )
                maybe_seal_block()
            except Exception:  # noqa: BLE001
                pass
            if user.is_blacklisted:
                flash("您的账号已被管理员列入黑名单，部分功能受限，可前往申诉页面申请复核。", "warning")
            else:
                flash("登录成功。", "success")
            return redirect(url_for("main.post_login_redirect"))
        flash("邮箱或密码错误。", "error")
    if request.method == "POST" and form.errors:
        for field, errs in form.errors.items():
            for e in errs:
                flash(f"{field}: {e}", "error")
    return render_template("auth/login.html", form=form)


@auth_bp.route("/logout")
@login_required
def logout():
    uid = getattr(current_user, "id", None)
    logout_user()
    session.clear()
    try:
        append_statement(kind="logout", payload={}, user_id=uid)
        maybe_seal_block()
    except Exception:  # noqa: BLE001
        pass
    flash("您已退出登录。", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    from models import User, PasswordResetToken
    from forms import ForgotPasswordForm

    form = ForgotPasswordForm()
    if form.validate_on_submit():
        delivery = current_app.config.get("PASSWORD_RESET_DELIVERY")
        origin = str(current_app.config.get("PASSWORD_RESET_ORIGIN", "")).rstrip("/")
        parsed = urlsplit(origin)
        trusted = (current_app.config.get("PASSWORD_RESET_ENABLED") and callable(delivery)
                   and parsed.scheme == "https" and bool(parsed.hostname)
                   and not parsed.username and not parsed.password
                   and not parsed.path and not parsed.query and not parsed.fragment)
        if trusted:
            user = User.query.filter_by(email=form.email.data.lower(), disabled_at=None).first()
            if user:
                now = datetime.now(timezone.utc)
                cutoff = now - timedelta(seconds=max(60, int(current_app.config.get("PASSWORD_RESET_MIN_INTERVAL_SECONDS", 60))))
                recent = PasswordResetToken.query.filter(
                    PasswordResetToken.user_id == user.id,
                    PasswordResetToken.created_at >= cutoff).first()
                if recent is None:
                    PasswordResetToken.query.filter_by(user_id=user.id, used=False).update({"used": True})
                    raw = secrets.token_urlsafe(32)
                    digest = hashlib.sha256(raw.encode()).hexdigest()
                    prt = PasswordResetToken(user_id=user.id, token=digest, token_format="sha256-v1")
                    db.session.add(prt)
                    db.session.commit()
                    try:
                        delivery(user.email, origin + url_for("auth.reset_password", token=raw))
                    except Exception:
                        prt.used = True
                        db.session.commit()
                        current_app.logger.warning("Password recovery delivery failed; token revoked")
        flash("如果该邮箱符合恢复条件且恢复服务已启用，将通过可信渠道发送重置指引。", "info")
        return redirect(url_for("auth.forgot_password"))
    return render_template("auth/forgot_password.html", form=form)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token: str):
    from models import PasswordResetToken, User
    from forms import ResetPasswordForm

    digest = hashlib.sha256(token.encode()).hexdigest()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
    prt = PasswordResetToken.query.filter(
        PasswordResetToken.token == digest, PasswordResetToken.used.is_(False),
        PasswordResetToken.token_format == "sha256-v1", PasswordResetToken.created_at >= cutoff).first()
    if prt is None or not prt.user.is_active:
        flash("重置链接无效或已过期。", "error")
        return redirect(url_for("auth.forgot_password"))
    form = ResetPasswordForm()
    if form.validate_on_submit():
        from werkzeug.security import generate_password_hash
        password_hash = generate_password_hash(form.password.data)
        uid, version = prt.user_id, prt.user.auth_version
        claimed = PasswordResetToken.query.filter(
            PasswordResetToken.id == prt.id, PasswordResetToken.used.is_(False),
            PasswordResetToken.created_at >= cutoff).update({"used": True}, synchronize_session=False)
        changed = User.query.filter_by(id=uid, auth_version=version, disabled_at=None).update(
            {"password_hash": password_hash, "auth_version": User.auth_version + 1}) if claimed == 1 else 0
        if claimed != 1 or changed != 1:
            db.session.rollback()
            flash("重置链接无效或已过期。", "error")
            return redirect(url_for("auth.forgot_password"))
        PasswordResetToken.query.filter_by(user_id=uid, used=False).update({"used": True})
        db.session.commit()
        logout_user()
        session.clear()
        flash("密码已重置，请登录。", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/reset_password.html", form=form, token=token)


@auth_bp.route("/settings/password", methods=["GET", "POST"])
@login_required
def change_password():
    from forms import ChangePasswordForm

    form = ChangePasswordForm()
    if form.validate_on_submit():
        if not current_user.check_password(form.current_password.data):
            flash("当前密码不正确。", "error")
            return render_template("auth/change_password.html", form=form)

        from models import User, PasswordResetToken
        from werkzeug.security import generate_password_hash
        uid, version = current_user.id, current_user.auth_version
        changed = User.query.filter_by(id=uid, auth_version=version, disabled_at=None).update(
            {"password_hash": generate_password_hash(form.new_password.data), "auth_version": User.auth_version + 1})
        if changed != 1:
            db.session.rollback()
            return redirect(url_for("auth.login"))
        PasswordResetToken.query.filter_by(user_id=uid, used=False).update({"used": True})
        db.session.commit()
        try:
            append_statement(kind="password_changed", payload={}, user_id=uid)
            maybe_seal_block()
        except Exception:  # noqa: BLE001
            pass
        logout_user()
        session.clear()
        flash("密码修改成功，请重新登录。", "success")
        return redirect(url_for("auth.login"))

    if request.method == "POST" and form.errors:
        for field, errs in form.errors.items():
            for e in errs:
                flash(f"{field}: {e}", "error")
    return render_template("auth/change_password.html", form=form)

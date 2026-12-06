"""Login, logout, 2-step, forgot/reset, change password, first-run setup. No registration route exists."""
import hmac
from datetime import timedelta
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, select

from . import security, services
from .db import Session, utcnow
from .models import PasswordReset, User

bp = Blueprint("auth", __name__)
GENERIC = "That username and password do not match. Please check them and try again."
ROLE = {"user": "user", "admin": "admin"}


def norm(s):
    return (s or "").strip().lower()[:64]


def safe_next(n):
    p = urlsplit(n or "")
    return n if n and n.startswith("/") and not n.startswith("//") and "\\" not in n and not p.netloc else None


def home(kind):
    return url_for("admin.dashboard") if kind == "admin" else url_for("auth.apps")


def _finish_login(user, kind):
    user.last_login_at = utcnow()
    user.failed_count = 0
    Session.commit()
    services.audit("login_ok", f"{kind} login", actor=user.username)
    g.sess_out = security.new_session(user)
    if user.must_change_password:
        return redirect(url_for("auth.change_password_admin" if kind == "admin" else "auth.change_password"))
    return redirect((safe_next(request.args.get("next")) if kind == "user" else None) or home(kind))


def login_view(kind):
    tmpl = "login.html" if kind == "user" else "admin_login.html"
    if request.method == "GET":
        return render_template(tmpl)
    username, pw = norm(request.form.get("username")), request.form.get("password", "")
    ip = services.client_ip(request.environ, current_app.config["TRUST_X_FORWARDED_FOR"])
    services.maybe_prune()
    if services.throttled(ip, username):
        return render_template(tmpl, error="Too many tries. Please wait 15 minutes, then try again."), 429
    user = Session.scalar(select(User).where(User.username == username))
    ok = False
    if user and user.role == ROLE[kind] and not user.disabled:
        ok = security.check_password(user.password_hash, pw)
    else:
        security.fake_check(pw)  # same time for unknown names
    services.record_attempt(ip, username, ok)
    if not ok:
        if user:
            user.failed_count += 1
            Session.commit()
        # an unknown name is not stored: it may be a password typed in the wrong box
        services.audit("login_failed", "wrong password" if user else "unknown username", actor=user.username if user else "-")
        return render_template(tmpl, error=GENERIC), 401
    if kind == "admin" and services.get_setting("admin_2fa") == "1":
        g.sess_out = security.new_session(user, pending=True)
        return redirect(url_for("auth.admin_2fa"))
    return _finish_login(user, kind)


@bp.route("/login", methods=["GET", "POST"])
def login():
    return login_view("user")


@bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    return login_view("admin")


@bp.route("/admin/2fa", methods=["GET", "POST"])
def admin_2fa():
    d = security.read_session(request.headers.get("Cookie"), "admin")
    user = Session.get(User, d["uid"]) if d and d.get("p") else None
    if not user or user.session_version != d["v"] or user.disabled or user.role != "admin":
        return redirect(url_for("auth.admin_login"))
    g.sess = None  # keep the pending cookie as it is
    if not user.totp_secret:
        import pyotp
        user.totp_secret = security.encrypt(pyotp.random_base32())
        Session.commit()
    secret = security.decrypt(user.totp_secret)
    if request.method == "POST":
        ip = services.client_ip(request.environ, current_app.config["TRUST_X_FORWARDED_FOR"])
        if services.throttled(ip, user.username):
            return render_template("admin_2fa.html", error="Too many tries. Please wait 15 minutes."), 429
        if security.totp_ok(secret, request.form.get("code")):
            user.totp_confirmed = True
            services.record_attempt(ip, user.username, True)
            return _finish_login(user, "admin")
        services.record_attempt(ip, user.username, False)
        services.audit("login_failed", "wrong two-step code", actor=user.username)
        return render_template("admin_2fa.html", error="That code is not right. Try the newest code on your phone."), 401
    show = None if user.totp_confirmed else {
        "secret": secret, "uri": f"otpauth://totp/RS%20Infotech%20Portal:{user.username}?secret={secret}&issuer=RS%20Infotech%20Portal"}
    return render_template("admin_2fa.html", setup=show)


@bp.post("/logout")
@bp.post("/admin/logout")
def logout():
    if g.user:
        services.audit("logout", "")
    g.sess_clear = True
    return redirect(url_for("auth.admin_login" if g.kind == "admin" else "auth.login"))


@bp.route("/")
def index():
    return redirect(url_for("auth.apps") if g.user else url_for("auth.login"))


@bp.route("/apps")
def apps():
    if not g.user:
        return redirect(url_for("auth.login"))
    if g.user.must_change_password:
        return redirect(url_for("auth.change_password"))
    company = g.user.company
    items = [a for a in (company.apps if company else []) if a.enabled]
    if len(items) == 1:
        return redirect("/" + items[0].slug + "/")
    return render_template("apps.html", items=items)


# ---- change password -------------------------------------------------------
def change_pw_view():
    if not g.user:
        return redirect(url_for("auth.admin_login" if g.kind == "admin" else "auth.login"))
    forced = g.user.must_change_password
    if request.method == "POST":
        cur, new, again = (request.form.get(k, "") for k in ("current", "new", "again"))
        err = None
        if not security.check_password(g.user.password_hash, cur):
            err = "The current password is not correct."
        elif new != again:
            err = "The two new passwords are not the same."
        elif new == cur:
            err = "Please choose a password that is different from the current one."
        else:
            err = security.password_problem(new, g.user.username)
        if err:
            return render_template("change_password.html", error=err, forced=forced), 400
        g.user.password_hash = security.hash_password(new)
        g.user.must_change_password = False
        g.user.session_version += 1  # signs out every other device
        Session.commit()
        services.audit("password_changed", "")
        g.sess_out = dict(g.sess, v=g.user.session_version)
        flash("Your password has been changed.", "ok")
        return redirect(home(g.kind))
    return render_template("change_password.html", forced=forced)


@bp.route("/change-password", methods=["GET", "POST"])
def change_password():
    return change_pw_view()


@bp.route("/admin/change-password", methods=["GET", "POST"])
def change_password_admin():
    return change_pw_view()


# ---- forgot / reset --------------------------------------------------------
@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "GET":
        return render_template("forgot.html")
    username = norm(request.form.get("username"))
    user = Session.scalar(select(User).where(User.username == username))
    if user and user.email and not user.disabled:
        recent = Session.scalar(select(func.count()).where(PasswordReset.user_id == user.id, PasswordReset.created_at > utcnow() - timedelta(hours=1)))
        if recent < 3:
            raw, h = security.new_token()
            Session.add(PasswordReset(user_id=user.id, token_hash=h, expires_at=utcnow() + timedelta(minutes=30)))
            Session.commit()
            services.audit("reset_requested", "", actor=user.username)
            link = f"{current_app.config['PORTAL_URL']}/reset/{raw}"
            body = f"Hello {user.username},\n\nOpen this link to choose a new password. It works once and expires in 30 minutes:\n{link}\n\nIf you did not ask for this, ignore this email."
            to = user.email

            def send():  # after the page is sent, so the response time is the same for unknown names
                try:
                    services.send_mail(to, "Reset your R&S Info Tech password", body)
                except Exception as exc:
                    services.audit("mail_failed", f"{type(exc).__name__}", actor="system")
            if current_app.testing:
                send()
            else:
                g.after_send = send
    resp = current_app.make_response(render_template("forgot.html", done=True))
    if getattr(g, "after_send", None):
        resp.call_on_close(g.after_send)
    return resp


def _valid_reset(raw):
    r = Session.scalar(select(PasswordReset).where(PasswordReset.token_hash == security.token_hash(raw)))
    if not r or r.used_at or r.expires_at < utcnow():
        return None, None
    u = Session.get(User, r.user_id)
    return (r, u) if u and not u.disabled else (None, None)


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    r, user = _valid_reset(token)
    if not r:
        return render_template("message.html", title="This link no longer works",
                               text="It has expired or was already used. Please ask for a new one."), 410
    if request.method == "POST":
        new, again = request.form.get("new", ""), request.form.get("again", "")
        err = "The two passwords are not the same." if new != again else security.password_problem(new, user.username)
        if err:
            return render_template("reset.html", error=err), 400
        user.password_hash = security.hash_password(new)
        user.must_change_password = False
        user.session_version += 1
        user.failed_count = 0
        services.clear_failures(user.username)
        for other in Session.scalars(select(PasswordReset).where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))):
            other.used_at = utcnow()
        Session.commit()
        services.audit("password_reset", "via email link", actor=user.username)
        flash("Your password has been changed. Please log in.", "ok")
        return redirect(url_for("auth.admin_login" if user.role == "admin" else "auth.login"))
    return render_template("reset.html")


# ---- first run -------------------------------------------------------------
@bp.route("/setup", methods=["GET", "POST"])
def setup():
    token = current_app.config["SETUP_TOKEN"]
    if not token or Session.scalar(select(func.count()).where(User.role == "admin")):
        abort(404)
    if request.method == "GET":
        return render_template("setup.html")
    f = request.form
    ip = services.client_ip(request.environ, current_app.config["TRUST_X_FORWARDED_FOR"])
    if services.throttled(ip, "#setup"):
        return render_template("setup.html", error="Too many tries. Please wait 15 minutes."), 429
    username = norm(f.get("username"))
    err = None
    if not hmac.compare_digest(f.get("setup_token", ""), token):
        services.record_attempt(ip, "#setup", False)
        err = "The setup code is not correct."
    elif not username or not f.get("email"):
        err = "Please fill in every box."
    elif f.get("password") != f.get("again"):
        err = "The two passwords are not the same."
    else:
        err = security.password_problem(f.get("password", ""), username)
    if err:
        return render_template("setup.html", error=err), 400
    Session.add(User(username=username, email=f["email"].strip()[:190], role="admin", must_change_password=False,
                     password_hash=security.hash_password(f["password"])))
    Session.commit()
    services.sync_apps()
    services.audit("setup", "first administrator created", actor=username)
    flash("The first administrator was created. Now remove SETUP_TOKEN from .env, then log in.", "ok")
    return redirect(url_for("auth.admin_login"))

"""Admin screens. Every action is a POST with CSRF, audited, and answered with a plain message."""
import re

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from . import diagnostics, installer, security, services
from .db import Session, utcnow
from .models import App, AppRelease, AuditLog, Company, PasswordRequest, User

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def require_admin():
    if not g.user:
        return redirect(url_for("auth.admin_login"))
    if g.user.must_change_password:
        return redirect(url_for("auth.change_password_admin"))


def dropped():
    return int(services.get_setting("dropped_requests", "0") or 0)


def page():
    try:
        return int(request.args.get("page", 1))
    except ValueError:
        return 1


def back(endpoint="admin.dashboard", **kw):
    return redirect(url_for(endpoint, **kw))


def ok(msg):
    flash(msg, "ok")


def bad(msg):
    flash(msg, "error")


def slip(user, password, heading):
    return render_template("secret.html", u=user, password=password, heading=heading,
                           login_url=current_app.config["PORTAL_URL"] + ("/admin/login" if user.role == "admin" else "/login"))


@bp.route("/")
def dashboard():
    counts = {n: Session.scalar(select(func.count()).select_from(m)) for n, m in (("companies", Company), ("users", User), ("apps", App))}
    recent = Session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(5)).all()
    pending = Session.scalar(select(func.count()).where(PasswordRequest.done_at.is_(None)))
    return render_template("dashboard.html", counts=counts, recent=recent, pending=pending, dropped=dropped(),
                           one_admin=services.active_admin_count() < 2)


# ---- companies -------------------------------------------------------------
@bp.route("/companies")
def companies():
    stmt = select(Company).order_by(Company.name)
    pg = services.paginate(stmt, page())
    counts = dict(Session.execute(select(User.company_id, func.count()).group_by(User.company_id)).all())
    return render_template("companies.html", pg=pg, counts=counts)


def _apply_apps(company):
    ids = [int(i) for i in request.form.getlist("apps") if i.isdigit()]
    company.apps = Session.scalars(select(App).where(App.id.in_(ids))).all() if ids else []


@bp.route("/companies/new", methods=["GET", "POST"])
def company_new():
    services.sync_apps()
    all_apps = Session.scalars(select(App).order_by(App.name)).all()
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:120]
        if not name:
            bad("Please type the company name.")
        elif Session.scalar(select(Company).where(Company.name == name)):
            bad("A company with that name already exists.")
        else:
            c = Company(name=name)
            _apply_apps(c)
            Session.add(c)
            Session.commit()
            services.audit("company_created", name)
            ok(f"The company “{name}” was added.")
            return back("admin.company_edit", cid=c.id)
    return render_template("company_form.html", c=None, all_apps=all_apps, chosen=set())


@bp.route("/companies/<int:cid>", methods=["GET", "POST"])
def company_edit(cid):
    c = Session.get(Company, cid) or abort404()
    all_apps = Session.scalars(select(App).order_by(App.name)).all()
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:120]
        clash = Session.scalar(select(Company).where(Company.name == name, Company.id != cid))
        if not name or clash:
            bad("Please type a company name that is not used by another company.")
        else:
            c.name = name
            _apply_apps(c)
            Session.commit()
            services.audit("company_updated", f"{name}: apps {', '.join(a.slug for a in c.apps) or 'none'}")
            ok("Saved.")
            return back("admin.company_edit", cid=cid)
    users = Session.scalars(select(User).where(User.company_id == cid).order_by(User.username).limit(25)).all()
    return render_template("company_form.html", c=c, all_apps=all_apps, chosen={a.id for a in c.apps}, users=users)


def abort404():
    abort(404)


# ---- users -----------------------------------------------------------------
@bp.route("/users")
def users():
    stmt = select(User).order_by(User.username)
    cid = request.args.get("company", type=int)
    if cid:
        stmt = stmt.where(User.company_id == cid)
    return render_template("users.html", pg=services.paginate(stmt, page()), cid=cid)


@bp.route("/users/new", methods=["GET", "POST"])
def user_new():
    companies_ = Session.scalars(select(Company).order_by(Company.name)).all()
    if request.method == "POST":
        f = request.form
        username = f.get("username", "").strip().lower()[:64]
        role = "admin" if f.get("role") == "admin" else "user"
        cid = f.get("company_id", type=int) if role == "user" else None
        email = f.get("email", "").strip()[:190]
        if not re.fullmatch(r"[a-z0-9._@-]{3,64}", username):
            bad("The username needs 3 or more letters or numbers (no spaces).")
        elif email and "@" not in email:
            bad("That email address does not look right.")
        elif Session.scalar(select(User).where(User.username == username)):
            bad("That username is already taken.")
        elif role == "user" and not Session.get(Company, cid or 0):
            bad("Please choose the company this person works for.")
        else:
            pw = security.temp_password()
            u = User(username=username, email=email, role=role, company_id=cid, must_change_password=True,
                     password_hash=security.hash_password(pw))
            Session.add(u)
            Session.commit()
            services.audit("user_created", f"{username} ({role})")
            return slip(u, pw, "New account created")
    return render_template("user_form.html", companies=companies_, cid=request.args.get("company", type=int))


def give_password(u):
    """New temporary password for u (shown once by the caller). Also answers any waiting request."""
    pw = security.temp_password()
    u.password_hash = security.hash_password(pw)
    u.must_change_password = True
    u.session_version += 1
    u.failed_count = 0
    services.clear_failures(u.username)
    for r in Session.scalars(select(PasswordRequest).where(PasswordRequest.user_id == u.id, PasswordRequest.done_at.is_(None))):
        r.done_at, r.outcome = utcnow(), "reset"
    Session.commit()
    services.audit("password_given", f"new temporary password for {u.username}")
    return pw


@bp.route("/users/<int:uid>")
def user_view(uid):
    u = Session.get(User, uid) or abort404()
    return render_template("user_view.html", u=u, companies=Session.scalars(select(Company).order_by(Company.name)).all(),
                           two_step=services.get_setting("admin_2fa") == "1")


@bp.post("/users/<int:uid>/<action>")
def user_action(uid, action):
    u = Session.get(User, uid) or abort404()
    me = g.user
    if action == "reset":
        return slip(u, give_password(u), "New password created")
    if action == "toggle":
        if not u.disabled and u.role == "admin" and (u.id == me.id or services.active_admin_count() <= 1):
            bad("You cannot switch off the last working administrator, or yourself.")
        else:
            u.disabled = not u.disabled
            u.session_version += 1
            Session.commit()
            services.audit("user_disabled" if u.disabled else "user_enabled", u.username)
            ok(f"{u.username} is now {'switched off' if u.disabled else 'switched on'}.")
    elif action == "logout-everywhere":
        u.session_version += 1
        Session.commit()
        services.audit("logout_everywhere", u.username)
        ok(f"{u.username} was logged out on every device.")
        if u.id == me.id:
            g.sess_clear = True
            return redirect(url_for("auth.admin_login"))
    elif action == "move":
        cid = request.form.get("company_id", type=int)
        if u.role != "user" or not Session.get(Company, cid or 0):
            bad("Please choose a company.")
        else:
            u.company_id = cid
            Session.commit()
            services.audit("user_moved", f"{u.username} to company {cid}")
            ok("Moved to the other company.")
    elif action == "reset-2fa":
        u.totp_secret, u.totp_confirmed = None, False
        Session.commit()
        services.audit("two_step_reset", u.username)
        ok("The two-step code was reset. It will be set up again at the next login.")
    elif action == "delete":
        total_admins = Session.scalar(select(func.count()).where(User.role == "admin"))
        if u.role == "admin" and (total_admins <= 1 or (not u.disabled and services.active_admin_count() <= 1)):
            bad("This is the last administrator and cannot be removed.")
        elif u.id == me.id:
            bad("You cannot remove your own account while you are logged in with it.")
        else:
            Session.delete(u)
            Session.commit()
            services.audit("user_deleted", u.username)
            ok(f"{u.username} was removed.")
            return back("admin.users")
    return back("admin.user_view", uid=uid)


# ---- password requests ---------------------------------------------------
@bp.route("/requests")
def requests_list():
    stmt = (select(PasswordRequest).where(PasswordRequest.done_at.is_(None)).order_by(PasswordRequest.id)
            .options(joinedload(PasswordRequest.user).joinedload(User.company)))
    return render_template("requests.html", pg=services.paginate(stmt, page()), dropped=dropped())


@bp.post("/requests/acknowledge")
def requests_acknowledge():
    services.set_setting("dropped_requests", "0")
    ok("Counter cleared.")
    return back("admin.requests_list")


@bp.post("/requests/<int:rid>/<action>")
def request_action(rid, action):
    r = Session.get(PasswordRequest, rid) or abort404()
    if r.done_at or action not in ("reset", "dismiss"):
        bad("That request was already handled.")
        return back("admin.requests_list")
    if action == "reset":
        return slip(r.user, give_password(r.user), "New password created")
    r.done_at, r.outcome = utcnow(), "dismissed"
    Session.commit()
    services.audit("request_dismissed", r.user.username)
    ok("The request was dismissed.")
    return back("admin.requests_list")


# ---- apps ------------------------------------------------------------------
@bp.route("/apps")
def apps():
    services.sync_apps()
    installer.refresh_stale()
    pg = services.paginate(select(App).order_by(App.name), page())
    lines = {a.id: installer.status_line(a) for a in pg["items"]}
    can_back = {a.id: Session.scalar(select(func.count()).where(AppRelease.app_id == a.id)) > 1 for a in pg["items"]}
    return render_template("apps_admin.html", pg=pg, lines=lines, can_back=can_back, portal_url=current_app.config["PORTAL_URL"],
                           hook_ready=bool(services.get_setting("webhook_secret_enc")))


@bp.route("/apps/new", methods=["GET", "POST"])
def app_new():
    if request.method == "POST":
        f = request.form
        token = f.get("token", "").strip() if f.get("private") else ""
        if not f.get("understood"):
            bad("Please tick the box to confirm that this app was written by us.")
        elif f.get("private") and not token:
            bad("Please paste the access token for the private repository.")
        else:
            done, msg = installer.start_add(f.get("repo", ""), f.get("branch", "").strip() or "main", token or None)
            (ok if done else bad)(msg)
            if done:
                return back("admin.apps")
    return render_template("app_form.html")


def _app_action(aid, fn):
    a = Session.get(App, aid) or abort404()
    done, msg = fn(a)
    (ok if done else bad)(msg)
    return back("admin.apps")


@bp.post("/apps/<int:aid>/deploy")
def app_deploy(aid):
    return _app_action(aid, lambda a: installer.start_deploy(a) if a.repo_url else installer.refuse(a.slug, "This app is built into the portal: it is updated with the portal itself."))


@bp.post("/apps/<int:aid>/rollback")
def app_rollback(aid):
    return _app_action(aid, installer.rollback)


@bp.post("/apps/<int:aid>/remove")
def app_remove(aid):
    return _app_action(aid, installer.remove)


@bp.post("/apps/<int:aid>/toggle")
def app_toggle(aid):
    a = Session.get(App, aid) or abort404()
    a.enabled = not a.enabled
    Session.commit()
    services.audit("app_enabled" if a.enabled else "app_disabled", a.slug)
    ok(f"“{a.name}” is now {'on' if a.enabled else 'off'}.")
    return back("admin.apps")


# ---- activity, settings, diagnostics ----------------------------------------
@bp.route("/activity")
def activity():
    return render_template("activity.html", pg=services.paginate(select(AuditLog).order_by(AuditLog.id.desc()), page()))


@bp.route("/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        services.set_setting("admin_2fa", "1" if request.form.get("admin_2fa") else "0")
        services.audit("settings_changed", "two-step login")
        ok("Settings saved.")
        return back("admin.settings")
    return render_template("settings.html", two_step=services.get_setting("admin_2fa") == "1",
                           hook_ready=bool(services.get_setting("webhook_secret_enc")))


@bp.post("/settings/webhook-secret")
def webhook_secret():
    import secrets
    secret = secrets.token_urlsafe(32)
    services.set_setting("webhook_secret_enc", security.encrypt(secret))
    services.audit("webhook_secret_made", "")
    return render_template("webhook_secret.html", secret=secret)  # shown once, never stored in clear


@bp.route("/diagnostics", methods=["GET", "POST"])
def diagnostics_page():
    results = diagnostics.run_all() if request.method == "POST" else None
    return render_template("diagnostics.html", results=results)

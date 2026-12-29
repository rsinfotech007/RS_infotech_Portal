"""Admin screens. Every action is a POST with CSRF, audited, and answered with a plain message."""
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

from . import diagnostics, export, geo, installer, security, services, sub_companies
from .db import Session, utcnow
from .models import App, AppRelease, AuditLog, Company, PasswordRequest, SubCompany, User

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


EXPORT_MAX = 20000  # rows per Excel file: keeps memory small on shared hosting


def when(dt):
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""


def qs():
    """The current filters as a query string (without the page number), for pager and Excel links."""
    return urlencode({k: v for k, v in request.args.items() if k != "page" and v})


def download(name, headers, stmt, make_row):
    """Excel file of everything the list holds (up to EXPORT_MAX rows); the download is written to the Activity log."""
    items = Session.scalars(stmt.limit(EXPORT_MAX + 1)).all()
    rows = [make_row(i, x) for i, x in enumerate(items[:EXPORT_MAX], start=1)]
    if len(items) > EXPORT_MAX:  # never cut silently: say so inside the file
        rows.append([f"Only the first {EXPORT_MAX:,} rows are included; narrow the list with filters for the rest."])
    services.audit("export_downloaded", f"{name}: {len(rows)} rows")
    return Response(export.xlsx(name, headers, rows), mimetype=export.MIME,
                    headers={"Content-Disposition": f'attachment; filename="{name.lower().replace(" ", "-")}-{utcnow():%Y-%m-%d}.xlsx"'})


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


@bp.route("/companies/export.xlsx")
def companies_export():
    counts = dict(Session.execute(select(User.company_id, func.count()).group_by(User.company_id)).all())
    return download("Companies", ["S.No", "Company name", "GST number", "Address", "City", "State", "Country", "Apps", "People", "Date added"],
                    select(Company).order_by(Company.name).options(selectinload(Company.apps)),
                    lambda i, c: [i, c.name, c.gst_number, c.full_address, c.city, c.state, c.country,
                                  ", ".join(a.name for a in c.apps), counts.get(c.id, 0), when(c.created_at)])


def _grant(u, ids):
    """Give u exactly these apps, but only ones the company has (a tampered id is ignored)."""
    allowed = {a.id for a in u.company.apps} if u.company else set()
    wanted = [i for i in ids if i in allowed]
    u.apps = Session.scalars(select(App).where(App.id.in_(wanted))).all() if wanted else []


def _ids(name="apps"):
    return [int(i) for i in request.form.getlist(name) if i.isdigit()]


def _apply_apps(company):
    ids = [int(i) for i in request.form.getlist("apps") if i.isdigit()]
    company.apps = Session.scalars(select(App).where(App.id.in_(ids))).all() if ids else []


GST_RE = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")


def _details():
    """The company's text fields from the form -> (values, error message or None)."""
    f = request.form
    v = {k: f.get(k, "").strip()[:n] for k, n in (("name", 120), ("address1", 150), ("address2", 150), ("city", 80))}
    v["gst_number"] = f.get("gst_number", "").strip().upper().replace(" ", "")[:15]
    v["country"], v["state"] = f.get("country", "").strip(), f.get("state", "").strip()
    v["has_sub_companies"] = bool(f.get("has_sub_companies"))
    err = None
    if not v["name"]:
        err = "Please type the company name."
    elif v["gst_number"] and not GST_RE.fullmatch(v["gst_number"]):
        err = "The GST number must have 15 letters and numbers, for example 27ABCDE1234F1Z5."
    elif v["country"] and v["country"] not in geo.COUNTRIES:
        err = "Please choose the country from the list."
    elif v["state"] and v["state"] not in geo.STATES.get(v["country"], []):
        err = "Please choose the state from the list."
    return v, err


def _company_form(c, v, all_apps, chosen, **kw):
    return render_template("company_form.html", c=c, f=v, all_apps=all_apps, chosen=chosen, countries=geo.COUNTRIES,
                           states=geo.STATES, state_list=geo.STATES.get(v.get("country"), []), **kw)


@bp.route("/companies/new", methods=["GET", "POST"])
def company_new():
    services.sync_apps()
    all_apps = Session.scalars(select(App).order_by(App.name)).all()
    v, chosen = {"country": "India"}, set()
    if request.method == "POST":
        v, err = _details()
        chosen = {int(i) for i in request.form.getlist("apps") if i.isdigit()}
        if not err and Session.scalar(select(Company).where(Company.name == v["name"])):
            err = "A company with that name already exists."
        if err:
            bad(err)
        else:
            c = Company(**v)
            _apply_apps(c)
            Session.add(c)
            Session.commit()
            services.audit("company_created", v["name"])
            if c.has_sub_companies:
                services.audit("sub_companies_on", f"{c.name}: list of other companies switched on")
            ok(f"The company “{v['name']}” was added.")
            return back("admin.company_edit", cid=c.id)
    return _company_form(None, v, all_apps, chosen)


@bp.route("/companies/<int:cid>", methods=["GET", "POST"])
def company_edit(cid):
    c = Session.get(Company, cid) or abort404()
    all_apps = Session.scalars(select(App).order_by(App.name)).all()
    v = {k: getattr(c, k) for k in ("name", "gst_number", "address1", "address2", "city", "state", "country", "has_sub_companies")}
    chosen = {a.id for a in c.apps}
    was_on = c.has_sub_companies
    if request.method == "POST":
        v, err = _details()
        chosen = {int(i) for i in request.form.getlist("apps") if i.isdigit()}
        if not err and Session.scalar(select(Company).where(Company.name == v["name"], Company.id != cid)):
            err = "Please type a company name that is not used by another company."
        if err:
            bad(err)
        else:
            for k, val in v.items():
                setattr(c, k, val)
            _apply_apps(c)
            for person in Session.scalars(select(User).where(User.company_id == cid)):
                person.apps = [a for a in person.apps if a in c.apps]
            Session.commit()
            services.audit("company_updated", f"{v['name']}: apps {', '.join(a.slug for a in c.apps) or 'none'}")
            if c.has_sub_companies != was_on:
                kept = Session.scalar(select(func.count()).where(SubCompany.company_id == cid))
                services.audit("sub_companies_on" if c.has_sub_companies else "sub_companies_off",
                               f"{c.name}: list of other companies switched {'on' if c.has_sub_companies else 'off (hidden from apps, ' + str(kept) + ' kept)'}")
            ok("Saved.")
            return back("admin.company_edit", cid=cid)
    users = Session.scalars(select(User).where(User.company_id == cid).order_by(User.username).limit(25)).all()
    subs = None
    if c.has_sub_companies:  # only after it was saved as ticked
        q = request.args.get("q", "").strip()
        stmt = select(SubCompany).where(SubCompany.company_id == cid).order_by(SubCompany.name_key)
        if q:
            stmt = stmt.where(SubCompany.name.contains(q, autoescape=True) | SubCompany.city.contains(q, autoescape=True)
                              | SubCompany.contact_person.contains(q, autoescape=True))
        subs = services.paginate(stmt, page())
    return _company_form(c, v, all_apps, chosen, users=users, subs=subs, q=request.args.get("q", "").strip(), qs=qs())


def abort404():
    abort(404)


# ---- companies a client deals with (never deleted: apps keep their ids) ---------------
def _other(cid, sid=None):
    """(client, row or None); 404 for unknown ids or a row of another client; refuses while the list is switched off."""
    c = Session.get(Company, cid) or abort404()
    row = None
    if sid is not None:
        row = Session.get(SubCompany, sid)
        if not row or row.company_id != cid:
            abort404()
    return c, row


def _other_form(c, row, values, errors):
    return render_template("other_form.html", c=c, row=row, f=values, errors=errors, countries=sub_companies.COUNTRIES,
                           india_states=sub_companies.INDIA_STATES, fields=sub_companies.FIELDS)


def _other_save(c, row):
    values, errors = sub_companies.validate(request.form)
    key = values["name"].lower()
    clash = select(SubCompany.id).where(SubCompany.company_id == c.id, SubCompany.name_key == key)
    if row:
        clash = clash.where(SubCompany.id != row.id)
    if "name" not in errors and Session.scalar(clash):
        errors["name"] = "This client already has a company with this name."
    if errors:
        return values, errors, None
    target = row or SubCompany(company_id=c.id)
    for k, val in values.items():
        setattr(target, k, val)
    target.name_key = key
    Session.add(target)
    try:
        Session.commit()
    except IntegrityError:  # two admins adding the same name at the same moment
        Session.rollback()
        errors["name"] = "This client already has a company with this name."
        return values, errors, None
    return values, errors, target


def _need_list(c):
    if not c.has_sub_companies:
        bad("Tick “This client also deals with other companies” and press Save first.")
        return back("admin.company_edit", cid=c.id)


@bp.route("/companies/<int:cid>/others/new", methods=["GET", "POST"])
def other_new(cid):
    c, _ = _other(cid)
    if (blocked := _need_list(c)):
        return blocked
    values, errors = {"country": "India"}, {}
    if request.method == "POST":
        values, errors, saved = _other_save(c, None)
        if saved:
            services.audit("other_company_added", f"{c.name}: {saved.name}")
            ok(f"“{saved.name}” was added.")
            return back("admin.company_edit", cid=cid)
        bad("Please check the highlighted boxes.")
    return _other_form(c, None, values, errors)


@bp.route("/companies/<int:cid>/others/<int:sid>", methods=["GET", "POST"])
def other_edit(cid, sid):
    c, row = _other(cid, sid)
    if (blocked := _need_list(c)):
        return blocked
    values, errors = {k: getattr(row, k) for k in sub_companies.KEYS}, {}
    if request.method == "POST":
        values, errors, saved = _other_save(c, row)
        if saved:
            services.audit("other_company_edited", f"{c.name}: {saved.name}")
            ok("Saved.")
            return back("admin.company_edit", cid=cid)
        bad("Please check the highlighted boxes.")
    return _other_form(c, row, values, errors)


@bp.post("/companies/<int:cid>/others/<int:sid>/<action>")
def other_active(cid, sid, action):
    c, row = _other(cid, sid)
    if action not in ("deactivate", "reactivate"):
        abort404()
    if (blocked := _need_list(c)):
        return blocked
    row.active = action == "reactivate"
    Session.commit()
    services.audit(f"other_company_{action}d", f"{c.name}: {row.name}")
    ok(f"“{row.name}” is now {'active again' if row.active else 'inactive'}.")
    return back("admin.company_edit", cid=cid)


@bp.route("/companies/<int:cid>/others/export.xlsx")
def others_export(cid):
    c, _ = _other(cid)
    if (blocked := _need_list(c)):
        return blocked
    return download("Other companies", ["S.No", "Company name", "Invoice name", "GST number", "Address line 1", "Address line 2", "City", "State", "Country",
                                                    "Contact person", "Contact phone", "Email", "Status", "Date added"],
                    select(SubCompany).where(SubCompany.company_id == cid).order_by(SubCompany.name_key),
                    lambda i, s: [i, s.name, s.invoice_name, s.gst_number, s.address_line1, s.address_line2, s.city, s.state, s.country, s.contact_person,
                                  s.contact_phone, s.email, "Active" if s.active else "Inactive", when(s.created_at)])


# ---- users -----------------------------------------------------------------
def _day(text, label, problems):
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        problems.append(f"The “{label}” date is not a valid date, so it was not used.")


def _user_list():
    """The Users list with its filters -> (select statement, filter values, problems)."""
    q = request.args
    f = {k: q.get(k, "").strip() for k in ("q", "role", "status", "from", "to")}
    f["company"], f["app"] = q.get("company", type=int), q.get("app", type=int)
    problems = []
    stmt = select(User).order_by(User.username).options(selectinload(User.apps), joinedload(User.company))
    if f["q"]:
        stmt = stmt.where(User.username.contains(f["q"], autoescape=True) | User.email.contains(f["q"], autoescape=True))
    if f["company"]:
        stmt = stmt.where(User.company_id == f["company"])
    if f["app"]:
        stmt = stmt.where(User.apps.any(App.id == f["app"]))
    if f["role"] in ("admin", "user"):
        stmt = stmt.where(User.role == f["role"])
    if f["status"] == "off":
        stmt = stmt.where(User.disabled.is_(True))
    elif f["status"] == "must_change":
        stmt = stmt.where(User.disabled.is_(False), User.must_change_password.is_(True))
    elif f["status"] == "working":
        stmt = stmt.where(User.disabled.is_(False), User.must_change_password.is_(False))
    start, end = _day(f["from"], "Added from", problems), _day(f["to"], "Added to", problems)
    if start:
        stmt = stmt.where(User.created_at >= datetime.combine(start, datetime.min.time()))
    if end:
        stmt = stmt.where(User.created_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
    return stmt, f, problems


def user_status(u):
    return "Switched off" if u.disabled else ("Must choose a password" if u.must_change_password else "Working")


@bp.route("/users")
def users():
    stmt, f, problems = _user_list()
    for p in problems:
        bad(p)
    return render_template("users.html", pg=services.paginate(stmt, page()), f=f, qs=qs(),
                           companies=Session.scalars(select(Company).order_by(Company.name)).all(),
                           all_apps=Session.scalars(select(App).order_by(App.name)).all())


@bp.route("/users/export.xlsx")
def users_export():
    stmt, f, problems = _user_list()
    if problems:  # do not hand out a file that silently ignored a filter
        for p in problems:
            bad(p)
        return redirect(url_for("admin.users", **request.args))
    return download("Users", ["S.No", "Username", "Email", "Account type", "Company", "Apps", "Status", "Last login", "Date added"], stmt,
                    lambda i, u: [i, u.username, u.email, "Administrator" if u.role == "admin" else "Client user",
                                  u.company.name if u.company else "", ", ".join(a.name for a in u.apps) if u.role == "user" else "",
                                  user_status(u), when(u.last_login_at), when(u.created_at)])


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
            Session.flush()
            u.company = Session.get(Company, cid) if cid else None
            _grant(u, _ids())
            Session.commit()
            services.audit("user_created", f"{username} ({role}); apps: {', '.join(a.slug for a in u.apps) or 'none'}")
            return slip(u, pw, "New account created")
    chosen = _ids() if request.method == "POST" else None  # None = nothing chosen yet: tick everything
    return render_template("user_form.html", companies=companies_, cid=request.form.get("company_id", type=int) or request.args.get("company", type=int),
                           app_map={c.id: [[a.id, a.name] for a in c.apps] for c in companies_}, chosen=chosen)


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
            Session.flush()
            u.company = Session.get(Company, cid)
            _grant(u, [a.id for a in u.apps])  # keeps only the apps the new company also has
            Session.commit()
            services.audit("user_moved", f"{u.username} to company {cid}")
            ok("Moved to the other company. Please check which apps this person may open.")
    elif action == "apps":
        if u.role != "user" or not u.company:
            bad("Only people who belong to a company can be given apps.")
        else:
            _grant(u, _ids())
            Session.commit()
            services.audit("user_apps_changed", f"{u.username}: {', '.join(a.slug for a in u.apps) or 'none'}")
            ok("Saved. " + (f"{u.username} can open: {', '.join(a.name for a in u.apps)}." if u.apps else f"{u.username} cannot open any app now."))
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


@bp.route("/requests/export.xlsx")
def requests_export():
    stmt = (select(PasswordRequest).where(PasswordRequest.done_at.is_(None)).order_by(PasswordRequest.id)
            .options(joinedload(PasswordRequest.user).joinedload(User.company)))
    return download("Password requests", ["S.No", "Person", "Company", "Asked (UTC)"], stmt,
                    lambda i, r: [i, r.user.username, r.user.company.name if r.user.company else "", when(r.created_at)])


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


@bp.route("/apps/export.xlsx")
def apps_export():
    return download("Apps", ["S.No", "App name", "Address", "Switched on", "Status", "From GitHub", "Branch", "Date added"],
                    select(App).order_by(App.name),
                    lambda i, a: [i, a.name, f"/{a.slug}/", a.enabled, installer.status_line(a)[0], a.repo_url, a.branch if a.repo_url else "", when(a.created_at)])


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


@bp.route("/activity/export.xlsx")
def activity_export():
    return download("Activity", ["S.No", "When (UTC)", "Who", "Action", "Details", "From"], select(AuditLog).order_by(AuditLog.id.desc()),
                    lambda i, r: [i, when(r.at), r.actor, r.action, r.detail, r.ip])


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

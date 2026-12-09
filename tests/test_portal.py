import re
import time
from datetime import timedelta
from pathlib import Path

import pyotp
import pytest
from sqlalchemy import select

from conftest import PW, login, make_company, make_user, post, token
from portal import security, services
from portal.db import Session, utcnow
from portal.models import AuditLog, PasswordRequest, User


# ---- login -----------------------------------------------------------------
def test_login_success_and_generic_errors(env):
    make_user("ann", company=make_company("A"))
    c = env.client()
    bad_user, bad_pw = login(c, "nobody", "whatever-123"), login(c, "ann", "wrong-password")
    assert bad_user.status_code == bad_pw.status_code == 401
    msg = lambda r: re.search(r'role="alert">(.*?)</div>', r.get_data(as_text=True)).group(1)
    assert msg(bad_user) == msg(bad_pw)  # no user enumeration
    r = login(c, "Ann")  # usernames are case-insensitive
    assert r.status_code == 302 and r.headers["Location"].endswith("/apps")
    assert Session.scalar(select(User).where(User.username == "ann")).last_login_at is not None


def test_lockout_after_repeated_failures(env):
    make_user("ann")
    c = env.client()
    for _ in range(5):
        assert login(c, "ann", "nope-nope-nope").status_code == 401
    assert login(c, "ann", PW).status_code == 429  # locked even with the right password
    assert login(env.client(), "ghost", "x").status_code == 401  # other names unaffected
    for _ in range(5):
        login(c, "ghost2", "x")
    assert login(c, "ghost2", "x").status_code == 429  # unknown names are limited the same way


def test_ip_rate_limit(env):
    c = env.client()
    for i in range(20):
        login(c, f"user{i}", "x")
    assert login(c, "fresh-name", "x").status_code == 429


def test_no_register_route(env):
    rules = [r.rule for r in env.app.url_map.iter_rules()]
    assert not [r for r in rules if re.search(r"regist|signup|sign-up|join", r)]
    for path in ("/register", "/signup", "/admin/register", "/accounts/new"):
        assert env.client().get(path).status_code in (302, 404)  # 302 = gateway sends strangers to /login
        assert env.client().post(path).status_code in (302, 400, 404, 405)


# ---- gateway ---------------------------------------------------------------
def test_user_cannot_open_app_without_access(env):
    allowed, other = make_company("A"), make_company("B", with_hello=False)
    make_user("ann", company=allowed)
    make_user("bob", company=other)
    anon = env.client()
    r = anon.get("/hello/")
    assert r.status_code == 302 and "/login?next=/hello/" in r.headers["Location"]
    c = env.client(); login(c, "ann")
    assert c.get("/hello/").status_code == 200
    d = env.client(); login(d, "bob")
    assert d.get("/hello/").status_code == 403
    assert d.get("/nothing/").status_code == 404


def test_apps_picker_skips_with_one_app(env):
    make_user("ann", company=make_company("A"))
    c = env.client()
    r = login(c, "ann")
    r = c.get(r.headers["Location"])
    assert r.status_code == 302 and r.headers["Location"] == "/hello/"


def test_header_spoofing_ignored(env):
    make_user("ann", company=make_company("A"))
    seen = {}

    def recorder(environ, start_response):
        seen.update(h={k: v for k, v in environ.items() if k.startswith("HTTP_X_PORTAL")}, u=environ["portal.user"],
                    sn=environ["SCRIPT_NAME"], pi=environ["PATH_INFO"], cookie=environ.get("HTTP_COOKIE", ""))
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"ok"]
    env.gw._cache["hello"] = (recorder, time.time())
    c = env.client(); login(c, "ann")
    r = c.get("/hello/x/y", headers={"X-Portal-User": "admin", "X-Portal-Company": "999", "X-Portal-Role": "admin"})
    assert r.status_code == 200
    assert seen["h"] == {} and seen["u"]["username"] == "ann" and seen["u"]["role"] == "user"
    assert (seen["sn"], seen["pi"]) == ("/hello", "/x/y")
    assert "rs_session" not in seen["cookie"]  # apps never see the session cookie
    assert "Strict-Transport-Security" in r.headers and r.headers["X-Content-Type-Options"] == "nosniff"


def test_broken_app_shows_maintenance_page_only_for_that_app(env):
    make_user("ann", company=make_company("A"))
    env.gw._cache["hello"] = (None, time.time())
    c = env.client(); login(c, "ann")
    r = c.get("/hello/")
    assert r.status_code == 503 and "maintenance" in r.get_data(as_text=True)
    assert c.get("/apps").status_code in (200, 302)  # the portal itself keeps working


def test_crashing_app_is_caught(env):
    make_user("ann", company=make_company("A"))

    def boom(environ, start_response):
        raise RuntimeError("x")
    env.gw._cache["hello"] = (boom, time.time())
    c = env.client(); login(c, "ann")
    assert c.get("/hello/").status_code == 503


# ---- passwords -------------------------------------------------------------
def create_via_admin(env, name="newbie", company=None):
    admin = make_user("boss", "admin") if not Session.scalar(select(User).where(User.username == "boss")) else None
    c = env.client()
    login(c, "boss", admin=True)
    r = post(c, "/admin/users/new", {"username": name, "email": f"{name}@example.com", "role": "user", "company_id": company.id})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    return re.search(r'id="pw">(.*?)</dd>', html).group(1), html, c


def test_temp_password_forces_change(env):
    co = make_company("A")
    pw, html, _ = create_via_admin(env, company=co)
    assert len(pw) == 14 and not set(pw) & set("Il1O0oSsZz258B") and "newbie" in html and "Copy" in html and "Print" in html
    stored = Session.scalar(select(User).where(User.username == "newbie"))
    assert pw not in stored.password_hash and stored.password_hash.startswith("$argon2id$") and stored.must_change_password
    c = env.client()
    r = login(c, "newbie", pw)
    assert r.headers["Location"].endswith("/change-password")
    assert c.get("/apps").headers["Location"].endswith("/change-password")
    assert c.get("/hello/").headers["Location"].endswith("/change-password")  # apps are blocked too
    # rules: too short / equal to username / wrong current / mismatch
    for new, cur in (("short", pw), ("newbie", pw), ("a-long-password", "wrong")):
        assert post(c, "/change-password", {"current": cur, "new": new, "again": new}).status_code == 400
    assert post(c, "/change-password", {"current": pw, "new": "brand-new-pass", "again": "different-one"}).status_code == 400
    r = post(c, "/change-password", {"current": pw, "new": "brand-new-pass", "again": "brand-new-pass"})
    assert r.status_code == 302
    assert c.get("/hello/").status_code == 200
    assert login(env.client(), "newbie", pw).status_code == 401  # temporary password is dead


def test_password_policy():
    assert security.password_problem("123456789", "x") and security.password_problem("Abcdefghij", "abcdefghij")
    assert security.password_problem("abcdefghij1", "someone") is None
    assert len({security.temp_password() for _ in range(50)}) == 50


def test_admin_give_new_password_logs_user_out(env):
    co = make_company("A")
    make_user("ann", company=co)
    make_user("boss", "admin")
    ann, adm = env.client(), env.client()
    login(ann, "ann"); login(adm, "boss", admin=True)
    uid = Session.scalar(select(User.id).where(User.username == "ann"))
    r = post(adm, f"/admin/users/{uid}/reset")
    new = re.search(r'id="pw">(.*?)</dd>', r.get_data(as_text=True)).group(1)
    assert ann.get("/hello/").status_code == 302  # old session is dead
    assert login(env.client(), "ann", PW).status_code == 401
    assert login(env.client(), "ann", new).headers["Location"].endswith("/change-password")


# ---- forgot: the administrator is told, no email ----------------------------
MSG = "If this account exists, your administrator has been told. Please also contact them directly."


def pending():
    return Session.scalars(select(PasswordRequest).where(PasswordRequest.done_at.is_(None))).all()


def test_request_created_once_and_same_message(env):
    ann = make_user("ann", company=make_company("A"))
    c = env.client()
    known = post(c, "/forgot", {"username": "ann"})
    unknown = post(c, "/forgot", {"username": "ghost"})
    assert known.status_code == unknown.status_code == 200
    strip = lambda r: re.sub(r'value="[0-9a-f]{64}"', "", r.get_data(as_text=True))
    assert MSG in strip(known) and strip(known) == strip(unknown)  # no enumeration
    assert [r.user_id for r in pending()] == [ann.id]
    post(c, "/forgot", {"username": "ANN"})
    assert len(pending()) == 1  # a second request does nothing while one is pending
    make_user("off", company=make_company("B")).disabled = True
    Session.commit()
    post(c, "/forgot", {"username": "off"})
    assert len(pending()) == 1


def test_forgot_rate_limits_and_cap(env):
    ann = make_user("ann")
    c = env.client()
    for _ in range(5):  # per username: 5 tries in 15 minutes
        post(c, "/forgot", {"username": "ann"})
    r = pending()[0]
    r.done_at, r.outcome = utcnow(), "dismissed"
    Session.commit()
    post(c, "/forgot", {"username": "ann"})
    assert pending() == []  # 6th try ignored, but the page looks the same
    # per IP: 20 tries for different names block everything from that address
    for i in range(20):
        post(c, "/forgot", {"username": f"nobody{i}"})
    make_user("bob")
    post(c, "/forgot", {"username": "bob"})
    assert pending() == []
    # global cap: 200 pending requests
    for i in range(200):
        u = User(username=f"bulk{i}", password_hash="x", email="")
        Session.add(u); Session.flush()
        Session.add(PasswordRequest(user_id=u.id))
    Session.commit()
    post(env.client(), "/forgot", {"username": "bob"})
    assert len(pending()) == 200 and not Session.scalar(select(PasswordRequest).where(PasswordRequest.user_id == Session.scalar(select(User.id).where(User.username == "bob"))))
    assert ann.id


def test_admin_reset_marks_request_done_and_forces_change(env):
    co = make_company("Acme")
    ann = make_user("ann", company=co)
    make_user("boss", "admin")
    post(env.client(), "/forgot", {"username": "ann"})
    c = env.client(); login(c, "boss", admin=True)
    assert "1 password request" in c.get("/admin/").get_data(as_text=True)
    page = c.get("/admin/requests").get_data(as_text=True)
    assert "ann" in page and "Acme" in page and "Reset password" in page and "Dismiss" in page
    rid = pending()[0].id
    r = post(c, f"/admin/requests/{rid}/reset")
    html = r.get_data(as_text=True)
    pw = re.search(r'id="pw">(.*?)</dd>', html).group(1)
    assert "Copy" in html and "Print" in html and "ann" in html and len(pw) == 14
    assert pending() == [] and Session.get(PasswordRequest, rid).outcome == "reset"
    assert "No requests waiting" in c.get("/admin/requests").get_data(as_text=True)
    assert post(c, f"/admin/requests/{rid}/reset", follow_redirects=True).status_code == 200  # already handled: no second password
    u = env.client()
    assert login(u, "ann", pw).headers["Location"].endswith("/change-password")  # forced change
    assert login(env.client(), "ann", PW).status_code == 401


def test_dismiss_and_reset_from_user_page_close_requests(env):
    make_user("ann"); make_user("bob")
    make_user("boss", "admin")
    for n in ("ann", "bob"):
        post(env.client(), "/forgot", {"username": n})
    c = env.client(); login(c, "boss", admin=True)
    ann_req = [r for r in pending() if r.user.username == "ann"][0]
    post(c, f"/admin/requests/{ann_req.id}/dismiss")
    assert Session.get(PasswordRequest, ann_req.id).outcome == "dismissed" and len(pending()) == 1
    bob = Session.scalar(select(User).where(User.username == "bob"))
    post(c, f"/admin/users/{bob.id}/reset")  # the normal "Give a new password" button also answers it
    assert pending() == []


def test_email_reset_is_gone(env):
    make_user("boss", "admin")
    assert not [r.rule for r in env.app.url_map.iter_rules() if "reset/" in r.rule or "test-email" in r.rule]
    assert env.client().get("/reset/abc").status_code != 200
    make_user("ann", company=make_company("A"))
    u = env.client(); login(u, "ann")
    assert u.get("/reset/abc").status_code == 404  # no such page
    c = env.client(); login(c, "boss", admin=True)
    for path in ("/admin/settings", "/admin/diagnostics"):
        assert not re.search(r"smtp|mail server|test email", c.get(path).get_data(as_text=True), re.I)
    assert "Email server" not in post(c, "/admin/diagnostics").get_data(as_text=True)
    assert not hasattr(services, "send_mail") and not hasattr(security, "token_hash")


def test_recovery_script(env, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("rap", Path(__file__).resolve().parent.parent / "scripts" / "reset_admin_password.py")
    rap = importlib.util.module_from_spec(spec); spec.loader.exec_module(rap)
    monkeypatch.setattr("portal.load_env", lambda *a: None)
    a = make_user("boss", "admin")
    a.totp_secret, a.totp_confirmed, a.disabled = security.encrypt("ABCDEFGHIJKLMNOP"), True, True
    Session.commit()
    services.set_setting("admin_2fa", "1")
    assert rap.reset("nobody") is None
    pw = rap.reset("Boss", disable_two_step=True)
    u = Session.get(User, a.id)
    Session.refresh(u)
    assert security.check_password(u.password_hash, pw) and u.must_change_password and not u.disabled
    assert u.totp_secret is None and not u.totp_confirmed
    assert Session.scalar(select(AuditLog).where(AuditLog.action == "recovery_script"))
    services.set_setting("admin_2fa", "0")
    r = login(env.client(), "boss", pw, admin=True)
    assert r.headers["Location"].endswith("/admin/change-password")  # forced change


# ---- admin -----------------------------------------------------------------
def test_admin_pages_reject_normal_users(env):
    make_user("ann", company=make_company("A"))
    c = env.client(); login(c, "ann")
    for path in ("/admin/", "/admin/users", "/admin/companies", "/admin/settings", "/admin/diagnostics", "/admin/activity", "/admin/apps"):
        r = c.get(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/admin/login"), path
    assert post(c, "/admin/users/1/reset").status_code == 302
    assert login(c, "ann", admin=True).status_code == 401  # a client cannot use the admin door
    make_user("boss", "admin")
    assert login(env.client(), "boss").status_code == 401  # and admins use the admin door


def test_admin_screens_work(env):
    co = make_company("A")
    make_user("ann", company=co)
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    for path in ("/admin/", "/admin/companies", "/admin/companies/new", f"/admin/companies/{co.id}", "/admin/users", "/admin/users/new",
                 "/admin/apps", "/admin/activity", "/admin/settings", "/admin/diagnostics"):
        assert c.get(path).status_code == 200, path
    html = c.get("/admin/users").get_data(as_text=True)
    assert "Last login" in html
    r = post(c, "/admin/companies/new", {"name": "Zed Ltd", "apps": [str(co.apps[0].id)]}, follow_redirects=True)
    assert "was added" in r.get_data(as_text=True)
    r = post(c, "/admin/diagnostics")
    assert r.status_code == 200 and "Python version" in r.get_data(as_text=True)
    assert Session.scalar(select(AuditLog).where(AuditLog.action == "company_created"))


def test_admin_user_actions(env):
    co, co2 = make_company("A"), make_company("B")
    ann = make_user("ann", company=co)
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    a = env.client(); login(a, "ann")
    post(c, f"/admin/users/{ann.id}/toggle")
    assert a.get("/hello/").status_code == 302 and login(env.client(), "ann").status_code == 401  # disabled
    post(c, f"/admin/users/{ann.id}/toggle")
    assert login(env.client(), "ann").status_code == 302
    post(c, f"/admin/users/{ann.id}/move", {"company_id": co2.id})
    assert Session.get(User, ann.id).company_id == co2.id
    v = Session.get(User, ann.id).session_version
    post(c, f"/admin/users/{ann.id}/logout-everywhere")
    assert Session.get(User, ann.id).session_version == v + 1


def test_last_admin_cannot_be_deleted(env):
    a = make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    r = post(c, f"/admin/users/{a.id}/delete", follow_redirects=True)
    assert "last administrator" in r.get_data(as_text=True)
    assert Session.get(User, a.id) is not None
    b = make_user("second", "admin")
    post(c, f"/admin/users/{b.id}/delete")  # allowed: another admin remains
    assert Session.get(User, b.id) is None
    r = post(c, f"/admin/users/{a.id}/delete", follow_redirects=True)
    assert Session.get(User, a.id) is not None
    post(c, f"/admin/users/{a.id}/toggle")  # cannot switch off the last one either
    assert not Session.get(User, a.id).disabled


# ---- tenant scoping in the sample app ----------------------------------------
def test_hello_tenant_scoping(env):
    ca, cb = make_company("A"), make_company("B")
    make_user("ann", company=ca); make_user("bob", company=cb)
    a, b = env.client(), env.client()
    login(a, "ann"); login(b, "bob")
    post(a, "/hello/add", {"text": "secret of A <b>"})
    post(b, "/hello/add", {"text": "note of B"})
    ha, hb = a.get("/hello/").get_data(as_text=True), b.get("/hello/").get_data(as_text=True)
    assert "secret of A &lt;b&gt;" in ha and "note of B" not in ha
    assert "note of B" in hb and "secret of A" not in hb
    post(b, "/hello/add", {"text": "x", "company_id": str(ca.id)})  # a forged company_id is ignored
    assert "x</li>" not in a.get("/hello/").get_data(as_text=True)


# ---- sessions, csrf, 2-step, setup, housekeeping -----------------------------
def test_idle_and_absolute_timeouts(env, monkeypatch):
    make_company("A"); make_user("ann", company=make_company("Z")); make_user("boss", "admin")
    u, a = env.client(), env.client()
    login(u, "ann"); login(a, "boss", admin=True)
    real = security.utcnow
    monkeypatch.setattr(security, "utcnow", lambda: real() + timedelta(minutes=20))
    assert u.get("/change-password").status_code == 200  # 30 minute limit for clients
    assert a.get("/admin/").status_code == 302  # 15 minute limit for admins
    monkeypatch.setattr(security, "utcnow", lambda: real() + timedelta(minutes=55))
    assert u.get("/change-password").status_code == 302  # idle: the 20-minute visit above refreshed it, but 30 more passed
    monkeypatch.setattr(security, "utcnow", real)
    c = env.client(); login(c, "ann")
    for _ in range(16):  # stay active, keep refreshing the idle clock
        monkeypatch.setattr(security, "utcnow", lambda n=_: real() + timedelta(minutes=29 * (n + 1)))
        c.get("/change-password")
    monkeypatch.setattr(security, "utcnow", lambda: real() + timedelta(hours=8, minutes=1))
    assert c.get("/change-password").status_code == 302  # 8 hours total, however active


def test_csrf_required(env):
    make_user("ann")
    c = env.client(); c.get("/login")
    assert c.post("/login", data={"username": "ann", "password": PW}).status_code == 400
    assert c.post("/login", data={"username": "ann", "password": PW, "csrf_token": "0" * 64}).status_code == 400


def test_cookie_flags(env):
    make_user("ann")
    env.app.config["COOKIE_SECURE"] = True
    security.init("k" * 32, env.app.config["FERNET_KEY"], True)
    r = env.client().get("/login")
    for h in r.headers.getlist("Set-Cookie"):
        assert "HttpOnly" in h and "Secure" in h and "SameSite" in h
    c = env.client(); c.get("/login")
    cookie = [h for h in login(c, "ann").headers.getlist("Set-Cookie") if h.startswith("rs_session")][0]
    assert "Path=/;" in cookie + ";" and "SameSite=Lax" in cookie and "Secure" in cookie
    make_user("boss", "admin")
    cookie = [h for h in login(env.client(), "boss", admin=True).headers.getlist("Set-Cookie") if h.startswith("rs_admin")][0]
    assert "Path=/admin" in cookie and "SameSite=Strict" in cookie


def test_admin_two_step_login(env):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    services.set_setting("admin_2fa", "1")
    c = env.client()
    r = login(c, "boss", admin=True)
    assert r.headers["Location"].endswith("/admin/2fa") and c.get("/admin/").status_code == 302
    html = c.get("/admin/2fa").get_data(as_text=True)
    secret = re.search(r'class="secret">(\w+)<', html).group(1)
    assert post(c, "/admin/2fa", {"code": "000000"}).status_code == 401
    r = post(c, "/admin/2fa", {"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 302 and c.get("/admin/").status_code == 200
    assert "class=\"secret\"" not in env.client().get("/admin/2fa").get_data(as_text=True)


def test_setup_runs_once(env):
    c = env.client()
    assert c.get("/setup").status_code == 200
    data = {"username": "boss", "email": "b@example.com", "password": "long-enough-pass", "again": "long-enough-pass"}
    assert post(c, "/setup", {**data, "setup_token": "wrong"}).status_code == 400
    assert post(c, "/setup", {**data, "setup_token": "setup-secret"}).status_code == 302
    assert c.get("/setup").status_code == 404 and post(c, "/setup", {**data, "setup_token": "setup-secret"}).status_code == 404
    assert login(c, "boss", "long-enough-pass", admin=True).headers["Location"].endswith("/admin/")


def test_audit_and_housekeeping(env):
    make_user("ann")
    Session.add(AuditLog(action="old", at=utcnow() - timedelta(days=181)))
    Session.add(AuditLog(action="recent", at=utcnow() - timedelta(days=179)))
    Session.add(PasswordRequest(user_id=1, created_at=utcnow() - timedelta(days=181), done_at=utcnow(), outcome="reset"))
    Session.add(PasswordRequest(user_id=1, created_at=utcnow() - timedelta(days=179)))
    Session.commit()
    c = env.client()
    login(c, "ann", "wrong-wrong-wrong"); login(c, "ann")
    assert [(r.done_at is None) for r in Session.scalars(select(PasswordRequest))] == [True]  # only the old one is pruned
    actions = set(Session.scalars(select(AuditLog.action)))
    assert "old" not in actions and "recent" in actions  # pruned at 180 days
    assert {"login_failed", "login_ok"} <= actions


def test_unconfigured_portal_shows_plain_page(monkeypatch):
    from portal import create_gateway
    for k in ("SECRET_KEY", "FERNET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("portal.load_env", lambda *a: None)
    seen = []
    body = create_gateway()({"PATH_INFO": "/"}, lambda s, h: seen.append(s))
    assert seen == ["503 Service Unavailable"] and b"SECRET_KEY" in body[0]


def test_alembic_migration_builds_the_schema(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect
    url = f"sqlite:///{tmp_path / 'm.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    names = set(inspect(create_engine(url)).get_table_names())
    assert {"companies", "users", "apps", "company_apps", "audit_log", "password_requests", "settings", "login_attempts"} <= names
    assert "password_resets" not in names  # the old token table was empty, so it is dropped


def test_templates_have_no_inline_styles():
    # the Content-Security-Policy (style-src 'self') silently drops them, so layout would break
    for f in Path(__file__).resolve().parent.parent.glob("portal/templates/*.html"):
        assert " style=" not in f.read_text(encoding="utf-8"), f.name


def test_settings_page_shows_both_cards(env):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    html = c.get("/admin/settings").get_data(as_text=True)
    assert "Administrator sign-in" in html and "Make a new webhook secret" in html
    assert "<title>Settings · R&amp;S Info Tech</title>" in html  # the title block holds only the title

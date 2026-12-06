import re
import time
from datetime import timedelta

import pyotp
import pytest
from sqlalchemy import select

from conftest import PW, login, make_company, make_user, post, token
from portal import security, services
from portal.db import Session, utcnow
from portal.models import AuditLog, PasswordReset, User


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


# ---- forgot / reset ---------------------------------------------------------
@pytest.fixture
def mails(monkeypatch):
    box = []
    monkeypatch.setattr(services, "send_mail", lambda to, subject, body: box.append((to, body)))
    return box


def link_from(mails):
    return re.search(r"https?://[^/]+(/reset/\S+)", mails[-1][1]).group(1)


def test_reset_flow_single_use_and_hashed(env, mails):
    make_user("ann", email="ann@example.com")
    c = env.client()
    same = post(c, "/forgot", {"username": "ghost"}).get_data(as_text=True)
    real = post(c, "/forgot", {"username": "ann"}).get_data(as_text=True)
    assert [m[0] for m in mails] == ["ann@example.com"]  # nothing sent for the unknown name
    strip = lambda h: re.sub(r'value="[0-9a-f]{64}"', "", h)
    assert strip(same) == strip(real)  # identical page: no enumeration
    url = link_from(mails)
    raw = url.rsplit("/", 1)[1]
    row = Session.scalar(select(PasswordReset))
    assert row.token_hash == security.token_hash(raw) and raw not in row.token_hash  # only a hash is stored
    assert env.client().get(url).status_code == 200
    r = post(c, url, {"new": "fresh-password-9", "again": "fresh-password-9"})
    assert r.status_code == 302
    assert login(env.client(), "ann", "fresh-password-9").status_code == 302
    assert env.client().get(url).status_code == 410  # reused
    assert post(c, url, {"new": "another-pass-77", "again": "another-pass-77"}).status_code == 410


def test_reset_token_expires_after_30_minutes(env, mails):
    make_user("ann")
    post(env.client(), "/forgot", {"username": "ann"})
    row = Session.scalar(select(PasswordReset))
    assert timedelta(minutes=29) < row.expires_at - row.created_at <= timedelta(minutes=30, seconds=5)
    row.expires_at = utcnow() - timedelta(seconds=1)
    Session.commit()
    assert env.client().get(link_from(mails)).status_code == 410


def test_reset_policy_and_unlock(env, mails):
    make_user("ann")
    c = env.client()
    for _ in range(5):
        login(c, "ann", "nope-nope-nope")
    post(c, "/forgot", {"username": "ann"})
    url = link_from(mails)
    assert post(c, url, {"new": "ann", "again": "ann"}).status_code == 400
    post(c, url, {"new": "fresh-password-9", "again": "fresh-password-9"})
    assert login(c, "ann", "fresh-password-9").status_code == 302  # lockout cleared by the reset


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
    Session.commit()
    c = env.client()
    login(c, "ann", "wrong-wrong-wrong"); login(c, "ann")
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
    assert {"companies", "users", "apps", "company_apps", "audit_log", "password_resets", "settings", "login_attempts"} <= names

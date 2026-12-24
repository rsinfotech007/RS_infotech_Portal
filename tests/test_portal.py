import io
import re
import time
from datetime import timedelta
from pathlib import Path

import pyotp
import pytest
from sqlalchemy import select, text

from conftest import PW, login, make_company, make_user, post, token
from portal import security, services
from portal.db import Session, utcnow
from portal.models import AuditLog, Company, PasswordRequest, User


# ---- login -----------------------------------------------------------------
def test_login_success_and_generic_errors(env):
    make_user("ann", company=make_company("A"))
    c = env.client()
    bad_user, bad_pw = login(c, "nobody", "whatever-123"), login(c, "ann", "wrong-password")
    assert bad_user.status_code == bad_pw.status_code == 401
    msg = lambda r: re.search(r'role="alert">(.*?)</div>', r.get_data(as_text=True)).group(1)
    assert msg(bad_user) == msg(bad_pw)  # no user enumeration
    r = login(c, "Ann")  # usernames are case-insensitive
    assert r.status_code == 302 and r.headers["Location"] == "/hello/"  # one app: straight in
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


def test_one_app_person_goes_straight_in_and_back_to_apps_offers_only_log_out(env):
    make_user("ann", company=make_company("A"))
    c = env.client()
    assert login(c, "ann").headers["Location"] == "/hello/"
    page = c.get("/apps").get_data(as_text=True)  # "Back to my apps" from inside the app
    assert page.count('class="tile"') == 1 and "Your application</h1>" in page and "Log out" in page
    assert "Change password</a>" not in page and "My apps</a>" not in page


def test_log_out_ends_the_session_for_good(env):
    make_user("ann", company=make_company("A"))
    c = env.client(); login(c, "ann")
    stolen = c.get_cookie("rs_session").value
    post(c, "/logout")
    assert c.get_cookie("rs_session") is None and c.get("/hello/").status_code == 302
    again = env.client(); again.set_cookie("rs_session", stolen)
    assert again.get("/hello/").status_code == 302  # even a copy of the old cookie no longer works


TYPED = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"}  # address bar, bookmark, reopened browser
CLICKED = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin"}


@pytest.mark.parametrize("path", ["/hello/", "/apps", "/login"])
@pytest.mark.parametrize("site", ["none", "cross-site", "same-site"])
def test_coming_back_from_outside_asks_for_the_password_again(env, path, site):
    make_user("ann", company=make_company("A"))
    c = env.client(); login(c, "ann")
    assert c.get("/hello/", headers=CLICKED).status_code == 200
    r = c.get(path, headers={**TYPED, "Sec-Fetch-Site": site})
    assert r.status_code == (200 if path == "/login" else 302)
    assert c.get_cookie("rs_session") is None  # the old session is deleted, not just ignored
    assert c.get("/hello/", headers=CLICKED).status_code == 302


def test_admin_typing_the_address_must_log_in_again(env):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    assert c.get("/admin/", headers=CLICKED).status_code == 200
    assert c.get("/admin/", headers=TYPED).headers["Location"].endswith("/admin/login")
    assert c.get("/admin/", headers=CLICKED).status_code == 302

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
    r = post(c, "/admin/users/new", {"username": name, "email": f"{name}@example.com", "role": "user", "company_id": company.id,
                         "apps": [str(a.id) for a in company.apps]})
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


# ---- company details and client list --------------------------------------------
FULL = {"name": "Zed Traders", "gst_number": "27abcde1234f1z5", "address1": "12 Market Road", "address2": "Near Station",
        "country": "India", "state": "Maharashtra", "city": "Pune"}


def test_company_details_are_saved_and_listed(env):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    hello = make_company("Other").apps[0]
    form = c.get("/admin/companies/new").get_data(as_text=True)
    assert re.search(r'<select id="country"', form) and re.search(r'<select id="state"', form)  # dropdowns, not text boxes
    assert not re.search(r'<input[^>]*name="(country|state)"', form)
    assert "<option selected>India</option>" in form and re.search(r"<option\s*>Maharashtra</option>", form)  # India is the default
    r = post(c, "/admin/companies/new", {**FULL, "apps": [str(hello.id)]}, follow_redirects=True)
    assert "was added" in r.get_data(as_text=True)
    co = Session.scalar(select(Company).where(Company.name == "Zed Traders"))
    assert co.gst_number == "27ABCDE1234F1Z5" and co.state == "Maharashtra" and co.apps[0].id == hello.id
    page = c.get("/admin/companies").get_data(as_text=True)
    assert "S.No" in page and "Client list" in page
    assert "12 Market Road, Near Station, Pune, Maharashtra, India" in page  # whole address in one column
    assert "27ABCDE1234F1Z5" in page
    # edit keeps working and shows the saved values
    edit = c.get(f"/admin/companies/{co.id}").get_data(as_text=True)
    assert 'value="12 Market Road"' in edit and "<option selected>Maharashtra</option>" in edit
    post(c, f"/admin/companies/{co.id}", {**FULL, "city": "Mumbai", "state": "Gujarat"})
    assert Session.scalar(select(Company.city).where(Company.id == co.id)) == "Mumbai"


@pytest.mark.parametrize("patch,msg", [
    ({"gst_number": "123"}, "GST number must have 15"),
    ({"country": "Atlantis"}, "choose the country"),
    ({"state": "Texas"}, "choose the state"),            # a US state with country India
    ({"country": "France", "state": "Paris"}, "choose the state"),  # no state list for France
])
def test_company_details_validation(env, patch, msg):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    r = post(c, "/admin/companies/new", {**FULL, **patch})
    html = r.get_data(as_text=True)
    assert msg in html and 'value="Zed Traders"' in html  # message shown and what was typed is kept
    assert Session.scalar(select(Company).where(Company.name == "Zed Traders")) is None


def test_company_details_are_optional_and_list_is_numbered_across_pages(env):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    post(c, "/admin/companies/new", {"name": "Only Name"})  # only the name is required
    assert Session.scalar(select(Company).where(Company.name == "Only Name")).full_address == ""
    for i in range(26):
        Session.add(Company(name=f"Co {i:02d}"))
    Session.commit()
    p2 = c.get("/admin/companies?page=2").get_data(as_text=True)
    assert '<td class="num" data-l="S.No">26</td>' in p2 and '<td class="num" data-l="S.No">27</td>' in p2  # numbering continues


def test_migration_0004_adds_company_columns(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect
    url = f"sqlite:///{tmp_path / 'c.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    cols = {c["name"] for c in inspect(create_engine(url)).get_columns("companies")}
    assert {"gst_number", "address1", "address2", "city", "state", "country"} <= cols
    command.upgrade(Config("alembic.ini"), "head")  # re-run is harmless


# ---- per-user app access -----------------------------------------------------------
def two_app_company(name="Duo"):
    from portal.models import App
    notes = App(slug="notes", name="Notes"); Session.add(notes); Session.commit()
    co = make_company(name)
    co.apps = co.apps + [notes]
    Session.commit()
    return co, co.apps[0], notes  # company, hello, notes


def app_ids(username):
    return {a.slug for a in Session.scalar(select(User).where(User.username == username)).apps}


def test_user_only_opens_the_apps_they_were_given(env):
    co, hello, notes = two_app_company()
    u = make_user("ann", company=co, apps="none")
    u.apps = [hello]; Session.commit()
    make_user("bob", company=co)  # starts with both
    make_user("cy", company=co, apps="none")
    a, b, cy = env.client(), env.client(), env.client()
    for cl, n in ((a, "ann"), (b, "bob"), (cy, "cy")):
        login(cl, n)
    assert a.get("/hello/").status_code == 200 and a.get("/notes/").status_code == 403  # company has it, ann does not
    assert b.get("/hello/").status_code == 200 and b.get("/notes/").status_code != 403  # bob has both (notes has no code here: 503)
    assert "No applications have been given to you" in cy.get("/apps").get_data(as_text=True)  # none: empty list
    assert cy.get("/hello/").status_code == 403
    picker = b.get("/apps")
    assert picker.status_code == 200 and "Hello" in picker.get_data(as_text=True) and "Notes" in picker.get_data(as_text=True)
    assert a.get("/apps").get_data(as_text=True).count('class="tile"') == 1  # one app: one tile


def test_company_must_also_have_the_app(env):
    co, hello, notes = two_app_company()
    u = make_user("ann", company=co)
    co.apps = [hello]; Session.commit()  # the company loses "notes" but ann's row is still there
    c = env.client(); login(c, "ann")
    assert c.get("/notes/").status_code == 403 and c.get("/hello/").status_code == 200


def test_admin_chooses_apps_when_creating_and_later(env):
    co, hello, notes = two_app_company()
    other = make_company("Other", with_hello=False)
    from portal.models import App
    foreign = App(slug="foreign", name="Foreign"); Session.add(foreign); Session.commit()
    other.apps = [foreign]; Session.commit()
    make_user("boss", "admin")
    adm = env.client(); login(adm, "boss", admin=True)
    form = adm.get("/admin/users/new").get_data(as_text=True)
    assert 'id="app-boxes"' in form and f'"{co.id}"' in form and "Notes" in form  # the page knows each company's apps
    # only hello ticked; a forged id of an app the company does not have is ignored
    post(adm, "/admin/users/new", {"username": "newbie", "role": "user", "company_id": co.id, "apps": [str(hello.id), str(foreign.id)]})
    assert app_ids("newbie") == {"hello"}
    uid = Session.scalar(select(User.id).where(User.username == "newbie"))
    page = adm.get(f"/admin/users/{uid}").get_data(as_text=True)
    assert "Which apps can newbie open?" in page and re.search(rf'value="{hello.id}" checked', page) and not re.search(rf'value="{notes.id}" checked', page)
    r = post(adm, f"/admin/users/{uid}/apps", {"apps": [str(notes.id)]}, follow_redirects=True)
    assert "can open: Notes" in r.get_data(as_text=True) and app_ids("newbie") == {"notes"}
    r = post(adm, f"/admin/users/{uid}/apps", {}, follow_redirects=True)
    assert app_ids("newbie") == set() and "cannot open any app" in r.get_data(as_text=True)
    assert Session.scalar(select(AuditLog).where(AuditLog.action == "user_apps_changed"))
    assert "<th>Apps</th>" in adm.get("/admin/users").get_data(as_text=True)


def test_taking_an_app_from_the_company_or_moving_trims_access(env):
    co, hello, notes = two_app_company()
    solo = make_company("Solo", with_hello=False)
    solo.apps = [notes]; Session.commit()
    ann = make_user("ann", company=co)
    make_user("boss", "admin")
    adm = env.client(); login(adm, "boss", admin=True)
    post(adm, f"/admin/companies/{co.id}", {"name": "Duo", "apps": [str(hello.id)]})  # notes removed from the company
    assert app_ids("ann") == {"hello"}
    post(adm, f"/admin/companies/{co.id}", {"name": "Duo", "apps": [str(hello.id), str(notes.id)]})  # added back: ann does NOT get it again
    assert app_ids("ann") == {"hello"}
    r = post(adm, f"/admin/users/{ann.id}/move", {"company_id": solo.id}, follow_redirects=True)  # Solo has only notes
    assert app_ids("ann") == set() and "check which apps" in r.get_data(as_text=True)


def test_deleting_a_person_or_app_cleans_access_rows(env):
    co, hello, notes = two_app_company()
    ann = make_user("ann", company=co)
    make_user("boss", "admin")
    adm = env.client(); login(adm, "boss", admin=True)
    post(adm, f"/admin/users/{ann.id}/delete")
    assert Session.execute(text("select count(*) from user_apps")).scalar() == 0


def test_migration_0005_gives_existing_users_what_they_had(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    url = f"sqlite:///{tmp_path / 'u.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "0004")
    e = create_engine(url)
    with e.begin() as c:
        c.execute(text("insert into apps (id,slug,name,repo_url,branch,enabled,created_at,current_release,status,status_detail) values (1,'a','A','','main',1,'2026-01-01','','idle',''),(2,'b','B','','main',1,'2026-01-01','','idle','')"))
        c.execute(text("insert into companies (id,name,created_at,gst_number,address1,address2,city,state,country) values (1,'C','2026-01-01','','','','','','')"))
        c.execute(text("insert into company_apps values (1,1),(1,2)"))
        for i, role, co in ((1, "user", 1), (2, "admin", None)):
            c.execute(text("insert into users (id,username,email,password_hash,role,company_id,disabled,must_change_password,failed_count,totp_confirmed,session_version,created_at) "
                           f"values ({i},'u{i}','','x','{role}',{'null' if co is None else co},0,0,0,0,1,'2026-01-01')"))
    command.upgrade(Config("alembic.ini"), "head")
    with e.connect() as c:
        rows = sorted(c.execute(text("select user_id, app_id from user_apps")).all())
    assert rows == [(1, 1), (1, 2)]  # the client user keeps both apps; the admin gets none
    command.upgrade(Config("alembic.ini"), "head")  # re-run adds nothing


def test_migration_0005_sql_for_mariadb(monkeypatch):
    from alembic import command
    from alembic.config import Config
    monkeypatch.setenv("DATABASE_URL", "mysql+pymysql://u:p@localhost/db?charset=utf8mb4")
    cfg = Config("alembic.ini"); cfg.output_buffer = io.StringIO()
    command.upgrade(cfg, "0004:0005", sql=True)
    sql = cfg.output_buffer.getvalue()
    assert "CREATE TABLE user_apps" in sql and "pk_user_apps" in sql and "INSERT INTO user_apps" in sql and "AUTOINCREMENT" not in sql


# ---- users list filters and Excel downloads --------------------------------------------
def sheet(resp):
    """Rows of the first sheet of an .xlsx response, read with the standard library only."""
    import xml.etree.ElementTree as ET
    import zipfile
    assert resp.status_code == 200, resp.status_code
    z = zipfile.ZipFile(io.BytesIO(resp.get_data()))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    out = []
    for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(ns + "row"):
        cells = []
        for c in row:
            t = c.find(f"{ns}is/{ns}t")
            cells.append(t.text or "" if t is not None else c.find(ns + "v").text)
        out.append(cells)
    return out


def users_fixture(env):
    from datetime import datetime
    co, hello, notes = two_app_company("Duo")
    solo = make_company("Solo", with_hello=False)
    solo.apps = [notes]; Session.commit()
    ann = make_user("ann", company=co, email="ann@duo.example")                    # both apps
    bob = make_user("bob", company=solo)                                             # notes only
    cy = make_user("cy", company=co, apps="none")                                    # no apps
    boss = make_user("boss", "admin")
    ann.created_at, bob.created_at, cy.created_at = datetime(2026, 1, 10, 9), datetime(2026, 3, 5, 9), datetime(2026, 3, 20, 9)
    boss.created_at = datetime(2026, 6, 1, 9)
    bob.disabled = True
    cy.must_change_password = True
    Session.commit()
    adm = env.client(); login(adm, "boss", admin=True)
    return adm, co, solo, hello, notes


def names(html):
    return sorted(set(re.findall(r'<td class="num" data-l="S.No">\d+</td><td data-l="Username"><b>(\w+)</b>', html)))


def test_users_filters(env):
    adm, co, solo, hello, notes = users_fixture(env)
    get = lambda q: names(adm.get("/admin/users?" + q).get_data(as_text=True))
    assert get("") == ["ann", "bob", "boss", "cy"]
    assert get(f"company={co.id}") == ["ann", "cy"]
    assert get(f"app={notes.id}") == ["ann", "bob"] and get(f"app={hello.id}") == ["ann"]
    assert get("role=admin") == ["boss"] and get("role=user") == ["ann", "bob", "cy"]
    assert get("status=off") == ["bob"] and get("status=must_change") == ["cy"] and get("status=working") == ["ann", "boss"]
    assert get("from=2026-03-01") == ["bob", "boss", "cy"] and get("to=2026-03-05") == ["ann", "bob"]  # 'to' includes the whole day
    assert get("from=2026-03-01&to=2026-03-10") == ["bob"]
    assert get("q=ann@duo") == ["ann"] and get("q=%25") == []  # a literal % matches nothing: it is not a wildcard
    assert get(f"company={co.id}&app={notes.id}&status=working") == ["ann"]  # filters combine


def test_users_filter_errors_are_shown_and_pager_keeps_filters(env):
    adm, co, solo, hello, notes = users_fixture(env)
    html = adm.get("/admin/users?from=31-12-2026").get_data(as_text=True)
    assert "not a valid date" in html
    for i in range(30):
        Session.add(User(username=f"bulk{i:02d}", password_hash="x", email="", role="user", company_id=solo.id))
    Session.commit()
    html = adm.get(f"/admin/users?company={solo.id}").get_data(as_text=True)
    assert f"company={solo.id}&amp;page=2" in html and "Page 1 of 2" in html and '<td class="num" data-l="S.No">1</td>' in html
    assert f"/admin/users/export.xlsx?company={solo.id}" in html  # the Excel button carries the filters
    p2 = adm.get(f"/admin/users?company={solo.id}&page=2").get_data(as_text=True)
    assert '<td class="num" data-l="S.No">26</td>' in p2
    assert " onclick=" not in html and " style=" not in html  # the CSP would block both


def test_users_excel_matches_the_filters(env):
    adm, co, solo, hello, notes = users_fixture(env)
    r = adm.get(f"/admin/users/export.xlsx?company={co.id}")
    assert r.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert re.fullmatch(r'attachment; filename="users-\d{4}-\d\d-\d\d\.xlsx"', r.headers["Content-Disposition"])
    rows = sheet(r)
    assert rows[0] == ["S.No", "Username", "Email", "Account type", "Company", "Apps", "Status", "Last login", "Date added"]
    assert [x[1] for x in rows[1:]] == ["ann", "cy"] and rows[1][0] == "1" and rows[2][0] == "2"
    assert rows[1][2:] == ["ann@duo.example", "Client user", "Duo", "Hello (sample), Notes", "Working", "", "2026-01-10 09:00"]
    assert rows[2][5] == "" and rows[2][6] == "Must choose a password"
    everyone = sheet(adm.get("/admin/users/export.xlsx"))
    assert len(everyone) == 5 and [x[3] for x in everyone[1:] if x[1] == "boss"] == ["Administrator"]
    assert Session.scalar(select(AuditLog).where(AuditLog.action == "export_downloaded", AuditLog.detail == "Users: 2 rows"))
    bad = adm.get("/admin/users/export.xlsx?to=nonsense")  # no file that silently ignored a filter
    assert bad.status_code == 302 and "/admin/users" in bad.headers["Location"]


def test_every_list_can_be_downloaded(env):
    adm, co, solo, hello, notes = users_fixture(env)
    co = Session.get(Company, co.id)  # fresh: the login request above closed the session
    co.gst_number, co.address1, co.city, co.state, co.country = "27ABCDE1234F1Z5", "1 Main Rd", "Pune", "Maharashtra", "India"
    Session.add(PasswordRequest(user_id=Session.scalar(select(User.id).where(User.username == "ann"))))
    Session.commit()
    comp = sheet(adm.get("/admin/companies/export.xlsx"))
    assert comp[0][:4] == ["S.No", "Company name", "GST number", "Address"] and comp[0][-1] == "Date added"
    duo = [r for r in comp if r[1] == "Duo"][0]
    assert duo[2:7] == ["27ABCDE1234F1Z5", "1 Main Rd, Pune, Maharashtra, India", "Pune", "Maharashtra", "India"] and duo[7] == "Hello (sample), Notes" and duo[8] == "2"
    apps = sheet(adm.get("/admin/apps/export.xlsx"))
    assert apps[0][:3] == ["S.No", "App name", "Address"] and any(r[2] == "/hello/" and r[3] == "Yes" for r in apps[1:])
    act = sheet(adm.get("/admin/activity/export.xlsx"))
    assert act[0] == ["S.No", "When (UTC)", "Who", "Action", "Details", "From"] and len(act) > 1
    req = sheet(adm.get("/admin/requests/export.xlsx"))
    assert req[0] == ["S.No", "Person", "Company", "Asked (UTC)"] and req[1][1:3] == ["ann", "Duo"]
    for name in ("Companies", "Apps", "Activity", "Password requests"):
        assert Session.scalar(select(AuditLog).where(AuditLog.action == "export_downloaded", AuditLog.detail.like(f"{name}:%")))
    for path in ("companies", "users", "apps", "activity", "requests"):  # buttons are on the pages
        assert f"/admin/{path}/export.xlsx" in adm.get(f"/admin/{path}").get_data(as_text=True), path


def test_downloads_are_for_admins_only(env):
    co, hello, notes = two_app_company()
    make_user("ann", company=co)
    c = env.client(); login(c, "ann")
    for path in ("companies", "users", "apps", "activity", "requests"):
        r = c.get(f"/admin/{path}/export.xlsx")
        assert r.status_code == 302 and r.headers["Location"].endswith("/admin/login") and b"xl/" not in r.get_data()
        assert env.client().get(f"/admin/{path}/export.xlsx").status_code == 302


def test_download_is_never_cut_silently_and_text_is_safe(env, monkeypatch):
    from portal import admin
    adm, co, solo, hello, notes = users_fixture(env)
    monkeypatch.setattr(admin, "EXPORT_MAX", 2)
    rows = sheet(adm.get("/admin/users/export.xlsx"))
    assert len(rows) == 4 and rows[-1][0].startswith("Only the first 2 rows are included")
    monkeypatch.setattr(admin, "EXPORT_MAX", 20000)
    Session.add(Company(name='=cmd|"/c calc"!A1 & <b>', address1="+1 line\x01"))
    Session.commit()
    comp = sheet(adm.get("/admin/companies/export.xlsx"))
    row = [r for r in comp if r[1].startswith("=cmd")][0]
    assert row[1] == '=cmd|"/c calc"!A1 & <b>' and row[3] == "+1 line"  # kept as plain text; control character dropped


def test_xlsx_writer_basics():
    from portal import export
    import zipfile
    data = export.xlsx("A/B: [x]", ["n", "t"], [[1, "x"], [2.5, None], [3, True]] + [[i, "r"] for i in range(30)])
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.testzip() is None and "xl/styles.xml" in z.namelist() and "A B   x\"" in z.read("xl/workbook.xml").decode()
    assert export._col(0) == "A" and export._col(25) == "Z" and export._col(26) == "AA" and export._col(701) == "ZZ" and export._col(702) == "AAA"


@pytest.mark.parametrize("admin,name,home,action", [(False, "ann", "/apps", "/logout"), (True, "boss", "/admin/", "/admin/logout")])
def test_the_log_out_button_on_the_page_really_logs_out(env, admin, name, home, action):
    make_user("ann", company=make_company("A")); make_user("boss", "admin")
    c = env.client(); login(c, name, admin=admin)
    page = c.get(home).get_data(as_text=True)
    found = re.search(r'<form method="post" action="([^"]*logout)"', page).group(1)
    assert found == action  # the button must post to ITS OWN log out, not the other one
    post(c, found)
    assert c.get(home).status_code == 302

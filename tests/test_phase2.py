"""Phase 2: apps from GitHub. No real network: portal.installer.http and .spawn are replaced."""
import hashlib
import hmac
import io
import json
import os
import re
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import inspect, select, text

from conftest import login, make_company, make_user, post
from portal import db as dbm
from portal import finish_install, installer, security, services
from portal.db import Session, utcnow
from portal.models import App, AppRelease, AuditLog, PasswordRequest, User

TOKEN = "github_pat_SECRETSECRETSECRET1234567890"
GOOD = {"name": "Demo", "slug": "demo", "entry": "demo_app:application", "db_prefix": "demo_", "requirements": "requirements.txt"}


def make_zip(manifest=GOOD, sha="a1b2c3d", extra=None, top=None, symlink=False, files=None):
    top = top or f"owner-demo-{sha}"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if files is None:
            files = {"portal-app.json": json.dumps(manifest), "requirements.txt": "# none\n",
                     "demo_app.py": "def application(env, sr):\n    sr('200 OK', [])\n    return [b'ok']\n"}
        for n, c in {**files, **(extra or {})}.items():
            z.writestr(f"{top}/{n}" if not n.startswith(("/", "..")) else n, c)
        if symlink:
            i = zipfile.ZipInfo(f"{top}/link")
            i.external_attr = 0o120777 << 16
            z.writestr(i, "target")
    return buf.getvalue()


class Net:
    """Fake GitHub. Records every request as (url, headers)."""
    def __init__(self):
        self.calls, self.zip, self.redirect = [], make_zip(), "https://codeload.github.com/x/zip"

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        if url.startswith("https://api.github.com/"):
            return 302, {"location": self.redirect}, io.BytesIO()
        return 200, {"content-length": str(len(self.zip))}, io.BytesIO(self.zip)


@pytest.fixture
def p2(env, tmp_path, monkeypatch):
    monkeypatch.setattr(services, "APPS_DIR", str(tmp_path / "apps"))
    monkeypatch.setattr(installer, "TMP", str(tmp_path / "tmp"))
    net, spawned = Net(), []
    monkeypatch.setattr(installer, "http", net)
    monkeypatch.setattr(installer, "spawn", lambda slug, rid=None: spawned.append((slug, rid)))
    make_user("boss", "admin")
    c = env.client()
    login(c, "boss", admin=True)
    return type("P2", (), {"env": env, "c": c, "net": net, "spawned": spawned, "tmp": tmp_path})()


def add(p2, **kw):
    data = {"repo": "https://github.com/owner/demo", "branch": "main", "understood": "on", **kw}
    return post(p2.c, "/admin/apps/new", data, follow_redirects=True).get_data(as_text=True)


def finish(p2, sha=None):
    """Run the detached worker inline, like the real one would after the click."""
    if sha:
        p2.net.zip = make_zip(sha=sha)
    slug, rid = p2.spawned[-1] if p2.spawned else ("demo", None)
    finish_install.run_job("demo", rid)
    Session.expire_all()


def demo():
    return Session.scalar(select(App).where(App.slug == "demo"))


def audit_text():
    return " | ".join(f"{a.action}:{a.detail}" for a in Session.scalars(select(AuditLog)))


def allow_next():
    services.set_setting("last_deploy_at", (utcnow() - timedelta(minutes=5)).isoformat())


# ---- zip, manifest, URL, redirect checks ------------------------------------
@pytest.mark.parametrize("zbytes,why", [
    (make_zip(extra={"../evil.py": "x"}, top="t"), "unsafe"),
    (make_zip(files={"/abs.py": "x"}, top="t"), "unsafe"),
    (make_zip(symlink=True), "symbolic link"),
    (b"not a zip", "valid zip"),
])
def test_unpack_refuses_unsafe_zips(tmp_path, zbytes, why):
    z = tmp_path / "x.zip"
    z.write_bytes(zbytes)
    with pytest.raises(installer.Fail, match=why):
        installer.unpack(str(z), str(tmp_path / "out"))
    assert not (tmp_path / "evil.py").exists()


def test_unpack_caps(tmp_path, monkeypatch):
    z = tmp_path / "x.zip"
    z.write_bytes(make_zip(extra={f"f{i}.txt": "x" for i in range(10)}))
    monkeypatch.setattr(installer, "CAP_FILES", 5)
    with pytest.raises(installer.Fail, match="more than 5 files"):
        installer.unpack(str(z), str(tmp_path / "o1"))
    monkeypatch.setattr(installer, "CAP_FILES", 5000)
    monkeypatch.setattr(installer, "CAP_UNPACKED", 50)
    with pytest.raises(installer.Fail, match="100 MB"):
        installer.unpack(str(z), str(tmp_path / "o2"))
    monkeypatch.setattr(installer, "CAP_UNPACKED", 10**6)
    assert installer.unpack(str(z), str(tmp_path / "o3")) == "a1b2c3d" and (tmp_path / "o3" / "demo_app.py").exists()


def test_download_size_cap_and_status_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "CAP_DOWNLOAD", 100)
    big = lambda url, h: (200, {}, io.BytesIO(b"x" * 500)) if "codeload" in url else (302, {"location": "https://codeload.github.com/z"}, io.BytesIO())
    monkeypatch.setattr(installer, "http", big)
    with pytest.raises(installer.Fail, match="30 MB"):
        installer.download("o", "n", "main", None, str(tmp_path / "d.zip"))
    for code, word in ((404, "could not find"), (401, "refused access"), (500, "error")):
        monkeypatch.setattr(installer, "http", lambda u, h, c=code: (c, {}, io.BytesIO()))
        with pytest.raises(installer.Fail, match=word):
            installer.download("o", "n", "main", None, str(tmp_path / "d.zip"))


@pytest.mark.parametrize("patch,why", [
    ({"slug": "hooks"}, "not allowed"), ({"slug": "Login"}, "not allowed"), ({"slug": "admin"}, "not allowed"),
    ({"slug": "static"}, "not allowed"), ({"slug": "a b"}, "not allowed"), ({"entry": "no_colon"}, "module:callable"),
    ({"entry": "x:y; import os"}, "module:callable"), ({"db_prefix": "other_"}, "db_prefix"),
    ({"db_prefix": "demo-"}, "db_prefix"),
])
def test_manifest_validation(tmp_path, patch, why):
    (tmp_path / "portal-app.json").write_text(json.dumps({**GOOD, **patch}))
    with pytest.raises(installer.Fail, match=why):
        installer.read_manifest(str(tmp_path))


def test_manifest_good_missing_and_slug_mismatch(tmp_path):
    with pytest.raises(installer.Fail, match="no valid portal-app.json"):
        installer.read_manifest(str(tmp_path))
    (tmp_path / "portal-app.json").write_text(json.dumps({**GOOD, "slug": "my-app", "db_prefix": "my_app_"}))
    assert installer.read_manifest(str(tmp_path))["slug"] == "my-app"
    with pytest.raises(installer.Fail, match="but this app is"):
        installer.read_manifest(str(tmp_path), expect_slug="other")


@pytest.mark.parametrize("url", ["https://github.com/owner/name", "https://github.com/Owner-1/my.repo_x"])
def test_repo_url_accepts(url):
    assert installer.parse_repo(url)


@pytest.mark.parametrize("url", [
    "http://github.com/o/n", "https://github.com.evil.com/o/n", "https://evil.com/github.com/o/n", "https://github.com/o/n/",
    "https://github.com/o/n/tree/main", "https://github.com/o/n?x=1", "git@github.com:o/n.git", "https://github.com/o/..",
    "https://github.com/-o/n", "https://user@github.com/o/n", "https://github.com/o", "", "https://github.com/o/n x"])
def test_repo_url_rejects(url):
    with pytest.raises(installer.Fail):
        installer.parse_repo(url)


def test_redirect_host_and_token_forwarding(tmp_path, monkeypatch):
    net = Net()
    monkeypatch.setattr(installer, "http", net)
    installer.download("owner", "demo", "main", TOKEN, str(tmp_path / "d.zip"))
    assert len(net.calls) == 2  # at most two requests
    assert net.calls[0][1]["Authorization"] == "Bearer " + TOKEN and "Authorization" not in net.calls[1][1]
    for bad in ("https://evil.example.com/x", "http://codeload.github.com/x", "https://codeload.github.com.evil.com/x", ""):
        net2 = Net(); net2.redirect = bad
        monkeypatch.setattr(installer, "http", net2)
        with pytest.raises(installer.Fail, match="do not trust"):
            installer.download("owner", "demo", "main", TOKEN, str(tmp_path / "d2.zip"))
        assert len(net2.calls) == 1  # never followed


# ---- add, install, token secrecy ----------------------------------------------
def test_add_requires_tick_and_strict_url_and_shows_reason(p2):
    html = add(p2, understood="")
    assert "tick the box" in html and not p2.spawned
    html = add(p2, repo="http://github.com/owner/demo")
    assert "must look like https://github.com/owner/name" in html
    assert "deploy_refused" in audit_text() and not demo()
    html = add(p2, private="on", token="")
    assert "paste the access token" in html
    assert "can read everything the portal can" in p2.c.get("/admin/apps/new").get_data(as_text=True)


def test_add_install_and_token_never_leaks(p2, caplog):
    html = add(p2, private="on", token=TOKEN)
    assert "installing" in html.lower() and p2.spawned == [("demo", p2.spawned[0][1])]
    app = demo()
    assert app.status == "installing" and app.token_enc and TOKEN not in app.token_enc
    assert security.decrypt(app.token_enc) == TOKEN
    assert p2.net.calls[0][1]["Authorization"] == "Bearer " + TOKEN
    finish(p2)
    app = demo()
    assert app.status == "idle" and app.current_release.endswith("-a1b2c3d")
    assert (p2.tmp / "apps" / "demo" / "current" / "demo_app.py").exists() and (p2.tmp / "tmp" / "restart.txt").exists()
    assert Session.scalar(select(AppRelease)).commit_sha == "a1b2c3d"
    pages = " ".join(p2.c.get(u).get_data(as_text=True) for u in ("/admin/apps", "/admin/activity", "/admin/", "/admin/apps/new"))
    assert "Installed version a1b2c3d" in pages
    for blob in (pages, audit_text(), caplog.text, app.status_detail, repr(app.repo_url)):
        assert TOKEN not in blob and "SECRETSECRET" not in blob
    # the portal's own gateway can now serve it from the `current` release
    fn = p2.env.gw._load("demo")
    assert fn is not None


def test_add_refusals_are_visible_and_audited(p2, monkeypatch):
    monkeypatch.setattr(installer, "CAP_FILES", 2)
    p2.net.zip = make_zip(extra={f"f{i}": "x" for i in range(5)})
    html = add(p2)
    assert "more than 2 files" in html and "deploy_refused:owner/demo: The repository has more than 2" in audit_text()
    p2.net.zip = make_zip(manifest={**GOOD, "slug": "hooks"})
    monkeypatch.setattr(installer, "CAP_FILES", 5000)
    assert "not allowed" in add(p2)
    p2.net.zip = make_zip()
    add(p2); finish(p2)
    allow_next()
    assert "already exists" in add(p2)
    assert len(Session.scalars(select(App).where(App.slug == "demo")).all()) == 1


def test_one_install_lock_cooldown_and_stale(p2):
    add(p2)  # installing now
    app = demo()
    page = post(p2.c, f"/admin/apps/{app.id}/deploy", follow_redirects=True).get_data(as_text=True)
    assert "Another install is still running" in page and len(p2.spawned) == 1
    assert "deploy_refused:demo: Another install" in audit_text()
    # stale: stuck "installing" for over 15 minutes becomes failed and frees the lock
    app = demo()  # fresh: the request above closed the session
    app.installing_since = utcnow() - timedelta(minutes=16)
    Session.commit()
    page = p2.c.get("/admin/apps").get_data(as_text=True)
    assert "Failed (timed out)" in page and "timed out after 15 minutes" in audit_text()
    # cooldown: refused inside 60 seconds, allowed after
    services.set_setting("last_deploy_at", utcnow().isoformat())
    page = post(p2.c, f"/admin/apps/{app.id}/deploy", follow_redirects=True).get_data(as_text=True)
    assert "less than a minute ago" in page and len(p2.spawned) == 1
    assert "less than a minute" in audit_text()
    allow_next()
    page = post(p2.c, f"/admin/apps/{app.id}/deploy", follow_redirects=True).get_data(as_text=True)
    assert "update has started" in page and len(p2.spawned) == 2 and p2.spawned[-1] == ("demo", None)


def test_failed_update_keeps_previous_release(p2):
    add(p2); finish(p2)
    good = demo().current_release
    app = demo(); app.status = "installing"; Session.commit()
    p2.spawned.append(("demo", None))
    p2.net.zip = make_zip(sha="deadbee", manifest={**GOOD, "entry": "nope:nope"})
    finish_install.run_job("demo", None)
    Session.expire_all()
    app = demo()
    assert app.status == "failed" and app.current_release == good and "could not be loaded" in app.status_detail
    assert not any("deadbee" in d for d in (p.name for p in (p2.tmp / "apps" / "demo" / "releases").iterdir()))
    assert "Failed: The app could not be loaded" in p2.c.get("/admin/apps").get_data(as_text=True)
    assert "deploy_failed" in audit_text()


def test_up_to_date_does_nothing(p2):
    add(p2); finish(p2)
    before = demo().current_release
    finish_install.run_job("demo", None)  # same commit again
    Session.expire_all()
    assert demo().current_release == before and len(Session.scalars(select(AppRelease)).all()) == 1
    assert "already up to date" in audit_text()


def test_rollback_and_pruning_to_three(p2):
    add(p2); finish(p2)
    for sha in ("bbbbbbb", "ccccccc", "ddddddd"):
        finish(p2, sha=sha) if False else None
        p2.net.zip = make_zip(sha=sha)
        finish_install.run_job("demo", None)
        Session.expire_all()
    rels = Session.scalars(select(AppRelease).order_by(AppRelease.id)).all()
    assert [r.commit_sha for r in rels] == ["bbbbbbb", "ccccccc", "ddddddd"]  # oldest (a1b2c3d) pruned
    on_disk = sorted(p.name for p in (p2.tmp / "apps" / "demo" / "releases").iterdir())
    assert len(on_disk) == 3 and not any("a1b2c3d" in n for n in on_disk)
    app = demo(); app.status = "idle"; Session.commit()
    page = post(p2.c, f"/admin/apps/{app.id}/rollback", follow_redirects=True).get_data(as_text=True)
    assert "Went back to version ccccccc" in page and "not removed" in page
    Session.expire_all()
    assert demo().current_release.endswith("-ccccccc")
    post(p2.c, f"/admin/apps/{app.id}/rollback")
    page = post(p2.c, f"/admin/apps/{app.id}/rollback", follow_redirects=True).get_data(as_text=True)
    assert "no older version" in page and "app_rolled_back" in audit_text() and "deploy_refused:demo: There is no older" in audit_text()


def test_remove_keeps_tables_and_deletes_token(p2):
    add(p2, private="on", token=TOKEN); finish(p2)
    with dbm.engine.begin() as c:
        c.execute(text("CREATE TABLE demo_notes (id INTEGER PRIMARY KEY, company_id INTEGER)"))
    app = demo()
    page = post(p2.c, f"/admin/apps/{app.id}/remove", follow_redirects=True).get_data(as_text=True)
    assert "was removed" in page and "demo_" in page and "was kept" in page
    assert not demo() and not Session.scalars(select(AppRelease)).all()
    assert not (p2.tmp / "apps" / "demo").exists() and "demo_notes" in inspect(dbm.engine).get_table_names()
    assert TOKEN not in str(Session.execute(text("select * from apps")).all())
    # built-in apps cannot be removed, with a reason
    Session.add(App(slug="inbuilt", name="Inbuilt")); Session.commit()
    aid = Session.scalar(select(App.id))
    assert "built into the portal" in post(p2.c, f"/admin/apps/{aid}/remove", follow_redirects=True).get_data(as_text=True)
    assert Session.get(App, aid) is not None


# ---- webhook -----------------------------------------------------------------
def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def hook(p2):
    add(p2); finish(p2)
    html = post(p2.c, "/admin/settings/webhook-secret").get_data(as_text=True)
    secret = re.search(r'id="ws">(.*?)</div>', html).group(1)
    assert secret not in p2.c.get("/admin/settings").get_data(as_text=True)  # shown once only
    assert secret not in services.get_setting("webhook_secret_enc") and security.decrypt(services.get_setting("webhook_secret_enc")) == secret
    allow_next(); p2.spawned.clear()
    anon = p2.env.client()

    def send(body=None, secret=secret, event="push", sig=None, slug="demo", ref="refs/heads/main"):
        body = body if body is not None else json.dumps({"ref": ref}).encode()
        h = {"X-GitHub-Event": event, "Content-Type": "application/json"}
        if sig is not False:
            h["X-Hub-Signature-256"] = sig or sign(secret, body)
        return anon.post(f"/hooks/github/{slug}", data=body, headers=h)
    return type("H", (), {"send": staticmethod(send), "p2": p2})()


def test_webhook_valid_starts_install_without_login_or_csrf(hook):
    r = hook.send()
    assert r.status_code == 202 and hook.p2.spawned == [("demo", None)]
    assert demo().status == "installing"
    r = hook.send()  # duplicate while installing: accepted, ignored, recorded
    assert r.status_code == 202 and len(hook.p2.spawned) == 1
    assert "deploy_refused:demo: Another install is still running" in audit_text()
    assert hook.send(event="ping").status_code == 202 and len(hook.p2.spawned) == 1


def test_webhook_rejections_are_silent(hook):
    for r in (hook.send(sig="sha256=" + "0" * 64), hook.send(sig=False), hook.send(secret="wrong"), hook.send(slug="nope"),
              hook.send(slug="hello"), hook.send(ref="refs/heads/other"), hook.send(body=b"x" * (1024 * 1024 + 1))):
        assert r.status_code == 404 and r.get_data() == b""
    assert not hook.p2.spawned
    assert "webhook_ignored:demo: push was not to branch main" in audit_text()


def test_webhook_failures_are_logged_once_a_minute(hook):
    for _ in range(10):
        hook.send(sig="sha256=" + "1" * 64)
    assert audit_text().count("webhook_rejected") == 1
    services.set_setting("hook_fail_logged_at", (utcnow() - timedelta(minutes=2)).isoformat())
    hook.send(sig="sha256=" + "1" * 64)
    assert audit_text().count("webhook_rejected") == 2


def test_webhook_without_secret_is_silent(p2):
    r = p2.env.client().post("/hooks/github/demo", data=b"{}", headers={"X-Hub-Signature-256": "sha256=00"})
    assert r.status_code == 404 and r.get_data() == b"" and "no webhook secret" in audit_text()


# ---- failure isolation, lessons C and D ----------------------------------------
def test_broken_app_only_breaks_its_own_slug(p2, monkeypatch):
    base = p2.tmp / "apps"
    for slug, code in (("broken", "raise RuntimeError('boom')\n"), ("fine", "def application(e, s):\n    s('200 OK', [])\n    return [b'fine']\n")):
        (base / slug).mkdir(parents=True)
        (base / slug / "portal-app.json").write_text(json.dumps({"name": slug, "slug": slug, "entry": f"{slug}_app:application", "db_prefix": slug + "_"}))
        (base / slug / f"{slug}_app.py").write_text(code)
    services.sync_apps()
    co = make_company("A", with_hello=False)
    co.apps = list(Session.scalars(select(App)))
    Session.commit()
    make_user("ann", company=co)
    c = p2.env.client(); login(c, "ann")
    r = c.get("/broken/")
    assert r.status_code == 503 and "maintenance" in r.get_data(as_text=True)
    assert c.get("/fine/").get_data() == b"fine" and c.get("/change-password").status_code == 200


def test_dropped_request_counter(p2):
    co = make_company("Acme", with_hello=False)
    ann = make_user("ann", company=co)
    c = p2.env.client()
    msg = "If this account exists, your administrator has been told."
    for _ in range(5):
        post(c, "/forgot", {"username": "ann"})
    r = Session.scalars(select(PasswordRequest)).one(); r.done_at = utcnow(); Session.commit()
    seen = post(c, "/forgot", {"username": "ann"}).get_data(as_text=True)
    assert msg in seen  # the visitor sees no difference
    assert not Session.scalars(select(PasswordRequest).where(PasswordRequest.done_at.is_(None))).all()  # and no row was made
    assert services.get_setting("dropped_requests") == "1"
    for p in ("/admin/", "/admin/requests"):
        assert "1 reset request could not be recorded; check with users directly" in p2.c.get(p).get_data(as_text=True)
    post(p2.c, "/admin/requests/acknowledge")
    assert "could not be recorded" not in p2.c.get("/admin/requests").get_data(as_text=True)
    # cap: 200 pending, a real user's request is dropped and counted
    for i in range(200):
        u = User(username=f"bulk{i}", password_hash="x", email=""); Session.add(u); Session.flush()
        Session.add(PasswordRequest(user_id=u.id))
    Session.commit()
    make_user("bob")
    post(p2.env.client(), "/forgot", {"username": "bob"})
    assert services.get_setting("dropped_requests") == "1" and ann.id


def test_single_admin_banner_and_no_app_action_touches_admins(p2):
    assert "only one working administrator" in p2.c.get("/admin/").get_data(as_text=True)
    add(p2); finish(p2)
    app = demo()
    for action in ("toggle", "deploy", "rollback", "remove"):
        allow_next()
        post(p2.c, f"/admin/apps/{app.id}/{action}")
        assert not Session.scalar(select(User).where(User.role == "admin", User.disabled.is_(True)))
        assert Session.scalar(select(User).where(User.username == "boss")) is not None
        if action != "remove":
            app = demo(); app.status = "idle"; Session.commit()
    make_user("second", "admin")
    assert "only one working administrator" not in p2.c.get("/admin/").get_data(as_text=True)
    second = Session.scalar(select(User).where(User.username == "second")); second.disabled = True; Session.commit()
    assert "only one working administrator" in p2.c.get("/admin/").get_data(as_text=True)  # a disabled admin does not count


def test_migration_sql_renders_for_mariadb(monkeypatch):
    from alembic import command
    from alembic.config import Config
    monkeypatch.setenv("DATABASE_URL", "mysql+pymysql://u:p@localhost/db?charset=utf8mb4")
    cfg = Config("alembic.ini")
    cfg.output_buffer = io.StringIO()
    command.upgrade(cfg, "head", sql=True)
    sql = cfg.output_buffer.getvalue()
    for want in ("CREATE TABLE app_releases", "ADD COLUMN token_enc TEXT", "AUTO_INCREMENT", "fk_app_releases_app_id",
                 "ADD COLUMN status VARCHAR(12) NOT NULL DEFAULT 'idle'", "CREATE TABLE password_requests",
                 "ALTER TABLE companies ADD COLUMN gst_number VARCHAR(15) NOT NULL DEFAULT ''"):
        assert want in sql
    assert "AUTOINCREMENT" not in sql and "release_name" in sql and "`release` " not in sql


def test_pip_flags_and_constraints(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(installer, "TMP", str(tmp_path))
    monkeypatch.setattr(finish_install.ins, "TMP", str(tmp_path))
    monkeypatch.setattr(finish_install.subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd, env=kw["env"]) or type("R", (), {"returncode": 0})())
    monkeypatch.setenv("SECRET_KEY", "must-not-leak")
    (tmp_path / "requirements.txt").write_text("requests>=2\n")
    finish_install.install_requirements(str(tmp_path), "requirements.txt", str(tmp_path / "log"))
    for flag in ("--no-cache-dir", "--no-input", "--disable-pip-version-check", "--prefer-binary", "--constraint"):
        assert flag in seen["cmd"]
    cons = (tmp_path / "constraints.txt").read_text()
    assert re.search(r"(?im)^flask==", cons) and re.search(r"(?im)^sqlalchemy==", cons) and re.search(r"(?im)^pymysql==", cons)
    assert re.search(r"(?im)^argon2-cffi==", cons) and re.search(r"(?im)^cryptography==", cons) and re.search(r"(?im)^pyotp==", cons)
    assert "SECRET_KEY" not in seen["env"]
    for bad in ("-r other.txt", "--index-url http://evil", "git+https://x/y.git", "pkg @ https://x/y.whl"):
        (tmp_path / "r2.txt").write_text(bad + "\n")
        with pytest.raises(installer.Fail, match="only list package names"):
            finish_install.install_requirements(str(tmp_path), "r2.txt", str(tmp_path / "log"))

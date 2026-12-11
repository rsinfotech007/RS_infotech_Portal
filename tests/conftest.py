import re
import sys
from pathlib import Path

import pytest
from werkzeug.test import Client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cryptography.fernet import Fernet  # noqa: E402

from portal import create_app, security, services  # noqa: E402
from portal.db import Session  # noqa: E402
from portal.gateway import Gateway  # noqa: E402
from portal.models import App, Base, Company, User  # noqa: E402
from portal import db as dbm  # noqa: E402

PW = "correct-horse-1"


@pytest.fixture
def env(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "k" * 32, "FERNET_KEY": Fernet.generate_key().decode(),
                      "DATABASE_URL": f"sqlite:///{tmp_path / 't.sqlite'}", "COOKIE_SECURE": False, "SETUP_TOKEN": "setup-secret"})
    Base.metadata.create_all(dbm.engine)
    services.sync_apps()
    gw = Gateway(app)
    yield type("Env", (), {"app": app, "gw": gw, "client": lambda self=None: Client(gw)})()
    Session.remove()
    dbm.engine.dispose()


def make_user(name, role="user", company=None, pw=PW, must_change=False, email=None, apps="all"):
    u = User(username=name, role=role, company_id=company.id if company else None, must_change_password=must_change,
             email=email or f"{name}@example.com", password_hash=security.hash_password(pw))
    if company and apps == "all":
        u.apps = list(company.apps)  # like the admin form: a new person starts with every app of the company, unless unticked
    Session.add(u)
    Session.commit()
    return u


def make_company(name, with_hello=True):
    c = Company(name=name)
    if with_hello:
        c.apps = [Session.query(App).filter_by(slug="hello").one()]
    Session.add(c)
    Session.commit()
    return c


def token(client):
    html = client.get("/login").get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)


def post(client, url, data=None, **kw):
    return client.post(url, data={**(data or {}), "csrf_token": token(client)}, **kw)


def login(client, name, pw=PW, admin=False):
    return post(client, "/admin/login" if admin else "/login", {"username": name, "password": pw})

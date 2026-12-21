"""Shared fixtures: a temporary database and draft folder, and test clients that look like the portal."""
import itertools
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wd_core import db  # noqa: E402


PORTAL_COMPANIES = {}   # portal company id -> the rows its portal.sub_companies would return
PORTAL_CALLS = []       # include_inactive of every call, to see how often the app asks
_ids = itertools.count(1)


@pytest.fixture(autouse=True)
def _fresh_portal_list():
    PORTAL_COMPANIES.clear()
    PORTAL_CALLS.clear()


def lister(portal_company):
    def sub_companies(include_inactive=False):
        PORTAL_CALLS.append(include_inactive)
        rows = sorted(PORTAL_COMPANIES.get(portal_company, []), key=lambda r: r["name"].casefold())
        return [dict(r) for r in rows if include_inactive or r["active"]]
    return sub_companies


@pytest.fixture
def engine(tmp_path):
    """SQLite by default. TEST_DB_URL runs the same tests on a server, e.g. mysql+pymysql://u:p@host/wd_test."""
    server = os.environ.get("TEST_DB_URL")
    e = create_engine(server or f"sqlite:///{tmp_path / 'test.db'}")
    if server:
        assert e.url.database.endswith("_test"), "the tables are wiped: use a database whose name ends in _test"
        db.Base.metadata.drop_all(e)
    db.session(e).close()   # creates the tables
    yield e
    e.dispose()


@pytest.fixture
def make_client(engine, tmp_path):
    from worker_digitizer_app import app
    app.config["TMP_DIR"] = tmp_path / "drafts"

    def make(company_id=1, user_id=1, header=True, portal_list=True):
        c = app.test_client()
        c.environ_base.update({"portal.user": {"id": user_id, "username": "u", "company_id": company_id, "role": "user"},
                               "portal.engine": engine, "portal.db_prefix": db.PREFIX})
        if portal_list:
            c.environ_base["portal.sub_companies"] = lister(company_id)
        if header:
            c.environ_base["HTTP_X_REQUESTED_WITH"] = "fetch"
        return c
    return make


def add_company(engine=None, portal_company=1, name="Acme Works", active=True):
    """Adds a company to what that portal company's portal.sub_companies returns; the id is permanent."""
    row = {"id": next(_ids), "name": name, "gst_number": "", "address_line1": "1 Road", "address_line2": "",
           "city": "Pune", "state": "Maharashtra", "country": "India", "contact_person": "R Shah",
           "contact_phone": "9876543210", "email": "a@b.co", "active": active}
    PORTAL_COMPANIES.setdefault(portal_company, []).append(row)
    return row["id"]


def set_active(company_id, active):
    for rows in PORTAL_COMPANIES.values():
        for row in rows:
            if row["id"] == company_id:
                row["active"] = active


def add_worker(engine, name="Test Worker", portal_company=1, client_company_id=None, **fields):
    values = {"name": name, "remark": "Working", "end_date": "", "current_salary": "15250/-", **fields}
    s = db.session(engine)
    w = db.Worker(company_id=portal_company, client_company_id=client_company_id, consent=True)
    s.add(w)
    s.flush()
    for k, v in values.items():
        s.add(db.FieldValue(company_id=portal_company, worker_id=w.id, field=k, value=v, status="manual",
                            source="manual", confidence=0))
    s.commit()
    wid = w.id
    s.close()
    return wid

"""The companies a client deals with: admin screens, validation, and what apps get through the gateway."""
import io
import re
import time

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from conftest import login, make_company, make_user, post, token
from portal import sub_companies as sc
from portal.db import Session
from portal.models import AuditLog, Company, SubCompany

VALID = {"name": "Zeta Traders", "gst_number": "27AAPFU0939F1ZV", "address_line1": "1 Main Road", "address_line2": "", "city": "Pune",
         "state": "Maharashtra", "country": "India", "contact_person": "Ravi Kumar", "contact_phone": "+91 98765 43210", "email": "ravi@zeta.example"}


def admin(env):
    make_user("boss", "admin")
    c = env.client(); login(c, "boss", admin=True)
    return c


def tick(adm, co, on=True):
    data = {"name": co.name, "apps": [str(a.id) for a in co.apps]}
    if on:
        data["has_sub_companies"] = "on"
    return post(adm, f"/admin/companies/{co.id}", data, follow_redirects=True)


def add(adm, co, **over):
    return post(adm, f"/admin/companies/{co.id}/others/new", {**VALID, **over}, follow_redirects=True)


def names(cid, **kw):
    return [s["name"] for s in sc.for_company(cid, **kw)]


def audit_actions():
    return [a.action for a in Session.scalars(select(AuditLog))]


# ---- what apps get ---------------------------------------------------------------------
def spy(env):
    """A fake app that records what portal.sub_companies returns for the logged-in user."""
    seen = {}

    def app(environ, start_response):
        f = environ["portal.sub_companies"]
        seen["all"], seen["with_inactive"] = f(), f(include_inactive=True)
        try:
            f(company_id=999)
        except TypeError:
            seen["cannot_pass_company"] = True
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"ok"]
    env.gw._cache["hello"] = (app, time.time())
    return seen


def test_an_app_only_ever_gets_its_own_clients_companies(env):
    a, b = make_company("Client A"), make_company("Client B")
    make_user("ann", company=a); make_user("bob", company=b)
    adm = admin(env)
    for co, nm in ((a, "Alpha Customer"), (b, "Beta Customer")):
        tick(adm, co)
        add(adm, co, name=nm)
    seen = spy(env)
    c = env.client(); login(c, "ann"); c.get("/hello/")
    assert [s["name"] for s in seen["all"]] == ["Alpha Customer"] and seen["cannot_pass_company"]
    c = env.client(); login(c, "bob"); c.get("/hello/")
    assert [s["name"] for s in seen["all"]] == ["Beta Customer"]
    assert set(seen["all"][0]) == {"id", "name", "invoice_name", "gst_number", "address_line1", "address_line2", "city", "state", "country",
                                   "contact_person", "contact_phone", "email", "active"}  # plain dicts, no database objects
    assert sc.for_company(None) == []  # a user without a company gets nothing


def test_switched_off_returns_nothing_and_unticking_keeps_every_row(env):
    co = make_company("Client A"); make_user("ann", company=co)
    adm = admin(env)
    assert names(co.id) == []  # never switched on
    tick(adm, co); add(adm, co, name="One"); add(adm, co, name="Two")
    assert names(co.id) == ["One", "Two"]
    html = tick(adm, co, on=False).get_data(as_text=True)
    assert names(co.id) == [] and names(co.id, include_inactive=True) == []  # hidden from apps, even with include_inactive
    assert Session.scalar(select(func.count()).select_from(SubCompany)) == 2  # but every row is still there
    assert "Companies of Client A" not in html  # and the list is not shown
    tick(adm, co)
    assert names(co.id) == ["One", "Two"]  # ticking again brings it all back
    assert "sub_companies_off" in audit_actions() and "sub_companies_on" in audit_actions()
    off = Session.scalar(select(AuditLog).where(AuditLog.action == "sub_companies_off"))
    assert "hidden from apps, 2 kept" in off.detail


def test_inactive_is_hidden_unless_asked_and_ids_stay(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co)
    for n in ("Charlie", "alpha", "Bravo"):
        add(adm, co, name=n)
    assert names(co.id) == ["alpha", "Bravo", "Charlie"]  # sorted by name, ignoring capitals
    before = {s["name"]: s["id"] for s in sc.for_company(co.id)}
    post(adm, f"/admin/companies/{co.id}/others/{before['Bravo']}/deactivate")
    assert names(co.id) == ["alpha", "Charlie"]
    assert names(co.id, include_inactive=True) == ["alpha", "Bravo", "Charlie"]
    assert [s["active"] for s in sc.for_company(co.id, include_inactive=True)] == [True, False, True]
    post(adm, f"/admin/companies/{co.id}/others/{before['Bravo']}/reactivate")
    assert {s["name"]: s["id"] for s in sc.for_company(co.id)} == before  # same ids, nothing renumbered


def test_hello_shows_the_list_for_its_client_only(env):
    a, b = make_company("Client A"), make_company("Client B")
    make_user("ann", company=a); make_user("bob", company=b)
    adm = admin(env)
    tick(adm, a); add(adm, a, name="Alpha <Customer>")
    c = env.client(); login(c, "ann")
    page = c.get("/hello/").get_data(as_text=True)
    assert "Companies your company deals with" in page and "Alpha &lt;Customer&gt;" in page
    d = env.client(); login(d, "bob")
    assert "Alpha" not in d.get("/hello/").get_data(as_text=True)


# ---- admin screens -----------------------------------------------------------------------
def test_manage_page_wording_and_when_the_list_appears(env):
    co = make_company("Client A")
    adm = admin(env)
    page = adm.get(f"/admin/companies/{co.id}").get_data(as_text=True)
    box = "This client also deals with other companies (for example its own customers, or companies it supplies to)"
    assert box in page and page.index(box) < page.index("Which applications does this company get?")  # above the apps
    assert "Tick this if you want to keep a list of those companies here. Apps like the Worker Digitizer will show the list." in page
    assert "Press Save, then you can add companies." in page and 'id="subs-hint" class="hint" hidden' in page  # shown by a little JS
    assert "Companies of Client A" not in page and ">Add company<" not in page  # nothing until it is saved as ticked
    page = tick(adm, co).get_data(as_text=True)
    assert "Companies of Client A" in page and "No companies added yet." in page and ">Add company</a>" in page
    for word in ("sub-compan", "subcompan", "tenant"):
        assert word not in page.lower()


def test_list_is_searchable_alphabetical_and_paged(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co)
    for i in range(30):
        Session.add(SubCompany(company_id=co.id, name=f"Firm {i:02d}", name_key=f"firm {i:02d}", address_line1="x", city="Pune" if i % 2 else "Surat",
                               state="Gujarat", country="India", contact_person="Meera" if i == 7 else "Raj", contact_phone="9876543210", email="a@b.co"))
    Session.commit()
    p1 = adm.get(f"/admin/companies/{co.id}").get_data(as_text=True)
    assert p1.count("<b>Firm ") == 25 and p1.index("Firm 00") < p1.index("Firm 24") and "Firm 25" not in p1 and "Page 1 of 2" in p1
    p2 = adm.get(f"/admin/companies/{co.id}?page=2").get_data(as_text=True)
    assert p2.count("<b>Firm ") == 5 and "Firm 29" in p2
    s = adm.get(f"/admin/companies/{co.id}?q=meera").get_data(as_text=True)
    assert s.count("<b>Firm ") == 1 and "Firm 07" in s
    assert "No company matches your search." in adm.get(f"/admin/companies/{co.id}?q=zzz").get_data(as_text=True)
    for col in ("Company name", "City", "Contact person", "Phone", "Status"):
        assert f"<th>{col}</th>" in p1
    other = make_company("Client B"); tick(adm, other)
    assert "Firm 00" not in adm.get(f"/admin/companies/{other.id}").get_data(as_text=True)  # another client's list stays out


def test_add_form_fields_order_and_state_control(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co)
    form = adm.get(f"/admin/companies/{co.id}/others/new").get_data(as_text=True)
    order = ["Company name", "GST number (optional)", "Address line 1", "Address line 2 (optional)", "City", "State", "Country", "Contact person", "Contact phone", "Email"]
    pos = [form.index(f">{n}</label>") for n in order]
    assert pos == sorted(pos)
    assert '<select id="f-state"' in form and "Ladakh" in form and "National Capital Territory of Delhi" in form  # India: dropdown
    assert len(re.findall(r"<option[ >]", form)) >= 199 + 36
    assert "<option selected>India</option>" in form
    uk = post(adm, f"/admin/companies/{co.id}/others/new", {**VALID, "country": "United Kingdom", "state": "", "name": ""}).get_data(as_text=True)
    assert '<input id="f-state" name="state"' in uk and "Enter the company name." in uk  # other country: plain text box, typed values kept
    assert len(sc.INDIA_STATES) == 36 and len(sc.PLACES["india_states"]) == 28 and len(sc.PLACES["india_union_territories"]) == 8


def test_duplicate_names_are_per_client_and_ignore_capitals(env):
    a, b = make_company("Client A"), make_company("Client B")
    adm = admin(env)
    tick(adm, a); tick(adm, b)
    add(adm, a, name="Zeta Traders")
    for dup in ("zeta traders", "ZETA TRADERS", "  Zeta   Traders "):
        assert "already has a company with this name" in add(adm, a, name=dup).get_data(as_text=True)
    assert Session.scalar(select(func.count()).where(SubCompany.company_id == a.id)) == 1
    assert "was added" in add(adm, b, name="Zeta Traders").get_data(as_text=True)  # same name, different client: fine
    row = Session.scalar(select(SubCompany).where(SubCompany.company_id == a.id))
    assert row.name_key == "zeta traders"
    add(adm, a, name="Other One")
    other = Session.scalar(select(SubCompany).where(SubCompany.name == "Other One"))
    html = post(adm, f"/admin/companies/{a.id}/others/{other.id}", {**VALID, "name": "ZETA traders"}, follow_redirects=True).get_data(as_text=True)
    assert "already has a company with this name" in html  # also when editing
    own = post(adm, f"/admin/companies/{a.id}/others/{row.id}", {**VALID, "name": "ZETA TRADERS", "city": "Surat"}, follow_redirects=True)
    assert "Saved." in own.get_data(as_text=True) and Session.get(SubCompany, row.id).city == "Surat"  # own name, new capitals: fine


def test_state_rules_by_country(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co)
    assert "Choose a state or union territory from the list." in add(adm, co, state="Yorkshire").get_data(as_text=True)  # India: must be in the list
    assert "Enter the state." in add(adm, co, state="").get_data(as_text=True)
    assert "was added" in add(adm, co, name="Delhi Co", state="National Capital Territory of Delhi").get_data(as_text=True)  # a union territory
    assert "was added" in add(adm, co, name="Leeds Co", country="United Kingdom", state="Yorkshire", contact_phone="+44 20 7946 0958").get_data(as_text=True)
    assert Session.scalar(select(SubCompany.state).where(SubCompany.name == "Leeds Co")) == "Yorkshire"
    assert "Choose a country from the list." in add(adm, co, name="X Co", country="Atlantis").get_data(as_text=True)


@pytest.mark.parametrize("raw,country,want", [
    ("+91 98765 43210", "India", "9876543210"), ("098765-43210", "India", "9876543210"), ("(98765) 43210", "India", "9876543210"),
    ("5876543210", "India", None), ("987654321", "India", None), ("98765432101", "India", None), ("abc", "India", None),
    ("+44 20 7946 0958", "United Kingdom", "+442079460958"), ("1234567", "France", "1234567"), ("123456", "France", None),
    ("1234567890123456", "France", None)])
def test_phone_rules(raw, country, want):
    assert sc.phone(raw, country) == want


def test_validation_trims_and_checks_email_gst_and_lengths():
    v, e = sc.validate({**VALID, "name": "  Zeta   Traders  ", "gst_number": " 27aapfu0939f1zv ", "email": "x@y.co"})
    assert not e and v["name"] == "Zeta Traders" and v["gst_number"] == "27AAPFU0939F1ZV" and v["contact_phone"] == "9876543210"
    for bad in ("nobody", "a@b", "a b@c.co", "@c.co"):
        assert "email" in sc.validate({**VALID, "email": bad})[1], bad
    assert "gst_number" in sc.validate({**VALID, "gst_number": "27AAPFU0939F1ZX"})[1]  # checksum wrong
    assert "gst_number" in sc.validate({**VALID, "gst_number": "123"})[1]
    assert not sc.validate({**VALID, "gst_number": ""})[1]  # optional
    assert not sc.validate({**VALID, "country": "France", "state": "Paris", "gst_number": "FR123", "contact_phone": "0123456789"})[1]  # GST only checked for India
    assert "name" in sc.validate({**VALID, "name": "A"})[1] and "name" in sc.validate({**VALID, "name": "x" * 81})[1]
    for key in ("name", "address_line1", "city", "state", "contact_person", "contact_phone", "email"):
        assert key in sc.validate({**VALID, key: " "})[1], key
    assert "address_line2" not in sc.validate({**VALID, "address_line2": ""})[1]


def test_form_shows_a_message_next_to_each_wrong_box(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co)
    html = add(adm, co, contact_phone="12", email="nope", gst_number="27AAPFU0939F1ZX").get_data(as_text=True)
    for msg in ("Enter a 10-digit mobile number starting with 6, 7, 8 or 9.", "Enter an email address like name@example.com.",
                "This is not a valid GST number. Check all 15 characters.", "Please check the highlighted boxes."):
        assert msg in html
    assert 'value="Zeta Traders"' in html and Session.scalar(select(func.count()).select_from(SubCompany)) == 0


def test_there_is_no_way_to_delete_a_row(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co); add(adm, co)
    row = Session.scalar(select(SubCompany))
    for r in env.app.url_map.iter_rules():
        if "/others" in r.rule:
            assert not ({"DELETE", "PUT", "PATCH"} & r.methods) and not re.search(r"delet|remov", r.endpoint + r.rule), r.rule
    for action in ("delete", "remove", "destroy"):
        assert post(adm, f"/admin/companies/{co.id}/others/{row.id}/{action}").status_code == 404
    assert adm.delete(f"/admin/companies/{co.id}/others/{row.id}", data={"csrf_token": token(adm)}).status_code == 405  # no DELETE route at all
    section = adm.get(f"/admin/companies/{co.id}").get_data(as_text=True).split("Companies of Client A")[1].split("People in this company")[0]
    assert "Delete" not in section and "Remove" not in section
    with pytest.raises(IntegrityError):  # and the database refuses to drop a client that still has rows
        Session.delete(Session.get(Company, co.id)); Session.commit()
    Session.rollback()
    assert Session.get(SubCompany, row.id) is not None


def test_every_admin_action_is_audited(env):
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co)
    add(adm, co)
    row = Session.scalar(select(SubCompany))
    post(adm, f"/admin/companies/{co.id}/others/{row.id}", {**VALID, "city": "Surat"})
    post(adm, f"/admin/companies/{co.id}/others/{row.id}/deactivate")
    post(adm, f"/admin/companies/{co.id}/others/{row.id}/reactivate")
    tick(adm, co, on=False)
    acts = audit_actions()
    for want in ("sub_companies_on", "other_company_added", "other_company_edited", "other_company_deactivated",
                 "other_company_reactivated", "sub_companies_off"):
        assert want in acts, want
    assert any("Client A: Zeta Traders" in a.detail for a in Session.scalars(select(AuditLog).where(AuditLog.action == "other_company_added")))


def test_adding_needs_the_box_ticked_and_saved(env):
    co = make_company("Client A")
    adm = admin(env)
    html = adm.get(f"/admin/companies/{co.id}/others/new", follow_redirects=True).get_data(as_text=True)
    assert "Tick “This client also deals with other companies” and press Save first." in html
    r = post(adm, f"/admin/companies/{co.id}/others/new", VALID, follow_redirects=True)
    assert "press Save first" in r.get_data(as_text=True) and Session.scalar(select(func.count()).select_from(SubCompany)) == 0
    assert adm.get("/admin/companies/9999/others/new").status_code == 404


def test_a_row_cannot_be_reached_through_another_client(env):
    a, b = make_company("Client A"), make_company("Client B")
    adm = admin(env)
    tick(adm, a); tick(adm, b); add(adm, a)
    row = Session.scalar(select(SubCompany))
    assert adm.get(f"/admin/companies/{b.id}/others/{row.id}").status_code == 404
    assert post(adm, f"/admin/companies/{b.id}/others/{row.id}/deactivate").status_code == 404
    assert Session.get(SubCompany, row.id).active


def test_admin_only_and_csrf(env):
    co = make_company("Client A")
    make_user("ann", company=co)
    adm = admin(env)
    tick(adm, co); add(adm, co)
    row = Session.scalar(select(SubCompany))
    base = f"/admin/companies/{co.id}"
    urls = [("get", base + "/others/new"), ("get", f"{base}/others/{row.id}"), ("get", base + "/others/export.xlsx"),
            ("post", f"{base}/others/{row.id}/deactivate"), ("post", base + "/others/new"), ("post", f"{base}/others/{row.id}")]
    client_user = env.client(); login(client_user, "ann")
    for who, c in (("anonymous", env.client()), ("client user", client_user)):
        for method, url in urls:
            r = post(c, url, VALID) if method == "post" else c.get(url)  # with a valid CSRF token, so the admin check is what says no
            assert r.status_code == 302 and r.headers["Location"].endswith("/admin/login"), (who, method, url)
    token_less = adm.post(f"{base}/others/{row.id}/deactivate")  # admin session but no CSRF token
    assert token_less.status_code == 400 and Session.get(SubCompany, row.id).active
    assert adm.post(base + "/others/new", data=VALID).status_code == 400


def test_excel_download_of_the_list(env):
    import xml.etree.ElementTree as ET
    import zipfile
    co = make_company("Client A")
    adm = admin(env)
    tick(adm, co); add(adm, co, name="Zeta Traders"); add(adm, co, name="Alpha Co", city="Surat")
    r = adm.get(f"/admin/companies/{co.id}/others/export.xlsx")
    assert r.status_code == 200 and "other-companies-" in r.headers["Content-Disposition"]
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(r.get_data())).read("xl/worksheets/sheet1.xml"))
    rows = [["".join(t.itertext()) for t in row] for row in root.iter(ns + "row")]
    assert rows[0][1:4] == ["Company name", "Invoice name", "GST number"] and [x[1] for x in rows[1:]] == ["Alpha Co", "Zeta Traders"] and rows[1][12] == "Active"


def test_migration_0006_for_mariadb_and_existing_data(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect, text
    monkeypatch.setenv("DATABASE_URL", "mysql+pymysql://u:p@localhost/db?charset=utf8mb4")
    cfg = Config("alembic.ini"); cfg.output_buffer = io.StringIO()
    command.upgrade(cfg, "0005:0006", sql=True)
    sql = cfg.output_buffer.getvalue()
    for want in ("ADD COLUMN has_sub_companies BOOL NOT NULL DEFAULT 0", "CREATE TABLE sub_companies", "active BOOL NOT NULL DEFAULT 1",
                 "country VARCHAR(80) NOT NULL DEFAULT 'India'", "ON DELETE RESTRICT", "CONSTRAINT uq_sub_companies_company_name UNIQUE (company_id, name_key)",
                 "CREATE INDEX ix_sub_companies_company_id"):
        assert want in sql, want
    assert "AUTOINCREMENT" not in sql and "DROP" not in sql.upper()  # additive only
    url = f"sqlite:///{tmp_path / 's.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "0005")
    e = create_engine(url)
    with e.begin() as c:
        c.execute(text("insert into companies (id,name,created_at,gst_number,address1,address2,city,state,country) values (1,'Old Client','2026-01-01','','','','','','')"))
    command.upgrade(Config("alembic.ini"), "head")
    command.upgrade(Config("alembic.ini"), "head")  # a re-run is harmless
    with e.connect() as c:
        assert c.execute(text("select has_sub_companies from companies where id=1")).scalar() == 0  # existing clients start switched off
    assert "sub_companies" in inspect(e).get_table_names()


def test_requirements_pin_python_stdnum_and_keep_the_old_pins():
    from pathlib import Path
    lines = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text().split()
    for pin in ("Flask>=3.0,<4", "SQLAlchemy>=2.0,<3", "alembic>=1.13,<2", "PyMySQL>=1.1,<2", "argon2-cffi>=23.1", "cryptography>=42", "pyotp>=2.9"):
        assert pin in lines
    assert any(l.startswith("python-stdnum") for l in lines)


def test_an_app_gets_only_its_own_clients_details(env):
    a, b = make_company("Client A"), make_company("Client B")
    a.gst_number, a.address1, a.city, a.state = "06ABCDE1234F1Z5", "1 Main Road", "Faridabad", "Haryana"
    Session.commit()
    make_user("ann", company=a)
    seen = {}

    def app(environ, start_response):
        seen["own"] = environ["portal.company"]()
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"ok"]
    env.gw._cache["hello"] = (app, time.time())
    c = env.client(); login(c, "ann"); c.get("/hello/")
    assert seen["own"] == {"name": "Client A", "gst_number": "06ABCDE1234F1Z5", "address_line1": "1 Main Road",
                           "address_line2": "", "city": "Faridabad", "state": "Haryana", "country": ""}
    assert sc.own_company(b.id)["name"] == "Client B" and sc.own_company(None) is None and sc.own_company(999999) is None


def test_invoice_name_is_saved_exported_and_given_to_apps(env):
    a = make_company("Client A")
    adm = admin(env)
    tick(adm, a)
    add(adm, a, name="Gold Unit 1", invoice_name="  Gold   Components ")
    add(adm, a, name="Gold Unit 2", invoice_name="Gold Components")
    add(adm, a, name="Plain Co")
    got = {s["name"]: s["invoice_name"] for s in sc.for_company(a.id)}
    assert got == {"Gold Unit 1": "Gold Components", "Gold Unit 2": "Gold Components", "Plain Co": ""}
    assert b"Invoice name" in adm.get(f"/admin/companies/{a.id}/others/new").data

import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import mysql
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import academy_management_website_app as m

PREFIX = "academy_management_website_"
MONTH = m.today()[:7]
LAST_MONTH = f"{int(MONTH[:4]) - 1}-12" if MONTH[5:] == "01" else f"{MONTH[:5]}{int(MONTH[5:]) - 1:02}"
PERSON = {"name": "Test", "dob": "2012-02-29", "gender": "Female", "belt": "White", "fees_from": MONTH}


class Api:
    def __init__(self, engine, company_id):
        self.http = m.application.test_client()
        self.http.environ_base.update({"portal.user": {"id": 1, "username": "u", "company_id": company_id, "role": "member"},
                                       "portal.engine": engine, "portal.db_prefix": PREFIX})

    def __call__(self, method, path, body=None):
        r = self.http.open("/api/" + path, method=method, json=None if method == "GET" else body or {})
        return r.status_code, r.get_json()

    def add(self, **extra):
        return self("POST", "students", {**PERSON, **extra})[1]["id"]

    def find(self, sid):
        return next(s for s in self("GET", "students")[1] if s["id"] == sid)

    def open_exam(self, sid):
        return next(e["id"] for e in self("GET", "exams")[1] if e["student_id"] == sid and not e["result"])


@pytest.fixture
def engine():
    return create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


@pytest.fixture
def api(engine):
    return Api(engine, 1)


def test_fees_are_owed_from_the_start_month_and_paid_once(api):
    fresh, old = api.add(), api.add(fees_from=LAST_MONTH)
    assert api.find(fresh)["unpaid"] == [MONTH]
    assert api.find(old)["unpaid"] == [LAST_MONTH, MONTH]
    pay = {"student_id": old, "month": MONTH, "amount": 1500.5}
    assert api("POST", "payments", pay)[0] == 200
    assert api("POST", "payments", pay)[0] == 409
    assert api.find(old)["unpaid"] == [LAST_MONTH]
    assert api("POST", "payments", {**pay, "student_id": fresh, "month": LAST_MONTH})[0] == 400
    data = api("GET", f"payments?month={MONTH}")[1]
    assert data["last"] == [{"student_id": old, "amount": 1500.5}]
    assert api("DELETE", f"payments/{data['paid'][0]['id']}")[0] == 200
    assert api.find(old)["unpaid"] == [LAST_MONTH, MONTH]


def test_exam_pass_promotes_fail_does_not_and_results_are_final(api):
    sid = api.add()
    exam = {"student_id": sid, "date": m.today(), "to_belt": "Yellow"}
    assert api("POST", "exams", exam)[0] == 200
    assert api("POST", "exams", exam)[0] == 409
    assert api("PUT", f"exams/{api.open_exam(sid)}", {"result": "fail"})[0] == 200
    assert api.find(sid)["belt"] == "White"
    api("POST", "exams", exam)
    retry = api.open_exam(sid)
    assert api("PUT", f"exams/{retry}", {"result": "pass"})[0] == 200
    assert api.find(sid)["belt"] == "Yellow"
    assert api("PUT", f"exams/{retry}", {"result": "fail"})[0] == 409
    assert api("DELETE", f"exams/{retry}")[0] == 409
    assert api("POST", "exams", exam)[0] == 400
    api("POST", "exams", {**exam, "date": "2999-01-01", "to_belt": "Green"})
    assert api("PUT", f"exams/{api.open_exam(sid)}", {"result": "pass"})[0] == 400
    assert api("DELETE", f"exams/{api.open_exam(sid)}")[0] == 200


def test_a_pass_never_lowers_a_belt_edited_meanwhile(api):
    sid = api.add()
    api("POST", "exams", {"student_id": sid, "date": m.today(), "to_belt": "Yellow"})
    api("PUT", f"students/{sid}", {**PERSON, "belt": "Green", "active": 1})
    assert api("PUT", f"exams/{api.open_exam(sid)}", {"result": "pass"})[0] == 409
    assert api.find(sid)["belt"] == "Green"


def test_an_edit_changes_only_the_fields_sent(api):
    sid = api.add()
    api("POST", "exams", {"student_id": sid, "date": m.today(), "to_belt": "Yellow"})
    api("PUT", f"exams/{api.open_exam(sid)}", {"result": "pass"})
    assert api("PUT", f"students/{sid}", {"active": 0})[0] == 200
    assert api("PUT", f"students/{sid}", {"name": "New name"})[0] == 200
    s = api.find(sid)
    assert (s["name"], s["belt"], s["active"]) == ("New name", "Yellow", 0)
    assert api("PUT", f"students/{sid}", {"belt": "Pink"})[0] == api("PUT", f"students/{sid}", {"active": 5})[0] == 400


def test_attendance_overwrites_and_clears(api):
    sid = api.add()
    mark = {"student_id": sid, "date": m.today()}
    for status in ("present", "absent"):
        assert api("POST", "attendance", {**mark, "status": status})[0] == 200
    data = api("GET", f"attendance?date={m.today()}")[1]
    assert data == {"marks": [{"student_id": sid, "status": "absent"}], "month": [{"student_id": sid, "present": 0, "total": 1}]}
    api("POST", "attendance", {**mark, "status": None})
    assert api("GET", f"attendance?date={m.today()}")[1]["marks"] == []
    assert api("POST", "attendance", {**mark, "date": "2999-01-01", "status": "present"})[0] == 400


def test_a_student_who_left_owes_nothing(api):
    sid = api.add()
    api("PUT", f"students/{sid}", {**PERSON, "active": 0})
    assert (api.find(sid)["active"], api.find(sid)["unpaid"]) == (0, [])


@pytest.mark.parametrize("bad", [{"name": " "}, {"name": None}, {"dob": "2015-02-30"}, {"dob": "20150203"}, {"dob": "2999-01-01"},
                                 {"gender": "x"}, {"belt": "Pink"}, {"belt": []}, {"fees_from": "2026-13"}])
def test_bad_students_are_rejected(api, bad):
    assert api("POST", "students", {**PERSON, **bad})[0] == 400


@pytest.mark.parametrize("bad", [{"amount": -5}, {"amount": 0.001}, {"amount": float("nan")}, {"amount": True}, {"student_id": "1"}])
def test_bad_payments_are_rejected(api, bad):
    assert api("POST", "payments", {"student_id": api.add(), "month": MONTH, "amount": 5, **bad})[0] == 400


def test_one_company_cannot_see_or_change_another(engine, api):
    other, sid = Api(engine, 2), api.add()
    api("POST", "payments", {"student_id": sid, "month": MONTH, "amount": 10})
    api("POST", "attendance", {"student_id": sid, "date": m.today(), "status": "present"})
    api("POST", "exams", {"student_id": sid, "date": m.today(), "to_belt": "Yellow"})
    exam, payment = api.open_exam(sid), api("GET", f"payments?month={MONTH}")[1]["paid"][0]["id"]

    assert other("GET", "students")[1] == other("GET", "exams")[1] == []
    assert other("GET", f"payments?month={MONTH}")[1] == {"paid": [], "last": []}
    assert other("GET", f"attendance?date={m.today()}")[1] == {"marks": [], "month": []}
    for method, path, body in [
            ("PUT", f"students/{sid}", {**PERSON, "active": 0, "company_id": 1}),
            ("POST", "attendance", {"student_id": sid, "date": m.today(), "status": "absent"}),
            ("POST", "payments", {"student_id": sid, "month": MONTH, "amount": 1}),
            ("DELETE", f"payments/{payment}", {}),
            ("POST", "exams", {"student_id": sid, "date": m.today(), "to_belt": "Yellow"}),
            ("PUT", f"exams/{exam}", {"result": "pass"})]:
        assert other(method, path, body)[0] == 404, (method, path)
    assert other("DELETE", f"exams/{exam}")[0] == 409
    assert (api.find(sid)["active"], api.find(sid)["belt"], api.open_exam(sid)) == (1, "White", exam)


def test_gate_prefix_and_no_cookies(engine):
    assert m.application.test_client().get("/").status_code == 500  # no portal
    assert Api(engine, None).http.get("/").status_code == 403
    http = Api(engine, 1).http
    page = http.get("/", environ_overrides={"SCRIPT_NAME": "/academy-management-website"})
    assert b'<base href="/academy-management-website/">' in page.data
    assert "Set-Cookie" not in page.headers
    assert http.post("/api/students", data=PERSON).status_code == 415
    for name in ("app.js", "style.css", "belts.json"):
        assert http.get("/static/" + name).status_code == 200


def test_tables_compile_for_mariadb_and_carry_the_prefix():
    for t in m.define_tables(PREFIX).md.tables.values():
        assert t.name.startswith(PREFIX) and "company_id" in t.c
        assert "utf8mb4" in str(CreateTable(t).compile(dialect=mysql.dialect()))

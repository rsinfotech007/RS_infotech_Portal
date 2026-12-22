import base64
import os
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import mysql
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateColumn, CreateTable

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import academy_management_website_app as m

PREFIX = "academy_management_website_"
MONTH = m.today()[:7]
LAST_MONTH = f"{int(MONTH[:4]) - 1}-12" if MONTH[5:] == "01" else f"{MONTH[:5]}{int(MONTH[5:]) - 1:02}"
PERSON = {"name": "Test", "dob": "2012-02-29", "gender": "Female", "belt": "White", "fees_from": MONTH}

FEE = {"month": MONTH, "monthly_fee": 1500.5, "mode": "UPI", "paid_on": m.today()}
JPEG = b"\xff\xd8\xff" + b"x" * 50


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
    pay = {**FEE, "student_id": old}
    assert api("POST", "payments", pay)[0] == 200
    assert api("POST", "payments", pay)[0] == 409
    assert api.find(old)["unpaid"] == [LAST_MONTH]
    assert api("POST", "payments", {**pay, "student_id": fresh, "month": LAST_MONTH})[0] == 400
    data = api("GET", f"payments?month={MONTH}")[1]
    assert data["last"] == [{"student_id": old, "monthly_fee": 1500.5, "discount": 0}]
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
    assert [(x["student_id"], x["status"]) for x in data["marks"]] == [(sid, "absent")]
    assert data["month"] == [{"student_id": sid, "present": 0, "total": 1}]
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


@pytest.mark.parametrize("bad", [{"monthly_fee": -5}, {"monthly_fee": 0.001}, {"monthly_fee": float("nan")}, {"monthly_fee": True},
                                 {"student_id": "1"}, {"discount": 1501}, {"monthly_fee": 0, "admission_fee": 500}, {"mode": "Card"}, {"paid_on": "2999-01-01"}, {"admission_fee": None}])
def test_bad_payments_are_rejected(api, bad):
    assert api("POST", "payments", {**FEE, "student_id": api.add(), **bad})[0] == 400


def test_one_company_cannot_see_or_change_another(engine, api):
    api("POST", "lists", {"kind": "coach", "name": "Coach A"})
    other, sid = Api(engine, 2), api.add(coach="Coach A", photo=base64.b64encode(JPEG).decode())
    assert other("GET", f"students/{sid}")[0] == other("GET", f"students/{sid}/photo")[0] == 404
    assert other("GET", "lists")[1] == {"academy_name": "", "branch": [], "coach": []}
    assert other("DELETE", f"lists/{api('GET', 'lists')[1]['coach'][0]['id']}")[0] == 404
    assert other("POST", "students", {**PERSON, "coach": "Coach A"})[0] == 400
    api("POST", "payments", {**FEE, "student_id": sid})
    api("POST", "attendance", {"student_id": sid, "date": m.today(), "status": "present"})
    api("POST", "exams", {"student_id": sid, "date": m.today(), "to_belt": "Yellow"})
    exam, payment = api.open_exam(sid), api("GET", f"payments?month={MONTH}")[1]["paid"][0]["id"]

    assert other("GET", "students")[1] == other("GET", "exams")[1] == []
    assert other("GET", f"payments?month={MONTH}")[1] == {"paid": [], "last": []}
    assert other("GET", f"attendance?date={m.today()}")[1] == {"marks": [], "month": []}
    for method, path, body in [
            ("PUT", f"students/{sid}", {**PERSON, "active": 0, "company_id": 1}),
            ("POST", "attendance", {"student_id": sid, "date": m.today(), "status": "absent"}),
            ("POST", "payments", {**FEE, "student_id": sid}),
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
    t = m.define_tables(PREFIX)
    assert "MEDIUMBLOB" in str(CreateTable(t.photos).compile(dialect=mysql.dialect())) or "BLOB(16000000)" in str(
        CreateTable(t.photos).compile(dialect=mysql.dialect()))
    assert str(CreateColumn(t.students.c.city).compile(dialect=mysql.dialect())) == "city VARCHAR(60) NOT NULL DEFAULT ''"


DETAILS = {"blood_group": "O+", "school": "City School", "class_name": "7", "address": "12 Main Road", "city": "Mumbai",
           "pin_code": "400001", "father_name": "F", "mother_name": "M", "guardian_name": "G", "mobile": "+91 98765 43210",
           "alt_mobile": "09876543211", "email": "a@example.com", "emergency_name": "E", "emergency_mobile": "9876543212", "academy_name": "Tigers", "branch": "Main",
           "joined_on": "2026-01-05", "batch": "Morning", "level": "Beginner", "previous_experience": "Yes",
           "previous_academy": "Old", "coach": "Ravi"}


def test_all_details_and_the_photo_are_saved(api):
    api("POST", "lists", {"kind": "branch", "name": "Main"})
    api("POST", "lists", {"kind": "coach", "name": "Ravi"})
    assert api("POST", "lists", {"kind": "coach", "name": "Ravi"})[0] == 409
    sid = api.add(**DETAILS, photo=base64.b64encode(JPEG).decode())
    s = api("GET", f"students/{sid}")[1]
    want = {**DETAILS, "mobile": "9876543210", "alt_mobile": "9876543211", "registered_on": m.today(), "student_no": 1, "has_photo": True}
    assert {k: s[k] for k in want} == want
    assert api.http.get(f"/api/students/{sid}/photo").data == JPEG
    assert api("GET", "lists")[1]["academy_name"] == "Tigers"
    # a coach removed from the list stays with the students who have them, but cannot be chosen anew
    api("DELETE", f"lists/{api('GET', 'lists')[1]['coach'][0]['id']}")
    assert api("PUT", f"students/{sid}", {"city": "Pune"})[0] == 200
    assert api("POST", "students", {**PERSON, "coach": "Ravi"})[0] == 400


@pytest.mark.parametrize("bad", [{"pin_code": "12"}, {"mobile": "12345"}, {"emergency_mobile": "12345"}, {"email": "x"}, {"blood_group": "Z"}, {"batch": "Noon"},
                                 {"branch": "Nowhere"}, {"joined_on": "soon"}, {"school": 5}, {"photo": "!!"}, {"photo": 5},
                                 {"photo": base64.b64encode(b"<svg>").decode()}, {"photo": base64.b64encode(JPEG + b"x" * 300_000).decode()}])
def test_bad_details_are_rejected_and_nothing_is_saved(api, bad):
    assert api("POST", "students", {**PERSON, **bad})[0] == 400
    assert api("GET", "students")[1] == []


def test_total_is_worked_out_and_receipt_numbers_are_never_reused(engine, api):
    one, two = api.add(), api.add()
    api("POST", "payments", {**FEE, "student_id": one, "admission_fee": 500, "discount": 100.25, "amount": 1})
    p = api("GET", f"payments?month={MONTH}")[1]["paid"][0]
    assert (p["amount"], p["mode"], p["receipt_no"]) == (1900.25, "UPI", 1)
    api("DELETE", f"payments/{p['id']}")
    api("POST", "payments", {**FEE, "student_id": two})
    assert api("GET", f"payments?month={MONTH}")[1]["paid"][0]["receipt_no"] == 2
    other = Api(engine, 2)
    assert other.find(other.add())["student_no"] == 1


def test_leave_remarks_and_check_in_time(api):
    api("POST", "lists", {"kind": "branch", "name": "Main"})
    sid = api.add(branch="Main", batch="Evening")
    mark = {"student_id": sid, "date": m.today()}
    first = api("POST", "attendance", {**mark, "status": "present"})[1]
    assert len(first["check_in"]) == 5 and (first["branch"], first["batch"]) == ("Main", "Evening")
    noted = api("POST", "attendance", {**mark, "status": "present", "remarks": "Late"})[1]
    assert (noted["check_in"], noted["remarks"]) == (first["check_in"], "Late")
    api("PUT", f"students/{sid}", {"batch": "Morning"})
    leave = api("POST", "attendance", {**mark, "status": "leave"})[1]
    assert (leave["status"], leave["check_in"], leave["remarks"], leave["batch"]) == ("leave", "", "Late", "Evening")
    # a remark typed on a page opened earlier keeps the newer status
    assert api("POST", "attendance", {**mark, "remarks": "Fever"})[1]["status"] == "leave"
    assert api("POST", "attendance", {**mark, "date": "2026-01-02", "remarks": "x"})[0] == 400
    assert api("POST", "attendance", {**mark, "date": "2026-01-01", "status": "present"})[1]["check_in"] == ""


def test_the_first_versions_data_is_upgraded_in_place(engine):
    with engine.begin() as c:
        for sql in (
                "students (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, name VARCHAR(100) NOT NULL, dob VARCHAR(10) NOT NULL, "
                "gender VARCHAR(10) NOT NULL, belt VARCHAR(30) NOT NULL, fees_from VARCHAR(7) NOT NULL, active INTEGER NOT NULL)",
                "payments (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, student_id INTEGER NOT NULL, month VARCHAR(7) NOT NULL, "
                "amount NUMERIC(10,2) NOT NULL, paid_on VARCHAR(10) NOT NULL, UNIQUE (student_id, month))",
                "attendance (company_id INTEGER NOT NULL, student_id INTEGER NOT NULL, date VARCHAR(10) NOT NULL, "
                "status VARCHAR(10) NOT NULL, PRIMARY KEY (student_id, date))"):
            c.execute(text(f"CREATE TABLE {PREFIX}{sql}"))
        for i, company in ((1, 1), (2, 2), (3, 1)):
            c.execute(text(f"INSERT INTO {PREFIX}students VALUES ({i}, {company}, 'S{i}', '2012-02-29', 'Male', 'Red', '{MONTH}', 1)"))
        c.execute(text(f"INSERT INTO {PREFIX}payments VALUES (1, 1, 1, '{MONTH}', 900, '{MONTH}-01')"))
        c.execute(text(f"INSERT INTO {PREFIX}attendance VALUES (1, 1, '{m.today()}', 'present')"))
    for _ in range(2):  # a restart must change nothing
        m._tables.clear()
        api = Api(engine, 1)
        assert [(s["name"], s["student_no"], s["belt"]) for s in api("GET", "students")[1]] == [("S1", 1, "Red"), ("S3", 2, "Red")]
        p = api("GET", f"payments?month={MONTH}")[1]["paid"][0]
        assert (p["amount"], p["monthly_fee"], p["discount"], p["receipt_no"]) == (900, 900, 0, 1)
        assert api("GET", f"attendance?date={m.today()}")[1]["marks"][0]["remarks"] == ""
    assert api("PUT", "students/1", {"active": 0})[0] == 200
    assert api.find(api.add())["student_no"] == 3

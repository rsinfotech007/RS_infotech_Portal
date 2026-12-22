"""Taekwondo academy management, mounted inside the RS Infotech portal (entry point, see portal-app.json).

The portal owns login and access. It passes the signed-in user, the shared engine and the table prefix in
the WSGI environ. Every query here is filtered by portal.user's company_id.
"""
import base64
import binascii
import json
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from flask import Flask, Response, g, jsonify, request
from markupsafe import escape
from sqlalchemy import (Column, ForeignKey, Integer, LargeBinary, MetaData, Numeric, String, Table, UniqueConstraint, case,
                        delete, func, insert, inspect, select, text, update)
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.schema import CreateColumn

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "static", "belts.json"), encoding="utf-8") as f:
    BELTS = [b["name"] for b in json.load(f)]
GENDERS = ["Female", "Male", "Other"]
# Optional student details: key -> (label, longest value). The key is also the column name.
DETAILS = {
    "blood_group": ("blood group", 5), "school": ("school name", 120), "class_name": ("class / standard", 30),
    "address": ("address", 250), "city": ("city", 60), "pin_code": ("pin code", 6),
    "father_name": ("father name", 100), "mother_name": ("mother name", 100), "guardian_name": ("guardian name", 100),
    "mobile": ("mobile number", 10), "alt_mobile": ("alternate mobile", 10), "email": ("email ID", 120),
    "emergency_name": ("emergency contact name", 100), "emergency_mobile": ("emergency contact number", 10),
    "academy_name": ("academy name", 120), "branch": ("training branch", 80), "joined_on": ("joining date", 10),
    "batch": ("batch timing", 10), "level": ("training level", 15), "previous_experience": ("previous experience", 3),
    "previous_academy": ("previous academy", 120), "coach": ("coach", 80)}
CHOICES = {"blood_group": ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"], "batch": ["Morning", "Evening"],
           "level": ["Beginner", "Intermediate", "Advanced"], "previous_experience": ["Yes", "No"]}
LISTS = ("branch", "coach")  # dropdowns each academy fills in itself
PAYMENT_MODES = ["Cash", "UPI", "Bank"]
PHOTO_MAX = 300_000
IST = timezone(timedelta(hours=5, minutes=30))  # the host clock may be UTC, the academies are in India

app = application = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500_000  # one student with a photo
NO_COMPANY = ('<!doctype html><meta charset="utf-8"><title>Academy Management</title>'
              '<p>Academy Management is available to client company accounts only.</p><p><a href="/apps">Back to my apps</a></p>')


class ApiError(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status


def need(ok, message, status=400):
    if not ok:
        raise ApiError(message, status)


# ---------- tables ----------

_tables, _lock = {}, threading.Lock()


def define_tables(prefix):
    md, utf8 = MetaData(), {"mysql_charset": "utf8mb4", "mariadb_charset": "utf8mb4"}

    def company():
        return Column("company_id", Integer, nullable=False, index=True)

    def words(name, longest):  # the default keeps rows saved before the column existed valid
        return Column(name, String(longest), nullable=False, server_default="")

    def student_id(**kw):
        return Column("student_id", Integer, ForeignKey(prefix + "students.id"), nullable=False, **kw)
    return SimpleNamespace(
        md=md,
        students=Table(prefix + "students", md, Column("id", Integer, primary_key=True), company(),
                       Column("name", String(100), nullable=False), Column("dob", String(10), nullable=False),
                       Column("gender", String(10), nullable=False), Column("belt", String(30), nullable=False),
                       Column("fees_from", String(7), nullable=False),
                       Column("active", Integer, nullable=False, default=1), Column("student_no", Integer),
                       words("registered_on", 10), *[words(k, n) for k, (_, n) in DETAILS.items()], **utf8),
        photos=Table(prefix + "photos", md, company(), student_id(primary_key=True),
                     Column("data", LargeBinary(16_000_000), nullable=False), **utf8),  # the length makes it MEDIUMBLOB
        lists=Table(prefix + "lists", md, Column("id", Integer, primary_key=True), company(),
                    Column("kind", String(10), nullable=False), Column("name", String(80), nullable=False),
                    UniqueConstraint("company_id", "kind", "name"), **utf8),
        counters=Table(prefix + "counters", md, Column("company_id", Integer, primary_key=True),
                       Column("kind", String(10), primary_key=True), Column("last", Integer, nullable=False), **utf8),
        payments=Table(prefix + "payments", md, Column("id", Integer, primary_key=True), company(), student_id(),
                       Column("month", String(7), nullable=False), Column("amount", Numeric(10, 2), nullable=False),
                       Column("paid_on", String(10), nullable=False),
                       Column("admission_fee", Numeric(10, 2), nullable=False, server_default="0"),
                       Column("monthly_fee", Numeric(10, 2)),
                       Column("discount", Numeric(10, 2), nullable=False, server_default="0"),
                       words("mode", 10), Column("receipt_no", Integer), UniqueConstraint("student_id", "month"), **utf8),
        attendance=Table(prefix + "attendance", md, company(), student_id(primary_key=True),
                         Column("date", String(10), primary_key=True), Column("status", String(10), nullable=False),
                         words("branch", 80), words("batch", 10), words("coach", 80), words("check_in", 5),
                         words("remarks", 200), **utf8),
        exams=Table(prefix + "exams", md, Column("id", Integer, primary_key=True), company(), student_id(),
                    Column("date", String(10), nullable=False), Column("from_belt", String(30), nullable=False),
                    Column("to_belt", String(30), nullable=False), Column("result", String(10)), **utf8))


def next_no(c, t, company_id, kind):
    """The company's next student or receipt number. Numbers are never reused, even after a payment is undone."""
    n = t.counters
    mine = (n.c.company_id == company_id, n.c.kind == kind)
    last = c.execute(select(n.c.last).where(*mine).with_for_update()).scalar()
    if last is None:
        c.execute(insert(n).values(company_id=company_id, kind=kind, last=1))
        return 1
    c.execute(update(n).where(*mine).values(last=last + 1))
    return last + 1


def upgrade(engine, t):
    """Create what is missing. create_all skips tables that exist, so their new columns are added here."""
    t.md.create_all(engine)
    for table in t.md.sorted_tables:
        have = {col["name"] for col in inspect(engine).get_columns(table.name)}
        for col in table.c:
            if col.name in have:
                continue
            try:
                with engine.begin() as c:
                    c.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {CreateColumn(col).compile(dialect=engine.dialect)}"))
            except DBAPIError:  # another process may have added it a moment ago
                if col.name not in {x["name"] for x in inspect(engine).get_columns(table.name)}:
                    raise
    s, p = t.students, t.payments
    with engine.begin() as c:  # complete rows saved by the first version
        c.execute(update(p).where(p.c.monthly_fee.is_(None)).values(monthly_fee=p.c.amount))
        for table, col, kind in ((s, s.c.student_no, "student"), (p, p.c.receipt_no, "receipt")):
            for row in c.execute(select(table.c.id, table.c.company_id).where(col.is_(None)).order_by(table.c.id).with_for_update()).all():
                c.execute(update(table).where(table.c.id == row.id).values({col: next_no(c, t, row.company_id, kind)}))


def tables(engine, prefix):
    with _lock:
        if (engine, prefix) not in _tables:
            t = define_tables(prefix)
            upgrade(engine, t)
            _tables[(engine, prefix)] = t
        return _tables[(engine, prefix)]


# ---------- portal gate ----------

@app.before_request
def portal_gate():
    user = request.environ.get("portal.user")
    if not user:
        return "This app only runs inside the portal.", 500
    if user.get("company_id") is None:
        return NO_COMPANY, 403
    # A cross-site page cannot send JSON without a preflight, which is never granted (CSRF second layer).
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.is_json:
        return jsonify(error="Send JSON."), 415
    g.cid, g.engine = user["company_id"], request.environ["portal.engine"]
    g.t = tables(g.engine, request.environ["portal.db_prefix"])


@app.after_request
def no_store(resp):
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(ApiError)
def api_error(e):
    return jsonify(error=e.message), e.status


# ---------- helpers ----------

def today():
    return datetime.now(IST).date().isoformat()


def is_date(s):
    if not isinstance(s, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s):
        return False
    try:
        return bool(date.fromisoformat(s))
    except ValueError:
        return False


def is_month(s):
    return isinstance(s, str) and is_date(s + "-01")


def age_on(dob, day):
    return int(day[:4]) - int(dob[:4]) - (day[5:] < dob[5:])


def months_between(first, last):
    y, m, out = int(first[:4]), int(first[5:]), []
    while f"{y:04}-{m:02}" <= last:
        out.append(f"{y:04}-{m:02}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def rank(belt):
    return BELTS.index(belt) if belt in BELTS else -1


def body():
    data = request.get_json(silent=True)
    need(isinstance(data, dict), "Invalid JSON.")
    return data


def one(c, table, row_id, message, lock=False):
    """A row of this company or 404. lock=True holds it until the transaction ends."""
    q = select(table).where(table.c.id == row_id, table.c.company_id == g.cid)
    row = c.execute(q.with_for_update() if lock else q).first()
    need(row, message, 404)
    return row


def body_student(c, b):
    need(type(b.get("student_id")) is int, "Choose a student.")
    return one(c, g.t.students, b["student_id"], "Student not found.", lock=True)


def phone(v):
    digits = re.sub(r"[\s\-().]", "", v)
    digits = digits[3:] if digits.startswith("+91") else digits[1:] if digits.startswith("0") else digits
    need(re.fullmatch(r"[6-9][0-9]{9}", digits), "Enter 10-digit mobile numbers starting with 6, 7, 8 or 9.")
    return digits


def in_list(c, kind, name):
    n = g.t.lists
    return c.execute(select(n.c.id).where(n.c.company_id == g.cid, n.c.kind == kind, n.c.name == name)).first()


def detail_fields(c, b, before):
    out = {}
    for key, (label, longest) in DETAILS.items():
        v = b.get(key) or ""
        need(isinstance(v, str), f"Check the {label}.")
        v = " ".join(v.split())
        if v and key in ("mobile", "alt_mobile", "emergency_mobile"):
            v = phone(v)
        need(len(v) <= longest, f"The {label} can be at most {longest} characters.")
        need(not v or key not in CHOICES or v in CHOICES[key], f"Choose the {label} from the list.")
        # A name since removed from the list stays valid for the students who already have it.
        need(not v or key not in LISTS or v == before.get(key) or in_list(c, key, v), f"Choose the {label} from the list.")
        out[key] = v
    need(not out["pin_code"] or re.fullmatch(r"[1-9][0-9]{5}", out["pin_code"]), "Enter a 6-digit pin code.")
    need(not out["email"] or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", out["email"]), "Enter an email address like name@example.com.")
    need(not out["joined_on"] or is_date(out["joined_on"]), "Enter a valid joining date.")
    return out


def save_photo(c, sid, b):
    if b.get("photo") is None:
        return
    try:
        data = base64.b64decode(b["photo"], validate=True)
    except (TypeError, ValueError, binascii.Error):
        data = b""
    need(data.startswith(b"\xff\xd8\xff") and len(data) <= PHOTO_MAX, "That photo could not be used. Choose another picture.")
    ph = g.t.photos
    c.execute(delete(ph).where(ph.c.company_id == g.cid, ph.c.student_id == sid))
    c.execute(insert(ph).values(company_id=g.cid, student_id=sid, data=data))


def student_fields(b):
    name = b["name"].strip() if isinstance(b.get("name"), str) else ""
    need(0 < len(name) <= 100, "Enter a name of up to 100 characters.")
    need(is_date(b.get("dob")), "Enter a valid date of birth.")
    need(2 <= age_on(b["dob"], today()) <= 100, "Check the date of birth: age must be between 2 and 100.")
    need(b.get("gender") in GENDERS, "Choose a gender.")
    need(b.get("belt") in BELTS, "Choose a belt.")
    need(is_month(b.get("fees_from")) and b["fees_from"] >= "2000-01", "Enter the month fees start from, like 2026-04.")
    return {"name": name, "dob": b["dob"], "gender": b["gender"], "belt": b["belt"], "fees_from": b["fees_from"]}


# ---------- page ----------

@app.get("/")
def index():
    # The portal serves the address with and without its last slash, so pin the base for relative URLs.
    with open(os.path.join(HERE, "index.html"), encoding="utf-8") as f:
        return f.read().replace("<head>", f'<head><base href="{escape(request.script_root)}/">', 1)


# ---------- students ----------

# What the lists need; the rest of a student's details are sent only when that student is opened.
SUMMARY = ("id", "student_no", "name", "dob", "gender", "belt", "fees_from", "active", "branch", "batch", "coach", "mobile")


@app.get("/api/students")
def list_students():
    s, p, day = g.t.students, g.t.payments, today()
    with g.engine.connect() as c:
        rows = c.execute(select(*[s.c[k] for k in SUMMARY]).where(s.c.company_id == g.cid)).mappings().all()
        paid = set(map(tuple, c.execute(select(p.c.student_id, p.c.month).where(p.c.company_id == g.cid))))
    # Students who left are not chased for fees.
    return jsonify([dict(r, age=age_on(r["dob"], day), unpaid=[m for m in months_between(r["fees_from"], day[:7])
                                                               if r["active"] and (r["id"], m) not in paid])
                    for r in sorted(rows, key=lambda r: r["name"].casefold())])


@app.get("/api/students/<int:row_id>")
def get_student(row_id):
    ph = g.t.photos
    with g.engine.connect() as c:
        s = one(c, g.t.students, row_id, "Student not found.")
        photo = c.execute(select(ph.c.student_id).where(ph.c.company_id == g.cid, ph.c.student_id == row_id)).first()
    return jsonify(dict(s._mapping, age=age_on(s.dob, today()), has_photo=bool(photo)))


@app.get("/api/students/<int:row_id>/photo")
def get_photo(row_id):
    ph = g.t.photos
    with g.engine.connect() as c:
        data = c.execute(select(ph.c.data).where(ph.c.company_id == g.cid, ph.c.student_id == row_id)).scalar()
    need(data, "This student has no photo.", 404)
    return Response(bytes(data), mimetype="image/jpeg")


@app.post("/api/students")
def add_student():
    b = body()
    values = student_fields(b)
    with g.engine.begin() as c:
        values.update(detail_fields(c, b, {}), registered_on=today(), student_no=next_no(c, g.t, g.cid, "student"))
        new = c.execute(insert(g.t.students).values(company_id=g.cid, **values)).inserted_primary_key[0]
        save_photo(c, new, b)
    return jsonify(id=new)


@app.put("/api/students/<int:row_id>")
def edit_student(row_id):
    b, s = body(), g.t.students
    with g.engine.begin() as c:
        # Only the fields sent are changed, so a page opened earlier cannot undo a promotion.
        before = one(c, s, row_id, "Student not found.", lock=True)._mapping
        b = {**before, **b}
        need(b["active"] in (0, 1), "Active must be 0 or 1.")
        values = {**student_fields(b), **detail_fields(c, b, before)}
        c.execute(update(s).where(s.c.id == row_id, s.c.company_id == g.cid).values(active=int(b["active"]), **values))
        save_photo(c, row_id, b)
    return jsonify(ok=True)


# ---------- branches and coaches ----------

@app.get("/api/lists")
def get_lists():
    n, s = g.t.lists, g.t.students
    with g.engine.connect() as c:
        rows = c.execute(select(n.c.id, n.c.kind, n.c.name).where(n.c.company_id == g.cid).order_by(n.c.name)).all()
        academy = c.execute(select(s.c.academy_name).where(s.c.company_id == g.cid, s.c.academy_name != "")
                            .order_by(s.c.id.desc()).limit(1)).scalar()
    return jsonify(academy_name=academy or "", **{k: [{"id": r.id, "name": r.name} for r in rows if r.kind == k] for k in LISTS})


@app.post("/api/lists")
def add_to_list():
    b = body()
    name = " ".join(b["name"].split()) if isinstance(b.get("name"), str) else ""
    need(b.get("kind") in LISTS and 0 < len(name) <= 80, "Enter a name of up to 80 characters.")
    try:
        with g.engine.begin() as c:
            c.execute(insert(g.t.lists).values(company_id=g.cid, kind=b["kind"], name=name))
    except IntegrityError:
        raise ApiError(f"{name} is already in the list.", 409) from None
    return jsonify(ok=True)


@app.delete("/api/lists/<int:row_id>")
def remove_from_list(row_id):
    n = g.t.lists
    with g.engine.begin() as c:
        need(c.execute(delete(n).where(n.c.id == row_id, n.c.company_id == g.cid)).rowcount, "Not found.", 404)
    return jsonify(ok=True)


# ---------- attendance ----------

@app.get("/api/attendance")
def list_attendance():
    a, day = g.t.attendance, request.args.get("date")
    need(is_date(day), "Choose a valid date.")
    with g.engine.connect() as c:
        marks = c.execute(select(a).where(a.c.company_id == g.cid, a.c.date == day)).mappings().all()
        month = c.execute(select(a.c.student_id, func.sum(case((a.c.status == "present", 1), else_=0)), func.count())
                          .where(a.c.company_id == g.cid, a.c.date.like(day[:7] + "-%")).group_by(a.c.student_id)).all()
    return jsonify(marks=[dict(r) for r in marks],
                   month=[{"student_id": i, "present": int(n), "total": total} for i, n, total in month])


@app.post("/api/attendance")
def mark_attendance():
    b, a = body(), g.t.attendance
    day, status = b.get("date"), b.get("status")
    need(is_date(day) and day <= today(), "Attendance can only be marked for today or earlier.")
    need(status in ("present", "absent", "leave", None), "Choose present, absent or leave.")
    need(isinstance(b.get("remarks", ""), str) and len(b.get("remarks", "")) <= 200, "Remarks can be at most 200 characters.")
    with g.engine.begin() as c:
        s = body_student(c, b)  # the lock stops two marks being saved at once
        mine = (a.c.company_id == g.cid, a.c.student_id == s.id, a.c.date == day)
        old = c.execute(select(a).where(*mine)).first()
        if "status" not in b:  # only the remarks changed
            need(old, "Mark the attendance before adding remarks.")
            status = old.status
        if status is None:
            c.execute(delete(a).where(*mine))
            return jsonify(ok=True)
        # The time is only known when the student is marked on the day itself.
        now = datetime.now(IST).strftime("%H:%M") if day == today() else ""
        values = {"status": status, "remarks": b.get("remarks", old.remarks if old else "").strip(),
                  "check_in": old.check_in if old and old.status == status else now if status == "present" else ""}
        if old:
            c.execute(update(a).where(*mine).values(**values))
        else:  # copied, so moving a student to another branch later does not rewrite this record
            c.execute(insert(a).values(company_id=g.cid, student_id=s.id, date=day, branch=s.branch, batch=s.batch, coach=s.coach, **values))
        return jsonify(dict(c.execute(select(a).where(*mine)).mappings().one()))


# ---------- fees ----------

@app.get("/api/payments")
def list_payments():
    p, month = g.t.payments, request.args.get("month")
    need(is_month(month), "Choose a valid month.")
    newest = select(func.max(p.c.id)).where(p.c.company_id == g.cid).group_by(p.c.student_id)
    with g.engine.connect() as c:
        paid = c.execute(select(p).where(p.c.company_id == g.cid, p.c.month == month)).mappings().all()
        last = c.execute(select(p.c.student_id, p.c.monthly_fee, p.c.discount).where(p.c.company_id == g.cid, p.c.id.in_(newest))
                         .order_by(p.c.id.desc())).mappings().all()
    return jsonify({k: [{key: float(v) if isinstance(v, Decimal) else v for key, v in r.items()} for r in rows]
                    for k, rows in (("paid", paid), ("last", last))})


def amount(b, key, label):
    v = b.get(key, 0)
    need(type(v) in (int, float) and 0 <= v < 1e7, f"Enter the {label} as a number, zero or more.")
    return Decimal(str(round(v, 2)))


@app.post("/api/payments")
def add_payment():
    b = body()
    month, mode, paid_on = b.get("month"), b.get("mode"), b.get("paid_on")
    admission, monthly = amount(b, "admission_fee", "admission fee"), amount(b, "monthly_fee", "monthly training fee")
    discount = amount(b, "discount", "discount")
    need(monthly > 0, "Enter the monthly training fee. An admission fee is recorded together with a month's fee.")
    need(discount <= admission + monthly, "The discount is more than the fees.")
    need(mode in PAYMENT_MODES, "Choose the payment mode.")
    need(is_date(paid_on) and paid_on <= today(), "The payment date must be today or earlier.")
    try:
        with g.engine.begin() as c:
            s = body_student(c, b)
            need(is_month(month) and month >= s.fees_from, "No fee is due from this student for that month.")
            c.execute(insert(g.t.payments).values(
                company_id=g.cid, student_id=s.id, month=month, admission_fee=admission, monthly_fee=monthly, discount=discount,
                amount=admission + monthly - discount, mode=mode, paid_on=paid_on, receipt_no=next_no(c, g.t, g.cid, "receipt")))
    except IntegrityError:
        raise ApiError("This month is already paid.", 409) from None
    return jsonify(ok=True)


@app.delete("/api/payments/<int:row_id>")
def undo_payment(row_id):
    p = g.t.payments
    with g.engine.begin() as c:
        need(c.execute(delete(p).where(p.c.id == row_id, p.c.company_id == g.cid)).rowcount, "Payment not found.", 404)
    return jsonify(ok=True)


# ---------- exams ----------

@app.get("/api/exams")
def list_exams():
    e, s = g.t.exams, g.t.students
    with g.engine.connect() as c:
        rows = c.execute(select(e, s.c.name, s.c.active).join(s, s.c.id == e.c.student_id)
                         .where(e.c.company_id == g.cid, s.c.company_id == g.cid).order_by(e.c.date, s.c.name)).mappings().all()
    return jsonify([dict(r) for r in rows])


@app.post("/api/exams")
def schedule_exam():
    b, e = body(), g.t.exams
    need(is_date(b.get("date")), "Choose a valid exam date.")
    with g.engine.begin() as c:
        s = body_student(c, b)  # the lock stops two exams being scheduled at once
        need(rank(b.get("to_belt")) > rank(s.belt), "The exam must be for a higher belt than the current one.")
        waiting = c.execute(select(e.c.id).where(e.c.company_id == g.cid, e.c.student_id == s.id, e.c.result.is_(None))).first()
        need(not waiting, "This student already has an exam waiting. Record or cancel it first.", 409)
        c.execute(insert(e).values(company_id=g.cid, student_id=s.id, date=b["date"], from_belt=s.belt, to_belt=b["to_belt"]))
    return jsonify(ok=True)


@app.put("/api/exams/<int:row_id>")
def record_result(row_id):
    result, e, st = body().get("result"), g.t.exams, g.t.students
    need(result in ("pass", "fail"), "Choose pass or fail.")
    with g.engine.begin() as c:
        exam = one(c, e, row_id, "Exam not found.", lock=True)
        need(not exam.result, "This exam already has a result.", 409)
        need(exam.date <= today(), "This exam has not taken place yet.")
        s = one(c, st, exam.student_id, "Student not found.", lock=True)  # the belt may have been edited meanwhile
        need(result == "fail" or rank(exam.to_belt) > rank(s.belt),
             "This student already holds that belt or a higher one. Cancel this exam and schedule a new one.", 409)
        c.execute(update(e).where(e.c.id == row_id, e.c.company_id == g.cid).values(result=result, from_belt=s.belt))
        if result == "pass":
            c.execute(update(st).where(st.c.id == s.id, st.c.company_id == g.cid).values(belt=exam.to_belt))
    return jsonify(ok=True)


@app.delete("/api/exams/<int:row_id>")
def cancel_exam(row_id):
    e = g.t.exams
    with g.engine.begin() as c:
        gone = c.execute(delete(e).where(e.c.id == row_id, e.c.company_id == g.cid, e.c.result.is_(None))).rowcount
        need(gone, "Only an exam without a result can be cancelled.", 409)
    return jsonify(ok=True)

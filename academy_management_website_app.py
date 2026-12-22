"""Taekwondo academy management, mounted inside the RS Infotech portal (entry point, see portal-app.json).

The portal owns login and access. It passes the signed-in user, the shared engine and the table prefix in
the WSGI environ. Every query here is filtered by portal.user's company_id.
"""
import json
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from flask import Flask, g, jsonify, request
from markupsafe import escape
from sqlalchemy import (Column, ForeignKey, Integer, MetaData, Numeric, String, Table, UniqueConstraint, case, delete,
                        func, insert, select, update)
from sqlalchemy.exc import IntegrityError

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "static", "belts.json"), encoding="utf-8") as f:
    BELTS = [b["name"] for b in json.load(f)]
GENDERS = ["Female", "Male", "Other"]
IST = timezone(timedelta(hours=5, minutes=30))  # the host clock may be UTC, the academies are in India

app = application = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100_000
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

    def student_id(**kw):
        return Column("student_id", Integer, ForeignKey(prefix + "students.id"), nullable=False, **kw)
    return SimpleNamespace(
        md=md,
        students=Table(prefix + "students", md, Column("id", Integer, primary_key=True), company(),
                       Column("name", String(100), nullable=False), Column("dob", String(10), nullable=False),
                       Column("gender", String(10), nullable=False), Column("belt", String(30), nullable=False),
                       Column("fees_from", String(7), nullable=False),
                       Column("active", Integer, nullable=False, default=1), **utf8),
        payments=Table(prefix + "payments", md, Column("id", Integer, primary_key=True), company(), student_id(),
                       Column("month", String(7), nullable=False), Column("amount", Numeric(10, 2), nullable=False),
                       Column("paid_on", String(10), nullable=False), UniqueConstraint("student_id", "month"), **utf8),
        attendance=Table(prefix + "attendance", md, company(), student_id(primary_key=True),
                         Column("date", String(10), primary_key=True), Column("status", String(10), nullable=False), **utf8),
        exams=Table(prefix + "exams", md, Column("id", Integer, primary_key=True), company(), student_id(),
                    Column("date", String(10), nullable=False), Column("from_belt", String(30), nullable=False),
                    Column("to_belt", String(30), nullable=False), Column("result", String(10)), **utf8))


def tables(engine, prefix):
    with _lock:
        if (engine, prefix) not in _tables:
            t = define_tables(prefix)
            t.md.create_all(engine)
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

@app.get("/api/students")
def list_students():
    s, p, day = g.t.students, g.t.payments, today()
    with g.engine.connect() as c:
        rows = c.execute(select(s).where(s.c.company_id == g.cid)).mappings().all()
        paid = set(map(tuple, c.execute(select(p.c.student_id, p.c.month).where(p.c.company_id == g.cid))))
    # Students who left are not chased for fees.
    return jsonify([dict(r, age=age_on(r["dob"], day), unpaid=[m for m in months_between(r["fees_from"], day[:7])
                                                               if r["active"] and (r["id"], m) not in paid])
                    for r in sorted(rows, key=lambda r: r["name"].casefold())])


@app.post("/api/students")
def add_student():
    values = student_fields(body())
    with g.engine.begin() as c:
        new = c.execute(insert(g.t.students).values(company_id=g.cid, **values)).inserted_primary_key[0]
    return jsonify(id=new)


@app.put("/api/students/<int:row_id>")
def edit_student(row_id):
    b, s = body(), g.t.students
    with g.engine.begin() as c:
        # Only the fields sent are changed, so a page opened earlier cannot undo a promotion.
        b = {**one(c, s, row_id, "Student not found.", lock=True)._mapping, **b}
        need(b["active"] in (0, 1), "Active must be 0 or 1.")
        values = student_fields(b)
        c.execute(update(s).where(s.c.id == row_id, s.c.company_id == g.cid).values(active=int(b["active"]), **values))
    return jsonify(ok=True)


# ---------- attendance ----------

@app.get("/api/attendance")
def list_attendance():
    a, day = g.t.attendance, request.args.get("date")
    need(is_date(day), "Choose a valid date.")
    with g.engine.connect() as c:
        marks = c.execute(select(a.c.student_id, a.c.status).where(a.c.company_id == g.cid, a.c.date == day)).all()
        month = c.execute(select(a.c.student_id, func.sum(case((a.c.status == "present", 1), else_=0)), func.count())
                          .where(a.c.company_id == g.cid, a.c.date.like(day[:7] + "-%")).group_by(a.c.student_id)).all()
    return jsonify(marks=[{"student_id": i, "status": st} for i, st in marks],
                   month=[{"student_id": i, "present": int(n), "total": total} for i, n, total in month])


@app.post("/api/attendance")
def mark_attendance():
    b, a = body(), g.t.attendance
    day, status = b.get("date"), b.get("status")
    need(is_date(day) and day <= today(), "Attendance can only be marked for today or earlier.")
    need(status in ("present", "absent", None), "Choose present or absent.")
    with g.engine.begin() as c:
        sid = body_student(c, b).id
        c.execute(delete(a).where(a.c.company_id == g.cid, a.c.student_id == sid, a.c.date == day))
        if status:
            c.execute(insert(a).values(company_id=g.cid, student_id=sid, date=day, status=status))
    return jsonify(ok=True)


# ---------- fees ----------

@app.get("/api/payments")
def list_payments():
    p, month = g.t.payments, request.args.get("month")
    need(is_month(month), "Choose a valid month.")
    newest = select(func.max(p.c.id)).where(p.c.company_id == g.cid).group_by(p.c.student_id)
    with g.engine.connect() as c:
        paid = c.execute(select(p).where(p.c.company_id == g.cid, p.c.month == month)).mappings().all()
        last = c.execute(select(p.c.student_id, p.c.amount).where(p.c.company_id == g.cid, p.c.id.in_(newest))
                         .order_by(p.c.id.desc())).mappings().all()
    return jsonify({k: [dict(r, amount=float(r["amount"])) for r in rows] for k, rows in (("paid", paid), ("last", last))})


@app.post("/api/payments")
def add_payment():
    b = body()
    month, amount = b.get("month"), b.get("amount")
    need(type(amount) in (int, float) and 0.01 <= amount < 1e7, "Enter an amount above zero.")
    try:
        with g.engine.begin() as c:
            s = body_student(c, b)
            need(is_month(month) and month >= s.fees_from, "No fee is due from this student for that month.")
            c.execute(insert(g.t.payments).values(company_id=g.cid, student_id=s.id, month=month,
                                                  amount=round(amount, 2), paid_on=today()))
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

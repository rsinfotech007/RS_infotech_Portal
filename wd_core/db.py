"""Tables on the portal's shared engine. Every table starts with PREFIX and carries company_id (the PORTAL
company, our paying client). client_company_id is the id of one of that client's companies, kept by the portal
(plain number: no table of ours holds them).
Types are MariaDB-safe: every String has a length. Corrections never store personal values."""
import json
import sys
import threading
import weakref
from datetime import datetime
from sqlalchemy import (BigInteger, Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, LargeBinary, Numeric, String,
                        Text, UniqueConstraint, func, inspect, text)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, declarative_base
from .employment import effective_remark

PREFIX = "worker_digitizer_"   # must equal db_prefix in portal-app.json
OPTS = {"mysql_charset": "utf8mb4", "mariadb_charset": "utf8mb4"}   # Hindi text, whatever the database default is

Base = declarative_base()


def _id():
    return Column(Integer, primary_key=True)


def _company():
    return Column(Integer, nullable=False, index=True)


def _worker(**kw):
    return Column(Integer, ForeignKey(PREFIX + "workers.id"), nullable=False, **kw)


class Worker(Base):
    __tablename__ = PREFIX + "workers"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    client_company_id = Column(Integer, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    consent = Column(Boolean, default=False)


class WorkerCode(Base):
    """A worker's permanent code, e.g. ABCD-03: the company's first four letters and a running number.
    Kept in its own table so an installed database needs no change to the workers table."""
    __tablename__ = PREFIX + "worker_codes"
    __table_args__ = (UniqueConstraint("company_id", "prefix", "seq", name=PREFIX + "code"), OPTS)
    worker_id = Column(Integer, ForeignKey(PREFIX + "workers.id"), primary_key=True, autoincrement=False)
    company_id = _company()
    prefix = Column(String(8), nullable=False)
    seq = Column(Integer, nullable=False)


class Document(Base):
    """Only the worker's photo is kept (a small JPEG). Uploaded documents are never stored."""
    __tablename__ = PREFIX + "documents"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    worker_id = _worker(index=True)
    type = Column(String(20), nullable=False)
    data = Column(LargeBinary(16_000_000), nullable=False)   # the length makes it MEDIUMBLOB on MariaDB


class FieldValue(Base):
    __tablename__ = PREFIX + "field_values"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    worker_id = _worker(index=True)
    field = Column(String(40), nullable=False)
    value = Column(Text)
    source = Column(String(60))
    status = Column(String(24))
    confidence = Column(Float)


class Correction(Base):
    __tablename__ = PREFIX + "corrections"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    field = Column(String(40))
    source = Column(String(60))      # which source/engine produced the auto value
    confidence = Column(Float)
    was_changed = Column(Boolean)
    timestamp = Column(DateTime, default=datetime.utcnow)


class Attendance(Base):
    """One row per worker per day. day_type is NULL until someone overrides the default (Sunday = Holiday).
    Times are naive India time (see attendance.py)."""
    __tablename__ = PREFIX + "attendance"
    __table_args__ = (UniqueConstraint("worker_id", "day"), OPTS)   # a double tap can never make two rows
    id = _id()
    company_id = _company()
    worker_id = _worker(index=True)
    day = Column(Date)
    day_type = Column(String(10), nullable=True)
    in_time = Column(DateTime, nullable=True)
    out_time = Column(DateTime, nullable=True)
    shifts = Column(Integer, nullable=True)          # NULL means one shift
    in2_time = Column(DateTime, nullable=True)
    out2_time = Column(DateTime, nullable=True)


class PaySetting(Base):
    __tablename__ = PREFIX + "pay_settings"
    __table_args__ = OPTS
    worker_id = Column(Integer, ForeignKey(PREFIX + "workers.id"), primary_key=True, autoincrement=False)
    company_id = _company()
    hours_per_day = Column(Float, default=8.0)
    ot_multiplier = Column(Float, default=1.0)


class DictionaryWord(Base):
    """Designations, departments and education values a company asked the app to remember."""
    __tablename__ = PREFIX + "dictionary_words"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    list_name = Column(String(20), nullable=False)
    value = Column(String(80), nullable=False)


class Advance(Base):
    """Money a worker drew before pay day; taken back on the salary sheet."""
    __tablename__ = PREFIX + "advances"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    worker_id = _worker(index=True)
    amount = Column(Numeric(12, 2), nullable=False)
    mode = Column(String(30), nullable=False)
    paid_on = Column(Date, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(Integer)          # portal user id


class SalaryRun(Base):
    """One uploaded attendance sheet. Only what was in the sheet and who each row is; the sheets are worked out
    again on every download, so an advance entered late is picked up."""
    __tablename__ = PREFIX + "salary_runs"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    client_company_id = Column(Integer, nullable=False)
    month = Column(String(7), nullable=False)       # 2026-11
    adv_month = Column(String(7), nullable=False)   # advances paid in this month are deducted
    title = Column(String(120))
    created_at = Column(DateTime, default=datetime.utcnow)
    data = Column(LargeBinary(16_000_000), nullable=False)   # JSON rows


class DeletedWorker(Base):
    """A worker in the Bin: hidden everywhere, restorable, then removed for good (see purge_workers)."""
    __tablename__ = PREFIX + "deleted_workers"
    __table_args__ = OPTS
    worker_id = Column(Integer, ForeignKey(PREFIX + "workers.id"), primary_key=True, autoincrement=False)
    company_id = _company()
    deleted_at = Column(DateTime, nullable=False)   # India time, like the attendance taps
    deleted_by = Column(Integer)                    # portal user id


class RetiredCode(Base):
    """The code of a worker removed for good, so that it is never given to anyone else. Holds nothing personal."""
    __tablename__ = PREFIX + "retired_codes"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    prefix = Column(String(8), nullable=False)
    seq = Column(Integer, nullable=False)


class Invoice(Base):
    """A bill made to one of the client's companies. data keeps everything printed on it, so a reprint is the same
    bill even after the portal's details change."""
    __tablename__ = PREFIX + "invoices"
    __table_args__ = (UniqueConstraint("company_id", "number", name=PREFIX + "bill_no"), OPTS)
    id = _id()
    company_id = _company()
    number = Column(Integer, nullable=False)
    client_company_id = Column(Integer, nullable=False)
    dated = Column(Date, nullable=False)
    month = Column(String(7), nullable=False)
    total = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(Integer)
    data = Column(LargeBinary(16_000_000), nullable=False)


_ready = weakref.WeakSet()
_lock = threading.Lock()


# columns added after a table's first release: create_all never adds them to an existing table
NEW_COLUMNS = {
    Attendance.__tablename__: {"shifts": "INTEGER NULL", "in2_time": "DATETIME NULL", "out2_time": "DATETIME NULL"},
}


def _add_new_columns(engine):
    for table, columns in NEW_COLUMNS.items():
        have = {c["name"] for c in inspect(engine).get_columns(table)}
        for name, kind in columns.items():
            if name in have:
                continue
            try:
                with engine.begin() as c:
                    c.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {kind}"))
            except Exception:
                if name not in {c["name"] for c in inspect(engine).get_columns(table)}:
                    raise   # not just another process adding it at the same moment


def _drop_old_company_key(engine):
    """Tables made before companies moved to the portal still require client_company_id to exist in our old
    companies table, so saving a worker fails. Remove that one foreign key; no table or row is touched."""
    if engine.dialect.name not in ("mysql", "mariadb"):   # SQLite (development only) does not enforce it
        return
    table = Worker.__tablename__

    def old_keys():
        return [k for k in inspect(engine).get_foreign_keys(table) if k["constrained_columns"] == ["client_company_id"]]

    for key in old_keys():
        name = engine.dialect.identifier_preparer.quote(key["name"])
        try:
            with engine.begin() as c:
                c.execute(text(f"ALTER TABLE {table} DROP FOREIGN KEY {name}"))
        except Exception as e:   # log and carry on: every other page still works
            if old_keys():       # and not just another process removing it at the same moment
                print(f"worker-digitizer: could not remove the old company foreign key: {e}", file=sys.stderr)


def session(engine):
    """A new ORM session on the portal's engine; the tables are created on first use."""
    if engine not in _ready:
        with _lock:
            try:
                Base.metadata.create_all(engine)
            except Exception:
                Base.metadata.create_all(engine)   # another process created a table at the same moment
            _add_new_columns(engine)
            _drop_old_company_key(engine)
            _ready.add(engine)
    return Session(engine)


def code_prefix(name):
    return "".join(ch for ch in name if ch.isalpha())[:4].upper() or "WKR"


def assign_codes(s, company_id, company_name):
    """Give each saved worker that has no code the next number for its company, oldest first.
    company_name: id -> name, or None when the portal does not list it (that worker waits).
    Companies sharing the same four letters share one numbering, so a code is never used twice."""
    waiting = s.query(Worker.id, Worker.client_company_id) \
        .outerjoin(WorkerCode, WorkerCode.worker_id == Worker.id) \
        .filter(Worker.company_id == company_id, WorkerCode.worker_id.is_(None)).order_by(Worker.id).all()
    for worker_id, client_company_id in waiting:
        name = company_name(client_company_id)
        if not name:
            continue
        prefix = code_prefix(name)
        for _attempt in range(3):   # two saves at the same moment can pick the same number
            last = max(s.query(func.max(table.seq)).filter_by(company_id=company_id, prefix=prefix).scalar() or 0
                       for table in (WorkerCode, RetiredCode))
            s.add(WorkerCode(worker_id=worker_id, company_id=company_id, prefix=prefix, seq=last + 1))
            try:
                s.commit()
                break
            except IntegrityError:
                s.rollback()
                if s.get(WorkerCode, worker_id):
                    break


def purge_workers(s, company_id, worker_ids):
    """Remove these binned workers for good: every row about them, and their link from salary runs. Only workers
    that are in this company's Bin are touched. One commit."""
    ids = [i for i, in s.query(DeletedWorker.worker_id).filter(
        DeletedWorker.company_id == company_id, DeletedWorker.worker_id.in_(list(worker_ids)))]
    if not ids:
        return
    for c in s.query(WorkerCode).filter(WorkerCode.company_id == company_id, WorkerCode.worker_id.in_(ids)):
        s.add(RetiredCode(company_id=company_id, prefix=c.prefix, seq=c.seq))
    for table in (Document, FieldValue, Attendance, PaySetting, Advance, WorkerCode, DeletedWorker):
        s.query(table).filter(table.company_id == company_id, table.worker_id.in_(ids)).delete(synchronize_session=False)
    for run in s.query(SalaryRun).filter_by(company_id=company_id):
        data = json.loads(run.data.decode("utf-8"))
        linked = [r for r in data["rows"] if r.get("worker_id") in ids]
        for r in linked:
            r["worker_id"] = None
        if linked:
            run.data = json.dumps(data).encode("utf-8")
    s.query(Worker).filter(Worker.company_id == company_id, Worker.id.in_(ids)).delete(synchronize_session=False)
    s.commit()


def worker_records(s, company_id, today, worker_id=None, company_name=None, deleted=False):
    """This company's workers, newest first: [{id, client_company_id, company, values, status}].
    company_name: function id -> the name to show (the portal's list); a Remark past its end date reads Left.
    Workers in the Bin are left out; deleted=True returns only those."""
    binned = s.query(DeletedWorker.worker_id).filter(DeletedWorker.company_id == company_id)
    wq = s.query(Worker).filter_by(company_id=company_id)
    wq = wq.filter(Worker.id.in_(binned) if deleted else Worker.id.notin_(binned))
    fq = s.query(FieldValue).filter_by(company_id=company_id)
    if worker_id is not None:
        wq, fq = wq.filter_by(id=worker_id), fq.filter_by(worker_id=worker_id)
    values, status = {}, {}
    for fv in fq:
        values.setdefault(fv.worker_id, {})[fv.field] = fv.value or ""
        status.setdefault(fv.worker_id, {})[fv.field] = fv.status
    codes = {c.worker_id: f"{c.prefix}-{c.seq:02d}" for c in s.query(WorkerCode).filter_by(company_id=company_id)}
    out = []
    for w in wq.order_by(Worker.id.desc()):
        v = values.get(w.id, {})
        v["company"] = company_name(w.client_company_id) if company_name else ""
        v["remark"] = effective_remark(v.get("remark"), v.get("end_date"), today)
        out.append({"id": w.id, "client_company_id": w.client_company_id, "company": v["company"],
                    "values": v, "status": status.get(w.id, {}),
                    "code": codes.get(w.id, "-")})   # never the database row number
    return out

"""Tables on the portal's shared engine. Every table starts with PREFIX and carries company_id (the PORTAL
company, our paying client). client_company_id is a business that portal company added inside this app.
Types are MariaDB-safe: every String has a length. Corrections never store personal values."""
import threading
import weakref
from datetime import datetime
from sqlalchemy import (Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text,
                        UniqueConstraint, inspect, text)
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


class ClientCompany(Base):
    __tablename__ = PREFIX + "client_companies"
    __table_args__ = (UniqueConstraint("company_id", "name_key", name=PREFIX + "company_name"), OPTS)
    id = _id()
    company_id = _company()
    name = Column(String(80), nullable=False)
    name_key = Column(String(160), nullable=False)   # casefolded name: unique in any letter case on any database
    gst_number = Column(String(20), nullable=False, default="", server_default="")
    address_line1 = Column(String(120), nullable=False)
    address_line2 = Column(String(120), nullable=False, default="")
    city = Column(String(60), nullable=False)
    state = Column(String(80), nullable=False)
    country = Column(String(80), nullable=False, default="India")
    contact_person = Column(String(80), nullable=False)
    contact_phone = Column(String(20), nullable=False)
    email = Column(String(120), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class Worker(Base):
    __tablename__ = PREFIX + "workers"
    __table_args__ = OPTS
    id = _id()
    company_id = _company()
    client_company_id = Column(Integer, ForeignKey(PREFIX + "client_companies.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    consent = Column(Boolean, default=False)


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


_ready = weakref.WeakSet()
_lock = threading.Lock()


# columns added after a table's first release: create_all never adds them to an existing table
NEW_COLUMNS = {
    ClientCompany.__tablename__: {"gst_number": "VARCHAR(20) NOT NULL DEFAULT ''"},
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


def session(engine):
    """A new ORM session on the portal's engine; the tables are created on first use."""
    if engine not in _ready:
        with _lock:
            try:
                Base.metadata.create_all(engine)
            except Exception:
                Base.metadata.create_all(engine)   # another process created a table at the same moment
            _add_new_columns(engine)
            _ready.add(engine)
    return Session(engine)


def worker_records(s, company_id, today, worker_id=None):
    """This company's workers, newest first: [{id, client_company_id, company, values, status}].
    company is the client company's current name; a Remark past its end date reads Left."""
    wq = s.query(Worker).filter_by(company_id=company_id)
    fq = s.query(FieldValue).filter_by(company_id=company_id)
    if worker_id is not None:
        wq, fq = wq.filter_by(id=worker_id), fq.filter_by(worker_id=worker_id)
    names = dict(s.query(ClientCompany.id, ClientCompany.name).filter_by(company_id=company_id))
    values, status = {}, {}
    for fv in fq:
        values.setdefault(fv.worker_id, {})[fv.field] = fv.value or ""
        status.setdefault(fv.worker_id, {})[fv.field] = fv.status
    out = []
    for w in wq.order_by(Worker.id.desc()):
        v = values.get(w.id, {})
        v["company"] = names.get(w.client_company_id, "")
        v["remark"] = effective_remark(v.get("remark"), v.get("end_date"), today)
        out.append({"id": w.id, "client_company_id": w.client_company_id, "company": v["company"],
                    "values": v, "status": status.get(w.id, {})})
    return out

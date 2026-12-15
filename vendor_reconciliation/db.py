"""Storage: SQLAlchemy Core on the portal's shared engine.

One Store is built per request for ONE company; every query in it is filtered
by that company_id. Each reconciliation is one history row holding its summary,
its output rows (JSON) and its Excel report, so nothing is written to disk.
The newest HISTORY_LIMIT rows are kept per company.
"""
import json
import threading
import time

from sqlalchemy import (BigInteger, Column, Integer, LargeBinary, MetaData, String, Table, Text,
                        delete, insert, select)
from sqlalchemy.dialects.mysql import LONGBLOB, LONGTEXT

HISTORY_LIMIT = 25

_schemas = {}
_lock = threading.Lock()


def define_tables(prefix):
    md = MetaData()
    # MariaDB TEXT/BLOB stop at 64 KB; rows and reports are far larger
    big_text = Text().with_variant(LONGTEXT(), 'mysql', 'mariadb')
    big_bin = LargeBinary().with_variant(LONGBLOB(), 'mysql', 'mariadb')
    Table(prefix + 'history', md,
          Column('id', String(32), primary_key=True),
          Column('company_id', Integer, nullable=False, index=True),
          Column('created_at', BigInteger, nullable=False),  # epoch milliseconds
          Column('data', Text, nullable=False),
          Column('result_rows', big_text, nullable=False),
          Column('report', big_bin, nullable=False),
          mysql_charset='utf8mb4', mariadb_charset='utf8mb4')
    return md


class Store:
    def __init__(self, engine, prefix, company_id):
        with _lock:
            md = _schemas.get((engine, prefix))
            if md is None:
                md = define_tables(prefix)
                md.create_all(engine)
                _schemas[(engine, prefix)] = md
        self.engine = engine
        self.cid = company_id
        self.t = md.tables[prefix + 'history']

    def _one(self, token, *cols):
        t = self.t
        with self.engine.connect() as c:
            return c.execute(select(*cols).where(t.c.company_id == self.cid, t.c.id == token)).first()

    def list(self):
        t = self.t
        with self.engine.connect() as c:
            found = c.execute(select(t.c.id, t.c.data).where(t.c.company_id == self.cid)
                              .order_by(t.c.created_at.desc(), t.c.id)).all()
        return [dict(json.loads(r.data), id=r.id) for r in found]

    def add(self, token, record, rows, report):
        t = self.t
        with self.engine.begin() as c:
            c.execute(insert(t).values(id=token, company_id=self.cid, created_at=int(time.time() * 1000),
                                       data=json.dumps(record), result_rows=json.dumps(rows), report=report))
            ids = c.execute(select(t.c.id).where(t.c.company_id == self.cid)
                            .order_by(t.c.created_at.desc(), t.c.id)).scalars().all()
            if ids[HISTORY_LIMIT:]:
                c.execute(delete(t).where(t.c.company_id == self.cid, t.c.id.in_(ids[HISTORY_LIMIT:])))

    def record(self, token):
        r = self._one(token, self.t.c.data)
        return dict(json.loads(r.data), id=token) if r else None

    def rows(self, token):
        r = self._one(token, self.t.c.result_rows)
        return json.loads(r.result_rows) if r else None

    def report(self, token):
        r = self._one(token, self.t.c.report)
        return bytes(r.report) if r else None

    def delete(self, token):
        t = self.t
        with self.engine.begin() as c:
            return bool(c.execute(delete(t).where(t.c.company_id == self.cid, t.c.id == token)).rowcount)

    def clear(self):
        with self.engine.begin() as c:
            c.execute(delete(self.t).where(self.t.c.company_id == self.cid))

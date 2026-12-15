"""Storage: SQLAlchemy Core on the portal's shared engine.

One Store is built per request for ONE company; every query in it is filtered
by that company_id. Timestamps are epoch milliseconds (BigInteger). Snapshots
are capped at 4 and history entries at 40 per company.
"""
import json
import threading
import time

from sqlalchemy import (BigInteger, Column, Integer, MetaData, String, Table, Text,
                        delete, insert, select, update)
from sqlalchemy.dialects.mysql import LONGTEXT

MAX_SNAPSHOTS = 4
MAX_HISTORY = 40

_schemas = {}
_lock = threading.Lock()


def _now_ms():
    return int(time.time() * 1000)


def define_tables(prefix):
    md = MetaData()
    # MariaDB TEXT stops at 64 KB; a parsed workbook is far larger
    big = Text().with_variant(LONGTEXT(), 'mysql', 'mariadb')

    def table(name, *cols):
        return Table(prefix + name, md, *cols, mysql_charset='utf8mb4', mariadb_charset='utf8mb4')

    def rows(name, *cols):
        return table(name, Column('id', Integer, primary_key=True),
                     Column('company_id', Integer, nullable=False, index=True), *cols)

    table('datasets',
          Column('company_id', Integer, primary_key=True, autoincrement=False),
          Column('source', String(255)), Column('data', big, nullable=False),
          Column('updated_at', BigInteger, nullable=False))
    rows('records', Column('data', Text, nullable=False), Column('created_at', BigInteger, nullable=False))
    rows('snapshots', Column('label', String(255)), Column('data', big, nullable=False),
         Column('created_at', BigInteger, nullable=False))
    rows('history', Column('action', String(40), nullable=False), Column('detail', String(500)),
         Column('ts', BigInteger, nullable=False))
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
        self.datasets, self.records, self.snapshots, self.history = (
            md.tables[prefix + n] for n in ('datasets', 'records', 'snapshots', 'history'))

    def _all(self, query):
        with self.engine.connect() as c:
            return c.execute(query).all()

    def _mine(self, table):
        return table.c.company_id == self.cid

    def _cap(self, c, table, order_col, keep):
        ids = c.execute(select(table.c.id).where(self._mine(table))
                        .order_by(order_col.desc(), table.c.id.desc())).scalars().all()
        if ids[keep:]:
            c.execute(delete(table).where(self._mine(table), table.c.id.in_(ids[keep:])))

    # ---- dataset (one per company) ----

    def load_dataset(self):
        t = self.datasets
        found = self._all(select(t.c.source, t.c.data).where(self._mine(t)))
        if not found:
            return None
        ds = json.loads(found[0].data)
        ds['source'] = found[0].source
        return ds

    def save_dataset(self, ds):
        t = self.datasets
        values = {'source': (ds.get('source') or '')[:255], 'updated_at': _now_ms(),
                  'data': json.dumps({k: v for k, v in ds.items() if k != 'source'})}
        with self.engine.begin() as c:
            if not c.execute(update(t).where(self._mine(t)).values(**values)).rowcount:
                c.execute(insert(t).values(company_id=self.cid, **values))

    # ---- manual records ----

    def load_records(self):
        t = self.records
        return [dict(json.loads(r.data), id=r.id)
                for r in self._all(select(t.c.id, t.c.data).where(self._mine(t)).order_by(t.c.id))]

    def add_record(self, rec):
        data = {k: v for k, v in rec.items() if k != 'id'}
        with self.engine.begin() as c:
            c.execute(insert(self.records).values(company_id=self.cid, data=json.dumps(data),
                                                  created_at=_now_ms()))

    def delete_record(self, record_id):
        t = self.records
        with self.engine.begin() as c:
            return bool(c.execute(delete(t).where(self._mine(t), t.c.id == record_id)).rowcount)

    def clear_records(self):
        with self.engine.begin() as c:
            c.execute(delete(self.records).where(self._mine(self.records)))

    # ---- snapshots (uploaded file sessions; capped) ----

    def add_snapshot(self, label, data):
        t = self.snapshots
        with self.engine.begin() as c:
            c.execute(insert(t).values(company_id=self.cid, label=(label or '')[:255],
                                       data=json.dumps(data), created_at=_now_ms()))
            self._cap(c, t, t.c.created_at, MAX_SNAPSHOTS)

    def list_snapshots(self):
        t = self.snapshots
        q = select(t.c.id, t.c.label, t.c.created_at).where(self._mine(t))
        return [dict(r._mapping) for r in self._all(q.order_by(t.c.created_at.desc(), t.c.id.desc()))]

    def get_snapshot(self, snap_id):
        t = self.snapshots
        found = self._all(select(t.c.label, t.c.data).where(self._mine(t), t.c.id == snap_id))
        return {'label': found[0].label, 'data': json.loads(found[0].data)} if found else None

    # ---- history (capped) ----

    def add_history(self, action, detail=''):
        t = self.history
        with self.engine.begin() as c:
            c.execute(insert(t).values(company_id=self.cid, action=action[:40],
                                       detail=(detail or '')[:500], ts=_now_ms()))
            self._cap(c, t, t.c.ts, MAX_HISTORY)

    def list_history(self):
        t = self.history
        q = select(t.c.action, t.c.detail, t.c.ts).where(self._mine(t))
        return [dict(r._mapping) for r in self._all(q.order_by(t.c.ts.desc(), t.c.id.desc()))]

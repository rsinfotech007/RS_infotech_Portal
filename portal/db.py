"""Database handle. One small pool per worker process (shared hosting has few connections)."""
from datetime import datetime, timezone

from sqlalchemy import create_engine, event
from sqlalchemy.orm import scoped_session, sessionmaker

Session = scoped_session(sessionmaker(expire_on_commit=False))
engine = None  # always read as db.engine, it is replaced by init_db()


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def init_db(url):
    global engine
    kw = {"pool_pre_ping": True}
    if not url.startswith("sqlite"):
        kw.update(pool_size=1, max_overflow=2, pool_recycle=280)
    engine = create_engine(url, **kw)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _fk(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
    Session.remove()
    Session.configure(bind=engine)
    return engine

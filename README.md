# RS Infotech Portal

One login gateway (Flask, SQLAlchemy 2, Alembic, MariaDB) that hosts RS Infotech's client web apps. Only admins create accounts.

* Plan and schema: `docs/PLAN.md` · App contract: `docs/APP_CONTRACT.md` · Phase 2 design: `docs/PHASE2.md` · Deploy: `DEPLOY.md`
* Layout: `passenger_wsgi.py` → `portal.gateway.Gateway` → Flask (`portal/auth.py`, `portal/admin.py`) or a mounted app in `apps/<slug>/`.

## Run the tests
```
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt   # Linux: .venv/bin/pip
python -m pytest -q
```

### Test database: SQLite instead of MariaDB. Known differences
* Foreign keys are switched on for SQLite (`PRAGMA`) so cascades behave like MariaDB; datatypes are looser in SQLite (string lengths are not enforced).
* MariaDB's default collation is case-insensitive for `unique` strings; the code lowercases usernames, so behaviour matches.
* SQLite has one writer at a time and no row locks; MariaDB races (two admins editing at once) are not exercised.
* Datetimes are naive UTC in both; MariaDB `DATETIME` drops sub-second precision, SQLite keeps it.
* The Alembic migration is exercised on SQLite only (`test_alembic_migration_builds_the_schema`); run `alembic upgrade head` once on a scratch MariaDB before the first real deploy.

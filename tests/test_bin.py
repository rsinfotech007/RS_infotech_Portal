"""Delete a worker: the Bin, restoring, the 30 days, and removing for good."""
from datetime import date, datetime
from decimal import Decimal

from conftest import add_company, add_worker
from test_web import cells, query, text
from wd_core import attendance as A, db


def clock(monkeypatch, *when):
    monkeypatch.setattr(A, "now_ist", lambda: datetime(*when))


def seeded(engine, make_client):
    company = add_company(engine, name="Acme Works")
    worker = add_worker(engine, "Gone Person", client_company_id=company, aadhaar_no="123412341234")
    add_worker(engine, "Staying Person", client_company_id=company)
    s = db.session(engine)
    s.add(db.Advance(company_id=1, worker_id=worker, amount=Decimal(500), mode="Cash", paid_on=date(2026, 12, 1)))
    s.add(db.Attendance(company_id=1, worker_id=worker, day=date(2026, 12, 2), in_time=datetime(2026, 12, 2, 8)))
    s.add(db.Document(company_id=1, worker_id=worker, type="photo", data=b"x"))
    s.commit()
    s.close()
    return make_client(), company, worker


def rows_about(engine, worker):
    return sum(len(query(engine, m, worker_id=worker)) for m in
               (db.FieldValue, db.Advance, db.Attendance, db.Document, db.WorkerCode, db.DeletedWorker)) \
        + len(query(engine, db.Worker, id=worker))


def test_delete_hides_everywhere_and_restore_brings_everything_back(engine, make_client, monkeypatch):
    clock(monkeypatch, 2026, 12, 3, 10, 0)
    c, company, worker = seeded(engine, make_client)
    assert "Delete worker" in text(c.get(f"/workers/{worker}"))
    before = rows_about(engine, worker)
    assert c.post(f"/workers/{worker}/delete").status_code == 303
    for url in ("/workers", "/attendance", "/salary?month=all", f"/salary?client={company}"):
        assert "Gone Person" not in text(c.get(url)) and "Staying Person" in text(c.get("/workers")), url
    for url in ("/workers.xlsx", "/salary/advances.xlsx?month=all", "/attendance.xlsx"):
        assert "Gone Person" not in cells(c.get(url)), url
    assert c.get(f"/workers/{worker}").status_code == 404 and c.post(f"/workers/{worker}/delete").status_code == 404
    page = text(c.get("/settings"))
    assert "Bin (1)" in page and "Gone Person" in page and "Gone Person" in cells(c.get("/bin.xlsx"))
    assert c.post(f"/bin/{worker}/restore").status_code == 303
    assert "Gone Person" in text(c.get("/workers")) and rows_about(engine, worker) == before


def test_the_bin_empties_itself_after_30_days_and_codes_are_not_reused(engine, make_client, monkeypatch):
    clock(monkeypatch, 2026, 12, 3, 10, 0)
    c, company, worker = seeded(engine, make_client)
    last = add_worker(engine, "Newest Person", client_company_id=company)
    c.get("/workers")   # codes are given: ACME-01, -02, -03
    c.post(f"/workers/{last}/delete")
    c.post(f"/workers/{worker}/delete")
    clock(monkeypatch, 2027, 1, 1, 10, 0)     # day 29
    c.get("/workers")
    assert rows_about(engine, worker) > 0
    clock(monkeypatch, 2027, 1, 2, 10, 1)     # 30 days have passed
    c.get("/workers")
    assert rows_about(engine, worker) == 0 and rows_about(engine, last) == 0
    add_worker(engine, "After Person", client_company_id=company)
    assert "ACME-04" in text(c.get("/workers"))


def test_emptying_the_bin_is_for_this_company_and_only_what_is_in_it(engine, make_client):
    c, company, worker = seeded(engine, make_client)
    other = make_client(company_id=2)
    staying = [w.id for w in query(engine, db.Worker) if w.id != worker][0]
    c.post(f"/workers/{worker}/delete")
    assert other.post(f"/bin/{worker}/restore").status_code == 404
    assert other.post(f"/bin/{worker}/delete").status_code == 404
    other.post("/bin/empty", data={"worker": [str(worker)]})
    assert rows_about(engine, worker) > 0
    assert c.post(f"/bin/{staying}/delete").status_code == 404        # not in the Bin
    c.post("/bin/empty", data={"worker": [str(worker), str(staying)]})
    assert rows_about(engine, worker) == 0 and rows_about(engine, staying) > 0

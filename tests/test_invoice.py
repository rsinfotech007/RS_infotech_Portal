"""Invoices: the sums of the approved bill, the screen, and who may see what."""
import io
import json

import pytest
from openpyxl import load_workbook

from conftest import add_company
from test_web import cells, query, text
from wd_core import db, invoice as I

SAMPLE = [{"kind": "wages", "value": "22,92,614"}, {"kind": "bonus", "value": "0"}, {"kind": "service", "value": "6"},
          {"kind": "esic", "value": "1545673"}, {"kind": "lwf", "value": "3347"}]


def test_the_approved_sample_bill():
    bill, errors = I.compute(SAMPLE)
    assert not errors and [x["amount"] for x in bill["lines"]] == [2292614, 0, 137557, 50234, 6694]
    assert (bill["subtotal"], bill["sgst"], bill["cgst"], bill["total"]) == (2487099, 223839, 223839, 2934777)
    assert [x["label"] for x in bill["lines"]][2:] == ["Service Charge @6%", "ESIC @3.25% (15,45,673)", "LWF (3347*2)"]
    assert I.words(bill["total"]) == "Twenty Nine Lakh Thirty Four Thousand Seven Hundred Seventy Seven"
    assert I.compute([{"kind": "service", "value": "10"}, {"kind": "wages", "value": "1000"}])[0]["subtotal"] == 1100


@pytest.mark.parametrize("lines", [[], [{"kind": "", "value": "1"}], [{"kind": "wages", "value": "abc"}],
                                   [{"kind": "wages", "value": "-5"}], [{"kind": "service", "value": "6"}],
                                   [{"kind": "lwf", "value": "1"}, {"kind": "lwf", "value": "2"}]])
def test_bad_lines_are_refused(lines):
    assert I.compute(lines)[1]


def client_for(make_client, company_id, name="Test Contractor"):
    c = make_client(company_id=company_id)
    c.environ_base["portal.company"] = lambda: {"name": name, "address_line1": "5 Own Road", "address_line2": "",
                                                "city": "Faridabad", "state": "Haryana", "gst_number": ""}
    return c


@pytest.fixture
def billing(tmp_path, monkeypatch):
    from worker_digitizer_app import app
    folder = tmp_path / "billing"
    folder.mkdir()
    (folder / "one.json").write_text(json.dumps({
        "company": "Test Contractor", "portal_company_id": None, "esic_code": "E-1", "epf_code": "P-1",
        "pan_no": "ABCDE1234F", "gst_no": "06ABCDE1234F1Z5", "bank": {}, "payment_terms": "Pay by the 7th."}))
    monkeypatch.setitem(app.config, "BILLING_DIR", folder)


def make(c, company, number="291", **over):
    data = {"client_company_id": company, "number": number, "dated": "2026-11-01", "month": "2026-10",
            "kind": [x["kind"] for x in SAMPLE], "value": [x["value"] for x in SAMPLE],
            "quantity": ["2", "", "", "", ""], "rate": ["", "", "", "", ""], **over}
    return c.post("/invoices", data=data)


def test_make_open_list_and_delete(engine, make_client, billing, monkeypatch):
    from wd_core import attendance as A
    monkeypatch.setattr(A, "now_ist", lambda: __import__("datetime").datetime(2026, 11, 20, 10, 0))
    company = add_company(engine, name="Buyer One")
    c = client_for(make_client, 1)
    assert "Payments &amp; Billing" in text(c.get("/invoices"))
    page = text(c.get(f"/invoices?client={company}"))
    for label, _ask in I.KINDS.values():
        assert label in page, label
    assert make(c, company, number="").status_code == 422
    assert make(c, 999).status_code == 422
    r = make(c, company)
    assert r.status_code == 303
    seen = text(c.get(r.headers["Location"]))
    assert "29,34,777" in seen and "ESIC @3.25% (15,45,673)" in seen
    pdf = c.get(r.headers["Location"].split("?")[0] + ".pdf")
    assert pdf.status_code == 200 and pdf.data[:4] == b"%PDF"
    assert "already used" in text(make(c, company))
    assert 'value="292"' in text(c.get(f"/invoices?client={company}"))             # the next number
    sheet = cells(c.get("/invoices.xlsx"))
    assert "Buyer One" in sheet and "2934777" in sheet

    other = client_for(make_client, 2)                                              # another portal company
    path = r.headers["Location"].split("?")[0]
    for url in (path, path + ".pdf"):
        assert other.get(url).status_code == 404, url
    assert other.post(path + "/delete").status_code == 404
    assert "Buyer One" not in cells(other.get("/invoices.xlsx"))
    assert c.post(path + "/delete").status_code == 303 and query(engine, db.Invoice) == []


def test_a_company_without_a_billing_file_gets_no_screen(engine, make_client, billing):
    company = add_company(engine, 2, "Buyer Two")
    c = client_for(make_client, 2, name="Someone Else")
    page = text(c.get(f"/invoices?client={company}"))
    assert "not set up" in page and "ABCDE1234F" not in page
    assert make(c, company).status_code == 404 and query(engine, db.Invoice) == []


def test_the_shipped_billing_file_belongs_to_one_company_only():
    from pathlib import Path
    folder = Path(__file__).resolve().parent.parent / "billing_companies"
    name = json.loads(next(folder.glob("*.json")).read_text(encoding="utf-8"))["company"]
    assert I.our_details(folder, 5, name.title())["company"] == name
    assert I.our_details(folder, 5, "Another Firm") is None and I.our_details(folder, 5, None) is None

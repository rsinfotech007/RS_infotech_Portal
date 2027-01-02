"""Invoices: the sums of the approved bill, the screen, and who may see what."""
import io
import json
from datetime import date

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
            "quantity": ["2", "", "", "", ""], "rate": ["", "", "", "", ""], "name": [""] * 5, **over}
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


def test_units_of_one_firm_are_one_entry_and_print_its_invoice_name(engine, make_client, billing):
    from conftest import PORTAL_COMPANIES
    ids = [add_company(engine, name=f"Gold Components Unit {n}") for n in (1, 2, 3)]
    for row in PORTAL_COMPANIES[1]:
        row["invoice_name"] = "Gold Components"
    c = client_for(make_client, 1)
    page = text(c.get(f"/invoices?client={ids[2]}"))                   # any unit selects the one entry
    assert page.count(">Gold Components</option>") == 1 and "Unit 1" not in page
    assert f'<option value="{ids[0]}" selected>Gold Components</option>' in page
    PORTAL_COMPANIES[1][2]["address_line1"] = "Another Road"           # a unit that would print differently
    page = text(c.get("/invoices"))
    assert "Gold Components (Gold Components Unit 1)" in page and "Gold Components (Gold Components Unit 3)" in page


def test_the_invoice_name_is_what_is_printed(engine, make_client, billing, monkeypatch):
    from conftest import PORTAL_COMPANIES
    from wd_core import attendance as A
    monkeypatch.setattr(A, "now_ist", lambda: __import__("datetime").datetime(2026, 11, 20, 10, 0))
    company = add_company(engine, name="Gold Components Unit 2")
    PORTAL_COMPANIES[1][0]["invoice_name"] = "Gold Components"
    c = client_for(make_client, 1)
    seen = text(c.get(make(c, company).headers["Location"]))
    assert "Bill 291: Gold Components</h1>" in seen and "Unit 2" not in seen
    assert "Unit 2" not in cells(c.get("/invoices.xlsx"))


def test_the_two_address_lines_stay_two_lines():
    from worker_digitizer_app import address_of
    assert address_of({"address_line1": "Plot 1", "address_line2": "Sector 2", "city": "Faridabad"}) == "Plot 1\nSector 2, Faridabad"
    assert address_of({"address_line1": "Plot 1", "address_line2": "", "city": ""}) == "Plot 1"
    assert address_of({}) == ""


def test_other_items_and_the_bill_code():
    bill, errors = I.compute([{"kind": "wages", "value": "1000"}, {"kind": "service", "value": "10"},
                              {"kind": "other", "name": "  Safety   shoes ", "value": "500", "quantity": "5", "rate": "100"}])
    assert not errors and [x["label"] for x in bill["lines"]][2] == "Safety shoes"
    assert [x["amount"] for x in bill["lines"]] == [1000, 100, 500] and bill["subtotal"] == 1600   # no charge on Other
    assert I.compute([{"kind": "other", "name": " ", "value": "5"}])[1]
    assert I.bill_code("KE", 292, date(2026, 12, 30)) == "KE/26-27/0292"
    assert I.bill_code("KE", 1, date(2027, 3, 31)) == "KE/26-27/0001"
    assert I.bill_code("KE", 1, date(2027, 4, 1)) == "KE/27-28/0001"


def test_the_code_is_on_the_bill_and_in_the_list(engine, make_client, billing, monkeypatch):
    from wd_core import attendance as A
    from worker_digitizer_app import app
    monkeypatch.setattr(A, "now_ist", lambda: __import__("datetime").datetime(2026, 11, 20, 10, 0))
    path = app.config["BILLING_DIR"] / "one.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), bill_prefix="TC")))
    company = add_company(engine, name="Buyer One")
    c = client_for(make_client, 1)
    r = make(c, company, kind=["other"], name=["Uniforms"], value=["900"], quantity=["3"], rate=["300"])
    seen = text(c.get(r.headers["Location"]))
    assert "TC/26-27/0291" in seen and "Uniforms" in seen
    assert "TC/26-27/0291" in text(c.get("/invoices")) and "TC/26-27/0291" in cells(c.get("/invoices.xlsx"))
    assert c.get(r.headers["Location"].split("?")[0] + ".pdf").data[:4] == b"%PDF"


def made_sheet(compliance=True):
    from wd_core import salary as S
    rows = [dict(name=n, basic=15250, hra=2750, conv=0, days=d, ot=o, advance=0) for n, d, o in
            (("One", 30, 100), ("Two", 21, 62))]
    return S.salary_xlsx(["FIRM", "", "", "SALARY SHEET FOR THE MONTH OF NOVEMBER-26"], 30, rows, compliance=compliance)


def test_figures_are_read_from_a_sheet(engine, make_client, billing, monkeypatch):
    from wd_core import attendance as A, salary as S
    monkeypatch.setattr(A, "now_ist", lambda: __import__("datetime").datetime(2026, 12, 20, 10, 0))
    # two workers: GWR on the monthly 18,000 whatever the days
    rows = [S.pay({"basic": 15250, "hra": 2750, "days": d, "ot": o}, 30) for d, o in ((30, 100), (21, 62))]
    assert [int(r["gwr"]) for r in rows] == [7500, 4650] and [int(r["pf"]) for r in rows] == [1830, 1281]
    wages = sum(r["gross"] for r in rows)
    lwf = sum(r["lwf"] for r in rows)
    found = S.read_bill_figures(made_sheet(), "x.xlsx")                   # never opened in Excel: stored totals
    assert (found["wages"], found["esi_base"], found["lwf"]) == (wages, wages, lwf)
    assert found["service"] == "6" and found["month"] == "2026-11"

    book = load_workbook(io.BytesIO(made_sheet()))                        # as Excel saves it: results win
    ws = book.active
    head = [c.value for c in ws[5]]
    total, lwf_at = len(head) - head[::-1].index("TOTAL"), head.index("LWF") + 1
    end = next(r for r in range(6, ws.max_row + 1) if ws.cell(r, 3).value == "TOTAL")
    ws.cell(end, total).value, ws.cell(end, lwf_at).value = 1234567, 4321
    next(r for r in ws.iter_rows() if any(c.value == "ESI AMT" for c in r))[total - 1].value = 2000000
    saved = io.BytesIO()
    book.save(saved)
    company = add_company(engine, name="Buyer One")
    c = client_for(make_client, 1)
    r = c.post("/invoices/from-sheet", data={"client_company_id": company, "sheet": (io.BytesIO(saved.getvalue()), "c.xlsx")})
    page = text(r)
    assert r.status_code == 200 and 'value="1234567"' in page and 'value="2000000"' in page and 'value="4321"' in page
    assert "wages 12,34,567" in page and query(engine, db.Invoice) == []       # filled, not saved
    bad = c.post("/invoices/from-sheet", data={"client_company_id": company, "sheet": (io.BytesIO(b"no"), "c.xlsx")})
    assert bad.status_code == 422 and "could not be opened" in text(bad)


def test_pf_line_takes_a_typed_percentage():
    bill, errors = I.compute([{"kind": "pf", "value": "15,60,000", "percent": "13"}])
    assert not errors and bill["lines"][0] == {"label": "PF @13% (15,60,000)", "amount": 202800, "quantity": "", "rate": ""}
    for percent in ("", "0", "101", "abc"):
        assert I.compute([{"kind": "pf", "value": "100", "percent": percent}])[1], percent


def test_the_sheet_gives_the_pf_figure(engine, make_client, billing):
    from wd_core import salary as S
    assert S.read_bill_figures(made_sheet())["pf_base"] == 15250 + 10675            # the earned BASIC
    company = add_company(engine, name="Buyer One")
    c = client_for(make_client, 1)
    page = text(c.post("/invoices/from-sheet", data={"client_company_id": company,
                                                    "sheet": (io.BytesIO(made_sheet()), "c.xlsx")}))
    assert "PF figure 25,925" in page and 'value="25925"' in page


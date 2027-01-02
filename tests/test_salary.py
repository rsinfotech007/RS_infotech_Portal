"""Salary page: advance payments, the attendance sheet in, the salary and compliance sheets out."""
import io
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook

from conftest import add_company, add_worker
from test_web import cells, query, text
from wd_core import attendance as A, db, salary as S


def attendance_sheet(*rows):
    book = Workbook()
    sheet = book.active
    sheet.append(["SAMPLE CONTRACTOR "])
    sheet.append([])
    sheet.append(["SR.NO", "NAME OF EMPLOYEES", "FATHER NAME", "DEPARTMENT ", "DESIGNATION ", "BASIC SALARY ", "DAY",
                  "OT", "BASIC WAGES ", "LOCATION"])
    sheet.append([None] * 8 + ["E.S.I 0.75%"])
    for n, (name, father, basic, days, ot) in enumerate(rows, 1):
        sheet.append([n, name, father, "FOUNDRY", "OPERATOR", basic, days, ot, 999999, "UNIT-1"])
        sheet.cell(sheet.max_row, 2).data_type = "s"          # a typed name, even one starting with =
    sheet.append([None, None, None, None, None, 999999, None, "=SUM(H5:H6)"])   # the totals row has no name
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.fixture
def setup(engine, make_client, monkeypatch):
    monkeypatch.setattr(A, "now_ist", lambda: __import__("datetime").datetime(2026, 12, 15, 10, 0))
    company = add_company(engine, name="Client Test Components")
    worker = add_worker(engine, "Test One", client_company_id=company, father_husband_name="Father One",
                        esic_no="0012345", account_no="000123456789", ifsc="TEST0000001", aadhaar_no="123412341234")
    return make_client(), company, worker


def give(c, worker, amount, paid_on="2026-11-20", mode="Cash"):
    return c.post("/salary/advance", data={"worker_id": worker, "amount": amount, "mode": mode, "paid_on": paid_on})


def upload(c, data, name="ATT NOV -2026.xlsx", **extra):
    return c.post("/salary/sheets", data={"sheet": (io.BytesIO(data), name), **extra})


def test_salary_above_15250_is_hra():
    assert S.split_basic({"basic": 18500, "hra": 0}) == {"basic": 15250, "hra": 3250}
    assert S.split_basic({"basic": 15000}) == {"basic": 15000, "hra": 0}
    assert S.split_basic({"basic": 21000, "hra": 1000}) == {"basic": 15250, "hra": 6750}


def test_esi_limit_goes_by_basic_and_the_split_keeps_the_wages():
    for basic, hra, days in ((16800, 0, 28), (21000, 1000, 30), (25000, 0, 13)):
        row = {"basic": basic, "hra": hra, "days": days, "ot": 41}
        before, after = S.pay(row, 30), S.pay(dict(row, **S.split_basic(row)), 30)
        assert after["gross"] == before["gross"], basic
        assert after["esic"] == S.round_half_up(after["gross"] * Decimal("0.0075")), basic    # everyone, after the split


def test_sums_match_the_formulas_of_the_clients_sheet():
    row = {"basic": 16800, "days": 28, "ot": 62}
    s = S.pay(row, 30, advance=6000)
    assert (s["e_basic"], s["gwr"], s["gross"], s["otamt"]) == (15680, 4340, 20020, 31)
    assert (s["esic"], s["lwf"], s["int"], s["net"]) == (150, 35, 20, 11933)
    assert s["pf"] == 1882 and s["ded"] == 8087        # PF: 12% of the earned BASIC, taken from the worker
    assert S.pay({"basic": 22000, "days": 31, "ot": 69}, 31)["esic"] == 0      # above the ESI limit
    assert S.pay(dict(row, hra=3000, conv=600), 30)["total"] == 20400      # HRA and CONV count towards OT pay
    assert S.pay(row, 30)["int"] == 0 and S.round_half_up("34.5") == 35        # Excel's rounding, not Python's


def test_advance_is_recorded_listed_downloaded_and_removed(engine, setup):
    c, company, worker = setup
    page = text(c.get(f"/salary?client={company}&worker={worker}"))
    for shown in ("Test One", "Father One", "0012345", "000123456789", "XXXX XXXX 1234", "Record advance"):
        assert shown in page, shown
    assert "123412341234" not in page
    for bad in ({"amount": "0"}, {"amount": "abc"}, {"mode": "Barter"}, {"paid_on": "2026-12-16"}, {"paid_on": ""}):
        data = {"worker_id": worker, "amount": "500", "mode": "Cash", "paid_on": "2026-12-01", **bad}
        assert c.post("/salary/advance", data=data).status_code == 422, bad
    assert query(engine, db.Advance) == []
    assert give(c, worker, "2,500.50", "2026-12-15", "PhonePe").status_code == 303
    assert "2,500.50" in text(c.get("/salary"))
    listed = cells(c.get("/salary/advances.xlsx"))
    assert "Test One" in listed and "2500.5" in listed and "PhonePe" in listed and "000123456789" in listed
    advance_id = query(engine, db.Advance)[0].id
    assert c.post(f"/salary/advance/{advance_id}/delete").status_code == 303
    assert query(engine, db.Advance) == []


def test_two_advances_show_as_one_row_with_clickable_entries(setup):
    c, company, worker = setup
    give(c, worker, "2000", "2026-12-01")
    give(c, worker, "1000", "2026-12-10", "PhonePe")

    def sheet(url):
        ws = load_workbook(io.BytesIO(c.get(url).data)).active
        return [[x.value for x in r] for r in ws.iter_rows()]

    head, *rows = sheet("/salary/advances.xlsx")
    assert "Entries" not in head and len(rows) == 1
    row = dict(zip(head, rows[0]))
    assert (row["Amount"], row["Date"], row["Mode"]) == (3000, "01/12/2026, 10/12/2026", "Cash, PhonePe")
    page = text(c.get("/salary"))
    assert all(f"<th>{h}</th>" in page for h in head + ["Entries"]) and "₹3,000.00" in page
    assert f'/salary/advance/{worker}/entries?month=2026-12' in page and "₹2,000.00" not in page
    entries = text(c.get(f"/salary/advance/{worker}/entries?month=2026-12"))
    assert "₹2,000.00" in entries and "₹1,000.00" in entries and "01/12/2026" in entries
    assert "Record advance" not in entries and 'id="client"' not in entries      # only that list
    assert [r[head.index("Amount")] for r in sheet(f"/salary/advances.xlsx?worker={worker}&entries=1")[1:]] == [2000, 1000]


def test_advances_and_sheets_of_another_portal_company_are_out_of_reach(engine, make_client, setup):
    c, company, worker = setup
    give(c, worker, "700")
    run = upload(c, attendance_sheet(("Test One", "Father One", 16800, 28, 62))).headers["Location"]
    other = make_client(company_id=2)
    assert other.post(f"/salary/advance/{query(engine, db.Advance)[0].id}/delete").status_code == 404
    assert give(other, worker, "1").status_code == 404
    for url in (run, run + "/salary.xlsx", run + "/compliance.xlsx"):
        assert other.get(url).status_code == 404, url
    assert "Test One" not in cells(other.get("/salary/advances.xlsx?month=all"))
    assert "Client Test" not in cells(other.get("/salary/sheets.xlsx"))


def test_sheet_upload_gives_salary_and_compliance_files(engine, setup):
    c, company, worker = setup
    give(c, worker, "4000", "2026-11-05")
    give(c, worker, "2000", "2026-11-25")
    give(c, worker, "900", "2026-12-01")                       # another month: not deducted
    data = attendance_sheet(("TEST  ONE", "father one.", 16800, 28, 62), ("=1+1", "Nobody", "x", 40, 0))
    r = upload(c, data)
    assert r.status_code == 303
    run = r.headers["Location"]
    page = text(c.get(run))
    assert "12,107" in page and "1 row is not matched" in page and "not a number" in page and "(40)" in page
    assert "Download salary sheet" not in page and "Download compliance sheet" not in page    # look first
    for kind, other, mine in (("salary", "compliance", "<th>ADV</th>"), ("compliance", "salary", "<th>OT</th>")):
        seen = text(c.get(f"{run}?view={kind}"))
        assert f"Download {kind} sheet" in seen and f"Download {other} sheet" not in seen      # one at a time
        assert mine in seen and seen.count('<table class="sheet">') == 1 and "1550" in seen    # HRA split
        assert ("<th>ADV</th>" in seen) == (kind == "salary")

    sheet = load_workbook(io.BytesIO(c.get(run + "/salary.xlsx").data)).active
    head = [x.value for x in sheet[5]]
    row = dict(zip(head, [x.value for x in sheet[6]]))          # repeated headings keep the last (worked out) one
    assert sheet["A1"].value == "SAMPLE CONTRACTOR" and sheet["A2"].value == "M/s Client Test Components"
    assert sheet["A4"].value.endswith("NOVEMBER-26") and sheet["O4"].value == 30
    assert row["ESINumber"] == "0012345" and row["Account No"] == "000123456789" and row["ADV"] == 6000
    assert row["OT"] == 62 and row["OT AMT."] == "=ROUND(P6/2,0)" and row["GWR"] == "=ROUND(N6/$O$4/8*P6,0)"
    assert row["NET AMT."] == "=ROUND(V6-AB6,0)" and list(row)[-2:] == ["NET AMT.", "SIGN."] and row["INT"] == "=IF(Z6>5000,ROUND((Z6-5000)*2%,0),0)"
    assert row["EPFO DED."] == "=ROUND(R6*12%,0)"                               # PF on the earned BASIC
    assert row["ESIC"] == "=IF(K6<=21000,ROUND(V6*0.75%,0),0)"                # on total wages, OT included
    assert sheet["C7"].value == "=1+1" and sheet["C7"].data_type == "s"
    assert sheet["K8"].value == "=SUM(K6:K7)"

    sheet = load_workbook(io.BytesIO(c.get(run + "/compliance.xlsx").data)).active
    head = [x.value for x in sheet[5]]
    row = dict(zip(head, [x.value for x in sheet[6]]))
    assert not {"ADV", "INT", "OT AMT."} & set(head)
    assert row["OT"] == 31 and row["GWR"] == 4340      # the same pay as the salary sheet
    assert row["TOTAL DED."].count("+") == 2                     # PF, ESI and LWF


def test_unmatched_row_can_be_matched_by_code_and_missed_advance_is_flagged(engine, setup):
    c, company, worker = setup
    give(c, worker, "1000")
    run = upload(c, attendance_sheet(("Test Wun", "Father One", 16800, 30, 0))).headers["Location"]
    assert "NOT deducted" in text(c.get(run))
    assert c.post(run + "/match", data={"code_0": "ZZZZ-99"}).status_code == 422
    two = upload(c, attendance_sheet(("Test Wun", "Father One", 16800, None, 0), ("X", "Y", 1, 1, 0))).headers["Location"]
    r = c.post(two + "/match", data={"code_0": "CLIE-01", "code_1": "ZZZZ-99"})
    assert r.status_code == 422 and "no days" in text(r)
    assert 'value="CLIE-01"' in text(c.get(two))                 # the good code was kept
    assert c.post(run + "/match", data={"code_0": "clie-01"}).status_code == 303
    page = text(c.get(run))
    assert "NOT deducted" not in page and ">1,000<" in page


def test_the_clients_own_salary_sheet_brings_its_details_and_advance(setup):
    c, company, worker = setup
    give(c, worker, "1000")
    book = Workbook()
    book.active.title = "UNIT 1"
    book.active.append(["NAME", "BASIC", "DAYS"])
    book.active.append(["Wrong tab", 1, 1])
    sheet = book.create_sheet("ACTUAL ")
    for line in (["SAMPLE FIRM"], ["M/s CLIENT TEST COMPONENTS"], ["PLOT 1"], ["SALARY SHEET FOR THE MONTH OF NOVEMBER-26"]):
        sheet.append(line)
    sheet.append(["S.NO", "Unit", "NAME ", "FATHER NAME", "ESINumber", "DOJ", "Account No", "BASIC", "DAYS", "OT", "OT AMT.",
                  "BASIC", "ADV", "SING."])
    sheet.append([1, "UNIT-2", "Test One", "Father One", 1111111111, date(2023, 3, 15), "000999", 18500, 20, 31, 16,
                  12333, 5000, "BT"])
    out = io.BytesIO()
    book.save(out)
    found = S.read_input(out.getvalue(), "x.xlsx")
    assert (found["month"], found["client"], found["address"]) == ("2026-11", "CLIENT TEST COMPONENTS", "PLOT 1")
    run = upload(c, out.getvalue(), "x.xlsx").headers["Location"]
    page = text(c.get(run))
    assert "Client Test Components: November 2026" in page and "sheet 5,000.00, app 1,000.00" in page
    made = load_workbook(io.BytesIO(c.get(run + "/salary.xlsx").data)).active
    row = dict(zip([x.value for x in made[5]], [x.value for x in made[6]]))
    assert (row["ESINumber"], row["DOJ"], row["Account No"], row["ADV"], row["SIGN."]) == (
        "1111111111", "15/03/2023", "000999", 5000, "BT")
    assert row["IFSC Code"] == "TEST0000001"                      # not in the sheet: from the worker's record


def test_an_empty_adv_cell_uses_the_apps_record_and_a_typed_one_wins(engine, setup):
    c, company, worker = setup
    add_worker(engine, "Test Two", client_company_id=company, father_husband_name="Father Two")
    give(c, worker, "700")
    book = Workbook()
    for line in (["FIRM"], ["M/s Client Test Components Pvt Ltd"], ["NAME", "FATHER NAME", "BASIC", "DAYS", "DOJ", "ADV"],
                 ["Test One", "Father One", 15000, 30, 45000, None], ["Test Two", "Father Two", 15000, 30, None, 0]):
        book.active.append(line)
    out = io.BytesIO()
    book.save(out)
    found = S.read_input(out.getvalue())
    assert [r["adv"] for r in found["rows"]] == [None, 0] and found["rows"][0]["joining_date"] == "15/03/2023"
    run = upload(c, out.getvalue()).headers["Location"]
    page = text(c.get(run))
    assert "Client Test Components: November 2026" in page and "ADV cell was empty" in page and ">700<" in page
    book.active["F4"] = 0
    out = io.BytesIO()
    book.save(out)
    assert "700.00" in text(c.get(upload(c, out.getvalue()).headers["Location"]))     # listed as differing
    book.active.delete_rows(4)
    out = io.BytesIO()
    book.save(out)
    assert "on no matched row" in text(c.get(upload(c, out.getvalue()).headers["Location"]))


def test_sheets_can_be_made_from_the_apps_own_records(engine, setup):
    c, company, worker = setup
    assert c.post("/salary/sheets/app", data={"client_company_id": company, "month": "2026-11"}).status_code == 422
    s = db.session(engine)
    at = lambda d, h: __import__("datetime").datetime(2026, 11, d, h, 0)
    A.save_month(s, 1, worker, [(date(2026, 11, 2), "Working", 1, [at(2, 8), at(2, 18), None, None]),
                                (date(2026, 11, 3), "Working", 1, [at(3, 8), at(3, 16), None, None]),
                                (date(2026, 11, 4), "Working", 1, [at(4, 8), None, None, None])])
    s.close()
    give(c, worker, "100")
    r = c.post("/salary/sheets/app", data={"client_company_id": company, "month": "2026-11"})
    assert r.status_code == 303
    page = text(c.get(r.headers["Location"]))
    assert "1 days have an In with no Out" in page and ">100<" in page
    made = load_workbook(io.BytesIO(c.get(r.headers["Location"] + "/salary.xlsx").data)).active
    row = dict(zip([x.value for x in made[5]], [x.value for x in made[6]]))
    assert (made["A1"].value, row["DAYS"], row["OT"], row["ADV"]) == ("Client Test Components", 2, 2, 100)
    assert not made["A2"].value                                    # the name is not repeated under itself
    made = load_workbook(io.BytesIO(c.get(r.headers["Location"] + "/compliance.xlsx").data)).active
    row = dict(zip([x.value for x in made[5]], [x.value for x in made[6]]))
    assert row["OT"] == 2 and "ADV" not in row                     # the app's hours are real: not halved


def test_month_is_read_from_the_heading_or_the_file_name():
    assert S.find_month(["SALARY SHEET FOR THE MONTH OF NOVEMBER-26"]) == "2026-11"
    assert S.find_month(["SAMPLE", "SAMPLE FIRM SEP ATDC. SHEET 2026 (1).xlsx"]) == "2026-09"
    assert S.find_month(["KUMAR MARKETING", "OCT -2026.xlsx"]) == "2026-10"
    assert S.find_month(["attendance.xlsx"]) is None


def test_a_sheet_takes_only_its_own_months_advances(setup):
    c, company, worker = setup
    give(c, worker, "1000", "2026-11-05")
    data = attendance_sheet(("Test One", "Father One", 16800, 30, 0))
    first = upload(c, data).headers["Location"]
    again = upload(c, data, "ATT DEC 2026.xlsx").headers["Location"]
    assert ">1,000<" in text(c.get(first)) and ">1,000<" not in text(c.get(again))   # its own month only


def test_a_wrong_file_is_refused_with_a_message(setup):
    c, company, _ = setup
    assert upload(c, b"not excel").status_code == 422
    empty = Workbook()
    out = io.BytesIO()
    empty.save(out)
    assert "headings" in text(upload(c, out.getvalue()))
    assert upload(c, attendance_sheet(("A", "B", 1, 1, 0)), "no month.xlsx").status_code == 422


def test_every_other_list_downloads_as_excel(setup):
    c, company, worker = setup
    assert "Test One" in cells(c.get("/attendance.xlsx"))
    assert "Test One" in cells(c.get(f"/attendance/{worker}.xlsx?month=2026-11"))
    assert "Field" in cells(c.get("/accuracy.xlsx"))
    assert "Word" in cells(c.get("/settings.xlsx"))
    for url in ("/salary", "/salary/sheets", "/attendance", f"/attendance/{worker}", "/settings"):
        assert ".xlsx" in text(c.get(url)) or url == "/salary/sheets", url


def test_every_amount_is_a_whole_rupee():
    s = S.pay({"basic": 16111, "days": 13.5, "ot": 18.5}, 31, advance=5555.55)
    assert all(v == int(v) for k, v in s.items() if k != "total")
    seen = S.preview(31, [dict(name="A", basic=15000, days=13, ot=7, advance=5555.55)])
    at = seen["headings"].index("BASIC")
    assert not any("." in v for v in seen["rows"][0][at:] + seen["total"][at:] + [v for _, v in seen["footer"]])


@pytest.mark.parametrize("name, days", [("ATT OCT -2026.xlsx", 31), ("ATT NOV -2026.xlsx", 30),
                                        ("ATT FEB 2026.xlsx", 28), ("ATT FEB 2028.xlsx", 29)])
def test_the_divisor_is_the_months_calendar_days(setup, name, days):
    c = setup[0]
    run = upload(c, attendance_sheet(("Test One", "Father One", 15000, days, 0)), name).headers["Location"]
    sheet = load_workbook(io.BytesIO(c.get(run + "/salary.xlsx").data)).active
    assert sheet["O4"].value == days and ">15,000<" in text(c.get(run))        # a full month pays the salary


def test_figures_that_differ_from_the_file_are_listed_with_their_formula(setup):
    c, company, worker = setup
    book = Workbook()
    for line in (["FIRM"], ["NAME", "FATHER NAME", "BASIC SALARY", "DAY", "OT", "BASIC WAGES", "GWR", "TOTAL",
                            "STATUTORY DEDUCTION", None, "TOTAL DED.", "PAYBLE AMOUNT"],
                 [None] * 8 + ["E.S.I 0.75%", "LWF 0.02%"],
                 ["Right Person", "F", 15000, 30, 0, 15000, 0, 15000, 113, 30, 143, 14857],
                 ["Wrong Person", "F", 16800, 6, 156, 3360, 2184, 5544, 42, 11.088, 53.088, 5490.912]):
        book.active.append(line)
    out = io.BytesIO()
    book.save(out)
    rows = S.read_input(out.getvalue(), "NOV 2026.xlsx")["rows"]
    assert rows[1]["given"] == {"wages": 3360, "ot_pay": 2184, "total": 5544, "esic": 42, "lwf": 11.088,
                                "ded": 53.088, "net": 5490.912}
    run = upload(c, out.getvalue(), "NOV 2026.xlsx").headers["Location"]
    page = text(c.get(run))
    assert "do not match your file" in page and "ROUND(total salary ÷ 30 ÷ 8 × OT)" in page
    seen = text(c.get(run + "?view=salary"))
    assert "Your file: 2,184" in seen and "ROUND(16,800 total salary ÷ 30 ÷ 8 × 156 OT hours)" in seen
    assert seen.count('class="diff"') >= 4 and "Show every entry" not in seen
    assert 'class="diff"' not in text(c.get(run + "?view=compliance"))          # the salary sheet only
    assert "10,920" in page and "2,184" in page
    listed = cells(c.get(run + "/differences.xlsx"))
    assert "Wrong Person" in listed and "Right Person" not in listed and "Basic wages" not in listed


def test_no_warning_when_the_file_has_nothing_to_compare_or_agrees(setup):
    c = setup[0]
    book = Workbook()
    for line in (["NAME", "BASIC SALARY", "DAY"], ["A Person", 15000, 30]):
        book.active.append(line)
    out = io.BytesIO()
    book.save(out)
    assert "do not match" not in text(c.get(upload(c, out.getvalue()).headers["Location"]))


def test_pf_is_not_reported_as_a_difference_when_the_file_has_none():
    row = {"basic": 15250, "hra": 2750, "days": 30, "ot": 0, "advance": 0}
    sums = S.pay(row, 30)
    theirs = {"ded": float(sums["esic"] + sums["lwf"]), "net": float(sums["net"] + sums["pf"])}
    assert S.differences([dict(row, name="A", sums=sums, given=theirs)], 30)["entries"] == []
    assert S.differences([dict(row, name="A", sums=sums, given=dict(theirs, pf=0))], 30)["entries"]

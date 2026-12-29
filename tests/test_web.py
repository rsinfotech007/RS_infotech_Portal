"""Flask test-client tests: tenant isolation, portal contract, company list, upload, review, workers, attendance."""
import io
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

import synthetic
import worker_digitizer_app as web
from conftest import PORTAL_CALLS, add_company, add_worker, set_active
from wd_core import attendance as A, db, drafts

ROOT = Path(__file__).resolve().parent.parent
WED = datetime(2026, 12, 9, 10, 0)


@pytest.fixture
def clock(monkeypatch):
    now = [WED]
    monkeypatch.setattr(A, "now_ist", lambda: now[0])
    return now


def query(engine, model, **filters):
    s = db.session(engine)
    rows = s.query(model).filter_by(**filters).all()
    s.close()
    return rows


def text(response):
    return response.get_data(as_text=True)


def cells(response):
    """Every cell of a downloaded Excel file, as one string."""
    from openpyxl import load_workbook
    assert response.status_code == 200
    book = load_workbook(io.BytesIO(response.data), read_only=True)
    return " | ".join(str(v) for sheet in book.worksheets for row in sheet.iter_rows(values_only=True)
                      for v in row if v is not None)


def urls(ids):
    """Every (method, url) of the app, with the given ids in the <int:> places."""
    adapter = web.app.url_map.bind("localhost")
    for rule in web.app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            actions = ["in", "out", "clear", "state", "shifts", "lastout"] if "action" in rule.arguments else [None]
            for action in actions:
                values = {k: ids.get(k, 1) for k in rule.arguments if k in ids or k in ("advance_id", "run_id", "invoice_id")}
                if "kind" in rule.arguments:
                    values["kind"] = "salary"
                if action:
                    values["action"] = action
                if "name" in rule.arguments:
                    values["name"] = "form_1.jpg"
                yield method, adapter.build(rule.endpoint, values, method=method), rule.arguments


# ---------- tenants and the portal contract ----------
def test_another_portal_company_gets_404_on_every_record_url(engine, make_client):
    client_company = add_company(engine, 2, "Secret Ltd")
    worker = add_worker(engine, "Hidden Person", portal_company=2, client_company_id=client_company)
    outsider = make_client(company_id=1)
    tried = 0
    for method, url, args in urls({"worker_id": worker, "client_id": client_company}):
        if args & {"worker_id", "client_id"}:
            tried += 1
            r = outsider.open(url, method=method, data={"remark": "Left", "active": "0"})
            assert r.status_code == 404, (method, url, r.status_code)
    assert tried >= 15
    for url in ("/", "/workers", "/workers?q=Hidden", "/workers.xlsx?reveal=1", "/attendance",
                "/accuracy", "/review", f"/attendance?client={client_company}"):
        body = (cells if "xlsx" in url else text)(outsider.get(url))
        assert "Hidden Person" not in body and "Secret Ltd" not in body, url
    assert query(engine, db.Attendance) == []


def test_no_company_is_forbidden_everywhere_and_no_portal_user_is_an_error(make_client):
    nobody = make_client(company_id=None)
    for method, url, _ in urls({"worker_id": 1, "client_id": 1}):
        assert nobody.open(url, method=method).status_code == 403, url
    assert web.app.test_client().get("/").status_code == 500


def test_posts_need_the_x_requested_with_header(make_client, engine):
    plain = make_client(header=False)
    assert plain.post("/review/blank").status_code == 403
    assert not web.app.config["TMP_DIR"].exists() or not list(web.app.config["TMP_DIR"].iterdir())


def test_no_response_sets_a_cookie(engine, make_client):
    client_company = add_company(engine)
    worker = add_worker(engine, client_company_id=client_company)
    c = make_client()
    for method, url, _ in urls({"worker_id": worker, "client_id": client_company}):
        r = c.open(url, method=method, data={})
        assert "Set-Cookie" not in r.headers, url
    assert "Set-Cookie" not in c.get("/static/app.css").headers


def test_urls_follow_the_mount_prefix(make_client):
    body = text(make_client().get("/", base_url="http://localhost/worker-digitizer/"))
    assert 'href="/worker-digitizer/workers"' in body and 'href="/worker-digitizer/static/app.css"' in body
    assert 'href="/apps"' in body


def test_importing_the_app_loads_no_heavy_library():
    code = ("import sys, worker_digitizer_app; "
            "bad = [m for m in ('cv2', 'rapidocr', 'onnxruntime', 'fpdf', 'numpy') if m in sys.modules]; "
            "sys.exit(', '.join(bad) or 0)")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr














# ---------- upload and review ----------
def test_upload_read_review_save(engine, make_client, tmp_path):
    client_company = add_company(engine)
    c = make_client()
    r = c.post("/upload", data={"client_company_id": str(client_company),
                                "aadhaar": (io.BytesIO(synthetic.aadhaar()), "a.png")})
    assert r.status_code == 303, text(r)
    folders = list(web.app.config["TMP_DIR"].iterdir())
    assert len(folders) == 1
    page = text(c.get("/review"))
    assert f'value="{synthetic.AADHAAR}"' in page and f'<option value="{client_company}" selected' in page
    assert c.get("/review/file/aadhaar_1.jpg").status_code == 200
    assert c.get("/review/file/draft.json").status_code == 404
    for other in (make_client(user_id=2), make_client(company_id=2)):
        assert other.get("/review/file/aadhaar_1.jpg").status_code == 404
        assert synthetic.AADHAAR not in text(other.get("/review"))
    form = {**record(), "draft": folders[0].name, "client_company_id": str(client_company), "aadhaar_no": synthetic.AADHAAR}
    assert c.post("/review/save", data=form).status_code == 303
    assert not folders[0].exists()
    assert query(engine, db.Worker)[0].client_company_id == client_company
    assert query(engine, db.Correction)


def record(**changes):
    values = {k: "Value" for k, *_ in web.FIELDS if web.FIELD_BY_KEY[k]["required"]}
    values.update(name="Asha Devi", dob="01/02/1990", joining_date="01/12/2026", marital_status="Married",
                  mobile="9876543210", aadhaar_no=synthetic.AADHAAR, current_salary="15000", consent="1")
    values.update(changes)
    return values


def start_blank(c):
    assert c.post("/review/blank").status_code == 303
    return next(web.app.config["TMP_DIR"].iterdir()).name


def test_review_needs_company_consent_and_required_fields(engine, make_client):
    mine, theirs = add_company(engine), add_company(engine, 2, "Other Co")
    c = make_client()
    draft = start_blank(c)
    page = text(c.get("/review"))
    assert 'name="pf_no"' in page and 'name="esic_no"' in page
    for form, message in [({}, "Fix: "), ({"client_company_id": str(theirs)}, "Choose a company")]:
        r = c.post("/review/save", data={**record(), "draft": draft, **form})
        assert r.status_code == 422 and message in text(r)
    r = c.post("/review/save", data={**record(consent=""), "draft": draft, "client_company_id": str(mine)})
    assert r.status_code == 422 and "permission box" in text(r)
    assert query(engine, db.Worker) == []
    assert 'value="Asha Devi"' in text(c.get("/review"))   # typed values survive leaving the page


def test_photo_is_stored_small_and_duplicate_aadhaar_needs_a_tick(engine, make_client):
    mine = add_company(engine)
    c = make_client()
    draft = start_blank(c)
    form = {**record(), "draft": draft, "client_company_id": str(mine)}
    r = c.post("/review/save", data={**form, "new_photo": (io.BytesIO(synthetic.form()), "p.png")})
    assert r.status_code == 303, text(r)
    from PIL import Image
    worker = query(engine, db.Worker)[0]
    photo = query(engine, db.Document, worker_id=worker.id)[0]
    assert max(Image.open(io.BytesIO(photo.data)).size) <= 400
    assert c.get(f"/workers/{worker.id}/photo").mimetype == "image/jpeg"
    assert c.get(f"/workers/{worker.id}/pdf").data[:5] == b"%PDF-"
    draft = start_blank(c)
    form["draft"] = draft
    r = c.post("/review/save", data=form)
    assert r.status_code == 422 and "already saved as worker" in text(r)
    assert c.post("/review/save", data={**form, "duplicate_ok": synthetic.AADHAAR}).status_code == 303
    assert len(query(engine, db.Worker)) == 2


def test_expired_draft_keeps_what_was_typed(make_client):
    c = make_client()
    r = c.post("/review/save", data={**record(name="Typed Name"), "draft": "gone"})
    assert r.status_code == 303 and "expired=1" in r.headers["Location"]
    assert 'value="Typed Name"' in text(c.get("/review"))


def test_old_drafts_are_swept(tmp_path):
    folder = drafts.new(tmp_path, 1, 1)
    drafts.blank(folder)
    drafts.sweep(tmp_path)
    assert folder.exists()
    drafts.sweep(tmp_path, max_age=-1)
    assert not folder.exists()


def test_only_one_ocr_job_at_a_time(engine, make_client):
    mine = add_company(engine)
    with web.ocr_lock:
        r = make_client().post("/upload", data={"client_company_id": str(mine),
                                                "pan": (io.BytesIO(synthetic.aadhaar()), "a.png")})
    assert r.status_code == 503 and "try again in a minute" in text(r)


def test_too_large_a_request_is_refused(make_client, monkeypatch):
    monkeypatch.setitem(web.app.config, "MAX_CONTENT_LENGTH", 100)
    assert make_client().post("/upload", data={"name": "x" * 500}).status_code == 413


# ---------- workers ----------
def test_aadhaar_is_masked_until_asked_and_text_is_escaped(engine, make_client):
    worker = add_worker(engine, "<script>x</script>", aadhaar_no="123412341234", designation="=1+1")
    c = make_client()
    for url in ("/workers", "/workers.xlsx", f"/workers/{worker}"):
        body = (cells if "xlsx" in url else text)(c.get(url))
        assert "123412341234" not in body and "XXXX XXXX 1234" in body, url
    assert "123412341234" in cells(c.get("/workers.xlsx?reveal=1"))
    from openpyxl import load_workbook
    sheet = load_workbook(io.BytesIO(c.get("/workers.xlsx").data)).active
    assert [x.data_type for x in sheet[2] if x.value == "=1+1"] == ["s"]   # kept as text, never a formula
    assert "<script>x" not in text(c.get(f"/workers/{worker}"))


def test_workers_paginate_at_25_and_filter(engine, make_client):
    for i in range(27):
        add_worker(engine, f"Person {i:02d}")
    c = make_client()
    assert "Page 1 of 2" in text(c.get("/workers"))
    assert "Person 00" in text(c.get("/workers?page=2")) and "Person 00" not in text(c.get("/workers"))
    assert "1 of 27 workers" in text(c.get("/workers?q=person+07"))


def test_edit_salary_pf_esic(engine, make_client):
    worker = add_worker(engine)
    c = make_client()
    assert c.post(f"/workers/{worker}/edit", data={"current_salary": "abc"}).status_code == 422
    assert c.post(f"/workers/{worker}/edit", data={"current_salary": "18000", "pf_no": "PF1"}).status_code == 303
    assert query(engine, db.FieldValue, worker_id=worker, field="pf_no")[0].value == "PF1"


# ---------- attendance ----------
def test_in_out_clear_and_sunday(engine, make_client, clock):
    worker = add_worker(engine, "Asha Devi")
    c = make_client()
    assert f"/attendance/{worker}/in" in text(c.get("/attendance"))
    assert c.post(f"/attendance/{worker}/in").status_code == 303
    clock[0] = datetime(2026, 12, 9, 18, 15)
    page = text(c.get("/attendance"))
    assert f"/attendance/{worker}/out" in page and f"/attendance/{worker}/in" not in page
    c.post(f"/attendance/{worker}/out")
    assert "8h 15m" in text(c.get("/attendance"))
    c.post(f"/attendance/{worker}/clear")
    assert query(engine, db.Attendance)[0].in_time is None
    clock[0] = datetime(2026, 12, 13, 10, 0)   # a Sunday
    assert f"/attendance/{worker}/in" not in text(c.get("/attendance"))
    c.post(f"/attendance/{worker}/state", data={"state": "Working"})
    assert f"/attendance/{worker}/in" in text(c.get("/attendance"))


def test_month_view_pay_calculation_and_save(engine, make_client, clock):
    worker = add_worker(engine, current_salary="20800")
    s = db.session(engine)
    A.mark_in(s, 1, worker, WED)
    A.mark_out(s, 1, worker, datetime(2026, 12, 9, 20, 0))   # 10 h: 2 h overtime
    s.close()
    c = make_client()
    page = text(c.get(f"/attendance/{worker}"))
    assert "2h 00m" in page and 'value="27"' in page          # Dec 2026: 31 days minus 4 Sundays
    form = {"salary": "20800", "days": "26", "hours": "8", "rate": "2", "action": "calc"}
    page = text(c.post(f"/attendance/{worker}?month=2026-12", data=form))
    assert "₹100.00" in page and "₹400.00" in page
    assert query(engine, db.PaySetting) == []                 # calculating saves nothing
    c.post(f"/attendance/{worker}", data={**form, "salary": "24960", "action": "save"})
    assert query(engine, db.PaySetting)[0].ot_multiplier == 2
    assert query(engine, db.FieldValue, worker_id=worker, field="current_salary")[0].value == "24960"
    assert c.post(f"/attendance/{worker}", data={**form, "salary": "x", "action": "save"}).status_code == 422


def test_accuracy_counts_only_this_company(engine, make_client):
    s = db.session(engine)
    s.add(db.Correction(company_id=1, field="name", source="aadhaar/ocr", confidence=1, was_changed=False))
    s.add(db.Correction(company_id=1, field="name", source="aadhaar/ocr", confidence=1, was_changed=True))
    s.add(db.Correction(company_id=2, field="dob", source="pan/ocr", confidence=1, was_changed=True))
    s.commit()
    s.close()
    page = text(make_client().get("/accuracy"))
    assert "50%" in page and "pan/ocr" not in page






def test_attendance_company_filter_and_a_month_without_salary(engine, make_client, clock):
    a, b = add_company(engine, name="A Co"), add_company(engine, name="B Co")
    first = add_worker(engine, "First", client_company_id=a, current_salary="")
    add_worker(engine, "Second", client_company_id=b)
    c = make_client()
    page = text(c.get(f"/attendance?client={b}"))
    assert "Second" in page and "First" not in page
    page = text(c.get(f"/attendance/{first}"))
    assert "Enter a salary" in page


def test_remark_can_be_changed_on_the_worker_page(engine, make_client, clock):
    worker = add_worker(engine, "Asha Devi")
    c = make_client()
    page = text(c.get(f"/workers/{worker}?edit=1"))
    assert f'action="/workers/{worker}/edit"' in page and "<option selected>Working</option>" in page
    for remark in ("On Leave", "Left", "Working"):
        assert c.post(f"/workers/{worker}/edit", data={"remark": remark}).status_code == 303
        assert f"<option selected>{remark}</option>" in text(c.get(f"/workers/{worker}?edit=1"))
        assert ("Asha Devi" in text(c.get("/attendance"))) == (remark == "Working")   # only Working is marked
    assert c.post(f"/workers/{worker}/edit", data={"remark": "Gone"}).status_code == 422
    assert c.post(f"/workers/{worker}/edit", data={"remark": "Left", "end_date": "soon"}).status_code == 422


def test_a_passed_end_date_is_not_silently_overridden(engine, make_client, clock):
    worker = add_worker(engine, remark="Left", end_date="01/12/2026")
    c = make_client()
    r = c.post(f"/workers/{worker}/edit", data={"remark": "Working", "end_date": "01/12/2026"})
    assert r.status_code == 422 and "has passed" in text(r)
    assert c.post(f"/workers/{worker}/edit", data={"remark": "Working", "end_date": ""}).status_code == 303
    assert "<option selected>Working</option>" in text(c.get(f"/workers/{worker}?edit=1"))






def test_month_view_names_sundays(engine, make_client, clock):
    worker = add_worker(engine)
    c = make_client()
    page = text(c.get(f"/attendance/{worker}"))
    assert page.count("<td>Sunday</td>") == 4 and "<td>Holiday</td>" not in page      # December 2026
    clock[0] = datetime(2026, 12, 13, 10, 0)   # today's table on a Sunday: Holiday, changeable to Working
    assert "<option selected>Holiday</option>" in text(c.get("/attendance"))
    c.post(f"/attendance/{worker}/state", data={"state": "Working"})
    assert page.count("<td>Sunday</td>") - text(c.get(f"/attendance/{worker}")).count("<td>Sunday</td>") == 1


def test_rejected_remark_keeps_the_choice_and_left_workers_keep_their_history(engine, make_client, clock):
    worker = add_worker(engine, remark="Left", end_date="01/12/2026")
    c = make_client()
    r = c.post(f"/workers/{worker}/edit", data={"remark": "On Leave", "end_date": "01/12/2026"})
    assert "<option selected>On Leave</option>" in text(r)
    assert f'href="/attendance/{worker}"' in text(c.get(f"/workers/{worker}"))
    assert c.get(f"/attendance/{worker}").status_code == 200


def test_end_date_comes_from_the_calendar_and_today_marks_the_last_day(engine, make_client, clock):
    worker = add_worker(engine, "Asha Devi")
    c = make_client()
    page = text(c.get(f"/workers/{worker}?edit=1"))
    assert 'type="date"' in page and 'data-today="2026-12-09"' in page and 'data-end="today"' in page
    # what the Today button sends: today's date from the calendar field, with the remark Left
    assert c.post(f"/workers/{worker}/edit", data={"remark": "Left", "end_date": "2026-12-09"}).status_code == 303
    assert query(engine, db.FieldValue, worker_id=worker, field="end_date")[0].value == "09/12/2026"
    page = text(c.get(f"/workers/{worker}?edit=1"))
    assert 'value="2026-12-09"' in page and "<option selected>Left</option>" in page
    assert "Asha Devi" not in text(c.get("/attendance"))
    # a later date from the calendar keeps the worker on the roster until that day
    assert c.post(f"/workers/{worker}/edit", data={"remark": "Working", "end_date": "2026-12-20"}).status_code == 303
    assert query(engine, db.FieldValue, worker_id=worker, field="end_date")[0].value == "20/12/2026"
    assert "Asha Devi" in text(c.get("/attendance"))
    # a calendar date up to today cannot be combined with Working
    r = c.post(f"/workers/{worker}/edit", data={"remark": "Working", "end_date": "2026-12-09"})
    assert r.status_code == 422 and 'value="2026-12-09"' in text(r)
    assert c.post(f"/workers/{worker}/edit", data={"remark": "Left", "end_date": "2026-02-30"}).status_code == 422


# ---------- attendance register ----------
def month_form(**days):
    """days: d3=("Working", 1, "0820", "0130") -> the fields the review table posts."""
    form = {"month": "2026-12"}
    for name, (state, shifts, *times) in days.items():
        n = name[1:]
        form.update({f"state_{n}": state, f"shifts_{n}": str(shifts)})
        form.update({f"{k}_{n}": v for k, v in zip(("in", "out", "in2", "out2"), times)})
    return form


def test_register_photo_fills_a_table_and_saves_only_on_save(engine, make_client, clock):
    clock[0] = datetime(2026, 11, 30, 10, 0)
    worker = add_worker(engine, "Test Worker")
    c = make_client()
    assert "Read the register" in text(c.get(f"/attendance/{worker}"))
    r = c.post(f"/attendance/{worker}/register", data={"month": "2026-11",
                                                       "photo": (io.BytesIO(synthetic.register()), "r.png")})
    page = text(r)
    assert r.status_code == 200, page
    assert 'name="in_2"' in page and 'value="08:20"' in page and 'value="01:30"' in page
    assert 'value="19:30"' in page and 'value="05:00"' in page and "data:image/jpeg;base64," in page
    assert query(engine, db.Attendance) == []                       # reading saves nothing


def test_register_save_counts_night_and_second_shift_and_keeps_sunday_rule(engine, make_client, clock):
    worker = add_worker(engine, current_salary="20800")
    c = make_client()
    form = month_form(d2=("Working", 1, "0820", "0130"), d3=("Working", 2, "0820", "1730", "1930", "0500"),
                      d6=("Holiday", 1, "0800", "1630"), d13=("Working", 1, "0800", "1600"), d8=("Working", 1, "", ""))
    r = c.post(f"/attendance/{worker}/register/save", data=form)
    assert r.status_code == 303 and "month=2026-12" in r.headers["Location"]
    assert {a.day.day for a in query(engine, db.Attendance)} == {2, 3, 6, 13}     # empty default days: no row
    page = text(c.get(f"/attendance/{worker}"))
    assert "17h 10m" in page and "18h 40m" in page and "not counted" in page      # night, two shifts, Sunday
    assert 'name="days" type="number" min="0" max="366" step="any" value="27"' in page   # worked Sunday not added
    edit = text(c.get(f"/attendance/{worker}/register?month=2026-12"))
    assert 'value="01:30"' in edit and 'value="19:30"' in edit


def test_register_save_is_all_or_nothing_and_stays_in_its_company(engine, make_client, clock):
    worker = add_worker(engine)
    c = make_client()
    form = month_form(d2=("Working", 1, "0820", "1730"), d3=("Working", 1, "99", "1730"))
    r = c.post(f"/attendance/{worker}/register/save", data=form)
    assert r.status_code == 422 and "not a time" in text(r) and 'href="#day3"' in text(r)
    assert query(engine, db.Attendance) == []
    assert c.post(f"/attendance/{worker}/register/save", data={**form, "month": "2019-01"}).status_code == 404   # not a month on offer
    other = make_client(company_id=2)
    assert other.post(f"/attendance/{worker}/register/save", data=month_form(d2=("Working", 1, "0820", "1730"))).status_code == 404


def test_today_table_has_a_shift_choice(engine, make_client, clock):
    worker = add_worker(engine)
    c = make_client()
    c.post(f"/attendance/{worker}/in")
    clock[0] = datetime(2026, 12, 9, 17, 30)
    c.post(f"/attendance/{worker}/out")
    assert 'name="shifts"' in text(c.get("/attendance"))
    c.post(f"/attendance/{worker}/shifts", data={"shifts": "2"})
    clock[0] = datetime(2026, 12, 9, 20, 0)
    assert "In (shift 2)" in text(c.get("/attendance"))
    c.post(f"/attendance/{worker}/in", data={"shift": "2"})
    clock[0] = datetime(2026, 12, 10, 5, 0)          # next morning
    assert "Out (yesterday&#39;s shift)" in text(c.get("/attendance"))
    c.post(f"/attendance/{worker}/lastout")
    assert query(engine, db.Attendance, day=WED.date())[0].out2_time == datetime(2026, 12, 10, 5, 0)


def test_highlighted_times_must_be_confirmed_before_saving(engine, make_client, clock):
    worker = add_worker(engine)
    c = make_client()
    form = {**month_form(d2=("Working", 1, "0820", "1730")), "check_2": "in"}
    r = c.post(f"/attendance/{worker}/register/save", data=form)
    assert r.status_code == 422 and "tick the box" in text(r) and 'name="checked"' in text(r)
    assert 'name="check_2" value="in"' in text(r) and query(engine, db.Attendance) == []
    assert c.post(f"/attendance/{worker}/register/save", data={**form, "checked": "1"}).status_code == 303


# ---------- the company list comes from the portal ----------
NO_COMPANIES = "No companies have been added for your account yet. Please ask RS Infotech to add them."


def test_dropdowns_list_only_active_portal_companies_by_name(engine, make_client):
    zed, ann = add_company(engine, name="Zed Works"), add_company(engine, name="ann traders")
    add_company(engine, name="Closed Co", active=False)
    add_company(engine, 2, "Other Tenant Ltd")
    add_worker(engine)                                   # the Workers page shows its filters once there is a worker
    c = make_client()
    start_blank(c)
    for url in ("/", "/review", "/workers", "/attendance"):
        page = text(c.get(url))
        assert page.index(f'<option value="{ann}"') < page.index(f'<option value="{zed}"'), url   # alphabetical
        assert "Closed Co" not in page and "Other Tenant" not in page, url
        assert "1 Road" not in page and "R Shah" not in page, url                               # names only


def test_a_posted_company_id_must_be_on_the_active_list(engine, make_client):
    add_company(engine)
    closed, theirs = add_company(engine, name="Closed", active=False), add_company(engine, 2, "Theirs")
    c = make_client()
    for bad in (closed, theirs, 999999, "abc", ""):
        r = c.post("/upload", data={"client_company_id": str(bad), "aadhaar": (io.BytesIO(synthetic.aadhaar()), "a.png")})
        assert r.status_code == 422 and "Choose the company first" in text(r), bad
    draft = start_blank(c)
    for bad in (closed, theirs, 999999, "abc"):
        r = c.post("/review/save", data={**record(), "draft": draft, "client_company_id": str(bad)})
        assert r.status_code == 422 and "Fix: Company" in text(r), bad
    assert query(engine, db.Worker) == []


def test_a_company_deactivated_after_upload_cannot_be_chosen_to_save(engine, make_client):
    mine = add_company(engine)
    c = make_client()
    draft = start_blank(c)
    drafts.blank(web.app.config["TMP_DIR"] / draft, {"client_company_id": mine})    # as after an upload for `mine`
    set_active(mine, False)
    r = c.post("/review/save", data={**record(), "draft": draft, "client_company_id": str(mine)})
    assert r.status_code == 422 and "Fix: Company" in text(r) and query(engine, db.Worker) == []
    assert f'<option value="{mine}"' not in text(c.get("/review"))


def test_workers_of_a_deactivated_or_vanished_company_still_display_it(engine, make_client, clock):
    kept, gone = add_company(engine, name="Kept Co"), add_company(engine, name="Gone Co")
    w_gone = add_worker(engine, "W One", client_company_id=gone)
    w_vanished = add_worker(engine, "W Three", client_company_id=424242)
    add_worker(engine, "W Two", client_company_id=kept)
    set_active(gone, False)
    c = make_client()
    for url in ("/workers", f"/workers/{w_gone}", "/workers.xlsx", "/attendance"):
        assert "Gone Co" in (cells if "xlsx" in url else text)(c.get(url)), url
    for url in ("/workers", f"/workers/{w_vanished}", "/workers.xlsx", "/attendance"):
        r = c.get(url)
        assert r.status_code == 200 and "Unknown company" in (cells if "xlsx" in url else text)(r), url
    assert c.get(f"/workers/{w_gone}/pdf").status_code == 200
    assert f'<option value="{gone}"' not in text(c.get("/workers"))                    # but it is not offered


def test_no_companies_shows_the_message_and_no_form(make_client):
    c = make_client()
    page = text(c.get("/"))
    assert NO_COMPANIES in page and 'type="file"' not in page and "<form" not in page
    assert "/companies" not in page and "Add your first" not in page
    start_blank(c)
    assert NO_COMPANIES in text(c.get("/review"))


@pytest.mark.parametrize("url", ["/", "/review", "/workers", "/attendance", "/settings"])
def test_a_portal_without_the_function_behaves_as_an_empty_list(make_client, url):
    c = make_client(portal_list=False)
    start_blank(c)
    r = c.get(url)
    assert r.status_code == 200
    assert NO_COMPANIES in text(r) or url in ("/workers", "/attendance", "/settings")


def test_a_failing_portal_function_is_treated_as_empty_and_logged(make_client, capsys):
    c = make_client()

    def broken(include_inactive=False):
        raise RuntimeError("portal database busy")
    c.environ_base["portal.sub_companies"] = broken
    r = c.get("/")
    assert r.status_code == 200 and NO_COMPANIES in text(r)
    assert "portal.sub_companies failed" in capsys.readouterr().err


def test_the_portal_list_is_asked_for_once_per_request_and_never_kept(engine, make_client):
    first = add_company(engine, name="First Co")
    c = make_client()
    for url in ("/workers", "/", "/attendance"):
        PORTAL_CALLS.clear()
        c.get(url)
        assert len(PORTAL_CALLS) == 1, url
    set_active(first, False)                                  # an admin's change shows on the very next request
    assert f'<option value="{first}"' not in text(c.get("/"))
    PORTAL_CALLS.clear()
    c.get("/accuracy")
    assert PORTAL_CALLS == []                                 # pages that need no company do not ask at all


def test_the_removed_company_pages_are_gone(make_client):
    c = make_client()
    for method, url in [("get", "/companies"), ("get", "/companies/new"), ("post", "/companies/new"),
                        ("get", "/companies/1/edit"), ("post", "/companies/1/edit"), ("post", "/companies/1/active")]:
        assert getattr(c, method)(url).status_code == 404, (method, url)


def test_settings_keeps_only_the_word_lists(make_client):
    page = text(make_client().get("/settings"))
    assert "Designation" in page and "Companies" not in page and 'aria-current="page">Settings' in page


def test_the_development_server_offers_sample_companies_one_inactive():
    import dev_server
    assert len(dev_server.sub_companies(include_inactive=True)) == 6 and len(dev_server.sub_companies()) == 5      # three of them are units of one firm


def test_the_foreign_key_left_by_the_old_companies_feature_is_removed(engine):
    """Needs a real server (TEST_DB_URL): SQLite neither enforces the key nor can drop it."""
    if engine.dialect.name == "sqlite":
        pytest.skip("MariaDB only")
    from sqlalchemy import create_engine, inspect, text as sql
    old = "worker_digitizer_client_companies"
    with engine.begin() as c:   # as the older version left it: workers must point at its own companies table
        c.execute(sql(f"DROP TABLE IF EXISTS {old}"))
        c.execute(sql(f"CREATE TABLE {old} (id INTEGER PRIMARY KEY)"))
        c.execute(sql(f"ALTER TABLE worker_digitizer_workers ADD FOREIGN KEY (client_company_id) REFERENCES {old} (id)"))
    fresh = create_engine(engine.url)   # a new process, so the start-up step runs again
    add_worker(fresh, "After Update", client_company_id=999)    # a portal id the old table never had
    assert [k["referred_table"] for k in inspect(fresh).get_foreign_keys("worker_digitizer_workers")] == []
    assert old in inspect(fresh).get_table_names()              # the old table itself is left alone
    with fresh.begin() as c:
        c.execute(sql(f"DROP TABLE {old}"))
    fresh.dispose()


def test_each_worker_gets_a_code_from_its_company(engine, make_client):
    abcd, other = add_company(engine, name="A.B.C.D. Works"), add_company(engine, name="Zed Co")
    theirs = add_company(engine, 2, "ABCD Ltd")
    add_worker(engine, "Hidden", portal_company=2, client_company_id=theirs)
    first = add_worker(engine, "First", client_company_id=abcd)
    add_worker(engine, "Zed One", client_company_id=other)
    add_worker(engine, "Second", client_company_id=abcd)
    c = make_client()
    page = text(c.get("/workers"))
    for code in ("ABCD-01", "ABCD-02", "ZEDC-01"):
        assert code in page, code
    assert "Code ABCD-01" in text(c.get(f"/workers/{first}"))
    assert "ABCD-02" in cells(c.get("/workers.xlsx")) and "ABCD-02" in text(c.get("/attendance"))
    assert "1 of 3 workers" in text(c.get("/workers?q=abcd-02"))
    assert "ABCD-01" in text(make_client(company_id=2).get("/workers"))   # each portal company counts on its own


def test_saving_shows_the_new_code_and_shared_letters_never_repeat(engine, make_client):
    one, two = add_company(engine, name="Sample Engineering"), add_company(engine, name="Sample Packaging")
    add_worker(engine, "Old", client_company_id=one)
    c = make_client()
    draft = start_blank(c)
    r = c.post("/review/save", data={**record(), "draft": draft, "client_company_id": str(two)})
    assert r.status_code == 303
    assert "Saved as worker SAMP-02" in text(c.get(r.headers["Location"]))


# ---------- view / edit on the worker page ----------
def saved_values(engine, worker):
    return {f.field: (f.value, f.status) for f in query(engine, db.FieldValue, worker_id=worker)}


def test_view_shows_and_edit_mode_edits_every_field(engine, make_client):
    mine = add_company(engine)
    worker = add_worker(engine, "Asha", client_company_id=mine)
    c = make_client()
    view = text(c.get(f"/workers/{worker}"))
    assert "<input" not in view and "<select" not in view and "?edit=1" in view
    edit = text(c.get(f"/workers/{worker}?edit=1"))
    for key, *_ in web.FIELDS:
        assert f'name="{"client_company_id" if key == "company" else key}"' in edit, key
    assert 'name="new_photo"' in edit


def test_editing_saves_only_what_changed(engine, make_client):
    mine = add_company(engine)
    worker = add_worker(engine, "Asha", client_company_id=mine, aadhaar_no="123412341234", mobile="9000000000")
    before = saved_values(engine, worker)
    c = make_client()
    page = text(c.get(f"/workers/{worker}?edit=1"))
    assert "XXXX XXXX 1234" in page and "123412341234" not in page
    form = {"name": "Asha Devi", "dob": "1-2-1990", "bank_name": "Test Bank", "mobile": "9000000000",
            "aadhaar_no": "XXXX XXXX 1234", "client_company_id": str(mine)}
    assert c.post(f"/workers/{worker}/edit", data=form).status_code == 303
    after = saved_values(engine, worker)
    assert after["name"] == ("Asha Devi", "manual") and after["dob"] == ("01/02/1990", "manual")
    assert after["bank_name"] == ("Test Bank", "manual")
    assert after["aadhaar_no"] == before["aadhaar_no"] and after["mobile"] == before["mobile"]
    assert "Changes saved" in text(c.get(f"/workers/{worker}?saved=1"))


def test_a_bad_edit_saves_nothing_and_keeps_what_was_typed(engine, make_client):
    mine, closed = add_company(engine), add_company(engine, name="Closed", active=False)
    add_worker(engine, "Other", aadhaar_no="999988887777")
    worker = add_worker(engine, "Asha", client_company_id=mine)
    before = saved_values(engine, worker)
    c = make_client()
    r = c.post(f"/workers/{worker}/edit", data={"name": "", "dob": "soon", "bank_name": "Typed Bank",
                                               "client_company_id": str(closed)})
    body = text(r)
    assert r.status_code == 422 and "cannot be left empty" in body and "Use DD/MM/YYYY" in body
    assert "Choose a company" in body and 'value="Typed Bank"' in body
    assert saved_values(engine, worker) == before
    r = c.post(f"/workers/{worker}/edit", data={"aadhaar_no": "999988887777"})
    assert r.status_code == 422 and "already saved as worker" in text(r)
    assert c.post(f"/workers/{worker}/edit",
                  data={"aadhaar_no": "999988887777", "duplicate_ok": "999988887777"}).status_code == 303


def test_correcting_the_company_gives_a_code_with_its_letters(engine, make_client):
    wrong, right = add_company(engine, name="Wrong Co"), add_company(engine, name="Right Co")
    add_worker(engine, "Already There", client_company_id=right)
    worker = add_worker(engine, "Asha", client_company_id=wrong)
    c = make_client()
    assert "Code WRON-01" in text(c.get(f"/workers/{worker}"))
    assert c.post(f"/workers/{worker}/edit", data={"client_company_id": str(right)}).status_code == 303
    assert "Code RIGH-02" in text(c.get(f"/workers/{worker}"))


def test_a_deactivated_company_can_stay_and_the_photo_can_be_replaced(engine, make_client):
    mine = add_company(engine, name="Gone Co")
    worker = add_worker(engine, "Asha", client_company_id=mine)
    set_active(mine, False)
    c = make_client()
    assert f'<option value="{mine}" selected' in text(c.get(f"/workers/{worker}?edit=1"))
    for _ in range(2):   # a second photo replaces the first
        r = c.post(f"/workers/{worker}/edit", data={"client_company_id": str(mine),
                                                   "new_photo": (io.BytesIO(synthetic.form()), "p.png")})
        assert r.status_code == 303, text(r)
    assert len(query(engine, db.Document, worker_id=worker)) == 1
    assert query(engine, db.Worker)[0].client_company_id == mine

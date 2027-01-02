"""Worker Onboarding Digitizer: the WSGI app the RS Infotech portal mounts at /worker-digitizer/.

The portal does login, sessions and access. This app reads the user from environ["portal.user"], uses the shared
environ["portal.engine"], sets no cookie, and filters every query by that user's company_id (the PORTAL company).
cv2, RapidOCR and the PDF library are imported only inside the requests that need them."""
import calendar
import io
import json
import math
import re
import sys
import tempfile
import threading
from datetime import date, timedelta
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path

from flask import Flask, Request, Response, abort, g, redirect, render_template, request, send_file, url_for
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError

from wd_core import attendance as A
from wd_core import db, drafts, invoice as I, postprocess, salary as S
from wd_core import validators as V
from wd_core.config import (EXTRA_WORDS, FIELD_BY_KEY, FIELDS, MANUAL_ONLY, MARITAL_OPTIONS, REMARKS, SLOTS,
                            load_dictionaries)
from wd_core.employment import effective_remark, end_reached

PER_PAGE = 25
MAX_FILES = 10
MAX_VALUE = 500
LEARN = ("designation", "department", "education")
LABELS = {k: c["label"] for k, c in FIELD_BY_KEY.items()}
SLOT_LABELS = {"form": "BIO-DATA form (handwritten)", "aadhaar": "Aadhaar (front and back)", "pan": "PAN card",
               "bank": "Cheque or passbook", "photo": "Worker photo"}
SOURCE_SLOT = {"aadhaar": "aadhaar", "aadhaar_back": "aadhaar", "pan": "pan", "cheque": "bank", "form": "form"}
TABS = [("upload", "Upload"), ("review", "Review"), ("workers", "Workers"), ("attendance", "Attendance"),
        ("salary", "Payments & Billing"), ("accuracy", "Accuracy"), ("settings", "Settings")]
PAY_MODES = ["Cash", "Bank transfer", "PhonePe", "Google Pay", "Other UPI", "Cheque"]
MAX_SHEET = 2 * 1024 * 1024
BIN_DAYS = 30
BUSY = "Another document is being read right now. Please try again in a minute. Nothing was lost."

ocr_lock = threading.Lock()   # one OCR job at a time: the host shares 3 CPUs and 3 GB between all sites


class _Request(Request):
    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        root = app.config["TMP_DIR"]   # large uploads spill here, not into the system temp folder
        root.mkdir(parents=True, exist_ok=True)
        return tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b", dir=root)


app = Flask(__name__)
app.request_class = _Request
app.config.update(MAX_CONTENT_LENGTH=20 * 1024 * 1024, MAX_FORM_MEMORY_SIZE=4 * 1024 * 1024,   # row pictures
                  TMP_DIR=Path(__file__).resolve().parent / "tmp" / "worker_digitizer",
                  BILLING_DIR=Path(__file__).resolve().parent / "billing_companies")
application = app


# ---------- every request ----------
@app.before_request
def gate():
    user = request.environ.get("portal.user")
    if user is None or request.environ.get("portal.db_prefix") != db.PREFIX:
        abort(500)   # the portal's gateway always sets both
    if user.get("company_id") is None:
        abort(403)
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.headers.get("X-Requested-With"):
        abort(403)   # a cross-site form cannot add this header (second CSRF layer)
    g.cid, g.uid = user["company_id"], user["id"]
    if request.endpoint != "static":
        g.db = db.session(request.environ["portal.engine"])
        purge_expired()


@app.teardown_request
def close(_exc):
    if "db" in g:
        g.db.close()


@app.after_request
def no_store(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"   # pages hold personal data
    return response


@app.context_processor
def shared():
    return {"tabs": TABS, "apps_url": request.script_root.rsplit("/", 1)[0] + "/apps", "labels": LABELS}


MESSAGES = {403: ("No access", "You cannot do that from here. Reload the page and try again."),
            404: ("Page not found", "We could not find that page or record."),
            413: ("Files too large", "One upload can be at most 20 MB. Add fewer or smaller pictures."),
            500: ("Something went wrong", "Please try again. If it keeps happening, contact RS Info Tech.")}


def _error(e):
    title, text = MESSAGES[e.code or 500]
    return render_template("message.html", title=title, text=text, tab=""), e.code or 500


for _code in MESSAGES:
    app.register_error_handler(_code, _error)


def purge_expired():
    """The app may not run background jobs, so a worker past the 30 days goes at the company's next request."""
    limit = A.now_ist() - timedelta(days=BIN_DAYS)
    old = [i for i, in g.db.query(db.DeletedWorker.worker_id).filter(
        db.DeletedWorker.company_id == g.cid, db.DeletedWorker.deleted_at <= limit)]
    if old:
        db.purge_workers(g.db, g.cid, old)


# ---------- helpers ----------
def today():
    return A.now_ist().date()


def tmp_root():
    return app.config["TMP_DIR"]


def to_dmy(text):
    """The calendar sends 2026-12-10; the app stores 10/12/2026. Anything else is returned unchanged."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text or "")
    return f"{m[3]}/{m[2]}/{m[1]}" if m else text


@app.template_filter("iso_date")
def iso_date(text):
    """10/12/2026 -> 2026-12-10 for the calendar field; empty when it is not a date."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text or ""):
        return text
    ok, norm = V.parse_date(text or "")
    return "-".join(reversed(norm.split("/"))) if ok else ""


def paged(items):
    pages = max(1, math.ceil(len(items) / PER_PAGE))
    page = min(max(1, request.args.get("page", 1, type=int)), pages)
    return items[(page - 1) * PER_PAGE:page * PER_PAGE], page, pages


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def portal_companies():
    """The client's companies from the portal, active and inactive: asked for at most once per request and kept
    only in g, so an admin's change shows on the next request. A portal without the function means none."""
    if "sub_companies" not in g:
        fetch = request.environ.get("portal.sub_companies")
        found = []
        if fetch:
            try:
                found = [c for c in fetch(include_inactive=True) if isinstance(c, dict) and "id" in c]
            except Exception as e:   # the list is for dropdowns: log it, and carry on with none
                print(f"worker-digitizer: portal.sub_companies failed: {type(e).__name__}", file=sys.stderr)
        g.sub_companies = found
    return g.sub_companies


def active_companies():
    return sorted((c for c in portal_companies() if c.get("active", True)), key=lambda c: c["name"].casefold())


def active_company(company_id):
    """The active company with this id, or None. The form's number is never trusted on its own."""
    return next((c for c in active_companies() if c["id"] == company_id), None) if company_id else None


def company_name(company_id):
    """The name to show for a saved worker: inactive companies still show, a vanished one reads Unknown."""
    if not company_id:
        return ""
    found = next((c for c in portal_companies() if c["id"] == company_id), None)
    return found["name"] if found else "Unknown company"


def known_company(company_id):
    return next((c["name"] for c in portal_companies() if c["id"] == company_id), None)


def give_codes():
    db.assign_codes(g.db, g.cid, known_company)


def own_worker(worker_id):
    give_codes()
    found = db.worker_records(g.db, g.cid, today(), worker_id, company_name)
    return found[0] if found else abort(404)


def own_words():
    words = {}
    for w in g.db.query(db.DictionaryWord).filter_by(company_id=g.cid).order_by(db.DictionaryWord.value):
        words.setdefault(w.list_name, []).append(w.value)
    EXTRA_WORDS.set(words)
    return words


# ---------- upload ----------
def upload_page(error=None, chosen=None, status=200):
    return render_template("upload.html", tab="upload", companies=active_companies(), slots=SLOTS,
                           slot_labels=SLOT_LABELS, error=error, chosen=chosen,
                           waiting=drafts.current(tmp_root(), g.cid, g.uid)[1] is not None), status


@app.get("/")
def upload():
    return upload_page(chosen=request.args.get("company", type=int))


@app.post("/upload")
def upload_read():
    drafts.sweep(tmp_root())
    company = active_company(to_int(request.form.get("client_company_id")))
    if company is None:
        return upload_page("Choose the company first.", status=422)
    files = {s: [f for f in request.files.getlist(s) if f.filename] for s in SLOTS}
    count = sum(len(v) for v in files.values())
    if not count:
        return upload_page("Add at least one document first. To type everything by hand, open Review and "
                           "start a blank record.", company["id"], 422)
    if count > MAX_FILES:
        return upload_page(f"Add at most {MAX_FILES} pictures at a time.", company["id"], 422)
    if not ocr_lock.acquire(blocking=False):
        return upload_page(BUSY, company["id"], 503)
    try:
        drafts.discard(tmp_root(), g.cid, g.uid)   # nothing from the previous worker may carry over
        folder = drafts.new(tmp_root(), g.cid, g.uid)
        paths, warnings = drafts.stage(folder, files)
        own_words()
        from wd_core import ocr, pipeline
        try:
            if not ocr.available():
                warnings.append("Automatic reading is not working on the server. Type the values by hand.")
            result = pipeline.process(paths)
            drafts.store(folder, result, paths, warnings, {"client_company_id": company["id"]})
        finally:
            ocr.forget()
    finally:
        ocr_lock.release()
    return redirect(url_for("review"), 303)


# ---------- review ----------
def current_values(data):
    fields, edits = data["fields"], data["edits"]
    values = {k: edits.get(k, fields[k]["value"] or ("Working" if k == "remark" else "")) for k, *_ in FIELDS}
    if end_reached(values["end_date"]):
        values["remark"] = "Left"   # End date reached: the remark is Left automatically
    perm = values["permanent_address"].strip()
    same = edits.get("_same_addr", bool(perm) and perm == (fields["temp_address"]["value"] or "").strip())
    if same:
        values["temp_address"] = perm
    return values, same


def state_of(key, field, value, required):
    """What the label next to a field says."""
    changed = value.strip() != (field["value"] or "").strip()
    if not value.strip():
        return "attention" if required else "missing"
    if changed:
        return "manual"
    return "attention" if field["notes"] else field["status"]


def source_picture(data, key):
    field = data["fields"][key]
    names = data["images"].get(SOURCE_SLOT.get(field["source"]), [])
    if field["source"] == "form" or not names:
        return None
    doc = field["source_document"] or ""
    index = int(doc.split("#")[1]) - 1 if "#" in doc else 0
    return names[min(index, len(names) - 1)]


def review_page(data, errors=None, field_errors=None, duplicate=None, status=200):
    if data is None:
        saved = request.args.get("saved", type=int)
        done = db.worker_records(g.db, g.cid, today(), saved, company_name) if saved else []
        return render_template("review_empty.html", tab="review", saved=done[0] if done else None,
                               expired=request.args.get("expired")), status
    own_words()
    fields = data["fields"]
    values, same = current_values(data)
    chosen = to_int(data["edits"].get("client_company_id"))
    options = active_companies()
    required = {k for k, *_ in FIELDS if FIELD_BY_KEY[k]["required"]} | {"company"}
    order = [k for k, *_ in FIELDS if k not in MANUAL_ONLY + ["temp_address", "company"]]
    order.insert(order.index("permanent_address") + 1, "temp_address")
    groups = {"fix": [], "check": [], "rest": []}
    for key in order:   # grouped by what was read, so a field never jumps while you edit it
        f = fields[key]
        name = "fix" if f["notes"] or (not f["value"] and key in required) else \
            "check" if f["status"] == "needs_confirmation" else "rest"
        groups[name].append(key)
    info = {}
    for key, *_ in FIELDS:
        f = fields[key]
        info[key] = {"cfg": FIELD_BY_KEY[key], "value": values[key], "auto": f["value"] or "",
                     "required": key in required, "state": state_of(key, f, values[key], key in required),
                     "notes": f["notes"], "source": f["source"] if values[key] == (f["value"] or "") else None,
                     "crop": data["crops"].get(key) if f["source"] in (None, "form") else None,
                     "picture": source_picture(data, key), "error": (field_errors or {}).get(key)}
    return render_template(
        "review.html", tab="review", data=data, info=info, groups=groups, manual_only=MANUAL_ONLY,
        companies=options, chosen=chosen, same=same, errors=errors or [], company_error=(field_errors or {}).get("company"),
        duplicate=duplicate or duplicate_of(values["aadhaar_no"]), learn=LEARN, remarks=REMARKS,
        marital=MARITAL_OPTIONS, left=end_reached(values["end_date"]), age=postprocess.age_warning(values["dob"]),
        saved=request.args.get("saved", type=int)), status


def duplicate_of(aadhaar):
    number = V.aadhaar(aadhaar)[1] if aadhaar else ""
    if not number:
        return None
    found = [i for i, in g.db.query(db.FieldValue.worker_id).filter_by(company_id=g.cid, field="aadhaar_no",
                                                                        value=aadhaar)]
    for binned in (False, True):   # a saved worker first, then one waiting in the Bin
        for worker_id in found:
            records = db.worker_records(g.db, g.cid, today(), worker_id, deleted=binned)
            if records:
                return {"worker": worker_id, "number": aadhaar, "binned": binned,
                        "code": records[0]["code"] + (" (in the Bin)" if binned else "")}
    return None


@app.get("/review")
def review():
    return review_page(drafts.current(tmp_root(), g.cid, g.uid)[1])


@app.post("/review/blank")
def review_blank():
    drafts.discard(tmp_root(), g.cid, g.uid)
    drafts.blank(drafts.new(tmp_root(), g.cid, g.uid))
    return redirect(url_for("review"), 303)


@app.post("/review/discard")
def review_discard():
    drafts.discard(tmp_root(), g.cid, g.uid)
    return redirect(url_for("review"), 303)


@app.get("/review/file/<name>")
def review_file(name):
    folder = drafts.current(tmp_root(), g.cid, g.uid)[0]
    if folder is None or not re.fullmatch(r"[a-z0-9_]+\.(jpg|png)", name) or not (folder / name).is_file():
        abort(404)
    return send_file(folder / name)


def face_photo(upload_):
    """An uploaded picture -> (JPEG bytes, cropped to the face when one is found, None) or (None, problem)."""
    try:
        raw = drafts.jpeg(upload_.stream, 1200)
    except ValueError:
        return None, "That photo could not be read. Choose a JPG or PNG picture."
    import cv2
    import numpy as np
    from wd_core.photo import crop_face
    crop = crop_face(cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR), min_blur=0)[0]
    return (raw if crop is None else cv2.imencode(".jpg", crop)[1].tobytes()), None


def keep_photo(folder, data):
    """A new photo posted with the form replaces the draft's photo."""
    upload_ = request.files.get("new_photo")
    if not upload_ or not upload_.filename:
        return None
    picture, problem = face_photo(upload_)
    if problem:
        return problem
    (folder / "photo.jpg").write_bytes(picture)
    data["photo"] = {"file": "photo.jpg", "label": "uploaded photo"}
    return None


@app.post("/review/save")
def review_save():
    form = request.form
    typed = {k: form.get(k, "").strip() for k, *_ in FIELDS if k != "company"}
    typed["client_company_id"] = to_int(form.get("client_company_id"))
    typed["_same_addr"] = bool(form.get("same_addr"))
    folder, data = drafts.current(tmp_root(), g.cid, g.uid)
    if data is None:   # swept after an hour: keep what was typed
        folder = drafts.new(tmp_root(), g.cid, g.uid)
        drafts.blank(folder, typed)
        return redirect(url_for("review", expired=1), 303)
    if form.get("draft") != data["id"]:
        return render_template("message.html", tab="review", title="Not saved",
                               text="A newer upload replaced this record, so nothing was saved. Open Review to "
                                    "check the new one."), 409
    if typed["_same_addr"]:
        typed["temp_address"] = typed.get("permanent_address", "")
    data["edits"] = typed
    photo_error = keep_photo(folder, data)
    drafts.write(folder, data)

    fields = data["fields"]
    final = {}
    for key, *_ in FIELDS:
        if key == "company":
            continue
        f, value = fields[key], typed.get(key, "")
        if value != (f["value"] or "").strip():
            final[key] = {"value": value, "source": "manual" if value else None,
                          "status": "manual" if value else "missing", "confidence": 0.0}
        else:
            final[key] = {"value": value, "source": f["source"], "status": f["status"], "confidence": f["confidence"]}
    if typed["_same_addr"]:
        final["temp_address"] = dict(final["permanent_address"], source="same as permanent")

    field_errors = {}
    for key, v in final.items():
        if len(v["value"]) > MAX_VALUE:
            field_errors[key] = f"Use at most {MAX_VALUE} characters."
        elif FIELD_BY_KEY[key]["required"] and not v["value"]:
            field_errors[key] = f"{LABELS[key]} is required."
    for key in ("start_date", "end_date"):   # stored as DD/MM/YYYY
        if final[key]["value"]:
            ok, norm = V.parse_date(final[key]["value"])
            if ok:
                final[key]["value"] = norm
            else:
                field_errors[key] = "Use DD/MM/YYYY."
    if final["marital_status"]["value"] not in [""] + MARITAL_OPTIONS:
        field_errors["marital_status"] = "Choose from the list."
    final["remark"]["value"] = effective_remark(final["remark"]["value"], final["end_date"]["value"], today())
    company = active_company(typed["client_company_id"])   # must be on the portal's active list
    if company is None:
        field_errors["company"] = "Choose a company."

    errors = []
    if photo_error:
        errors.append(photo_error)
    if field_errors:
        errors.append("Not saved yet. Fix: " + ", ".join(LABELS[k] for k in field_errors) + ".")
    if not form.get("consent"):
        errors.append("Not saved yet. Tick the permission box.")
    duplicate = duplicate_of(final["aadhaar_no"]["value"])
    if duplicate and form.get("duplicate_ok") != duplicate["number"]:
        errors.append(f"This Aadhaar number is already saved as worker {duplicate['code']}. "
                      "Tick the box above Save if you want a second record.")
    if errors:
        return review_page(data, errors, field_errors, duplicate, 422)

    worker = db.Worker(company_id=g.cid, client_company_id=company["id"], consent=True)
    g.db.add(worker)
    g.db.flush()
    if data["photo"] and (folder / data["photo"]["file"]).is_file():
        small = drafts.jpeg(io.BytesIO((folder / data["photo"]["file"]).read_bytes()), 400, 85)
        g.db.add(db.Document(company_id=g.cid, worker_id=worker.id, type="photo", data=small))
    words = own_words()
    for key, v in final.items():
        g.db.add(db.FieldValue(company_id=g.cid, worker_id=worker.id, field=key, value=v["value"],
                               source=v["source"], status=v["status"], confidence=v["confidence"]))
        auto = fields[key]
        if auto["value"]:   # corrections log: no personal values, only whether it changed
            found = [c for c in data["candidates"] if c["field"] == key and c["source"] == auto["source"]]
            engine = f"{auto['source']}/{found[0]['via']}" if found else auto["source"]
            g.db.add(db.Correction(company_id=g.cid, field=key, source=engine, confidence=auto["confidence"],
                                   was_changed=v["value"].strip() != auto["value"].strip()))
        value = v["value"]
        if key in LEARN and value and len(value) <= 80 and form.get(f"learn_{key}") \
                and value.lower() not in [x.lower() for x in load_dictionaries()[key]] \
                and value not in words.get(key, []):
            g.db.add(db.DictionaryWord(company_id=g.cid, list_name=key, value=value))
    worker_id = worker.id
    g.db.commit()
    give_codes()
    drafts.discard(tmp_root(), g.cid, g.uid)
    return redirect(url_for("review", saved=worker_id), 303)


# ---------- workers ----------
def filtered_workers():
    """shortcut: filters in Python over one company's workers; move into SQL if a company passes a few thousand."""
    give_codes()
    records = db.worker_records(g.db, g.cid, today(), company_name=company_name)
    total = len(records)
    for r in records:
        r["incomplete"] = any(FIELD_BY_KEY[k]["required"] and not r["values"].get(k) for k, *_ in FIELDS)
        r["unconfirmed"] = sum(1 for s in r["status"].values() if s == "needs_confirmation")
    args = request.args
    f = {"q": args.get("q", "").strip(), "remark": [x for x in args.getlist("remark") if x in REMARKS],
         "client": args.get("client", type=int), "incomplete": args.get("incomplete"),
         "unconfirmed": args.get("unconfirmed"), "reveal": args.get("reveal")}
    if f["q"]:
        q = f["q"].lower()
        records = [r for r in records if q in " ".join(
            [r["code"]] + [V.mask_aadhaar(v) if k == "aadhaar_no" else v for k, v in r["values"].items()]).lower()]
    if f["remark"]:
        records = [r for r in records if r["values"]["remark"] in f["remark"]]
    if f["client"]:
        records = [r for r in records if r["client_company_id"] == f["client"]]
    if f["incomplete"]:
        records = [r for r in records if r["incomplete"]]
    if f["unconfirmed"]:
        records = [r for r in records if r["unconfirmed"]]
    return records, total, f


@app.get("/workers")
def workers():
    records, total, f = filtered_workers()
    shown, page, pages = paged(records)
    return render_template("workers.html", tab="workers", records=shown, found=len(records), total=total, f=f,
                           page=page, pages=pages, companies=active_companies(), remarks=REMARKS)


def excel(filename, tables):
    """A download of one or more lists. tables: [(sheet name, headings, rows)]."""
    return xlsx_file(filename, S.table_xlsx(tables))


def xlsx_file(filename, data):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    return Response(data, mimetype=S.XLSX, headers={"Content-Disposition": f"attachment; filename={safe}"})


@app.get("/workers.xlsx")
def workers_xlsx():
    records, _total, f = filtered_workers()
    rows = []
    for r in records:
        row = dict(r["values"])
        if not f["reveal"]:
            row["aadhaar_no"] = V.mask_aadhaar(row.get("aadhaar_no", ""))
        rows.append([r["code"]] + [row.get(k, "") for k, *_ in FIELDS])
    return excel("workers.xlsx", [("Workers", ["Code"] + [LABELS[k] for k, *_ in FIELDS], rows)])


def photo_of(worker_id):
    doc = g.db.query(db.Document).filter_by(company_id=g.cid, worker_id=worker_id, type="photo").first()
    return doc.data if doc else None


def worker_page(record, errors=None, duplicate=None, status=200):
    """View mode shows the record; edit mode (?edit=1, or after a refused save) is one form for all of it."""
    from wd_core.pdf import FULL_WIDTH, SECTIONS
    reveal = request.args.get("reveal")
    values = dict(record["values"])
    if not reveal:
        values["aadhaar_no"] = V.mask_aadhaar(values.get("aadhaar_no", ""))
    editing = errors is not None or request.args.get("edit") == "1"
    options, chosen = [], record["client_company_id"]
    if editing:
        options = active_companies()
        if chosen and not any(c["id"] == chosen for c in options):
            options.append({"id": chosen, "name": record["company"]})   # deactivated: may stay as it is
        if errors is not None:
            values.update({k: v for k, v in request.form.items() if k in FIELD_BY_KEY})
            chosen = to_int(request.form.get("client_company_id")) or chosen
    name = record["values"].get("name") or "Worker " + record["code"]
    return render_template("worker.html", tab="workers", w=record, name=name, values=values, reveal=reveal,
                           editing=editing, errors=errors or {}, duplicate=duplicate, companies=options,
                           chosen=chosen, sections=SECTIONS, wide=FULL_WIDTH, remarks=REMARKS,
                           marital=MARITAL_OPTIONS, has_photo=photo_of(record["id"]) is not None,
                           saved=request.args.get("saved"), today_iso=today().isoformat()), status


@app.get("/workers/<int:worker_id>")
def worker(worker_id):
    return worker_page(own_worker(worker_id))


@app.get("/workers/<int:worker_id>/photo")
def worker_photo(worker_id):
    own_worker(worker_id)
    data = photo_of(worker_id) or abort(404)
    return Response(data, mimetype="image/jpeg")


@app.get("/workers/<int:worker_id>/pdf")
def worker_pdf(worker_id):
    record = own_worker(worker_id)
    from wd_core.pdf import build_pdf
    data = build_pdf({k: record["values"].get(k, "") for k, *_ in FIELDS}, LABELS, photo_of(worker_id), record["code"],
                     mask=None if request.args.get("reveal") else V.mask_aadhaar)
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=worker_{re.sub('[^A-Za-z0-9-]', '', record['code']) or worker_id}.pdf"})


def edited_values(record, form):
    """({field: new value}, {field: problem}) for what the edit form changed. A value left alone keeps its
    status; a field that is not sent is not touched."""
    old, changes, errors = record["values"], {}, {}
    for key, *_ in FIELDS:
        if key == "company" or key not in form:
            continue
        value = form[key].strip()
        if key == "end_date":
            value = to_dmy(value)
        if key == "aadhaar_no" and value == V.mask_aadhaar(old.get(key, "")):
            continue   # the masked number was sent back untouched
        if value == old.get(key, ""):
            continue
        changes[key] = value
        if len(value) > MAX_VALUE:
            errors[key] = f"Use at most {MAX_VALUE} characters."
        elif not value and FIELD_BY_KEY[key]["required"]:
            errors[key] = f"{LABELS[key]} cannot be left empty."
        elif value and FIELD_BY_KEY[key]["type"] == "date":
            ok, norm = V.parse_date(value)
            if ok and len(value) <= 20:
                changes[key] = norm
            else:
                errors[key] = "Use DD/MM/YYYY."
        elif value and key == "current_salary" and A.parse_amount(value) is None:
            errors[key] = "Enter the salary as a number."
        elif value and key == "marital_status" and value not in MARITAL_OPTIONS:
            errors[key] = "Choose from the list."
        elif key == "remark" and value not in REMARKS:
            errors[key] = "Choose Working, On Leave or Left."
    if ("remark" in changes or "end_date" in changes) and not errors.keys() & {"remark", "end_date"}:
        remark = form.get("remark", old.get("remark"))
        end = changes.get("end_date", old.get("end_date", ""))
        if remark != "Left" and end and end_reached(end, today()):   # it would silently stay Left
            errors["remark"] = (f"The end date {end} has passed, so this worker counts as Left. "
                                "Clear the end date or enter a later one, then save.")
        changes["remark"] = remark
    return changes, errors


@app.post("/workers/<int:worker_id>/edit")
def worker_edit(worker_id):
    record = own_worker(worker_id)
    changes, errors = edited_values(record, request.form)
    company = None
    if "client_company_id" in request.form:
        wanted = to_int(request.form["client_company_id"])
        if wanted != record["client_company_id"]:
            company = active_company(wanted)
            if company is None:
                errors["company"] = "Choose a company."
    duplicate = duplicate_of(changes["aadhaar_no"]) if changes.get("aadhaar_no") else None
    if duplicate and request.form.get("duplicate_ok") != duplicate["number"]:
        errors["aadhaar_no"] = f"This Aadhaar number is already saved as worker {duplicate['code']}."
    picture, upload_ = None, request.files.get("new_photo")
    if upload_ and upload_.filename:
        picture, problem = face_photo(upload_)
        if problem:
            errors["photo"] = problem
    if errors:
        return worker_page(record, errors, duplicate, 422)

    if company:   # a corrected company gets a code with its own letters
        g.db.query(db.Worker).filter_by(id=worker_id, company_id=g.cid).update({"client_company_id": company["id"]})
        code = g.db.query(db.WorkerCode).filter_by(worker_id=worker_id, company_id=g.cid).first()
        if code and code.prefix != db.code_prefix(company["name"]):
            g.db.delete(code)
    if picture:
        g.db.query(db.Document).filter_by(company_id=g.cid, worker_id=worker_id, type="photo").delete()
        g.db.add(db.Document(company_id=g.cid, worker_id=worker_id, type="photo",
                             data=drafts.jpeg(io.BytesIO(picture), 400, 85)))
    A.save_field_values(g.db, g.cid, worker_id, changes)   # commits the company and photo too
    give_codes()
    return redirect(url_for("worker", worker_id=worker_id, saved=1), 303)


def bin_rows():
    """The workers in this company's Bin, newest deletion first."""
    when = {d.worker_id: d.deleted_at for d in g.db.query(db.DeletedWorker).filter_by(company_id=g.cid)}
    records = db.worker_records(g.db, g.cid, today(), company_name=company_name, deleted=True)
    rows = [dict(r, deleted_at=when[r["id"]], days_left=BIN_DAYS - (today() - when[r["id"]].date()).days)
            for r in records]
    return sorted(rows, key=lambda r: r["deleted_at"], reverse=True)


@app.get("/settings")
def settings():
    own = own_words()
    return render_template("settings.html", tab="settings", words=load_dictionaries(), own=own, binned=bin_rows(),
                           bin_days=BIN_DAYS, done=request.args.get("done"))


@app.get("/bin.xlsx")
def bin_xlsx():
    rows = [[r["code"], r["values"].get("name", ""), r["company"], r["deleted_at"].strftime("%d/%m/%Y"),
             max(r["days_left"], 0)] for r in bin_rows()]
    return excel("bin.xlsx", [("Bin", ["Code", "Name", "Company", "Deleted on", "Days left"], rows)])


@app.post("/workers/<int:worker_id>/delete")
def worker_delete(worker_id):
    own_worker(worker_id)   # 404 for another company's worker and for one already in the Bin
    g.db.add(db.DeletedWorker(worker_id=worker_id, company_id=g.cid, deleted_at=A.now_ist(), deleted_by=g.uid))
    g.db.commit()
    return redirect(url_for("workers", deleted=1), 303)


def binned_worker(worker_id):
    return g.db.query(db.DeletedWorker).filter_by(worker_id=worker_id, company_id=g.cid).first() or abort(404)


@app.post("/bin/<int:worker_id>/restore")
def bin_restore(worker_id):
    g.db.delete(binned_worker(worker_id))
    g.db.commit()
    return redirect(url_for("settings", done="restored", _anchor="bin"), 303)


@app.post("/bin/<int:worker_id>/delete")
def bin_delete(worker_id):
    binned_worker(worker_id)
    db.purge_workers(g.db, g.cid, [worker_id])
    return redirect(url_for("settings", done="removed", _anchor="bin"), 303)


@app.post("/bin/empty")
def bin_empty():
    # only the workers that were on the page when the button was pressed
    db.purge_workers(g.db, g.cid, [i for i in map(to_int, request.form.getlist("worker")) if i])
    return redirect(url_for("settings", done="removed", _anchor="bin"), 303)


@app.get("/settings.xlsx")
def settings_xlsx():
    own = own_words()
    return excel("word-lists.xlsx", [(name.capitalize(), ["Word", "Added by you"],
                                      [[v, "Yes" if v in own.get(name, []) else ""] for v in values])
                                     for name, values in load_dictionaries().items()])


# ---------- attendance ----------
def today_rows(workers_, day):
    rows, now = [], A.now_ist()
    for w in workers_:
        r = A.get_day(g.db, g.cid, w["id"], day)
        times = (r.in_time, r.out_time, r.in2_time, r.out2_time) if r else (None,) * 4
        hours = A.day_hours(*times)
        rows.append(dict(w, type=A.day_type_of(r, day), t_in=times[0], t_out=times[1], t_in2=times[2],
                         t_out2=times[3], shifts=2 if times[2] or (r and r.shifts == 2) else 1,
                         night=A.open_night_shift(g.db, g.cid, w["id"], now),
                         hours=None if hours is None else A.show_hours(hours)))
    return rows


@app.get("/attendance")
def attendance():
    day = today()
    client = request.args.get("client", type=int)
    give_codes()
    shown, page, pages = paged(A.roster(g.db, g.cid, client, day, company_name=company_name))
    return render_template("attendance.html", tab="attendance", rows=today_rows(shown, day), today=day, client=client,
                           page=page, pages=pages, companies=active_companies(), day_types=A.DAY_TYPES,
                           first=(page - 1) * PER_PAGE + 1)


@app.get("/attendance.xlsx")
def attendance_xlsx():
    day = today()
    give_codes()
    found = A.roster(g.db, g.cid, request.args.get("client", type=int), day, company_name=company_name)
    rows = [[n, w["code"], w["name"], w["company"], day.strftime("%d/%m/%Y"), day.strftime("%a"), w["type"],
             hhmm(w["t_in"]), hhmm(w["t_out"]), hhmm(w["t_in2"]), hhmm(w["t_out2"]), w["hours"] or "", w["shifts"]]
            for n, w in enumerate(today_rows(found, day), 1)]
    return excel(f"attendance-{day.isoformat()}.xlsx", [("Today", [
        "No.", "Code", "Worker", "Company", "Date", "Day", "State", "In", "Out", "In 2", "Out 2", "Hours", "Shift"], rows)])


@app.post("/attendance/<int:worker_id>/<any(in, out, clear, state, shifts, lastout):action>")
def attendance_tap(worker_id, action):
    own_worker(worker_id)
    now = A.now_ist()
    shift = 2 if request.form.get("shift") == "2" else 1
    if action == "in":
        A.mark_in(g.db, g.cid, worker_id, now, shift)
    elif action == "out":
        A.mark_out(g.db, g.cid, worker_id, now, shift)
    elif action == "lastout":   # a night shift that began yesterday
        night = A.open_night_shift(g.db, g.cid, worker_id, now)
        if night:
            A.mark_out(g.db, g.cid, worker_id, now, night[0], night[1].date())
    elif action == "shifts":
        A.set_shifts(g.db, g.cid, worker_id, now.date(), to_int(request.form.get("shifts")))
    elif action == "clear":
        A.clear_taps(g.db, g.cid, worker_id, now.date())
    else:
        A.set_day_type(g.db, g.cid, worker_id, now.date(), request.form.get("state"))
    return redirect(url_for("attendance", client=to_int(request.form.get("client")),
                            page=to_int(request.form.get("page"))), 303)


def months_back(day, n=12):
    out = [(day.year, day.month)]
    while len(out) < n:
        y, m = out[-1]
        out.append((y, m - 1) if m > 1 else (y - 1, 12))
    return out


def number(text, default, highest):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return default
    return value if 0 <= value <= highest else default


def month_rows(days, hours_per_day, day):
    rows = []
    for d in days:
        h, over = d["hours"], ""
        if d["type"] == "Working" and h:
            over = A.show_hours(max(0.0, h - hours_per_day))
        elif h:
            over = "not counted"
        if (d["in"] and not d["out"]) or (d["in2"] and not d["out2"]):
            note = "Out not recorded" if d["day"] < day else "In progress"
        else:
            note = A.show_hours(h) if h is not None else ""
        rows.append(dict(d, note=note, over=over))
    return rows


def working_days(days):
    # a Sunday switched to Working is paid, but it is not one of the days the monthly salary is divided by
    return sum(1 for d in days if d["type"] == "Working" and d["day"].weekday() != 6)


@app.route("/attendance/<int:worker_id>", methods=["GET", "POST"])
def attendance_month(worker_id):
    record = own_worker(worker_id)
    day = today()
    months = months_back(day)
    year, month = chosen_month()
    days = A.month_days(g.db, g.cid, worker_id, year, month)
    saved_hours, saved_rate = A.get_pay_setting(g.db, g.cid, worker_id)
    salary_text = request.form.get("salary", record["values"].get("current_salary", "")).strip()[:MAX_VALUE]
    divide = number(request.form.get("days"), float(working_days(days)), 366)
    hours_per_day = number(request.form.get("hours"), saved_hours, 24)
    rate = number(request.form.get("rate"), saved_rate, 10)
    salary = A.parse_amount(salary_text)
    message = error = None
    if request.method == "POST" and request.form.get("action") == "save":
        if salary_text and salary is None:
            error = "Enter the salary as a number."
        else:
            A.save_field_values(g.db, g.cid, worker_id, {"current_salary": salary_text})
            A.save_pay_setting(g.db, g.cid, worker_id, hours_per_day, rate)
            message = "Saved. The salary is now this worker's current salary everywhere."
    pay = A.pay_summary([(d["type"], d["hours"]) for d in days], salary, divide, hours_per_day, rate)
    return render_template(
        "month.html", tab="attendance", w=record, rows=month_rows(days, hours_per_day, day), pay=pay,
        salary_text=salary_text, salary=salary, divide=divide, hours_per_day=hours_per_day, rate=rate,
        month=f"{year}-{month:02d}", show=A.show_hours,
        months=[(f"{y}-{m:02d}", f"{calendar.month_name[m]} {y}") for y, m in months], message=message,
        error=error, saved=request.args.get("saved")), 422 if error else 200


@app.get("/attendance/<int:worker_id>.xlsx")
def attendance_month_xlsx(worker_id):
    record = own_worker(worker_id)
    year, month = chosen_month()
    days = A.month_days(g.db, g.cid, worker_id, year, month)
    hours_per_day, rate = A.get_pay_setting(g.db, g.cid, worker_id)
    salary = A.parse_amount(record["values"].get("current_salary", ""))
    pay = A.pay_summary([(d["type"], d["hours"]) for d in days], salary, working_days(days), hours_per_day, rate)
    rows = [[d["day"].strftime("%d/%m/%Y"), d["day"].strftime("%a"), d["type"], hhmm(d["in"]), hhmm(d["out"]),
             hhmm(d["in2"]), hhmm(d["out2"]), d["note"], d["over"]] for d in month_rows(days, hours_per_day, today())]
    summary = [["Code", record["code"]], ["Name", record["values"].get("name", "")], ["Company", record["company"]],
               ["Monthly salary", salary], ["Days to divide by", working_days(days)], ["Hours per day", hours_per_day],
               ["Overtime rate", rate], ["Pay per hour", pay["hourly"]], ["Hours worked", pay["working_hours"]],
               ["Overtime hours", pay["overtime_hours"]], ["Overtime pay", pay["overtime_pay"]]]
    return excel(f"attendance-{record['code']}-{year}-{month:02d}.xlsx", [
        ("Days", ["Date", "Day", "State", "In", "Out", "In 2", "Out 2", "Hours", "Overtime"], rows),
        ("Salary and overtime", ["Item", "Value"], summary)])


# ---------- register photo -> review table -> save ----------
def hhmm(value):
    return value.strftime("%H:%M") if value else ""


def register_page(record, year, month, rows, header="", notes=(), errors=None, status=200):
    return render_template("register.html", tab="attendance", w=record, rows=rows, header=header, notes=notes,
                           errors=errors or {}, month=f"{year}-{month:02d}", day_types=A.DAY_TYPES,
                           title=f"{calendar.month_name[month]} {year}"), status


def chosen_month():
    months = months_back(today())
    wanted = request.values.get("month", "")
    return next((m for m in months if f"{m[0]}-{m[1]:02d}" == wanted), months[0])


def review_rows(days, read):
    """The table's rows: what is saved, with whatever the photo shows laid over it."""
    rows = []
    for n, d in enumerate(days, 1):
        saved = {"in": hhmm(d["in"]), "out": hhmm(d["out"]), "in2": hhmm(d["in2"]), "out2": hhmm(d["out2"])}
        row = dict(saved, day=d["day"], state=d["type"], shifts=d["shifts"], check=[], image="", was=[], holiday=False)
        photo = read["days"].get(n) if read else None
        if photo:
            row.update(image=photo["image"], check=photo["check"], holiday=photo["holiday"])
            for key in saved:
                if photo[key]:
                    row[key] = f"{photo[key][:2]}:{photo[key][2:]}"
                    if saved[key] and saved[key] != row[key]:
                        row["was"].append(f"{key.replace('2', ' (shift 2)').title()} was saved as {saved[key]}")
            if row["in2"]:
                row["shifts"] = 2
            if photo["holiday"] and not saved["in"]:
                row["state"] = "Holiday"
        rows.append(row)
    return rows


@app.get("/attendance/<int:worker_id>/register")
def register_edit(worker_id):
    record = own_worker(worker_id)
    year, month = chosen_month()
    days = A.month_days(g.db, g.cid, worker_id, year, month)
    return register_page(record, year, month, review_rows(days, None))


@app.post("/attendance/<int:worker_id>/register")
def register_read(worker_id):
    record = own_worker(worker_id)
    year, month = chosen_month()
    days = A.month_days(g.db, g.cid, worker_id, year, month)
    files = [f for f in request.files.getlist("photo") if f.filename]
    problem = None
    if not files:
        problem = "Choose or take a photo of the register page first."
    elif not ocr_lock.acquire(blocking=False):
        problem = BUSY
    else:
        try:
            from wd_core import register
            import cv2
            import numpy as np
            try:
                picture = drafts.jpeg(files[0].stream)
            except ValueError:
                picture = None
            found = register.read(cv2.imdecode(np.frombuffer(picture, np.uint8), cv2.IMREAD_COLOR), year, month) \
                if picture else None
        finally:
            ocr_lock.release()
        if found is None:
            problem = ("The rows could not be read from that picture. Photograph the whole page from straight "
                       "above in good light, or enter the times by hand below.")
    if problem:
        return register_page(record, year, month, review_rows(days, None), notes=[problem], status=422)
    notes = [found["warning"]] if found["warning"] else []
    return register_page(record, year, month, review_rows(days, found), found["header"], notes)


@app.post("/attendance/<int:worker_id>/register/save")
def register_save(worker_id):
    record = own_worker(worker_id)
    year, month = chosen_month()
    if request.form.get("month") != f"{year}-{month:02d}":
        abort(404)   # never write one month's table into another
    form = request.form
    entries, rows, errors = [], [], {}
    for d in A.month_days(g.db, g.cid, worker_id, year, month):
        n = d["day"].day
        if f"state_{n}" not in form:   # a day the form did not send is left alone
            continue
        state = form[f"state_{n}"] if form[f"state_{n}"] in A.DAY_TYPES else d["type"]
        shifts = 2 if form.get(f"shifts_{n}") == "2" else 1
        typed = {k: form.get(f"{k}_{n}", "").strip()[:8] for k in ("in", "out", "in2", "out2")}
        if shifts == 1:
            typed["in2"] = typed["out2"] = ""
        times, error = A.place_times(d["day"], typed["in"], typed["out"], typed["in2"], typed["out2"])
        if error:
            errors[n] = error
        image = form.get(f"image_{n}", "")
        doubts = [k for k in form.get(f"check_{n}", "").split(",") if k in typed]   # keep the highlights on a retry
        rows.append(dict(typed, day=d["day"], state=state, shifts=shifts, check=doubts, was=[], holiday=False,
                         image=image if image.startswith("data:image/jpeg;base64,") else ""))
        entries.append((d["day"], state, shifts, times))
    unconfirmed = any(r["check"] for r in rows) and not form.get("checked")
    if errors or unconfirmed:
        header = form.get("header", "")
        note = "Nothing was saved yet. Fix the days marked below." if errors else \
            "Nothing was saved yet. Compare the highlighted times with the register, then tick the box above Save month."
        return register_page(record, year, month, rows, header if header.startswith("data:image/jpeg;base64,") else "",
                             [note], errors, 422)
    A.save_month(g.db, g.cid, worker_id, entries)
    return redirect(url_for("attendance_month", worker_id=worker_id, month=f"{year}-{month:02d}", saved=1), 303)


# ---------- salary: advance payments ----------
def month_label(key):
    year, month = map(int, key.split("-"))
    return f"{calendar.month_name[month]} {year}"


def month_choices():
    return [(f"{y}-{m:02d}", f"{calendar.month_name[m]} {y}") for y, m in months_back(today())]


def month_range(key):
    year, month = map(int, key.split("-"))
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def company_workers(client):
    """Saved workers of one company, by name."""
    give_codes()
    found = db.worker_records(g.db, g.cid, today(), company_name=company_name)
    return sorted((r for r in found if client is None or r["client_company_id"] == client),
                  key=lambda r: (r["values"].get("name", "").casefold(), r["id"]))


def advances(month=None, client=None, worker_id=None):
    """[(Advance, worker record)], newest first, this portal company only."""
    q = g.db.query(db.Advance).filter_by(company_id=g.cid)
    if worker_id:
        q = q.filter_by(worker_id=worker_id)
    if month:
        first, last = month_range(month)
        q = q.filter(db.Advance.paid_on >= first, db.Advance.paid_on <= last)
    give_codes()
    people = {r["id"]: r for r in db.worker_records(g.db, g.cid, today(), company_name=company_name)}
    return [(a, people[a.worker_id]) for a in q.order_by(db.Advance.paid_on.desc(), db.Advance.id.desc())
            if a.worker_id in people and (not client or people[a.worker_id]["client_company_id"] == client)]


# the advance list on the page and in its Excel file: the same columns, from the same function
ADVANCE_HEADINGS = ["S.NO", "Date", "Code", "NAME", "FATHER NAME", "Company", "DEPARTMENT", "Account No",
                    "IFSC Code", "Mode", "Amount", "SIGN"]


def advance_cells(number_, worker, items):
    """One line for one worker's advances: items are added up, their dates and modes listed."""
    items = sorted(items, key=lambda a: (a.paid_on, a.id))
    v = worker["values"]
    return [number_, ", ".join(a.paid_on.strftime("%d/%m/%Y") for a in items), worker["code"], v.get("name", ""),
            v.get("father_husband_name", ""), worker["company"], v.get("department", ""), v.get("account_no", ""),
            v.get("ifsc", ""), ", ".join(dict.fromkeys(a.mode for a in items)),
            sum((a.amount for a in items), Decimal(0)), ""]


def advance_rows(listed):
    """One row per worker, in the order of their latest advance."""
    people, items = {}, {}
    for a, w in listed:
        people[w["id"]] = w
        items.setdefault(w["id"], []).append(a)
    return [{"worker": people[i], "entries": len(items[i]), "cells": advance_cells(n, people[i], items[i])}
            for n, i in enumerate(items, 1)]


def list_filters():
    """The advance list's month ("all" or one of the last twelve) and company."""
    wanted = request.args.get("month", "")
    known = [k for k, _ in month_choices()]
    month = wanted if wanted in known or wanted == "all" else known[0]
    return month, request.args.get("client", type=int)


def advance_page(client=None, worker_id=None, error=None, typed=None, status=200):
    month, list_client = list_filters()
    client = client or list_client
    record, people = None, []
    if worker_id:
        record = own_worker(worker_id)
        if client and client != record["client_company_id"]:
            record, worker_id = None, None   # the company dropdown was changed: the old worker no longer applies
        else:
            client = record["client_company_id"]
    if client:
        people = company_workers(client)
    listed = advances(None if month == "all" else month, client, worker_id)
    history = advances(worker_id=worker_id) if worker_id else []
    this_month = sum((a.amount for a, _ in history if a.paid_on.strftime("%Y-%m") == today().strftime("%Y-%m")),
                     Decimal(0))
    values = None
    if record:
        values = dict(record["values"])
        if not request.args.get("reveal"):
            values["aadhaar_no"] = V.mask_aadhaar(values.get("aadhaar_no", ""))
    return render_template(
        "advance.html", tab="salary", companies=active_companies(), client=client, people=people, w=record,
        values=values, reveal=request.args.get("reveal"), has_photo=bool(record and photo_of(record["id"])),
        rows=advance_rows(listed), headings=ADVANCE_HEADINGS, payments=len(listed),
        total=sum((a.amount for a, _ in listed), Decimal(0)), this_month=this_month, month=month,
        months=month_choices(), modes=PAY_MODES, today_iso=today().isoformat(), error=error, typed=typed or {},
        saved=request.args.get("saved")), status


@app.get("/salary")
def salary():
    return advance_page(request.args.get("client", type=int), request.args.get("worker", type=int))


@app.get("/salary/advance/<int:worker_id>/entries")
def advance_entries(worker_id):
    """Each advance on its own line: what the count in the list opens."""
    worker = own_worker(worker_id)
    month = list_filters()[0]
    listed = advances(None if month == "all" else month, worker_id=worker_id)
    rows = [{"advance": a, "cells": advance_cells(n, worker, [a])}
            for n, (a, _) in enumerate(reversed(listed), 1)]
    return render_template("entries.html", tab="salary", w=worker, rows=rows, headings=ADVANCE_HEADINGS, month=month,
                           month_name="all months" if month == "all" else month_label(month),
                           total=sum((a.amount for a, _ in listed), Decimal(0)), removed=request.args.get("removed"))


@app.post("/salary/advance")
def advance_add():
    worker_id = to_int(request.form.get("worker_id"))
    record = own_worker(worker_id) if worker_id else abort(404)
    typed = {k: request.form.get(k, "").strip()[:30] for k in ("amount", "mode", "paid_on")}
    text = typed["amount"].replace(",", "")
    amount = Decimal(text) if re.fullmatch(r"\d{1,7}(\.\d{1,2})?", text) else Decimal(0)
    try:
        paid_on = date.fromisoformat(typed["paid_on"])
    except ValueError:
        paid_on = None
    error = None
    if amount <= 0:
        error = "Enter the amount as a number above zero."
    elif typed["mode"] not in PAY_MODES:
        error = "Choose the mode of payment."
    elif paid_on is None or not date(2020, 1, 1) <= paid_on <= today():
        error = "Enter the date the money was given. It cannot be in the future."
    if error:
        return advance_page(record["client_company_id"], worker_id, error, typed, 422)
    g.db.add(db.Advance(company_id=g.cid, worker_id=worker_id, amount=amount, mode=typed["mode"], paid_on=paid_on,
                        created_by=g.uid))
    g.db.commit()
    return redirect(url_for("salary", worker=worker_id, saved=1, month=paid_on.strftime("%Y-%m")), 303)


@app.post("/salary/advance/<int:advance_id>/delete")
def advance_delete(advance_id):
    found = g.db.query(db.Advance).filter_by(id=advance_id, company_id=g.cid).first() or abort(404)
    worker_id, month = found.worker_id, found.paid_on.strftime("%Y-%m")
    g.db.delete(found)
    g.db.commit()
    return redirect(url_for("advance_entries", worker_id=worker_id, removed=1, month=month), 303)


@app.get("/salary/advances.xlsx")
def advances_xlsx():
    month, client = list_filters()
    worker_id = request.args.get("worker", type=int)
    listed = advances(None if month == "all" else month, client, worker_id)
    if request.args.get("entries") and worker_id:   # the separate payments of one worker
        cells = [advance_cells(n, w, [a]) for n, (a, w) in enumerate(reversed(listed), 1)]
    else:
        cells = [r["cells"] for r in advance_rows(listed)]
    at = ADVANCE_HEADINGS.index("Amount")
    rows = [row[:at] + [float(row[at])] + row[at + 1:] for row in cells]
    return excel(f"advances-{month}.xlsx", [("Advances", ADVANCE_HEADINGS, rows)])


# ---------- salary: sheets from the attendance Excel ----------
def match_rows(rows, people):
    """Put a worker on each row whose name AND father's name match exactly one saved worker. Anything less is
    left for the user: bank details must never be attached on a guess."""
    index = {}
    for r in people:
        key = (S.norm(r["values"].get("name")), S.norm(r["values"].get("father_husband_name")))
        index.setdefault(key, []).append(r["id"])
    for row in rows:
        key = (S.norm(row["name"]), S.norm(row["father"]))
        found = index.get(key, [])
        row["worker_id"] = found[0] if all(key) and len(found) == 1 else None


def own_run(run_id):
    return g.db.query(db.SalaryRun).filter_by(id=run_id, company_id=g.cid).first() or abort(404)


def run_people(run):
    """The workers a run's rows may be matched to: its company's, or all of them when the sheet named none."""
    return company_workers(run.client_company_id) if run.client_company_id else company_workers(None)


def run_company(run, saved):
    if run.client_company_id:
        return company_name(run.client_company_id)
    return saved.get("client") or run.title or "Company not named in the sheet"


def run_rows(run):
    """(rows with saved details and advance filled in, notes for the user, the workers to match, saved data).
    What the uploaded sheet says wins; the app's records fill what the sheet does not give."""
    saved = json.loads(run.data.decode("utf-8"))
    from_sheet = saved.get("has_adv", False)
    people = run_people(run)
    by_id = {r["id"]: r for r in people}
    drawn = {}
    for a, w in advances(run.adv_month, run.client_company_id or None):
        drawn[w["id"]] = drawn.get(w["id"], Decimal(0)) + a.amount
    days = month_range(run.month)[1].day
    rows, used, twice, negative, differ, over, filled = [], set(), [], [], [], [], []
    for row in saved["rows"]:
        record = by_id.get(row["worker_id"])
        values = record["values"] if record else {}
        typed = row.get("adv") if from_sheet else None   # None: the sheet says nothing about this row
        row = dict(row, code=record["code"] if record else "", advance=Decimal(str(typed or 0)),
                   **{k: row.get(k) or values.get(k, "") for k in S.DETAILS})
        if record:
            if record["id"] in used:
                twice.append(row["name"])   # the advance is taken back once, on the first row
            elif typed is None:
                row["advance"] = drawn.get(record["id"], Decimal(0))
                if from_sheet and row["advance"]:
                    filled.append(f"{row['name']} ({row['advance']:,.2f})")
            elif record["id"] in drawn and drawn[record["id"]] != row["advance"]:
                differ.append(f"{row['name']} (sheet {row['advance']:,.2f}, app {drawn[record['id']]:,.2f})")
            used.add(record["id"])
        row.update(S.split_basic(row))
        row["sums"] = S.pay(row, days, row["advance"])
        if row["sums"]["net"] < 0:
            negative.append(row["name"])
        if row["days"] > days:
            over.append(f"{row['name']} ({row['days']:g})")
        rows.append(row)
    notes = list(saved["problems"])
    gone = {i for i, in g.db.query(db.DeletedWorker.worker_id).filter_by(company_id=g.cid)}
    hidden = [r["name"] for r in saved["rows"] if r["worker_id"] in gone]
    if hidden:
        notes.append("In the Bin, so their saved details and app advances are left out: " + ", ".join(hidden) + ".")
    if over:
        notes.append(f"More days than the month's {days}: " + ", ".join(over) + ".")
    if negative:
        notes.append("Net pay is below zero for: " + ", ".join(negative) + ".")
    if twice:
        notes.append("The same worker is on more than one row: " + ", ".join(twice) + ".")
    if differ:
        notes.append("The app's advance records differ from the sheet's ADV column, and the sheet's figure is "
                     "used: " + ", ".join(differ) + ".")
    if filled:
        notes.append("The sheet's ADV cell was empty, so the advance recorded in the app is deducted for: "
                     + ", ".join(filled) + ".")
    missed = [f"{by_id[i]['code']} {by_id[i]['values'].get('name', '')} ({drawn[i]:,.2f})"
              for i in drawn if i in by_id and i not in used]
    if missed:
        notes.append(("Check: these workers have an advance in the app but are on no matched row. If the sheet's ADV "
                      "column does not already have it, it is NOT deducted: " if from_sheet else
                      "These workers drew an advance but are on no matched row, so it is NOT deducted: ")
                     + ", ".join(missed) + ".")
    blank = [(label, sum(1 for r in rows if not r[k])) for k, label in zip(S.DETAILS, (
        "ESI number", "joining date", "mobile", "account number", "IFSC"))]
    if any(n for _, n in blank):
        notes.append("Still blank, because neither the sheet nor the app has it: "
                     + ", ".join(f"{label} on {n} rows" for label, n in blank if n) + ".")
    return rows, notes, people, saved


def sheets_page(error=None, app_error=None, chosen=None, ask_month=False, status=200):
    runs = g.db.query(db.SalaryRun).filter_by(company_id=g.cid).order_by(db.SalaryRun.id.desc()).all()
    listed = [(r, run_company(r, json.loads(r.data.decode("utf-8")))) for r in runs]
    return render_template("sheets.html", tab="salary", companies=active_companies(), chosen=chosen or {},
                           months=month_choices(), error=error, app_error=app_error, ask_month=ask_month,
                           runs=listed, month_label=month_label), status


@app.get("/salary/sheets")
def salary_sheets():
    return sheets_page()


@app.get("/salary/sheets.xlsx")
def salary_sheets_xlsx():
    runs = g.db.query(db.SalaryRun).filter_by(company_id=g.cid).order_by(db.SalaryRun.id.desc())
    rows = []
    for r in runs:
        saved = json.loads(r.data.decode("utf-8"))
        rows.append([run_company(r, saved), month_label(r.month),
                     "App records" if saved.get("source") == "app" else "Excel upload", len(saved["rows"]),
                     r.created_at.strftime("%d/%m/%Y")])
    return excel("salary-sheets.xlsx", [("Salary sheets", [
        "Company", "Salary month", "Made from", "Workers", "Made on"], rows)])


def keep_run(client_company_id, month, title, data):
    run = db.SalaryRun(company_id=g.cid, client_company_id=client_company_id, month=month, adv_month=month,
                       title=title, data=json.dumps(data).encode("utf-8"))
    g.db.add(run)
    g.db.commit()
    return redirect(url_for("salary_run", run_id=run.id), 303)


def named_company(client):
    """The portal company whose name is in the sheet's "M/s ..." line, when exactly one is."""
    wanted = f" {S.norm(client)} "
    names = [(c, f" {S.norm(c['name'])} ") for c in portal_companies()] if wanted.strip() else []
    found = [c for c, name in names if name.strip() and (name in wanted or wanted in name)]
    return found[0]["id"] if len(found) == 1 else None


@app.post("/salary/sheets")
def salary_upload():
    upload_ = request.files.get("sheet")
    if not upload_ or not upload_.filename:
        return sheets_page("Choose the Excel file.", status=422)
    data = upload_.stream.read(MAX_SHEET + 1)
    if len(data) > MAX_SHEET:
        return sheets_page("That Excel file is too big (2 MB at most).", status=422)
    try:
        found = S.read_input(data, upload_.filename)
    except ValueError as err:
        return sheets_page(str(err), status=422)
    typed = request.form.get("month", "")   # only asked for when neither the sheet nor its file name has one
    month = found["month"] or (typed if typed in [k for k, _ in month_choices()] else None)
    if month is None:
        return sheets_page("The sheet and its file name do not say which month this is. Choose the month, pick the "
                           "file again and press the button.", ask_month=True, status=422)
    client = named_company(found["client"]) or named_company(found["title"])
    match_rows(found["rows"], company_workers(client))
    if client is None:   # the sheet names no company we know: take it from the matched workers, if they agree
        ids = {row["worker_id"] for row in found["rows"] if row["worker_id"]}
        owners = {r["client_company_id"] for r in company_workers(None) if r["id"] in ids}
        client = owners.pop() if len(owners) == 1 else None
        if client and not found["client"]:
            found["client"] = company_name(client)
        else:
            client = None
    return keep_run(client or 0, month, found["title"], {
        "source": "excel", "rows": found["rows"], "problems": found["problems"], "has_adv": found["has_adv"],
        "client": found["client"], "address": found["address"]})


def records_rows(company_id, month):
    """Salary rows from the app's own records: present days (an In and an Out on a Working day), the hours above
    the worker's usual hours as OT, and the saved current salary."""
    year, number_ = map(int, month.split("-"))
    rows, problems = [], []
    for r in company_workers(company_id):
        hours_per_day = A.get_pay_setting(g.db, g.cid, r["id"])[0]
        days = A.month_days(g.db, g.cid, r["id"], year, number_)
        worked = [(d["type"], d["hours"]) for d in days if d["type"] == "Working" and d["hours"]]
        name = r["values"].get("name") or "Worker " + r["code"]
        half = sum(1 for d in days if (d["in"] and not d["out"]) or (d["in2"] and not d["out2"]))
        if half:
            problems.append(f"{name}: {half} days have an In with no Out, which is not counted.")
        if not worked:
            continue
        rate = A.get_pay_setting(g.db, g.cid, r["id"])[1]
        if hours_per_day != 8 or rate != 1:
            problems.append(f"{name}: saved as {hours_per_day:g} hours a day and overtime at {rate:g} times. The sheet "
                            "pays overtime at 1 time over an 8 hour day, so it differs from the attendance page.")
        basic = A.parse_amount(r["values"].get("current_salary", ""))
        if not basic:
            problems.append(f"{name}: no current salary saved, so the pay is 0.")
        rows.append({"name": name, "father": r["values"].get("father_husband_name", ""),
                     "department": r["values"].get("department", ""), "unit": "", "sign": "",
                     "basic": basic or 0, "days": len(worked),
                     "ot": A.pay_summary(worked, None, 0, hours_per_day, 1)["overtime_hours"],
                     "hra": 0, "conv": 0, "worker_id": r["id"]})
    return rows, problems


@app.post("/salary/sheets/app")
def salary_from_records():
    chosen = {"client": to_int(request.form.get("client_company_id")), "month": request.form.get("month", "")}
    company = active_company(chosen["client"])
    if company is None:
        return sheets_page(app_error="Choose the company.", chosen=chosen, status=422)
    if chosen["month"] not in [k for k, _ in month_choices()]:
        return sheets_page(app_error="Choose the month.", chosen=chosen, status=422)
    give_codes()
    rows, problems = records_rows(company["id"], chosen["month"])
    if not rows:
        return sheets_page(app_error=f"No worker of {company['name']} has a day with both In and Out in "
                           f"{month_label(chosen['month'])}. Mark attendance first.", chosen=chosen, status=422)
    return keep_run(company["id"], chosen["month"], company["name"][:120], {
        "source": "app", "rows": rows, "problems": problems, "has_adv": False, "client": company["name"],
        "address": ""})


def sheet_headings(run, saved):
    """The lines above the table: firm, client, address and month."""
    company = next((c for c in portal_companies() if c["id"] == run.client_company_id), {})
    year, month = map(int, run.month.split("-"))
    name = saved.get("client") or company.get("name", "")
    address = saved.get("address") or ", ".join(
        company.get(k, "") for k in ("address_line1", "address_line2", "city", "state") if company.get(k))
    top = [name, ""] if saved.get("source") == "app" else [run.title or "", f"M/s {name}" if name else ""]
    return name, [*top, address,
                  f"SALARY SHEET FOR THE MONTH OF {calendar.month_name[month].upper()}-{year % 100:02d}"]


def run_page(run, errors=(), status=200):
    rows, notes, people, saved = run_rows(run)
    view, sheet = request.args.get("view"), None
    if view in ("salary", "compliance"):
        sheet = S.preview(month_range(run.month)[1].day, rows, compliance=view == "compliance",
                          doubled_ot=saved.get("source") != "app")
        sheet["above"] = sheet_headings(run, saved)[1]
        sheet["marks"] = S.marks(rows, month_range(run.month)[1].day) if view == "salary" else []
    days = month_range(run.month)[1].day
    return render_template("run.html", diff=S.differences(rows, days), days=days, tab="salary", run=run, rows=rows, notes=notes, people=people, data=saved,
                           company=run_company(run, saved), month_label=month_label, view=view, sheet=sheet,
                           unmatched=sum(1 for r in rows if not r["code"]), errors=errors,
                           basic_pay=S.BASIC_PAY, saved=request.args.get("saved")), status


@app.get("/salary/sheets/<int:run_id>")
def salary_run(run_id):
    return run_page(own_run(run_id))


@app.get("/salary/sheets/<int:run_id>/differences.xlsx")
def salary_differences(run_id):
    run = own_run(run_id)
    diff = S.differences(run_rows(run)[0], month_range(run.month)[1].day)
    return excel(f"differences-{run.month}.xlsx", [
        ("Columns", ["Column", "Formula used", "Entries that differ", "Your total", "App total"],
         [[c["label"], c["formula"], c["wrong"], c["yours"], c["ours"]] for c in diff["columns"]]),
        ("Entries", ["Name", "Column", "Your file", "App", "Difference"],
         [[x["name"], x["column"], x["yours"], x["ours"], x["ours"] - x["yours"]] for x in diff["entries"]])])


@app.post("/salary/sheets/<int:run_id>/match")
def salary_match(run_id):
    run = own_run(run_id)
    saved = json.loads(run.data.decode("utf-8"))
    codes = {r["code"].upper(): r["id"] for r in run_people(run)}
    gone = {i for i, in g.db.query(db.DeletedWorker.worker_id).filter_by(company_id=g.cid)}
    errors = []
    for n, row in enumerate(saved["rows"]):
        if f"code_{n}" not in request.form:
            continue
        code = request.form[f"code_{n}"].strip().upper()
        if not code and row["worker_id"] in gone:
            continue   # their box shows empty while they are in the Bin
        if code and code not in codes:
            errors.append(f"{row['name']}: there is no worker {code[:20]} to match.")
        else:
            row["worker_id"] = codes.get(code)
    run.data = json.dumps(saved).encode("utf-8")   # the good codes are kept even when another one is wrong
    g.db.commit()
    if errors:
        return run_page(run, errors, 422)
    return redirect(url_for("salary_run", run_id=run.id, saved=1), 303)


@app.get("/salary/sheets/<int:run_id>/<any(salary, compliance):kind>.xlsx")
def salary_download(run_id, kind):
    run = own_run(run_id)
    rows, _notes, _people, saved = run_rows(run)
    name, headings = sheet_headings(run, saved)
    data = S.salary_xlsx(headings, month_range(run.month)[1].day, rows, compliance=kind == "compliance",
                         doubled_ot=saved.get("source") != "app")   # attendance in the app records real hours
    return xlsx_file(f"{kind}-{name or 'sheet'}-{run.month}.xlsx", data)


# ---------- invoices ----------
MAX_LINES = 10


def seller():
    """(what heads the bill, our fixed details) for this portal company; details is None when it has no billing file."""
    fetch = request.environ.get("portal.company")
    found = None
    if fetch:
        try:
            found = fetch()
        except Exception as e:
            print(f"worker-digitizer: portal.company failed: {type(e).__name__}", file=sys.stderr)
    found = found or {}
    ours = I.our_details(app.config["BILLING_DIR"], g.cid, found.get("name"))
    if ours is None:
        return None, None
    return {"name": found.get("name") or ours["company"], "address": address_of(found)}, ours


def address_of(company):
    """As the portal keeps it: address line 1 on its own line, then line 2 (with the city) on the next."""
    second = ", ".join(company[k] for k in ("address_line2", "city") if company.get(k))
    return "\n".join(x for x in (company.get("address_line1"), second) if x)


def buyer_of(company):
    """What is printed: the portal's invoice name when it has one (several units can share it), else the name."""
    return {"name": company.get("invoice_name") or company["name"], "address": address_of(company),
            "gstin": company.get("gst_number", ""), "state": company.get("state", "")}


def bill_to_choices():
    """[{id, label, ids}] for the invoice dropdown: units that would print exactly the same buyer are one entry.
    Units whose address or GST number differ stay apart, told apart by their own name."""
    groups = {}
    for c in active_companies():
        groups.setdefault(tuple(buyer_of(c).values()), []).append(c)
    printed = [key[0] for key in groups]
    out = [{"id": units[0]["id"], "ids": [u["id"] for u in units],
            "label": key[0] if printed.count(key[0]) == 1 else f"{key[0]} ({units[0]['name']})"}
           for key, units in groups.items()]
    return sorted(out, key=lambda x: x["label"].casefold())


def own_invoice(invoice_id):
    return g.db.query(db.Invoice).filter_by(id=invoice_id, company_id=g.cid).first() or abort(404)


def all_invoices(client=None):
    q = g.db.query(db.Invoice).filter_by(company_id=g.cid)
    if client:
        q = q.filter_by(client_company_id=client)
    return q.order_by(db.Invoice.number.desc()).all()


def invoices_page(client=None, typed=None, errors=(), status=200, filled=None):
    head, ours = seller()
    company = active_company(client) if client else None
    months = month_choices()
    last = g.db.query(func.max(db.Invoice.number)).filter_by(company_id=g.cid).scalar()
    form = {"number": str(last + 1) if last else "", "dated": today().isoformat(), "month": months[1][0],
            "lines": [{}]}
    form.update(typed or {})
    example = None
    if ours and ours.get("bill_prefix"):
        example = I.bill_code(ours["bill_prefix"], int(form["number"]) if str(form["number"]).isdigit() else 1, today())
    listed = [(inv, json.loads(inv.data.decode("utf-8"))) for inv in all_invoices()]   # as printed
    return render_template(
        "invoices.html", tab="salary", ready=ours is not None, seller=head, companies=bill_to_choices(),
        company=company, buyer=buyer_of(company) if company else None, months=months, form=form, errors=errors,
        kinds=I.KINDS, code_example=example, filled=filled, listed=listed, month_label=month_label, rupees=I.rupees, max_lines=MAX_LINES,
        removed=request.args.get("removed")), status


@app.get("/invoices")
def invoices():
    return invoices_page(request.args.get("client", type=int))


@app.post("/invoices/from-sheet")
def invoice_from_sheet():
    """Read an uploaded salary or compliance sheet and fill the particulars; nothing is saved."""
    if seller()[1] is None:
        abort(404)
    company = active_company(to_int(request.form.get("client_company_id")))
    if company is None:
        return invoices_page(errors=["Choose the company first."], status=422)
    upload_ = request.files.get("sheet")
    if not upload_ or not upload_.filename:
        return invoices_page(company["id"], errors=["Choose the sheet's Excel file."], status=422)
    data = upload_.stream.read(MAX_SHEET + 1)
    if len(data) > MAX_SHEET:
        return invoices_page(company["id"], errors=["That Excel file is too big (2 MB at most)."], status=422)
    try:
        found = S.read_bill_figures(data, upload_.filename)
    except ValueError as err:
        return invoices_page(company["id"], errors=[str(err)], status=422)
    lines = [{"kind": "wages", "value": str(found["wages"])}]
    if found["service"]:
        lines.append({"kind": "service", "value": found["service"]})
    lines += [{"kind": "esic", "value": str(found["esi_base"])}, {"kind": "lwf", "value": str(found["lwf"])}]
    if found["pf_base"] is not None:   # the percentage is theirs to type
        lines.append({"kind": "pf", "value": str(found["pf_base"])})
    typed = {"lines": lines}
    if found["month"] in [k for k, _ in month_choices()]:
        typed["month"] = found["month"]
    return invoices_page(company["id"], typed, filled=dict(found, file=upload_.filename[:80]))


@app.post("/invoices")
def invoice_add():
    head, ours = seller()
    if ours is None:
        abort(404)
    f = request.form
    company = active_company(to_int(f.get("client_company_id")))
    keys = ("kind", "name", "percent", "quantity", "rate", "value")
    columns = [f.getlist(k)[:MAX_LINES + 1] for k in keys]
    lines = [dict(zip(keys, row)) for row in zip_longest(*columns, fillvalue="")]
    typed = {"number": f.get("number", "").strip()[:9], "dated": f.get("dated", ""), "month": f.get("month", ""),
             "lines": lines or [{}]}
    bill, errors = I.compute(lines)
    if len(lines) > MAX_LINES:
        errors = [f"A bill can have at most {MAX_LINES} lines."]
    if company is None:
        errors.insert(0, "Choose the company.")
    number = int(typed["number"]) if re.fullmatch(r"\d{1,9}", typed["number"]) else 0
    if not number:
        errors.append("Enter the bill number.")
    elif g.db.query(db.Invoice.id).filter_by(company_id=g.cid, number=number).first():
        errors.append(f"Bill number {number} is already used.")
    try:
        dated = date.fromisoformat(typed["dated"])
    except ValueError:
        dated = None
        errors.append("Enter the date of the bill.")
    if typed["month"] not in [k for k, _ in month_choices()]:
        errors.append("Choose the month the bill is for.")
    if errors:
        return invoices_page(company["id"] if company else None, typed, errors, 422)
    year, month = map(int, typed["month"].split("-"))
    data = dict(bill, number=number, date=dated.strftime("%d/%m/%Y"), month=f"{calendar.month_name[month]}-{year}",
                seller=head, buyer=buyer_of(company), ours=ours)
    if ours.get("bill_prefix"):   # kept with the bill: a number once issued never changes
        data["code"] = I.bill_code(ours["bill_prefix"], number, dated)
    inv = db.Invoice(company_id=g.cid, number=number, client_company_id=company["id"], dated=dated,
                     month=typed["month"], total=bill["total"], created_by=g.uid,
                     data=json.dumps(data).encode("utf-8"))
    g.db.add(inv)
    try:
        g.db.commit()
    except IntegrityError:   # two people used the same number at the same moment
        g.db.rollback()
        return invoices_page(company["id"], typed, [f"Bill number {number} is already used."], 422)
    return redirect(url_for("invoice_view", invoice_id=inv.id, made=1), 303)


@app.get("/invoices/<int:invoice_id>")
def invoice_view(invoice_id):
    inv = own_invoice(invoice_id)
    return render_template("invoice.html", tab="salary", inv=inv, bill=json.loads(inv.data.decode("utf-8")),
                           rupees=I.rupees, words=I.words, made=request.args.get("made"))


@app.get("/invoices/<int:invoice_id>.pdf")
def invoice_pdf(invoice_id):
    inv = own_invoice(invoice_id)
    data = I.build_pdf(json.loads(inv.data.decode("utf-8")))
    how = "attachment" if request.args.get("download") else "inline"
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": f"{how}; filename=bill-{inv.number}.pdf"})


@app.post("/invoices/<int:invoice_id>/delete")
def invoice_delete(invoice_id):
    g.db.delete(own_invoice(invoice_id))
    g.db.commit()
    return redirect(url_for("invoices", removed=1), 303)


@app.get("/invoices.xlsx")
def invoices_xlsx():
    rows = []
    for inv in all_invoices():
        bill = json.loads(inv.data.decode("utf-8"))
        rows.append([bill.get("code") or inv.number, bill["date"], bill["buyer"]["name"], bill["month"], bill["subtotal"], bill["sgst"],
                     bill["cgst"], bill["total"]])
    return excel("invoices.xlsx", [("Invoices", ["Bill No", "Date", "Company", "Month", "Sub total", "SGST",
                                                 "CGST", "Total"], rows)])


# ---------- accuracy ----------
def accuracy_tables():
    changed = func.sum(case((db.Correction.was_changed.is_(True), 1), else_=0))

    def table(column):
        rows = g.db.query(column, func.count(), changed).filter(db.Correction.company_id == g.cid) \
            .group_by(column).order_by(column).all()
        return [{"name": LABELS.get(n, n), "total": t, "corrected": int(c), "accepted": t - int(c),
                 "percent": round(100 * (t - int(c)) / t)} for n, t, c in rows]

    return table(db.Correction.field), table(db.Correction.source)


@app.get("/accuracy")
def accuracy():
    per_field, per_source = accuracy_tables()
    total = sum(r["total"] for r in per_field)
    return render_template("accuracy.html", tab="accuracy", per_field=per_field, per_source=per_source,
                           overall=round(100 * sum(r["accepted"] for r in per_field) / total) if total else None)


@app.get("/accuracy.xlsx")
def accuracy_xlsx():
    keys = ("name", "total", "accepted", "corrected", "percent")
    return excel("accuracy.xlsx", [(title, [first, "Total", "Accepted", "Corrected", "Accepted %"],
                                    [[r[k] for k in keys] for r in rows])
                                   for title, first, rows in zip(("Per field", "Per source"), ("Field", "Source"),
                                                                 accuracy_tables())])

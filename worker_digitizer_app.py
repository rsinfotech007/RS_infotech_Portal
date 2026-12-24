"""Worker Onboarding Digitizer: the WSGI app the RS Infotech portal mounts at /worker-digitizer/.

The portal does login, sessions and access. This app reads the user from environ["portal.user"], uses the shared
environ["portal.engine"], sets no cookie, and filters every query by that user's company_id (the PORTAL company).
cv2, RapidOCR and the PDF library are imported only inside the requests that need them."""
import calendar
import csv
import io
import math
import re
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path

from flask import Flask, Request, Response, abort, g, redirect, render_template, request, send_file, url_for
from sqlalchemy import case, func

from wd_core import attendance as A
from wd_core import db, drafts, postprocess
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
        ("accuracy", "Accuracy"), ("settings", "Settings")]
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
                  TMP_DIR=Path(__file__).resolve().parent / "tmp" / "worker_digitizer")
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
    found = g.db.query(db.FieldValue.worker_id).filter_by(company_id=g.cid, field="aadhaar_no", value=aadhaar).first()
    if not found:
        return None
    return {"worker": found[0], "number": aadhaar,
            "code": db.worker_records(g.db, g.cid, today(), found[0])[0]["code"]}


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


def csv_cell(value):
    value = value or ""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value   # no spreadsheet formulas


@app.get("/workers.csv")
def workers_csv():
    records, _total, f = filtered_workers()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Code"] + [LABELS[k] for k, *_ in FIELDS])
    for r in records:
        row = dict(r["values"])
        if not f["reveal"]:
            row["aadhaar_no"] = V.mask_aadhaar(row.get("aadhaar_no", ""))
        writer.writerow([csv_cell(r["code"])] + [csv_cell(row.get(k)) for k, *_ in FIELDS])
    return Response("﻿" + out.getvalue(), mimetype="text/csv",   # the BOM makes Excel read Hindi correctly
                    headers={"Content-Disposition": "attachment; filename=workers.csv"})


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


@app.get("/settings")
def settings():
    own = own_words()
    return render_template("settings.html", tab="settings", words=load_dictionaries(), own=own)


# ---------- attendance ----------
@app.get("/attendance")
def attendance():
    day = today()
    client = request.args.get("client", type=int)
    give_codes()
    shown, page, pages = paged(A.roster(g.db, g.cid, client, day, company_name=company_name))
    rows = []
    now = A.now_ist()
    for w in shown:
        r = A.get_day(g.db, g.cid, w["id"], day)
        times = (r.in_time, r.out_time, r.in2_time, r.out2_time) if r else (None,) * 4
        hours = A.day_hours(*times)
        rows.append(dict(w, type=A.day_type_of(r, day), t_in=times[0], t_out=times[1], t_in2=times[2],
                         t_out2=times[3], shifts=2 if times[2] or (r and r.shifts == 2) else 1,
                         night=A.open_night_shift(g.db, g.cid, w["id"], now),
                         hours=None if hours is None else A.show_hours(hours)))
    return render_template("attendance.html", tab="attendance", rows=rows, today=day, client=client, page=page,
                           pages=pages, companies=active_companies(), day_types=A.DAY_TYPES,
                           first=(page - 1) * PER_PAGE + 1)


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


@app.route("/attendance/<int:worker_id>", methods=["GET", "POST"])
def attendance_month(worker_id):
    record = own_worker(worker_id)
    day = today()
    months = months_back(day)
    wanted = request.values.get("month", "")
    year, month = next((m for m in months if f"{m[0]}-{m[1]:02d}" == wanted), months[0])
    days = A.month_days(g.db, g.cid, worker_id, year, month)
    # a Sunday switched to Working is paid, but it is not one of the days the monthly salary is divided by
    working = sum(1 for d in days if d["type"] == "Working" and d["day"].weekday() != 6)
    saved_hours, saved_rate = A.get_pay_setting(g.db, g.cid, worker_id)
    salary_text = request.form.get("salary", record["values"].get("current_salary", "")).strip()[:MAX_VALUE]
    divide = number(request.form.get("days"), float(working), 366)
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
    return render_template(
        "month.html", tab="attendance", w=record, rows=rows, pay=pay, salary_text=salary_text, salary=salary,
        divide=divide, hours_per_day=hours_per_day, rate=rate, month=f"{year}-{month:02d}", show=A.show_hours,
        months=[(f"{y}-{m:02d}", f"{calendar.month_name[m]} {y}") for y, m in months], message=message,
        error=error, saved=request.args.get("saved")), 422 if error else 200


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


# ---------- accuracy ----------
@app.get("/accuracy")
def accuracy():
    changed = func.sum(case((db.Correction.was_changed.is_(True), 1), else_=0))

    def table(column):
        rows = g.db.query(column, func.count(), changed).filter(db.Correction.company_id == g.cid) \
            .group_by(column).order_by(column).all()
        return [{"name": LABELS.get(n, n), "total": t, "corrected": int(c), "accepted": t - int(c),
                 "percent": round(100 * (t - int(c)) / t)} for n, t, c in rows]

    per_field = table(db.Correction.field)
    total = sum(r["total"] for r in per_field)
    return render_template("accuracy.html", tab="accuracy", per_field=per_field,
                           per_source=table(db.Correction.source),
                           overall=round(100 * sum(r["accepted"] for r in per_field) / total) if total else None)

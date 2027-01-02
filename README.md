# Worker Onboarding Digitizer

Turns a new worker's paperwork into one reviewed record, and keeps attendance. A person uploads the handwritten
BIO-DATA form and any of Aadhaar, PAN, cheque or passbook and a photo. The app reads them, marks how sure it is
about each value, and the person confirms or fixes them before saving. All reading happens on the server: no paid
API, no cloud OCR, no outside network call.

## What it does
- **Companies** are managed by RS Infotech in the portal; this app only offers them in its lists.
- **Upload**: choose the company first, then add pictures (JPG, PNG or WebP; at most 10 pictures and 20 MB a time).
- **Review**: values to check come first, with the handwritten line or the source document beside them. Required:
  the company, the fields printed on the form, and the worker's permission.
- **Worker codes**: each saved worker gets a permanent code from the company's first four letters and a\n  running number, for example ABCD-03. Companies with the same four letters share one numbering.\n- **Editing a saved worker**: the View / Edit switch on the worker's page makes every field and the photo\n  editable, with one Save. Correcting the company to one with other letters gives the worker a new code.\n- **Salary, advance payments**: pick a company and worker to see their details and photo, then record the amount,
  mode and date. The list and its Excel file show one row per worker with the total; the Entries number opens each
  payment on its own, where one typed wrongly can be removed.
- **Salary sheets**: upload an Excel file, with nothing to choose, or import from the app's own records. The upload takes the attendance
  sheet or a salary sheet with an ACTUAL tab (headings NAME OF EMPLOYEES, BASIC SALARY, DAY, OT;
  FATHER NAME, DEPARTMENT, DESIGNATION, LOCATION, HRA and CONV if present) and download a salary sheet and a
  compliance sheet with live formulas. A row is matched to a saved worker only when name and father's name both
  match; otherwise type the worker's code. Company, month, ADV and worker details are read from the sheet or file
  name; without an ADV column the app's advances for that month are deducted (2% interest on the
  part above 5,000). The import counts days marked Working with both In and Out, takes hours above the usual hours
  as overtime and uses each worker's current salary. The compliance sheet has no advance or interest columns and, for an uploaded file, its OT column is half the file's OT (the company's OT figure is twice the hours worked); its pay
  is the same as the salary sheet.
- **Checking before download**: the result page shows the salary sheet or the compliance sheet in full, one at a
  time, each with its own download button.
- **Differences**: when the uploaded file has its own worked-out columns, the result page lists every entry that
  differs by more than 1 rupee as a summary per column with the formula used, and downloads the list. In the
  salary sheet on the page those cells are highlighted; pointing at one shows both figures and the formula.
- **Days**: the divisor is the month's calendar days (28, 29, 30 or 31).
- **Basic and HRA**: the salary figure includes HRA. The sheet's BASIC is up to 15,250 and the rest is HRA. ESI is 0.75% of
  the total wages (OT pay included) for those whose BASIC is 21,000 or less, which after the
  split is everyone.
- **Deleting a worker**: the button at the end of the worker's page moves them to the Bin (Settings), hidden
  everywhere. They can be restored for 30 days; after that, at the company's next visit, their details, photo,
  attendance and advances are removed for good. The Bin can also be emptied by hand. A removed worker's code is
  never given to anyone else. Salary sheets made earlier keep the rows that came from the sheet or the records.
- **Invoices** (Payments & Billing): choose the client company, then add particulars (wages, bonus, service
  charge, ESIC, LWF, PF with a typed percentage, or Other with its own name). Bills are numbered like KE/26-27/0292. Service charge, ESIC, LWF, SGST and CGST are worked out; the bill is a PDF. A company's invoice name (set in the
  portal) is printed instead of its list name, and units that would print the same buyer are one entry. The seller's
  name and address come from the portal (`environ["portal.company"]`); fixed details are in `billing_companies/`.
- **PF and OT pay**: PF (EPFO DED.) is 12% of the earned BASIC and is deducted from the worker. OT pay is the
  monthly TOTAL ÷ days in the month ÷ 8 × OT hours, however many days were worked.
- **Bill from a sheet**: on Invoices, upload a salary or compliance sheet to fill the wages (TOTAL column), service
  charge, ESIC figure (the ESI AMT line) and LWF figure (the LWF column, billed twice). Nothing is saved until
  the invoice is made.
- **Excel downloads**: every list (workers, attendance, a worker's month, advances, salary sheets, accuracy,
  word lists).
- **Workers**: search, filters, Excel download, one-page PDF with Hindi labels. On a worker's page, change the remark
  (Working, On Leave, Left) and end date, and edit salary, PF and ESIC numbers.
  Aadhaar numbers are masked unless you ask to see them.
- **Attendance**: In / Out / Clear for today, Working or Holiday (Sundays start as Holiday), and a month view per
  worker with overtime pay. Pay per hour = salary / (days x usual hours); overtime pay = overtime hours x pay per
  hour x rate. Times are India time.
- **Two shifts and nights**: each day holds one or two shifts. A time earlier than the one before it is on the
  next morning, so a night shift counts on the day it started. Sunday and holiday hours are paid only when the
  day is set to Working.
- **Attendance register photo** (on a worker's month page): photograph that worker's page for the chosen month.
  The app fills a table of the month with each row's picture beside it; nothing is saved until you press Save
  month. Handwritten times are often misread (about two in three were exact on three sample pages), so compare
  the highlighted ones. "Edit this month by hand" opens the same table without a photo.
- **Accuracy**: how often automatic values were accepted unchanged. The log holds no personal values.

## What the field labels mean
| Label | Meaning |
|---|---|
| Needs your attention | A required value is missing, or the value failed a check |
| Please check | Read automatically; compare it with the document |
| Confirmed | Valid checksum or format **and** a second document agrees |
| Typed by hand | Entered by a person |
| Empty | Nothing found |

Handwriting is read poorly by free engines: treat form values as suggestions. The Aadhaar secure QR is decoded,
but the UIDAI digital signature is not verified.

## How it is hosted
The app is a plain WSGI (Flask) application installed by the RS Infotech portal from this repository
(`portal-app.json`, address `/worker-digitizer/`). It follows the portal's app contract:
- The portal does login, sessions and access. This app has no login and sets no cookie.
- It uses the portal's database engine and creates its own tables, all starting with `worker_digitizer_`, on first
  use. Every row carries the portal company's id and every query filters on it.
- Every signed-in user of a portal company has the full app, including full Aadhaar numbers.
- Uploaded documents live in `tmp/worker_digitizer/` inside the app folder until the record is saved or discarded,
  and are removed after an hour of inactivity (checked at the next upload). Only the worker's photo is kept, as a
  small JPEG in the database. An update of the app discards records that were not yet saved.
- Forms are sent by script with an `X-Requested-With` header; the server refuses posts without it.
- Logs go to stderr only.

**Back up the portal database**: it is the only copy of the worker records.

## Hosting notes
- Python 3.10 or newer. `requirements.txt` needs no system packages. The portal provides Flask and SQLAlchemy.
- Install size: the OCR engine (RapidOCR with its models, ONNX Runtime, OpenCV) is a few hundred MB.
- Memory: about 61 MB per process after start; **peak 620 MB** (`ru_maxrss`) for one full OCR run on a synthetic
  form and Aadhaar, measured on Linux (`python:3.11-slim`, 16 CPUs) with `python tests/measure_memory.py`.
- Checked on Linux without `libGL` and with the network off, and the tests pass on MariaDB 11. The portal's own
  host has not been tried yet.
- ONNX Runtime's usage reporting to Microsoft is switched off (`ORT_DISABLE_TELEMETRY`, set in `wd_core/ocr.py`).
- OCR libraries load on the first upload, not at start. One OCR job runs at a time **per Python process**; others
  get "try again in a minute". If the host runs several processes, each can run one job and holds its own model.
- `wd_core` is deliberately not called `core`: all portal apps share one Python process.

## Development
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
python dev_server.py
```
Open http://127.0.0.1:8600/. `dev_server.py` plays the portal's part (a signed-in user, a SQLite file in `tmp/`,
the table prefix). It has no login; never deploy it. `DEV_COMPANY_ID` switches the portal company.

Tests: `pytest`. Colour contrast table: `python tests/test_contrast.py`. Memory (Linux):
`python tests/measure_memory.py`.

Never commit real documents; `.gitignore` covers the local folders and database files used for testing.

## Layout
| Path | Contents |
|---|---|
| `worker_digitizer_app.py` | Routes |
| `templates/`, `static/` | Pages, one stylesheet, one script |
| `wd_core/` | Reading documents, merging, validation, attendance, PDF, database |
| `config/dictionaries.json` | Starting word lists for designation, department, education |
| `assets/fonts/` | Noto Sans Devanagari for the PDF (OFL licence) |

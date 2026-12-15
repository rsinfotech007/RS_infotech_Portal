# Vendor Price Analysis

Turns the "Vendor/Item statistics" workbook into a purchase-price comparison:
upload the workbook, pick the periods and an anchor period, then read the
dashboard or download it as Excel or PDF.

The server owns input validation, Excel parsing, every calculation and the
export files. The frontend only renders what the API returns.

## How it runs inside the portal

This branch is an app for the RS Infotech portal (`docs/APP_CONTRACT.md` in the
portal repository). The portal reads `portal-app.json`, installs
`requirements.txt` and mounts `vendor_analyzer_app:application` at
`/vendor-analyzer/`.

- **No login of its own.** The portal handles accounts, sessions and access. The
  app reads `environ["portal.user"]` and sets no cookie.
- **Client companies only.** A user with no `company_id` (portal staff) gets 403.
- **Data belongs to the company.** Everyone in a company shares the same
  workbook, manual records, file sessions and history. Every query is filtered
  by the company of the signed-in user.
- **Shared database.** It uses `environ["portal.engine"]` and creates its own
  tables, all starting with `vendor_analyzer_`, on first use. Nothing is written
  next to the code.
- **Limits.** Uploads up to 8 MB; the item grid shows 25 rows per page; the
  newest 4 file sessions and 40 history entries are kept per company.
- **Writes** need the `X-Requested-With: XMLHttpRequest` header (CSRF second
  layer behind the portal's SameSite=Lax cookie).

## Run standalone for development

`dev_server.py` plays the portal: it injects a fake `portal.user`, a SQLite
engine (`dev.db`) and the table prefix. Flask and SQLAlchemy are listed
separately because the portal provides them.

```
pip install -r requirements.txt flask sqlalchemy
python dev_server.py
# -> http://127.0.0.1:5000/vendor-analyzer/
```

Set `DEV_COMPANY_ID=2` to see another company's (empty) view. Never expose the
dev server: it has no authentication.

Tests (SQLite, no server needed):

```
python tests/test_portal.py
```

Never commit a workbook or generated data - it is company data.

## Layout

```
portal-app.json          manifest the portal reads
requirements.txt         packages the portal does not already provide
vendor_analyzer_app.py   entry point (application = Flask app)
vendor_analyzer/
  app.py                 routes, portal gate, comparison and paging
  db.py                  SQLAlchemy Core tables, scoped to one company
  transform.py           parsing + validation + calculations + xlsx export
  reports.py             per-table Excel exports and the PDF report
frontend/
  index.html             dashboard, history page, styles
  app.js                 presentation only - calls the API with relative URLs
dev_server.py            development only
tests/test_portal.py
```

## Calculation rules

- Periods are the exact date ranges recorded in the file.
- Unit price in a period = purchase value / quantity.
- Impact = (comparison price - anchor price) x comparison quantity
  (positive = extra cost).
- Items with no anchor price, or a changed unit, are flagged and left out of
  impact and percentages.
- Service lines with non-numeric item codes (ZC...) are excluded.

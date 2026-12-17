# Vendor Account Reconciliation Dashboard

Compares a company's account ledger with a vendor's statement, lists what
matched, what is missing on either side and where amounts differ, and produces
an Excel report (Reconciliation and Audit Trail sheets). Inputs can be
`.xlsx`, `.xlsm`, `.csv`, `.txt` or `.pdf`, or pasted Tally-style ledger text.

Original app by Ankit Kumar. This branch runs it inside the RS Infotech portal.

## How it runs inside the portal

The portal reads `portal-app.json`, installs `requirements.txt` and mounts
`vendor_reconciliation_app:application` at `/vendor-reconciliation/`.

- **No login of its own.** The portal handles accounts, sessions and access. The
  app reads `environ["portal.user"]` and sets no cookie. The old login,
  registration and `data/users.json` are gone.
- **Client companies only.** A user with no `company_id` (portal staff) gets 403.
- **Data belongs to the company.** Everyone in a company shares the same history
  and reports. Every query is filtered by the company of the signed-in user.
- **Shared database.** It uses `environ["portal.engine"]` and creates one table,
  `vendor_reconciliation_history`, on first use. Each row holds the summary, the
  output rows and the Excel report. Nothing is written next to the code.
- **Limits.** Uploads up to 8 MB; the output table shows 25 rows per page; the
  newest 25 reconciliations are kept per company.
- **Writes** need the `X-Requested-With: XMLHttpRequest` header (CSRF second
  layer behind the portal's SameSite=Lax cookie).
- **The built frontend is committed** in `frontend/dist`, because the portal
  host does not run `npm`. After changing `frontend/src`, run the build again
  and commit `dist`.

## Run standalone for development

`dev_server.py` plays the portal: it injects a fake `portal.user`, a SQLite
engine (`dev.db`) and the table prefix. Flask and SQLAlchemy are listed
separately because the portal provides them.

```
pip install -r requirements.txt flask sqlalchemy
python dev_server.py
# -> http://127.0.0.1:5000/vendor-reconciliation/
```

Set `DEV_COMPANY_ID=2` to see another company's (empty) view. Never expose the
dev server: it has no authentication.

Frontend changes:

```
cd frontend
npm ci
npm run build          # writes frontend/dist, served by the Flask app
npm run dev            # optional: Vite on :5173, proxies /api to dev_server.py
```

Tests (SQLite, no server needed; needs `frontend/dist` built):

```
python tests/test_portal.py
```

Never commit real ledgers, statements or generated reports - they are company data.

## Layout

```
portal-app.json              manifest the portal reads
requirements.txt             packages the portal does not already provide
vendor_reconciliation_app.py entry point (application = Flask app)
vendor_reconciliation/
  app.py                     routes, portal gate, paging
  db.py                      SQLAlchemy Core table, scoped to one company
  reconciliation.py          parsing, matching and the Excel report
frontend/
  src/                       React app (presentation only)
  dist/                      built output served by Flask
dev_server.py                development only
tests/test_portal.py
```

## Reconciliation categories

- **A** payments / receipts in the company ledger not in the vendor statement.
- **B** debit notes / adjustments not matched.
- **C** vendor invoices not found in the company ledger.
- **D** amount differences on matched references.
- **E** other unmatched company entries needing review.

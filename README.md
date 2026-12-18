# Vendor Account Reconciliation Dashboard

Compares the company's account statement (Excel, one sheet with many vendors)
with the ledger a vendor sends (PDF, named by the vendor account number, e.g.
`00000027.pdf`). It picks that vendor's block from the Excel statement, matches
the two sides, and produces an Excel report in the reference format: a balance
bridge from the vendor's balance to the company's books, sections A-E and an
Audit Trail sheet. The bridge ends in a control check that must be 0.00.

Matching, in order: invoice / document number (and company vouchers such as
`DN...` named in the vendor's narration), then identical amounts on nearby
dates, then amounts within Rs 1. Both statements are checked against their own
Opening / Closing lines, and a statement that does not add up is refused rather
than reconciled wrongly. The company's books are taken as at the vendor ledger's
end date unless a later "as at" date is given.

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

Tests (SQLite, no server needed; needs `frontend/dist` built and `pip install reportlab`
to draw the synthetic vendor PDFs):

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

- **A** payments in the company books not in the vendor ledger.
- **B** debit / credit notes not matched (either side).
- **C** invoices not matched (either side).
- **D** amount differences on matched references (decimal and larger).
- **E** everything else: opening balance difference, TDS and payments only the
  vendor shows, company entries posted after the vendor ledger ends.

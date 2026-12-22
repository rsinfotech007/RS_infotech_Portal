# Academy Management Website

Student records for a Taekwondo academy: registration, attendance, fees, belt promotion and a dashboard.
It runs inside the RS Infotech portal at `/academy-management-website/` and follows the portal's `docs/APP_CONTRACT.md`.

- **No login of its own.** The portal handles accounts and access.
- **Data belongs to the company.** Everyone in a client company shares its students; every query is filtered by `company_id`.
- **Shared database.** Four tables starting with `academy_management_website_`, created on first use.
- **Fees are monthly**, one full payment per student per month, in rupees. Nothing before a student's "Fees start from" month counts as unpaid.
- **Belts** are listed lowest to highest in `static/belts.json`. Do not rename a belt that students already hold.

## Run and test

```
pip install -r requirements-dev.txt
python dev_server.py      # http://127.0.0.1:5000/academy-management-website/ (fake user, SQLite in dev.db)
python -m pytest -q
```

Set `DEV_COMPANY_ID=2` to see another company's view. Never expose the dev server, it has no login.

## Files

```
portal-app.json                      manifest the portal reads
academy_management_website_app.py    tables, rules and API (Flask)
index.html, static/                  the pages (plain JavaScript, no build step)
dev_server.py, tests/                development only
```

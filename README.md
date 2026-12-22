# Academy Management Website

Student records for a Taekwondo academy: registration, attendance, fees, belt promotion and a dashboard.
It runs inside the RS Infotech portal at `/academy-management-website/` and follows the portal's `docs/APP_CONTRACT.md`.

- **No login of its own.** The portal handles accounts and access.
- **Data belongs to the company.** Everyone in a client company shares its students; every query is filtered by `company_id`.
- **Shared database.** Tables start with `academy_management_website_`. They are created on first use, and columns added in a newer version are added to existing tables the same way.
- **Fees are monthly**, one full payment per student per month, in rupees. Total = admission + monthly - discount, worked out on the server. Nothing before a student's "Fees start from" month counts as pending.
- **Student IDs and receipt numbers** count up separately for each company and are never reused.
- **Branches and coaches** are managed by each company on the Student Registration page.
- **Photos** are shrunk in the browser to a small JPEG and kept in the database.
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

# App contract (for vendor-analyzer, worker-digitizer and every future app)

An app is a **plain WSGI callable** that lives in `apps/<slug>/` and is mounted by the portal at `https://app.infotech-rs.com/<slug>/`.
The portal handles login, passwords, sessions and "who may open this app". **Your app must not.**

## Folder and manifest
```
apps/<slug>/
  portal-app.json
  requirements.txt
  <your code>
```
`portal-app.json`:
```json
{"name": "Vendor Analyzer", "slug": "vendor-analyzer", "entry": "vendor_analyzer_app:application",
 "requirements": "requirements.txt", "db_prefix": "vendor_analyzer_"}
```
* `slug` = folder name = URL prefix. Lowercase letters, numbers, `-`.
* `entry` = `module:callable`. The callable is a WSGI app (Flask: `application = app`). **The module name must be unique across apps** (use `<slug>_app`): all apps share one Python process, and the portal refuses to mount a module whose file is outside the app folder.
* `db_prefix` = the slug with `-` turned into `_`, plus `_`. Every table you create starts with it.
* Keep `requirements.txt` small. The portal already provides Flask, SQLAlchemy, PyMySQL, argon2-cffi, cryptography, pyotp, python-stdnum: do not pin different versions of those.

## What the portal gives you (in the WSGI `environ`)
| key | value |
|---|---|
| `portal.user` | `{"id", "username", "company_id", "role"}`: set by the gateway, cannot be forged by a browser |
| `portal.engine` | a shared SQLAlchemy `Engine` (do not create your own pool: the host allows few DB connections) |
| `portal.db_prefix` | your table prefix, e.g. `hello_` |
| `portal.sub_companies` | a function `sub_companies(include_inactive=False)` returning the list of **companies your user's client deals with** (see below). It takes no company id: the portal fixes it to the logged-in user's company |
| `portal.company` | a function `company()` returning your user's **own** client company as `{"name", "gst_number", "address_line1", "address_line2", "city", "state", "country"}` (unfilled values are `""`), or `None`. Like `portal.sub_companies` it takes no company id, and each call is one short query |
| `SCRIPT_NAME` | `/<slug>`: the URL prefix. `PATH_INFO` is the part after it |

## The client's other companies (`portal.sub_companies`)
An admin can keep, for each client, a list of the companies that client deals with (its own customers, companies it supplies workers to, ...). Call `environ["portal.sub_companies"]()` when you need it, for example to fill a dropdown. It returns a list of plain dicts sorted by name:
`{"id", "name", "invoice_name", "gst_number", "address_line1", "address_line2", "city", "state", "country", "contact_person", "contact_phone", "email", "active"}`.
* It returns `[]` when the client has not switched the list on, or the user has no company. It only ever returns the logged-in user's client: you cannot ask for another.
* `invoice_name` is the legal name to print on a bill, `""` when it is the same as `name`. Several units of one firm may share it.
* **The `id` is permanent.** Rows are never deleted or renumbered (an admin can only make one inactive). **Store the `id`, never the name**, and look the name up again whenever you display a record (names can be corrected later).
* By default only **active** companies are returned: use that for dropdowns. Call `sub_companies(include_inactive=True)` when you **show old records**, so a record saved with a company that was later deactivated still shows its name.
* **Check what the form sends.** Before saving, confirm the submitted id is in the *active* list (`any(s["id"] == submitted for s in sub_companies())`). Never trust the id from the form.
* Call it only when needed (one short database query per call, no connection is kept). Do not cache it across requests: an admin may change it at any time.

## Rules (the portal cannot enforce all of these: your code must)
1. **Work under a URL prefix.** Build every link and form action from `SCRIPT_NAME` (Flask: mount with `APPLICATION_ROOT`/use `url_for`; static files and redirects too). Never write `href="/login"` style root links except to the portal's own `/apps`.
2. **No login code.** No login page, no password table, no session cookie of your own. Read `environ["portal.user"]`. If it is missing, return 500: the gateway always sets it.
3. **Tenant isolation: every query is filtered by `company_id`**, taken from `environ["portal.user"]["company_id"]`, never from the URL, form or JSON body. Every table you own has a `company_id` column (indexed). Single-record URLs (`/orders/5`) must check the row belongs to the user's company, otherwise answer 404.
4. **Never read the portal's tables** (`users`, `companies`, `sub_companies`, `apps`, `audit_log`, ...), `.env`, or the portal's cookies (the gateway removes them from `HTTP_COOKIE`). Use `portal.company` for your user's own company and `portal.sub_companies` for the list of other companies it deals with.
5. **Only your own tables** (`db_prefix...`). Create them idempotently at first use (`metadata.create_all(engine)`) or with your own migration. Do not drop or alter other tables.
6. **Forms need CSRF protection.** The portal cookie is SameSite=Lax, which blocks cross-site POSTs in modern browsers; add your own token on state-changing forms as a second layer.
7. **Be light.** The host has 3 CPU / 3 GB shared by every site: no background threads or loops, no big files in memory, paginate lists to 25 rows, import heavy libraries lazily. Upload size should be limited (the portal limits only its own pages to 1 MB).
8. **Write only inside your own folder or `tmp/`.** No logs to files: write to `stderr`.
9. The portal sends no email. If your app needs to email people, ask the developer.

## Tiny example
See `apps/hello/hello_app.py` (about 40 lines) and the tests in `tests/test_portal.py` (`test_hello_tenant_scoping`).

## Installing from GitHub (Phase 2)
The admin adds `https://github.com/<owner>/<name>`; the portal downloads the repo zip, checks `portal-app.json`, installs `requirements.txt`, then switches `apps/<slug>/current` to the new release. Extra rules your repo must follow:
* `portal-app.json` at the **repo root** with `name`, `slug`, `entry`, `db_prefix` (and optionally `requirements`). The slug must not be `login, logout, apps, admin, forgot, change-password, setup, hooks, static, favicon.ico`. `db_prefix` must equal the slug with `-` turned into `_`, plus `_`.
* `requirements.txt` may list **package names and versions only** (no `-r`, `-e`, `--index-url`, URLs or `pkg @ url`). The portal's own packages are pinned: your app cannot change Flask, SQLAlchemy, PyMySQL, argon2-cffi, cryptography, pyotp, python-stdnum or alembic.
* At most 5,000 files, 30 MB download, no symlinks. The module named in `entry` is imported in a clean child process before the switch; if that fails the old release keeps running.
* Your tables are kept when the app is removed: do not rely on cleanup.

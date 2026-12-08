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
* Keep `requirements.txt` small. The portal already provides Flask, SQLAlchemy, PyMySQL, argon2-cffi, cryptography, pyotp: do not pin different versions of those.

## What the portal gives you (in the WSGI `environ`)
| key | value |
|---|---|
| `portal.user` | `{"id", "username", "company_id", "role"}`: set by the gateway, cannot be forged by a browser |
| `portal.engine` | a shared SQLAlchemy `Engine` (do not create your own pool: the host allows few DB connections) |
| `portal.db_prefix` | your table prefix, e.g. `hello_` |
| `SCRIPT_NAME` | `/<slug>`: the URL prefix. `PATH_INFO` is the part after it |

## Rules (the portal cannot enforce all of these: your code must)
1. **Work under a URL prefix.** Build every link and form action from `SCRIPT_NAME` (Flask: mount with `APPLICATION_ROOT`/use `url_for`; static files and redirects too). Never write `href="/login"` style root links except to the portal's own `/apps`.
2. **No login code.** No login page, no password table, no session cookie of your own. Read `environ["portal.user"]`. If it is missing, return 500: the gateway always sets it.
3. **Tenant isolation: every query is filtered by `company_id`**, taken from `environ["portal.user"]["company_id"]`, never from the URL, form or JSON body. Every table you own has a `company_id` column (indexed). Single-record URLs (`/orders/5`) must check the row belongs to the user's company, otherwise answer 404.
4. **Never read the portal's tables** (`users`, `companies`, `apps`, `audit_log`, ...), `.env`, or the portal's cookies (the gateway removes them from `HTTP_COOKIE`).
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
* `requirements.txt` may list **package names and versions only** (no `-r`, `-e`, `--index-url`, URLs or `pkg @ url`). The portal's own packages are pinned: your app cannot change Flask, SQLAlchemy, PyMySQL, argon2-cffi, cryptography, pyotp or alembic.
* At most 5,000 files, 30 MB download, no symlinks. The module named in `entry` is imported in a clean child process before the switch; if that fails the old release keeps running.
* Your tables are kept when the app is removed: do not rely on cleanup.

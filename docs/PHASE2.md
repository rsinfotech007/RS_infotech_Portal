# Phase 2: apps from GitHub (built)

Admins add, update, roll back and remove client apps from **Admin → Apps**. This page says what exists and what was left out.

## What was built
| Piece | Where |
|---|---|
| Add from GitHub (strict `https://github.com/<owner>/<name>` only, branch, optional private token, required "written by us" tick box) | `portal/admin.py` `app_new`, `portal/installer.py` `start_add` |
| Deploy / Update, Roll back (one release), Switch on/off, Remove | `installer.start_deploy / rollback / remove` |
| Download: `GET api.github.com/repos/<o>/<n>/zipball/<branch>`; the redirect is followed **only** to `https://codeload.github.com` and the token is **not** sent there; at most 2 requests | `installer.download` |
| Safe unpack: refuses `..`, absolute paths, symlinks, >5,000 files, >30 MB download, >100 MB unpacked | `installer.unpack` |
| Manifest checks: `slug` (not reserved, not taken), `entry` = `module:callable`, `db_prefix` = slug with `-`→`_` plus `_` | `installer.read_manifest` |
| One detached worker: pip (low priority, `--no-cache-dir --no-input --disable-pip-version-check --prefer-binary`, constrained to the portal's own package versions) → import check in a child interpreter → atomic `current` switch → keep 3 releases → touch `tmp/restart.txt` | `portal/finish_install.py` |
| Webhook `POST /hooks/github/<slug>` (HMAC-SHA256, 1 MB cap, 404 with no body on any failure) | `portal/hooks.py` |
| Encrypted values (GitHub token, webhook secret) with `FERNET_KEY`; never rendered, logged or put in a URL | `security.encrypt` |

## Layout on the server
```
apps/<slug>/releases/<yyyymmddHHMMSS>-<sha7>/   # unpacked repo, newest 3 kept
apps/<slug>/current -> releases/<id>             # symlink, swapped with rename (atomic)
```
The gateway already loads `apps/<slug>/current` when present. The deploy workflow protects `apps/*` (except `apps/hello`) from `rsync --delete`.

## Limits (all enforced, all tell the admin why)
* **One install at a time** across all apps (a row with `status=installing` younger than 15 minutes). A row stuck longer shows **Failed (timed out)**.
* **Cooldown:** a new install within 60 seconds of the last one is refused.
* Download 30 MB, 100 MB unpacked, 5,000 files, `requirements.txt` may list only package names (no `-r`, no URLs, no options).
* Install log `tmp/install-<slug>.log` is capped at 200 KB and removed when the install ends (or after 24 h by the daily clean-up).
* GitHub is contacted only on a click or a valid webhook, never on a page load.
* Every refusal shows a plain message on the Apps screen **and** is recorded in the Activity log (reason and app only, no secrets). Wrong webhook signatures answer `404` with no body and are logged at most once a minute.

## Failure handling
A failed download, unpack, pip or import check sets the app to **Failed: <reason>**, deletes the half-installed release, and leaves the previous release running. A broken app shows the maintenance page for its own address only.

## Data (migration `0003_github_apps`)
`apps` gains `token_enc`, `current_release`, `status`, `status_detail`, `installing_since`; new table `app_releases(id, app_id, release_name, commit_sha, created_at, status)`. Settings keys: `webhook_secret_enc`, `last_deploy_at`, `hook_fail_logged_at`, `dropped_requests`. The migration only adds, checks before each step (safe to re-run) and drops nothing.

## Left out on purpose
* No per-app virtualenv: app requirements go into the portal's one venv (a conflict is reported as Failed).
* No live progress or polling: the page asks the admin to refresh.
* **Requirements are not reverted on rollback** (the Roll back button says so).
* Changing a stored token = Remove + Add again.
* No private-repo support beyond a fine-grained token; no GitHub Apps/OAuth.
* **Apps run inside the portal process** and can read everything the portal can; the contract is a convention. Only add repositories written by us.
* Rollback goes back one release at a time, never beyond the 3 kept.

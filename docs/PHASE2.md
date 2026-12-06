# Phase 2 design: apps from GitHub (NOT implemented yet)

The Phase 1 code already has the hooks: the `apps` table has `repo_url` and `branch`; `services.app_dir()` already prefers `apps/<slug>/current`; the gateway loads apps lazily and retries a failed app after a minute; the restart file path is checked by Diagnostics.

## Admin screens ("Apps")
* **Add an app from GitHub**: paste the repo link (`https://github.com/owner/name`), branch (default `main`), tick "this repo is private" to enter a token. Button: **Add**.
* Each app row: **Deploy / Update** (download the newest commit of the branch), **Rollback** (go back one release, with confirmation), **Switch on/off**.
* A status line in plain English: "Installed version a1b2c3d, 12 Mar 14:02", "Installing packages… (refresh in a minute)", "Failed: see details".

## Data
* `apps` gains `token_enc` (Fernet, same key as SMTP password), `current_release`, `status` (`idle|installing|failed`), `status_detail`.
* New table `app_releases(id, app_id, commit_sha, created_at, status)` (kept to 3 per app).
* Setting `github_webhook_secret_enc`.

## Folder layout (per app)
```
apps/<slug>/releases/<yyyymmddHHMMSS>-<sha7>/   # unpacked repo, 3 kept
apps/<slug>/current -> releases/<newest>         # symlink, switched atomically (rename of a temp link)
```
Do not store a venv per app: app requirements are installed into the portal's single venv (`pip install -r requirements.txt` with a `--constraint` file made from the portal's own `requirements.txt`, so an app cannot upgrade Flask or SQLAlchemy underneath the portal). Conflicting pins are reported as "Failed".

## Download (GitHub API, no git binary, no clone)
1. `GET https://api.github.com/repos/{owner}/{name}/zipball/{branch}` with `Authorization: Bearer <token>` only when a token is stored (fine-grained, read-only "Contents" on that one repo). The redirect to `codeload.github.com` is followed without the header.
2. Stream to `tmp/` with a size cap (30 MB), extract with `zipfile` after rejecting paths that escape the folder (zip-slip) and symlinks, and reject if `portal-app.json` is missing, has a different `slug`, or `entry` does not look like `module:callable`.
3. Move into `releases/<id>/`, then run the install step.

## Installing without a daemon
Requests must never wait for `pip`. "Deploy" does: write `status=installing`, start `subprocess.Popen([python, "-m", "pip", "install", "-r", ..., "--constraint", ...], start_new_session=True)` writing to `tmp/install-<slug>.log` (capped, then deleted), and returns at once. A small script `portal/finish_install.py` (run by that same detached process after pip finishes) verifies the import of the entry module in a child interpreter, then switches the `current` link, records the release, prunes old releases and touches `tmp/restart.txt`. The admin page shows the state by reading the status row and, while `installing`, the tail of the log (the page asks the visitor to refresh; no JS polling). A stale `installing` row older than 15 minutes is shown as "Failed (timed out)". No threads, no schedules.

## Rollback
Point `current` at the previous release (atomic link swap), update `current_release`, touch `tmp/restart.txt`. Requirements are not reverted (they were installed additively); the page says so. Only 3 releases are kept, so rollback beyond 3 back is not offered.

## Webhook (optional auto-update)
`POST /hooks/github/<slug>` (reserved in the gateway like `login`): verify `X-Hub-Signature-256` = `HMAC-SHA256(secret, raw body)` with `hmac.compare_digest`, accept only the configured branch, answer `202` immediately and start the same detached install. Without a valid signature: `404`, no body. The secret is generated in Settings and shown once for pasting into GitHub.

## Restart
`touch tmp/restart.txt` (Passenger reloads all workers on the next request). Diagnostics already tests that the folder is writable.

## Limits and risks
* GitHub API: 60 req/h unauthenticated, 5000 with a token: one download is 1-2 requests.
* Apps run in the portal's process and can technically read everything the portal can: the contract is a convention, so only install repos you control. This is the main reason for the explicit "Add app" confirmation text.
* Disk: 3 releases × app size; the Diagnostics page already reports size and file count.

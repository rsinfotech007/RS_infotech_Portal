# Plan and schema (Phase 0 + 1)

## Plan
1. `portal/` Flask package: `db`, `models`, `security`, `services`, `auth` (public + admin login), `admin`, `diagnostics`, `gateway`.
2. `gateway.Gateway` is the WSGI `application`. For `/login /apps /admin ...` it hands over to Flask. For any other first path segment it authenticates the session, checks company access, strips `X-Portal-*`, sets `environ["portal.user"]`, then calls the lazily imported app mounted at `/<slug>`.
3. Sessions are signed cookies (no server table): `{uid, session_version, t0 (login), t (last seen)}`. Idle and 8 h limits are checked on every request; "log out everywhere" bumps `users.session_version`. Two cookies: `rs_session` (clients, path `/`, SameSite=Lax) and `rs_admin` (admins, path `/admin`, SameSite=Strict).
4. Login limits live in `login_attempts` (DB, shared by all workers). Pruning runs at most once a day, inside a login request.
5. Sample app `apps/hello` proves the contract and tenant scoping.
6. Tests on SQLite; deploy workflow; docs.

## Schema
| table | columns |
|---|---|
| companies | id, name (unique), created_at |
| users | id, username (unique, lowercase), email, password_hash (argon2id), role (`admin`/`user`), company_id (null for admins), disabled, must_change_password, failed_count, last_login_at, totp_secret (Fernet), totp_confirmed, session_version, created_at |
| apps | id, slug (unique), name, repo_url, branch, enabled, created_at |
| company_apps | company_id, app_id (composite PK, cascade) |
| audit_log | id, at, actor, ip, action, detail (pruned after 180 days) |
| password_resets | id, user_id (cascade), token_hash (sha256, unique), expires_at, used_at, created_at |
| settings | key (PK), value (SMTP details, SMTP password encrypted, `admin_2fa`, `last_prune`) |
| login_attempts | id, at, ip, username, ok (pruned after 1 day) |

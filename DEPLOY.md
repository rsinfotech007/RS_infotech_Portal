# Deploying the RS Infotech Portal (HostyCare cPanel)

Each step is marked **[ADMIN]** (browser only, cPanel) or **[DEVELOPER]** (needs a terminal or GitHub). Nothing here has been run against the real server yet: tick the boxes as you go and tell the developer about anything that looks different.

## One-time setup

1. **[ADMIN]** cPanel → *Domains* (or *Subdomains*) → create `app.infotech-rs.com`. Document root: leave the suggested one.
2. **[ADMIN]** cPanel → *MySQL® Databases* → create a database and a user, add the user to the database with **ALL PRIVILEGES**. Write down the database name, user and password.
3. **[ADMIN]** cPanel → *SSL/TLS Status* → run AutoSSL for `app.infotech-rs.com` so the address starts with `https://`.
4. **[ADMIN]** cPanel → *Setup Python App* → **Create Application**: Python 3.10 or newer, Application root `portal`, Application URL `app.infotech-rs.com`, Startup file `passenger_wsgi.py`, Entry point `application`. Save.
5. **[DEVELOPER]** Make two random secrets (any computer with Python):
   ```
   python -c "import secrets;print(secrets.token_urlsafe(48))"
   python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
   ```
   The first is `SECRET_KEY`, the second `FERNET_KEY`. **Keep a copy of both in a password manager**: losing `FERNET_KEY` means the saved two-step codes cannot be read again. Make a third random string for `SETUP_TOKEN`.
6. **[ADMIN]** cPanel → *File Manager* → folder `portal` → create the file `.env` (copy from `.env.example`) and fill in: `SECRET_KEY`, `FERNET_KEY`, `DATABASE_URL=mysql+pymysql://DBUSER:DBPASS@localhost/DBNAME?charset=utf8mb4`, `SETUP_TOKEN`, `PORTAL_URL=https://app.infotech-rs.com`. (A password with symbols such as `@` or `/` must be URL-encoded, or choose a simpler password.) Never share this file and never put it on GitHub.
7. **[DEVELOPER]** Allow GitHub to log in: cPanel → *SSH Access* → *Manage SSH Keys* → import the public half of a new deploy key (`ssh-keygen -t ed25519 -f deploy_key`) and click **Authorize**. In the GitHub repository → *Settings → Secrets and variables → Actions* add: `SSH_HOST`, `SSH_USER`, `SSH_PORT`, `SSH_PRIVATE_KEY` (the whole private key file), `DEPLOY_PATH` (for example `/home/CPANELUSER/portal`). If HostyCare shows no SSH Access, ask them to enable it for the account.
8. **[DEVELOPER]** Push to `main` (or run the workflow by hand: *Actions → Deploy portal → Run workflow*). It tests, uploads, installs packages, creates the database tables (`alembic upgrade head`) and restarts the portal. If it cannot find the virtualenv, check the `ACT=` line in `.github/workflows/deploy.yml` against the folder shown in *Setup Python App*.
9. **[ADMIN]** Open `https://app.infotech-rs.com/setup`. Type the `SETUP_TOKEN`, then a username and a password of at least 10 characters. This page only works while no administrator exists.
10. **[ADMIN]** Back in the File Manager, open `.env` and **delete the `SETUP_TOKEN` line**, then in *Setup Python App* press **Restart**. (The page already switches itself off once an administrator exists; this is the second lock.)
11. **[ADMIN]** Log in at `https://app.infotech-rs.com/admin/login`. Open *Diagnostics* → **Run the checks now** and send the result to the developer if anything says *Fail*. Then create a **second administrator account** (*Users → Add a person → Administrator*) and keep its password somewhere safe: it is your way back in if the first one is locked or forgotten.
12. **[ADMIN]** Add a client company (*Companies → Add a client company*), tick its apps, then *Users → Add a person*. Print the credential slip and hand it over.

## Nightly backup (the host keeps backups only briefly)

13. **[DEVELOPER]** Create `~/.my.cnf-portal` (`chmod 600`):
    ```
    [client]
    user=DBUSER
    password=DBPASS
    ```
    and the folder `~/backups`.
14. **[ADMIN]** cPanel → *Cron Jobs* → add (once per day, 02:15). One line; it keeps the last 7 days:
    ```
    15 2 * * * mysqldump --defaults-extra-file=$HOME/.my.cnf-portal --single-transaction DBNAME | gzip > $HOME/backups/portal-$(date +\%a).sql.gz
    ```
    (`DBNAME` is the database name from step 2. The backslash before `%` is required in cron.)
15. **[ADMIN]** Copy it off the server **every week**: cPanel → *File Manager* → `backups` → right-click a file → **Download**, and keep it on your own computer or drive. (Developer alternative from a PC: `scp USER@HOST:backups/portal-*.sql.gz .`.) Also keep the `.env` file contents in your password manager.

## Day to day
* **Forgotten passwords:** the person types their username on the “forgot” page; you see it under *Requests* (also counted on the Home page). Press **Reset password**, then give them the printed slip or tell them the password. Nothing is emailed: there is no email in the portal.
* New client, new person, forgotten password: everything is in the admin pages. No terminal needed.
* Updating the portal: **[DEVELOPER]** push to `main`.
* Restore a backup: **[DEVELOPER]** `gunzip -c portal-Mon.sql.gz | mysql --defaults-extra-file=$HOME/.my.cnf-portal DBNAME`.

## Before you push (every time a migration is included)
**[ADMIN]** The deploy runs `alembic upgrade head` by itself, and MariaDB cannot undo a half-finished schema change. So **before you push** a version that includes a new migration (the Phase 2 push does): cPanel → *Cron Jobs* is for nightly copies, but make one **by hand now**: cPanel → *Backup* → *Download a MySQL Database Backup* → pick the portal database → keep the file. Then push.

**Per-person app access (migration `0005`):** the first deploy that includes it gives every existing client user all the apps their company has today, so nobody loses access. From then on access is chosen per person.

## Adding an app from GitHub  **[ADMIN]**
1. *Admin → Apps → Add an app from GitHub*. Paste the link (`https://github.com/owner/name`), keep branch `main`, tick the box that says the app was written by us, press **Add and install**. Wait a minute and refresh: the line under the app should say *Installed version …*.
2. **Private repository?** On GitHub: *Settings (your profile) → Developer settings → Personal access tokens → Fine-grained tokens → Generate*. Choose **only the one repository**, permission **Contents: Read-only**, nothing else. Copy the token, tick “This repository is private” and paste it. It is stored encrypted and never shown again; to change it, Remove the app and Add it again.
3. Give the app to a company: *Companies → (company) → tick the app → Save*. Then give it to the people who need it: *Users → (person) → “Which apps can … open?”*. A person can open an app only when the **company has it and the person was given it**. A new app is not given to existing people automatically.
4. **Update** = press **Deploy / Update**. **Roll back** = press **Roll back** (goes back one version; installed packages are not removed). Only one install runs at a time: if you see *Another install is still running*, wait and try again.
5. **Automatic updates (optional webhook):** *Settings → Make a new webhook secret* (shown once: copy it). In the app's GitHub repository: *Settings → Webhooks → Add webhook*: **Payload URL** `https://app.infotech-rs.com/hooks/github/<app address>` (also shown on the app's card once a secret exists), **Content type** `application/json`, **Secret** the one you copied, **Just the push event**. A push to the app's branch then updates it.

## If an admin is locked out  **[DEVELOPER]**
Use this only when **no other administrator** can log in and reset the person (*Users → the person → Give a new password*). Keep **at least two active administrators** at all times: the Home page shows a red warning when fewer than two exist.

1. Log in over SSH (cPanel → *SSH Access*, or your SSH client) and activate the app's virtualenv. cPanel → *Setup Python App* shows the exact `source …/activate` line to copy:
   ```
   source ~/virtualenv/portal/3.11/bin/activate && cd ~/portal
   ```
2. Make a one-time temporary password (the account is also switched on if it was off):
   ```
   python scripts/reset_admin_password.py USERNAME
   ```
3. If the admin lost their phone for the two-step code, also switch the code off (they can set it up again at the next login):
   ```
   python scripts/reset_admin_password.py USERNAME --disable-two-step
   ```
4. Give the printed password to the admin; they must choose a new one at once. The action appears in *Activity* as `recovery_script`.

## Things that depend on the host (verify on first deploy)
* The visitor's IP address (used by the login limiter) is read from `REMOTE_ADDR`. If the *Activity* page shows the same server address for everybody, set `TRUST_X_FORWARDED_FOR=1` in `.env`.
* Passenger writes the portal's error log; the portal creates no log files of its own.

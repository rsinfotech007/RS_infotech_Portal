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

## If an administrator is locked out
Only when **no other administrator** can log in and reset them. **[DEVELOPER]** over SSH, inside the app's virtualenv (cPanel → *Setup Python App* shows the `source .../activate` line to copy):
```
cd ~/portal && python scripts/reset_admin_password.py USERNAME
python scripts/reset_admin_password.py USERNAME --disable-two-step    # also for a lost phone
```
It prints a one-time temporary password, switches the account on if it was off, and forces a new password at the next login. The action is written to the *Activity* log. **Always keep a second admin account** so that you almost never need this.

## Things that depend on the host (verify on first deploy)
* The visitor's IP address (used by the login limiter) is read from `REMOTE_ADDR`. If the *Activity* page shows the same server address for everybody, set `TRUST_X_FORWARDED_FOR=1` in `.env`.
* Passenger writes the portal's error log; the portal creates no log files of its own.

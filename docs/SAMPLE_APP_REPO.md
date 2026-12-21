# First test: turn `apps/hello` into its own repository

1. Create a new **private** GitHub repository, for example `RS_hello_app`. Do not add a README or licence (keep it empty).
2. Copy the sample into a fresh folder (outside this project):
   ```
   mkdir hello-repo && cp apps/hello/* hello-repo/ && cd hello-repo
   ```
3. Edit `portal-app.json` so the address is **not** the built-in one. The built-in `hello` app already exists in the portal, and an address can only be used once:
   ```json
   {"name": "Hello (from GitHub)", "slug": "hello-gh", "entry": "hello_gh_app:application",
    "requirements": "requirements.txt", "db_prefix": "hello_gh_"}
   ```
   Rename `hello_app.py` to `hello_gh_app.py` (the module name must be unique across apps). The sample builds its table name from `portal.db_prefix`, so nothing else changes. It also lists the client's other companies from `portal.sub_companies()` (names only; it shows nothing until an admin ticks the box on the company's Manage page and adds some).
4. Push:
   ```
   git init -b main && git add . && git commit -m "Hello sample app" && git remote add origin https://github.com/OWNER/RS_hello_app.git && git push -u origin main
   ```
5. In the portal: **Admin → Apps → Add an app from GitHub**. Paste the link, tick "private" and paste a read-only fine-grained token if the repo is private, tick the box, press **Add and install**. Refresh after a minute: it should say *Installed version …*.
6. **Admin → Companies →** open a company → tick the new app → Save. A user of that company can now open `/hello-gh/`.
7. Change something, push, press **Deploy / Update**; try **Roll back**; then **Remove** (the table `hello_gh_notes` stays).

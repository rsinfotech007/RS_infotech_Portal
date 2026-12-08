"""Apps from GitHub: strict input checks, safe download/unpack, and the install bookkeeping.
Stdlib only. Nothing here runs on a page load: only on an admin click or a valid webhook."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

from sqlalchemy import select

from . import security, services
from .db import Session, utcnow
from .models import App, AppRelease

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tmp")
CAP_DOWNLOAD, CAP_UNPACKED, CAP_FILES, KEEP = 30 * 1024 * 1024, 100 * 1024 * 1024, 5000, 3
STALE, COOLDOWN = timedelta(minutes=15), timedelta(seconds=60)
REPO_RE = re.compile(r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})")
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
ENTRY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*")
UA = {"User-Agent": "rs-infotech-portal"}


class Fail(Exception):
    """A refusal or failure with a plain-English reason that is safe to show (never has secrets)."""


def clean_env():
    keep = ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP", "LANG", "VIRTUAL_ENV")
    return {k: v for k, v in os.environ.items() if k in keep}  # apps and pip never see .env values


# ---- input checks ----------------------------------------------------------
def parse_repo(url):
    m = REPO_RE.fullmatch((url or "").strip())
    if not m or m.group(2).strip(".") == "":
        raise Fail("The repository link must look like https://github.com/owner/name")
    return m.group(1), m.group(2)


def check_branch(branch):
    if not BRANCH_RE.fullmatch(branch) or ".." in branch or "//" in branch or branch.endswith(("/", ".lock")):
        raise Fail("That branch name is not allowed.")
    return branch


def read_manifest(folder, expect_slug=None):
    try:
        with open(os.path.join(folder, "portal-app.json"), encoding="utf-8") as f:
            m = json.load(f)
        slug, entry, prefix, name = m["slug"], m["entry"], m["db_prefix"], str(m["name"])[:120]
    except (OSError, ValueError, KeyError, TypeError):
        raise Fail("The repository has no valid portal-app.json (it needs name, slug, entry and db_prefix).")
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or slug in services.RESERVED:
        raise Fail(f"The app address “{str(slug)[:40]}” is not allowed: use lowercase letters, numbers and dashes, and not a name the portal uses.")
    if expect_slug and slug != expect_slug:
        raise Fail(f"The repository now says its address is “{slug}”, but this app is “{expect_slug}”.")
    if not isinstance(entry, str) or not ENTRY_RE.fullmatch(entry):
        raise Fail("portal-app.json: entry must look like module:callable.")
    if prefix != slug.replace("-", "_") + "_":
        raise Fail(f"portal-app.json: db_prefix must be “{slug.replace('-', '_')}_”.")
    return {"name": name, "slug": slug, "entry": entry, "requirements": str(m.get("requirements") or "requirements.txt")}


# ---- download --------------------------------------------------------------
def http(url, headers):
    """One request, redirects NOT followed. Returns (status, lowercase headers, file-like body)."""
    import urllib.request
    from urllib.error import HTTPError

    class Stop(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    try:
        r = urllib.request.build_opener(Stop).open(urllib.request.Request(url, headers=headers), timeout=30)
        return r.status, {k.lower(): v for k, v in r.headers.items()}, r
    except HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e


def download(owner, name, branch, token, dest):
    """At most 2 requests. The token goes to api.github.com only, never to the redirect target."""
    h = dict(UA, Accept="application/vnd.github+json")
    if token:
        h["Authorization"] = "Bearer " + token
    st, hd, body = http(f"https://api.github.com/repos/{owner}/{name}/zipball/{quote(branch, safe='/')}", h)
    try:
        if st in (301, 302, 303, 307, 308):
            body.close()
            u = urlsplit(hd.get("location", ""))
            if u.scheme != "https" or u.hostname != "codeload.github.com":
                raise Fail("GitHub tried to send the download to an address we do not trust, so it was stopped.")
            st, hd, body = http(hd["location"], dict(UA))  # no Authorization header here
        if st in (401, 403):
            raise Fail("GitHub refused access. For a private repository check the token (read-only “Contents” access); GitHub also refuses when asked too often.")
        if st == 404:
            raise Fail("GitHub could not find that repository or branch. For a private repository, check the token.")
        if st != 200:
            raise Fail(f"GitHub answered with an error ({st}). Please try again later.")
        if int(hd.get("content-length") or 0) > CAP_DOWNLOAD:
            raise Fail("The download is bigger than 30 MB, so it was refused.")
        size = 0
        with open(dest, "wb") as f:
            while chunk := body.read(65536):
                size += len(chunk)
                if size > CAP_DOWNLOAD:
                    raise Fail("The download is bigger than 30 MB, so it was refused.")
                f.write(chunk)
    finally:
        body.close()


def unpack(zip_path, dest):
    """Safe extract into dest (must not exist). Returns the short commit id from the folder name."""
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise Fail("The download was not a valid zip file.")
    with z:
        infos = z.infolist()
        if not infos or len(infos) > CAP_FILES:
            raise Fail(f"The repository has more than {CAP_FILES:,} files, so it was refused.")
        top = infos[0].filename.split("/")[0]
        total = 0
        for i in infos:
            n = i.filename
            if (n.startswith("/") or "\\" in n or re.match(r"[A-Za-z]:", n) or ".." in n.split("/")
                    or n.split("/")[0] != top):
                raise Fail("The zip contains an unsafe file path, so it was refused.")
            if stat.S_ISLNK(i.external_attr >> 16):
                raise Fail("The zip contains a symbolic link, so it was refused.")
            total += i.file_size
        if total > CAP_UNPACKED:
            raise Fail("The repository is bigger than 100 MB when unpacked, so it was refused.")
        os.makedirs(dest)
        for i in infos:
            rel = i.filename[len(top) + 1:]
            if not rel:
                continue
            target = os.path.join(dest, *rel.split("/"))
            if i.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(i) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    sha = top.rsplit("-", 1)[-1]
    return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else "unknown"


def stage_release(owner, name, branch, token, expect_slug=None):
    """Download + unpack + validate into tmp/. Returns (stage_dir, manifest, sha). Cleans up on failure."""
    os.makedirs(TMP, exist_ok=True)
    tag = os.urandom(4).hex()
    zpath, stage = os.path.join(TMP, f"dl-{tag}.zip"), os.path.join(TMP, f"stage-{tag}")
    try:
        download(owner, name, branch, token, zpath)
        sha = unpack(zpath, stage)
        return stage, read_manifest(stage, expect_slug), sha
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    finally:
        if os.path.exists(zpath):
            os.remove(zpath)


def release_dir(slug, rid):
    return os.path.join(services.APPS_DIR, slug, "releases", rid)


def place_release(slug, stage, sha):
    rid = f"{utcnow():%Y%m%d%H%M%S}-{sha[:7]}"
    os.makedirs(os.path.dirname(release_dir(slug, rid)), exist_ok=True)
    shutil.move(stage, release_dir(slug, rid))
    return rid


# ---- one install at a time, cooldown, status ----------------------------------
def refresh_stale():
    for a in Session.scalars(select(App).where(App.status == "installing", App.installing_since < utcnow() - STALE)):
        a.status, a.status_detail = "failed", "Failed (timed out): the install did not finish in 15 minutes."
        services.audit("deploy_failed", f"{a.slug}: timed out after 15 minutes", actor="installer")
    Session.commit()


def guard_start():
    """None if a new install may start, else the plain-English reason it may not."""
    refresh_stale()
    running = Session.scalar(select(App).where(App.status == "installing"))
    if running:
        return f"Another install is still running ({running.name}). Please wait until it finishes (up to 15 minutes), then try again."
    last = services.get_setting("last_deploy_at")
    if last and utcnow() - datetime.fromisoformat(last) < COOLDOWN:
        return "An install was started less than a minute ago. Please wait a minute and try again."


def refuse(slug, reason, actor=None):
    services.audit("deploy_refused", f"{slug}: {reason}"[:500], actor=actor)
    return False, reason


def spawn(slug, rid=None):
    subprocess.Popen([sys.executable, "-m", "portal.finish_install", slug] + ([rid] if rid else []), cwd=ROOT,
                     start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def mark_started(app):
    app.status, app.status_detail, app.installing_since = "installing", "", utcnow()
    services.set_setting("last_deploy_at", utcnow().isoformat())  # also commits


def start_deploy(app, actor=None):
    """Deploy/Update (button or webhook). The detached worker downloads, installs and switches."""
    why = guard_start()
    if why:
        return refuse(app.slug, why, actor)
    mark_started(app)
    services.audit("deploy_started", app.slug, actor=actor)
    spawn(app.slug)
    return True, "The update has started. It takes a minute or two: refresh this page to see the result."


def start_add(url, branch, token):
    what = "add"
    try:
        owner, name = parse_repo(url)
        what = f"{owner}/{name}"
        branch = check_branch(branch)
        why = guard_start()
        if why:
            raise Fail(why)
        stage, man, sha = stage_release(owner, name, branch, token)
        if Session.scalar(select(App.id).where(App.slug == man["slug"])):
            shutil.rmtree(stage, ignore_errors=True)
            raise Fail(f"An app with the address /{man['slug']}/ already exists.")
    except Fail as e:
        return refuse(what, str(e))
    rid = place_release(man["slug"], stage, sha)
    app = App(slug=man["slug"], name=man["name"], repo_url=f"https://github.com/{owner}/{name}", branch=branch,
              token_enc=security.encrypt(token) if token else None, enabled=True)
    Session.add(app)
    mark_started(app)
    services.audit("app_added", f"{app.slug} from {owner}/{name}@{branch}")
    spawn(app.slug, rid)
    return True, f"“{app.name}” was downloaded and is installing. Refresh this page in a minute."


# ---- rollback / remove ------------------------------------------------------
def switch_current(slug, rid):
    base = os.path.join(services.APPS_DIR, slug)
    cur = os.path.join(base, "current")
    if os.name == "nt":  # developer machines only: no symlink privilege, so use a junction (not atomic)
        import _winapi
        if os.path.lexists(cur):
            os.rmdir(cur)
        _winapi.CreateJunction(os.path.abspath(release_dir(slug, rid)), cur)
        return
    tmp_link = os.path.join(base, f".current-{os.getpid()}")
    if os.path.lexists(tmp_link):
        os.remove(tmp_link)
    os.symlink(os.path.join("releases", rid), tmp_link, target_is_directory=True)
    os.replace(tmp_link, cur)  # atomic swap: requests see the old or the new release, never neither


def touch_restart():
    os.makedirs(TMP, exist_ok=True)
    p = os.path.join(TMP, "restart.txt")
    with open(p, "a"):
        os.utime(p, None)


def rollback(app):
    refresh_stale()
    if app.status == "installing":
        return refuse(app.slug, "This app is installing right now. Please wait until it has finished.")
    rels = Session.scalars(select(AppRelease).where(AppRelease.app_id == app.id).order_by(AppRelease.id.desc())).all()
    idx = next((i for i, r in enumerate(rels) if r.release_name == app.current_release), None)
    if idx is None or idx + 1 >= len(rels) or not os.path.isdir(release_dir(app.slug, rels[idx + 1].release_name)):
        return refuse(app.slug, "There is no older version to go back to.")
    prev = rels[idx + 1]
    switch_current(app.slug, prev.release_name)
    app.current_release, app.status, app.status_detail = prev.release_name, "idle", ""
    Session.commit()
    touch_restart()
    services.audit("app_rolled_back", f"{app.slug} to {prev.commit_sha[:7]}")
    return True, f"Went back to version {prev.commit_sha[:7]}. Packages that were installed for the newer version were not removed."


def remove(app):
    if not app.repo_url:
        return refuse(app.slug, "This app is built into the portal and cannot be removed here.")
    if app.status == "installing":
        return refuse(app.slug, "This app is installing right now. Please wait until it has finished.")
    shutil.rmtree(os.path.join(services.APPS_DIR, app.slug), ignore_errors=True)
    slug, name = app.slug, app.name
    Session.delete(app)  # also deletes the stored token and the release rows (cascade)
    Session.commit()
    touch_restart()
    services.audit("app_removed", slug)
    return True, f"“{name}” was removed. Its saved data (database tables starting with {slug.replace('-', '_')}_) was kept."


def status_line(app):
    """(plain text, css class). The text always carries the meaning, colour is only extra."""
    if app.status == "installing":
        return "Installing, refresh in a minute", "installing"
    if app.status == "failed":
        d = app.status_detail
        return (d if d.startswith("Failed") else "Failed: " + d), "failed"
    if app.current_release:
        ts, sha = app.current_release.split("-", 1)
        return f"Installed version {sha}, {ts[6:8]}/{ts[4:6]}/{ts[:4]} {ts[8:10]}:{ts[10:12]}", "installed"
    return ("Not installed yet", "failed") if app.repo_url else ("Built into the portal", "installed")

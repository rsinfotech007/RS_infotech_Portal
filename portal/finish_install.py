"""Detached worker: python -m portal.finish_install <slug> [release]. Runs after the admin's click.
download (if needed) -> pip (low priority, constrained) -> import check in a child -> atomic switch -> prune -> restart."""
import importlib.metadata as md
import os
import re
import shutil
import subprocess
import sys

from sqlalchemy import select

from . import installer as ins
from . import load_env, security, services
from .db import Session
from .models import App, AppRelease

LOG_CAP = 200 * 1024
BAD_REQ_LINE = re.compile(r"^\s*(-|.*://|.*\s@\s)")


def write_constraints():
    """Pin the portal's own packages to the versions installed now, so an app cannot change them."""
    lines = []
    with open(os.path.join(ins.ROOT, "requirements.txt"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line.strip())
            if m:
                try:
                    lines.append(f"{m.group(0)}=={md.version(m.group(0))}")
                except md.PackageNotFoundError:
                    pass
    os.makedirs(ins.TMP, exist_ok=True)
    path = os.path.join(ins.TMP, "constraints.txt")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def install_requirements(folder, req_name, log):
    req = os.path.realpath(os.path.join(folder, req_name))
    if not req.startswith(os.path.realpath(folder) + os.sep) or not os.path.isfile(req):
        return
    with open(req, encoding="utf-8") as f:
        wanted = [l for l in f if l.strip() and not l.strip().startswith("#")]
    if not wanted:
        return
    if any(BAD_REQ_LINE.match(l) for l in wanted):
        raise ins.Fail("requirements.txt may only list package names and versions (no options or web addresses).")
    cmd = [sys.executable, "-m", "pip", "install", "-r", req, "--constraint", write_constraints(), "--no-cache-dir",
           "--no-input", "--disable-pip-version-check", "--prefer-binary", "-q"]
    os.makedirs(ins.TMP, exist_ok=True)
    with open(log, "wb") as f:
        try:
            p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=ins.clean_env(), timeout=12 * 60)
        except subprocess.TimeoutExpired:
            raise ins.Fail("Installing packages took longer than 12 minutes and was stopped.")
    with open(log, "rb+") as f:  # cap the log at 200 KB
        f.truncate(LOG_CAP)
    if p.returncode:
        with open(log, errors="replace") as f:
            last = [l for l in f.read().splitlines() if l.strip()][-1:] or ["pip failed"]
        raise ins.Fail("Installing packages failed: " + last[0].strip()[:200])


def verify_import(folder, entry):
    mod, _, call = entry.partition(":")
    code = ("import importlib,sys;sys.path.insert(0,sys.argv[1]);m=importlib.import_module(sys.argv[2]);"
            "assert callable(getattr(m,sys.argv[3]))")
    try:
        p = subprocess.run([sys.executable, "-c", code, folder, mod, call], cwd=folder, env=ins.clean_env(),
                           capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise ins.Fail("The app took too long to load when it was tested.")
    if p.returncode:
        last = (p.stderr.strip().splitlines() or ["unknown error"])[-1]
        raise ins.Fail("The app could not be loaded: " + last[:200])


def prune(app):
    rels = Session.scalars(select(AppRelease).where(AppRelease.app_id == app.id).order_by(AppRelease.id.desc())).all()
    for r in rels[ins.KEEP:]:
        if r.release_name != app.current_release:
            shutil.rmtree(ins.release_dir(app.slug, r.release_name), ignore_errors=True)
        Session.delete(r)


def run_job(slug, rid=None):
    app = Session.scalar(select(App).where(App.slug == slug))
    log = os.path.join(ins.TMP, f"install-{slug}.log")
    folder = None
    try:
        if rid is None:
            owner, name = ins.parse_repo(app.repo_url)
            token = security.decrypt(app.token_enc) if app.token_enc else None
            stage, man, sha = ins.stage_release(owner, name, app.branch, token, expect_slug=slug)
            if app.current_release and app.current_release.endswith("-" + sha[:7]):
                shutil.rmtree(stage, ignore_errors=True)
                app.status, app.status_detail, app.installing_since = "idle", "", None
                Session.commit()
                services.audit("deploy_ok", f"{slug}: already up to date", actor="installer")
                return
            rid = ins.place_release(slug, stage, sha)
        folder = ins.release_dir(slug, rid)
        man = ins.read_manifest(folder, slug)
        install_requirements(folder, man["requirements"], log)
        verify_import(folder, man["entry"])
        ins.switch_current(slug, rid)
        app.current_release, app.status, app.status_detail, app.installing_since = rid, "idle", "", None
        Session.add(AppRelease(app_id=app.id, release_name=rid, commit_sha=rid.split("-", 1)[1]))
        prune(app)
        Session.commit()
        ins.touch_restart()
        services.audit("deploy_ok", f"{slug}: {rid}", actor="installer")
    except ins.Fail as e:
        fail(app, str(e), folder)
    except Exception as e:  # never leave the row stuck on "installing"
        fail(app, f"Unexpected error ({type(e).__name__}).", folder)
    finally:
        if os.path.exists(log):
            os.remove(log)


def fail(app, reason, folder):
    if folder and os.path.isdir(folder) and not (app.current_release and folder.endswith(app.current_release)):
        shutil.rmtree(folder, ignore_errors=True)  # the previous release keeps running
    app.status, app.status_detail, app.installing_since = "failed", reason[:290], None
    Session.commit()
    services.audit("deploy_failed", f"{app.slug}: {reason}", actor="installer")


def main(argv):
    from . import db
    if hasattr(os, "nice"):
        os.nice(10)  # pip and the child import inherit the low priority
    load_env()
    db.init_db(os.environ["DATABASE_URL"])
    security.init(os.environ.get("SECRET_KEY", ""), os.environ.get("FERNET_KEY", ""))
    run_job(argv[0], argv[1] if len(argv) > 1 else None)


if __name__ == "__main__":
    main(sys.argv[1:])

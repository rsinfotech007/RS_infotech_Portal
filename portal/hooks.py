"""POST /hooks/github/<slug>: GitHub push webhook. No login, no CSRF; the HMAC signature is the lock."""
import hashlib
import hmac
import json
from datetime import datetime

from flask import Blueprint, request
from sqlalchemy import select

from . import installer, security, services
from .db import Session, utcnow
from .models import App

bp = Blueprint("hooks", __name__)
MAX_BODY = 1024 * 1024


def silent_fail(slug, reason):
    """404 with no body. Counted in the audit log at most once a minute so it cannot be flooded."""
    last = services.get_setting("hook_fail_logged_at")
    if not last or (utcnow() - datetime.fromisoformat(last)).total_seconds() >= 60:
        services.set_setting("hook_fail_logged_at", utcnow().isoformat())
        services.audit("webhook_rejected", f"{slug[:40]}: {reason}", actor="github")
    return "", 404


@bp.post("/hooks/github/<slug>")
def github(slug):
    if (request.content_length or 0) > MAX_BODY:
        return silent_fail(slug, "body too large")
    enc = services.get_setting("webhook_secret_enc")
    if not enc:
        return silent_fail(slug, "no webhook secret set")
    body = request.get_data()
    want = "sha256=" + hmac.new(security.decrypt(enc).encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, request.headers.get("X-Hub-Signature-256", "")):
        return silent_fail(slug, "bad or missing signature")
    app = Session.scalar(select(App).where(App.slug == slug))
    if not app or not app.repo_url:
        return silent_fail(slug, "unknown app")
    if request.headers.get("X-GitHub-Event") == "ping":
        return "", 202
    try:
        ref = json.loads(body).get("ref", "")
    except (ValueError, AttributeError):
        ref = ""
    if ref != "refs/heads/" + app.branch:  # signed, so every one is worth recording
        services.audit("webhook_ignored", f"{slug}: push was not to branch {app.branch}", actor="github")
        return "", 404
    ok, msg = installer.start_deploy(app, actor="github")  # a refusal is audited inside start_deploy
    return "", 202

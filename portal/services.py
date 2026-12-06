"""Small shared helpers: audit, settings, throttling, pruning, apps folder sync, mail."""
import json
import os
from datetime import timedelta

from flask import g, has_request_context, request
from sqlalchemy import delete, func, select

from . import db, security
from .db import Session, utcnow
from .models import App, AuditLog, LoginAttempt, PasswordReset, Setting, User

APPS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "apps")
WINDOW = timedelta(minutes=15)
MAX_FAIL_USER, MAX_FAIL_IP = 5, 20


def client_ip(environ, trust_xff=False):
    if trust_xff and environ.get("HTTP_X_FORWARDED_FOR"):
        return environ["HTTP_X_FORWARDED_FOR"].split(",")[-1].strip()[:45]
    return (environ.get("REMOTE_ADDR") or "")[:45]


def audit(action, detail="", actor=None):
    ip = ""
    if has_request_context():
        from flask import current_app
        ip = client_ip(request.environ, current_app.config.get("TRUST_X_FORWARDED_FOR"))
        if actor is None:
            u = getattr(g, "user", None)
            actor = u.username if u else "-"
    Session.add(AuditLog(actor=(actor or "-")[:64], ip=ip, action=action, detail=detail[:500]))
    Session.commit()


# ---- settings --------------------------------------------------------------
def get_setting(key, default=""):
    row = Session.get(Setting, key)
    return row.value if row else default


def set_setting(key, value):
    row = Session.get(Setting, key)
    if row:
        row.value = value
    else:
        Session.add(Setting(key=key, value=value))
    Session.commit()


# ---- login protection (stored in the DB: several worker processes) -----------
def throttled(ip, username):
    since = utcnow() - WINDOW
    fails = LoginAttempt.ok.is_(False)
    by_user = Session.scalar(select(func.count()).where(fails, LoginAttempt.username == username, LoginAttempt.at > since))
    by_ip = Session.scalar(select(func.count()).where(fails, LoginAttempt.ip == ip, LoginAttempt.at > since))
    return by_user >= MAX_FAIL_USER or by_ip >= MAX_FAIL_IP


def record_attempt(ip, username, ok):
    if ok:  # a good login clears that user's earlier failures
        Session.execute(delete(LoginAttempt).where(LoginAttempt.username == username))
    else:
        Session.add(LoginAttempt(ip=ip, username=username, ok=False))
    Session.commit()


def clear_failures(username):
    Session.execute(delete(LoginAttempt).where(LoginAttempt.username == username))


def maybe_prune():
    """Opportunistic clean-up, at most once a day, inside a normal request (no threads)."""
    today = utcnow().strftime("%Y-%m-%d")
    if get_setting("last_prune") == today:
        return
    set_setting("last_prune", today)
    now = utcnow()
    Session.execute(delete(AuditLog).where(AuditLog.at < now - timedelta(days=180)))
    Session.execute(delete(LoginAttempt).where(LoginAttempt.at < now - timedelta(days=1)))
    Session.execute(delete(PasswordReset).where(PasswordReset.expires_at < now - timedelta(days=1)))
    Session.commit()


# ---- apps folder -> apps table ---------------------------------------------
def app_dir(slug):
    base = os.path.join(APPS_DIR, slug)
    cur = os.path.join(base, "current")  # Phase 2 releases layout
    return cur if os.path.isdir(cur) else base


def sync_apps():
    """Register any apps/<slug>/portal-app.json that is not in the table yet."""
    if not os.path.isdir(APPS_DIR):
        return
    known = set(Session.scalars(select(App.slug)))
    for slug in sorted(os.listdir(APPS_DIR)):
        mf = os.path.join(app_dir(slug), "portal-app.json")
        if slug in known or not os.path.isfile(mf):
            continue
        try:
            with open(mf, encoding="utf-8") as f:
                name = json.load(f).get("name") or slug
        except (OSError, ValueError):
            continue
        Session.add(App(slug=slug, name=str(name)[:120], enabled=True))
    Session.commit()


# ---- listing ---------------------------------------------------------------
def paginate(stmt, page, per=25):
    total = Session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    pages = max(1, -(-total // per))
    page = min(max(page, 1), pages)
    items = Session.scalars(stmt.limit(per).offset((page - 1) * per)).all()
    return {"items": items, "page": page, "pages": pages, "total": total}


def active_admin_count():
    return Session.scalar(select(func.count()).where(User.role == "admin", User.disabled.is_(False)))


# ---- mail ------------------------------------------------------------------
def smtp_config():
    c = {k: get_setting("smtp_" + k) for k in ("host", "port", "user", "from", "security")}
    enc = get_setting("smtp_password_enc")
    c["password"] = security.decrypt(enc) if enc else ""
    return c


def _smtp_connect(c):
    import smtplib
    port = int(c["port"] or 587)
    s = smtplib.SMTP_SSL(c["host"], port, timeout=10) if c["security"] == "ssl" else smtplib.SMTP(c["host"], port, timeout=10)
    if c["security"] == "starttls":
        s.starttls()
    if c["user"]:
        s.login(c["user"], c["password"])
    return s


def smtp_test():
    c = smtp_config()
    if not c["host"]:
        return False, "No email server has been entered yet (Settings page)."
    try:
        _smtp_connect(c).quit()
        return True, f"Connected and signed in to {c['host']}."
    except Exception as e:  # shown to the admin in plain words
        return False, f"Could not connect: {type(e).__name__}: {e}"


def send_mail(to, subject, body):
    from email.message import EmailMessage
    c = smtp_config()
    if not c["host"]:
        raise RuntimeError("email is not set up")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = c["from"] or c["user"], to, subject
    m.set_content(body)
    s = _smtp_connect(c)
    s.send_message(m)
    s.quit()



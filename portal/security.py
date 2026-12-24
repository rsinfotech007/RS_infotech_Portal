"""Passwords, tokens, encrypted secrets, signed session cookies, CSRF."""
import hashlib
import hmac
import secrets

from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.http import dump_cookie, parse_cookie

from .db import utcnow

MIN_LEN = 10
# No look-alikes: no I l 1 O o 0 S s 5 Z z 2 B 8
TEMP_ALPHABET = "ACDEFGHJKMNPQRTUVWXYabcdefghjkmnpqrtuvwxy346794"
IDLE = {"user": 30 * 60, "admin": 15 * 60}
MAX_AGE = 8 * 3600
COOKIE = {"user": "rs_session", "admin": "rs_admin"}
PATH = {"user": "/", "admin": "/admin"}
SAMESITE = {"user": "Lax", "admin": "Strict"}
CSRF_COOKIE = "rs_csrf"

_cfg = {"secret": "", "secure": True, "fernet": ""}
_ph = None


def init(secret, fernet_key, secure=True):
    _cfg.update(secret=secret, fernet=fernet_key, secure=secure)


# ---- passwords -------------------------------------------------------------
def _hasher():
    global _ph
    if _ph is None:  # lazy: argon2 is only needed once someone logs in
        from argon2 import PasswordHasher
        _ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)  # ~19 MB per hash
    return _ph


def hash_password(pw):
    return _hasher().hash(pw)


def check_password(pw_hash, pw):
    try:
        return _hasher().verify(pw_hash, pw)
    except Exception:
        return False


def fake_check(pw):
    """Same cost as a real check, so unknown usernames are not detectable by timing."""
    check_password(_dummy(), pw)


_dummy_hash = None


def _dummy():
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("not-a-real-password")
    return _dummy_hash


def password_problem(pw, username):
    if len(pw) < MIN_LEN:
        return f"The new password must have at least {MIN_LEN} characters."
    if pw.strip().lower() == username.strip().lower():
        return "The new password must not be the same as the username."
    return None


def temp_password():
    return "".join(secrets.choice(TEMP_ALPHABET) for _ in range(14))


# ---- encryption, totp ------------------------------------------------------
def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(_cfg["fernet"])


def encrypt(text):
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token):
    return _fernet().decrypt(token.encode()).decode()


def totp_ok(secret, code):
    import pyotp
    return pyotp.TOTP(secret).verify((code or "").replace(" ", ""), valid_window=1)


# ---- session cookies -------------------------------------------------------
def _ser(kind):
    return URLSafeTimedSerializer(_cfg["secret"], salt="rs-" + kind)


def read_session(cookie_header, kind):
    """Return the session dict if the cookie is genuine and neither idle nor too old."""
    raw = parse_cookie(cookie_header or "").get(COOKIE[kind])
    if not raw:
        return None
    try:
        d = _ser(kind).loads(raw, max_age=MAX_AGE)
    except BadSignature:
        return None
    now = int(utcnow().timestamp())
    if now - d["t"] > IDLE[kind] or now - d["t0"] > MAX_AGE:
        return None
    return d


def new_session(user, pending=False):
    now = int(utcnow().timestamp())
    return {"uid": user.id, "v": user.session_version, "t0": now, "t": now, "p": pending}


def session_cookie(kind, data):
    data = dict(data, t=int(utcnow().timestamp()))
    return dump_cookie(COOKIE[kind], _ser(kind).dumps(data), path=PATH[kind], httponly=True,
                       secure=_cfg["secure"], samesite=SAMESITE[kind])


def clear_cookie(kind):
    return dump_cookie(COOKIE[kind], "", path=PATH[kind], max_age=0, expires=0, httponly=True,
                       secure=_cfg["secure"], samesite=SAMESITE[kind])


def new_visit(environ):
    """True when a page is opened from outside the portal: typed address, bookmark, link elsewhere, reopened tab.
    A closed tab cannot delete a cookie, so this is what makes the next visit ask for the password again."""
    return environ.get("HTTP_SEC_FETCH_MODE") == "navigate" and environ.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin"


def load_user(environ, kind):
    """Return (user, session) for a fully logged-in user, or (None, None)."""
    from .db import Session
    from .models import User
    d = None if new_visit(environ) else read_session(environ.get("HTTP_COOKIE"), kind)
    if not d or d.get("p"):
        return None, None
    u = Session.get(User, d["uid"])
    want = "admin" if kind == "admin" else "user"
    if not u or u.disabled or u.session_version != d["v"] or u.role != want:
        return None, None
    return u, d


# ---- CSRF (signed double-submit: cookie nonce + form token = HMAC(nonce)) ---
def _csrf_for(nonce):
    return hmac.new(_cfg["secret"].encode(), b"csrf" + nonce.encode(), hashlib.sha256).hexdigest()


def csrf_nonce(request):
    return parse_cookie(request.headers.get("Cookie", "")).get(CSRF_COOKIE)


def csrf_valid(request):
    nonce = csrf_nonce(request)
    sent = request.form.get("csrf_token", "")
    return bool(nonce) and hmac.compare_digest(_csrf_for(nonce), sent)


def csrf_cookie(nonce):
    return dump_cookie(CSRF_COOKIE, nonce, path="/", httponly=True, secure=_cfg["secure"], samesite="Lax")


def csrf_token_for(nonce):
    return _csrf_for(nonce)

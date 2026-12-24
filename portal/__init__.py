import os

from flask import Flask, g, render_template, request

from . import db, security


class ConfigError(Exception):
    pass


def load_env(path=None):
    """Tiny .env reader (no extra dependency). Real environment variables win."""
    path = path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def create_app(config=None):
    if config is None:
        load_env()
    app = Flask(__name__)
    e = os.environ.get
    app.config.update(
        SECRET_KEY=e("SECRET_KEY"), FERNET_KEY=e("FERNET_KEY"), DATABASE_URL=e("DATABASE_URL"),
        SETUP_TOKEN=e("SETUP_TOKEN", ""), PORTAL_URL=e("PORTAL_URL", "https://app.infotech-rs.com").rstrip("/"),
        COOKIE_SECURE=e("COOKIE_SECURE", "1") == "1", TRUST_X_FORWARDED_FOR=e("TRUST_X_FORWARDED_FOR", "0") == "1",
        MAX_CONTENT_LENGTH=1024 * 1024, SESSION_COOKIE_NAME="rs_flash", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    app.config.update(config or {})
    missing = [k for k in ("SECRET_KEY", "FERNET_KEY", "DATABASE_URL") if not app.config.get(k)]
    if missing:
        raise ConfigError("Missing settings in .env: " + ", ".join(missing))
    app.config["SESSION_COOKIE_SECURE"] = app.config["COOKIE_SECURE"]
    db.init_db(app.config["DATABASE_URL"])
    security.init(app.config["SECRET_KEY"], app.config["FERNET_KEY"], app.config["COOKIE_SECURE"])

    from . import admin, auth, hooks
    app.register_blueprint(auth.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(hooks.bp)

    @app.before_request
    def guard():
        if request.endpoint == "static" or request.path.startswith("/hooks/"):
            g.user = g.sess = g.new_nonce = None  # webhooks: no login, no CSRF; the HMAC signature is the lock
            g.kind = "user"
            return
        g.kind = "admin" if request.path.startswith("/admin") else "user"
        g.sess_clear = security.new_visit(request.environ)  # arriving from outside ends the old session
        g.user, g.sess = security.load_user(request.environ, g.kind)
        g.new_nonce = None
        if security.csrf_nonce(request) is None:
            import secrets
            g.new_nonce = secrets.token_hex(16)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not security.csrf_valid(request):
            return render_template("message.html", title="This page has expired",
                                   text="Please go back, reload the page and try again."), 400

    @app.context_processor
    def ctx():
        nonce = security.csrf_nonce(request) or getattr(g, "new_nonce", None) or ""
        user = getattr(g, "user", None)
        solo = bool(user and user.role == "user" and len(auth.my_apps(user)) == 1)  # one app: the only option is Log out
        return {"csrf_token": lambda: security.csrf_token_for(nonce), "me": getattr(g, "user", None),
                "kind": getattr(g, "kind", "user"), "min_len": security.MIN_LEN, "solo": solo}

    @app.after_request
    def finish(resp):
        if request.endpoint == "static":
            return resp
        if getattr(g, "new_nonce", None):
            resp.headers.add("Set-Cookie", security.csrf_cookie(g.new_nonce))
        kind = getattr(g, "kind", "user")
        if getattr(g, "sess_clear", False):
            resp.headers.add("Set-Cookie", security.clear_cookie(kind))
        elif getattr(g, "sess_out", None):
            resp.headers.add("Set-Cookie", security.session_cookie(kind, g.sess_out))
        elif getattr(g, "sess", None):
            resp.headers.add("Set-Cookie", security.session_cookie(kind, g.sess))
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                                   "script-src 'self'; form-action 'self'; frame-ancestors 'none'")
        return resp

    @app.teardown_appcontext
    def close_db(_):
        db.Session.remove()

    def friendly(code, title, text):
        return lambda _e: (render_template("message.html", title=title, text=text), code)

    app.register_error_handler(404, friendly(404, "Page not found", "We could not find that page."))
    app.register_error_handler(403, friendly(403, "Not allowed", "You are not allowed to open this page."))
    app.register_error_handler(413, friendly(413, "Too large", "That upload is too large."))
    app.register_error_handler(500, friendly(500, "Something went wrong", "Please try again. If it keeps happening, contact RS Infotech."))
    return app


def create_gateway():
    """Entry point for passenger_wsgi.py. A broken config shows a plain page instead of a 500."""
    from .gateway import Gateway
    try:
        return Gateway(create_app())
    except ConfigError as exc:
        msg = str(exc).encode()

        def broken(environ, start_response):
            start_response("503 Service Unavailable", [("Content-Type", "text/plain; charset=utf-8")])
            return [b"The portal is not set up yet.\n" + msg]
        return broken

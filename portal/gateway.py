"""WSGI gateway: runs BEFORE any mounted app. Authenticates, authorises, strips spoofable headers."""
import html
import importlib
import json
import logging
import os
import sys
import time
from urllib.parse import quote

from sqlalchemy import select

from . import db, security, services, sub_companies
from .db import Session
from .models import App, company_apps, user_apps

log = logging.getLogger("portal")
RESERVED = services.RESERVED
SEC_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
               "Strict-Transport-Security": "max-age=31536000"}

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><link rel="stylesheet" href="{base}/static/style.css"></head><body>
<header class="top"><a href="{base}/apps"><img src="{base}/static/logo.png" alt="R&amp;S Info Tech" height="44"></a></header>
<main class="narrow"><div class="card"><h1>{title}</h1><p>{text}</p><p><a class="btn" href="{base}/apps">Back to my apps</a></p></div></main></body></html>"""


def _page(environ, status, title, text):
    body = PAGE.format(title=html.escape(title), text=html.escape(text), base=environ.get("SCRIPT_NAME", "")).encode()
    return status, [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store")], [body]


class Gateway:
    def __init__(self, flask_app):
        self.flask = flask_app
        self._cache = {}  # slug -> (callable or None, loaded_at)

    def __call__(self, environ, start_response):
        for k in [k for k in environ if k.startswith("HTTP_X_PORTAL_")]:  # never trust client-sent identity
            del environ[k]
        environ.pop("portal.user", None)
        path = environ.get("PATH_INFO", "/")
        slug = path.split("/", 2)[1] if path.startswith("/") else ""
        if slug in RESERVED:
            return self.flask(environ, self._sr(start_response))
        try:
            return self._mounted(environ, start_response, slug)
        finally:
            Session.remove()

    @staticmethod
    def _sr(start_response, cookie=None, no_store=False):
        def sr(status, headers, exc_info=None):
            have = {k.lower() for k, _ in headers}
            headers = list(headers) + [(k, v) for k, v in SEC_HEADERS.items() if k.lower() not in have]
            if no_store and "cache-control" not in have and any(k.lower() == "content-type" and v.startswith("text/html") for k, v in headers):
                headers.append(("Cache-Control", "no-store"))  # no app page to step back to after Log out
            if cookie:
                headers.append(("Set-Cookie", cookie))
            return start_response(status, headers, exc_info)
        return sr

    def _mounted(self, environ, start_response, slug):
        base = environ.get("SCRIPT_NAME", "")
        sr = self._sr(start_response)
        user, sess = security.load_user(environ, "user")
        if not user:
            if security.new_visit(environ):
                sr = self._sr(start_response, security.clear_cookie("user"))
            nxt = quote(base + environ["PATH_INFO"] + ("?" + environ["QUERY_STRING"] if environ.get("QUERY_STRING") else ""), safe="/")
            return self._go(sr, base + "/login?next=" + nxt)
        if user.must_change_password:
            return self._go(sr, base + "/change-password")
        row = Session.scalar(select(App).where(App.slug == slug))
        if not row or not row.enabled:
            return self._reply(sr, _page(environ, "404 Not Found", "Page not found", "We could not find that page."))
        allowed = user.company_id is not None and Session.execute(
            select(user_apps.c.app_id).join(company_apps, company_apps.c.app_id == user_apps.c.app_id)
            .where(user_apps.c.user_id == user.id, company_apps.c.company_id == user.company_id, user_apps.c.app_id == row.id)).first()
        if not allowed:
            return self._reply(sr, _page(environ, "403 Forbidden", "No access", "Your company does not have access to this application. Please contact RS Infotech."))
        identity = {"id": user.id, "username": user.username, "company_id": user.company_id, "role": user.role}
        prefix = row.slug.replace("-", "_")
        Session.remove()  # release the DB connection before the app runs

        fn = self._load(slug)
        if fn is None:
            return self._reply(sr, _page(environ, "503 Service Unavailable", "Down for maintenance", "This application is being updated. Please try again in a few minutes."))
        env = dict(environ)
        env["SCRIPT_NAME"] = base + "/" + slug
        env["PATH_INFO"] = environ["PATH_INFO"][len(slug) + 1:] or "/"
        env["portal.user"] = identity
        env["portal.engine"] = db.engine
        company_id = identity["company_id"]  # fixed here: the app can never ask for another company's list
        env["portal.sub_companies"] = lambda include_inactive=False: sub_companies.for_company(company_id, include_inactive)
        env["portal.company"] = lambda: sub_companies.own_company(company_id)
        env["portal.db_prefix"] = prefix + "_"
        env["HTTP_COOKIE"] = "; ".join(p for p in env.get("HTTP_COOKIE", "").split("; ") if not p.startswith(("rs_session=", "rs_admin=", "rs_csrf=", "rs_flash=")))
        try:
            return fn(env, self._sr(start_response, security.session_cookie("user", sess), no_store=True))  # sliding idle timeout
        except Exception:
            log.exception("app %s crashed", slug)
            return self._reply(sr, _page(environ, "503 Service Unavailable", "Down for maintenance", "This application hit a problem. Please try again in a few minutes."))

    @staticmethod
    def _go(sr, url):
        sr("302 Found", [("Location", url), ("Content-Length", "0")])
        return []

    @staticmethod
    def _reply(sr, triple):
        sr(triple[0], triple[1])
        return triple[2]

    def _load(self, slug):
        hit = self._cache.get(slug)
        if hit and (hit[0] is not None or time.time() - hit[1] < 60):  # retry a failed app after a minute
            return hit[0]
        fn = None
        try:
            d = services.app_dir(slug)
            with open(os.path.join(d, "portal-app.json"), encoding="utf-8") as f:
                mod, _, call = json.load(f)["entry"].partition(":")
            if d not in sys.path:
                sys.path.insert(0, d)
            m = importlib.import_module(mod)
            if not os.path.abspath(m.__file__).startswith(os.path.abspath(d)):
                raise ImportError(f"module name {mod!r} clashes with another app: use a unique module name")
            fn = getattr(m, call)
        except Exception:
            log.exception("could not load app %s", slug)
        self._cache[slug] = (fn, time.time())
        return fn

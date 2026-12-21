"""Sample portal app: shows the contract and tenant scoping. Plain WSGI, no login code of its own."""
import html
from urllib.parse import parse_qs

from sqlalchemy import Column, Integer, MetaData, String, Table, insert, select

_tables = {}


def _notes(env):
    prefix = env["portal.db_prefix"]  # own tables only, never the portal's
    key = (id(env["portal.engine"]), prefix)  # one table object per database
    if key not in _tables:
        t = Table(prefix + "notes", MetaData(), Column("id", Integer, primary_key=True),
                  Column("company_id", Integer, nullable=False, index=True), Column("text", String(200), nullable=False))
        t.metadata.create_all(env["portal.engine"])
        _tables[key] = t
    return _tables[key]


def application(env, start_response):
    user = env["portal.user"]  # set by the gateway; the app never logs anyone in
    t, base, engine = _notes(env), env["SCRIPT_NAME"], env["portal.engine"]
    if env["PATH_INFO"] == "/add" and env["REQUEST_METHOD"] == "POST":
        size = int(env.get("CONTENT_LENGTH") or 0)
        text = parse_qs(env["wsgi.input"].read(min(size, 2000)).decode()).get("text", [""])[0].strip()[:200]
        if text:
            with engine.begin() as c:  # company_id comes from the gateway, never from the request
                c.execute(insert(t).values(company_id=user["company_id"], text=text))
        start_response("303 See Other", [("Location", base + "/")])
        return [b""]
    with engine.connect() as c:
        rows = c.execute(select(t.c.text).where(t.c.company_id == user["company_id"]).order_by(t.c.id.desc()).limit(25)).all()
    items = "".join(f"<li>{html.escape(r[0])}</li>" for r in rows) or "<li>No notes yet.</li>"
    # the portal hands over this client's own list (names only here); an app stores the id, not the name
    others = "".join(f"<li>{html.escape(s['name'])}</li>" for s in env["portal.sub_companies"]())
    others = f"<p>Companies your company deals with:</p><ul>{others}</ul>" if others else ""
    body = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<link rel=stylesheet href='/static/style.css'><main><div class=card><h1>Hello, {html.escape(user['username'])}</h1>"
            f"<p>Notes for your company (id {user['company_id']}):</p><ul>{items}</ul>{others}"
            f"<form method=post action='{base}/add'><input name=text maxlength=200 required><button>Add note</button></form>"
            f"<p><a href='/apps'>Back to my apps</a></p></div></main>").encode()
    start_response("200 OK", [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body)))])
    return [body]

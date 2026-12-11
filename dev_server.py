"""DEVELOPMENT ONLY: run the app without the portal.  python dev_server.py  ->  http://127.0.0.1:8600/
It plays the portal's part: a signed-in user, a SQLite engine and the table prefix. Never deploy it; there is
no login. Environment: PORT, DEV_COMPANY_ID, DEV_USER_ID, DEV_DB_URL."""
import os
from pathlib import Path

from sqlalchemy import create_engine
from werkzeug.serving import run_simple

from wd_core.db import PREFIX
from worker_digitizer_app import application

MOUNT = "/worker-digitizer"
(Path(__file__).parent / "tmp").mkdir(exist_ok=True)
engine = create_engine(os.environ.get("DEV_DB_URL", f"sqlite:///{Path(__file__).parent / 'tmp' / 'dev.db'}"))


def portal(environ, start_response):
    path = environ.get("PATH_INFO", "/")
    if path == "/apps":
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"The portal's list of apps would be here."]
    if path != MOUNT and not path.startswith(MOUNT + "/"):
        start_response("302 Found", [("Location", MOUNT + "/")])
        return []
    environ.update({
        "SCRIPT_NAME": MOUNT, "PATH_INFO": path[len(MOUNT):] or "/",
        "portal.user": {"id": int(os.environ.get("DEV_USER_ID", 1)), "username": "developer",
                        "company_id": int(os.environ.get("DEV_COMPANY_ID", 1)), "role": "user"},
        "portal.engine": engine, "portal.db_prefix": PREFIX})
    return application(environ, start_response)


if __name__ == "__main__":
    run_simple("127.0.0.1", int(os.environ.get("PORT", 8600)), portal, threaded=True)

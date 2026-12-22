"""Development only: run the app outside the portal with a fake signed-in user. Never expose it.

    python dev_server.py            -> http://127.0.0.1:5000/academy-management-website/
"""
import os

from sqlalchemy import create_engine
from werkzeug.serving import run_simple

from academy_management_website_app import application

PREFIX = "/academy-management-website"
ENGINE = create_engine("sqlite:///" + os.environ.get("DEV_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "dev.db")))
USER = {"id": 1, "username": "dev", "company_id": int(os.environ.get("DEV_COMPANY_ID", "1")), "role": "member"}


def fake_portal(environ, start_response):
    # mirrors the portal gateway: the bare prefix arrives as PATH_INFO "/"
    path = environ.get("PATH_INFO", "")
    if path != PREFIX and not path.startswith(PREFIX + "/"):
        start_response("302 Found", [("Location", PREFIX + "/")])
        return [b""]
    environ.update({"SCRIPT_NAME": PREFIX, "PATH_INFO": path[len(PREFIX):] or "/", "portal.user": dict(USER),
                    "portal.engine": ENGINE, "portal.db_prefix": "academy_management_website_"})
    return application(environ, start_response)


if __name__ == "__main__":
    run_simple("127.0.0.1", int(os.environ.get("PORT", 5000)), fake_portal)

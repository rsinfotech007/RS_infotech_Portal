"""DEVELOPMENT ONLY: run the app without the portal.  python dev_server.py  ->  http://127.0.0.1:8600/
It plays the portal's part: a signed-in user, a SQLite engine and the table prefix. Never deploy it; there is
no login. Environment: PORT, DEV_COMPANY_ID, DEV_USER_ID, DEV_DB_URL."""
import json
import os
from pathlib import Path

from sqlalchemy import create_engine
from werkzeug.serving import run_simple

from wd_core.db import PREFIX
from worker_digitizer_app import application

MOUNT = "/worker-digitizer"
SAMPLE_COMPANIES = [   # what the portal's sub_companies function would return for this client: made-up
    {"id": 1, "name": "Sample Engineering Works", "gst_number": "", "address_line1": "1 Sample Road", "address_line2": "",
     "city": "Pune", "state": "Maharashtra", "country": "India", "contact_person": "A Sample",
     "contact_phone": "9000000001", "email": "one@example.com", "active": True},
    {"id": 2, "name": "Sample Packaging Ltd", "gst_number": "", "address_line1": "2 Sample Lane", "address_line2": "",
     "city": "Nashik", "state": "Maharashtra", "country": "India", "contact_person": "B Sample",
     "contact_phone": "9000000002", "email": "two@example.com", "active": True},
    {"id": 4, "name": "Sample Auto Components Unit 1", "invoice_name": "Sample Auto Components", "gst_number": "",
     "address_line1": "4 Sample Sector", "address_line2": "", "city": "Faridabad", "state": "Haryana", "country": "India",
     "contact_person": "D Sample", "contact_phone": "9000000004", "email": "four@example.com", "active": True},
    {"id": 5, "name": "Sample Auto Components Unit 2", "invoice_name": "Sample Auto Components", "gst_number": "",
     "address_line1": "4 Sample Sector", "address_line2": "", "city": "Faridabad", "state": "Haryana", "country": "India",
     "contact_person": "D Sample", "contact_phone": "9000000004", "email": "four@example.com", "active": True},
    {"id": 6, "name": "Sample Auto Components Unit 3", "invoice_name": "Sample Auto Components", "gst_number": "",
     "address_line1": "4 Sample Sector", "address_line2": "", "city": "Faridabad", "state": "Haryana", "country": "India",
     "contact_person": "D Sample", "contact_phone": "9000000004", "email": "four@example.com", "active": True},
    {"id": 3, "name": "Sample Old Traders (closed)", "gst_number": "", "address_line1": "3 Sample Street",
     "address_line2": "", "city": "Surat", "state": "Gujarat", "country": "India", "contact_person": "C Sample",
     "contact_phone": "9000000003", "email": "three@example.com", "active": False},
]


def sub_companies(include_inactive=False):
    rows = sorted(SAMPLE_COMPANIES, key=lambda c: c["name"].casefold())
    return [dict(c) for c in rows if include_inactive or c["active"]]


def own_company():
    """The portal's record of the signed-in client: the name of the first billing file, with a made-up address."""
    files = sorted((Path(__file__).parent / "billing_companies").glob("*.json"))
    name = json.loads(files[0].read_text(encoding="utf-8"))["company"] if files else "Sample Contractor"
    return {"name": name, "gst_number": "", "address_line1": "Sample address (the portal's will show here)",
            "address_line2": "", "city": "Faridabad", "state": "Haryana", "country": "India"}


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
        "portal.engine": engine, "portal.db_prefix": PREFIX, "portal.sub_companies": sub_companies,
        "portal.company": own_company})
    return application(environ, start_response)


if __name__ == "__main__":
    run_simple(os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", 8600)), portal, threaded=True)

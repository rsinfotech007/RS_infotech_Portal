"""Companies a client deals with: validation (same rules as the Worker Digitizer had) and the one query apps use.
Rows are never deleted: apps keep the id, so a row can only be made inactive."""
import json
import os
import re

from sqlalchemy import select
from sqlalchemy.orm import Session as _Session

from . import db
from .models import Company, SubCompany

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "places.json"), encoding="utf-8") as _f:
    PLACES = json.load(_f)
COUNTRIES = PLACES["countries"]
INDIA_STATES = PLACES["india_states"] + PLACES["india_union_territories"]  # 28 states + 8 union territories

# key, label, required, max length. This is also the order on the form.
FIELDS = [
    ("name", "Company name", True, 80),
    ("invoice_name", "Invoice name (legal name printed on bills)", False, 120),
    ("gst_number", "GST number", False, 20),
    ("address_line1", "Address line 1", True, 120),
    ("address_line2", "Address line 2", False, 120),
    ("city", "City", True, 60),
    ("state", "State", True, 80),
    ("country", "Country", True, 80),
    ("contact_person", "Contact person", True, 80),
    ("contact_phone", "Contact phone", True, 20),
    ("email", "Email", True, 120),
]
KEYS = [k for k, *_ in FIELDS]


def phone(value, country):
    """The stored number, or None when it is not a valid one."""
    raw = re.sub(r"[\s\-().]", "", value)
    if country == "India":
        if raw.startswith("+91"):
            raw = raw[3:]
        elif raw.startswith("0"):
            raw = raw[1:]
        return raw if re.fullmatch(r"[6-9][0-9]{9}", raw) else None
    digits = raw[1:] if raw.startswith("+") else raw
    return raw if re.fullmatch(r"[0-9]{7,15}", digits) else None


def validate(form):
    """-> (clean values, {field: plain message}). Whether the name is already used is checked by the caller."""
    values = {k: " ".join((form.get(k) or "").split()) for k in KEYS}
    errors = {}
    for key, label, required, longest in FIELDS:
        v = values[key]
        if required and not v:
            errors[key] = f"Enter the {label.lower()}."
        elif len(v) > longest:
            errors[key] = f"{label} can be at most {longest} characters."
    values["gst_number"] = values["gst_number"].replace(" ", "").upper()
    if values["name"] and len(values["name"]) < 2:
        errors["name"] = "Company name needs at least 2 characters."
    if values["gst_number"] and values["country"] == "India" and "gst_number" not in errors:
        from stdnum.in_ import gstin  # imported only when needed: keeps the idle memory small
        if not gstin.is_valid(values["gst_number"]):
            errors["gst_number"] = "This is not a valid GST number. Check all 15 characters."
    if values["country"] and values["country"] not in COUNTRIES:
        errors["country"] = "Choose a country from the list."
    if values["country"] == "India" and values["state"] and values["state"] not in INDIA_STATES:
        errors["state"] = "Choose a state or union territory from the list."
    if values["contact_phone"] and "contact_phone" not in errors:
        number = phone(values["contact_phone"], values["country"])
        if number is None:
            errors["contact_phone"] = ("Enter a 10-digit mobile number starting with 6, 7, 8 or 9."
                                       if values["country"] == "India" else "Enter a phone number of 7 to 15 digits.")
        else:
            values["contact_phone"] = number
    if values["email"] and "email" not in errors and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", values["email"]):
        errors["email"] = "Enter an email address like name@example.com."
    return values, errors


def as_dict(r):
    return {"id": r.id, "name": r.name, "invoice_name": r.invoice_name, "gst_number": r.gst_number, "address_line1": r.address_line1, "address_line2": r.address_line2,
            "city": r.city, "state": r.state, "country": r.country, "contact_person": r.contact_person,
            "contact_phone": r.contact_phone, "email": r.email, "active": r.active}


def own_company(company_id):
    """What an app gets about ITS user's own client company, for example to head a bill: a plain dict, or None."""
    if company_id is None:
        return None
    with _Session(db.engine) as s:
        c = s.get(Company, company_id)
        return c and {"name": c.name, "gst_number": c.gst_number, "address_line1": c.address1,
                      "address_line2": c.address2, "city": c.city, "state": c.state, "country": c.country}


def for_company(company_id, include_inactive=False):
    """What an app gets: plain dicts for ITS user's company only, sorted by name. One indexed SELECT.
    A short session of its own, closed before returning, so no connection is held while the app runs."""
    if company_id is None:
        return []
    stmt = (select(SubCompany).join(Company, Company.id == SubCompany.company_id)
            .where(SubCompany.company_id == company_id, Company.has_sub_companies.is_(True)).order_by(SubCompany.name_key))
    if not include_inactive:
        stmt = stmt.where(SubCompany.active.is_(True))
    with _Session(db.engine) as s:
        return [as_dict(r) for r in s.scalars(stmt)]

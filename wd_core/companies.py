"""Client companies: the businesses a portal company adds inside this app. Server-side validation."""
import json
import re
from pathlib import Path

from stdnum.in_ import gstin

PLACES = json.loads((Path(__file__).parent / "places.json").read_text(encoding="utf-8"))
COUNTRIES = PLACES["countries"]
STATES = PLACES["india_states"]
UNION_TERRITORIES = PLACES["india_union_territories"]

# key, label, required, max length. This is also the order on the form.
FIELDS = [
    ("name", "Company name", True, 80),
    ("gst_number", "GST number", False, 20),   # optional: not every business is registered
    ("address_line1", "Address line 1", True, 120),
    ("address_line2", "Address line 2", False, 120),
    ("city", "City", True, 60),
    ("state", "State", True, 80),
    ("country", "Country", True, 80),
    ("contact_person", "Contact person", True, 80),
    ("contact_phone", "Contact phone", True, 20),
    ("email", "Email", True, 120),
]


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
    """Returns (clean values, {field: plain message}). Uniqueness of the name is checked by the caller."""
    values = {k: " ".join((form.get(k) or "").split()) for k, *_ in FIELDS}
    errors = {}
    for key, label, required, longest in FIELDS:
        v = values[key]
        if required and not v:
            errors[key] = f"Enter the {label.lower()}."
        elif len(v) > longest:
            errors[key] = f"{label} can be at most {longest} characters."
    values["gst_number"] = values["gst_number"].replace(" ", "").upper()
    if values["gst_number"] and values["country"] == "India" and "gst_number" not in errors \
            and not gstin.is_valid(values["gst_number"]):
        errors["gst_number"] = "This is not a valid GST number. Check all 15 characters."
    if values["name"] and len(values["name"]) < 2:
        errors["name"] = "Company name needs at least 2 characters."
    if values["country"] and values["country"] not in COUNTRIES:
        errors["country"] = "Choose a country from the list."
    if values["country"] == "India" and values["state"] and values["state"] not in STATES + UNION_TERRITORIES:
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

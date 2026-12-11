"""Field configuration. Edit this file to change required flags or source priority."""
import json
from contextvars import ContextVar
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DICT_FILE = ROOT / "config" / "dictionaries.json"     # shipped defaults, read-only
EXTRA_WORDS = ContextVar("extra_words", default={})   # one portal company's own words, set per request

# key, label, type, required, validator name
FIELDS = [
    ("name", "Name", "text", True, "name"),
    ("father_husband_name", "Father / husband name", "text", True, "name"),
    ("dob", "Date of birth", "date", True, "date"),
    ("gender", "Gender", "text", False, None),
    ("designation", "Designation", "text", True, None),
    ("department", "Department", "text", True, None),
    ("company", "Company", "select", False, None),
    ("joining_date", "Joining date", "date", True, "date"),
    ("start_date", "Start date", "date", False, "date"),
    ("end_date", "End date", "date", False, "date"),
    ("remark", "Remark", "select", False, None),
    ("marital_status", "Marital status", "text", True, None),
    ("nominee_name", "Nominee name", "text", True, "name"),
    ("education", "Education", "text", True, None),
    ("temp_address", "Temporary address", "text", True, None),
    ("permanent_address", "Permanent address", "text", True, None),
    ("mobile", "Mobile", "phone", True, "mobile"),
    ("aadhaar_no", "Aadhaar number", "number", True, "aadhaar"),
    ("pan_no", "PAN number", "text", False, "pan"),
    ("pf_no", "PF number", "text", False, None),      # typed by the admin; no document carries it, no format check
    ("esic_no", "ESIC number", "text", False, None),  # same
    ("bank_name", "Bank name", "text", False, None),
    ("account_no", "Account number", "number", False, "account"),
    ("ifsc", "IFSC", "text", False, "ifsc"),
    ("account_holder", "Account holder", "text", False, "name"),
    ("experience", "Experience", "text", True, None),
    ("current_salary", "Current salary", "number", True, "number"),
    ("expected_salary", "Expected salary", "number", True, "number"),
]
FIELD_BY_KEY = {f[0]: {"key": f[0], "label": f[1], "type": f[2], "required": f[3], "validator": f[4]} for f in FIELDS}

# Source priority, highest first. "manual" is whatever the admin types.
PRIORITY = {
    "name": ["aadhaar", "pan", "form"],
    "father_husband_name": ["pan", "aadhaar_back", "form"],
    "dob": ["aadhaar", "pan", "form"],
    "gender": ["aadhaar"],
    "permanent_address": ["aadhaar_back", "form"],
    "aadhaar_no": ["aadhaar", "aadhaar_back", "form"],
    "pan_no": ["pan"],
    "bank_name": ["cheque"], "account_no": ["cheque"], "ifsc": ["cheque"], "account_holder": ["cheque"],
}
FORM_ONLY = ["company", "start_date", "end_date", "remark", "designation", "department", "joining_date", "marital_status", "nominee_name",
             "education", "temp_address", "mobile", "experience", "current_salary", "expected_salary"]
for _k in FORM_ONLY:
    PRIORITY[_k] = ["form"]

MANUAL_ONLY = ["pf_no", "esic_no"]   # no source document: shown in their own section on the Review page

# The 16 handwritten rows, top to bottom (fixed template).
FORM_ROWS = ["name", "father_husband_name", "dob", "designation", "department", "joining_date",
             "marital_status", "nominee_name", "education", "temp_address", "permanent_address",
             "mobile", "aadhaar_no", "experience", "current_salary", "expected_salary"]

SLOTS = ["form", "aadhaar", "pan", "bank", "photo"]
STATUSES = ["verified", "needs_confirmation", "manual", "missing"]


# Remark values (exactly three). "Left" is also set automatically once the End date is reached.
REMARKS = ["Working", "On Leave", "Left"]
MARITAL_OPTIONS = ["Married", "Unmarried", "Widowed"]   # fixed dropdown, no free text


def load_dictionaries():
    d = json.loads(DICT_FILE.read_text(encoding="utf-8"))
    for name, words in EXTRA_WORDS.get().items():
        d[name] = d.get(name, []) + [w for w in words if w not in d.get(name, [])]
    return d

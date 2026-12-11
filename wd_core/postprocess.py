"""Post-processing of handwritten values: digit fixes, date format, dictionary snapping, age warning."""
import re
from rapidfuzz import process, fuzz
from . import validators as V
from .config import load_dictionaries, MARITAL_OPTIONS

SNAP_FIELDS = {"designation": "designation", "department": "department", "education": "education"}
SNAP_THRESHOLD = 80


def map_marital(raw):
    """Map an OCR guess of marital status to one of MARITAL_OPTIONS, or "" when it does not match.
    Checks Unmarried before Married because 'unmarried' contains 'married'."""
    t = re.sub(r"[^a-z\u0900-\u097F ]", "", (raw or "").lower())
    if "widow" in t or "\u0935\u093f\u0927\u0935\u093e" in t or "\u0935\u093f\u0927\u0941\u0930" in t:
        return "Widowed"
    if "unmarr" in t or "unmari" in t or "single" in t or "bachelor" in t or "\u0905\u0935\u093f\u0935\u093e\u0939\u093f\u0924" in t:
        return "Unmarried"
    if "marr" in t or "mari" in t or "\u0935\u093f\u0935\u093e\u0939\u093f\u0924" in t:
        return "Married"
    return ""


def snap(field, raw):
    """Snap to the closest dictionary entry if the match is good enough.
    Returns (value, snapped_bool)."""
    name = SNAP_FIELDS.get(field)
    if not name or not raw.strip():
        return raw.strip(), False
    choices = load_dictionaries().get(name, [])
    best = process.extractOne(raw.strip(), choices, scorer=fuzz.WRatio, processor=lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower()))
    if best and best[1] >= SNAP_THRESHOLD:
        return best[0], True
    return raw.strip(), False


def clean_field(field_cfg, raw):
    """Returns (value, flags list). flags are short human-readable notes."""
    key, vname = field_cfg["key"], field_cfg["validator"]
    flags = []
    raw = (raw or "").strip()
    if not raw:
        return "", ["empty"]
    if key == "marital_status":
        m = map_marital(raw)
        if not m:
            flags.append("not one of Married / Unmarried / Widowed, pick from the dropdown")
            return re.sub(r"\s+", " ", raw), flags
        return m, flags
    if key in SNAP_FIELDS:
        v, ok = snap(key, raw)
        if not ok:
            flags.append("not in list, kept raw text")
        return v, flags
    if vname in ("mobile", "aadhaar", "number", "date", "account"):
        ok, v = V.validate(vname, raw)
        if vname == "aadhaar" and not ok:
            flags.append("invalid Aadhaar number, check digits")
        elif not ok:
            flags.append(f"does not look like a valid {field_cfg['label'].lower()}")
        if key in ("current_salary", "expected_salary"):
            v = v.lstrip("0")
        return v, flags
    return re.sub(r"\s+", " ", raw), flags


def age_warning(dob):
    a = V.age_years(dob)
    return "Worker is under 18" if a is not None and a < 18 else ""

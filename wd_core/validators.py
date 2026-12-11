"""Small, testable validators and parsers. Each returns (ok, normalised_value)."""
import re
from datetime import date, datetime
from stdnum.in_ import aadhaar as _aadhaar, pan as _pan

DIGIT_MAP = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1", "S": "5", "B": "8", "Z": "2"})


def to_digits(text):
    """Apply the digit-confusion map, then keep only digits."""
    return re.sub(r"\D", "", (text or "").translate(DIGIT_MAP))


def aadhaar(value):
    d = to_digits(value)
    try:
        return bool(_aadhaar.is_valid(d)), d  # includes Verhoeff checksum
    except Exception:
        return False, d


def pan(value):
    v = re.sub(r"\s", "", (value or "").upper())
    return bool(re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", v)) and _pan.is_valid(v), v


def ifsc(value):
    v = re.sub(r"\s", "", (value or "").upper())
    return bool(re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", v)), v


def account(value):
    d = re.sub(r"\D", "", value or "")
    return 9 <= len(d) <= 18, d


def mobile(value):
    d = to_digits(value)
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    return bool(re.fullmatch(r"[6-9]\d{9}", d)), d


def number(value):
    d = to_digits(value)
    return bool(d), d


def parse_date(value):
    """dd/mm/yyyy with any separator. Returns (ok, 'dd/mm/yyyy')."""
    t = (value or "").translate(DIGIT_MAP)
    m = re.search(r"(\d{1,2})\D+(\d{1,2})\D+(\d{4}|\d{2})\b", t)
    if not m:
        m2 = re.fullmatch(r"\s*(\d{2})(\d{2})(\d{4})\s*", t)
        m = m2
    if not m:
        return False, (value or "").strip()
    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y < 100:
        y += 2000 if y < 30 else 1900
    try:
        date(y, mo, d)
    except ValueError:
        return False, (value or "").strip()
    return True, f"{d:02d}/{mo:02d}/{y}"


def age_years(dob_text, today=None):
    ok, v = parse_date(dob_text)
    if not ok:
        return None
    d = datetime.strptime(v, "%d/%m/%Y").date()
    today = today or date.today()
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))


def name(value):
    v = re.sub(r"\s+", " ", (value or "")).strip()
    return len(v) >= 2 and not re.search(r"\d", v), v


VALIDATORS = {"aadhaar": aadhaar, "pan": pan, "ifsc": ifsc, "account": account, "mobile": mobile,
              "number": number, "date": parse_date, "name": name}


def mask_aadhaar(value):
    d = "".join(c for c in (value or "") if c.isdigit())
    return "XXXX XXXX " + d[-4:] if len(d) >= 4 else value


def validate(validator_name, value):
    """Returns (ok, normalised). Fields without a validator pass if non-empty."""
    if not validator_name:
        v = (value or "").strip()
        return bool(v), v
    return VALIDATORS[validator_name](value)

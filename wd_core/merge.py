"""Merge engine: the best available source wins each field. Other sources are never shown as conflicts."""
from . import validators as V
from .config import FIELDS, FIELD_BY_KEY, PRIORITY


def merge(candidates, manual=None):
    """candidates: list of dicts (field, value, source, source_document, confidence, via, flags?).
    Returns {field: dict(value, source, source_document, confidence, status, notes)}."""
    manual = manual or {}
    out = {}
    for key, *_ in FIELDS:
        cfg = FIELD_BY_KEY[key]
        cs = [c for c in candidates if c["field"] == key and c["value"]]
        order = PRIORITY.get(key, [])
        cs.sort(key=lambda c: (order.index(c["source"]) if c["source"] in order else 99, -c["confidence"]))
        # an invalid value should not beat a valid one from a lower source
        cs.sort(key=lambda c: not V.validate(cfg["validator"], c["value"])[0])
        rec = {"value": "", "source": None, "source_document": None, "confidence": 0.0,
               "status": "missing", "notes": []}
        if key in manual and manual[key]:
            rec.update(value=manual[key], source="manual", status="manual")
        elif cs:
            top = cs[0]
            ok, norm = V.validate(cfg["validator"], top["value"])
            rec.update(value=norm if cfg["validator"] in ("aadhaar", "pan", "ifsc", "mobile", "account", "date") else top["value"],
                       source=top["source"], source_document=top["source_document"], confidence=top["confidence"])
            rec["notes"] += top.get("flags", [])
            # verified = a real check passed: valid checksum/format AND a second source agrees. Disagreement is not
            # reported, but another official document that disagrees still keeps the field from being "verified".
            checked = cfg["validator"] in ("aadhaar", "pan", "ifsc", "mobile", "date", "account")
            others = [(c["source"], V.validate(cfg["validator"], c["value"])[1] == norm) for c in cs[1:] if c["source"] != top["source"]]
            agrees = any(same for _, same in others)
            disputed = any(source != "form" and not same for source, same in others)
            rec["status"] = "verified" if (ok and checked and agrees and not disputed) else "needs_confirmation"
            if cfg["validator"] == "aadhaar" and not ok:
                rec["notes"].append("invalid Aadhaar number, check digits")
            elif cfg["validator"] and not ok and cfg["validator"] != "name":
                rec["notes"].append("value failed format check")
        out[key] = rec
    return out


def missing_required(fields):
    return [k for k, v in fields.items() if FIELD_BY_KEY[k]["required"] and not (v["value"] or "").strip()]

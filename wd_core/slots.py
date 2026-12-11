"""Keyword sanity check: warn when a file seems to be in the wrong slot."""
from . import ocr

KEYWORDS = {
    "aadhaar": ["uniqueidentification", "governmentofindia", "aadhaar", "uidai"],
    "pan": ["incometax", "permanentaccount"],
    "bank": ["ifsc", "a/c", "cheque", "payatpar"],
    "form": ["bio-data", "biodata", "bio data"],
}


def guess_slot(img):
    t = ocr.text(img).lower().replace(' ', '').replace('\n', '')
    hits = {s: sum(k in t for k in ks) for s, ks in KEYWORDS.items()}
    best = max(hits, key=hits.get)
    return (best if hits[best] else None), t


def check(slot, img):
    """Returns a warning string, or '' when fine or unknown."""
    if slot not in KEYWORDS:
        return ""
    guess, t = guess_slot(img)
    own = sum(k in t for k in KEYWORDS[slot])
    if guess and guess != slot and own == 0:   # warn only when nothing in the file matches its own slot
        return f"This file looks like a {guess} document, but it is in the {slot} slot."
    return ""

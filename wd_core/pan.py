"""PAN card extraction (OCR + regex + stdnum)."""
import re
from . import ocr, cleanup
from .validators import pan as pan_ok, parse_date
from .aadhaar import read_qr_text  # noqa (QR on PAN is optional, not decoded further)


SKIP = ("INCOME", "TAX", "DEPARTMENT", "GOVT", "INDIA", "PERMANENT", "ACCOUNT", "NUMBER", "CARD", "SIGNATURE", "FATHER", "NAME", "DATE", "BIRTH")


def parse(text):
    out = {}
    m = re.search(r"[A-Z]{5}[0-9]{4}[A-Z]", text.upper().replace(" ", ""))
    if m:
        out["pan_no"] = m.group(0)
    # printed capitals on their own line: first is the holder, second is the father
    names = []
    for l in text.splitlines():
        l = l.strip()
        if re.fullmatch(r"[A-Z][A-Z .]{2,}", l) and not any(w in l for w in SKIP) and not re.fullmatch(r"[A-Z]{5}", l):
            names.append(re.sub(r"\s+", " ", l))
    if names:
        out["name"] = names[0]
    if len(names) > 1:
        out["father_husband_name"] = names[1]
    ok, v = parse_date(" ".join(re.findall(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}", text)))
    if ok:
        out["dob"] = v
    return out


def _clean(s):
    return re.sub(r"\s+", " ", re.sub(r"[^A-Za-z .]", "", s)).strip()


def extract(images):
    cands = []
    for di, img in enumerate(images):
        f = parse(ocr.text(img))
        for k, v in f.items():
            cands.append({"field": k, "value": v, "source": "pan", "source_document": f"pan#{di + 1}",
                          "confidence": 0.7, "via": "ocr"})
    return cands

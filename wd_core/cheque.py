"""Cheque / passbook extraction."""
import re
from . import ocr, cleanup

BANKS = {"SBIN": "State Bank of India", "HDFC": "HDFC Bank", "ICIC": "ICICI Bank", "PUNB": "Punjab National Bank",
         "UTIB": "Axis Bank", "BARB": "Bank of Baroda", "CNRB": "Canara Bank", "UBIN": "Union Bank of India",
         "KKBK": "Kotak Mahindra Bank", "IDIB": "Indian Bank", "BKID": "Bank of India", "IOBA": "Indian Overseas Bank",
         "CBIN": "Central Bank of India", "YESB": "Yes Bank", "INDB": "IndusInd Bank", "IBKL": "IDBI Bank"}


def parse(text):
    out = {}
    m = re.search(r"([A-Z]{4}0[A-Z0-9]{6})", text.upper())
    if m:
        out["ifsc"] = m.group(1)
        if m.group(1)[:4] in BANKS:
            out["bank_name"] = BANKS[m.group(1)[:4]]
    m = re.search(r"A\s*/?\s*C(?:COUNT)?[\s.:A-Za-z]{0,12}?(\d{9,18})", text, re.I)
    if m:
        out["account_no"] = m.group(1)
    else:
        nums = re.findall(r"\b\d{9,18}\b", text)
        if nums:
            out["account_no"] = nums[0]
    m = re.search(r"(?:name|holder)\s*[:\-]?\s*([A-Za-z .]{3,})", text, re.I)
    if m:
        n = re.sub(r"\s+", " ", m.group(1)).strip()
    else:   # cheques print the holder at the bottom right, often as "NAME S/O" or "NAMESO"
        m = re.search(r"^\s*([A-Z][A-Z ]{2,}?)\s*(?:S/?O|W/?O|D/?O)\s*$", text, re.M)
        n = m.group(1).strip() if m else ""
    n = re.sub(r"\s+(S/?O|W/?O|D/?O)\b.*$", "", n, flags=re.I).strip(" .")
    if n:
        out["account_holder"] = n
    return out


def extract(images):
    cands = []
    for di, img in enumerate(images):
        f = parse(ocr.text(img))
        for k, v in f.items():
            cands.append({"field": k, "value": v, "source": "cheque", "source_document": f"bank#{di + 1}",
                          "confidence": 0.65, "via": "ocr"})
    return cands

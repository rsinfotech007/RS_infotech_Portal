"""Invoices: work out the particulars and draw the approved format. fpdf2 is imported only when a PDF is made."""
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"

# the particulars offered, in the order of the dropdown: key -> what the person types for it
KINDS = {"wages": ("Wages for Supply of Labour Contract Works", "Amount (Rs.)"),
         "bonus": ("Bonus", "Amount (Rs.)"),
         "service": ("Service Charge", "Percentage (%)"),
         "esic": ("ESIC", "Figure to take 3.25% of (Rs.)"),
         "lwf": ("LWF", "LWF figure, billed twice (Rs.)"),
         "pf": ("PF", "PF wages figure (Rs.)"),   # the person also types the percentage
         "other": ("Other", "Amount (Rs.)")}   # anything not listed: the person names it
ONCE = ("service", "esic", "lwf", "pf")
ESIC_RATE, GST_RATE = Decimal("3.25"), Decimal("9")


def whole(value):
    return int(Decimal(value).quantize(Decimal(1), ROUND_HALF_UP))


def parse_number(text):
    """'22,92,614' or '6' or '3346.5' -> Decimal; None when it is not a plain number."""
    text = str(text or "").replace(",", "").strip()
    return Decimal(text) if re.fullmatch(r"\d{1,10}(\.\d{1,2})?", text) else None


def plain(value):
    """6.00 -> '6', 3346.50 -> '3346.5'."""
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def rupees(n):
    """2934776 -> '29,34,776' (Indian grouping)."""
    s = str(int(n))
    head, tail = s[:-3], s[-3:]
    while len(head) > 2:
        tail, head = head[-2:] + "," + tail, head[:-2]
    return f"{head},{tail}" if head else tail


ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen "
        "Seventeen Eighteen Nineteen").split()
TENS = "- - Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def words(n):
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else "")
    for size, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand"), (100, "Hundred")):
        if n >= size:
            return words(n // size) + " " + name + (" " + words(n % size) if n % size else "")


def bill_code(prefix, number, dated):
    """'KE', 292, 2026-12-30 -> 'KE/26-27/0292'. The financial year starts in April."""
    start = dated.year if dated.month >= 4 else dated.year - 1
    return f"{prefix}/{start % 100:02d}-{(start + 1) % 100:02d}/{number:04d}"


def compute(typed):
    """typed: [{kind, name, percent, quantity, rate, value}] in bill order -> (bill, errors). Service charge is a percentage of
    the wages plus the bonus on this bill, wherever those lines sit."""
    errors, values = [], []
    seen = set()
    for number, line in enumerate(typed, 1):
        kind, value = line.get("kind"), parse_number(line.get("value"))
        if kind not in KINDS:
            errors.append(f"Line {number}: choose the particular.")
        elif value is None:
            errors.append(f"Line {number} ({KINDS[kind][0]}): enter a number.")
        elif kind == "service" and value > 100:
            errors.append(f"Line {number}: the percentage cannot be above 100.")
        elif kind == "pf" and not 0 < (parse_number(line.get("percent")) or 0) <= 100:
            errors.append(f"Line {number}: enter the PF percentage.")
        elif kind == "other" and not str(line.get("name") or "").strip():
            errors.append(f"Line {number}: name the item.")
        elif kind in ONCE and kind in seen:
            errors.append(f"Line {number}: {KINDS[kind][0]} is already on the bill.")
        seen.add(kind)
        values.append(value)
    if not typed:
        errors.append("Add at least one particular.")
    if errors:
        return None, errors
    base = sum(whole(v) for line, v in zip(typed, values) if line["kind"] in ("wages", "bonus"))
    if "service" in seen and not base:
        return None, ["Service charge needs the wages (or bonus) on the bill."]
    lines = []
    for line, value in zip(typed, values):
        kind = line["kind"]
        label = KINDS[kind][0]
        if kind in ("wages", "bonus"):
            amount = whole(value)
        elif kind == "pf":
            percent = parse_number(line["percent"])
            label, amount = f"PF @{plain(percent)}% ({rupees(whole(value))})", whole(value * percent / 100)
        elif kind == "other":
            label, amount = " ".join(str(line["name"]).split())[:60], whole(value)
        elif kind == "service":
            label, amount = f"Service Charge @{plain(value)}%", whole(base * value / 100)
        elif kind == "esic":
            label, amount = f"ESIC @3.25% ({rupees(whole(value))})", whole(value * ESIC_RATE / 100)
        else:
            label, amount = f"LWF ({plain(value)}*2)", whole(value * 2)
        lines.append({"label": label, "amount": amount, "quantity": str(line.get("quantity") or "").strip()[:12],
                      "rate": str(line.get("rate") or "").strip()[:14]})
    subtotal = sum(x["amount"] for x in lines)
    gst = whole(subtotal * GST_RATE / 100)   # SGST and CGST alike: every client so far is in the same state
    return {"lines": lines, "subtotal": subtotal, "sgst": gst, "cgst": gst, "total": subtotal + 2 * gst}, []


def our_details(folder, portal_company_id, portal_name):
    """The fixed details of this portal company, or None: never another firm's PAN or bank account."""
    def norm(text):
        return " ".join(re.sub(r"[^A-Z0-9]+", " ", str(text or "").upper()).split())

    named = None
    for path in sorted(Path(folder).glob("*.json")):
        ours = json.loads(path.read_text(encoding="utf-8"))
        if ours.get("portal_company_id") == portal_company_id:
            return ours
        if ours.get("portal_company_id") is None and portal_name and norm(ours.get("company")) == norm(portal_name):
            named = ours
    return named


def build_pdf(bill):
    """bill: {number, date, month, seller: {name, address}, buyer: {name, address, gstin, state}, ours, lines,
    subtotal, sgst, cgst, total} -> PDF bytes."""
    from fpdf import FPDF
    X, W = 12, 186
    tint, grey = (247, 233, 235), (90, 90, 90)
    ours = bill["ours"]
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(False)
    pdf.set_margins(0, 0, 0)
    pdf.c_margin = 0
    pdf.add_font("Noto", "", str(FONTS / "NotoSansDeva-Regular.ttf"))
    pdf.add_font("Noto", "B", str(FONTS / "NotoSansDeva-Bold.ttf"))
    pdf.add_page()

    def put(x, y, w, text, size=9.5, bold=False, align="L", colour=(0, 0, 0), h=5):
        pdf.set_font("Noto", "B" if bold else "", size)
        pdf.set_text_color(*colour)
        pdf.set_xy(x, y)
        pdf.multi_cell(w, h, str(text), align=align)
        return pdf.get_y()

    put(X, 10, W, "TAX INVOICE", 14, True, "C", (138, 40, 50), 7)
    top, left, right = 20, X + 2, X + 106
    y = put(left, top + 2, 100, bill["seller"]["name"], 15, True, h=7)
    left_end = put(left, y, 100, bill["seller"]["address"] or " ", )
    left_end = put(left, left_end, 100, f"GSTIN/UIN: {ours.get('gst_no', '')}")
    put(right, top + 2, 46, f"Bill No: {bill.get('code') or bill['number']}", 10, True)
    put(right + 44, top + 2, 34, f"Dated: {bill['date']}", 10, True, "R")
    y = top + 11
    for label, key in (("E.S.I.C. Code No.", "esic_code"), ("E.P.F. Code No.", "epf_code"), ("PAN No.", "pan_no"),
                       ("GST No.", "gst_no")):
        put(right, y, 32, label, 9)
        put(right + 32, y, 46, f": {ours.get(key, '')}", 9, True)
        y += 5
    split = max(y + 1, left_end + 2)
    pdf.rect(X, top, W, split - top)
    pdf.line(X + 104, top, X + 104, split)

    buyer = bill["buyer"]
    y = put(left, split + 1.5, 180, "Buyer (Bill to)", 8.5, colour=grey)
    y = put(left, y, 180, f"M/s {buyer['name']}", 11, True)
    y = put(left, y, 180, buyer["address"] or " ")
    y = put(left, y, 180, f"GSTIN/UIN: {buyer['gstin'] or '-'}     State: {buyer['state'] or '-'}")
    pdf.rect(X, split, W, y + 2 - split)

    # the month sits in a row of its own, closed at both sides, so the frame runs unbroken into the table
    month_top = y + 2
    y = put(left, month_top + 1.5, 180, f"Bill for the month of {bill['month']}", 10.5, True, h=6)
    c1, c3, c4, c2 = X + 14, X + W - 80, X + W - 60, X + W - 36

    def heading(head):
        pdf.set_fill_color(*tint)
        pdf.rect(X, head, W, 8, "DF")
        for x, w, text, align in ((X, 14, "S.No.", "C"), (c1, c3 - c1, "Description", "C"), (c3, 20, "Quantity", "C"),
                                  (c4, 24, "Rate", "C"), (c2, 34, "Amount (Rs.)", "R")):
            put(x, head + 1.5, w, text, 9.5, True, align)
        return head + 11

    head = y + 1.5
    pdf.line(X, month_top, X, head)
    pdf.line(X + W, month_top, X + W, head)
    y = heading(head)
    for number, line in enumerate(bill["lines"], 1):
        put(X, y, 14, number, 10, align="C", h=6)
        put(c3, y, 20, line["quantity"], 10, align="C", h=6)
        put(c4, y, 24, line["rate"], 10, align="C", h=6)
        put(c2, y, 34, rupees(line["amount"]), 10, align="R", h=6)
        y = put(c1 + 2, y, c3 - c1 - 4, line["label"], 10, h=6) + 1.5
    rows_end = y
    for x in (X, c1, c3, c4, c2, X + W):
        pdf.line(x, head, x, rows_end)
    pdf.line(X, y, X + W, y)
    put(c1 + 2, y + 1, c2 - c1 - 3, "Sub total", 10, True, "R")
    y = put(c2, y + 1, 34, rupees(bill["subtotal"]), 10, True, "R") + 4
    for label, amount in (("SGST @9%", bill["sgst"]), ("CGST @9%", bill["cgst"])):
        put(c1 + 2, y, c2 - c1 - 3, label, 10, True, "R")
        put(c2, y, 34, rupees(amount), 10, align="R")
        y += 6
    y += 2
    pdf.set_fill_color(*tint)
    pdf.rect(X, y, W, 9, "DF")
    put(c1 + 2, y + 2, c2 - c1 - 3, "TOTAL", 11, True, "R")
    put(c2, y + 2, 34, rupees(bill["total"]), 11, True, "R")
    end = y + 9
    for x in (X, c1, c2, X + W):
        pdf.line(x, rows_end, x, end)

    y = put(left, end + 1.5, 180, f"Amount in words: Rupees {words(bill['total'])} Only.", 10, True) + 1.5
    pdf.rect(X, end, W, y - end)

    # bank details (left out until the company has them) and the payment line
    bank = ours.get("bank") or {}
    have = [f"{label}: {bank[key]}" for label, key in (("Bank name", "bank_name"), ("A/C No.", "account_no"),
            ("IFSC code", "ifsc"), ("A/C type", "account_type")) if bank.get(key)]
    y2 = y
    if have:
        y2 = put(left, put(left, y + 1.5, 90, "Bank details", 9.5, True), 90, "\n".join(have), 9)
    x_terms = X + 106 if have else left
    y3 = put(x_terms, put(x_terms, y + 1.5, 78, "Terms", 9.5, True), 78, ours.get("payment_terms") or " ", 9)
    end2 = max(y2, y3) + 2
    pdf.rect(X, y, W, end2 - y)
    if have:
        pdf.line(X + 104, y, X + 104, end2)

    if end2 > 250:   # a very long bill: the signatures move to a second page
        pdf.add_page()
        end2 = 12
    put(left, end2 + 1.5, 100, "Declaration", 9.5, True)
    put(left, end2 + 6.5, 96, "We declare that this invoice shows the actual price of the services described and "
                              "that all particulars are true and correct.", 8.5)
    put(left, end2 + 30, 90, "Receiver Signature", 9.5, True)
    put(X + 106, end2 + 1.5, 78, f"For {bill['seller']['name']}", 10.5, True, "R")
    put(X + 106, end2 + 30, 78, "Authorised Signatory", 9.5, True, "R")
    pdf.rect(X, end2, W, 37)
    pdf.line(X + 104, end2, X + 104, end2 + 37)
    put(X, end2 + 39, W, "This is a Computer-Generated Invoice", 9, align="C", colour=grey)
    return bytes(pdf.output())

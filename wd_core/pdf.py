"""Worker details as a one-page PDF: worker name and photo, then four sections laid out two fields per row.
Every label shows its Hindi translation in brackets. The bundled Noto Sans Devanagari font (assets/fonts,
OFL licence) draws Hindi and English; uharfbuzz joins the Hindi letters."""
import io
from .attendance import now_ist
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from .config import ROOT
from .employment import effective_remark

FONTS = ROOT / "assets" / "fonts"
MAROON = (138, 40, 50)
FULL_WIDTH = ("temp_address", "permanent_address")   # long values get a row to themselves

# field key -> Hindi label. To add a field to the PDF, add it here and to SECTIONS.
HI = {
    "name": "पूरा नाम", "father_husband_name": "पिता / पति का नाम", "dob": "जन्म तिथि", "gender": "लिंग",
    "marital_status": "वैवाहिक स्थिति", "education": "शिक्षा", "mobile": "मोबाइल नंबर",
    "temp_address": "अस्थायी पता", "permanent_address": "स्थायी पता", "nominee_name": "नामांकित व्यक्ति का नाम",
    "aadhaar_no": "आधार संख्या", "pan_no": "पैन नंबर", "pf_no": "पीएफ नंबर", "esic_no": "ईएसआईसी नंबर",
    "company": "कंपनी", "designation": "पद", "department": "विभाग", "joining_date": "ज्वाइनिंग की तारीख",
    "start_date": "प्रारंभ तिथि", "end_date": "समाप्ति तिथि", "remark": "टिप्पणी", "experience": "अनुभव",
    "current_salary": "वर्तमान वेतन", "expected_salary": "अपेक्षित वेतन",
    "bank_name": "बैंक का नाम", "account_no": "खाता संख्या", "ifsc": "आईएफएससी कोड", "account_holder": "खाताधारक का नाम",
}
SECTIONS = [
    ("Personal Details", "व्यक्तिगत विवरण", ["name", "father_husband_name", "dob", "gender", "marital_status",
                                              "education", "mobile", "nominee_name", "temp_address", "permanent_address"]),
    ("ID Documents", "पहचान दस्तावेज़", ["aadhaar_no", "pan_no", "pf_no", "esic_no"]),
    ("Employment Details", "रोजगार विवरण", ["company", "designation", "department", "joining_date", "start_date",
                                           "end_date", "remark", "experience", "current_salary", "expected_salary"]),
    ("Bank Details", "बैंक विवरण", ["bank_name", "account_no", "ifsc", "account_holder"]),
]
REMARK_HI = {"Working": "कार्यरत", "On Leave": "अवकाश पर", "Left": "छोड़ दिया"}
LABEL_EN = {"father_husband_name": "Father / Husband Name", "dob": "Date of Birth", "name": "Full Name",
            "aadhaar_no": "Aadhaar Number", "pan_no": "PAN Number", "pf_no": "PF Number", "esic_no": "ESIC Number", "ifsc": "IFSC Code", "account_no": "Account Number"}


def _label(key, labels):
    en = LABEL_EN.get(key) or labels[key].title().replace("Of", "of")
    return f"{en} ({HI[key]})"


def _rows(keys):
    """Two fields per row, except long ones."""
    rows, pend = [], None
    for k in keys:
        if k in FULL_WIDTH:
            if pend:
                rows.append([pend]); pend = None
            rows.append([k])
        elif pend:
            rows.append([pend, k]); pend = None
        else:
            pend = k
    if pend:
        rows.append([pend])
    return rows


def build_pdf(values, labels, photo=None, worker_id=None, mask=None):
    """values: {field: text}. labels: {field: English label}. photo: JPEG bytes or None.
    mask: optional function applied to Aadhaar. Returns the PDF as bytes."""
    values = dict(values)
    values["remark"] = effective_remark(values.get("remark"), values.get("end_date"))
    if values.get("remark") in REMARK_HI:
        values["remark"] = f"{values['remark']} ({REMARK_HI[values['remark']]})"
    if mask and values.get("aadhaar_no"):
        values["aadhaar_no"] = mask(values["aadhaar_no"])

    pdf = FPDF(format="A4")
    pdf.set_margins(12, 10, 12)
    pdf.set_auto_page_break(False)
    pdf.add_font("Noto", "", str(FONTS / "NotoSansDeva-Regular.ttf"))
    pdf.add_font("Noto", "B", str(FONTS / "NotoSansDeva-Bold.ttf"))
    pdf.set_text_shaping(True, script="deva", language="hin")
    pdf.set_title(f"Worker details {values.get('name', '')}")
    pdf.add_page()
    W = pdf.w - pdf.l_margin - pdf.r_margin
    bottom = pdf.h - 12

    # worker header: name and ID on the left, photo on the right
    top = pdf.get_y()
    has_photo = bool(photo)
    tw = W - (28 if has_photo else 0)
    pdf.set_font("Noto", "B", 17)
    pdf.set_text_color(*MAROON)
    pdf.multi_cell(tw, 8, values.get("name") or "-", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Noto", "", 8.5)
    pdf.set_text_color(90, 90, 90)
    pdf.cell(tw, 5, f"Worker ID (कर्मचारी क्रमांक): {worker_id if worker_id is not None else '-'}    "
                    f"Printed on (मुद्रण तिथि): {now_ist().strftime('%d/%m/%Y')}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if has_photo:
        try:
            pdf.image(io.BytesIO(photo), x=pdf.w - pdf.r_margin - 24, y=top, w=24, h=30, keep_aspect_ratio=True)
        except Exception:
            has_photo = False
    pdf.set_y(max(pdf.get_y(), top + 31 if has_photo else 0) + 1)
    pdf.set_draw_color(*MAROON)
    pdf.set_line_width(0.5)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(3)

    gap = 2
    cw = (W - gap) / 2
    for en, hi, keys in SECTIONS:
        pdf.set_font("Noto", "B", 10)
        pdf.set_fill_color(*MAROON)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(W, 6.5, f"  {en} ({hi})", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1)
        pdf.set_draw_color(205, 205, 205)
        pdf.set_line_width(0.2)
        for row in _rows(keys):
            widths = [W] if len(row) == 1 and row[0] in FULL_WIDTH else [cw] * len(row)
            pdf.set_font("Noto", "", 9.5)
            lines = max(len(pdf.multi_cell(wd - 3, 4.4, values.get(k) or "-", dry_run=True, output="LINES"))
                        for k, wd in zip(row, widths))
            h = 5 + 4.4 * lines + 1.5
            if pdf.get_y() + h > bottom:
                pdf.add_page()
            y, x = pdf.get_y(), pdf.l_margin
            for k, wd in zip(row, widths):
                pdf.rect(x, y, wd, h)
                pdf.set_xy(x + 1.5, y + 0.8)
                pdf.set_font("Noto", "B", 7.5)
                pdf.set_text_color(110, 60, 66)
                pdf.cell(wd - 3, 4, _label(k, labels), new_x=XPos.LEFT, new_y=YPos.NEXT)
                pdf.set_x(x + 1.5)
                pdf.set_font("Noto", "", 9.5)
                pdf.set_text_color(30, 30, 30)
                pdf.multi_cell(wd - 3, 4.4, values.get(k) or "-")
                x += wd + gap
            pdf.set_y(y + h + 1)
        pdf.ln(1.5)

    pdf.set_y(-10)
    pdf.set_font("Noto", "", 7)
    pdf.set_text_color(120, 120, 120)
    pdf.cell(0, 5, "Worker Onboarding Digitizer. Confidential (गोपनीय).", align="C")
    return bytes(pdf.output())

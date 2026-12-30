"""Tests use small made-up PDFs with the same structure as the real invoices (no real invoice is ever committed)."""
import io
import re
import zlib

import pytest

import invoice_correction_pdf as c
from invoice_correction_app import app

FULL = "".join(chr(i) for i in range(32, 127))
NO_COMMA_BOLD = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 ._-"


def font(objs, n, name, chars):
    """A Type0 font whose glyph number is simply the character code."""
    cmap = "".join(f"<{ord(ch):04X}> <{ord(ch):04X}>\n" for ch in chars)
    widths = " ".join(f"{ord(ch)} [500]" for ch in chars)
    objs[n] = f"<</Type/Font/Subtype/Type0/BaseFont/{name}/DescendantFonts[{n + 1} 0 R]/ToUnicode {n + 2} 0 R>>".encode()
    objs[n + 1] = f"<</Type/Font/Subtype/CIDFontType2/DW 1000/W[{widths}]>>".encode()
    body = f"beginbfchar\n{cmap}endbfchar".encode()
    objs[n + 2] = b"<</Length %d>>\nstream\n%s\nendstream" % (len(body), body)


def make_pdf(rows, words, total, net, bold=NO_COMMA_BOLD, extra_trailer=""):
    """rows: [(label, amount)] printed between 'Net value of goods' and 'Total gross amount'."""
    def block(x, y, text, f="F0", set_font=True):
        hexes = "".join(f"{ord(ch):04X}" for ch in text)
        tf = f"/{f} 9 Tf\r\n" if set_font else ""
        return f"BT\r\n0 w\r\n{tf}{x} {y} Td\r\n[<{hexes}>] TJ\r\nET\r\n"

    def amount(y, text, f="F0"):
        return block(560 - len(text) * 4.5, y, text, f)

    y = 300.0
    content = "q\r\n" + block(283, y, "Net value of goods") + amount(y, net)
    for label, value in rows:
        y -= 12
        content += block(283, y, label) + amount(y, value)
    y -= 12
    content += block(283, y, "Total gross amount", "F1") + amount(y, total, "F1")
    content += block(70, y - 12, "Amount in words") + block(161, y - 12, words, set_font=False) + block(70, 96, "footer") + "Q\r\n"
    packed = zlib.compress(content.encode())
    objs = {1: b"<</Type/Catalog/Pages 2 0 R>>", 2: b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            3: b"<</Type/Page/Parent 2 0 R/Resources<</Font<</F0 5 0 R/F1 8 0 R>>>>/Contents 4 0 R>>",
            4: b"<</Filter/FlateDecode/Length %d>>\nstream\n%s\nendstream" % (len(packed), packed)}
    font(objs, 5, "ABCDEF+ArialMT", FULL)
    font(objs, 8, "ABCDEF+Arial-BoldMT", bold)
    out, offsets = bytearray(b"%PDF-1.7\r\n"), []
    for n in sorted(objs):
        offsets.append(len(out))
        out += b"%d 0 obj\r\n%s\r\nendobj\r\n" % (n, objs[n])
    start = len(out)
    out += b"xref\r\n0 %d\r\n0000000000 65535 f\r\n" % (len(objs) + 1) + b"".join(b"%010d 00000 n\r\n" % o for o in offsets)
    out += b"trailer\r\n<</Size %d/Root 1 0 R%s>>\r\nstartxref\r\n%d\r\n%%%%EOF\r\n" % (len(objs) + 1, extra_trailer.encode(), start)
    return bytes(out)


def printed(pdf_bytes):
    """[(y, x, text)] of the corrected page, top to bottom."""
    pdf = c.Pdf(pdf_bytes)
    refs, font_refs = next(pdf.pages())
    fonts = {k.decode(): c.Font(pdf, r) for k, r in font_refs.items()}
    items = c.read_items(4, pdf.stream(refs[0]).decode("latin1"), fonts)
    return sorted(((round(i.y), i.x, i.text, i) for i in items if i.show), key=lambda t: (-t[0], t[1]))


def lines(pdf_bytes):
    rows = {}
    for y, _, text, _ in printed(pdf_bytes):
        rows.setdefault(y, []).append(text)
    return list(rows.values())


IGST = make_pdf([("L_IC_1", "-1.80"), ("IGST", "1.80")], "USD  *** Ten and 00/100", "10.00", "10.00")


def test_the_sample_case():
    out, info = c.correct(IGST)
    assert info == {"removed": ["L_IC_1 -1.80"], "old_total": "10.00", "new_total": "11.80", "words": "USD  *** Eleven and 80/100"}
    assert lines(out) == [["Net value of goods", "10.00"], ["IGST", "1.80"], ["Total gross amount", "11.80"],
                          ["Amount in words", "USD  *** Eleven and 80/100"], ["footer"]]
    assert [y for y, *_ in printed(out)][:6] == [300, 300, 288, 288, 276, 276]  # no gap where the line was
    page_ops = c.Pdf(out).stream(b"4 0 R")
    assert b"004C005F00490043" not in page_ops  # "L_IC" is really gone from the file, not just covered


def test_cgst_and_sgst_in_lakhs():
    pdf = make_pdf([("L_IC_1", "-18,000.00"), ("CGST", "9,000.00"), ("SGST", "9,000.00")], "INR  *** One Lakh and 00/100",
                   "1,00,000.00", "1,00,000.00", bold=NO_COMMA_BOLD + ",")
    out, info = c.correct(pdf)
    assert info["new_total"] == "1,18,000.00" and info["words"] == "INR  *** One Lakh Eighteen Thousand and 00/100"
    assert lines(out)[1:4] == [["CGST", "9,000.00"], ["SGST", "9,000.00"], ["Total gross amount", "1,18,000.00"]]


def test_new_total_uses_the_regular_font_when_the_bold_one_lacks_a_digit():
    pdf = make_pdf([("L_IC_1", "-1.80"), ("IGST", "1.80")], "INR  *** Ten and 00/100", "10.00", "10.00",
                   bold="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0 .1")  # no 8
    out, _ = c.correct(pdf)
    total = [t for t in printed(out) if t[2] == "11.80"][0][3]
    assert total.name == "F0" and "2 Tr" in total.block and "0 Tr" in total.block
    after = [t for t in printed(out) if t[2] == "footer"][0][3]
    assert after.name == "F0"


def test_right_edge_of_the_total_stays_put():
    before = {t[2]: t[3].right for t in printed(IGST)}
    after = {t[2]: t[3].right for t in printed(c.correct(IGST)[0])}
    assert after["11.80"] == pytest.approx(before["10.00"], abs=0.01)


@pytest.mark.parametrize("n,indian,words", [
    (0, True, "Zero"), (11, True, "Eleven"), (1180, True, "One Thousand One Hundred Eighty"), (118000, True, "One Lakh Eighteen Thousand"),
    (118000, False, "One Hundred Eighteen Thousand"), (12345678, True, "One Crore Twenty Three Lakh Forty Five Thousand Six Hundred Seventy Eight"),
    (2000001, False, "Two Million One")])
def test_number_words(n, indian, words):
    assert c.in_words(n, indian) == words


def test_words_follow_the_invoice_style():
    pdf = make_pdf([("L_IC_1", "-18,000.00"), ("IGST", "18,000.00")], "USD  *** One Hundred Thousand and 00/100",
                   "100000.00", "100000.00")
    assert c.correct(pdf)[1]["words"] == "USD  *** One Hundred Eighteen Thousand and 00/100"
    pdf = make_pdf([("L_IC_1", "-18.90"), ("IGST", "18.90")], "INR  *** One Hundred and Five and 00/100", "105.00", "105.00")
    assert c.correct(pdf)[1]["words"] == "INR  *** One Hundred and Twenty Three and 90/100"


def test_long_words_continue_on_a_second_line():
    pdf = make_pdf([("L_IC_1", "-12,962,962.02"), ("IGST", "12,962,962.02")],
                   "INR  *** Seventy Two Million Sixteen Thousand Four Hundred and 00/100", "72,016,400.00", "72,016,400.00",
                   bold=NO_COMMA_BOLD + ",")
    out, info = c.correct(pdf)
    wrapped = [t for t in printed(out) if t[1] == 161]
    assert len(wrapped) == 2 and " ".join(t[2] for t in wrapped).split() == info["words"].split()
    assert all(t[3].right <= 561 for t in wrapped)


@pytest.mark.parametrize("data,why", [
    (b"hello", "not a PDF"),
    (make_pdf([("IGST", "1.80")], "USD  *** Eleven and 80/100", "11.80", "10.00"), "no L_IC line"),
    (make_pdf([("L_IC_1", "-1.80"), ("IGST", "1.00")], "USD  *** Ten and 00/100", "10.00", "10.00"), "do not add up"),
    (make_pdf([("L_IC_1", "-1.80"), ("IGST", "1.80")], "USD  *** Twelve and 00/100", "10.00", "10.00"), "does not match"),
    (make_pdf([("L_IC_1", "-1.80"), ("IGST", "1.80")], "USD Ten", "10.00", "10.00"), "amount in words"),
    (make_pdf([("L_IC_1", "-1.80"), ("IGST", "1.80")], "USD  *** Ten and 00/100", "10.00", "10.00", extra_trailer="/Encrypt 9 0 R"), "password"),
    (IGST + b"%ByteRange /ByteRange [0 1]", "signed"),
    (IGST[:400], "not made the way"),
])
def test_refuses_instead_of_guessing(data, why):
    with pytest.raises(c.Refuse, match=why):
        c.correct(data)


def test_correcting_twice_is_refused():
    with pytest.raises(c.Refuse, match="already be corrected"):
        c.correct(c.correct(IGST)[0])


# ---- the web app --------------------------------------------------------------------
@pytest.fixture
def client():
    cl = app.test_client()
    cl.environ_base["portal.user"] = {"id": 1, "username": "ann", "company_id": 1, "role": "user"}
    return cl


def upload(client, data=IGST, name="TAX02013.pdf", token=None):
    page = client.get("/").get_data(as_text=True)
    token = token or re.search(r'data-token="(\w+)"', page).group(1)
    return client.post("/", data={"token": token, "invoice": (io.BytesIO(data), name)})


def test_upload_and_download(client):
    r = upload(client)
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    assert "TAX02013-corrected.pdf" in r.headers["Content-Disposition"] and r.get_data().startswith(b"%PDF")


def test_refusal_is_shown_in_plain_words(client):
    r = upload(client, b"not a pdf")
    assert r.status_code == 422 and "That file is not a PDF." in r.get_data(as_text=True)


def test_csrf_login_and_prefix(client):
    assert upload(client, token="0" * 32).status_code == 400
    assert app.test_client().get("/").status_code == 500  # no portal.user
    page = client.get("/", environ_overrides={"SCRIPT_NAME": "/invoice-correction"}).get_data(as_text=True)
    assert 'data-url="/invoice-correction/"' in page and 'src="/invoice-correction/invoice_correction.js"' in page and 'href="/apps"' in page


def test_too_big(client):
    assert upload(client, b"%PDF-" + b"0" * (6 * 1024 * 1024)).status_code == 413


def test_download_works_on_a_server_that_sends_files_from_disk(client):
    def from_disk(f, block=8192):  # such a server's wsgi.file_wrapper needs a real file
        f.fileno()
        return iter(lambda: f.read(block), b"")
    client.environ_base["wsgi.file_wrapper"] = from_disk
    assert upload(client, name='a "b".pdf').get_data().startswith(b"%PDF")


def test_page_has_the_two_openers_and_the_script(client):
    page = client.get("/").get_data(as_text=True)
    assert ">Open files</button>" in page and ">Open folder</button>" in page and "webkitdirectory" in page
    assert "ultiple files" not in page and "Correct and download" not in page
    r = client.get("/invoice_correction.js")
    assert r.status_code == 200 and r.mimetype == "text/javascript"

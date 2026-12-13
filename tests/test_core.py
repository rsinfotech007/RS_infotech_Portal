"""Unit tests. All data here is made up (invented numbers and names), nothing from real documents."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
import cv2
from stdnum import verhoeff
from wd_core import validators as V, merge, postprocess, aadhaar, pan, cheque, form
from wd_core.config import FORM_ROWS


def fake_aadhaar(first11="23456789012"):
    return first11 + verhoeff.calc_check_digit(first11)


def test_aadhaar_checksum():
    good = fake_aadhaar()
    assert V.aadhaar(good)[0]
    bad = good[:-1] + str((int(good[-1]) + 1) % 10)
    assert not V.aadhaar(bad)[0]
    assert V.aadhaar(good[:4] + " " + good[4:8] + " " + good[8:])[1] == good


def test_digit_confusion_and_mobile():
    assert V.mobile("98765 4321O")[1] == "9876543210"
    assert V.mobile("5876543210")[0] is False      # must start 6-9
    assert V.mobile("+919876543210")[1] == "9876543210"


def test_dates_and_age():
    assert V.parse_date("1-2-1990") == (True, "01/02/1990")
    assert V.parse_date("12.08.2004")[1] == "12/08/2004"
    assert V.parse_date("31/02/2000")[0] is False
    assert V.age_years("01/01/2010", today=__import__("datetime").date(2026, 1, 1)) == 16
    assert postprocess.age_warning("01/01/2020") == "Worker is under 18"


def test_pan_ifsc_account():
    assert V.pan("ABCPE1234F")[0]
    assert not V.pan("ABCP12345F")[0]
    assert V.ifsc("HDFC0001234")[0]
    assert not V.ifsc("HDFC1001234")[0]
    assert V.account("1234567890123")[0] and not V.account("12345")[0]


def test_dictionary_snapping():
    assert postprocess.snap("designation", "Helpher")[0] == "Helper"
    v, ok = postprocess.snap("department", "xyzzy qq")
    assert not ok and v == "xyzzy qq"        # not snapped, raw text kept


def test_aadhaar_ocr_parsing_ignores_vid():
    num = fake_aadhaar()
    text = f"Government of India\nRamesh Kumar\nDOB: 01/02/1990\nMALE\n{num[:4]} {num[4:8]} {num[8:]}\nVID: 1234 5678 9012 3456\n"
    out = aadhaar.parse_ocr(text)
    assert out["aadhaar_no"] == num
    assert out["dob"] == "01/02/1990" and out["gender"] == "Male" and out["name"] == "Ramesh Kumar"
    assert "1234" not in str(out)              # the VID is never kept


def test_pan_parsing():
    out = pan.parse("INCOME TAX DEPARTMENT\nABCPE1234F\nRAMESH KUMAR\nSURESH KUMAR\n01/02/1990\n")
    assert out["pan_no"] == "ABCPE1234F" and out["name"] == "RAMESH KUMAR"
    assert out["father_husband_name"] == "SURESH KUMAR" and out["dob"] == "01/02/1990"


def test_cheque_parsing_strips_so():
    out = cheque.parse("HDFC BANK\nRTGS/NEFT IFSC: HDFC0001234\nA/c. No. 12345678901234\nRAMESHSO\n")
    assert out["ifsc"] == "HDFC0001234" and out["bank_name"] == "HDFC Bank"
    assert out["account_no"] == "12345678901234" and out["account_holder"] == "RAMESH"


def cand(field, value, source, conf=0.6):
    return {"field": field, "value": value, "source": source, "source_document": source, "confidence": conf, "via": "ocr"}


def test_merge_priority_and_verified():
    num = fake_aadhaar()
    f = merge.merge([cand("aadhaar_no", num, "aadhaar"), cand("aadhaar_no", num, "form"),
                     cand("name", "Ramesh Kumar", "aadhaar"), cand("name", "Ramesh Kumar", "form")])
    assert f["aadhaar_no"]["status"] == "verified"        # valid checksum AND a second source agrees
    assert f["name"]["status"] == "needs_confirmation"    # names have no real check, never "verified"
    assert f["designation"]["status"] == "missing"


def test_best_source_wins_silently():
    f = merge.merge([cand("dob", "01/02/1990", "aadhaar"), cand("dob", "01/02/1999", "form"),
                     cand("name", "Ramesh Kumar", "aadhaar"), cand("name", "Rmesh Kmr", "form")])
    assert f["dob"]["value"] == "01/02/1990" and f["dob"]["source"] == "aadhaar"
    assert f["name"]["value"] == "Ramesh Kumar"
    assert f["dob"]["notes"] == [] and f["name"]["notes"] == []


def test_verified_ignores_a_misread_form_but_not_a_disagreeing_document():
    dob = [cand("dob", "01/02/1990", "aadhaar"), cand("dob", "01/02/1990", "pan")]
    assert merge.merge(dob + [cand("dob", "01/02/1999", "form")])["dob"]["status"] == "verified"
    disputed = [cand("dob", "01/02/1990", "aadhaar"), cand("dob", "01/02/1999", "pan"), cand("dob", "01/02/1990", "form")]
    assert merge.merge(disputed)["dob"]["status"] == "needs_confirmation"


def test_merge_invalid_aadhaar_flagged_and_loses_to_valid():
    good = fake_aadhaar()
    bad = good[:-1] + str((int(good[-1]) + 1) % 10)
    f = merge.merge([cand("aadhaar_no", bad, "aadhaar"), cand("aadhaar_no", good, "form")])
    assert f["aadhaar_no"]["value"] == good
    f2 = merge.merge([cand("aadhaar_no", bad, "form")])
    assert any("invalid Aadhaar" in n for n in f2["aadhaar_no"]["notes"])


def test_form_only_record_can_be_saved_once_required_fields_are_filled():
    from wd_core.config import FIELDS
    f = merge.merge([cand("name", "Ramesh", "form")])
    assert "designation" in merge.missing_required(f)
    allk = {k: "x" for k, *_ in FIELDS}
    assert merge.missing_required(merge.merge([cand("name", "Ramesh", "form")], manual=allk)) == []


def make_form(n=16, tilt=0.0):
    img = np.full((1600, 900, 3), 255, np.uint8)
    for i in range(n):
        y = 420 + i * 50
        cv2.line(img, (250, y), (880, y + int(tilt * 630)), (60, 60, 60), 2)
        cv2.putText(img, f"row {i}", (270, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (200, 0, 0), 2)
    return img


def test_form_line_detection_and_wrong_count():
    lines, _ = form.find_lines(make_form(16))
    assert len(lines) == 16
    cands, crops, msg = form.extract(make_form(11))
    assert cands == [] and "Layout not recognised" in msg


def test_unreadable_image_does_not_crash():
    cands, crops, msg = form.extract(np.zeros((10, 10, 3), np.uint8))
    assert cands == [] and msg


def test_required_fields_are_exactly_the_printed_form_rows():
    from wd_core.config import FIELDS, FORM_ROWS
    assert {f[0] for f in FIELDS if f[3]} == set(FORM_ROWS)


def test_rapidocr_recognizer_reads_a_line_and_drops_label_bleed():
    from wd_core import recognizers
    assert recognizers.strip_label("ame :Vijay Sharma") == "Vijay Sharma"
    assert recognizers.strip_label("12 Test Road") == "12 Test Road"
    r = recognizers.RapidOCRRecognizer()
    if not r.available():
        return
    img = np.full((60, 420, 3), 255, np.uint8)
    cv2.putText(img, "9876543210", (10, 45), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 2)
    assert r.recognize(img)[0] == "9876543210"

def test_remark_turns_left_when_end_date_reached():
    from datetime import date
    from wd_core.employment import effective_remark
    t = date(2026, 12, 2)
    assert effective_remark("Working", "", t) == "Working"
    assert effective_remark("On Leave", "03/12/2026", t) == "On Leave"
    assert effective_remark("Working", "02/12/2026", t) == "Left"      # reached today
    assert effective_remark("On Leave", "01/12/2026", t) == "Left"     # passed
    assert effective_remark("junk", "", t) == "Working"


def test_new_fields_and_remark_values():
    from wd_core.config import FIELD_BY_KEY, REMARKS
    assert REMARKS == ["Working", "On Leave", "Left"]
    for k in ("company", "start_date", "end_date", "remark"):
        assert k in FIELD_BY_KEY


def test_pdf_has_all_sections_and_every_field_has_hindi():
    from wd_core.config import FIELD_BY_KEY
    from wd_core.pdf import build_pdf, HI, SECTIONS
    keys = [k for _, _, ks in SECTIONS for k in ks]
    assert set(keys) == set(FIELD_BY_KEY)          # every form field is printed
    assert all(HI.get(k) for k in keys)            # and has a Hindi label
    pdf = build_pdf({k: "x" for k in keys}, {k: v["label"] for k, v in FIELD_BY_KEY.items()}, worker_id=1)
    assert pdf[:5] == b"%PDF-"


def test_pdf_fits_one_page():
    import re as _re
    from wd_core.config import FIELD_BY_KEY
    from wd_core.pdf import build_pdf, SECTIONS
    keys = [k for _, _, ks in SECTIONS for k in ks]
    long_vals = {k: ("Long synthetic value for layout testing, house number twelve, near the old banyan tree" * 2
                     if "address" in k else "Synthetic %s" % k) for k in keys}
    pdf = build_pdf(long_vals, {k: v["label"] for k, v in FIELD_BY_KEY.items()}, worker_id=7)
    assert len(_re.findall(rb"/Type\s*/Page[^s]", pdf)) == 1  # exactly one page


def test_marital_status_maps_to_dropdown_values():
    from wd_core.postprocess import map_marital, clean_field
    from wd_core.config import FIELD_BY_KEY, MARITAL_OPTIONS
    assert MARITAL_OPTIONS == ["Married", "Unmarried", "Widowed"]
    assert map_marital("Married") == "Married"
    assert map_marital("maried") == "Married"              # OCR typo
    assert map_marital("UNMARRIED") == "Unmarried"         # checked before Married
    assert map_marital("single") == "Unmarried"
    assert map_marital("Widow") == "Widowed"
    assert map_marital("\u0935\u093f\u0935\u093e\u0939\u093f\u0924") == "Married"        # विवाहित
    assert map_marital("\u0905\u0935\u093f\u0935\u093e\u0939\u093f\u0924") == "Unmarried"   # अविवाहित
    assert map_marital("\u0935\u093f\u0927\u0935\u093e") == "Widowed"          # विधवा
    assert map_marital("xyzzy qq") == ""
    v, flags = clean_field(FIELD_BY_KEY["marital_status"], "unmarrid")
    assert v == "Unmarried" and not flags
    v, flags = clean_field(FIELD_BY_KEY["marital_status"], "xyzzy qq")
    assert v == "xyzzy qq" and flags                       # kept raw, admin picks from the dropdown


def test_learned_words_are_matched_next_time():
    from wd_core.config import EXTRA_WORDS, FIELD_BY_KEY
    from wd_core.postprocess import clean_field
    cfg = FIELD_BY_KEY["designation"]
    assert clean_field(cfg, "Quality Inspector")[1] == ["not in list, kept raw text"]
    token = EXTRA_WORDS.set({"designation": ["Quality Inspector"]})
    try:
        assert clean_field(cfg, "quality inspector") == ("Quality Inspector", [])
    finally:
        EXTRA_WORDS.reset(token)


def secure_qr(parts, padding=0):
    import gzip, os
    sep = bytes([255])
    data = sep.join(p.encode("latin-1") for p in parts) + sep + os.urandom(padding)
    n = int.from_bytes(gzip.compress(data), "big")
    digits = []
    while n:   # str(n) itself refuses very long numbers, so build it in pieces
        n, rest = divmod(n, 10 ** 4000)
        digits.append(str(rest) if n == 0 else str(rest).zfill(4000))
    return "".join(reversed(digits))


def test_secure_qr_decodes_both_formats_and_long_payloads():
    row = ["3", "123420260101", "Ramesh Kumar", "01-02-1990", "M", "S/O Suresh", "Pune", "Near Temple", "12",
           "Kothrud", "411038", "Kothrud PO", "Maharashtra", "MG Road", "Haveli", "Pune"]
    out = aadhaar.parse_secure_qr(secure_qr(row, padding=2500))      # more than 4300 digits
    assert out["name"] == "Ramesh Kumar" and out["gender"] == "Male" and out["aadhaar_last4"] == "1234"
    assert out["address"] == "12, MG Road, Near Temple, Kothrud, Kothrud PO, Pune, Maharashtra, 411038"
    assert aadhaar.parse_secure_qr(secure_qr(["V2"] + row))["name"] == "Ramesh Kumar"
    assert aadhaar.parse_secure_qr("12345") is None and aadhaar.parse_secure_qr("hello") is None


def test_full_page_ocr_still_works_after_a_single_line_read():
    from wd_core import ocr, recognizers
    img = np.full((200, 900, 3), 255, np.uint8)
    cv2.putText(img, "9876543210", (20, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
    recognizers.get().recognize(img[60:150, 0:400])
    ocr.forget()
    assert "9876543210" in ocr.text(img)


def test_onnxruntime_telemetry_is_switched_off():
    import os
    from wd_core import ocr
    assert ocr.available() and os.environ["ORT_DISABLE_TELEMETRY"] == "1"


def test_register_times_are_repaired_and_marked():
    from wd_core.register import clean_time, row_numbers, second_shift
    assert clean_time("0820") == ("0820", False) and clean_time("08:20") == ("0820", False)
    assert clean_time("0880") == ("0820", True)          # a 2 read as 8 is repaired and marked for checking
    assert clean_time("Sunday")[0] is None
    assert second_shift("17307019:30") == ("1730", "1930")
    assert second_shift("20120 To 05100") == ("2020", "0500")
    assert second_shift("Sunday") is None
    dates = [(100, "03/11/26"), (150, "04/11/26"), (250, "061126")]   # days 1, 2 and 5 were not found
    assert row_numbers(dates, 30) == [2, 3, 5]

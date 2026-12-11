"""Handwriting recognizer: the RapidOCR engine in recognition-only mode, on one cropped line."""
import re
from . import ocr


class RapidOCRRecognizer:
    name = "rapidocr"

    def available(self):
        return ocr.available()

    def recognize(self, img):
        """img: BGR or gray numpy array of one cropped value. Returns (text, confidence 0..1)."""
        import cv2
        bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img
        try:
            res = ocr._rapid()(bgr, use_det=False, use_cls=False, use_rec=True)
        except Exception:
            return "", 0.0
        if not res.txts:
            return "", 0.0
        return strip_label(res.txts[0]), float(res.scores[0])


def strip_label(text):
    """Drop the tail of the printed label ("ame :") when the crop starts a little too early."""
    return re.sub(r"^[A-Za-z /]{0,12}:\s*", "", text.strip())


def get():
    """The recognizer, or None when the OCR engine cannot be loaded."""
    r = RapidOCRRecognizer()
    return r if r.available() else None

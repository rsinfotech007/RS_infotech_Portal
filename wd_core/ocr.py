"""Printed-text OCR: RapidOCR only (pip wheels, ONNX on CPU, models inside the wheel).
cv2 and rapidocr are imported inside the functions, so importing the web app stays light.
text() returns plain text, one line per row of text. Nothing raises: on failure you get ''."""
import functools
import hashlib
import os
import sys

MAX_SIDE = 2000
_seen = {}   # the slot check and the extractor read the same image: do the work once per job


@functools.lru_cache(maxsize=1)
def _rapid():
    """The model, loaded once per process. None if it cannot be loaded."""
    try:
        # ONNX Runtime otherwise reports usage to Microsoft and writes under ~/.cache; set before it is imported
        os.environ["ORT_DISABLE_TELEMETRY"] = "1"
        import cv2
        from rapidocr import RapidOCR
        cv2.setNumThreads(2)   # the host's 3 CPUs are shared by every site
        return RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                                "Global.log_level": "warning"})
    except Exception as e:
        print(f"worker-digitizer: OCR engine failed to load: {e!r}", file=sys.stderr)
        return None


def available():
    return _rapid() is not None


def forget():
    """Drop the cached text (it holds personal data) when a job ends."""
    _seen.clear()


def _rapid_text(img):
    import cv2
    scale = min(2.0, MAX_SIDE / max(img.shape[:2]))   # phone and WhatsApp photos are ~1600px: enlarge, never past 2000
    x = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale > 1 else img
    # always pass all three: the engine remembers the flags of the previous call (the recognizer turns det off)
    res = _rapid()(x, use_det=True, use_cls=True, use_rec=True)
    if res.boxes is None or not res.txts:
        return ""
    items = []  # (y_center, x_left, height, text)
    for box, txt in zip(res.boxes, res.txts):
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), txt))
    items.sort()
    lines, cur = [], []
    for it in items:   # group boxes that sit on the same row
        if cur and abs(it[0] - cur[-1][0]) > 0.5 * max(it[2], cur[-1][2]):
            lines.append(cur)
            cur = []
        cur.append(it)
    if cur:
        lines.append(cur)
    return "\n".join(" ".join(t for *_, t in sorted(l, key=lambda i: i[1])) for l in lines)


def text(img):
    """Full-image text."""
    if not available():
        return ""
    key = (img.shape, hashlib.sha1(img.tobytes()).digest())
    if key not in _seen:
        try:
            _seen[key] = _rapid_text(img)
        except Exception as e:
            print(f"worker-digitizer: OCR failed: {type(e).__name__}", file=sys.stderr)
            return ""
    return _seen[key]

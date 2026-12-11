"""Handwritten BIO-DATA form: page detection, ruled lines -> 16 fields, crops, recognition."""
import cv2
import numpy as np
from . import cleanup, recognizers, postprocess
from .config import FORM_ROWS, FIELD_BY_KEY

LABEL_FRACTION = 0.25   # values start right of the printed label + colon (fraction of page width)
LINE_FRACTION = 0.45    # a ruled line must span at least this much of the page width


def _ink(page):
    g = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    return cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 41, 12)


def level(page):
    """Rotate so the ruled lines are horizontal (phone shots are tilted)."""
    bw = _ink(page)
    w = page.shape[1]
    x0 = int(w * LABEL_FRACTION)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (int(w * 0.08), 1))
    horiz = cv2.morphologyEx(bw[:, x0:], cv2.MORPH_OPEN, k)
    segs = cv2.HoughLinesP(horiz, 1, np.pi / 720, 60, minLineLength=int(w * 0.25), maxLineGap=int(w * 0.03))
    if segs is None:
        return page
    angs = [np.degrees(np.arctan2(y2 - y1, x2 - x1)) for x1, y1, x2, y2 in segs[:, 0]]
    angs = [a for a in angs if abs(a) < 15]
    if not angs:
        return page
    a = float(np.median(angs))
    h, w = page.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    return cv2.warpAffine(page, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def find_lines(page, want=len(FORM_ROWS)):
    """Return (lines, ink). Each line is dict(y, slope) with y measured at the page's middle column.
    Picks the run of `want` evenly spaced lines; if none exists returns what it found
    (the caller checks the count and falls back to manual entry)."""
    bw = _ink(page)
    H, W = bw.shape
    x0 = int(W * LABEL_FRACTION)
    xm = (x0 + W) / 2
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (int(W * 0.06), 1))
    horiz = cv2.morphologyEx(bw[:, x0:], cv2.MORPH_OPEN, k)
    segs = cv2.HoughLinesP(horiz, 1, np.pi / 720, 50, minLineLength=int(W * 0.22), maxLineGap=int(W * 0.05))
    cand = []
    if segs is not None:
        for x1, y1, x2, y2 in segs[:, 0]:
            x1 += x0; x2 += x0
            if x2 == x1:
                continue
            a = (y2 - y1) / (x2 - x1)
            if abs(a) > 0.3:
                continue
            cand.append((y1 + a * (xm - x1), a, abs(x2 - x1)))
    cand.sort()
    merged = []
    for y, a, ln in cand:   # merge segments of the same ruled line
        if merged and abs(y - merged[-1]["y"]) < H * 0.012:
            m = merged[-1]
            tot = m["w"] + ln
            m["y"] = (m["y"] * m["w"] + y * ln) / tot
            m["slope"] = (m["slope"] * m["w"] + a * ln) / tot
            m["w"] = tot
        else:
            merged.append({"y": y, "slope": a, "w": ln})
    lines = [{"y": m["y"], "slope": m["slope"]} for m in merged]
    best = None
    for i in range(0, max(0, len(lines) - want) + 1):
        win = lines[i:i + want]
        if len(win) < want:
            break
        d = np.diff([l["y"] for l in win])
        score = d.std() / max(d.mean(), 1)
        if best is None or score < best[0]:
            best = (score, win)
    return (best[1] if best and best[0] < 0.2 else lines), bw


def crop_rows(page, lines, bw):
    """One crop per line: the band just above the ruled line, right of the label, following the
    slope of the line. The ruled line itself is removed."""
    H, W = bw.shape
    x0 = int(W * LABEL_FRACTION)
    xm = (x0 + W) / 2
    ys = [l["y"] for l in lines]
    spacing = float(np.median(np.diff(ys))) if len(ys) > 1 else H * 0.04
    bh = int(spacing * 1.1)
    cw = W - x0 - int(W * 0.015)   # leave out the page edge on the right
    u, v = np.meshgrid(np.arange(cw, dtype=np.float32), np.arange(bh, dtype=np.float32))
    crops = []
    for l in lines:
        mx = (x0 + u)
        my = l["y"] + l["slope"] * (mx - xm) - spacing * 1.0 + v
        raw = cv2.remap(page, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        g = cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY)
        b = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
        kk = cv2.getStructuringElement(cv2.MORPH_RECT, (int(W * 0.08), 1))
        line_mask = cv2.dilate(cv2.morphologyEx(b, cv2.MORPH_OPEN, kk), np.ones((3, 3), np.uint8))
        b = cv2.medianBlur(cv2.bitwise_and(b, cv2.bitwise_not(line_mask)), 3)
        out = 255 - b
        # grayscale version with the ruled line painted out: handwriting models read this better than binary
        plain = cv2.cvtColor(cv2.inpaint(raw, line_mask, 3, cv2.INPAINT_TELEA), cv2.COLOR_BGR2GRAY)
        plain = cv2.normalize(cv2.createCLAHE(2.0, (4, 4)).apply(plain), None, 0, 255, cv2.NORM_MINMAX)
        crops.append({"raw": raw, "clean": out, "plain": plain})
    return crops


def tight(clean, plain, min_ink=60):
    """Find the ink in a cleaned row and return the matching crop of the grayscale row.
    Returns None when the row is empty. Specks, the printed colon at the far left, and
    anything touching the top edge (the row above) are ignored."""
    ink = (clean < 128).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, 8)
    keep = np.zeros_like(ink)
    H = clean.shape[0]
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < 25 or y <= 1 or (x < 0.08 * clean.shape[1] and w < 0.2 * H and h < 0.5 * H):
            continue
        keep[lab == i] = 1
    if keep.sum() < min_ink:
        return None
    ys, xs = np.where(keep)
    pad = 10
    y0, y1 = max(0, ys.min() - pad), min(H, ys.max() + pad)
    x0, x1 = max(0, xs.min() - pad), min(clean.shape[1], xs.max() + pad)
    crop = plain[y0:y1, x0:x1]
    return cv2.copyMakeBorder(crop, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=255)


LOW_CONFIDENCE = 0.8   # shortcut: one untuned threshold for every engine; tune it from the Accuracy page


def extract(img, recognizer=None, progress=None):
    """Returns (candidates, crops_by_field, message). Never raises on bad images."""
    try:
        page = level(cleanup.detect_page(img))
        lines, bw = find_lines(page)
    except Exception as e:  # unreadable image: fall back to manual entry
        return [], {}, f"Could not read the form image ({type(e).__name__}). Enter the values manually."
    if len(lines) != len(FORM_ROWS):
        return [], {}, f"Layout not recognised (found {len(lines)} ruled lines, expected {len(FORM_ROWS)}). Enter manually."
    crops = crop_rows(page, lines, bw)
    rec = recognizer or recognizers.get()
    cands, by_field = [], {}
    for i, (key, c) in enumerate(zip(FORM_ROWS, crops)):
        by_field[key] = c
        if progress:
            progress(i + 1, len(FORM_ROWS))
        if rec is None:
            continue
        t = tight(c["clean"], c["plain"])
        c["tight"] = t
        if t is None:      # empty row: do not let the model invent text
            continue
        text, conf = rec.recognize(t)
        val, flags = postprocess.clean_field(FIELD_BY_KEY[key], text)
        if val:
            if conf < LOW_CONFIDENCE:   # puts the field under "Needs your attention" on the Review page
                flags = flags + ["hard to read, compare with the image"]
            cands.append({"field": key, "value": val, "source": "form", "source_document": "form",
                          "confidence": round(float(conf), 2), "via": rec.name, "flags": flags})
    msg = "" if rec else "No handwriting recognizer is installed. Crops are shown, type the values manually."
    return cands, by_field, msg

"""Read a photo of one worker's monthly attendance register page: one ruled row per day, with the date,
In, Out and a note ("Sunday", "Holiday", or a second shift such as "1930 To 05:00").

Handwriting is read imperfectly, so nothing here is saved: the result only pre-fills a table that a person
checks, and every row comes with its own strip of the photo. The month is the one chosen on screen; the rows
are placed by the day numbers that could be read, so one missed date does not shift the rest.
shortcut: assumes the page is photographed upright, the date column in the left part of the picture and
In, Out, note to its right (the layout of the registers it was written for)."""
import base64
import calendar
import re
from collections import Counter

from . import ocr

LOOKALIKES = str.maketrans("OocCQDlI|ZzSsBg", "000000111225589")
MIN_DATES = 8          # fewer dates than this and the rows cannot be placed
FAINT = 0.095          # share of dark pixels below which a cell is treated as empty (a dash or nothing)
SURE = 0.9             # below this score a time is marked for checking


def clean_time(text):
    """OCR text of one cell -> ('0820' or None, needs checking). Repairs the usual digit mix-ups."""
    d = re.sub(r"[^0-9]", "", (text or "").translate(LOOKALIKES))
    repaired = False
    if len(d) == 5:                       # "08:20" whose colon was read as a digit
        d, repaired = d[:2] + d[3:], True
    if len(d) == 3:
        d, repaired = "0" + d, True
    if len(d) != 4:
        return None, True
    h, m = list(d[:2]), list(d[2:])
    if m[0] in "89":                      # a handwritten 2 is often read as 8 or 9
        m[0], repaired = "2", True
    if m[1] not in "05":                  # these registers are written to the nearest five minutes
        m[1], repaired = ("5" if m[1] in "69" else "0"), True
    if int("".join(h)) > 23:
        h[0], repaired = "0", True
    value = "".join(h + m)
    ok = int(value[:2]) < 24 and int(value[2:]) < 60
    return (value if ok else None), repaired or not ok


def second_shift(note):
    """'1930 To 05:00 (N)' -> ('1930', '0500'), else None."""
    # a handwritten "To" comes out as To, T0, 70 or 90; a colon sometimes as a 1 (20120 = 20:20)
    m = re.search(r"(\d{1,2}[:.]?\d{2,3}?)\s*[Tt79]\s*[Oo0]\s*(\d{1,2}[:.]?\d{2,3})", note or "")
    if not m:
        return None
    a, b = (clean_time(x)[0] for x in m.groups())
    return (a, b) if a and b else None


def row_numbers(dates, days):
    """dates: [(y, text)] of the date boxes, top to bottom. Returns each one's 0-based day, anchored on the
    day digits that could be read (most of them agree even when a few are misread)."""
    gaps = sorted(b[0] - a[0] for a, b in zip(dates, dates[1:]))
    pitch = gaps[(len(gaps) - 1) // 2]   # the lower middle: a missed date only ever makes a gap bigger
    index = [0]
    for a, b in zip(dates, dates[1:]):
        index.append(index[-1] + max(1, round((b[0] - a[0]) / pitch)))
    votes = Counter()
    for (_, text), i in zip(dates, index):
        m = re.match(r"\W*(\d{2})", text)
        if m and 1 <= int(m.group(1)) <= days:
            votes[int(m.group(1)) - 1 - i] += 1
    offset = votes.most_common(1)[0][0] if votes else 0
    return [i + offset for i in index]


def _uri(img, width=None):
    import cv2
    if width and img.shape[1] > width:
        img = cv2.resize(img, None, fx=width / img.shape[1], fy=width / img.shape[1], interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 65])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode() if ok else ""


def read(img, year, month):
    """img: BGR array. Returns {days: {n: {in, out, in2, out2, check[], holiday, image}}, header, warning}
    or None when the date column cannot be found."""
    import cv2
    import numpy as np
    if not ocr.available():
        return None
    engine = ocr._rapid()
    res = engine(img, use_det=True, use_cls=True, use_rec=True)
    if res.boxes is None or not res.txts:
        return None
    H, W = img.shape[:2]
    boxes = [{"x": float(b[:, 0].mean()), "y": float(b[:, 1].mean()), "w": float(b[1, 0] - b[0, 0]),
              "slope": float((b[1, 1] - b[0, 1]) / max(1.0, b[1, 0] - b[0, 0])), "text": t}
             for b, t in zip(res.boxes, res.txts)]

    days = calendar.monthrange(year, month)[1]
    dates = sorted((b for b in boxes if b["x"] < W * 0.4 and len(re.sub(r"\D", "", b["text"])) >= 4
                    and re.match(r"\W*[0-3]", b["text"])), key=lambda b: b["y"])
    if dates:   # keep one column: the dates line up under each other
        middle = float(np.median([b["x"] for b in dates]))
        dates = [b for b in dates if abs(b["x"] - middle) < W * 0.1]
    if len(dates) < MIN_DATES:
        return None
    index = row_numbers([(b["y"], b["text"]) for b in dates], days)

    # how the lines tilt down the page (they are not parallel on a curved page)
    wide = [b for b in boxes if b["w"] > W * 0.06] or dates
    k, c = np.polyfit([b["y"] for b in wide], [b["slope"] for b in wide], 1) if len(wide) > 1 else (0.0, 0.0)
    fy = np.polyfit(index, [b["y"] for b in dates], 3)
    fx = np.polyfit(index, [b["x"] for b in dates], 1)
    ys, xs = np.polyval(fy, range(days)), np.polyval(fx, range(days))
    pitch = float(np.median(np.abs(np.diff(ys))))

    def nearest_row(b):
        predicted = ys + (k * b["y"] + c) * (b["x"] - xs)
        i = int(np.argmin(np.abs(predicted - b["y"])))
        return (i, b["x"] - xs[i]) if abs(predicted[i] - b["y"]) < pitch * 0.7 else (None, 0)

    # where the In and Out columns are, measured from the date column
    offsets = []
    for b in boxes:
        i, dx = nearest_row(b)
        if i is not None and W * 0.08 < dx < W * 0.42 and len(re.sub(r"\D", "", b["text"])) in (3, 4):
            offsets.append(dx)
    if len(offsets) < 4:
        return None
    offsets = np.array(offsets)
    col_in, col_out = np.percentile(offsets, 25), np.percentile(offsets, 75)
    for _ in range(10):
        near_in = np.abs(offsets - col_in) < np.abs(offsets - col_out)
        if near_in.all() or not near_in.any():
            return None
        col_in, col_out = np.median(offsets[near_in]), np.median(offsets[~near_in])
    gap = float(col_out - col_in)

    def scanned(i, column):
        """What the whole-page scan read in that cell, as a second opinion."""
        found = []
        for b in boxes:
            j, dx = nearest_row(b)
            if j == i and abs(dx - column) < gap * 0.45:
                found.append(clean_time(b["text"])[0])
        return found[0] if len(found) == 1 else None

    notes = {}
    for b in sorted(boxes, key=lambda b: b["x"]):
        i, dx = nearest_row(b)
        if i is not None and dx > col_out + gap * 0.6:
            notes[i] = notes.get(i, "") + " " + b["text"]

    def strip(i, left, right, height):
        """A straightened piece of row i between two distances from the date column."""
        slope = float(k * ys[i] + c)
        centre = (left + right) / 2
        x, y = float(xs[i] + centre), float(ys[i] + slope * centre)
        m = cv2.getRotationMatrix2D((x, y), float(np.degrees(np.arctan(slope))), 1.0)
        width = int(right - left)
        m[0, 2] += width / 2 - x
        m[1, 2] += height / 2 - y - pitch * 0.04
        return cv2.warpAffine(img, m, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

    out = {}
    for i in range(days):
        note = notes.get(i, "")
        row = {"in": "", "out": "", "in2": "", "out2": "", "check": [], "holiday": "holi" in note.lower()}
        for key, column in (("in", col_in), ("out", col_out)):
            cell = strip(i, column - gap * 0.48, column + gap * 0.48, int(pitch * 1.05))
            gray = cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY)
            ink = (gray < np.median(gray) - 45).mean()
            if ink < FAINT:
                if ink > FAINT * 0.6:   # probably a dash, but maybe faint writing
                    row["check"].append(key)
                continue
            found = engine(cv2.resize(cell, None, fx=2, fy=2), use_det=False, use_cls=False, use_rec=True)
            text = found.txts[0] if found.txts else ""
            value, repaired = clean_time(text) if len(re.sub(r"\D", "", text)) >= 2 else (None, True)
            other = scanned(i, column)
            row[key] = value or other or ""
            # doubtful when repaired, unsure, or the two reads do not agree
            if repaired or value is None or float(found.scores[0]) < SURE or (other and other != value):
                row["check"].append(key)
        for key, other in (("in", "out"), ("out", "in")):   # one time without the other: something was missed
            if not row[key] and row[other] and key not in row["check"]:
                row["check"].append(key)
        extra = second_shift(note)
        if extra:
            row["in2"], row["out2"] = extra
            row["check"] += ["in2", "out2"]
        left = -W * 0.08
        row["image"] = _uri(strip(i, left, min(W - xs[i], col_out + gap * 4.2), int(pitch * 1.3)), 680)
        out[i + 1] = row

    # the top of the page carries the worker's name: show it, so the person can confirm it is the right page
    top = int(max(0, ys[0] - pitch * 4.8))
    header = img[top:int(max(top + 20, ys[0] - pitch * 0.3)), :]

    seen = Counter()
    for b in dates:
        d = re.sub(r"\D", "", b["text"])
        if len(d) in (6, 8):   # dd mm yy, with the slashes sometimes read as ones
            seen[int(d[2:4] if len(d) == 6 else d[3:5])] += 1
    warning = ""
    if seen:
        found, n = seen.most_common(1)[0]
        if found != month and 1 <= found <= 12 and n > len(dates) * 0.5:
            warning = (f"The dates on this page look like {calendar.month_name[found]}, but the month chosen is "
                       f"{calendar.month_name[month]}. Check before saving.")
    return {"days": out, "header": _uri(header, 700), "warning": warning}

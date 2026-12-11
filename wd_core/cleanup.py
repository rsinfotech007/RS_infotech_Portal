"""Image loading and cleanup: page/card detection, perspective fix, contrast."""
import cv2
import numpy as np


def load(path):
    """Read an image; returns None (never raises) if unreadable."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def resize_max(img, side=1800):
    h, w = img.shape[:2]
    s = side / max(h, w)
    return cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img


def order_points(pts):
    pts = np.array(pts, dtype="float32")
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], dtype="float32")


def warp(img, quad):
    q = order_points(quad)
    w = int(max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2])))
    h = int(max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2])))
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype="float32")
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(q, dst), (w, h))


def find_rects(img, min_area_frac=0.08, max_n=2):
    """Find big 4-corner shapes (a page, or a card). Returns list of quads, largest first."""
    small = resize_max(img, 800)
    s = small.shape[1] / img.shape[1]
    g = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(g, 40, 140), np.ones((3, 3), np.uint8), iterations=2)
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    area_min = min_area_frac * small.shape[0] * small.shape[1]
    quads = []
    for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:12]:
        if cv2.contourArea(c) < area_min:
            continue
        ap = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(ap) == 4 and cv2.isContourConvex(ap):
            q = ap.reshape(4, 2) / s
            if not any(np.linalg.norm(q.mean(0) - o.mean(0)) < 0.2 * max(img.shape[:2]) for o in quads):
                quads.append(q)
        if len(quads) >= max_n:
            break
    return quads


def detect_page(img):
    """Perspective-correct the biggest page. Falls back to the original image."""
    quads = find_rects(img, 0.25, 1)
    return warp(img, quads[0]) if quads else img


def split_cards(img):
    """Find card-sized blobs on a page (a photocopy sheet, or a card on a table).
    Returns a list of card crops ordered top to bottom; [img] if nothing card-like is found."""
    page = img
    small = resize_max(page, 900)
    s = small.shape[1] / page.shape[1]
    g = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (7, 7), 0)
    # 1) paper = the biggest bright region; ignore the table around it
    t = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    t = cv2.morphologyEx(t, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
    pc, _ = cv2.findContours(t, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    paper = np.zeros_like(g)
    if pc:
        cv2.drawContours(paper, [max(pc, key=cv2.contourArea)], -1, 255, -1)
    inner = cv2.erode(paper, np.ones((25, 25), np.uint8))
    level = np.median(g[inner > 0]) if inner.any() else 200
    # 2) inside the paper, anything darker than the paper is a card; find stacked horizontal bands
    dark = ((g < level * 0.9) & (inner > 0)).astype(np.uint8) * 255
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    H, W = g.shape
    rows = dark.sum(1) / 255 > 0.05 * W
    bands, start = [], None
    for y in range(H + 1):
        on = y < H and rows[y]
        if on and start is None:
            start = y
        if not on and start is not None:
            if bands and start - bands[-1][1] < 0.04 * H:
                bands[-1] = (bands[-1][0], y)
            else:
                bands.append((start, y))
            start = None
    boxes = []
    for y0, y1 in bands:
        cols = np.where(dark[y0:y1].sum(0) / 255 > 0.05 * (y1 - y0))[0]
        if len(cols) == 0:
            continue
        x0, x1 = cols.min(), cols.max()
        w, h = x1 - x0, y1 - y0
        if w * h > 0.04 * W * H and 1.15 < w / h < 2.6 and w > 0.3 * W:
            boxes.append((w * h, y0, x0, w, h))
    boxes = sorted(sorted(boxes, reverse=True)[:2], key=lambda b: b[1])
    if not boxes:
        return [img]
    out = []
    for _, y, x, w, h in boxes:
        m = int(0.03 * w)
        out.append(page[max(0, int((y - m) / s)):int((y + h + m) / s), max(0, int((x - m) / s)):int((x + w + m) / s)])
    return out


def enhance(img):
    """Contrast (CLAHE) on the lightness channel; mild glare handling."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)


def deskew(img):
    g = cv2.bitwise_not(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    pts = cv2.findNonZero(bw)
    if pts is None:
        return img
    ang = cv2.minAreaRect(pts)[-1]
    ang = ang - 90 if ang > 45 else ang
    if abs(ang) < 0.3 or abs(ang) > 15:
        return img
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

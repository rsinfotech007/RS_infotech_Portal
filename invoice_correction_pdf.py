"""Remove the L_IC line from a Lasernet tax invoice and correct the total and the amount in words.

Standard library only. The invoice's own embedded fonts are reused, so it looks the same and stays PDF/A.
Anything unexpected raises Refuse: a tax invoice is changed only when its own numbers and words check out."""
import re
import zlib
from decimal import Decimal

LIC = re.compile(r"L_IC_\d+")
AMOUNT = re.compile(r"-?\d[\d,]*\.\d\d-?")
WORDS = re.compile(r"^(?P<head>.*?\*\*\*\s*)(?P<words>.+?)\s+and\s+(?P<cents>\d\d)/100\s*$")
SHOW = re.compile(r"\[[^\]]*\]\s*TJ|<[0-9A-Fa-f]*>\s*Tj")
PART = re.compile(r"(?<![\w/])([qQ])(?![\w])|/([\w+.-]+)\s+([\d.]+)\s+Tf|\bBT\b.*?\bET\b", re.S)
TOKEN = re.compile(r"/([\w+.-]+)\s+([\d.]+)\s+Tf|(-?[\d.]+)\s+(-?[\d.]+)\s+Td|(" + SHOW.pattern + ")")
UNSUPPORTED = "This PDF was not made the way this tool expects. Please upload the original invoice as downloaded from the system."


class Refuse(Exception):
    """A plain-English reason shown to the person. Nothing was changed."""


# ---- reading the file --------------------------------------------------------------
def value(d, key):
    """The raw value of /key in a PDF dictionary: a <<dict>>, [array], reference or single token."""
    m = re.search(rb"/" + key + rb"(?![\w.#-])\s*", d)
    if not m:
        return None
    rest = d[m.end():]
    for start, end in ((b"<<", b">>"), (b"[", b"]")):
        if rest.startswith(start):
            depth = 0
            for t in re.finditer(re.escape(start) + b"|" + re.escape(end), rest):
                depth += 1 if t.group() == start else -1
                if not depth:
                    return rest[:t.end()]
    r = re.match(rb"\d+\s+\d+\s+R\b|/?[^\s/<>\[\]()]+", rest)
    return r.group() if r else None


class Pdf:
    def __init__(self, data):
        if not data.startswith(b"%PDF-"):
            raise Refuse("That file is not a PDF.")
        ends = re.findall(rb"startxref\s+(\d+)\s+%%EOF", data)
        if len(ends) != 1 or not data[int(ends[0]):].startswith(b"xref"):
            raise Refuse(UNSUPPORTED)
        start = int(ends[0])
        t = data.index(b"trailer", start)
        self.trailer = data[t + 7:data.index(b"startxref", t)].strip()
        if b"/Encrypt" in self.trailer:
            raise Refuse("This PDF is password protected. Please upload an unprotected copy.")
        if b"/ByteRange" in data:
            raise Refuse("This PDF is digitally signed. Changing it would break the signature, so it was left alone.")
        if b"/Prev" in self.trailer:
            raise Refuse(UNSUPPORTED)
        table, offsets, i = data[start + 4:t].split(), {}, 0
        while i < len(table):
            first, count = int(table[i]), int(table[i + 1])
            i += 2
            for n in range(first, first + count):
                if table[i + 2] == b"n":
                    offsets[n] = int(table[i])
                i += 3
        order = sorted(offsets.items(), key=lambda kv: kv[1])
        if not order:
            raise Refuse(UNSUPPORTED)
        self.header = data[:order[0][1]]
        self.objs = {n: data[off:(order[k + 1][1] if k + 1 < len(order) else start)] for k, (n, off) in enumerate(order)}

    def get(self, v):
        """Follow a reference."""
        m = re.fullmatch(rb"(\d+)\s+\d+\s+R", v or b"")
        if not m:
            return v or b""
        obj = self.objs.get(int(m.group(1)), b"")
        return re.sub(rb"^\s*\d+\s+\d+\s+obj\s*|\s*endobj\s*$", b"", obj)

    def stream(self, ref):
        obj = self.get(ref)
        m = re.search(rb"stream\r?\n", obj)
        if not m:
            raise Refuse(UNSUPPORTED)
        head, body = obj[:m.start()], obj[m.end():obj.rindex(b"endstream")]
        kind = value(head, b"Filter")
        if kind is None:
            return body
        if kind.strip(b"[] ") != b"/FlateDecode":
            raise Refuse(UNSUPPORTED)
        out = zlib.decompressobj().decompress(body, 20_000_000)  # a tiny upload must not unpack into gigabytes
        if len(out) >= 20_000_000:
            raise Refuse("This PDF is far bigger inside than an invoice should be.")
        return out

    def pages(self, ref=None, fonts=b"", seen=None):
        """Yield (content stream references, {font name: font reference}) for every page."""
        seen = set() if seen is None else seen
        if ref is None:
            ref = value(self.get(value(self.trailer, b"Root")), b"Pages")
        if ref in seen:
            return
        seen.add(ref)
        d = self.get(ref)
        res = self.get(value(d, b"Resources"))
        fonts = self.get(value(res, b"Font")) or fonts
        kids = value(d, b"Kids")
        if kids:
            for kid in re.findall(rb"\d+\s+\d+\s+R", self.get(kids)):
                yield from self.pages(kid, fonts, seen)
            return
        refs = value(d, b"Contents") or b""
        if not refs.startswith(b"["):
            target = self.get(refs)
            refs = target if target.lstrip().startswith(b"[") else refs
        yield re.findall(rb"\d+\s+\d+\s+R", refs), dict(re.findall(rb"/([\w+.-]+)\s+(\d+\s+\d+\s+R)", fonts))


class Font:
    def __init__(self, pdf, ref):
        d = pdf.get(ref)
        kids, tu = value(d, b"DescendantFonts"), value(d, b"ToUnicode")
        if not kids or not tu:
            raise Refuse(UNSUPPORTED)
        kid = pdf.get(re.search(rb"\d+\s+\d+\s+R", pdf.get(kids)).group())
        self.bold = b"Bold" in (value(d, b"BaseFont") or b"")
        self.dw = float(pdf.get(value(kid, b"DW")) or 1000)
        self.widths = {}
        toks = re.findall(rb"\[|\]|-?[\d.]+", pdf.get(value(kid, b"W"))[1:-1])
        i = 0
        while i < len(toks):
            first = int(float(toks[i]))
            if toks[i + 1] == b"[":
                j = toks.index(b"]", i + 2)
                self.widths.update((first + k, float(w)) for k, w in enumerate(toks[i + 2:j]))
                i = j + 1
            else:
                self.widths.update((c, float(toks[i + 2])) for c in range(first, int(float(toks[i + 1])) + 1))
                i += 3
        cmap = pdf.stream(tu).decode("latin1")
        self.chars = {}
        uni = lambda h: bytes.fromhex(h).decode("utf-16-be", "replace")
        for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
            for a, b in re.findall(r"<(\w+)>\s*<(\w+)>", block):
                self.chars[int(a, 16)] = uni(b)
        for block in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
            for a, b, c, arr in re.findall(r"<(\w+)>\s*<(\w+)>\s*(?:<(\w+)>|\[([^\]]*)\])", block):
                lo, hi = int(a, 16), min(int(b, 16), 0xFFFF)
                if c:
                    self.chars.update((k, chr(int(c, 16) + k - lo)) for k in range(lo, hi + 1))
                else:
                    self.chars.update((lo + k, uni(h)) for k, h in enumerate(re.findall(r"<(\w+)>", arr)))
        self.glyphs = {}
        for gid, ch in self.chars.items():
            self.glyphs.setdefault(ch, gid)

    def text(self, hexes):
        return "".join(self.chars.get(int(h[j:j + 4], 16), "?") for h in hexes for j in range(0, len(h), 4))

    def width(self, gids, size):
        return sum(self.widths.get(g, self.dw) for g in gids) / 1000 * size

    def has(self, s):
        return all(c in self.glyphs for c in s)


class Item:
    """One BT ... ET block holding one piece of text."""

    def __init__(self, stream, m, fonts, current):
        self.stream, self.span, self.block = stream, m.span(), m.group()
        x = y = 0.0
        self.name, self.size = current  # a font set in an earlier block stays in force
        shows, drawn = [], current
        for t in TOKEN.finditer(self.block):
            if t.group(1):
                self.name, self.size = t.group(1), float(t.group(2))
            elif t.group(3):
                x, y = x + float(t.group(3)), y + float(t.group(4))
            else:
                shows.append(t.group(5))
                drawn = (self.name, self.size)
        self.after = (self.name, self.size)
        self.name, self.size = drawn  # the font the text is actually drawn with
        self.x, self.y, self.show = x, y, shows[0] if len(shows) == 1 else None
        self.text, self.right, self.font = "", x, fonts.get(self.name)
        if self.show and self.font:
            hexes = re.findall(r"<([0-9A-Fa-f]*)>", self.show)
            self.text = self.font.text(hexes)
            gids = [int(h[j:j + 4], 16) for h in hexes for j in range(0, len(h), 4)]
            # numbers between the glyph strings pull text left (PDF units of 1/1000 em)
            kern = sum(float(k) for k in re.findall(r"-?\d*\.?\d+", re.sub(r"<[0-9A-Fa-f]*>", " ", self.show)))
            self.right = x + self.font.width(gids, self.size) - kern / 1000 * self.size


# ---- amounts and words -------------------------------------------------------------
def read_items(stream, content, fonts):
    """Every text block, each knowing the font in force (q/Q save and restore it)."""
    items, current, saved = [], (None, None), []
    for m in PART.finditer(content):
        if m.group(1) == "q":
            saved.append(current)
        elif m.group(1) == "Q":
            current = saved.pop() if saved else (None, None)
        elif m.group(2):
            current = (m.group(2), float(m.group(3)))
        else:
            items.append(Item(stream, m, fonts, current))
            current = items[-1].after
    return items


def money(s):
    s = s.strip()
    n = Decimal(s.strip("-").replace(",", ""))
    return -n if s.startswith("-") or s.endswith("-") else n


def grouped(n, old, indian):
    """Format like the invoice's old total did."""
    whole, cents = f"{n:.2f}".split(".")
    if "," not in old and abs(money(old)) >= 1000:
        return f"{whole}.{cents}"
    if re.search(r"\d{3},\d{3}", old):
        indian = False
    elif re.search(r"\d,\d\d,\d{3}", old):
        indian = True
    if not indian or len(whole) <= 3:
        return f"{int(whole):,}.{cents}"
    head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", whole[:-3])
    return f"{head},{whole[-3:]}.{cents}"


ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen "
        "Sixteen Seventeen Eighteen Nineteen").split()
TENS = "- - Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def in_words(n, indian, hyphen=" ", use_and=False):
    if not n:
        return "Zero"
    scales = ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (10 ** 3, "Thousand")) if indian else ((10 ** 9, "Billion"), (10 ** 6, "Million"), (10 ** 3, "Thousand"))
    parts = []
    for size, name in scales:
        q, n = divmod(n, size)
        if q:
            parts += [in_words(q, indian, hyphen, use_and), name]
    if n >= 100:
        parts += [ONES[n // 100], "Hundred"]
        n %= 100
        if use_and and n:
            parts.append("and")
    if n:
        parts.append(ONES[n] if n < 20 else TENS[n // 10] + (hyphen + ONES[n % 10] if n % 10 else ""))
    return " ".join(parts)


def word_style(old_words, old_total, inr):
    """Work out how this invoice spells numbers from its own old total (Lakh or Million, hyphens, 'and')."""
    for indian in (inr, not inr):
        for hyphen in (" ", "-"):
            for use_and in (False, True):
                if in_words(int(abs(old_total)), indian, hyphen, use_and) == " ".join(old_words.split()):
                    return indian, hyphen, use_and
    raise Refuse("The amount in words on this invoice does not match its total, so nothing was changed. Please check the invoice.")


# ---- the correction ----------------------------------------------------------------
def _amount_on_row(items, label):
    row = [i for i in items if abs(i.y - label.y) < 1 and i.x > label.x and AMOUNT.fullmatch(i.text.strip())]
    return max(row, key=lambda i: i.x) if row else None


def _font_for(item, fonts, text):
    """The item's own font, or another font of the page when a letter is missing from it."""
    if item.font.has(text):
        return item.name, item.font
    spare = sorted((f.bold, n) for n, f in fonts.items() if f.has(text))
    if not spare:
        raise Refuse("This invoice's fonts do not contain the letters needed for the new amount.")
    return spare[0][1], fonts[spare[0][1]]


def _width(item, fonts, text):
    font = _font_for(item, fonts, text)[1]
    return font.width([font.glyphs[c] for c in text], item.size)


def _set_text(item, fonts, text, x, y):
    """The item's block with new text at (x, y)."""
    name, font = _font_for(item, fonts, text)
    on = off = ""
    if item.font.bold and not font.bold:  # imitate bold by outlining the regular letters
        on, off = f"{item.size * .028:.3f} w 2 Tr\r\n", "\r\n0 w 0 Tr"
    hexes = "".join(f"{font.glyphs[c]:04X}" for c in text)
    new = f"{x - item.x:.3f} {y - item.y:.3f} Td\r\n/{name} {item.size:g} Tf\r\n{on}[<{hexes}>] TJ{off}\r\n/{item.name} {item.size:g} Tf"  # put the font back
    return item.block.replace(item.show, new, 1)


def correct(data):
    """-> (new PDF bytes, what changed). Raises Refuse, never returns a half-corrected file."""
    try:
        return _correct(data)
    except Refuse:
        raise
    except Exception:  # a damaged or unusual file
        raise Refuse(UNSUPPORTED)


def _correct(data):
    pdf = Pdf(data)
    found, streams, cache = [], {}, {}
    for refs, font_refs in pdf.pages():
        fonts = {}
        for name, ref in font_refs.items():
            if ref not in cache:
                try:
                    cache[ref] = Font(pdf, ref)
                except Refuse:
                    cache[ref] = None  # a font this tool cannot read is only a problem if the totals use it
            if cache[ref]:
                fonts[name.decode()] = cache[ref]
        items = []
        for ref in refs:
            n = int(ref.split()[0])
            if n not in streams:
                streams[n] = pdf.stream(ref).decode("latin1")
            items += read_items(n, streams[n], fonts)
        if any(LIC.fullmatch(i.text.strip()) for i in items):
            found.append((items, fonts))
    if not found:
        raise Refuse("There is no L_IC line in this invoice, so there is nothing to remove. It may already be corrected.")
    if len(found) > 1:
        raise Refuse("There are L_IC lines on more than one page. Please correct this invoice by hand.")
    items, fonts = found[0]

    labels = sorted((i for i in items if LIC.fullmatch(i.text.strip())), key=lambda i: -i.y)
    lic = [_amount_on_row(items, i) for i in labels]
    total_label = next((i for i in items if i.text.strip() == "Total gross amount" and i.y < labels[-1].y), None)
    net_label = next((i for i in items if i.text.strip() == "Net value of goods" and i.y > labels[0].y), None)
    total = total_label and _amount_on_row(items, total_label)
    net = net_label and _amount_on_row(items, net_label)
    if not all(lic) or not total or not net:
        raise Refuse("The totals (Net value of goods, L_IC, Total gross amount) were not found together on one page.")

    others = {}  # tax and charge rows that stay: IGST, or CGST + SGST, freight, rounding...
    for i in items:
        row = round(i.y, 1)
        if total.y + 1 < i.y < net.y - 1 and i.x >= net_label.x and AMOUNT.fullmatch(i.text.strip()) \
                and not any(abs(i.y - lbl.y) < 1 for lbl in labels):
            if row not in others or i.x > others[row].x:
                others[row] = i
    old_total = money(total.text)
    new_total = old_total - sum(money(a.text) for a in lic)
    expected = money(net.text) + sum(money(i.text) for i in others.values())
    if new_total != expected:
        raise Refuse(f"The numbers do not add up: without the L_IC line the total would be {new_total:.2f}, but the other lines make "
                     f"{expected:.2f}. Nothing was changed.")

    first = next((i for i in sorted(items, key=lambda i: -i.y) if i.y < total.y - 1 and "***" in i.text), None)
    if not first:
        raise Refuse("The amount in words was not found below the total.")
    lines = [first]
    while not lines[-1].text.rstrip().endswith("/100"):  # long amounts continue on the next line
        below = [i for i in items if abs(i.x - first.x) < 1 and 1 < lines[-1].y - i.y < 15]
        if not below:
            break
        lines.append(below[0])
    old = WORDS.match(" ".join(i.text.strip() for i in lines))
    if not old:
        raise Refuse("The amount in words is written in a way this tool does not recognise.")
    inr = "INR" in old["head"] or any(i.text.strip() == "INR" for i in items)
    indian, hyphen, use_and = word_style(old["words"], old_total, inr)
    cents = int(abs(new_total) * 100) % 100
    head = first.text[:first.text.index("***") + 3]  # keep the spacing before and after *** as printed
    rest = first.text[len(head):]
    gap = rest[:len(rest) - len(rest.lstrip())]
    sentence = f"{head}{gap}{in_words(int(abs(new_total)), indian, hyphen, use_and)} and {cents:02d}/100"

    edits = {}  # (stream, span) -> new block text

    def put(item, new):
        edits[(item.stream, item.span)] = new

    def drop(item):  # remove the text but keep any font setting that later blocks rely on
        put(item, "\r\n".join(f"/{m.group(1)} {m.group(2)} Tf" for m in TOKEN.finditer(item.block) if m.group(1)))

    # close the gap: everything from below the removed line down to the words moves up one row per removed line
    heights = [(lbl.y, lbl.y - max(i.y for i in items if i.y < lbl.y - 1)) for lbl in labels]

    def lift(y):
        return y + sum(h for row_y, h in heights if row_y > y + 1)

    for i in items:
        if any(abs(i.y - lbl.y) < 1 and i.x >= lbl.x - 1 for lbl in labels):
            drop(i)
        elif i.show and lines[-1].y - 1 <= i.y < labels[0].y - 1:
            put(i, i.block.replace(i.show, f"0 {lift(i.y) - i.y:.3f} Td\r\n{i.show}", 1))

    total_text = grouped(new_total, total.text.strip(), inr)
    put(total, _set_text(total, fonts, total_text, total.right - _width(total, fonts, total_text), lift(total.y)))

    wrapped, line = [], ""
    for word in re.split(r"(?<= )(?! )", sentence):
        if line and _width(first, fonts, (line + word).rstrip()) > total.right - first.x:
            wrapped.append(line.rstrip())
            line = ""
        line += word
    wrapped.append(line.rstrip())
    put(first, "\r\n".join(_set_text(first, fonts, text, first.x, lift(first.y) - 11.9 * k) for k, text in enumerate(wrapped)))
    for extra in lines[1:]:
        drop(extra)

    changed = {}
    for (n, span), new in edits.items():
        changed.setdefault(n, []).append((span, new))
    for n, parts in changed.items():
        content = streams[n]
        for (a, b), new in sorted(parts, reverse=True):
            content = content[:a] + new + content[b:]
        packed = zlib.compress(content.encode("latin1"), 9)
        pdf.objs[n] = b"%d 0 obj\r\n<</Filter/FlateDecode/Length %d>>\r\nstream\r\n%s\r\nendstream\r\nendobj\r\n" % (n, len(packed), packed)

    return _write(pdf), {"removed": [f"{lbl.text.strip()} {a.text.strip()}" for lbl, a in zip(labels, lic)],
                         "old_total": total.text.strip(), "new_total": total_text, "words": sentence}


def _write(pdf):
    """A clean new file: the removed line is not left behind in an earlier revision."""
    out, offsets = bytearray(pdf.header), {}
    for n, body in pdf.objs.items():
        offsets[n] = len(out)
        out += body if body.endswith((b"\n", b"\r")) else body + b"\r\n"
    start, size = len(out), max(offsets) + 1
    out += b"xref\r\n0 %d\r\n" % size
    for n in range(size):
        out += b"%010d 00000 n\r\n" % offsets[n] if n in offsets else b"0000000000 65535 f\r\n"
    out += b"trailer\r\n%s\r\nstartxref\r\n%d\r\n%%%%EOF\r\n" % (pdf.trailer, start)
    return bytes(out)

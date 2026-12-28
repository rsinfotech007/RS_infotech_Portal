"""Salary sheets and Excel files: read the client's attendance sheet, work out pay with the same formulas their
own salary sheet uses, and write it back as .xlsx. openpyxl is imported only when a file is read or written."""
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

MAX_ROWS = 2000
MAX_UNPACKED = 30 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def round_half_up(value):
    """Excel's ROUND(x, 0): halves go up (Python's round() sends them to the even number)."""
    return int(Decimal(value).quantize(Decimal(1), ROUND_HALF_UP))


def norm(text):
    """Names as compared between the sheet and saved workers: capitals, single spaces, no punctuation."""
    return " ".join(re.sub(r"[^\w\s]|_", " ", str(text or "").upper()).split())


# ---------- reading the attendance sheet ----------
# The company's attendance sheet, and also its finished salary sheet (which carries the worker details and ADV)
HEADINGS = {"name": ("NAME OF EMPLOYEES", "NAME OF EMPLOYEE", "EMPLOYEE NAME", "NAME"),
            "father": ("FATHER NAME", "FATHER S NAME"), "department": ("DEPARTMENT",), "designation": ("DESIGNATION",),
            "basic": ("BASIC SALARY", "BASIC"), "days": ("DAY", "DAYS"), "ot": ("OT", "OT HOURS"),
            "unit": ("LOCATION", "UNIT"), "hra": ("HRA",), "conv": ("CONV", "CON", "CONVEYANCE"), "adv": ("ADV", "ADVANCE"),
            "esic_no": ("ESINUMBER", "ESI NUMBER", "ESIC NUMBER", "ESIC NO", "ESI NO"), "joining_date": ("DOJ",),
            "mobile": ("MOB", "MOBILE"), "account_no": ("ACCOUNT NO", "ACCOUNT NUMBER"), "ifsc": ("IFSC CODE", "IFSC"),
            "sign": ("SING", "SIGN")}
DETAILS = ("esic_no", "joining_date", "mobile", "account_no", "ifsc")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
MONTH_WORD = re.compile(r"(?<![A-Z])(JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUNE?|JULY?|AUG(?:UST)?|"
                        r"SEP(?:T|TEMBER)?|OCT(?:OBER)?|NOV(?:EMBER)?|DEC(?:EMBER)?)(?![A-Z])[\s.,_'\-]*(\d{4}|\d{2})?(?!\d)")


def find_month(texts):
    """'SALARY SHEET FOR THE MONTH OF NOVEMBER-26' or 'X OCT -2026.xlsx' -> '2026-11' / '2026-10', else None.
    texts are tried in order: the sheet's own heading lines first, then the file name."""
    for text in texts:
        upper = str(text or "").upper()
        for found in MONTH_WORD.finditer(upper):
            year = found[2]
            if not year:
                other = re.search(r"(?<!\d)20\d\d(?!\d)", upper)
                year = other[0] if other else None
            if year:
                return f"{int(year) % 100 + 2000}-{MONTHS.index(found[1][:3]) + 1:02d}"
    return None


def _text(value):
    """A cell as text: 1111111111.0 reads '1111111111', a date reads DD/MM/YYYY."""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()[:120]


def _number(value):
    if value is None or str(value).strip() == "":
        return 0.0
    try:
        found = float(str(value).replace(",", "").strip())
    except ValueError:
        return None
    return found if 0 <= found < 10_000_000 else None


def read_input(data, filename=""):
    """.xlsx bytes -> {title, client, address, month, has_adv, rows, problems}. Only what was typed is taken; the
    sheet's own sums are ignored. A row with a problem is still returned (with zeros), so no worker disappears.
    A tab called ACTUAL is used when there is one, otherwise the first tab with the headings."""
    from openpyxl import load_workbook
    try:
        if sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(data)).infolist()) > MAX_UNPACKED:
            raise ValueError("That Excel file is too big.")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except ValueError:
        raise
    except Exception:
        raise ValueError("That file could not be opened. Choose an Excel file ending in .xlsx.")
    try:
        ordered = sorted(book.worksheets, key=lambda s: s.title.strip().upper() != "ACTUAL")
        for at, sheet in enumerate(ordered):
            found = _read_sheet(sheet, filename)
            if found:
                others = [s.title.strip() for s in ordered[at + 1:] if _has_headings(s)]
                if others:
                    found["problems"].insert(0, f"Only the tab '{sheet.title.strip()}' was read, not: {', '.join(others)}.")
                return found
    finally:
        book.close()
    raise ValueError("No sheet has the headings NAME, BASIC SALARY and DAY.")


def _columns_of(values):
    """{key: position} when this row is the heading row, else None."""
    heads = [norm(v) for v in values]
    found = {k: next((heads.index(n) for n in names if n in heads), None) for k, names in HEADINGS.items()}
    return None if None in (found["name"], found["basic"], found["days"]) else found


def _has_headings(sheet):
    return any(_columns_of(values) for values in sheet.iter_rows(max_row=20, values_only=True))


def _read_sheet(sheet, filename):
    above, columns, rows, problems = [], None, [], []
    for number, values in enumerate(sheet.iter_rows(values_only=True), 1):
        if number > MAX_ROWS:
            raise ValueError(f"The sheet has more than {MAX_ROWS} rows.")
        if columns is None:
            columns = _columns_of(values)
            if columns is None:
                line = next((str(v).strip() for v in values if str(v or "").strip()), "")
                if line:
                    above.append(line[:120])
            continue

        def cell(key):
            at = columns[key]
            return values[at] if at is not None and at < len(values) else None

        name = str(cell("name") or "").strip()
        if not name:
            continue   # the second heading line, blank lines and the totals row
        row = {k: _text(cell(k)) for k in ("father", "department", "designation", "unit", "sign") + DETAILS}
        row["name"] = name[:120]
        for key, label in (("basic", "basic salary"), ("days", "days"), ("ot", "OT hours"), ("hra", "HRA"),
                           ("conv", "CONV"), ("adv", "advance")):
            found = _number(cell(key))
            if found is None:
                problems.append(f"{name}: the {label} is not a number, so 0 was used.")
                found = 0.0
            row[key] = found
        if _text(cell("adv")) == "":
            row["adv"] = None   # nothing typed: an advance recorded in the app is used instead
        joined = cell("joining_date")
        if isinstance(joined, (int, float)) and 20000 < joined < 80000:   # an Excel date without a date format
            row["joining_date"] = _text(date(1899, 12, 30) + timedelta(days=int(joined)))
        if _text(cell("days")) == "":
            problems.append(f"{name}: no days, so no basic wages.")
        if not row["basic"]:
            problems.append(f"{name}: no basic salary.")
        rows.append(row)
    if columns is None:
        return None
    if not rows:
        raise ValueError("The sheet has headings but no workers.")
    client_at = next((n for n, x in enumerate(above) if re.match(r"(?i)\s*m\s*/\s*s\b", x)), None)
    client = "" if client_at is None else re.sub(r"(?i)^\s*m\s*/\s*s\b[.\s]*", "", above[client_at])
    address = ""
    if client_at is not None and client_at + 1 < len(above) and not re.search(r"(?i)month", above[client_at + 1]):
        address = above[client_at + 1]
    return {"title": above[0] if above else "", "client": client, "address": address,
            "month": find_month(above + [filename]), "has_adv": columns["adv"] is not None,
            "rows": rows, "problems": problems}


BASIC_PAY = 15250   # the client's rule: the salary figure includes HRA; basic pay is this much, the rest is HRA
MONEY = ("esic", "lwf", "int", "ded")   # shown with paise; net pay is whole rupees


def split_basic(row):
    """{"basic", "hra", "own_hra"} for the sheet, from the salary figure and any HRA the input gave separately."""
    own = Decimal(str(row.get("hra", 0)))
    total = Decimal(str(row["basic"])) + own
    basic = min(total, Decimal(BASIC_PAY))
    return {"basic": float(basic), "hra": float(total - basic), "own_hra": float(own)}


# ---------- the sums, the same as the formulas written into the sheet ----------
def pay(row, days_in_month, advance=0):
    d = Decimal(days_in_month)
    basic, days, ot = (Decimal(str(row[k])) for k in ("basic", "days", "ot"))
    hra, conv = (Decimal(str(row.get(k, 0))) for k in ("hra", "conv"))
    advance = Decimal(str(advance))
    total = basic + hra + conv
    out = {"total": total, "otamt": round_half_up(ot / 2)}
    out["e_basic"], out["e_conv"] = (round_half_up(x * days / d) for x in (basic, conv))
    # HRA is what is left of the earned salary, so splitting it off never moves a total by a rounded rupee
    out["e_hra"] = round_half_up((basic + hra) * days / d) - out["e_basic"]
    out["gwr"] = round_half_up(total * ot / (d * 8))
    out["gross"] = out["e_basic"] + out["e_hra"] + out["e_conv"] + out["gwr"]
    # ESI goes by the salary figure as the input writes it, before the split (not by HRA it listed separately)
    figure = basic + hra - Decimal(str(row.get("own_hra", 0)))
    out["wages"] = round_half_up(figure * days / d)
    out["esic"] = out["wages"] * Decimal("0.0075") if figure <= 21000 else Decimal(0)
    out["lwf"] = Decimal(35) if out["gross"] > 15500 else out["gross"] * Decimal("0.002")
    out["adv"] = advance
    out["int"] = (advance - 5000) * Decimal("0.02") if advance > 5000 else Decimal(0)
    out["ded"] = out["esic"] + out["lwf"] + advance + out["int"]
    out["net"] = round_half_up(out["gross"] - out["ded"])
    return out


# ---------- writing ----------
def _put(sheet, row, column, value, formula=False):
    """One cell. Anything that is not our own formula stays text, so a name like =1+1 never runs in Excel."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
    cell = sheet.cell(row=row, column=column, value=value)
    if isinstance(value, str) and not formula:
        cell.data_type = "s"
    return cell


def _save(book):
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def table_xlsx(tables):
    """tables: [(sheet name, headings, rows)] -> .xlsx bytes. Every list on the site downloads through this."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    book = Workbook()
    book.remove(book.active)
    for title, headings, rows in tables:
        sheet = book.create_sheet(re.sub(r"[\\/*?:\[\]]", " ", title)[:31])
        widths = [len(str(h)) for h in headings]
        for c, heading in enumerate(headings, 1):
            _put(sheet, 1, c, heading).font = Font(bold=True)
        for r, values in enumerate(rows, 2):
            for c, value in enumerate(values, 1):
                _put(sheet, r, c, value)
                widths[c - 1] = max(widths[c - 1], len(str(value if value is not None else "")))
        for c, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(c)].width = min(width + 2, 45)
        sheet.freeze_panes = "A2"
    return _save(book)


# (key, heading, kind). kind "text"/"num" are typed values; anything else is a formula, {key} = that column's cell.
def _columns(compliance):
    ot = [("ot", "OT", "num")] if compliance else [("ot", "OT", "num"), ("otamt", "OT AMT.", "=ROUND({ot}/2,0)")]
    columns = [("sno", "S.NO", "num"), ("unit", "Unit", "text"), ("name", "NAME", "text"),
               ("father", "FATHER NAME", "text"), ("department", "DEPARTMENT", "text"), ("esic_no", "ESINumber", "text"),
               ("joining_date", "DOJ", "text"), ("mobile", "MOB", "text"), ("account_no", "Account No", "text"),
               ("ifsc", "IFSC Code", "text"), ("basic", "BASIC", "num"), ("hra", "HRA", "num"), ("conv", "CONV", "num"),
               ("total", "TOTAL", "={basic}+{hra}+{conv}"), ("days", "DAYS", "num")] + ot + [
               ("e_basic", "BASIC", "=ROUND({basic}/$O$4*{days},0)"), ("e_hra", "HRA", "=ROUND(({basic}+{hra})/$O$4*{days},0)-{e_basic}"),
               ("e_conv", "Con", "=ROUND({conv}/$O$4*{days},0)"),
               # the compliance sheet has no full OT hours to work from, so its OT pay is written as a number
               ("gwr", "GWR", "num" if compliance else "=ROUND({total}/$O$4/8*{ot},0)"),
               ("gross", "TOTAL", "=SUM({e_basic}:{gwr})"), ("esic", "ESIC", "=IF({basic}+{hra}<=21000,({e_basic}+{e_hra})*0.75%,0)"),
               ("lwf", "LWF", "=IF({gross}>15500,35,({gross}*0.2%))")]
    if compliance:
        columns += [("ded", "TOTAL DED.", "={esic}+{lwf}")]
    else:
        columns += [("adv", "ADV", "num"), ("int", "INT", "=IF({adv}>5000,({adv}-5000)*2%,0)"),
                    ("ded", "TOTAL DED.", "={esic}+{lwf}+{adv}+{int}")]
    return columns + [("sign", "SIGN.", "text"), ("net", "NET AMT.", "=ROUND({gross}-{ded},0)")]


def _values(row, number, days_in_month, compliance, doubled_ot):
    """{column key: what one worker's line holds}, worked out. The page shows these; the file writes formulas
    where a column has one and these where it does not."""
    values = dict(row, sno=number, hra=row.get("hra", 0), conv=row.get("conv", 0), sign=row.get("sign", ""))
    sums = pay(row, days_in_month, row["advance"])
    values.update(sums)
    if compliance:
        values.update(ded=sums["esic"] + sums["lwf"], ot=sums["otamt"] if doubled_ot else row["ot"])
        values["net"] = round_half_up(sums["gross"] - values["ded"])
    return values


def _shown(key, value):
    if isinstance(value, str):
        return value
    if key in MONEY:
        return str(Decimal(str(value)).quantize(Decimal("0.01"), ROUND_HALF_UP))
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.2f}"


def preview(days_in_month, rows, compliance=False, doubled_ot=True):
    """The same sheet as salary_xlsx, as text for the page: {headings, rows, total, footer}."""
    columns = _columns(compliance)
    keys = [c[0] for c in columns]
    lines = [_values(row, n, days_in_month, compliance, doubled_ot) for n, row in enumerate(rows, 1)]
    summed = [k for k in keys[keys.index("basic"):] if k != "sign"]
    sums = {k: sum(Decimal(str(v[k])) for v in lines) for k in summed}
    total = [_shown(k, sums[k]) if k in sums else "TOTAL" if k == "name" else "" for k in keys]
    wages = sum(v["wages"] for v in lines)
    footer = [("ESI AMT", _shown("e_basic", wages)),
              ("EMPLOYER ESI AMOUNT", _shown("esic", wages * Decimal("0.0325"))),
              ("EMPLOYER LWF AMOUNT", str(round_half_up(sums["lwf"] * 2))),
              ("SERVICE CHARGE", str(round_half_up(sums["gross"] * Decimal("0.06"))))]
    return {"headings": [c[1] for c in columns], "total": total, "footer": footer,
            "rows": [[_shown(k, v.get(k, "")) for k in keys] for v in lines]}


def salary_xlsx(headings, days_in_month, rows, compliance=False, doubled_ot=True):
    """headings: the three lines above the table and the month line. rows: the input rows, each with the worker's
    saved details and "advance". doubled_ot: the OT figures are twice the hours worked (the company's own sheet), so
    the compliance sheet's OT is half of them. -> .xlsx bytes, laid out like the client's own salary sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    book = Workbook()
    sheet = book.active
    sheet.title = "COMPLIANCE" if compliance else "SALARY"
    columns = _columns(compliance)
    letter = {key: get_column_letter(n) for n, (key, _h, _k) in enumerate(columns, 1)}
    line = Side(style="thin")
    box = Border(left=line, right=line, top=line, bottom=line)
    for n, text in enumerate(headings, 1):
        _put(sheet, n, 1, text).font = Font(bold=True, size=14 if n == 1 else 12)
    _put(sheet, 4, 15, days_in_month).font = Font(bold=True)   # O4: the days every formula divides by
    for c, (_key, heading, _kind) in enumerate(columns, 1):
        cell = _put(sheet, 5, c, heading)
        cell.font, cell.border = Font(bold=True), box
        cell.fill = PatternFill("solid", fgColor="F7E9EB")
        cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
    first = 6
    for n, row in enumerate(rows):
        r = first + n
        values = _values(row, n + 1, days_in_month, compliance, doubled_ot)
        for c, (key, _heading, kind) in enumerate(columns, 1):
            if key == "esic" and row.get("own_hra"):
                kind = ("=IF({basic}+{hra}-OWN<=21000,ROUND(({basic}+{hra}-OWN)/$O$4*{days},0)*0.75%,0)"
                        .replace("OWN", f"{row['own_hra']:g}"))
            if kind.startswith("="):
                cell = _put(sheet, r, c, kind.format(**{k: f"{v}{r}" for k, v in letter.items()}), formula=True)
            else:
                value = values.get(key, "")
                if kind == "num":
                    value = float(value)
                    value = int(value) if value.is_integer() else value
                cell = _put(sheet, r, c, value)
            cell.border = box
            if key in ("e_basic", "e_hra", "e_conv", "gwr", "gross", "otamt", "net"):
                cell.number_format = "0"
            elif key in MONEY:
                cell.number_format = "0.00"
    last, total_row = first + len(rows) - 1, first + len(rows)
    summed = [k for k, _h, _k in columns[[c[0] for c in columns].index("basic"):] if k != "sign"]
    _put(sheet, total_row, 3, "TOTAL").font = Font(bold=True)
    for key in summed:
        cell = sheet[f"{letter[key]}{total_row}"]
        cell.value = f"=SUM({letter[key]}{first}:{letter[key]}{last})"
        cell.font, cell.border = Font(bold=True), box
        cell.number_format = "0.00" if key in MONEY else "General"
    # earned HRA that the input listed separately is not ESI wages
    apart = sum(p["e_basic"] + p["e_hra"] - p["wages"] for p in (pay(r, days_in_month) for r in rows))
    footer = [("ESI AMT", f"={letter['e_basic']}{total_row}+{letter['e_hra']}{total_row}" + (f"-{apart}" if apart else "")),
              ("EMPLOYER ESI AMOUNT", "={esi}*3.25%"),
              ("EMPLOYER LWF AMOUNT", f"=ROUND({letter['lwf']}{total_row}*2,0)"),
              ("SERVICE CHARGE", f"=ROUND({letter['gross']}{total_row}*6%,0)")]
    at, value_column = total_row + 2, columns.index(next(c for c in columns if c[0] == "gross")) + 1
    for n, (label, formula) in enumerate(footer):
        _put(sheet, at + n, value_column - 3, label).font = Font(bold=True)
        _put(sheet, at + n, value_column, formula.replace("{esi}", f"{get_column_letter(value_column)}{at}"),
             formula=True)
    for key, _heading, _kind in columns:
        sheet.column_dimensions[letter[key]].width = 24 if key in ("name", "father", "account_no") else \
            7 if key in ("sno", "days", "ot", "otamt", "hra", "conv", "e_hra", "e_conv") else 13
    sheet.freeze_panes = "D6"
    sheet.page_setup.orientation, sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = "landscape", 1, 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    return _save(book)

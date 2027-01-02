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
# the file's own worked-out columns, only to be compared with ours: key, label, headings
GIVEN = (("ot_pay", "OT pay (GWR)", ("GWR",)), ("total", "Total wages", ("TOTAL",)),
         ("pf", "PF", ("EPFO DED", "EPF DED", "PF", "EPF")),
         ("esic", "ESI", ("ESIC", "ESI", "E S I 0 75")), ("lwf", "LWF", ("LWF", "LWF 0 02")),
         ("ded", "Total deductions", ("TOTAL DED",)),
         ("net", "Net pay", ("PAYBLE AMOUNT", "PAYABLE AMOUNT", "NET AMT", "NET PAYABLE")))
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


def _given_columns(heads, known):
    """{key: [positions]} of the worked-out columns under this heading line. The last of a repeated heading wins:
    a salary sheet has BASIC and TOTAL twice, the monthly rate first and the earned amount second."""
    def last(name):
        return len(heads) - 1 - heads[::-1].index(name) if name in heads else None

    out = dict(known)
    if "BASIC WAGES" in heads:
        out["wages"] = [last("BASIC WAGES")]
    elif heads.count("BASIC") > 1:
        out["wages"] = [last(n) for n in ("BASIC", "HRA") if heads.count(n) > 1]
    for key, _label, names in GIVEN:
        at = next((last(n) for n in names if n in heads), None)
        if at is not None:
            out[key] = [at]
    return out


def _has_headings(sheet):
    return any(_columns_of(values) for values in sheet.iter_rows(max_row=20, values_only=True))


def _read_sheet(sheet, filename):
    above, columns, rows, problems, given = [], None, [], [], {}
    for number, values in enumerate(sheet.iter_rows(values_only=True), 1):
        if number > MAX_ROWS:
            raise ValueError(f"The sheet has more than {MAX_ROWS} rows.")
        if columns is None:
            columns = _columns_of(values)
            if columns is None:
                line = next((str(v).strip() for v in values if str(v or "").strip()), "")
                if line:
                    above.append(line[:120])
            else:
                given = _given_columns([norm(v) for v in values], {})
            continue

        def cell(key):
            at = columns[key]
            return values[at] if at is not None and at < len(values) else None

        name = str(cell("name") or "").strip()
        if not name:
            if not rows:   # the second heading line: "E.S.I 0.75%" and "LWF" sit there in some sheets
                given = _given_columns([norm(v) for v in values], given)
            continue   # also blank lines and the totals row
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
        row["given"] = {}
        for key, places in given.items():
            found = [values[i] for i in places if i < len(values)]
            if found and all(isinstance(v, (int, float)) for v in found):
                row["given"][key] = float(sum(found))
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


def split_basic(row):
    """{"basic", "hra"} for the sheet, from the salary figure and any HRA the input gave separately."""
    total = Decimal(str(row["basic"])) + Decimal(str(row.get("hra", 0)))
    basic = min(total, Decimal(BASIC_PAY))
    return {"basic": float(basic), "hra": float(total - basic)}


# ---------- the sums, the same as the formulas written into the sheet ----------
PF_RATE = Decimal("0.12")


def pay(row, days_in_month, advance=0):
    d = Decimal(days_in_month)
    basic, days, ot = (Decimal(str(row[k])) for k in ("basic", "days", "ot"))
    hra, conv = (Decimal(str(row.get(k, 0))) for k in ("hra", "conv"))
    advance = Decimal(round_half_up(str(advance)))
    total = basic + hra + conv
    out = {"total": total, "otamt": round_half_up(ot / 2)}
    out["e_basic"], out["e_conv"] = (round_half_up(x * days / d) for x in (basic, conv))
    # HRA is what is left of the earned salary, so splitting it off never moves a total by a rounded rupee
    out["e_hra"] = round_half_up((basic + hra) * days / d) - out["e_basic"]
    out["gwr"] = round_half_up(total * ot / (d * 8))   # by the monthly TOTAL, however many days were worked
    out["gross"] = out["e_basic"] + out["e_hra"] + out["e_conv"] + out["gwr"]
    # every amount on the sheet is a whole rupee
    # who pays ESI goes by BASIC (at most BASIC_PAY on the sheet); what they pay it on is everything earned, OT included
    out["wages"] = out["gross"] if basic <= 21000 else 0
    out["esic"] = round_half_up(out["wages"] * Decimal("0.0075"))
    out["lwf"] = 35 if out["gross"] > 15500 else round_half_up(out["gross"] * Decimal("0.002"))
    out["pf"] = round_half_up(out["e_basic"] * PF_RATE)
    out["adv"] = advance
    out["int"] = round_half_up((advance - 5000) * Decimal("0.02")) if advance > 5000 else 0
    out["ded"] = out["pf"] + out["esic"] + out["lwf"] + advance + out["int"]
    out["net"] = round_half_up(out["gross"] - out["ded"])   # ded is whole already
    return out


# ---------- the file's figures against ours ----------
def formulas(days_in_month):
    """What each compared column is worked out with, in words."""
    d = days_in_month
    return {"wages": ("Basic wages (BASIC + HRA)", f"ROUND(total salary ÷ {d} × DAYS)"),
            "ot_pay": ("OT pay (GWR)", f"ROUND(total salary ÷ {d} ÷ 8 × OT)"),
            "total": ("Total wages", "basic wages + OT pay"),
            "pf": ("PF", "ROUND(earned BASIC × 12%)"),
            "esic": ("ESI", "ROUND(total wages, OT pay included, × 0.75%) when BASIC is 21,000 or less"),
            "lwf": ("LWF", "35 when total wages are above 15,500, otherwise ROUND(total wages × 0.2%)"),
            "ded": ("Total deductions", "PF + ESI + LWF + advance + interest (2% of any advance above 5,000); PF only when your file has it"),
            "net": ("Net pay", "ROUND(total wages − total deductions)")}


def _mine(key, sums):
    if key == "wages":
        return int(sums["e_basic"] + sums["e_hra"])
    return int(sums[{"ot_pay": "gwr", "total": "gross"}.get(key, key)])


def _gaps(row):
    """[(key, the file's figure, ours)] where the two are more than 1 rupee apart (up to that is rounding)."""
    found = []
    for key in formulas(30):
        if key in row.get("given", {}):
            yours, mine = round_half_up(str(row["given"][key])), _mine(key, row["sums"])
            if key in ("ded", "net") and "pf" not in row["given"]:   # the file has no PF: compare without it
                mine += row["sums"]["pf"] if key == "net" else -row["sums"]["pf"]
            if abs(mine - yours) > 1:
                found.append((key, yours, mine))
    return found


def differences(rows, days_in_month):
    """rows carry "sums" (from pay) and "given". -> {columns, entries, workers}."""
    columns, entries, gaps = [], [], [_gaps(row) for row in rows]
    for key, (label, formula) in formulas(days_in_month).items():
        have = [r for r in rows if key in r.get("given", {})]
        wrong = [(r["name"], y, m) for r, found in zip(rows, gaps) for k, y, m in found if k == key]
        if wrong:
            entries += [{"name": n, "column": label, "yours": y, "ours": m} for n, y, m in wrong]
            columns.append({"label": label, "formula": formula, "wrong": len(wrong), "checked": len(have),
                            "yours": sum(round_half_up(str(r["given"][key])) for r in have),
                            "ours": sum(_mine(key, r["sums"]) for r in have)
                                    + sum(r["sums"]["pf"] * (1 if key == "net" else -1) for r in have
                                          if key in ("ded", "net") and "pf" not in r["given"])})
    return {"columns": columns, "entries": entries, "workers": len({e["name"] for e in entries})}


def worked(key, row, days_in_month):
    """The formula behind one figure, with this worker's own numbers in it."""
    s, d = row["sums"], days_in_month
    salary = f"{s['total']:,.0f}"
    wages, total = f"{s['e_basic'] + s['e_hra']:,}", f"{s['gross']:,}"
    if key == "wages":
        return f"ROUND({salary} ÷ {d} × {row['days']:g} days)"
    if key == "ot_pay":
        return f"ROUND({salary} total salary ÷ {d} ÷ 8 × {row['ot']:g} OT hours)"
    if key == "total":
        return f"{wages} basic wages + {s['gwr']:,} OT pay"
    if key == "esic":
        return f"ROUND({total} total wages × 0.75%)" if s["esic"] else "0: BASIC is above 21,000"
    if key == "lwf":
        return f"35: total wages {total} are above 15,500" if s["gross"] > 15500 else f"ROUND({total} × 0.2%)"
    if key == "pf":
        return f"ROUND({s['e_basic']:,} earned BASIC × 12%)"
    if key == "ded":
        pf = f"{s['pf']:,} PF + " if "pf" in row.get("given", {}) else ""
        return pf + f"{s['esic']:,} ESI + {s['lwf']:,} LWF + {s['adv']:,} advance + {s['int']:,} interest"
    return f"ROUND({total} total wages − {s['ded']:,} deductions)"


def marks(rows, days_in_month):
    """For the salary sheet on the page: per row, {column position: the pop-up text of a figure that differs}."""
    keys = [c[0] for c in _columns(False)]
    shown = {"wages": ("e_basic", "e_hra"), "ot_pay": ("gwr",), "total": ("gross",)}
    out = []
    for row in rows:
        found = {}
        for key, yours, mine in _gaps(row):
            label = formulas(days_in_month)[key][0]
            tip = (f"{label}\nYour file: {yours:,}\nApp: {mine:,}\nDifference: {mine - yours:+,}\n"
                   f"App formula: {worked(key, row, days_in_month)}")
            for column in shown.get(key, (key,)):
                found[keys.index(column)] = tip
        out.append(found)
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
               ("gross", "TOTAL", "=SUM({e_basic}:{gwr})"), ("pf", "EPFO DED.", "=ROUND({e_basic}*12%,0)"), ("esic", "ESIC", "=IF({basic}<=21000,ROUND({gross}*0.75%,0),0)"),
               ("lwf", "LWF", "=IF({gross}>15500,35,ROUND({gross}*0.2%,0))")]
    if compliance:
        columns += [("ded", "TOTAL DED.", "={pf}+{esic}+{lwf}")]
    else:
        columns += [("adv", "ADV", "num"), ("int", "INT", "=IF({adv}>5000,ROUND(({adv}-5000)*2%,0),0)"),
                    ("ded", "TOTAL DED.", "={pf}+{esic}+{lwf}+{adv}+{int}")]
    return columns + [("net", "NET AMT.", "=ROUND({gross}-{ded},0)"), ("sign", "SIGN.", "text")]


def _values(row, number, days_in_month, compliance, doubled_ot):
    """{column key: what one worker's line holds}, worked out. The page shows these; the file writes formulas
    where a column has one and these where it does not."""
    values = dict(row, sno=number, hra=row.get("hra", 0), conv=row.get("conv", 0), sign=row.get("sign", ""))
    sums = pay(row, days_in_month, row["advance"])
    values.update(sums)
    if compliance:
        values.update(ded=sums["pf"] + sums["esic"] + sums["lwf"], ot=sums["otamt"] if doubled_ot else row["ot"])
        values["net"] = round_half_up(sums["gross"] - values["ded"])
    return values


def _shown(key, value):
    if isinstance(value, str):
        return value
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
              ("EMPLOYER ESI AMOUNT", str(round_half_up(wages * Decimal("0.0325")))),
              ("EMPLOYER LWF AMOUNT", str(round_half_up(sums["lwf"] * 2))),
              ("SERVICE CHARGE", str(round_half_up(sums["gross"] * Decimal("0.06"))))]
    return {"headings": [c[1] for c in columns], "total": total, "footer": footer,
            "rows": [[_shown(k, v.get(k, "")) for k in keys] for v in lines]}


BILL_FIGURES = ("wages", "esi_base", "lwf")


def read_bill_figures(data, filename=""):
    """A salary or compliance sheet -> {wages, esi_base, lwf, pf_base, service, month} for the invoice.
    pf_base is the earned BASIC total, None when the sheet has no PF column. Results saved in the
    file (Excel saves them, and hand edits with them) win; a file never opened in Excel still holds formulas only, so
    the totals this app stored in it are used."""
    from openpyxl import load_workbook
    try:
        if sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(data)).infolist()) > MAX_UNPACKED:
            raise ValueError("That Excel file is too big.")
        shown = load_workbook(io.BytesIO(data), data_only=True)
        typed = load_workbook(io.BytesIO(data))
    except ValueError:
        raise
    except Exception:
        raise ValueError("That file could not be opened. Choose an Excel file ending in .xlsx.")
    wrong = "That is not a salary or compliance sheet from this app: it needs NAME, TOTAL and LWF columns."
    sheet = shown.worksheets[0]
    if sheet.max_row > MAX_ROWS:
        raise ValueError(f"The sheet has more than {MAX_ROWS} rows.")
    grid = [list(r) for r in sheet.iter_rows(values_only=True)]
    for top, line in enumerate(grid):
        heads = [norm(v) for v in line]
        if "NAME" in heads and "LWF" in heads and "TOTAL" in heads:
            break
    else:
        raise ValueError(wrong)
    name, lwf = heads.index("NAME"), heads.index("LWF")
    total = len(heads) - 1 - heads[::-1].index("TOTAL")   # the earned TOTAL, not the monthly one
    end = next((n for n in range(top + 1, len(grid)) if norm(grid[n][name]) == "TOTAL"), None)
    esi_row = next((r for r in grid[end or top:] if any(norm(v) == "ESI AMT" for v in r)), None)
    if end is None or esi_row is None:
        raise ValueError("The sheet needs its TOTAL row and the ESI AMT line under it.")
    found = {"wages": grid[end][total], "esi_base": esi_row[total], "lwf": grid[end][lwf]}
    if not all(isinstance(v, (int, float)) for v in found.values()):
        stored = {x.name: x.value for x in shown.custom_doc_props.props}
        found = {k: stored.get("bill_" + k) for k in BILL_FIGURES}
        if not all(isinstance(v, (int, float)) for v in found.values()):
            raise ValueError("The totals in this file are not worked out yet. Open it in Excel, press Save, and "
                             "upload it again.")
    pf_base = None
    if {"EPFO DED", "EPF DED", "PF", "EPF"} & set(heads):
        basic = len(heads) - 1 - heads[::-1].index("BASIC") if "BASIC" in heads else None   # the earned one
        pf_base = grid[end][basic] if basic is not None else None
        if not isinstance(pf_base, (int, float)):
            pf_base = next((x.value for x in shown.custom_doc_props.props if x.name == "bill_pf_base"), None)
    service = ""
    for line in typed.worksheets[0].iter_rows():
        if any(norm(c.value) == "SERVICE CHARGE" for c in line):
            rate = next((m[1] for c in line for m in [re.search(r"\*\s*(\d+(?:\.\d+)?)%", str(c.value))] if m), "")
            service = rate
    return dict({k: round_half_up(str(v)) for k, v in found.items()}, service=service,
                pf_base=round_half_up(str(pf_base)) if isinstance(pf_base, (int, float)) else None,
                month=find_month([v for r in grid[:top] for v in r if isinstance(v, str)] + [filename]))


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
            if kind.startswith("="):
                cell = _put(sheet, r, c, kind.format(**{k: f"{v}{r}" for k, v in letter.items()}), formula=True)
            else:
                value = values.get(key, "")
                if kind == "num":
                    value = float(value)
                    value = int(value) if value.is_integer() else value
                cell = _put(sheet, r, c, value)
            cell.border = box
            if kind.startswith("=") or key in ("gwr", "adv"):
                cell.number_format = "0"
    last, total_row = first + len(rows) - 1, first + len(rows)
    summed = [k for k, _h, _k in columns[[c[0] for c in columns].index("basic"):] if k != "sign"]
    _put(sheet, total_row, 3, "TOTAL").font = Font(bold=True)
    for key in summed:
        cell = sheet[f"{letter[key]}{total_row}"]
        cell.value = f"=SUM({letter[key]}{first}:{letter[key]}{last})"
        cell.font, cell.border = Font(bold=True), box
        cell.number_format = "General" if key in ("days", "ot") else "0"
    # the employer's share goes on the same wages as the workers': those of the people who pay ESI
    covered = f'=SUMIF({letter["esic"]}{first}:{letter["esic"]}{last},">0",{letter["gross"]}{first}:{letter["gross"]}{last})'
    footer = [("ESI AMT", covered),
              ("EMPLOYER ESI AMOUNT", "=ROUND({esi}*3.25%,0)"),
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
    from openpyxl.packaging.custom import IntProperty
    lines = [_values(row, n, days_in_month, compliance, doubled_ot) for n, row in enumerate(rows, 1)]
    for key, column in zip(BILL_FIGURES + ("pf_base",), ("gross", "wages", "lwf", "e_basic")):   # for the invoice, if never saved in Excel
        book.custom_doc_props.append(IntProperty(name="bill_" + key, value=int(sum(v[column] for v in lines))))
    return _save(book)

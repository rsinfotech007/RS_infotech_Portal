"""Attendance: who is on the roster, In/Out taps, day type, and the overtime pay sums.

Rules:
- Today's date and every tap time use India time (a fixed +05:30 offset: India has no daylight saving, and the
  hosted app runs on UTC, so the server clock must never decide the date).
- A day is Working or Holiday. Sundays default to Holiday; anyone can set a Sunday to Working.
- Hours are counted only on Working days. Overtime is the hours above the usual hours per day, per day.
- Hourly pay = monthly salary / (days to divide by x usual hours per day). The user enters all three.
- A day has one shift, or two. A time that is earlier than the one before it is on the next morning, so a night
  shift belongs to the day it started on. Both shifts count towards the day's hours.

Every database function takes company_id (the portal company) and never touches another company's rows.
The caller must already have checked that worker_id belongs to that company.
"""
import calendar
import re
from datetime import date, datetime, time, timedelta, timezone
from sqlalchemy.exc import IntegrityError
from .db import Attendance, FieldValue, PaySetting, worker_records

IST = timezone(timedelta(hours=5, minutes=30))
DAY_TYPES = ["Working", "Holiday"]
DEFAULT_HOURS, DEFAULT_MULTIPLIER = 8.0, 1.0


def now_ist():
    return datetime.now(IST).replace(tzinfo=None)


def default_day_type(day):
    return "Holiday" if day.weekday() == 6 else "Working"


def hours_between(t_in, t_out):
    """Hours worked, or None when either tap is missing or Out is before In."""
    if t_in is None or t_out is None or t_out < t_in:
        return None
    return round((t_out - t_in).total_seconds() / 3600, 2)


def parse_clock(text):
    """'0820', '8:20' or '20.00' -> time; None when it is not a time of day."""
    m = re.fullmatch(r"\s*(\d{1,2})[:.]?(\d{2})\s*", text or "")
    return time(int(m[1]), int(m[2])) if m and int(m[1]) < 24 and int(m[2]) < 60 else None


def place_times(day, in1, out1, in2, out2):
    """Typed times -> (datetimes [in1, out1, in2, out2], error). Times past midnight move to the next day."""
    texts = [(x or "").strip() for x in (in1, out1, in2, out2)]
    for x in texts:
        if x and parse_clock(x) is None:
            return None, f"'{x[:10]}' is not a time. Write it like 0820 or 20:00."
    if (texts[1] and not texts[0]) or (texts[3] and not texts[2]):
        return None, "There is an Out time without an In time."
    a, b, c, d = (datetime.combine(day, parse_clock(x)) if x else None for x in texts)
    next_day = timedelta(days=1)
    if b and b < a:
        b += next_day
    if c and a and c < a:
        c += next_day
    if c and b and c < b:
        return None, "The second shift starts before the first one ends."
    if d and d < c:
        d += next_day
    return [a, b, c, d], None


def day_hours(*times):
    """Total of the finished shifts in (in1, out1, in2, out2); None when neither is finished."""
    done = [h for h in (hours_between(times[0], times[1]), hours_between(times[2], times[3])) if h is not None]
    return round(sum(done), 2) if done else None


def parse_amount(text):
    """'15250/-' -> 15250.0, '15,250.50' -> 15250.5, '' or 'abc' -> None."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    return float(m.group().replace(",", "")) if m else None


def show_hours(h):
    """8.5 -> '8h 30m'."""
    if h is None:
        return "-"
    total = round(h * 60)
    return f"{total // 60}h {total % 60:02d}m"


# ---------- pay sums (pure) ----------
def pay_summary(days, salary, divide_days, hours_per_day, multiplier):
    """days: list of (day_type, hours or None). Returns dict with working_hours, overtime_hours,
    hourly (None when salary, days or hours are missing or zero) and overtime_pay."""
    worked = [h for t, h in days if t == "Working" and h]
    overtime = sum(max(0.0, h - hours_per_day) for h in worked)
    hourly = None
    if salary is not None and divide_days and hours_per_day and divide_days > 0 and hours_per_day > 0:
        hourly = salary / (divide_days * hours_per_day)
    pay = round(overtime * hourly * (multiplier or 0), 2) if hourly is not None else None
    return {"working_hours": round(sum(worked), 2), "overtime_hours": round(overtime, 2),
            "hourly": None if hourly is None else round(hourly, 2), "overtime_pay": pay}


# ---------- roster ----------
def roster(s, company_id, client_company_id=None, today=None, company_name=None):
    """Workers to mark today: remark Working (Left and On Leave are skipped), oldest first.
    client_company_id=None means every client company."""
    today = today or now_ist().date()
    out = []
    for w in reversed(worker_records(s, company_id, today, company_name=company_name)):
        v = w["values"]
        if v["remark"] != "Working" or (client_company_id and w["client_company_id"] != client_company_id):
            continue
        out.append({"id": w["id"], "code": w["code"], "name": v.get("name") or f"Worker {w['code']}", "company": w["company"],
                    "salary": v.get("current_salary", "")})
    return out


# ---------- taps and day type ----------
def get_day(s, company_id, worker_id, day):
    return s.query(Attendance).filter_by(company_id=company_id, worker_id=worker_id, day=day).first()


def _row(s, company_id, worker_id, day):
    r = get_day(s, company_id, worker_id, day)
    if r is None:
        r = Attendance(company_id=company_id, worker_id=worker_id, day=day)
        s.add(r)
        try:
            s.flush()
        except IntegrityError:   # another tap created the row a moment ago
            s.rollback()
            r = s.query(Attendance).filter_by(company_id=company_id, worker_id=worker_id, day=day).one()
    return r


def day_type_of(row, day):
    return (row.day_type if row is not None and row.day_type else None) or default_day_type(day)


def _names(shift):
    return ("in2_time", "out2_time") if shift == 2 else ("in_time", "out_time")


def mark_in(s, company_id, worker_id, now, shift=1):
    """In is recorded once per shift; a second tap changes nothing. Shift 2 opens after shift 1 is finished."""
    r = _row(s, company_id, worker_id, now.date())
    start = _names(shift)[0]
    ready = shift == 1 or (r.shifts == 2 and r.out_time is not None and now >= r.out_time)
    if ready and getattr(r, start) is None and day_type_of(r, now.date()) == "Working":
        setattr(r, start, now)
    s.commit()


def mark_out(s, company_id, worker_id, now, shift=1, day=None):
    """Out needs an In first and is recorded once. day: the date the shift started, for a night shift."""
    r = _row(s, company_id, worker_id, day or now.date())
    start, end = _names(shift)
    if getattr(r, start) is not None and getattr(r, end) is None and now >= getattr(r, start):
        setattr(r, end, now)
    s.commit()


def open_night_shift(s, company_id, worker_id, now):
    """(shift, in time) of a shift begun yesterday and not yet closed, within the last 20 hours; else None."""
    r = get_day(s, company_id, worker_id, now.date() - timedelta(days=1))
    for shift in (2, 1):
        start, end = _names(shift)
        began = getattr(r, start) if r is not None else None
        if began is not None and getattr(r, end) is None and now - began < timedelta(hours=20):
            return shift, began
    return None


def set_shifts(s, company_id, worker_id, day, count):
    r = _row(s, company_id, worker_id, day)
    if count == 2 or (count == 1 and r.in2_time is None):   # never hide a recorded second shift
        r.shifts = count
    s.commit()


def clear_taps(s, company_id, worker_id, day):
    r = get_day(s, company_id, worker_id, day)
    if r is not None:
        r.in_time = r.out_time = r.in2_time = r.out2_time = r.shifts = None
        s.commit()


def set_day_type(s, company_id, worker_id, day, value):
    """Stores an override only when it differs from the default for that weekday."""
    if value not in DAY_TYPES:
        return
    r = _row(s, company_id, worker_id, day)
    r.day_type = None if value == default_day_type(day) else value
    s.commit()


def month_days(s, company_id, worker_id, year, month):
    """One dict per calendar day: day, type, shifts, in, out, in2, out2, hours (both shifts together)."""
    last = calendar.monthrange(year, month)[1]
    rows = {r.day: r for r in s.query(Attendance).filter(
        Attendance.company_id == company_id, Attendance.worker_id == worker_id,
        Attendance.day >= date(year, month, 1), Attendance.day <= date(year, month, last))}
    out = []
    for n in range(1, last + 1):
        d = date(year, month, n)
        r = rows.get(d)
        times = (r.in_time, r.out_time, r.in2_time, r.out2_time) if r else (None,) * 4
        out.append({"day": d, "type": day_type_of(r, d), "shifts": 2 if times[2] or (r and r.shifts == 2) else 1,
                    "in": times[0], "out": times[1], "in2": times[2], "out2": times[3], "hours": day_hours(*times)})
    return out


def save_month(s, company_id, worker_id, days):
    """days: [(date, day type, shifts, [in1, out1, in2, out2])]. All or nothing: one commit at the end.
    A day with nothing to record gets no row."""
    existing = {r.day: r for r in s.query(Attendance).filter(
        Attendance.company_id == company_id, Attendance.worker_id == worker_id,
        Attendance.day.in_([d[0] for d in days]))}
    for day, kind, shifts, times in days:
        override = None if kind == default_day_type(day) else kind
        r = existing.get(day)
        if r is None:
            if override is None and shifts == 1 and not any(times):
                continue
            r = Attendance(company_id=company_id, worker_id=worker_id, day=day)
            s.add(r)
        r.day_type, r.shifts = override, shifts
        r.in_time, r.out_time, r.in2_time, r.out2_time = times
    s.commit()


# ---------- per-worker settings ----------
def _pay_row(s, company_id, worker_id):
    return s.query(PaySetting).filter_by(company_id=company_id, worker_id=worker_id).first()


def get_pay_setting(s, company_id, worker_id):
    p = _pay_row(s, company_id, worker_id)
    return (p.hours_per_day, p.ot_multiplier) if p else (DEFAULT_HOURS, DEFAULT_MULTIPLIER)


def save_pay_setting(s, company_id, worker_id, hours_per_day, multiplier):
    p = _pay_row(s, company_id, worker_id) or PaySetting(company_id=company_id, worker_id=worker_id)
    p.hours_per_day, p.ot_multiplier = hours_per_day, multiplier
    s.add(p)
    s.commit()


def save_field_values(s, company_id, worker_id, values):
    """Typed-by-hand values for a saved worker (salary, PF, ESIC). Creates the row if it is missing;
    an empty value becomes status 'missing'."""
    for field, value in values.items():
        value = (value or "").strip()
        fv = s.query(FieldValue).filter_by(company_id=company_id, worker_id=worker_id, field=field).first()
        if fv is None:
            fv = FieldValue(company_id=company_id, worker_id=worker_id, field=field, confidence=0.0)
            s.add(fv)
        fv.value, fv.source, fv.status = value, ("manual" if value else None), ("manual" if value else "missing")
    s.commit()

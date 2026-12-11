"""Employment helpers: the Remark shown for a worker."""
from datetime import date, datetime
from . import validators as V


def end_reached(end_date_text, today=None):
    """True when the End date is today or earlier."""
    ok, v = V.parse_date(end_date_text or "")
    if not ok:
        return False
    return datetime.strptime(v, "%d/%m/%Y").date() <= (today or date.today())


def effective_remark(remark, end_date_text, today=None):
    """Working / On Leave / Left. Left wins once the End date is reached."""
    if end_reached(end_date_text, today):
        return "Left"
    return remark if remark in ("Working", "On Leave", "Left") else "Working"

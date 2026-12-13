"""Attendance and pay sums. Made-up workers and a temporary database."""
from datetime import date, datetime
from wd_core import attendance as A, db
from conftest import add_company, add_worker

WED = datetime(2026, 12, 9, 10, 0)    # a Wednesday
SUN = datetime(2026, 12, 13, 10, 0)   # a Sunday


# ---------- pure helpers ----------
def test_sunday_is_a_holiday_by_default():
    assert A.default_day_type(date(2026, 12, 13)) == "Holiday"
    assert A.default_day_type(date(2026, 12, 9)) == "Working"


def test_hours_and_display():
    assert A.hours_between(datetime(2026, 12, 9, 9, 0), datetime(2026, 12, 9, 17, 30)) == 8.5
    assert A.hours_between(datetime(2026, 12, 9, 9, 0), None) is None
    assert A.hours_between(datetime(2026, 12, 9, 9, 0), datetime(2026, 12, 9, 8, 0)) is None   # Out before In
    assert A.show_hours(8.5) == "8h 30m" and A.show_hours(None) == "-" and A.show_hours(0) == "0h 00m"


def test_salary_text_is_read_as_a_number():
    assert A.parse_amount("15250/-") == 15250
    assert A.parse_amount("15,250.50") == 15250.5
    assert A.parse_amount("Rs. 9000") == 9000
    assert A.parse_amount("") is None and A.parse_amount("abc") is None and A.parse_amount(None) is None


def test_pay_summary_numbers():
    # 26 days x 8 h = 208 h; 20800 / 208 = 100 per hour. Two long days, one short day, one holiday day.
    days = [("Working", 10.0), ("Working", 9.5), ("Working", 6.0), ("Holiday", 5.0), ("Working", None)]
    r = A.pay_summary(days, 20800, 26, 8, 1)
    assert r["hourly"] == 100.0
    assert r["working_hours"] == 25.5          # the 5 h on a Holiday is not counted
    assert r["overtime_hours"] == 3.5          # 2 + 1.5, and the short day does not cancel them
    assert r["overtime_pay"] == 350.0
    assert A.pay_summary(days, 20800, 26, 8, 2)["overtime_pay"] == 700.0


def test_pay_summary_never_divides_by_zero_or_crashes_without_a_salary():
    days = [("Working", 10.0)]
    for salary, divide, hours in [(None, 26, 8), (20800, 0, 8), (20800, 26, 0)]:
        r = A.pay_summary(days, salary, divide, hours, 1)
        assert r["hourly"] is None and r["overtime_pay"] is None
    assert A.pay_summary([], 20800, 26, 8, 1)["overtime_pay"] == 0.0


# ---------- database ----------
def test_in_and_out_are_recorded_once_and_out_needs_in(engine):
    wid = add_worker(engine)
    s = db.session(engine)
    A.mark_out(s, 1, wid, WED)                                   # no In yet: nothing happens
    assert A.get_day(s, 1, wid, WED.date()).out_time is None
    A.mark_in(s, 1, wid, WED)
    A.mark_in(s, 1, wid, datetime(2026, 12, 9, 11, 0))           # second tap changes nothing
    assert A.get_day(s, 1, wid, WED.date()).in_time == WED
    A.mark_out(s, 1, wid, datetime(2026, 12, 9, 18, 0))
    A.mark_out(s, 1, wid, datetime(2026, 12, 9, 19, 0))
    r = A.get_day(s, 1, wid, WED.date())
    assert r.out_time == datetime(2026, 12, 9, 18, 0)
    assert s.query(db.Attendance).count() == 1
    A.clear_taps(s, 1, wid, WED.date())
    assert A.get_day(s, 1, wid, WED.date()).in_time is None
    s.close()


def test_a_holiday_blocks_in_until_set_to_working(engine):
    wid = add_worker(engine)
    s = db.session(engine)
    A.mark_in(s, 1, wid, SUN)
    assert A.get_day(s, 1, wid, SUN.date()).in_time is None      # Sunday defaults to Holiday
    A.set_day_type(s, 1, wid, SUN.date(), "Working")
    A.mark_in(s, 1, wid, SUN)
    assert A.get_day(s, 1, wid, SUN.date()).in_time == SUN
    A.set_day_type(s, 1, wid, SUN.date(), "Holiday")             # back to the default stores no override
    assert A.get_day(s, 1, wid, SUN.date()).day_type is None
    s.close()


def test_a_weekday_can_be_made_a_holiday(engine):
    wid = add_worker(engine)
    s = db.session(engine)
    A.set_day_type(s, 1, wid, WED.date(), "Holiday")
    assert A.day_type_of(A.get_day(s, 1, wid, WED.date()), WED.date()) == "Holiday"
    A.mark_in(s, 1, wid, WED)
    assert A.get_day(s, 1, wid, WED.date()).in_time is None
    s.close()


def test_roster_skips_left_and_on_leave_and_filters_by_company(engine):
    abc, xyz = add_company(engine, name="ABC"), add_company(engine, name="XYZ")
    a = add_worker(engine, "A Worker", client_company_id=abc)
    add_worker(engine, "B Worker", client_company_id=xyz)
    add_worker(engine, "Gone", client_company_id=abc, remark="Left")
    add_worker(engine, "Away", client_company_id=abc, remark="On Leave")
    add_worker(engine, "Ended", client_company_id=abc, end_date="01/12/2026")   # end date reached: Left
    add_worker(engine, "Other tenant", portal_company=2)
    s = db.session(engine)
    assert [w["name"] for w in A.roster(s, 1, None, WED.date())] == ["A Worker", "B Worker"]
    assert [w["id"] for w in A.roster(s, 1, abc, WED.date())] == [a]
    assert [w["name"] for w in A.roster(s, 2, None, WED.date())] == ["Other tenant"]
    s.close()


def test_month_days_cover_the_whole_month_with_sundays_off(engine):
    wid = add_worker(engine)
    s = db.session(engine)
    A.mark_in(s, 1, wid, WED)
    A.mark_out(s, 1, wid, datetime(2026, 12, 9, 18, 30))
    days = A.month_days(s, 1, wid, 2026, 12)
    assert len(days) == 31
    assert sum(1 for d in days if d["type"] == "Holiday") == 4          # Dec 6, 13, 20, 27
    assert days[8]["hours"] == 8.5 and days[0]["hours"] is None
    s.close()


def test_saving_salary_pf_and_esic_creates_missing_rows(engine):
    wid = add_worker(engine)
    s = db.session(engine)
    A.save_field_values(s, 1, wid, {"current_salary": " 18000 ", "pf_no": "MH/BAN/123", "esic_no": ""})
    got = {fv.field: (fv.value, fv.status) for fv in s.query(db.FieldValue).filter_by(worker_id=wid)}
    assert got["current_salary"] == ("18000", "manual")
    assert got["pf_no"] == ("MH/BAN/123", "manual")        # a worker saved before PF existed gets a new row
    assert got["esic_no"] == ("", "missing")
    assert s.query(db.FieldValue).filter_by(worker_id=wid, field="current_salary").count() == 1
    A.save_pay_setting(s, 1, wid, 9.0, 2.0)
    assert A.get_pay_setting(s, 1, wid) == (9.0, 2.0)
    assert A.get_pay_setting(s, 1, wid + 1) == (8.0, 1.0)     # defaults
    s.close()


# ---------- two shifts and nights ----------
def test_times_past_midnight_belong_to_the_day_they_started():
    day = date(2026, 11, 2)
    times, error = A.place_times(day, "0820", "0130", "", "")
    assert not error and A.day_hours(*times) == 17.17
    times, error = A.place_times(day, "08:20", "17:30", "1930", "0500")
    assert times[3] == datetime(2026, 11, 3, 5, 0) and A.day_hours(*times) == 18.67
    assert "not a time" in A.place_times(day, "2500", "", "", "")[1]
    assert "without an In" in A.place_times(day, "", "1730", "", "")[1]
    assert "before the first one ends" in A.place_times(day, "0820", "0500", "1730", "1930")[1]
    assert A.day_hours(None, None, None, None) is None


def test_second_shift_taps_and_a_night_out_the_next_morning(engine):
    wid = add_worker(engine)
    s = db.session(engine)
    A.mark_in(s, 1, wid, WED, 2)                               # shift 2 is not open yet
    assert A.get_day(s, 1, wid, WED.date()).in2_time is None
    A.mark_in(s, 1, wid, WED)
    A.mark_out(s, 1, wid, datetime(2026, 12, 9, 17, 30))
    A.set_shifts(s, 1, wid, WED.date(), 2)
    A.mark_in(s, 1, wid, datetime(2026, 12, 9, 19, 30), 2)
    morning = datetime(2026, 12, 10, 5, 0)
    assert A.open_night_shift(s, 1, wid, morning) == (2, datetime(2026, 12, 9, 19, 30))
    A.mark_out(s, 1, wid, morning, 2, date(2026, 12, 9))
    A.set_shifts(s, 1, wid, WED.date(), 1)                     # a recorded second shift is never hidden
    day = A.month_days(s, 1, wid, 2026, 12)[8]
    assert day["shifts"] == 2 and day["hours"] == 17.0 and day["out2"] == morning
    assert A.open_night_shift(s, 1, wid, morning) is None
    s.close()

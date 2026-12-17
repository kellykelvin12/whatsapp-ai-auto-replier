from datetime import datetime

from wa_ai_replier.config import ScheduleWindow
from wa_ai_replier.scheduler import is_allowed_now, parse_hhmm


def test_parse_hhmm_valid_time():
    assert parse_hhmm("09:30").hour == 9
    assert parse_hhmm("09:30").minute == 30


def test_disabled_schedule_allows_any_time():
    schedule = ScheduleWindow(enabled=False, start_time="08:00", end_time="09:00")
    assert is_allowed_now(schedule, datetime(2026, 5, 30, 3, 0))


def test_same_day_window():
    schedule = ScheduleWindow(enabled=True, days=[5], start_time="08:00", end_time="17:00")
    assert is_allowed_now(schedule, datetime(2026, 5, 30, 12, 0))
    assert not is_allowed_now(schedule, datetime(2026, 5, 30, 18, 0))


def test_overnight_window():
    schedule = ScheduleWindow(enabled=True, days=[5], start_time="22:00", end_time="06:00")
    assert is_allowed_now(schedule, datetime(2026, 5, 30, 23, 30))
    assert is_allowed_now(schedule, datetime(2026, 5, 30, 5, 30))
    assert not is_allowed_now(schedule, datetime(2026, 5, 30, 12, 0))

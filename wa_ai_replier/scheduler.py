from __future__ import annotations

from datetime import datetime, time

from .config import ScheduleWindow


def parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError("Use HH:MM format")
    hour, minute = int(parts[0]), int(parts[1])
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ValueError("Time must be between 00:00 and 23:59")
    return time(hour=hour, minute=minute)


def is_allowed_now(schedule: ScheduleWindow, now: datetime | None = None) -> bool:
    if not schedule.enabled:
        return True
    now = now or datetime.now()
    if now.weekday() not in set(schedule.days):
        return False

    start = parse_hhmm(schedule.start_time)
    end = parse_hhmm(schedule.end_time)
    current = now.time().replace(second=0, microsecond=0)

    if start == end:
        return True
    if start < end:
        return start <= current <= end
    return current >= start or current <= end


def describe_schedule(schedule: ScheduleWindow) -> str:
    if not schedule.enabled:
        return "Always allowed"
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    selected = ", ".join(day_names[day] for day in schedule.days if 0 <= day < 7)
    return f"{selected}: {schedule.start_time}-{schedule.end_time}"

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo


NY_TZ = ZoneInfo("America/New_York")

TIME_BUCKETS = (
    (0, "12am-3am NY"),
    (3, "3am-6am NY"),
    (6, "6am-9am NY"),
    (9, "9am-12pm NY"),
    (12, "12pm-3pm NY"),
    (15, "3pm-6pm NY"),
    (18, "6pm-9pm NY"),
    (21, "9pm-12am NY"),
)


@dataclass(frozen=True)
class TimeFeatures:
    timestamp_utc: str
    timestamp_ny: str
    hour_utc: int
    hour_ny: int
    day_of_week: str
    is_weekend: bool
    time_bucket: str


def build_time_features(timestamp: dt.datetime) -> TimeFeatures:
    timestamp_utc = _ensure_utc(timestamp)
    timestamp_ny = timestamp_utc.astimezone(NY_TZ)
    return TimeFeatures(
        timestamp_utc=timestamp_utc.isoformat(),
        timestamp_ny=timestamp_ny.isoformat(),
        hour_utc=timestamp_utc.hour,
        hour_ny=timestamp_ny.hour,
        day_of_week=timestamp_ny.strftime("%A"),
        is_weekend=timestamp_ny.weekday() >= 5,
        time_bucket=time_bucket_for_hour(timestamp_ny.hour),
    )


def time_bucket_for_hour(hour_ny: int) -> str:
    bucket_start = (hour_ny // 3) * 3
    for start_hour, label in TIME_BUCKETS:
        if start_hour == bucket_start:
            return label
    return "unknown"


def parse_datetime(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _ensure_utc(timestamp: dt.datetime) -> dt.datetime:
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=dt.timezone.utc)
    return timestamp.astimezone(dt.timezone.utc)

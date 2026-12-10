"""Todo se guarda en UTC; se muestra en America/Mexico_City."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LOCAL_TZ_NAME = "America/Mexico_City"
LOCAL_TZ = ZoneInfo(LOCAL_TZ_NAME)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: str | datetime) -> datetime:
    """Interpreta un timestamp ISO-8601 de PostgREST como datetime aware (UTC)."""
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def to_local(value: str | datetime) -> datetime:
    return parse_ts(value).astimezone(LOCAL_TZ)


def fmt_local(value: str | datetime | None, fmt: str = "%d/%m/%Y %H:%M:%S") -> str:
    return "" if value is None else to_local(value).strftime(fmt)


def local_today() -> date:
    return utcnow().astimezone(LOCAL_TZ).date()


def local_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """[inicio, fin) del día local expresado en UTC (maneja cambios de horario)."""
    start = datetime.combine(day, time.min, tzinfo=LOCAL_TZ)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)

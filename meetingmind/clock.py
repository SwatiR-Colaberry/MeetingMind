"""Clocks. The engine and the audit trail never call datetime.now() directly, so tests can
control time and the audit trail can refuse a clock that gives bad timestamps."""
from datetime import datetime, timedelta, timezone


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock:
    def __init__(self, start: datetime = None):
        self._now = start or datetime(2026, 11, 30, 14, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now

    def set(self, value: datetime) -> None:
        self._now = value

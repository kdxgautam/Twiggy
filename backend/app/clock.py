"""Injectable UTC clock abstraction for deterministic time-dependent tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Return current timezone-aware UTC datetime."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FakeClock:
    def __init__(self, initial: datetime | None = None) -> None:
        if initial is None:
            self._now = datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC)
        elif initial.tzinfo is None:
            self._now = initial.replace(tzinfo=UTC)
        else:
            self._now = initial.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now

    def set(self, dt: datetime) -> None:
        self._now = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

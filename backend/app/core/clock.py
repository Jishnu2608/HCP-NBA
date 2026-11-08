"""Today. The application always works on the real date of the server.

There is no adjustable "demo date": recommendations, adherence, medication dates, consent and
analytics all use the actual current date. Synthetic history keeps its own historical dates
(anchored to the day it was generated); `simulated_through` only records how far the outcome
simulator has played the synthetic population forward, it is not "today".

One time base: every stored instant is UTC (`tables.utcnow`), and "today" is the UTC date,
so an event's timestamp, its ordering and every date-based rule (refill dates, gaps,
frequency caps, consent periods) refer to the same moment. The browser shows instants in
the viewer's local time.

Tests may pin the date with `override`; application code never does. A forward simulation
(F10) sets its own thread-local date through `app/core/simtime.py`, never `override`.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core import simtime
from app.models import EngineConfig
from app.models.tables import utcnow

SIMULATED_KEY = "simulated_through"

_override: date | None = None


def today() -> date:
    return simtime.today() or _override or utcnow().date()


def get_today(_db: Session | None = None) -> date:
    """The real current date. (Takes the session for call-site compatibility.)"""
    return today()


def local_today(zone: str) -> date:
    """Today where a person lives: the one exception to the UTC day, for a patient's own
    health-plan check-ins, coins and calendar (owner decision 2026-10-30)."""
    simulated = simtime.today() or _override
    if simulated:
        return simulated
    return utcnow().replace(tzinfo=UTC).astimezone(ZoneInfo(zone)).date()


@contextmanager
def override(value: date) -> Iterator[date]:
    """Tests only: pretend the current date is `value` inside the block."""
    global _override
    previous, _override = _override, value
    try:
        yield value
    finally:
        _override = previous


def day_label(day: date, *, year: bool = True) -> str:
    """A date as the screens write it: "Feb 28, 2028", or "Feb 28" without the year."""
    return f"{day:%b} {day.day}, {day.year}" if year else f"{day:%b} {day.day}"


def simulated_through(db: Session) -> date | None:
    row = db.get(EngineConfig, SIMULATED_KEY)
    return date.fromisoformat(row.value) if row else None


def set_simulated_through(db: Session, value: date) -> None:
    row = db.get(EngineConfig, SIMULATED_KEY)
    if row:
        row.value = value.isoformat()
    else:
        db.add(EngineConfig(key=SIMULATED_KEY, value=value.isoformat()))
    db.flush()


def day_instant(day: date) -> datetime:
    """The instant stored for an event known only by its date (a refill): midday of that
    day, but never later than now, so an event recorded this morning is not in the future."""
    noon = datetime.combine(day, time(12, 0))
    now = utcnow()
    return now if day == now.date() and noon > now else noon

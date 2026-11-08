"""The simulated clock of a forward simulation (F10), local to the thread that runs it.

A projection plays the synthetic world forward day by day inside an isolated sandbox. While
it runs, "today" and "now" must be the simulated day for that work only, never for a web
request or another job running at the same time. A `ContextVar` gives exactly that: a value
set in the worker thread that runs the projection is invisible to every other thread
(each thread starts with its own empty context), so even the embedded worker inside the web
process never changes the date a request sees.

Instants inside a simulated day are deterministic: 09:00:00 UTC on that day plus one
microsecond per call, so identical runs store identical timestamps in a stable order.

This module imports nothing from the application, so the lowest layers (`tables.utcnow`,
`clock.today`) can consult it.
"""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

START_OF_DAY = time(9, 0)


@dataclass
class SimClock:
    day: date
    seed: int
    ticks: int = field(default=0)
    # Population-level behaviour multipliers of the scenario (F10 D6); 1.0 means unchanged.
    behaviour: dict = field(default_factory=dict)
    # What the multipliers did: sums of original and effective probabilities, clamps.
    effects: Counter = field(default_factory=Counter)

    def adjust(self, kind: str, p: float, multiplier_key: str, *, inverse: bool = False) -> float:
        """`p` scaled by the scenario's multiplier (divided when `inverse`), clamped to
        [0, 1], with the original and effective values tallied."""
        m = float(self.behaviour.get(multiplier_key, 1.0))
        raw = p / m if inverse else p * m
        effective = min(max(raw, 0.0), 1.0)
        self.effects[f"{kind}_n"] += 1
        self.effects[f"{kind}_original"] += p
        self.effects[f"{kind}_effective"] += effective
        self.effects[f"{kind}_clamped"] += raw != effective
        return effective

    def now(self) -> datetime:
        self.ticks += 1
        return datetime.combine(self.day, START_OF_DAY) + timedelta(microseconds=self.ticks)


_current: ContextVar[SimClock | None] = ContextVar("nba_sim_clock", default=None)


def current() -> SimClock | None:
    return _current.get()


def today() -> date | None:
    clock = _current.get()
    return clock.day if clock else None


def now() -> datetime | None:
    clock = _current.get()
    return clock.now() if clock else None


def seed() -> int | None:
    clock = _current.get()
    return clock.seed if clock else None


@contextmanager
def simulate(day: date, seed: int, behaviour: dict | None = None) -> Iterator[SimClock]:
    """Inside the block, in this thread only, the date is `day`. Always reset on exit."""
    clock = SimClock(day=day, seed=seed, behaviour=dict(behaviour or {}))
    token = _current.set(clock)
    try:
        yield clock
    finally:
        _current.reset(token)

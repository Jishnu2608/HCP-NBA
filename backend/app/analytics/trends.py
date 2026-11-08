"""Stored long-term trend (2026-11-08).

After each successful cycle, `record` keeps one figure per kind, key and day:

  measure   key = the quality measure (rate of adherent therapies, all patients)
  learning  key = "<audience>|<source>|response" or "...|fill": the overall rate of responses
            (and, for patients, refills) for engine or earlier outreach, all segments

All aggregates, with the same small-group suppression as the screens. The day's last cycle
replaces earlier ones that day. Rows older than `KEEP_DAYS` (24 months) are removed by the
worker. The six month-ends on the Measures screen are still computed on request; this is the
longer history beside them.
"""

from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import TrendPoint

KEEP_DAYS = 730
KINDS = ("measure", "learning")


def _put(db: Session, cycle_id: int, today: date, kind: str, key: str, figure: dict) -> None:
    row = db.scalar(
        select(TrendPoint).where(
            TrendPoint.kind == kind, TrendPoint.key == key, TrendPoint.as_of == today
        )
    )
    if row is None:
        row = TrendPoint(kind=kind, key=key, as_of=today)
        db.add(row)
    row.cycle_id = cycle_id
    row.rate = figure.get("rate")
    row.n = int(figure.get("n") or 0)
    row.suppressed = bool(figure.get("suppressed")) or figure.get("rate") is None


def _overall(rows: list[dict], metric: str, k: int) -> dict:
    n = sum(r["n"] for r in rows)
    hit = sum(r.get("filled" if metric == "fill" else "responded", 0) for r in rows)
    if n < k:
        return {"n": n, "rate": None, "suppressed": True}
    return {"n": n, "rate": round(hit / n, 3), "suppressed": False}


def record(db: Session, cycle_id: int, today: date, measures: dict, learning: dict) -> int:
    """`measures`: the all-patient measures payload; `learning`: {(audience, source): what_worked
    payload for one segmentation}. Caller commits."""
    count = 0
    for m in measures.get("measures", []):
        _put(db, cycle_id, today, "measure", m["measure"], m["current"])
        count += 1
    k = measures.get("min_group", 11)
    for (audience, source), payload in learning.items():
        metrics = ["response"] + (["fill"] if audience == "PATIENT" else [])
        for metric in metrics:
            figure = _overall(payload.get("rows", []), metric, max(payload.get("min_n", k), 1))
            _put(db, cycle_id, today, "learning", f"{audience}|{source}|{metric}", figure)
            count += 1
    db.flush()
    return count


def prune(db: Session, today: date) -> int:
    """Removes figures older than 24 months. Caller commits."""
    cutoff = today - timedelta(days=KEEP_DAYS)
    return db.execute(delete(TrendPoint).where(TrendPoint.as_of < cutoff)).rowcount or 0


def series(db: Session, kind: str, today: date) -> dict:
    """Every stored figure of one kind in the last 24 months, by key, oldest first."""
    cutoff = today - timedelta(days=KEEP_DAYS)
    out: dict[str, list[dict]] = {}
    for p in db.scalars(
        select(TrendPoint)
        .where(TrendPoint.kind == kind, TrendPoint.as_of >= cutoff)
        .order_by(TrendPoint.key, TrendPoint.as_of)
    ):
        out.setdefault(p.key, []).append(
            {"as_of": p.as_of, "rate": None if p.suppressed else p.rate, "n": p.n,
             "suppressed": p.suppressed}
        )  # fmt: skip
    return {"kind": kind, "keep_days": KEEP_DAYS, "series": out}

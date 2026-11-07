"""Behaviour-based HCP score (product enhancement F4).

The score says how an HCP has responded to the material sent to them, not how much they
prescribe. It is computed from recorded HCP interactions only:

- window: the last 365 days up to the as-of date; later or pending touches are ignored;
- weights per outcome: opened 1, clicked 2, replied 3, completed 4, declined -1, no response 0;
- duplicates (same channel, content, day and outcome) count once;
- each touch decays with a 90-day half-life, so recent behaviour weighs more;
- the sum is normalised to 0-100 with 100 * (1 - exp(-sum / 6)); a negative sum gives 0;
- fewer than 3 delivered touches: insufficient evidence, no score (the engine uses its neutral
  default); 3 to 7: emerging; 8 or more: established.

Deterministic: the same interactions and date give the same score and basis.
"""

import math
from datetime import date

from app.models.enums import Outcome

VERSION = "1"
WINDOW_DAYS = 365
HALF_LIFE_DAYS = 90
SCALE = 6.0
MIN_EVIDENCE = 3
ESTABLISHED = 8
WEIGHTS = {
    Outcome.OPENED: 1.0,
    Outcome.CLICKED: 2.0,
    Outcome.REPLIED: 3.0,
    Outcome.COMPLETED: 4.0,
    Outcome.DECLINED: -1.0,
    Outcome.NO_RESPONSE: 0.0,
}


def score(interactions, as_of: date) -> tuple[float | None, dict]:
    """(score or None, basis) for one HCP's interactions."""
    seen: set[tuple] = set()
    contributions: dict[str, float] = {}
    total = 0.0
    delivered = 0
    for i in interactions:
        if i.outcome not in WEIGHTS:
            continue
        day = i.int_ts.date()
        age = (as_of - day).days
        if age < 0 or age > WINDOW_DAYS:
            continue
        key = (i.channel, i.content_id, day, i.outcome)
        if key in seen:
            continue
        seen.add(key)
        delivered += 1
        weight = WEIGHTS[i.outcome] * 0.5 ** (age / HALF_LIFE_DAYS)
        total += weight
        contributions[str(i.outcome)] = contributions.get(str(i.outcome), 0.0) + weight
    if delivered < MIN_EVIDENCE:
        category = "insufficient_evidence"
    elif delivered < ESTABLISHED:
        category = "emerging"
    else:
        category = "established"
    value = (
        None
        if category == "insufficient_evidence"
        else round(100 * (1 - math.exp(-max(total, 0.0) / SCALE)), 1)
    )
    top = sorted(contributions.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[:4]
    basis = {
        "version": VERSION,
        "as_of": as_of.isoformat(),
        "window_days": WINDOW_DAYS,
        "half_life_days": HALF_LIFE_DAYS,
        "delivered": delivered,
        "category": category,
        "contributions": [{"outcome": k, "weight": round(v, 2)} for k, v in top],
    }
    return value, basis

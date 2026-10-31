"""BIZ-09 measurement definitions, approved 2026-10-31: meeting conversion over deliveries old
enough for their 30-day window, request conversion over resolved requests, the engagement funnel
and portal quality (14 days), a minimum denominator of 10, each record counted once, and
cancelled or declined meetings never improving a figure. Records are written directly so every
state and window edge is exercised."""

from datetime import timedelta

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.insights import commercial
from app.main import app
from app.models import HcpTask, Interaction, Nba, RepHcp, User
from app.models.tables import utcnow

URL = "/api/insights/commercial"


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=61, n_patients=40, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    rep = db.scalar(select(User).where(User.username == "rep01"))
    hcps = list(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id)))
    nbas = iter(db.scalars(select(Nba.id).order_by(Nba.id)).all())
    yield ApiClient(app), db, rep, hcps, nbas
    app.dependency_overrides.clear()
    db.close()


def delivery(db, rep, hcp, nba, *, days_ago, channel="portal", intent=None) -> Interaction:
    i = Interaction(
        target_type="HCP", target_id=hcp, channel=channel,
        int_ts=utcnow() - timedelta(days=days_ago), type="email", outcome="pending",
        source="nba", nba_id=nba, actor_user_id=rep.id, intent=intent,
    )  # fmt: skip
    db.add(i)
    db.flush()
    return i


def meeting(db, rep, hcp, nba, *, booked, status="scheduled", outcome=None, when_days=10):
    t = HcpTask(
        hcp_id=hcp, kind="meeting", status=status, outcome=outcome, nba_id=nba, reason="x",
        owner_user_id=rep.id, created_by_user_id=rep.id, created_by_role="medical_rep",
        scheduled_at=utcnow() + timedelta(days=when_days), created_at=booked,
    )  # fmt: skip
    db.add(t)
    db.flush()
    return t


def request(db, rep, hcp, nba, *, status="done", outcome="answered"):
    t = HcpTask(
        hcp_id=hcp, kind="hcp_request", status=status, outcome=outcome, intent="request_meeting",
        nba_id=nba, reason="Requests a meeting", owner_user_id=rep.id,
        created_by_role="hcp", requested_by_hcp=True, created_at=utcnow() - timedelta(days=3),
    )  # fmt: skip
    db.add(t)
    db.flush()
    return t


def test_rates_follow_the_approved_definitions(env):
    client, db, rep, hcps, nbas = env
    h = lambda k: hcps[k % len(hcps)]  # noqa: E731
    d = {}
    # Twelve portal deliveries 40 days old: eligible for conversion (30) and quality (14).
    intents = {1: "request_meeting", 6: "interested"}
    for k in range(12):
        d[k] = delivery(db, rep, h(k), next(nbas), days_ago=40, intent=intents.get(k))
    at = lambda k, days: d[k].int_ts + timedelta(days=days)  # noqa: E731
    meeting(db, rep, h(0), d[0].nba_id, booked=at(0, 5))  # active, in window: converted
    meeting(db, rep, h(1), d[1].nba_id, booked=at(1, 5), status="cancelled", outcome="cancelled")
    meeting(db, rep, h(2), d[2].nba_id, booked=at(2, 35))  # booked after the 30-day window
    meeting(db, rep, h(3), d[3].nba_id, booked=at(3, 3))  # two meetings: one conversion
    meeting(db, rep, h(3), d[3].nba_id, booked=at(3, 4))
    meeting(
        db, rep, h(4), d[4].nba_id, booked=at(4, 2), status="cancelled", outcome="declined_by_hcp"
    )
    meeting(
        db,
        rep,
        h(5),
        d[5].nba_id,
        booked=at(5, 2),
        status="done",
        outcome="completed",
        when_days=-30,
    )
    # A fresh delivery: still in its window, not in conversion or quality.
    delivery(db, rep, h(12), next(nbas), days_ago=2, intent="interested")
    # Requests: ten resolved (four answered with an active meeting, one whose meeting was
    # cancelled, five answered otherwise), two pending, one withdrawn by the HCP.
    for k in range(10):
        r = request(db, rep, h(k), next(nbas))
        if k < 5:
            meeting(
                db, rep, h(k), r.nba_id, booked=r.created_at + timedelta(hours=1),
                status="cancelled" if k == 4 else "scheduled", when_days=100 + k,
            )  # fmt: skip
    for _ in range(2):
        request(db, rep, h(0), next(nbas), status="open", outcome=None)
    request(db, rep, h(0), next(nbas), status="cancelled", outcome="superseded")
    db.commit()

    e = client.get(URL, headers=auth(client, rep.username)).json()["engagement"]
    conv = e["meeting_conversion"]
    assert (conv["numerator"], conv["denominator"], conv["in_window"]) == (3, 12, 1)
    assert conv["rate"] == 0.25 and conv["status"] == "rated"
    req = e["request_conversion"]
    assert (req["numerator"], req["denominator"], req["pending"], req["withdrawn"]) == (4, 10, 2, 1)
    assert req["rate"] == 0.4
    q = e["quality"]
    # Good: d1 (asked for a meeting; its meeting was cancelled), d5 (held), d6 (interested).
    assert (q["numerator"], q["denominator"], q["rate"]) == (3, 12, 0.25)
    stages = {s["key"]: s["value"] for s in q["stages"]}
    assert stages == {
        "delivered": 6,  # d4 (declined meeting, no answer) and d7..d11
        "answered": 0,
        "positive": 3,  # d1, d6 and the fresh delivery
        "meeting_scheduled": 3,  # d0, d2, d3
        "meeting_held": 1,  # d5
    }
    assert (
        q["cancelled_or_declined_meetings"] == 2 and sum(stages.values()) == q["deliveries"] == 13
    )


def test_minimum_denominator_and_measure_shape():
    assert commercial.measure(9, 9) == {
        "numerator": 9,
        "denominator": 9,
        "rate": None,
        "status": "too_few",
    }
    assert commercial.measure(5, 10) == {
        "numerator": 5,
        "denominator": 10,
        "rate": 0.5,
        "status": "rated",
    }
    assert commercial.measure(0, 0)["status"] == "too_few"

"""The HCP's side of a meeting (BIZ-01, owner decisions 2026-10-31).

The HCP sees the meetings their representative booked (when, time zone, mode, representative,
the content it is about), accepts or declines each, and can save one as a calendar file; nothing
is sent. A decline cancels the meeting, and a note with it becomes a follow-up for the
representative. Moving a meeting asks the HCP again. An opt-out cancels the future meetings on
that channel, asked-for ones included (the latest choice wins). The representative's own reason
and notes are never shown to the HCP."""

from datetime import timedelta

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, HcpTask, RepHcp, User
from app.models.tables import utcnow

REASON = "Internal: push the outcomes study before quarter end"


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=31, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    rep = db.get(User, rep_id)
    yield ApiClient(app), db, hcp_user.hcp_id, rep.username
    app.dependency_overrides.clear()
    db.close()


def book(client, rep, hcp_id, when="2060-03-02T10:00", mode="in_person", **extra) -> dict:
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": REASON, "scheduled_at": when,
            "timezone": "Europe/London", "mode": mode, **extra,
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


def mine(client) -> dict:
    r = client.get("/api/me/meetings", headers=auth(client, "hcp0001"))
    assert r.status_code == 200, r.text
    return {m["id"]: m for m in r.json()["items"]}


def answer(client, task_id, response, note=None):
    return client.post(
        f"/api/me/meetings/{task_id}/respond",
        json={"response": response, "note": note},
        headers=auth(client, "hcp0001"),
    )


def test_the_hcp_sees_a_booked_meeting_without_the_representatives_notes(env):
    client, db, hcp_id, rep = env
    task = book(client, rep, hcp_id)
    seen = mine(client)[task["id"]]
    assert seen["state"] == "waiting" and seen["can_respond"]
    assert seen["timezone"] == "Europe/London" and seen["mode_label"] == "In person"
    assert (
        seen["representative"] == db.scalar(select(User).where(User.username == rep)).display_name
    )
    assert REASON not in str(seen)
    # Waiting for an answer: counted on the "Medical representative" tab.
    before = client.get("/api/me/attention", headers=auth(client, "hcp0001")).json()
    answer(client, task["id"], "accept")
    after = client.get("/api/me/attention", headers=auth(client, "hcp0001")).json()
    assert before["rep_messages"] == after["rep_messages"] + 1


def test_accepting_shows_on_the_representatives_work_and_moving_asks_again(env):
    client, db, hcp_id, rep = env
    task = book(client, rep, hcp_id, "2062-03-03T09:30")
    r = answer(client, task["id"], "accept")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "accepted"
    work = client.get("/api/hcp-work?view=meetings", headers=auth(client, rep)).json()["items"]
    row = next(i for i in work if i["id"] == task["id"])
    assert row["hcp_response"] == "accepted" and row["hcp_responded_at"]
    moved = client.patch(
        f"/api/hcp-work/{task['id']}",
        json={"action": "reschedule", "scheduled_at": "2064-03-04T09:30"},
        headers=auth(client, rep),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["hcp_response"] is None
    assert mine(client)[task["id"]]["state"] == "waiting"


def test_a_decline_cancels_and_a_note_becomes_a_follow_up(env):
    client, db, hcp_id, rep = env
    plain = book(client, rep, hcp_id, "2066-03-05T10:00")
    assert answer(client, plain["id"], "decline").json()["state"] == "declined"
    assert not db.scalars(select(HcpTask).where(HcpTask.note == "Thursday afternoon")).first()
    noted = book(client, rep, hcp_id, "2068-03-06T10:00")
    r = answer(client, noted["id"], "decline", "Thursday afternoon suits me better")
    assert r.status_code == 200, r.text
    task = db.get(HcpTask, noted["id"])
    assert task.status == "cancelled" and task.outcome == "declined_by_hcp"
    follow = db.scalar(select(HcpTask).where(HcpTask.note == "Thursday afternoon suits me better"))
    assert (
        follow.kind == "follow_up" and follow.status == "open" and follow.created_by_role == "hcp"
    )
    entry = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "hcp_meeting_declined")
        .order_by(AuditLog.id.desc())
    )
    assert "Thursday" not in str(entry.detail)
    # A closed meeting takes no further answer.
    assert answer(client, noted["id"], "accept").status_code == 409


def test_a_stale_answer_is_refused_and_a_started_meeting_takes_none(env):
    client, db, hcp_id, rep = env
    task = book(client, rep, hcp_id, "2070-03-07T10:00")
    # The representative cancels while the HCP's page still offers Accept.
    client.patch(
        f"/api/hcp-work/{task['id']}",
        json={"action": "cancel", "note": "Rep unavailable"},
        headers=auth(client, rep),
    )
    r = answer(client, task["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_open"
    assert mine(client)[task["id"]]["state"] == "cancelled"
    assert "Rep unavailable" not in str(mine(client)[task["id"]])
    started = book(client, rep, hcp_id, "2072-03-08T10:00")
    db.get(HcpTask, started["id"]).scheduled_at = utcnow() - timedelta(minutes=5)
    db.commit()
    r = answer(client, started["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "meeting_started"


def test_the_calendar_file_is_the_meeting_in_utc_and_nothing_more(env):
    client, db, hcp_id, rep = env
    task = book(client, rep, hcp_id, "2074-07-01T10:00")
    r = client.get(f"/api/me/meetings/{task['id']}/calendar", headers=auth(client, "hcp0001"))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/calendar")
    body = r.text
    # 10:00 London summer time is 09:00 UTC.
    assert "DTSTART:20740701T090000Z" in body and "BEGIN:VEVENT" in body
    assert REASON not in body
    rep_file = client.get(f"/api/hcp-work/{task['id']}/calendar", headers=auth(client, rep))
    assert rep_file.status_code == 200 and "DTSTART:20740701T090000Z" in rep_file.text
    answer(client, task["id"], "decline")
    gone = client.get(f"/api/me/meetings/{task['id']}/calendar", headers=auth(client, "hcp0001"))
    assert gone.status_code == 409


def test_only_the_hcp_the_meeting_is_with_sees_or_answers_it(env):
    client, db, hcp_id, rep = env
    task = book(client, rep, hcp_id, "2076-03-09T10:00")
    other = db.scalar(
        select(User).where(User.hcp_id.is_not(None), User.hcp_id != hcp_id, User.role == "hcp")
    )
    if other is not None:
        h = auth(client, other.username)
        assert task["id"] not in {
            m["id"] for m in client.get("/api/me/meetings", headers=h).json()["items"]
        }
        r = client.post(
            f"/api/me/meetings/{task['id']}/respond", json={"response": "accept"}, headers=h
        )
        assert r.status_code == 404
    for who in (rep, "cm01", "admin"):
        assert client.get("/api/me/meetings", headers=auth(client, who)).status_code == 403


def test_an_opt_out_cancels_future_meetings_on_that_channel_even_asked_for_ones(env):
    client, db, hcp_id, rep = env
    visit = book(client, rep, hcp_id, "2078-04-01T10:00")
    call = book(client, rep, hcp_id, "2080-04-02T10:00", mode="phone")
    db.get(HcpTask, visit["id"]).requested_by_hcp = True
    db.commit()
    me = auth(client, "hcp0001")
    r = client.put(
        "/api/me/contact-preferences", json={"channel": "rep_visit", "granted": False}, headers=me
    )
    assert r.status_code == 200, r.text
    seen = mine(client)
    assert seen[visit["id"]]["state"] == "cancelled_opt_out"
    assert seen[call["id"]]["state"] == "waiting"
    assert db.scalar(select(AuditLog).where(AuditLog.action == "hcp_meeting_cancelled_opt_out"))
    # A meeting request made before the opt-out no longer lets a visit through.
    request = HcpTask(
        hcp_id=hcp_id, kind="hcp_request", status="open", intent="request_meeting",
        requested_by_hcp=True, created_at=utcnow() - timedelta(days=1),
    )  # fmt: skip
    db.add(request)
    db.commit()
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": "As asked", "mode": "in_person",
            "scheduled_at": "2082-04-03T10:00", "timezone": "UTC", "source_task_id": request.id,
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 409 and r.json()["detail"]["code"] == "hcp_opted_out"
    client.put(
        "/api/me/contact-preferences", json={"channel": "rep_visit", "granted": True}, headers=me
    )

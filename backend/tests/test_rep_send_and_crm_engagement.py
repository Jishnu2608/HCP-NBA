"""BIZ-10 and BIZ-07 (owner decisions 2026-10-31).

BIZ-10: a representative approves and sends their own proposal once the content has valid MLR
approval, with no second approver. MLR approval stays mandatory: it is re-checked at approval
and at send. The audit row records a self-approval. Administrators never approve content.

BIZ-07: the CRM hand-off carries what the HCP did next (intent, meeting request, the meeting
and follow-up started from the delivery, the HCP's answer), and a second feed carries the HCP
work itself. Codes, dates and statuses only: never free text."""

import csv
import io

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.integration import crm
from app.main import app
from app.models import AuditLog, Content, Interaction, Nba, RepHcp, User

HCP_NOTE = "Please come with the renal subgroup data"
PURPOSE = "Internal: territory push before quarter end"


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=41, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    yield ApiClient(app), db, hcp_user.hcp_id, db.get(User, rep_id).username
    app.dependency_overrides.clear()
    db.close()


def options(client, rep, hcp_id, channel="portal") -> list[dict]:
    r = client.get(f"/api/hcps/{hcp_id}/contact-options", headers=auth(client, rep))
    assert r.status_code == 200, r.text
    return [o for o in r.json()["options"] if o["eligible"] and o["channel"] == channel]


def other_option(client, db, rep, hcp_id, skip=()) -> tuple[str, dict]:
    """An eligible option for one of the rep's other HCPs (each send starts a contact gap)."""
    rep_id = db.scalar(select(User.id).where(User.username == rep))
    for other in db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep_id)):
        if other == hcp_id or other in skip:
            continue
        r = client.get(f"/api/hcps/{other}/contact-options", headers=auth(client, rep))
        usable = [o for o in r.json()["options"] if o["eligible"]]
        if usable:
            return other, usable[0]
    raise AssertionError("no other assigned HCP with an eligible option")


def propose(client, rep, hcp_id, content_id, channel="portal") -> int:
    r = client.post(
        f"/api/hcps/{hcp_id}/contact",
        json={"content_id": content_id, "channel": channel},
        headers=auth(client, rep),
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def withdraw(client, content_id):
    r = client.post(
        f"/api/content/{content_id}/review",
        json={"decision": "withdraw", "feedback": "Withdrawn for the test: claim under review."},
        headers=auth(client, "compliance1"),
    )
    assert r.status_code == 200, r.text


# --- BIZ-10 -----------------------------------------------------------------------------------


def test_a_rep_approves_and_sends_their_own_proposal_and_the_audit_says_so(env):
    client, db, hcp_id, rep = env
    other, first = other_option(client, db, rep, hcp_id)
    nba_id = propose(client, rep, other, first["content_id"], first["channel"])
    r = client.post(f"/api/nba/{nba_id}/approve", json={}, headers=auth(client, rep))
    assert r.status_code == 200, r.text
    entry = db.scalar(
        select(AuditLog).where(AuditLog.action == "nba_approved", AuditLog.nba_id == nba_id)
    )
    assert entry.detail == {"origin": "rep", "self_approved": True}
    r = client.post(f"/api/nba/{nba_id}/send", headers=auth(client, rep))
    assert r.status_code == 200, r.text
    assert r.json()["status"] in ("sent", "responded")
    env_used.append(other)


env_used: list[str] = []


def test_mlr_approval_is_rechecked_at_approval_and_at_send(env):
    client, db, hcp_id, rep = env
    # Withdrawn after the proposal: approval is refused.
    h1, o1 = other_option(client, db, rep, hcp_id, skip=env_used)
    a = propose(client, rep, h1, o1["content_id"], o1["channel"])
    withdraw(client, o1["content_id"])
    r = client.post(f"/api/nba/{a}/approve", json={}, headers=auth(client, rep))
    # Withdrawal blocks waiting recommendations at once; the approval gate re-check is the
    # second line of defence. Either way nothing is approved.
    assert r.status_code == 409 and r.json()["detail"]["code"] in ("blocked", "invalid_state")
    assert db.get(Nba, a).status in ("blocked", "expired")
    # Withdrawn after approval: sending is refused.
    h2, o2 = other_option(client, db, rep, hcp_id, skip=[*env_used, h1])
    b = propose(client, rep, h2, o2["content_id"], o2["channel"])
    assert (
        client.post(f"/api/nba/{b}/approve", json={}, headers=auth(client, rep)).status_code == 200
    )
    withdraw(client, o2["content_id"])
    r = client.post(f"/api/nba/{b}/send", headers=auth(client, rep))
    assert r.status_code == 409 and r.json()["detail"]["code"] in ("blocked", "invalid_state")
    db.expire_all()
    assert db.get(Nba, b).status in ("blocked", "expired")
    assert db.scalar(select(Interaction).where(Interaction.nba_id == b)) is None


def test_an_administrator_never_approves_content(env):
    client, db, _, _ = env
    pending = db.scalar(select(Content.content_id).order_by(Content.content_id))
    r = client.post(
        f"/api/content/{pending}/review",
        json={"decision": "approve"},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 403


# --- BIZ-07 -----------------------------------------------------------------------------------


def test_the_hand_off_carries_intent_meeting_answer_and_follow_up(env):
    client, db, hcp_id, rep = env
    choice = options(client, rep, hcp_id)[0]
    nba_id = propose(client, rep, hcp_id, choice["content_id"])
    client.post(f"/api/nba/{nba_id}/approve", json={}, headers=auth(client, rep))
    assert client.post(f"/api/nba/{nba_id}/send", headers=auth(client, rep)).status_code == 200
    delivery = db.scalar(select(Interaction).where(Interaction.nba_id == nba_id))
    me = auth(client, "hcp0001")
    r = client.post(
        f"/api/me/inbox/{delivery.id}/intent",
        json={"intent": "request_meeting", "note": HCP_NOTE},
        headers=me,
    )
    assert r.status_code == 200, r.text
    requests = client.get("/api/hcp-work?view=requests", headers=auth(client, rep)).json()
    request = next(i for i in requests["items"] if i["nba_id"] == nba_id)
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": PURPOSE, "mode": "video",
            "scheduled_at": "2099-02-03T11:00", "timezone": "America/New_York",
            "source_task_id": request["id"],
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 201, r.text
    meeting = r.json()
    assert (
        client.post(
            f"/api/me/meetings/{meeting['id']}/respond", json={"response": "accept"}, headers=me
        ).status_code
        == 200
    )

    body = client.get("/api/integration/crm/records?target_type=HCP", headers=auth(client, rep))
    assert body.status_code == 200, body.text
    record = next(x for x in body.json()["records"] if x["record_id"] == f"NBA-{nba_id}")
    assert record["hcp_intent"] == "request_meeting" and record["meeting_requested"] is True
    assert record["hcp_intent_label"] == "Requests a meeting"
    assert record["meeting_status"] == "scheduled" and record["meeting_mode"] == "video"
    assert record["meeting_at"].startswith("2099-02-03T16:00")  # 11:00 New York is 16:00 UTC
    assert record["meeting_timezone"] == "America/New_York"
    assert record["meeting_hcp_response"] == "accepted"
    assert set(record["related_work"].split(";")) == {
        f"TASK-{request['id']}",
        f"TASK-{meeting['id']}",
    }
    assert record["outcome"] is not None  # the existing outcome field is kept as it was

    work = client.get("/api/integration/crm/records?feed=hcp_work", headers=auth(client, rep))
    assert work.status_code == 200, work.text
    w = work.json()
    assert w["feed"] == "hcp_work" and w["fields"] == crm.HCP_WORK_FIELD_NAMES
    rows = {x["record_id"]: x for x in w["records"]}
    req, met = rows[f"TASK-{request['id']}"], rows[f"TASK-{meeting['id']}"]
    assert req["created_by"] == "hcp" and req["status"] == "done" and req["outcome"] == "answered"
    assert met["kind"] == "meeting" and met["hcp_response"] == "accepted"
    assert met["requested_by_hcp"] is True and met["recommendation_record"] == f"NBA-{nba_id}"
    # Free text never crosses the boundary.
    flat = str(body.json()) + str(w)
    assert HCP_NOTE not in flat and PURPOSE not in flat


def test_patient_records_and_unanswered_deliveries_carry_no_invented_values(env):
    client, db, _, _ = env
    body = client.get("/api/integration/crm/records", headers=auth(client, "admin")).json()
    engagement = [
        f.name
        for f in crm.FIELDS
        if f.hcp_only and f.name.startswith(("hcp_i", "meet", "foll", "rel"))
    ]
    for r in body["records"]:
        assert set(r) == set(crm.FIELD_NAMES)
        if r["target_type"] == "PATIENT":
            assert all(r[k] is None for k in engagement)
        elif r["sent_at"] is None:
            assert r["hcp_intent"] is None and r["meeting_requested"] is None


def test_a_meeting_booked_without_a_recommendation_is_in_the_hcp_work_feed(env):
    client, db, hcp_id, rep = env
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "follow_up", "reason": PURPOSE, "due_date": "2099-05-01",
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 201, r.text
    task = r.json()
    rows = client.get(
        "/api/integration/crm/records?feed=hcp_work&status=open", headers=auth(client, rep)
    ).json()["records"]
    row = next(x for x in rows if x["task_id"] == task["id"])
    assert row["kind"] == "follow_up" and row["created_by"] == "rep"
    assert row["recommendation_record"] is None and row["due_date"] == "2099-05-01"


def test_hcp_work_feed_scope_validation_csv_and_audit(env):
    client, db, hcp_id, rep = env
    assert (
        client.get(
            "/api/integration/crm/records?feed=hcp_work", headers=auth(client, "cm01")
        ).json()["records"]
        == []
    )
    for q in ("?feed=other", "?feed=hcp_work&target_type=PATIENT", "?feed=hcp_work&status=sent"):
        assert (
            client.get(
                f"/api/integration/crm/records{q}", headers=auth(client, "admin")
            ).status_code
            == 422
        ), q
    r = client.get(
        "/api/integration/crm/records?feed=hcp_work&format=csv", headers=auth(client, "admin")
    )
    assert r.status_code == 200 and "hcp-work" in r.headers["content-disposition"]
    assert next(csv.reader(io.StringIO(r.text))) == crm.HCP_WORK_FIELD_NAMES
    log = db.scalar(
        select(AuditLog).where(AuditLog.action == "crm_export").order_by(AuditLog.id.desc())
    )
    assert log.detail["feed"] == "hcp_work" and "records" not in log.detail
    fm = client.get("/api/integration/crm/field-map", headers=auth(client, "admin")).json()
    assert [f["name"] for f in fm["hcp_work_fields"]] == crm.HCP_WORK_FIELD_NAMES
    for forbidden in ("reason", "note", "purpose", "email", "name"):
        assert forbidden not in crm.HCP_WORK_FIELD_NAMES

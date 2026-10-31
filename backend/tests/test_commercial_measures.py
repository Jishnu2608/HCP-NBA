"""Commercial measurement and the MR time-saved estimate (BIZ-09, owner decisions 2026-10-31).

Meeting rate, meeting outcomes and completion, follow-up closure and engagement quality come
from existing records, one date range, each record counted once. The time-saved estimate uses
six activities and twelve configurable minute values (Business_Reverse_KT.md section 9),
labelled an estimate, with MLR turnaround reported apart and never added."""

from datetime import timedelta

import pytest
from conftest import REVIEW_CONTEXT, ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core import clock, engine_config
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.insights import commercial
from app.main import app
from app.models import HcpTask, Interaction, RepHcp, User
from app.models.tables import utcnow

URL = "/api/insights/commercial"


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=59, n_patients=60, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    rep = db.get(User, rep_id)
    mine = list(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id)))
    others = [h for h in mine if h != hcp_user.hcp_id]
    yield ApiClient(app), db, rep.username, hcp_user.hcp_id, others
    app.dependency_overrides.clear()
    db.close()


def send(client, rep, hcp_id, channel=None) -> int:
    opts = client.get(f"/api/hcps/{hcp_id}/contact-options", headers=auth(client, rep)).json()
    usable = [
        o for o in opts["options"] if o["eligible"] and (channel is None or o["channel"] == channel)
    ]
    assert usable, f"no eligible option for {hcp_id}"
    o = usable[0]
    nba = client.post(
        f"/api/hcps/{hcp_id}/contact",
        json={"content_id": o["content_id"], "channel": o["channel"]},
        headers=auth(client, rep),
    ).json()["id"]
    assert (
        client.post(f"/api/nba/{nba}/approve", json={}, headers=auth(client, rep)).status_code
        == 200
    )
    assert client.post(f"/api/nba/{nba}/send", headers=auth(client, rep)).status_code == 200
    return nba


def task(client, rep, body) -> dict:
    r = client.post("/api/hcp-work", json=body, headers=auth(client, rep))
    assert r.status_code == 201, r.text
    return r.json()


def meeting(client, rep, hcp_id, when, **extra) -> dict:
    return task(
        client, rep,
        {"hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss", "scheduled_at": when,
         "timezone": "UTC", "mode": "in_person", **extra},
    )  # fmt: skip


def test_zero_activity_gives_zeros_and_no_rates(env):
    client, db, rep, _, _ = env
    other_rep = "rep02" if rep == "rep01" else "rep01"
    body = client.get(URL, headers=auth(client, other_rep)).json()
    e = body["engagement"]
    for m in (
        e["meeting_conversion"],
        e["request_conversion"],
        e["meetings"]["completion"],
        e["follow_ups"]["closure"],
        e["quality"],
    ):
        assert m["rate"] is None and m["status"] == "too_few" and m["denominator"] == 0
    t = body["time_saved"]
    assert t["label"] == "Estimate" and t["total_minutes"] == 0 and len(t["activities"]) == 6
    assert t["values_total"] == 12 and t["values_customer_measured"] == 0
    assert body["mlr_turnaround"]["label"].startswith("Elapsed time")


def test_measures_and_estimate_from_recorded_activity(env):
    client, db, rep, hcp_a, others = env
    hcp_b, hcp_c, hcp_d = others[:3]
    me = auth(client, "hcp0001")
    # Deliveries: A asks for a meeting, B does not answer, C says "not now".
    nba_a = send(client, rep, hcp_a, "portal")
    send(client, rep, hcp_b)
    nba_c = send(client, rep, hcp_c)
    d_a = db.scalar(select(Interaction).where(Interaction.nba_id == nba_a))
    client.post(f"/api/me/inbox/{d_a.id}/intent", json={"intent": "request_meeting"}, headers=me)
    d_c = db.scalar(select(Interaction).where(Interaction.nba_id == nba_c))
    d_c.intent = "not_now"
    db.commit()
    request = next(
        i
        for i in client.get("/api/hcp-work?view=requests", headers=auth(client, rep)).json()[
            "items"
        ]
        if i["nba_id"] == nba_a
    )
    # Meetings: M1 answers A's request and is moved once (still one meeting); M2 cancelled;
    # M3 held; M4 past with no outcome logged.
    m1 = meeting(client, rep, hcp_a, "2091-03-01T10:00", source_task_id=request["id"])
    client.patch(
        f"/api/hcp-work/{m1['id']}",
        json={"action": "reschedule", "scheduled_at": "2093-03-01T10:00"},
        headers=auth(client, rep),
    )
    m2 = meeting(client, rep, hcp_b, "2095-03-01T10:00")
    client.patch(
        f"/api/hcp-work/{m2['id']}",
        json={"action": "cancel", "note": "Rep unavailable"},
        headers=auth(client, rep),
    )
    m3 = meeting(client, rep, hcp_c, "2097-03-01T10:00")
    m4 = meeting(client, rep, hcp_d, "2099-03-01T10:00")
    for m in (m3, m4):
        db.get(HcpTask, m["id"]).scheduled_at = utcnow() - timedelta(hours=1)
    db.commit()
    r = client.patch(
        f"/api/hcp-work/{m3['id']}",
        json={"action": "complete", "outcome": "completed"},
        headers=auth(client, rep),
    )
    assert r.status_code == 200, r.text
    # Follow-ups due today: one done, one open, one cancelled (excluded).
    today = clock.get_today(db).isoformat()
    f1, f2, f3 = (
        task(
            client,
            rep,
            {"hcp_id": h, "kind": "follow_up", "reason": "Send the study", "due_date": today},
        )
        for h in (hcp_b, hcp_c, hcp_d)
    )
    client.patch(
        f"/api/hcp-work/{f1['id']}", json={"action": "complete"}, headers=auth(client, rep)
    )
    client.patch(
        f"/api/hcp-work/{f3['id']}",
        json={"action": "cancel", "note": "Not needed"},
        headers=auth(client, rep),
    )
    # A proposal: submitted, sent back, revised and resubmitted: still one new proposal.
    proposal = {
        "title": "Adherence conversations", "action_type": "hcp_education", "channels": ["portal"],
        "body": "Three short questions that help patients talk about barriers.",
        "measure": "diabetes",
        "claims": [{"text": "Asking helps", "reference": "Synthetic S-1"}], "jurisdictions": ["US"],
        **REVIEW_CONTEXT,
        "indication": "Adults with type 2 diabetes", "safety_info": "No product claim.",
    }  # fmt: skip
    draft = client.post("/api/content", json=proposal, headers=auth(client, rep)).json()
    client.post(f"/api/content/{draft['content_id']}/submit", headers=auth(client, rep))
    client.post(
        f"/api/content/{draft['content_id']}/review",
        json={"decision": "request_changes", "feedback": "Add the subgroup."},
        headers=auth(client, "compliance1"),
    )
    v2 = client.post(f"/api/content/{draft['content_id']}/revise", headers=auth(client, rep)).json()
    client.post(f"/api/content/{v2['content_id']}/submit", headers=auth(client, rep))

    body = client.get(URL, headers=auth(client, rep)).json()
    e = body["engagement"]
    # Few, fresh records: every rate is "too few to rate", the counts are still shown.
    conv = e["meeting_conversion"]
    assert conv["deliveries"] == 3 and conv["in_window"] == 3 and conv["denominator"] == 0
    assert conv["status"] == "too_few" and conv["rate"] is None
    req = e["request_conversion"]
    assert (req["requests"], req["pending"], req["withdrawn"]) == (1, 0, 0)
    assert (req["numerator"], req["denominator"], req["status"]) == (1, 1, "too_few")
    states = {s["key"]: s["value"] for s in e["meetings"]["states"]}
    assert e["meetings"]["scheduled"] == 4
    assert e["meetings"]["linked"] == 1 and e["meetings"]["rep_initiated"] == 3
    assert states == {
        "waiting": 1,
        "accepted": 0,
        "declined": 0,
        "cancelled": 1,
        "cancelled_opt_out": 0,
        "held": 1,
        "no_show": 0,
        "no_outcome": 1,
    }
    completion = e["meetings"]["completion"]
    assert (completion["numerator"], completion["denominator"]) == (1, 2)
    assert completion["status"] == "too_few"
    closure = e["follow_ups"]["closure"]
    assert (closure["numerator"], closure["denominator"], closure["status"]) == (1, 2, "too_few")
    stages = {s["key"]: s["value"] for s in e["quality"]["stages"]}
    assert e["quality"]["deliveries"] == 3
    assert stages == {
        "delivered": 1,
        "answered": 1,
        "positive": 0,
        "meeting_scheduled": 1,
        "meeting_held": 0,
    }
    assert e["quality"]["denominator"] == 0 and e["quality"]["status"] == "too_few"

    t = body["time_saved"]
    volumes = {a["key"]: a["volume"] for a in t["activities"]}
    assert volumes == {
        "find_hcps": 3,
        "prepare_proposal": 1,
        "find_material": 3,
        "mlr_effort": 1,
        "coordinate_meeting": 4,
        "record_outcome": 1,
    }
    assert t["total_minutes"] == 17 * 3 + 60 + 13 * 3 + 35 + 17 * 4 + 11 == 264
    assert t["total_hours"] == 4.4 and t["synthetic"] is True
    assert "Not a measured result" in t["note"] and "synthetic" in t["note"]
    # MLR turnaround is reported apart and adds nothing to the estimate.
    assert body["mlr_turnaround"]["decided"] >= 1 and "mlr" not in volumes

    # An administrator sees every representative's work, never less.
    admin = client.get(URL, headers=auth(client, "admin")).json()
    assert admin["scope"] == "all" and admin["time_saved"]["total_minutes"] >= 264


def test_customer_measured_values_replace_defaults_and_are_labelled(env):
    client, db, rep, _, _ = env
    values = {k: dict(v) for k, v in engine_config.DEFAULTS["mr_time_saved_minutes"].items()}
    values["find_hcps"]["manual"] = 30
    r = client.put(
        "/api/admin/config/mr_time_saved_minutes",
        json={"value": values},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 200, r.text
    t = client.get(URL, headers=auth(client, rep)).json()["time_saved"]
    row = next(a for a in t["activities"] if a["key"] == "find_hcps")
    assert row["sources"] == {"manual": "customer_measured", "platform": "default_estimate"}
    assert t["values_customer_measured"] == 1 and t["total_minutes"] == 264 + 10 * 3
    bad = {k: v for k, v in values.items() if k != "record_outcome"}
    r = client.put(
        "/api/admin/config/mr_time_saved_minutes",
        json={"value": bad},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 422
    client.put(
        "/api/admin/config/mr_time_saved_minutes",
        json={"value": engine_config.DEFAULTS["mr_time_saved_minutes"]},
        headers=auth(client, "admin"),
    )


def test_ranges_are_validated_and_an_empty_range_counts_nothing(env):
    client, db, rep, _, _ = env
    today = clock.get_today(db)
    for q in (
        f"?since={today}&until={today - timedelta(days=1)}",
        f"?since={today - timedelta(days=400)}&until={today}",
    ):
        r = client.get(URL + q, headers=auth(client, rep))
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_range"
    past = today - timedelta(days=200)
    body = client.get(
        URL + f"?since={past}&until={past + timedelta(days=5)}", headers=auth(client, rep)
    ).json()
    assert (
        body["time_saved"]["total_minutes"] == 0
        and body["engagement"]["quality"]["deliveries"] == 0
    )


def test_only_representatives_and_administrators_read_it(env):
    client, _, _, _, _ = env
    for who in ("cm01", "compliance1", "hcp0001", "pat00001"):
        assert client.get(URL, headers=auth(client, who)).status_code == 403


def test_meeting_states_are_exclusive():
    now = utcnow()

    def t(**kw):
        base = {"kind": "meeting", "status": "scheduled", "scheduled_at": now + timedelta(days=1)}
        return HcpTask(**{**base, **kw})

    assert commercial.meeting_state(t(), now) == "waiting"
    assert commercial.meeting_state(t(hcp_response="accepted"), now) == "accepted"
    assert (
        commercial.meeting_state(t(status="cancelled", outcome="declined_by_hcp"), now)
        == "declined"
    )
    assert (
        commercial.meeting_state(t(status="cancelled", outcome="hcp_opted_out"), now)
        == "cancelled_opt_out"
    )
    assert commercial.meeting_state(t(status="done", outcome="no_response"), now) == "no_show"
    assert (
        commercial.meeting_state(
            t(scheduled_at=now - timedelta(hours=1), hcp_response="accepted"), now
        )
        == "no_outcome"
    )

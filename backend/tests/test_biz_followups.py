"""Business-side follow-ups (2026-11-08):

- BIZ-01: a meeting has a length, chosen when booking, used by the calendar file;
- BIZ-09: a meeting booked from an HCP request names it, and the measures read that link;
- BIZ-03: administrator-wide views leave out a switched-off domain, and demo data is generated
  only for the enabled ones;
- BIZ-11: territories, who covers them and cross-territory requests survive a demo reset.
"""

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import func, select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import (
    CrossTerritoryRequest,
    HcpTask,
    Interaction,
    Patient,
    RepHcp,
    RepTerritory,
    Territory,
    User,
)

REASON = "Owner decision for the demonstration (synthetic)."


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=61, n_patients=60, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    yield ApiClient(app), db, db.get(User, rep_id).username, hcp_user.hcp_id
    app.dependency_overrides.clear()
    db.close()


def book(client, rep, hcp_id, when, **extra):
    return client.post(
        "/api/hcp-work",
        json={"hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss", "scheduled_at": when,
              "timezone": "UTC", "mode": "in_person", **extra},
        headers=auth(client, rep),
    )  # fmt: skip


# --- BIZ-01 -----------------------------------------------------------------------------------


def test_meeting_length_is_chosen_and_used_by_the_calendar_file(env):
    client, db, rep, hcp_id = env
    r = book(client, rep, hcp_id, "2071-05-04T10:00", duration_minutes=45)
    assert r.status_code == 201, r.text
    assert r.json()["duration_minutes"] == 45
    cal = client.get(f"/api/me/meetings/{r.json()['id']}/calendar", headers=auth(client, "hcp0001"))
    assert cal.status_code == 200 and "DURATION:PT45M" in cal.text
    seen = client.get("/api/me/meetings", headers=auth(client, "hcp0001")).json()
    items = seen["items"] if isinstance(seen, dict) else seen
    assert next(m for m in items if m["id"] == r.json()["id"])["duration_minutes"] == 45


def test_meeting_length_defaults_to_30_and_only_listed_lengths_are_accepted(env):
    client, db, rep, hcp_id = env
    r = book(client, rep, hcp_id, "2072-05-04T10:00")
    assert r.status_code == 201 and r.json()["duration_minutes"] == 30
    assert book(client, rep, hcp_id, "2073-05-04T10:00", duration_minutes=20).status_code == 422
    assert book(client, rep, hcp_id, "2073-05-04T10:00", duration_minutes=500).status_code == 422
    # A meeting from before lengths existed reads as 30 minutes.
    t = db.get(HcpTask, r.json()["id"])
    t.duration_minutes = None
    db.commit()
    cal = client.get(f"/api/me/meetings/{t.id}/calendar", headers=auth(client, "hcp0001"))
    assert "DURATION:PT30M" in cal.text


# --- BIZ-09 -----------------------------------------------------------------------------------


def test_a_meeting_booked_from_a_request_names_it_and_counts_by_that_link(env):
    client, db, rep, hcp_id = env
    request = HcpTask(
        hcp_id=hcp_id, kind="hcp_request", status="open", intent="request_meeting",
        reason="Asked for a meeting", owner_user_id=db.scalar(select(User.id).where(
            User.username == rep)), created_by_role="hcp",
    )  # fmt: skip
    db.add(request)
    db.commit()
    r = book(client, rep, hcp_id, "2074-05-04T10:00", source_task_id=request.id)
    assert r.status_code == 201, r.text
    meeting = db.get(HcpTask, r.json()["id"])
    assert meeting.answers_task_id == request.id and r.json()["answers_task_id"] == request.id
    assert db.get(HcpTask, request.id).status == "done"
    # The link is what counts, not the recommendation id (none here).
    assert meeting.nba_id is None and request.nba_id is None
    body = client.get("/api/insights/commercial", headers=auth(client, rep)).json()
    conv = body["engagement"]["request_conversion"]
    assert conv["denominator"] >= 1 and conv["numerator"] >= 1


# --- BIZ-03 -----------------------------------------------------------------------------------


def switch(client, care: bool, pharma: bool):
    r = client.put(
        "/api/admin/institution",
        json={"domains": {"care": care, "pharma": pharma}, "reason": REASON},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 200, r.text


def test_admin_views_leave_out_a_switched_off_domain(env):
    client, _, _, _ = env
    admin = auth(client, "admin")
    try:
        switch(client, care=True, pharma=False)
        o = client.get("/api/analytics/overview", headers=admin).json()
        assert o["domains_off"] == ["pharma"]
        rec = o["recommendations"]
        assert all(r["target_type"] != "HCP" for r in rec["by_status"] + rec["mix"])
        assert all(r["target_type"] != "HCP" for r in o["engagement"]["by_channel"])
        assert o["hcps"]["by_segment"] == []
        assert all(not k.startswith("hcp_") for c in o["cycles"] for k in c["stats"])
        r = client.get("/api/analytics/learning?audience=HCP", headers=admin)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "domain_disabled"
        assert (
            client.get("/api/analytics/learning?audience=PATIENT", headers=admin).status_code == 200
        )
        models = client.get("/api/analytics/models", headers=admin).json()
        assert all(not m["name"].startswith("hcp") for m in models["models"])
        ops = client.get("/api/insights/operations", headers=admin).json()
        assert all(w["role"] not in ("medical_rep", "compliance") for w in ops["workload"])
        sim = client.get("/api/insights/simulation", headers=admin).json()
        assert "hcps" not in sim["funnel"] and sim["domains_off"] == ["pharma"]

        switch(client, care=False, pharma=True)
        o = client.get("/api/analytics/overview", headers=admin).json()
        assert o["domains_off"] == ["care"]
        assert all(r["target_type"] != "PATIENT" for r in o["recommendations"]["by_status"])
        assert o["adherence"]["current"] == [] and o["adherence"]["patients_by_risk"] == {}
        assert o["engagement"]["like_for_like"] == []
        assert client.get("/api/analytics/holdout", headers=admin).status_code == 409
        ops = client.get("/api/insights/operations", headers=admin).json()
        assert all(w["role"] != "care_manager" for w in ops["workload"])
        sim = client.get("/api/insights/simulation", headers=admin).json()
        assert "patients" not in sim["funnel"]
        assert all(c["mean_pdc"] is None for c in sim["cycles"])
    finally:
        switch(client, care=True, pharma=True)
    o = client.get("/api/analytics/overview", headers=admin).json()
    assert o["domains_off"] == [] and o["hcps"]["by_segment"]


@pytest.mark.parametrize("off", ["pharma", "care"])
def test_demo_data_is_generated_only_for_enabled_domains(off):
    db = new_session()
    generate(db, GenConfig(seed=67, n_patients=60, n_hcps=16, n_reps=2, n_care_managers=1,
                           domains_off=frozenset({off})))  # fmt: skip
    db.commit()
    hcp_touches = db.scalar(
        select(func.count()).select_from(Interaction).where(Interaction.target_type == "HCP")
    )
    patients = db.scalar(select(func.count()).select_from(Patient))
    rep_links = db.scalar(select(func.count()).select_from(RepHcp))
    if off == "pharma":
        assert hcp_touches == 0 and rep_links == 0 and patients == 60
    else:
        assert patients == 0 and hcp_touches > 0 and rep_links > 0
    cycle.run(db)  # an engine cycle still runs on what was generated
    db.commit()
    db.close()


# --- BIZ-11 -----------------------------------------------------------------------------------


def test_territories_and_cross_territory_requests_survive_a_demo_reset(env):
    client, db, rep, hcp_id = env
    admin = auth(client, "admin")
    made = client.post("/api/territories", json={"place": "IN-KA", "name": "Karnataka demo"},
                       headers=admin)  # fmt: skip
    assert made.status_code == 201, made.text
    tid = made.json()["territory_id"] if "territory_id" in made.json() else "IN-KA"
    other = "rep02" if rep == "rep01" else "rep01"
    other_id = db.scalar(select(User.id).where(User.username == other))
    assert client.put(f"/api/territories/{tid}/reps", json={"rep_user_id": other_id,
                      "covers": True}, headers=admin).status_code == 200  # fmt: skip
    req = client.post("/api/territory-requests", json={"hcp_id": hcp_id,
                      "reason": "Covering a conference visit (synthetic)."},
                      headers=auth(client, other))  # fmt: skip
    assert req.status_code == 201, req.text
    before = {
        "territory": db.get(Territory, tid).name,
        "requests": db.scalar(select(func.count()).select_from(CrossTerritoryRequest)),
    }
    reset = client.post(
        "/api/admin/reset",
        json={"confirm": "RESET DEMO DATA", "patients": 60, "hcps": 16},
        headers=admin,
    )
    assert reset.status_code == 200, reset.text
    db.expire_all()
    client.__dict__["_tokens"].clear()
    assert db.get(Territory, tid) is not None and db.get(Territory, tid).name == before["territory"]
    new_other = db.scalar(select(User.id).where(User.username == other))
    assert db.get(RepTerritory, (new_other, tid)) is not None
    kept = db.scalars(select(CrossTerritoryRequest)).all()
    assert len(kept) == before["requests"]
    assert all(k.requested_by_user_id == new_other for k in kept if k.hcp_id == hcp_id)

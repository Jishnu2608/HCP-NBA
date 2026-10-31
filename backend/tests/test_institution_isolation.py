"""The institutional model and data isolation (BIZ-03, owner decisions 2026-10-31).

- Care data for pharma users is off by default: the representative's HCP 360 says why and
  shows no panel adherence, and the engine neither scores nor explains HCP outreach with it.
  Pharma data for the care team (prescriber engagement context) is off by default too.
- Only an administrator turns sharing on, with a stated reason; the change is audited. When on,
  only the de-identified groups (at least the minimum size) are shown.
- Either domain can be switched off; its pages and API stop answering for every account, and
  sharing ends. At least one domain stays on."""

import json

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core import institution
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, EngineCycle, InstitutionSetting, Nba, RepHcp, User
from app.models.enums import TargetType

BASIS = "Data-sharing agreement DSA-2026-07 signed by both parties; DPO approval recorded."


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=53, n_patients=200, n_hcps=20, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    rep = db.scalar(select(User).where(User.username == "rep01"))
    hcp_id = db.scalar(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id))
    yield ApiClient(app), db, hcp_id
    app.dependency_overrides.clear()
    db.close()


def change(client, body, who="admin"):
    return client.put("/api/admin/institution", json=body, headers=auth(client, who))


def restore(client):
    change(
        client,
        {
            "domains": {"care": True, "pharma": True},
            "care_data_for_pharma": False,
            "pharma_data_for_care": False,
            "reason": "Restore the defaults after the test.",
        },
    )


def reason_codes(db, cycle_id, target_type) -> list[str]:
    rows = db.scalars(
        select(Nba).where(Nba.cycle_id == cycle_id, Nba.target_type == target_type)
    ).all()
    return [r["code"] for n in rows for r in (n.reason_codes or [])]


# --- Defaults and authority -------------------------------------------------------------------


def test_defaults_both_domains_on_and_nothing_shared(env):
    client, db, hcp_id = env
    r = client.get("/api/admin/institution", headers=auth(client, "admin"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["domains"] == {"care": True, "pharma": True}
    assert body["care_data_for_pharma"] is False and body["pharma_data_for_care"] is False
    profile = client.get(f"/api/hcps/{hcp_id}", headers=auth(client, "rep01")).json()
    assert profile["panel_adherence"] is None
    assert "legal, contractual, consent and governance basis" in profile["panel_adherence_disabled"]


def test_only_an_administrator_changes_the_settings(env):
    client, _, _ = env
    for who in ("rep01", "cm01", "compliance1", "hcp0001", "pat00001"):
        assert client.get("/api/admin/institution", headers=auth(client, who)).status_code == 403
        r = change(client, {"care_data_for_pharma": True, "reason": BASIS}, who)
        assert r.status_code == 403, who


@pytest.mark.parametrize("reason", [None, "", "   ", "too short"])
def test_a_reason_is_required(env, reason):
    client, db, _ = env
    r = change(client, {"care_data_for_pharma": True, "reason": reason})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "reason_required"
    assert db.get(InstitutionSetting, "care_data_for_pharma") is None


# --- Care data for pharma ----------------------------------------------------------------------


def test_the_engine_uses_no_care_data_for_hcps_while_sharing_is_off(env):
    _, db, _ = env
    cycle.run(db)
    db.commit()
    latest = db.scalar(select(EngineCycle).order_by(EngineCycle.id.desc()))
    assert latest.stats.get("hcp_panel_signal", 0) == 0
    assert "panel_adherence" not in reason_codes(db, latest.id, TargetType.HCP)
    assert "prescriber_education" not in reason_codes(db, latest.id, TargetType.PATIENT)


def test_enabling_with_a_basis_is_audited_and_shows_only_de_identified_groups(env):
    client, db, hcp_id = env
    r = change(client, {"care_data_for_pharma": True, "reason": BASIS})
    assert r.status_code == 200, r.text
    assert r.json()["care_data_for_pharma"] is True
    assert r.json()["last_change"]["care_data_for_pharma"]["reason"] == BASIS
    entry = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "institution_setting_changed")
        .order_by(AuditLog.id.desc())
    )
    assert entry.actor_role == "admin" and entry.reason == BASIS and entry.ts is not None
    assert entry.detail["previous"]["care_data_for_pharma"] is False
    assert entry.detail["new"]["care_data_for_pharma"] is True
    profile = client.get(f"/api/hcps/{hcp_id}", headers=auth(client, "rep01")).json()
    panel = profile["panel_adherence"]
    assert profile["panel_adherence_disabled"] is None and panel["min_cohort"] >= 11
    for m in panel["measures"]:
        assert m["suppressed"] or m["patients"] >= panel["min_cohort"]
    flat = json.dumps(panel)
    assert "PAT_" not in flat and "patient_id" not in flat
    restore(client)


# --- Domains -----------------------------------------------------------------------------------


def test_switching_pharma_off_closes_its_pages_and_api_and_ends_sharing(env):
    client, db, hcp_id = env
    change(client, {"care_data_for_pharma": True, "reason": BASIS})
    r = change(client, {"domains": {"pharma": False}, "reason": "Hospital-only deployment."})
    assert r.status_code == 200, r.text
    assert r.json()["care_data_for_pharma"] is False
    rep = client.get("/api/nba", headers=auth(client, "rep01"))
    assert rep.status_code == 403 and rep.json()["detail"]["code"] == "domain_disabled"
    me = client.get("/api/auth/me", headers=auth(client, "rep01")).json()
    assert me["domain_disabled"] == "pharma"
    assert not any(p.startswith(("hcp:", "nba:review:hcp")) for p in me["permissions"])
    admin = auth(client, "admin")
    assert client.get(f"/api/hcps/{hcp_id}", headers=admin).status_code == 403
    listed = client.get("/api/nba?limit=200", headers=admin).json()["items"]
    assert listed and all(n["target_type"] == TargetType.PATIENT for n in listed)
    hcp = auth(client, "hcp0001")
    assert client.get("/api/me/inbox", headers=hcp).status_code == 403
    assert client.get("/api/me/meetings", headers=hcp).status_code == 403
    assert client.get("/api/me/consultations", headers=hcp).status_code == 200
    assert client.get("/api/insights/hcp", headers=hcp).json()["by_product"] is None
    # Sharing needs both domains.
    r = change(client, {"care_data_for_pharma": True, "reason": BASIS})
    assert r.status_code == 422
    cycle.run(db)
    db.commit()
    latest = db.scalar(select(EngineCycle).order_by(EngineCycle.id.desc()))
    assert not db.scalar(
        select(Nba).where(Nba.cycle_id == latest.id, Nba.target_type == TargetType.HCP)
    )
    restore(client)


def test_switching_care_off_closes_its_pages_and_api(env):
    client, db, _ = env
    r = change(client, {"domains": {"care": False}, "reason": "Pharma-only deployment."})
    assert r.status_code == 200, r.text
    for who in ("cm01", "pat00001"):
        res = client.get("/api/nba", headers=auth(client, who))
        assert res.status_code == 403 and res.json()["detail"]["code"] == "domain_disabled"
    admin = auth(client, "admin")
    assert client.get("/api/patients", headers=admin).status_code == 403
    listed = client.get("/api/nba?limit=200", headers=admin).json()["items"]
    assert all(n["target_type"] == TargetType.HCP for n in listed)
    hcp = auth(client, "hcp0001")
    assert client.get("/api/me/consultations", headers=hcp).status_code == 403
    assert client.get("/api/me/meetings", headers=hcp).status_code == 200
    cycle.run(db)
    db.commit()
    latest = db.scalar(select(EngineCycle).order_by(EngineCycle.id.desc()))
    assert not db.scalar(
        select(Nba).where(Nba.cycle_id == latest.id, Nba.target_type == TargetType.PATIENT)
    )
    restore(client)


def test_at_least_one_domain_stays_on(env):
    client, _, _ = env
    r = change(client, {"domains": {"care": False, "pharma": False}, "reason": "Switch off both."})
    assert r.status_code == 422
    assert institution.DEFAULTS["domains"] == {"care": True, "pharma": True}

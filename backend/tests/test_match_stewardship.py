"""Record matching (2026-11-08): a data steward accepts or rejects records the rules did not
merge, for HCPs and for the patient-side demonstration. Decisions are stored and audited, laid
over the computed matches, and never edit a profile. Patient output is minimised."""

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import func, select

from app import cycle, unify, unify_patients
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Hcp, MatchDecision, Patient


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=97, n_patients=300, n_hcps=60, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def summary(client, domain="hcp", who="admin"):
    return client.get(f"/api/unification?domain={domain}", headers=auth(client, who))


def decide(client, body, who="admin"):
    return client.post("/api/unification/decisions", json=body, headers=auth(client, who))


def first(items, status):
    return next(m for m in items if m["status"] == status)


def profile_rows(db):
    return [(h.hcp_id, h.npi, h.last_name, h.first_name) for h in db.scalars(select(Hcp))] + [
        (p.patient_id, p.first_name, p.last_name, p.birth_date) for p in db.scalars(select(Patient))
    ]


def test_patient_rules_match_truth_and_never_merge_ambiguity(env):
    _, db = env
    patients, matches = unify_patients.resolve(db)
    assert {m.status for m in matches} >= {"merged", "unmatched"}
    for m in matches:
        if m.status == "merged":
            assert m.patient_id == m.record.truth
        if m.status == "ambiguous":
            assert m.patient_id is None and len(m.candidates) > 1
        if m.status == "unmatched" and m.record.truth is None:
            assert m.patient_id is None
    assert [m.status for m in unify_patients.resolve(db)[1]] == [m.status for m in matches]


def test_patient_output_is_minimised(env):
    client, db = env
    body = summary(client, "patient").json()
    assert body["domain"] == "patient" and body["records"]
    names = {f"{p.first_name} {p.last_name}" for p in db.scalars(select(Patient))}
    for m in body["exceptions"]:
        assert set(m) >= {"name_in_source", "birth_year", "zip3", "candidates"}
        assert "birth_date" not in m and "zip" not in m
        assert m["name_in_source"] not in names
        assert m["zip3"] is None or len(m["zip3"]) == 3


@pytest.mark.parametrize("domain", ["hcp", "patient"])
def test_steward_accepts_rejects_and_reopens_without_editing_profiles(env, domain):
    client, db = env
    before = profile_rows(db)
    items = summary(client, domain).json()["exceptions"]
    held = next((m for m in items if m["status"] in ("review", "ambiguous")), None)
    if held is None:
        pytest.skip(f"no held {domain} record in this world")
    key = {"domain": domain, "source": held["source"], "source_key": held["source_key"]}
    # Accepting needs one of the record's candidates.
    wrong = decide(client, {**key, "decision": "accepted", "target_id": "NOPE_1"})
    assert wrong.status_code == 422
    target = held["candidates"][0]
    ok = decide(client, {**key, "decision": "accepted", "target_id": target})
    assert ok.status_code == 200, ok.text
    row = next(m for m in ok.json()["exceptions"] if m["source_key"] == held["source_key"])
    assert row["status"] == "steward_merged" and row["rule_status"] == held["status"]
    id_field = "hcp_id" if domain == "hcp" else "patient_id"
    assert row[id_field] == target and row["decided_by"]
    # Replacing it with a rejection, then reopening: the rules' result stands again.
    rej = decide(client, {**key, "decision": "rejected"})
    row = next(m for m in rej.json()["exceptions"] if m["source_key"] == held["source_key"])
    assert row["status"] == "steward_rejected" and row[id_field] is None
    assert db.scalar(select(func.count()).select_from(MatchDecision)) >= 1
    back = client.post("/api/unification/decisions/reopen", json=key, headers=auth(client, "admin"))
    assert back.status_code == 200
    row = next(m for m in back.json()["exceptions"] if m["source_key"] == held["source_key"])
    assert row["status"] == held["status"]
    again = client.post(
        "/api/unification/decisions/reopen", json=key, headers=auth(client, "admin")
    )
    assert again.status_code == 404
    actions = [
        a.action
        for a in db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == f"{domain}:{key['source']}:{key['source_key']}"
            )
        )
    ]
    assert actions.count("match_decided") == 2 and actions.count("match_reopened") == 1
    assert profile_rows(db) == before  # nothing about any profile changed


def test_rule_merged_records_and_unknown_records_cannot_be_decided(env):
    client, _ = env
    items = summary(client, "hcp").json()
    hcps, matches = unify.resolve(env[1])
    merged = next(m for m in matches if m.status == "merged")
    body = {"domain": "hcp", "source": merged.record.source, "source_key": merged.record.key,
            "decision": "rejected"}  # fmt: skip
    assert decide(client, body).status_code == 409
    assert decide(client, {**body, "source_key": "NOPE-1"}).status_code == 404
    unmatched = first(items["exceptions"], "unmatched")
    key = {"source": unmatched["source"], "source_key": unmatched["source_key"]}
    rej = decide(client, {"domain": "hcp", **key, "decision": "rejected"})
    assert rej.status_code == 200


def test_only_stewards_see_or_decide(env):
    client, _ = env
    for who in ("rep01", "cm01", "hcp0001", "pat00001"):
        for domain in ("hcp", "patient"):
            assert summary(client, domain, who).status_code == 403
        body = {"domain": "patient", "source": "pharmacy", "source_key": "MBR-00001",
                "decision": "rejected"}  # fmt: skip
        assert decide(client, body, who).status_code == 403

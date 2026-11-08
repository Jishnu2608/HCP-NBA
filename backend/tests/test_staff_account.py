"""Staff see their own account (2026-11-08): verification and who brought them in. Care
managers, representatives, Compliance and administrators; never HCPs or patients, and never
anyone else's account."""

import pytest
from conftest import ApiClient, as_user, auth, new_session, onboard

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=93, n_patients=40, n_hcps=16, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


KEYS = {
    "name", "email", "role", "role_label", "account_state", "email_verified",
    "professionally_verified", "verification_source", "professionally_verified_at", "source",
    "location", "invited_by", "lineage", "created_at", "last_login_at",
}  # fmt: skip


@pytest.mark.parametrize("username", ["cm01", "rep01", "admin"])
def test_staff_see_their_own_account(env, username):
    client, _ = env
    r = client.get("/api/me/account", headers=auth(client, username))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == KEYS
    assert body["email"].startswith(username) or username == "admin"
    assert "password" not in str(body).lower()


def test_an_invited_care_manager_sees_who_brought_them_in(env):
    client, _ = env
    s = onboard(client, "account.cm@example.org", "care_manager", name="Cora Chain")
    body = client.get("/api/me/account", headers=as_user(s)).json()
    assert body["name"] == "Cora Chain" and body["source"] == "invitation"
    assert [p["role"] for p in body["lineage"]] == ["admin", "care_manager"]
    assert body["invited_by"]["role"] == "admin"
    assert body["email_verified"] is True


@pytest.mark.parametrize("username", ["hcp0001", "pat00001"])
def test_hcps_and_patients_use_their_own_pages(env, username):
    client, _ = env
    assert client.get("/api/me/account", headers=auth(client, username)).status_code == 403


def test_no_account_without_a_session(env):
    client, _ = env
    assert client.get("/api/me/account").status_code == 401

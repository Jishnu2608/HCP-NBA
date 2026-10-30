"""The API for native (mobile) clients: a bearer-token session on the same session table,
`/api/v1` paths, and Idempotency-Key on create requests. A browser keeps its cookie session and
CSRF check unchanged."""

import pytest
from conftest import ADULT_DOB, DEMO_PASSWORD, PASSWORD, PATIENT_AGREEMENTS, new_session
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import HcpTask, IdempotencyRecord, RepHcp, User, UserSession

MOBILE = {"X-Client": "mobile"}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=31, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    # A phone: no cookie jar shared between calls, no CSRF cookie, on this computer (codes shown).
    client = TestClient(app, client=("127.0.0.1", 50001))
    yield client, db
    app.dependency_overrides.clear()
    db.close()


def _call(client, method, url, token=None, **kwargs):
    headers = {**MOBILE, **kwargs.pop("headers", {})}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = client.request(method, url, headers=headers, **kwargs)
    client.cookies.clear()
    return response


@pytest.fixture(scope="module")
def rep_token(env):
    client, _ = env
    r = _call(client, "POST", "/api/v1/auth/login",
              json={"email": "rep01@nba.demo", "password": DEMO_PASSWORD})  # fmt: skip
    assert r.status_code == 200, r.text
    assert "set-cookie" not in r.headers  # the token is in the body, never a cookie
    session = r.json()["session"]
    assert session["token_type"] == "bearer" and session["expires_in"] > 0
    pending = r.json()["user"]["pending_consents"]
    if pending:
        ok = _call(client, "POST", "/api/v1/privacy/accept", session["token"],
                   json={"kinds": pending})  # fmt: skip
        assert ok.status_code == 200, ok.text
    return session["token"]


def test_a_bearer_session_lives_in_the_session_table(env, rep_token):
    client, db = env
    me = _call(client, "GET", "/api/v1/auth/me", rep_token)
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "rep01@nba.demo"
    assert db.scalar(select(UserSession.client).order_by(UserSession.id.desc())) == "mobile"
    # The same API under both paths.
    assert _call(client, "GET", "/api/auth/me", rep_token).json() == me.json()
    # A mobile token is a bearer token only: as a browser cookie it opens nothing.
    as_cookie = client.get("/api/auth/me", headers={"Cookie": f"nba_session={rep_token}"})
    client.cookies.clear()
    assert as_cookie.status_code == 401


def test_a_browser_request_still_needs_the_csrf_token(env, rep_token):
    client, _ = env
    # Any cookie makes it a browser request: the double-submit check applies again.
    forged = _call(client, "POST", "/api/auth/logout", rep_token, headers={"Cookie": "x=1"})
    assert forged.status_code == 403
    assert forged.json()["detail"]["code"] == "csrf_failed"
    # A plain cross-site form post (no custom header, no token) is refused too.
    plain = client.post("/api/auth/login", json={"email": "rep01@nba.demo", "password": "x"})
    assert plain.status_code == 403


def test_a_mobile_sign_up_verifies_with_the_token_in_the_body(env):
    client, _ = env
    body = {
        "name": "Ana Mobile", "email": "ana.mobile@example.org", "date_of_birth": ADULT_DOB,
        "password": PASSWORD, "confirm_password": PASSWORD, **PATIENT_AGREEMENTS,
    }  # fmt: skip
    r = _call(client, "POST", "/api/v1/auth/signup", json=body)
    assert r.status_code == 201, r.text
    assert "set-cookie" not in r.headers
    verification, code = r.json()["verification_token"], r.json()["dev_otp"]
    done = _call(client, "POST", "/api/v1/auth/verify-otp", verification, json={"code": code})
    assert done.status_code == 200, done.text
    token = done.json()["session"]["token"]
    assert _call(client, "GET", "/api/v1/auth/me", token).status_code == 200


def test_sign_out_revokes_the_bearer_token(env):
    client, _ = env
    r = _call(client, "POST", "/api/v1/auth/login",
              json={"email": "cm01@nba.demo", "password": DEMO_PASSWORD})  # fmt: skip
    token = r.json()["session"]["token"]
    assert _call(client, "POST", "/api/v1/auth/logout", token).status_code == 200
    assert _call(client, "GET", "/api/v1/auth/me", token).status_code == 401


def test_a_retried_create_returns_the_first_answer_and_creates_nothing_more(env, rep_token):
    client, db = env
    rep = db.scalar(select(User).where(User.username == "rep01"))
    hcp_id = db.scalar(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id))
    body = {"hcp_id": hcp_id, "kind": "follow_up", "reason": "Send the outcomes study",
            "due_date": "2099-01-05"}  # fmt: skip
    key = {"Idempotency-Key": "follow-up-7c1e"}
    before = db.scalar(select(func.count()).select_from(HcpTask))
    first = _call(client, "POST", "/api/v1/hcp-work", rep_token, json=body, headers=key)
    assert first.status_code == 201, first.text
    again = _call(client, "POST", "/api/v1/hcp-work", rep_token, json=body, headers=key)
    assert again.status_code == 201
    assert again.headers.get("idempotent-replayed") == "true"
    assert again.json() == first.json()
    assert db.scalar(select(func.count()).select_from(HcpTask)) == before + 1
    # The same key for a different request is a client bug: refused, nothing created.
    other = _call(client, "POST", "/api/v1/hcp-work", rep_token,
                  json={**body, "reason": "Something else"}, headers=key)  # fmt: skip
    assert other.status_code == 422
    assert other.json()["detail"]["code"] == "idempotency_key_reused"
    assert db.scalar(select(func.count()).select_from(HcpTask)) == before + 1
    bad = _call(client, "POST", "/api/v1/hcp-work", rep_token, json=body,
                headers={"Idempotency-Key": "has spaces"})  # fmt: skip
    assert bad.status_code == 400


def test_sign_in_answers_are_never_kept(env):
    client, db = env
    r = _call(client, "POST", "/api/v1/auth/login",
              json={"email": "rep02@nba.demo", "password": DEMO_PASSWORD},
              headers={"Idempotency-Key": "login-1"})  # fmt: skip
    assert r.status_code == 200
    assert not db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.key == "login-1"))

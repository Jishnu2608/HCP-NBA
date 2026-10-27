"""Changing one's own password while signed in (POST /api/auth/password): every role except
the administrator, the current password required, every session ended (this one included),
wrong attempts limited per account, audited and notified without ever recording a password."""

import logging
import secrets

import pytest
from conftest import ADMIN_LOGIN, DEMO_PASSWORD, ApiClient, cookie_header, login, new_session
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_password_reset import fresh_account

from app.auth import service
from app.core import ratelimit
from app.core.config import get_settings
from app.core.db import get_db
from app.core.permissions import Permission, permissions_for
from app.core.security import verify_password
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, User, UserSession
from app.models.enums import Role

URL = "/api/auth/password"
# Generated per run (no credential-like literal in the repository).
NEW_PASSWORD = f"Cp-{secrets.token_urlsafe(10)}4"
NON_ADMIN = [Role.PATIENT, Role.HCP, Role.CARE_MANAGER, Role.MEDICAL_REP, Role.COMPLIANCE]


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=79, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=2))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


class Mailbox:
    def __init__(self):
        self.messages = []

    def deliver(self, message):
        self.messages.append(message)


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox()
    monkeypatch.setattr(service, "get_mailer", lambda settings=None: box)
    return box


_counter = iter(range(10_000))


def account(db, role: str) -> User:
    user = fresh_account(db, role, f"pwchange{next(_counter)}")
    db.commit()
    return user


def session(client, email: str, password: str = DEMO_PASSWORD) -> str:
    response = login(client, email, password)
    assert response.status_code == 200, response.text
    token = response.cookies["nba_session"]
    # New accounts first accept the current legal documents, as the web app asks them to.
    pending = response.json()["user"]["pending_consents"]
    if pending:
        accepted = client.post(
            "/api/privacy/accept", json={"kinds": pending}, headers=cookie_header(nba_session=token)
        )
        assert accepted.status_code == 200, accepted.text
    return token


def change(client, token, current=DEMO_PASSWORD, password=NEW_PASSWORD, confirm=None, **extra):
    body = {
        "current_password": current,
        "password": password,
        "confirm_password": confirm or password,
    }
    return client.post(URL, json={**body, **extra}, headers=cookie_header(nba_session=token))


def me(client, token):
    return client.get("/api/auth/me", headers=cookie_header(nba_session=token))


def code_of(response) -> str:
    return response.json()["detail"]["code"]


def test_every_role_except_the_administrator_may_change_its_password():
    for role in NON_ADMIN:
        assert Permission.SELF_CREDENTIAL_CHANGE in permissions_for(role)
    assert Permission.SELF_CREDENTIAL_CHANGE not in permissions_for(Role.ADMIN)


@pytest.mark.parametrize("role", NON_ADMIN)
def test_change_ends_every_session_and_only_the_new_password_works(env, mailbox, role):
    client, db = env
    user = account(db, role)
    here, elsewhere = session(client, user.email), session(client, user.email)

    response = change(client, here)

    assert response.status_code == 200, response.text
    assert response.json() == {"changed": True, "signed_out": True}
    cleared = response.headers["set-cookie"]
    assert "nba_session=" in cleared and ("Max-Age=0" in cleared or "expires=" in cleared.lower())
    # This browser and every other one are signed out.
    assert me(client, here).status_code == 401
    assert me(client, elsewhere).status_code == 401
    db.refresh(user)
    assert db.scalar(select(UserSession).where(UserSession.user_id == user.id)) is None
    # Only the new password signs in.
    assert login(client, user.email, DEMO_PASSWORD).status_code == 401
    assert login(client, user.email, NEW_PASSWORD).status_code == 200
    assert verify_password(NEW_PASSWORD, user.password_hash)
    # Audited, with no password anywhere in the record.
    row = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "password_changed", AuditLog.entity_id == str(user.id)
        )
    )
    assert row is not None and row.detail == {"sessions_ended": True}
    # The owner is told, with what to do if it was not them.
    [notice] = [m for m in mailbox.messages if m["To"] == user.email]
    text = notice.get_body(("plain",)).get_content()
    assert "from your signed-in account" in text and "Forgot password?" in text
    assert "administrator" in text
    assert NEW_PASSWORD not in text and DEMO_PASSWORD not in text


def test_the_administrator_cannot_change_its_password_here(env, mailbox):
    client, db = env
    email, password = ADMIN_LOGIN
    token = session(client, email, password)
    before = db.scalar(select(User.password_hash).where(User.email == email))
    response = change(client, token, current=password)
    assert response.status_code == 403
    assert db.scalar(select(User.password_hash).where(User.email == email)) == before
    assert me(client, token).status_code == 200
    assert mailbox.messages == []


def test_signed_out_requests_are_refused(env):
    client, _ = env
    assert change(client, None).status_code == 401


def test_wrong_current_password_changes_nothing(env, mailbox):
    client, db = env
    user = account(db, Role.PATIENT)
    token = session(client, user.email)
    before = user.password_hash
    response = change(client, token, current="Not-the-password-1")
    assert response.status_code == 400 and code_of(response) == "wrong_password"
    db.refresh(user)
    assert user.password_hash == before
    assert me(client, token).status_code == 200  # still signed in
    assert (
        db.scalar(
            select(AuditLog).where(
                AuditLog.action == "password_change_failed", AuditLog.entity_id == str(user.id)
            )
        )
        is not None
    )
    assert mailbox.messages == []


@pytest.mark.parametrize(
    ("password", "confirm", "code"),
    [
        ("short1", None, "weak_password"),
        ("lettersonlypassword", None, "weak_password"),
        (NEW_PASSWORD, NEW_PASSWORD + "x", "password_mismatch"),
        (DEMO_PASSWORD, None, "password_reused"),
    ],
)
def test_new_password_rules(env, password, confirm, code):
    client, db = env
    user = account(db, Role.HCP)
    token = session(client, user.email)
    response = change(client, token, password=password, confirm=confirm)
    assert response.status_code == 422, response.text
    assert code_of(response) == code
    assert me(client, token).status_code == 200


def test_unknown_fields_are_refused(env):
    client, db = env
    user = account(db, Role.CARE_MANAGER)
    token = session(client, user.email)
    assert change(client, token, role="admin").status_code == 422


def test_csrf_header_is_required(env):
    client, db = env
    user = account(db, Role.MEDICAL_REP)
    token = session(client, user.email)
    plain = TestClient(app)
    body = {
        "current_password": DEMO_PASSWORD,
        "password": NEW_PASSWORD,
        "confirm_password": NEW_PASSWORD,
    }
    response = plain.post(URL, json=body, headers=cookie_header(nba_session=token))
    assert response.status_code == 403
    db.refresh(user)
    assert verify_password(DEMO_PASSWORD, user.password_hash)


def test_wrong_current_passwords_are_limited_per_account(env, monkeypatch):
    client, db = env
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    ratelimit.reset(db)
    db.commit()
    try:
        user = account(db, Role.COMPLIANCE)
        token = session(client, user.email)
        allowed, _ = ratelimit.LIMITS["password_change_account"]
        for _ in range(allowed):
            assert change(client, token, current="Guess-number-1").status_code == 400
        # Limited now, even with the right current password.
        response = change(client, token)
        assert response.status_code == 429
        db.refresh(user)
        assert verify_password(DEMO_PASSWORD, user.password_hash)
    finally:
        ratelimit.reset(db)
        db.commit()


def test_success_does_not_use_up_the_allowance(env, monkeypatch, mailbox):
    client, db = env
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    ratelimit.reset(db)
    db.commit()
    try:
        user = account(db, Role.PATIENT)
        token = session(client, user.email)
        assert change(client, token).status_code == 200
        assert not db.scalars(select(ratelimit.RateLimitHit)).all()
    finally:
        ratelimit.reset(db)
        db.commit()


def test_passwords_never_reach_the_logs(env, mailbox, caplog):
    client, db = env
    user = account(db, Role.HCP)
    token = session(client, user.email)
    caplog.set_level(logging.DEBUG)
    change(client, token, current="Wrong-current-9")
    change(client, session(client, user.email))
    for secret in (DEMO_PASSWORD, NEW_PASSWORD, "Wrong-current-9"):
        assert secret not in caplog.text

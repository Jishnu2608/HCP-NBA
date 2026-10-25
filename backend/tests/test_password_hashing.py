"""Password hashing cost and transparent upgrade of older hashes (audit FULL_AUDIT_v1, P3)."""

import hashlib
import secrets

import pytest
from conftest import ApiClient, new_session
from sqlalchemy import select

from app.core import security
from app.core.config import Settings, get_settings
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import User


def legacy_hash(password: str) -> str:
    """The format written before parameters were recorded (N=2^14)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def test_production_default_is_the_owasp_cost():
    assert Settings.model_fields["password_hash_log_n"].default == 17


def test_new_hashes_record_their_parameters_and_verify(monkeypatch):
    monkeypatch.setattr(get_settings(), "password_hash_log_n", 13)
    stored = security.hash_password("Correct-horse-9")
    scheme, n, r, p, *_ = stored.split("$")
    assert (scheme, n, r, p) == ("scrypt", str(2**13), "8", "1")
    assert security.verify_password("Correct-horse-9", stored)
    assert not security.verify_password("wrong", stored)
    assert not security.needs_rehash(stored)


def test_legacy_hashes_still_verify_and_are_flagged_for_upgrade(monkeypatch):
    monkeypatch.setattr(get_settings(), "password_hash_log_n", 17)
    old = legacy_hash("Correct-horse-9")
    assert security.verify_password("Correct-horse-9", old)
    assert security.needs_rehash(old)


@pytest.mark.parametrize(
    "stored",
    ["", "plain", "bcrypt$x$y", "scrypt$zz$11", "scrypt$1$8$1$00$00", "scrypt$9999999$8$1$00$00"],
)
def test_malformed_or_out_of_range_hashes_never_verify(stored):
    assert not security.verify_password("anything", stored)


def test_signing_in_upgrades_an_older_hash_without_changing_the_password(monkeypatch):
    db = new_session()
    generate(db, GenConfig(seed=91, n_patients=40, n_hcps=12, n_reps=1, n_care_managers=1))
    user = db.scalar(select(User).where(User.username == "cm01"))
    password = f"Pw-{secrets.token_urlsafe(10)}7"  # generated per run
    user.password_hash = legacy_hash(password)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        monkeypatch.setattr(get_settings(), "password_hash_log_n", 15)
        client = ApiClient(app)
        response = client.post("/api/auth/login", json={"email": user.email, "password": password})
        assert response.status_code == 200, response.text
        db.refresh(user)
        assert user.password_hash.split("$")[1] == str(2**15)
        # The same password still signs in, now against the upgraded hash.
        again = client.post("/api/auth/login", json={"email": user.email, "password": password})
        assert again.status_code == 200
    finally:
        app.dependency_overrides.clear()
        db.close()

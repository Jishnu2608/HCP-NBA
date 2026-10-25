"""Client addresses behind proxies, and rate limits that hold under concurrency (audit P1-03).

The client address used for limits is the direct peer unless that peer is a configured trusted
proxy (NBA_TRUSTED_PROXIES); only then is X-Forwarded-For read, from the right. These tests use
the real `client_ip` (test_ratelimit.py replaces it with a test header).
"""

import os
import threading
from datetime import timedelta

import pytest
from conftest import ADMIN_LOGIN, ApiClient, new_session
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app.auth.errors import AuthError
from app.core import ratelimit
from app.core.config import get_settings
from app.core.db import Base, get_db, make_engine
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import RateLimitHit
from app.models.tables import utcnow

PROXY = "10.1.0.5"


def request(peer: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return Request({"type": "http", "client": (peer, 5000), "headers": headers})


@pytest.fixture
def trusted(monkeypatch):
    def set_(value: str):
        monkeypatch.setattr(get_settings(), "trusted_proxies", value)

    set_("")
    return set_


def test_without_trusted_proxies_the_peer_is_the_client_and_headers_are_ignored(trusted):
    assert ratelimit.client_ip(request("198.51.100.7")) == "198.51.100.7"
    assert ratelimit.client_ip(request("198.51.100.7", "1.2.3.4")) == "198.51.100.7"


def test_a_trusted_proxy_passes_on_the_client_address(trusted):
    trusted("10.1.0.0/16")
    assert ratelimit.client_ip(request(PROXY, "203.0.113.9")) == "203.0.113.9"


def test_an_untrusted_peer_cannot_choose_its_address(trusted):
    trusted("10.1.0.0/16")
    assert ratelimit.client_ip(request("198.51.100.7", "203.0.113.9")) == "198.51.100.7"


def test_a_forged_header_behind_a_trusted_proxy_is_not_believed(trusted):
    """The client sent 'X-Forwarded-For: 1.2.3.4'; the proxy appended the real address."""
    trusted("10.1.0.0/16")
    assert ratelimit.client_ip(request(PROXY, "1.2.3.4, 203.0.113.9")) == "203.0.113.9"


def test_a_chain_of_trusted_proxies_is_walked_from_the_right(trusted):
    trusted("10.1.0.0/16, 172.16.0.0/12")
    chain = "6.6.6.6, 203.0.113.9, 172.16.4.4, 10.1.2.3"
    assert ratelimit.client_ip(request(PROXY, chain)) == "203.0.113.9"


@pytest.mark.parametrize("header", ["", "not-an-ip", "203.0.113.9, garbage"])
def test_a_missing_or_malformed_chain_falls_back_to_the_peer(trusted, header):
    trusted("10.1.0.0/16")
    assert ratelimit.client_ip(request(PROXY, header)) == PROXY


def test_ipv6_addresses_are_understood(trusted):
    trusted("fd00::/8")
    assert ratelimit.client_ip(request("fd00::1", "2001:db8::7")) == "2001:db8::7"


# --- End to end through the API, behind a trusted proxy ------------------------------------


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=72, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app, client=(PROXY, 443)), db
    app.dependency_overrides.clear()
    db.close()


@pytest.fixture
def limits(env, monkeypatch, trusted):
    _, db = env
    trusted("10.1.0.0/16")
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    clock = {"now": utcnow()}
    monkeypatch.setattr(ratelimit, "_now", lambda: clock["now"])
    ratelimit.reset(db)
    db.commit()
    yield clock
    ratelimit.reset(db)
    db.commit()


def login(client, email, password, client_address):
    return client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
        headers={"X-Forwarded-For": client_address},
    )


def test_two_people_behind_one_proxy_have_separate_limits(env, limits):
    client, _ = env
    email, password = ADMIN_LOGIN
    allowed, _ = ratelimit.LIMITS["login_fail_ip"]
    for n in range(allowed):
        login(client, f"user{n}@example.org", "Wrong-pass-123", "203.0.113.9")
    assert login(client, "x@example.org", "Wrong-pass-123", "203.0.113.9").status_code == 429
    # Someone else behind the same proxy is unaffected.
    assert login(client, email, password, "198.51.100.7").status_code == 200


def test_rotating_addresses_does_not_multiply_guesses_on_one_account(env, limits):
    client, _ = env
    email, password = ADMIN_LOGIN
    allowed, window = ratelimit.LIMITS["login_fail_email"]
    for n in range(allowed):
        assert login(client, email, "Guess-123", f"203.0.113.{n + 1}").status_code == 401
    assert login(client, email, "Guess-123", "203.0.113.200").status_code == 429
    limits["now"] += timedelta(seconds=window + 1)  # the window passes: recovered
    assert login(client, email, password, "203.0.113.201").status_code == 200


def test_a_forged_header_does_not_escape_the_limit(env, limits):
    client, _ = env
    allowed, _ = ratelimit.LIMITS["login_fail_ip"]
    for n in range(allowed):
        # The attacker varies the header it sends; the proxy appends its real address.
        login(client, f"u{n}@example.org", "Wrong-pass-123", f"9.9.9.{n}, 203.0.113.9")
    assert (
        login(client, "z@example.org", "Wrong-pass-123", "1.1.1.1, 203.0.113.9").status_code == 429
    )


def test_one_mailbox_cannot_be_flooded_from_many_addresses(env, limits):
    client, _ = env
    allowed, _ = ratelimit.LIMITS["otp_send_email"]
    target = "victim@example.org"
    codes = [
        client.post(
            "/api/auth/password-reset/request",
            json={"email": target},
            headers={"X-Forwarded-For": f"203.0.113.{n + 1}"},
        ).status_code
        for n in range(allowed + 1)
    ]
    assert codes[:allowed] == [202] * allowed and codes[-1] == 429


# --- Concurrency: exactly `allowed` attempts pass -----------------------------------------


def _engine(tmp_path):
    url = os.environ.get("NBA_TEST_DATABASE_URL", "")
    if url.startswith("postgresql"):
        return new_session().get_bind()
    engine = make_engine(f"sqlite:///{tmp_path / 'limits.db'}")
    Base.metadata.create_all(engine)
    return engine


def test_concurrent_attempts_never_exceed_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    engine = _engine(tmp_path)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    allowed, _ = ratelimit.LIMITS["signup_ip"]
    results: list[str] = []
    barrier = threading.Barrier(12)

    def attempt():
        with factory() as db:
            barrier.wait()
            try:
                ratelimit.consume(db, "signup_ip", "203.0.113.50")
                db.commit()
                results.append("ok")
            except AuthError:
                db.rollback()
                results.append("limited")

    threads = [threading.Thread(target=attempt) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == allowed and results.count("limited") == 12 - allowed
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(RateLimitHit)) == allowed

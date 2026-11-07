"""Rate limits for sign-in, sign-up, one-time codes and invitations.

Each counted attempt is a row in `rate_limit_hit` (bucket, keyed hash of the key, time),
so limits survive a restart and are shared by every server process using the database.
A limit is a sliding window: an attempt is refused while `limit` attempts already fall
inside the last `window` seconds, and the answer carries `Retry-After`.

Keys are chosen so that knowing someone's email is not enough to lock them out:

  sign-in failures   per email + client address (5 / 15 min), per address (20 / 15 min) and per
                     email across all addresses (20 / 15 min, so rotating addresses does not
                     multiply guesses); only failures count, and a successful sign-in clears its
                     email + address and email counters.
  sign-up            per address (5 / 15 min)
  code emails        per email + address (3 / 10 min) and per destination email whatever the
                     address (6 / hour), counted only when a code (or the equivalent notice) is
                     actually sent; the 30-second resend cool-down still applies on top
  code entry         per pending account (5 / 10 min), so a fresh code does not reset it
  invitation accept  per address (5 / 15 min); lookups per address (30 / 10 min); invitations
                     sent per inviter (30 / hour)

The keys themselves (addresses, emails) are never stored, only a keyed hash.

Client address (`client_ip`): the direct peer, unless that peer is a configured trusted proxy
(NBA_TRUSTED_PROXIES, comma-separated addresses or CIDR ranges). Only then is X-Forwarded-For
read, from the right, skipping trusted proxies; the first untrusted address is the client. A
header sent by anyone else is ignored, so a client cannot choose its own key.

Atomicity: on PostgreSQL every check and count for one key runs under a transaction-scoped
advisory lock, so concurrent requests cannot all pass a check before any is counted. SQLite
serialises writers itself; `consume` writes the attempt first there and then counts.
"""

import hashlib
import ipaddress
import random
from datetime import timedelta
from functools import lru_cache

from fastapi import Request
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.auth.errors import AuthError
from app.core.config import get_settings
from app.core.security import fingerprint
from app.models import RateLimitHit
from app.models.tables import utcnow

MINUTE = 60
# bucket -> (attempts allowed, window in seconds)
LIMITS: dict[str, tuple[int, int]] = {
    "login_fail_account": (5, 15 * MINUTE),
    "login_fail_ip": (20, 15 * MINUTE),
    "login_fail_email": (20, 15 * MINUTE),
    "signup_ip": (5, 15 * MINUTE),
    "otp_send": (3, 10 * MINUTE),
    # An administrator resending a pending registration's code (F8), per account.
    "admin_verification_resend": (3, 60 * MINUTE),
    "otp_send_email": (6, 60 * MINUTE),
    "otp_verify": (5, 10 * MINUTE),
    # Forgot password: requests per client address (the email + address limit is otp_send).
    "reset_request_ip": (10, 15 * MINUTE),
    # Wrong current passwords when changing the password while signed in, per account.
    "password_change_account": (5, 15 * MINUTE),
    # Health report PDFs (GET /api/me/report): each one is built from the whole record.
    "health_report_account": (10, 60 * MINUTE),
    # Content proposals created per account (security audit 7).
    "content_create": (20, 60 * MINUTE),
    # Privacy requests submitted per account (security audit 17).
    "privacy_request": (5, 24 * 60 * MINUTE),
    "invite_accept_ip": (5, 15 * MINUTE),
    "invite_lookup_ip": (30, 10 * MINUTE),
    "invite_create": (30, 60 * MINUTE),
    # AI generations requested per account.
    "ai_generate": (10, 10 * MINUTE),
    # Admin context-layer diagnostics: synthetic world builds and checks are not free.
    "ai_diagnostics": (30, 10 * MINUTE),
    # Admin diagnostics reads (sources, policy, health); health builds fixture contexts.
    "ai_diagnostics_read": (120, 10 * MINUTE),
    # Admin context evaluation runs: each runs the full synthetic scenario suite.
    "ai_evaluation": (10, 10 * MINUTE),
}
LONGEST = max(window for _, window in LIMITS.values())

MESSAGE = "Too many attempts. Please try again later."
PRUNE_PROBABILITY = 0.05


def _now():
    return utcnow()


@lru_cache(maxsize=8)
def _trusted_networks(setting: str) -> tuple:
    return tuple(
        ipaddress.ip_network(item, strict=False)
        for item in (part.strip() for part in setting.split(","))
        if item
    )


def _ip(value: str):
    try:
        return ipaddress.ip_address(value.strip().split("%")[0])
    except ValueError:
        return None


def _trusted(address, networks) -> bool:
    return address is not None and any(address in n for n in networks)


def client_ip(request: Request) -> str:
    """The client's address for rate limiting (see the module docstring)."""
    peer = request.client.host if request.client else "unknown"
    networks = _trusted_networks(get_settings().trusted_proxies)
    if not networks or not _trusted(_ip(peer), networks):
        return peer
    header = request.headers.get("x-forwarded-for", "")
    chain = [part for part in header.split(",") if part.strip()]
    for hop in reversed(chain):
        address = _ip(hop)
        if address is None:
            return peer  # a malformed chain proves nothing: use the peer
        if not _trusted(address, networks):
            return str(address)
    first = _ip(chain[0]) if chain else None
    return str(first) if first is not None else peer


def _hash(bucket: str, key: str) -> str:
    return fingerprint(f"{bucket}|{key}")


def _enabled() -> bool:
    return get_settings().rate_limit_enabled


def _serialize(db: Session, bucket: str, key: str) -> None:
    """PostgreSQL: one transaction at a time per bucket and key (released at commit)."""
    if db.get_bind().dialect.name != "postgresql":
        return
    digest = hashlib.sha256(_hash(bucket, key).encode()).digest()
    lock_id = int.from_bytes(digest[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": lock_id})


def lock(db: Session, bucket: str, key: str) -> None:
    """Serialises one transaction per bucket and key on PostgreSQL (released at commit), for
    business checks that must not race (patient-HCP connection quotas)."""
    _serialize(db, bucket, key)


def _count(db: Session, bucket: str, key: str, since):
    return db.execute(
        select(func.count(), func.min(RateLimitHit.ts)).where(
            RateLimitHit.bucket == bucket,
            RateLimitHit.key_hash == _hash(bucket, key),
            RateLimitHit.ts > since,
        )
    ).one()


def _refuse(oldest, window: int, now) -> AuthError:
    retry = max(1, int((oldest + timedelta(seconds=window) - now).total_seconds()) + 1)
    # Generic on purpose: nothing about which limit, which key, or whether an account exists.
    return AuthError(429, "rate_limited", MESSAGE, headers={"Retry-After": str(retry)})


# Buckets whose limits are deployment settings (patient-HCP connections, Master_Build rule 88).
CONFIGURED = {
    "connection_request": lambda s: (
        s.connection_request_burst,
        s.connection_request_burst_minutes * MINUTE,
    ),
    "hcp_directory": lambda s: (s.hcp_directory_searches_per_minute, MINUTE),
    "referral_create": lambda s: (s.referrals_per_day, 24 * 60 * MINUTE),
}


def longest() -> int:
    """The longest window in use: older attempts can be pruned."""
    settings = get_settings()
    return max(LONGEST, *(limit(settings)[1] for limit in CONFIGURED.values()))


def _limit(bucket: str) -> tuple[int, int]:
    if bucket in CONFIGURED:
        return CONFIGURED[bucket](get_settings())
    return LIMITS[bucket]


def check(db: Session, bucket: str, key: str) -> None:
    """Raises 429 if the limit for this key is already used up. Records nothing."""
    if not _enabled():
        return
    _serialize(db, bucket, key)
    allowed, window = _limit(bucket)
    now = _now()
    since = now - timedelta(seconds=window)
    count, oldest = _count(db, bucket, key, since)
    if count >= allowed:
        raise _refuse(oldest, window, now)


def record(db: Session, bucket: str, key: str) -> RateLimitHit | None:
    """Counts one attempt and returns it (for `forget`). The caller's transaction commits it."""
    if not _enabled():
        return None
    now = _now()
    # Old rows are also purged at start-up and after each sign-in; pruning here only now and then
    # keeps the table small without turning every attempt into a table-wide delete.
    if random.random() < PRUNE_PROBABILITY:
        db.execute(
            delete(RateLimitHit).where(RateLimitHit.ts <= now - timedelta(seconds=longest()))
        )
    hit = RateLimitHit(bucket=bucket, key_hash=_hash(bucket, key), ts=now)
    db.add(hit)
    db.flush()
    return hit


def consume(db: Session, bucket: str, key: str) -> None:
    """Count this attempt, refusing it (uncounted) when the limit is already used up. Atomic per
    key: PostgreSQL serialises on an advisory lock; on SQLite the attempt is written first, which
    takes the database write lock, and then counted."""
    if not _enabled():
        return
    if db.get_bind().dialect.name == "postgresql":
        check(db, bucket, key)
        record(db, bucket, key)
        return
    allowed, window = _limit(bucket)
    now = _now()
    row = RateLimitHit(bucket=bucket, key_hash=_hash(bucket, key), ts=now)
    db.add(row)
    db.flush()
    count, oldest = _count(db, bucket, key, now - timedelta(seconds=window))
    if count > allowed:
        db.delete(row)
        db.flush()
        raise _refuse(oldest, window, now)


def forget(db: Session, hits: list[RateLimitHit | None]) -> None:
    """Takes back attempts counted in advance (`record`) that turned out not to count."""
    ids = [h.id for h in hits if h is not None]
    if ids:
        db.execute(delete(RateLimitHit).where(RateLimitHit.id.in_(ids)))


def clear(db: Session, bucket: str, key: str) -> None:
    """Forget the attempts for this key (a successful sign-in clears its failures)."""
    if not _enabled():
        return
    db.execute(
        delete(RateLimitHit).where(
            RateLimitHit.bucket == bucket, RateLimitHit.key_hash == _hash(bucket, key)
        )
    )


def reset(db: Session) -> None:
    db.execute(delete(RateLimitHit))

import hashlib
import hmac
import secrets

# scrypt parameters. New hashes use N = 2**NBA_PASSWORD_HASH_LOG_N (17 by default, the OWASP
# recommendation of N=2^17, r=8, p=1) and record their parameters in the hash, so existing hashes
# keep working and are upgraded on the next successful sign-in (`needs_rehash`). Hashes written
# before parameters were recorded ("scrypt$salt$digest") used N=2^14.
_R, _P = 8, 1
_LEGACY_N = 2**14


def _cost() -> int:
    from app.core.config import get_settings

    return 2 ** get_settings().password_hash_log_n


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # scrypt needs 128 * n * r bytes; allow that much plus headroom.
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * n * r + 16 * 1024 * 1024
    )


def hash_password(password: str) -> str:
    salt, n = secrets.token_bytes(16), _cost()
    digest = _scrypt(password, salt, n, _R, _P)
    return f"scrypt${n}${_R}${_P}${salt.hex()}${digest.hex()}"


def _parse(stored: str) -> tuple[int, int, int, bytes, str] | None:
    parts = stored.split("$")
    try:
        if len(parts) == 3 and parts[0] == "scrypt":
            return _LEGACY_N, _R, _P, bytes.fromhex(parts[1]), parts[2]
        if len(parts) == 6 and parts[0] == "scrypt":
            n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
            if n < 2**10 or n > 2**20 or not (1 <= r <= 32) or not (1 <= p <= 16):
                return None
            return n, r, p, bytes.fromhex(parts[4]), parts[5]
    except ValueError:
        return None
    return None


def verify_password(password: str, stored: str) -> bool:
    parsed = _parse(stored or "")
    if parsed is None:
        return False
    n, r, p, salt, digest_hex = parsed
    return hmac.compare_digest(_scrypt(password, salt, n, r, p).hex(), digest_hex)


def needs_rehash(stored: str) -> bool:
    """True when the hash uses weaker parameters than new hashes get."""
    parsed = _parse(stored or "")
    return parsed is None or parsed[0] < _cost() or (parsed[1], parsed[2]) != (_R, _P)


def derived_key(label: str) -> bytes:
    """A key for one purpose (one-time codes, CSRF, fingerprints), derived from the signing
    secret so each use has its own key without another secret to manage."""
    from app.core.config import get_settings

    master = get_settings().secret("jwt_secret").encode()
    return hmac.new(master, f"nba:{label}".encode(), hashlib.sha256).digest()


def new_token() -> str:
    """An opaque, unguessable token (256 bits) for sessions and invitation links."""
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """What is stored instead of a session or invitation token."""
    return hashlib.sha256(token.encode()).hexdigest()


def fingerprint(value: str) -> str:
    """A keyed, non-reversible marker for a value that must not be stored in clear (for
    example the email of a failed sign-in, so repeated attempts can be correlated)."""
    return hmac.new(derived_key("fingerprint"), value.encode(), hashlib.sha256).hexdigest()[:16]

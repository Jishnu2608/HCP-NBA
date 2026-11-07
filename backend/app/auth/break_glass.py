"""Break-glass recovery of the administrator account (product enhancement F8).

    python -m app.auth.break_glass --operator "Full Name" --ticket CHG-1234 --reason "..."

For when normal recovery is impossible: the only administrator is locked or disabled, has
lost the mailbox, or is suspected compromised. There is no web endpoint, secret URL, master
password or stored recovery credential: the command runs only with server (deployment)
access to this database, which is the authorisation.

What it does, in one transaction:
- requires the operator's name, a change or incident ticket and a reason, and the operator
  to type the confirmation phrase shown (or `--yes` in a scripted, reviewed run);
- generates a one-time random password (never stored, never logged), printed once;
- sets it on the system administrator, re-activates the account, increments its token
  version (pending verification tokens stop working) and ends every open session;
- optionally points the administrator at a new mailbox (`--email`) when the old one is lost;
- writes an `admin_break_glass_recovery` audit record naming the operator, the ticket and
  the reason, never the password.

Afterwards: sign in, change the password at once (the one-time password is a recovery
credential, not a working one), review the audit log since the incident, and rotate
`NBA_ADMIN_PASSWORD` in `.env` if it was exposed. See docs/admin-break-glass-recovery.md.
"""

import argparse
import secrets
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.auth.service import normalize_email, validate_email
from app.auth.sessions import sessions
from app.core.security import hash_password
from app.models import User
from app.models.enums import AccountSource, AccountStatus

PHRASE = "RECOVER ADMINISTRATOR"


def recover(
    db: Session, *, operator: str, ticket: str, reason: str, email: str | None = None
) -> tuple[User, str]:
    """Rotates the system administrator to a fresh one-time password. Caller commits."""
    operator, ticket, reason = (
        (operator or "").strip(),
        (ticket or "").strip(),
        (reason or "").strip(),
    )
    if len(operator) < 3 or len(ticket) < 3 or len(reason) < 10:
        raise ValueError("Operator, ticket and a reason (10+ characters) are required.")
    admin = db.scalar(select(User).where(User.source == AccountSource.SYSTEM))
    if admin is None:
        raise LookupError("No system administrator exists; start the application once first.")
    password = secrets.token_urlsafe(18)
    admin.password_hash = hash_password(password)
    admin.status = AccountStatus.ACTIVE
    admin.verified = True
    admin.token_version += 1
    changed_email = False
    if email:
        new = normalize_email(validate_email(email))
        clash = db.scalar(select(User).where(User.email == new, User.id != admin.id))
        if clash is not None:
            raise ValueError("That address belongs to another account.")
        admin.email, changed_email = new, True
    sessions.revoke_all(db, admin)
    audit.record(
        db, "admin_break_glass_recovery", "user", admin.id, actor=f"operator:{operator[:60]}",
        actor_role="operator",
        detail={"ticket": ticket[:64], "reason": reason[:500], "email_changed": changed_email},
    )  # fmt: skip
    db.flush()
    return admin, password


def main(argv: list[str] | None = None) -> int:
    from app.core.db import SessionLocal

    parser = argparse.ArgumentParser(description="Break-glass administrator recovery")
    parser.add_argument("--operator", required=True)
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--email", help="new mailbox for the administrator, if the old is lost")
    parser.add_argument("--yes", action="store_true", help="skip the typed confirmation")
    args = parser.parse_args(argv)
    if not args.yes:
        typed = input(f'Type "{PHRASE}" to rotate the administrator credential: ')
        if typed.strip() != PHRASE:
            print("Not confirmed; nothing changed.")
            return 1
    with SessionLocal() as db:
        try:
            admin, password = recover(
                db, operator=args.operator, ticket=args.ticket, reason=args.reason,
                email=args.email,
            )  # fmt: skip
        except (ValueError, LookupError) as exc:
            print(f"Refused: {exc}")
            return 2
        db.commit()
    print(f"Administrator {admin.email} recovered. One-time password (shown once):")
    print(password)
    print("Sign in now and change it. Every earlier session has ended. The recovery is audited.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

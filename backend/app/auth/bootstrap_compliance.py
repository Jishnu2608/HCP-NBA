"""The first Compliance (MLR) reviewer, invited from the operator's command line.

    python -m app.auth.bootstrap_compliance reviewer@example.org

The administrator cannot invite Compliance reviewers (audit FULL_AUDIT_v1, P2-04): whoever could
invite a mailbox they control as Compliance could approve their own content through it. Further
reviewers are invited by Compliance itself. This command covers the one case nobody can: a
deployment with no active reviewer. It needs shell access to the server, refuses while any active
reviewer exists, and is audited.
"""

import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.auth import invitations
from app.auth.errors import AuthError
from app.auth.repository import SqlUserRepository
from app.auth.service import ensure_system_admin, validate_email
from app.models import Invitation, User
from app.models.enums import AccountStatus, InvitationStatus, Role

OPERATOR = "operator-cli"


def bootstrap(db: Session, email: str) -> tuple[Invitation, str | None]:
    """Invites the first reviewer. Returns the invitation and, in a local run without a mail
    server, the link to show the operator. Caller commits."""
    email = validate_email(email)
    active = db.scalar(
        select(User.id).where(User.role == Role.COMPLIANCE, User.status == AccountStatus.ACTIVE)
    )
    if active is not None:
        raise AuthError(
            409, "compliance_exists", "An active Compliance reviewer exists; they invite others."
        )
    if SqlUserRepository(db).get_by_email(email) is not None:
        raise AuthError(409, "account_exists", "An account already exists for this email.")
    for old in db.scalars(
        select(Invitation).where(
            Invitation.role == Role.COMPLIANCE, Invitation.status == InvitationStatus.PENDING
        )
    ):
        old.status = InvitationStatus.REVOKED
        old.revoked_at = invitations._now()
    # The invitation row needs an inviting account; the system administrator stands in, but the
    # authority is the operator's (inviter_role), which the administrator account does not hold.
    system = ensure_system_admin(db)
    inv, token = invitations._new(
        db, email=email, role=Role.COMPLIANCE, inviter_id=system.id,
        inviter_role=invitations.OPERATOR_BOOTSTRAP,
    )  # fmt: skip
    dev_link = invitations._send(db, inv, token)
    audit.record(
        db, "compliance_bootstrapped", "invitation", inv.id, actor=OPERATOR,
        actor_role=invitations.OPERATOR_BOOTSTRAP, detail={"delivery": inv.delivery},
    )  # fmt: skip
    return inv, dev_link


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        try:
            inv, link = bootstrap(db, sys.argv[1])
        except AuthError as exc:
            print(exc.detail["message"])
            return 1
        db.commit()
        print(f"Invitation {inv.id} created ({inv.delivery}).")
        if link:
            print(f"Local run without mail: open {link}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

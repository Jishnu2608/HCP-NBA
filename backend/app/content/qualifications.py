"""MLR discipline qualifications (Master_Build rule 78).

A Compliance reviewer signs off only the disciplines (medical, legal, regulatory) they are
qualified for. Qualifications are an assignment recorded by an administrator holding
`mlr:qualification:manage`: they never change the account's role and never approve anything.
Only an account that may approve content (`content:approve`) can hold one. Revoking keeps the
row as history; every change is audited.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.core.permissions import Permission, can
from app.models import MlrQualification, User
from app.models.enums import AccountStatus
from app.models.tables import utcnow
from app.services.errors import Forbidden

DISCIPLINES = ("medical", "legal", "regulatory")
LABEL = {"medical": "Medical", "legal": "Legal", "regulatory": "Regulatory"}


class QualificationError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def disciplines_of(db: Session, user_id: int) -> list[str]:
    """The disciplines this account may sign off now, in fixed order."""
    held = set(
        db.scalars(
            select(MlrQualification.discipline).where(
                MlrQualification.user_id == user_id, MlrQualification.revoked_at.is_(None)
            )
        )
    )
    return [d for d in DISCIPLINES if d in held]


def qualified(db: Session, user: User, discipline: str) -> bool:
    return can(user, Permission.CONTENT_APPROVE) and discipline in disciplines_of(db, user.id)


def set_disciplines(db: Session, admin: User, target: User, wanted: list[str]) -> list[str]:
    """Grants and revokes so the target holds exactly `wanted`. Returns what they hold now."""
    if not can(admin, Permission.MLR_QUALIFICATION_MANAGE):
        raise Forbidden("Your account cannot manage MLR qualifications.")
    unknown = set(wanted) - set(DISCIPLINES)
    if unknown:
        raise QualificationError("invalid_field", "Unknown MLR discipline.")
    if wanted and not (
        can(target, Permission.CONTENT_APPROVE) and target.status == AccountStatus.ACTIVE
    ):
        raise QualificationError(
            "not_a_reviewer", "Only an active MLR reviewer can hold MLR qualifications."
        )
    rows = {
        r.discipline: r
        for r in db.scalars(select(MlrQualification).where(MlrQualification.user_id == target.id))
    }
    now = utcnow()
    for d in DISCIPLINES:
        row, want = rows.get(d), d in wanted
        held = row is not None and row.revoked_at is None
        if want and not held:
            if row is None:
                row = MlrQualification(user_id=target.id, discipline=d)
                db.add(row)
            row.granted_by_user_id, row.granted_at = admin.id, now
            row.revoked_at = row.revoked_by_user_id = None
            _audit(db, admin, "mlr_qualification_granted", target, d)
        elif held and not want:
            row.revoked_at, row.revoked_by_user_id = now, admin.id
            _audit(db, admin, "mlr_qualification_revoked", target, d)
    db.flush()
    return disciplines_of(db, target.id)


def _audit(db: Session, admin: User, action: str, target: User, discipline: str) -> None:
    audit.record(
        db, action, "user", target.id, actor=admin.username, actor_role=admin.role,
        actor_user_id=admin.id, detail={"discipline": discipline},
    )  # fmt: skip

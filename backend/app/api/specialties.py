"""The specialty catalogue for administrators (F5): list with usage, add, edit, deactivate.
Codes are never deleted. Business rules in `clinical/specialties.py`."""

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.clinical import specialties
from app.core.db import get_db
from app.core.permissions import Permission
from app.models import User

router = APIRouter(prefix="/api/admin/specialties", tags=["specialties"])
managers = require_permission(Permission.SPECIALTY_MANAGE)


class NewSpecialty(StrictBody):
    code: str = Field(min_length=2, max_length=64)
    label: str = Field(min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=1000)


class SpecialtyChange(StrictBody):
    label: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    active: bool | None = None


@router.get("")
def list_specialties(_: User = Depends(managers), db: Session = Depends(get_db)) -> list[dict]:
    return specialties.catalogue(db)


@router.post("", status_code=201)
def add_specialty(
    body: NewSpecialty, admin: User = Depends(managers), db: Session = Depends(get_db)
) -> list[dict]:
    specialties.create(db, admin, body.code, body.label, body.description)
    db.commit()
    return specialties.catalogue(db)


@router.patch("/{code}")
def change_specialty(
    code: str, body: SpecialtyChange, admin: User = Depends(managers),
    db: Session = Depends(get_db),
) -> list[dict]:  # fmt: skip
    specialties.update(
        db, admin, code, label=body.label, description=body.description, active=body.active
    )
    db.commit()
    return specialties.catalogue(db)

"""The Health Plan measurement catalogue for administrators (F3): list with usage, add, edit,
deactivate. Codes never change and are never deleted. Rules in `clinical/measure_catalogue.py`;
conversions only from the validated rules in `clinical/units.py`."""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.clinical import measure_catalogue, units
from app.core.db import get_db
from app.core.permissions import Permission
from app.models import User

router = APIRouter(prefix="/api/admin/measures", tags=["measures"])
managers = require_permission(Permission.MEASURE_MANAGE)


class Component(StrictBody):
    key: str = Field(min_length=2, max_length=32)
    label: str = Field(min_length=1, max_length=64)
    min: float
    max: float
    step: float = 1


class NewMeasure(StrictBody):
    code: str = Field(min_length=2, max_length=32)
    label: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    category: str = Field(default="general", max_length=32)
    components: list[Component] = Field(min_length=1, max_length=4)
    canonical_unit: str = Field(min_length=1, max_length=16)
    units: list[str] = Field(default_factory=list, max_length=6)
    default_unit: str | None = Field(default=None, max_length=16)
    precision: int = Field(default=1, ge=0, le=3)


class MeasureChange(StrictBody):
    label: str | None = Field(default=None, min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    category: str | None = Field(default=None, max_length=32)
    components: list[Component] | None = Field(default=None, min_length=1, max_length=4)
    canonical_unit: str | None = Field(default=None, max_length=16)
    units: list[str] | None = Field(default=None, max_length=6)
    default_unit: str | None = Field(default=None, max_length=16)
    precision: int | None = Field(default=None, ge=0, le=3)
    active: bool | None = None


@router.get("")
def catalogue(_: User = Depends(managers), db: Session = Depends(get_db)) -> dict:
    return {
        "items": measure_catalogue.admin_list(db),
        "categories": list(measure_catalogue.CATEGORIES),
        "conversions": [{"id": k, **v} for k, v in units.RULES.items()],
    }


@router.post("", status_code=201)
def create(body: NewMeasure, user: User = Depends(managers), db: Session = Depends(get_db)) -> dict:
    row = measure_catalogue.create(db, user, body.model_dump())
    db.commit()
    return measure_catalogue.public(row.code, measure_catalogue.types(db)[row.code])


@router.patch("/{code}")
def update(
    code: str, body: MeasureChange, user: User = Depends(managers), db: Session = Depends(get_db)
) -> dict:
    change: dict[str, Any] = body.model_dump(exclude_none=True)
    row = measure_catalogue.update(db, user, code, change)
    db.commit()
    return measure_catalogue.public(row.code, measure_catalogue.types(db)[row.code])

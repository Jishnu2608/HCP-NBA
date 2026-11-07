"""The product catalogue (content/products.py, BIZ-02). Read by those who work with content;
changed only by Compliance (`product:manage`)."""

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.deps import not_found, require_permission
from app.api.schemas import StrictBody
from app.content import products
from app.core.db import get_db
from app.core.permissions import Permission
from app.models import Product, User

router = APIRouter(prefix="/api/products", tags=["products"])
readers = require_permission(
    Permission.PRODUCT_MANAGE,
    Permission.CONTENT_APPROVE,
    Permission.CONTENT_PROPOSE,
    Permission.CONTENT_READ_APPROVED_HCP,
    Permission.HCP_READ_ALL,
)
managers = require_permission(Permission.PRODUCT_MANAGE)


class ProductBody(StrictBody):
    name: str = Field(max_length=120)
    therapy_area: str = Field(max_length=64)
    indication: str = Field(max_length=2000)
    synthetic: bool = False


class ProductPatch(StrictBody):
    name: str | None = Field(default=None, max_length=120)
    therapy_area: str | None = Field(default=None, max_length=64)
    indication: str | None = Field(default=None, max_length=2000)


class ApprovalBody(StrictBody):
    country: str = Field(max_length=8)
    # A region of the country (BIZ-11); its record wins over the country's.
    region: str | None = Field(default=None, max_length=8)
    status: Literal["approved", "pending", "not_approved"]
    # What an approval rests on (for example the marketing authorisation number).
    reference: str | None = Field(default=None, max_length=200)


def _product(db: Session, product_id: str) -> Product:
    p = db.get(Product, product_id)
    if p is None:
        raise not_found("Product not found")
    return p


@router.get("")
def catalogue(_: User = Depends(readers), db: Session = Depends(get_db)) -> list[dict]:
    return products.catalogue(db)


@router.post("", status_code=201)
def create_product(
    body: ProductBody, user: User = Depends(managers), db: Session = Depends(get_db)
) -> dict:
    p = products.create(db, user, body.model_dump())
    db.commit()
    return products.product_out(db, p)


class ValidityBody(StrictBody):
    days: int | None = None


@router.put("/{product_id}/approval-validity")
def set_validity(
    product_id: str,
    body: ValidityBody,
    user: User = Depends(managers),
    db: Session = Depends(get_db),
) -> dict:
    """How long MLR approvals of this product's material last (F6)."""
    p = products.set_validity(db, user, _product(db, product_id), body.days)
    db.commit()
    return products.product_out(db, p)


@router.patch("/{product_id}")
def update_product(
    product_id: str,
    body: ProductPatch,
    user: User = Depends(managers),
    db: Session = Depends(get_db),
) -> dict:
    p = products.update(db, user, _product(db, product_id), body.model_dump())
    db.commit()
    return products.product_out(db, p)


@router.put("/{product_id}/approvals")
def record_approval(
    product_id: str,
    body: ApprovalBody,
    user: User = Depends(managers),
    db: Session = Depends(get_db),
) -> dict:
    p = _product(db, product_id)
    products.set_approval(db, user, p, body.country, body.status, body.reference, body.region)
    db.commit()
    db.refresh(p)
    return products.product_out(db, p)

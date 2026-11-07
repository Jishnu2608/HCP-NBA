"""The product catalogue (BIZ-02, owner decisions 2026-10-31).

A product has a name, therapy area and indication, and a regulatory status per country:
approved, pending or not approved. A country with no status recorded is not approved, and
approval in one country never implies another. Promotional content names a product and may be
approved by MLR, or delivered, only where the product is approved. Compliance maintains the
catalogue (`product:manage`); every change is audited.
"""

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.core import jurisdiction
from app.core.jurisdiction import COUNTRIES
from app.models import Product, ProductApproval, User
from app.models.tables import utcnow

STATUSES = ("approved", "pending", "not_approved")
STATUS_LABEL = {"approved": "Approved", "pending": "Pending", "not_approved": "Not approved"}


def _error(code: str, message: str, http: int = status.HTTP_422_UNPROCESSABLE_CONTENT):
    return HTTPException(http, {"code": code, "message": message})


def approvals(db: Session, product_id: str) -> list[ProductApproval]:
    return list(
        db.scalars(
            select(ProductApproval)
            .where(ProductApproval.product_id == product_id)
            .order_by(ProductApproval.country, ProductApproval.region)
        )
    )


def status_in(
    db: Session, product_id: str | None, country: str | None, region: str | None = None
) -> str:
    """The product's status for a place: a region's own record wins over its country's;
    nothing recorded is not approved (BIZ-11)."""
    if not product_id or not country:
        return "not_approved"
    from app.models import Product
    from app.nba import gates

    product = db.get(Product, product_id)
    return gates.product_status(product, country, region) if product else "not_approved"


def approved_countries(db: Session, product_id: str) -> set[str]:
    return {a.country for a in approvals(db, product_id) if a.status == "approved" and not a.region}


def product_out(db: Session, p: Product) -> dict:
    return {
        "product_id": p.product_id,
        "name": p.name,
        "therapy_area": p.therapy_area,
        "indication": p.indication,
        "synthetic": p.synthetic,
        # Days an approval of this product's material lasts; null: the global default (F6).
        "approval_valid_days": p.approval_valid_days,
        "approvals": [
            {
                "country": a.country,
                "country_name": COUNTRIES.get(a.country, a.country),
                "region": a.region,
                # Readable place, e.g. "Massachusetts, United States" (F-11).
                "place_label": jurisdiction.label(a.country, a.region) or a.country,
                "status": a.status,
                "status_label": STATUS_LABEL[a.status],
                "reference": a.reference,
                "recorded_at": a.recorded_at,
            }
            for a in approvals(db, p.product_id)
        ],
    }


def catalogue(db: Session) -> list[dict]:
    return [product_out(db, p) for p in db.scalars(select(Product).order_by(Product.name))]


def _next_id(db: Session) -> str:
    n = db.scalar(select(func.count()).select_from(Product)) or 0
    while db.get(Product, f"PRD_{n + 1:03d}") is not None:
        n += 1
    return f"PRD_{n + 1:03d}"


def _text(body: dict, key: str, limit: int) -> str:
    value = (body.get(key) or "").strip()
    if not value:
        raise _error("invalid_field", f"Give the product's {key.replace('_', ' ')}.")
    if len(value) > limit:
        raise _error("invalid_field", f"The {key.replace('_', ' ')} is too long.")
    return value


# The therapy areas a product belongs to: the same areas the content library and the engine
# use (diabetes, high blood pressure, cholesterol), as the catalogue names them (F-18).
THERAPY_AREAS = ("Diabetes", "Cardiovascular", "Cholesterol")


def _therapy_area(body: dict) -> str:
    value = _text(body, "therapy_area", 64)
    if value not in THERAPY_AREAS:
        raise _error("invalid_field", "Choose a therapy area from the list.")
    return value


def create(db: Session, user: User, body: dict) -> Product:
    name = _text(body, "name", 120)
    if db.scalar(select(Product).where(func.lower(Product.name) == name.lower())):
        raise _error("duplicate", "A product with this name exists.", status.HTTP_409_CONFLICT)
    p = Product(
        product_id=_next_id(db),
        name=name,
        therapy_area=_therapy_area(body),
        indication=_text(body, "indication", 2000),
        # Every record in the POC is synthetic, and the catalogue says so (F-18).
        synthetic=True,
        created_by_user_id=user.id,
    )
    db.add(p)
    db.flush()
    audit.record(
        db, "product_created", "product", p.product_id, actor=user.username,
        actor_role=user.role, detail={"name": p.name, "synthetic": p.synthetic},
    )  # fmt: skip
    return p


def update(db: Session, user: User, p: Product, body: dict) -> Product:
    changed = {}
    for key, limit in (("name", 120), ("therapy_area", 64), ("indication", 2000)):
        if body.get(key) is not None:
            value = _therapy_area(body) if key == "therapy_area" else _text(body, key, limit)
            if value != getattr(p, key):
                changed[key] = {"previous": getattr(p, key), "new": value}
                setattr(p, key, value)
    if changed:
        audit.record(
            db, "product_updated", "product", p.product_id, actor=user.username,
            actor_role=user.role, detail={"fields": sorted(changed)},
        )  # fmt: skip
    return p


def set_validity(db: Session, user: User, p: Product, days: int | None) -> Product:
    """Compliance sets how long approvals of this product's material last (F6)."""
    from app.core.engine_config import VALIDITY_MAX, VALIDITY_MIN

    if days is not None and not VALIDITY_MIN <= days <= VALIDITY_MAX:
        raise HTTPException(
            422,
            {
                "code": "invalid_field",
                "message": f"Validity is {VALIDITY_MIN} to {VALIDITY_MAX} days.",
            },
        )
    previous, p.approval_valid_days = p.approval_valid_days, days
    audit.record(
        db, "product_validity_set", "product", p.product_id, actor=user.username,
        actor_role=user.role, detail={"days": days, "previous": previous},
    )  # fmt: skip
    return p


def set_approval(
    db: Session,
    user: User,
    p: Product,
    country: str,
    state: str,
    reference: str | None,
    region: str | None = None,
) -> ProductApproval:
    if country not in COUNTRIES or country == "ZZ":
        raise _error("invalid_field", "Choose a country.")
    region = (region or "").strip().upper() or None
    if region is not None and jurisdiction.parse_jurisdiction(f"{country}-{region}") is None:
        raise _error("invalid_field", "Choose a region of that country.")
    if state not in STATUSES:
        raise _error("invalid_field", "Choose approved, pending or not approved.")
    reference = (reference or "").strip()[:200] or None
    if state == "approved" and not reference:
        raise _error(
            "reference_required",
            "Record what the approval rests on (for example the marketing authorisation number).",
        )
    row = db.scalar(
        select(ProductApproval).where(
            ProductApproval.product_id == p.product_id,
            ProductApproval.country == country,
            ProductApproval.region.is_(None)
            if region is None
            else ProductApproval.region == region,
        )
    )
    previous = row.status if row else None
    if row is None:
        row = ProductApproval(product_id=p.product_id, country=country, region=region)
        db.add(row)
    row.status, row.reference = state, reference
    row.recorded_by_user_id, row.recorded_at = user.id, utcnow()
    db.flush()
    audit.record(
        db, "product_approval_recorded", "product", p.product_id, actor=user.username,
        actor_role=user.role, reason=reference,
        detail={"country": country, "region": region, "previous": previous, "new": state},
    )  # fmt: skip
    return row

"""The Health Plan measurement catalogue (product enhancement F3).

Measurement types live in the `measure_type` table, managed by an administrator; the forms,
charts and validation read them, so a new type needs no code change. A type has one or more
numeric components (blood pressure: systolic and diastolic), a canonical unit in which its
recordable range, targets and stored values are written, and the units a reading may be
entered in: the canonical unit, and others only through a validated rule (`clinical.units`).

Codes are stable and never deleted: a type in use is deactivated, so history stays readable.
Components and the canonical unit are fixed once a reading exists; labels, description,
category, offered units, the default unit and the active flag may change. Changing the
default unit never changes a recorded value.
"""

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth.errors import AuthError
from app.clinical import units
from app.models.tables import utcnow


def _c(key, label, unit, lo, hi, step):
    return {"key": key, "label": label, "unit": unit, "min": lo, "max": hi, "step": step}


# The catalogue the product ships with; seeded into the table (and used before it exists).
BUILTIN: dict[str, dict] = {
    "blood_pressure": {
        "label": "Blood pressure", "category": "cardiovascular",
        "description": "Systolic and diastolic pressure.",
        "components": [_c("systolic", "Systolic", "mmHg", 50, 260, 1),
                       _c("diastolic", "Diastolic", "mmHg", 30, 160, 1)],
        "canonical_unit": "mmHg", "units": ["mmHg"], "default_unit": "mmHg", "precision": 0,
    },
    "blood_glucose": {
        "label": "Blood glucose", "category": "metabolic",
        "description": "Capillary or sensor glucose.",
        "components": [_c("glucose", "Glucose", "mg/dL", 20, 600, 1)],
        "canonical_unit": "mg/dL", "units": ["mg/dL", "mmol/L"], "default_unit": "mg/dL",
        "precision": 1,
    },
    "peak_flow": {
        "label": "Peak flow", "category": "respiratory", "description": "Peak expiratory flow.",
        "components": [_c("peak_flow", "Peak flow", "L/min", 50, 900, 5)],
        "canonical_unit": "L/min", "units": ["L/min"], "default_unit": "L/min", "precision": 0,
    },
    "oxygen_saturation": {
        "label": "Oxygen saturation", "category": "respiratory",
        "description": "Pulse oximetry.",
        "components": [_c("spo2", "SpO2", "%", 70, 100, 1)],
        "canonical_unit": "%", "units": ["%"], "default_unit": "%", "precision": 0,
    },
    "weight": {
        "label": "Weight", "category": "body", "description": "Body weight.",
        "components": [_c("weight", "Weight", "kg", 20, 350, 0.1)],
        "canonical_unit": "kg", "units": ["kg", "lb"], "default_unit": "kg", "precision": 1,
    },
    "heart_rate": {
        "label": "Heart rate", "category": "cardiovascular", "description": "Resting pulse.",
        "components": [_c("heart_rate", "Heart rate", "bpm", 30, 220, 1)],
        "canonical_unit": "bpm", "units": ["bpm"], "default_unit": "bpm", "precision": 0,
    },
    "temperature": {
        "label": "Temperature", "category": "general", "description": "Body temperature.",
        "components": [_c("temperature", "Temperature", "°C", 34, 43, 0.1)],
        "canonical_unit": "°C", "units": ["°C", "°F"], "default_unit": "°C", "precision": 1,
    },
}  # fmt: skip
CATEGORIES = ("cardiovascular", "metabolic", "respiratory", "body", "general")
CODE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


def _bad(code: str, message: str, status: int = 422) -> AuthError:
    return AuthError(status, code, message)


def _row_out(r) -> dict:
    return {
        "label": r.label, "description": r.description, "category": r.category,
        "components": r.components, "canonical_unit": r.canonical_unit,
        "units": r.units, "default_unit": r.default_unit, "precision": r.precision,
        "input_type": r.input_type, "active": r.active,
    }  # fmt: skip


def types(db: Session) -> dict[str, dict]:
    """Every measurement type, active or not (history must stay readable)."""
    from app.core.db import has_table
    from app.models import MeasureType

    if has_table(db, "measure_type"):
        rows = db.scalars(select(MeasureType).order_by(MeasureType.created_at, MeasureType.code))
        found = {r.code: _row_out(r) for r in rows}
        if found:
            return found
    return {k: {**v, "input_type": "numeric", "active": True} for k, v in BUILTIN.items()}


def unit_options(entry: dict) -> list[dict]:
    """The units a reading of this type may be entered in, with their conversion rule."""
    out = []
    for u in entry["units"]:
        rule = None if u == entry["canonical_unit"] else units.rule_for(u, entry["canonical_unit"])
        out.append(
            {"code": u, "rule": rule, "rule_label": units.RULES[rule]["label"] if rule else None}
        )
    return out


def public(code: str, entry: dict) -> dict:
    return {"key": code, **entry, "unit_options": unit_options(entry)}


def catalogue(db: Session, *, active_only: bool = True) -> list[dict]:
    return [public(k, v) for k, v in types(db).items() if v["active"] or not active_only]


def seed(db: Session) -> None:
    from app.models import MeasureType

    for code, v in BUILTIN.items():
        if db.get(MeasureType, code) is None:
            db.add(MeasureType(code=code, input_type="numeric", active=True, **v))
    db.flush()


def _clean(body: dict, *, existing: dict | None, in_use: bool) -> dict:
    label = (body.get("label") or (existing or {}).get("label") or "").strip()
    if not 2 <= len(label) <= 64:
        raise _bad("invalid_field", "A label of 2 to 64 characters is required.")
    description = (
        body.get("description") if "description" in body else (existing or {}).get("description")
    ) or None
    if description and len(description) > 500:
        raise _bad("invalid_field", "The description is at most 500 characters.")
    category = body.get("category") or (existing or {}).get("category") or "general"
    if category not in CATEGORIES:
        raise _bad("invalid_field", f"Category is one of: {', '.join(CATEGORIES)}.")
    fixed = existing is not None and in_use
    if fixed and any(
        k in body and body[k] != existing[k] for k in ("components", "canonical_unit")
    ):
        raise _bad(
            "measure_in_use",
            "Readings exist for this measurement: its parts and canonical unit no longer change. "
            "Add a new measurement type instead.",
            409,
        )
    components = body.get("components", (existing or {}).get("components"))
    canonical = body.get("canonical_unit", (existing or {}).get("canonical_unit"))
    if not isinstance(components, list) or not 1 <= len(components) <= 4:
        raise _bad("invalid_field", "A measurement has 1 to 4 parts.")
    keys = set()
    for c in components:
        key = c.get("key") if isinstance(c, dict) else None
        if not key or not CODE.match(key) or key in keys:
            raise _bad("invalid_field", "Each part needs a unique lowercase key.")
        keys.add(key)
        lo, hi, step = c.get("min"), c.get("max"), c.get("step", 1)
        nums = (lo, hi, step)
        if (
            any(not isinstance(n, (int, float)) or isinstance(n, bool) for n in nums)
            or lo >= hi
            or step <= 0
        ):
            raise _bad(
                "invalid_field",
                f"{key}: the range needs a minimum below the maximum and a positive step.",
            )
        if not (c.get("label") or "").strip():
            raise _bad("invalid_field", f"{key}: a label is required.")
        c["unit"] = canonical
    if not canonical or len(canonical) > 16:
        raise _bad("invalid_field", "A canonical unit is required.")
    offered = list(dict.fromkeys(body.get("units", (existing or {}).get("units")) or [canonical]))
    if canonical not in offered:
        offered.insert(0, canonical)
    for u in offered:
        if u != canonical and units.rule_for(u, canonical) is None:
            # No invented conversions: a unit is offered only through a validated rule.
            raise _bad(
                "no_conversion", f"There is no validated conversion from {u} to {canonical}."
            )
    default = body.get("default_unit") or (existing or {}).get("default_unit") or canonical
    if default not in offered:
        raise _bad("invalid_field", "The default unit must be one of the offered units.")
    precision = body.get("precision", (existing or {}).get("precision", 1))
    if not isinstance(precision, int) or not 0 <= precision <= 3:
        raise _bad("invalid_field", "Precision is 0 to 3 decimals.")
    return {
        "label": label, "description": description, "category": category,
        "components": components, "canonical_unit": canonical, "units": offered,
        "default_unit": default, "precision": precision,
    }  # fmt: skip


def _in_use(db: Session, code: str) -> bool:
    from app.models import HealthReading

    return bool(
        db.scalar(
            select(func.count()).select_from(HealthReading).where(HealthReading.measure == code)
        )
    )


def create(db: Session, user, body: dict):
    from app.models import MeasureType

    code = (body.get("code") or "").strip()
    if not CODE.match(code):
        raise _bad("invalid_field", "The code is lowercase letters, digits and underscores.")
    if db.get(MeasureType, code) is not None:
        raise _bad("measure_exists", "A measurement type with this code exists.", 409)
    fields = _clean(dict(body), existing=None, in_use=False)
    row = MeasureType(
        code=code, input_type="numeric", active=True, updated_by_user_id=user.id, **fields
    )
    db.add(row)
    db.flush()
    audit.record(db, "measure_type_created", "measure_type", code, actor=user.username,
                 actor_role=user.role, detail={"units": fields["units"]})  # fmt: skip
    return row


def update(db: Session, user, code: str, body: dict):
    from app.models import MeasureType

    row = db.get(MeasureType, code)
    if row is None:
        raise _bad("not_found", "Unknown measurement type.", 404)
    if "code" in body and body["code"] != code:
        raise _bad("code_fixed", "A measurement code never changes.", 409)
    existing = _row_out(row)
    fields = _clean(dict(body), existing=existing, in_use=_in_use(db, code))
    changed = sorted(k for k, v in fields.items() if existing.get(k) != v)
    for k, v in fields.items():
        setattr(row, k, v)
    if "active" in body:
        if not isinstance(body["active"], bool):
            raise _bad("invalid_field", "active is true or false.")
        if body["active"] != row.active:
            changed.append("active")
            row.active = body["active"]
    row.updated_by_user_id, row.updated_at = user.id, utcnow()
    if changed:
        audit.record(db, "measure_type_updated", "measure_type", code, actor=user.username,
                     actor_role=user.role, detail={"fields": changed})  # fmt: skip
    return row


def admin_list(db: Session) -> list[dict]:
    from app.models import HealthReading

    counts: dict[str, Any] = dict(
        db.execute(
            select(HealthReading.measure, func.count()).group_by(HealthReading.measure)
        ).all()
    )
    return [{**public(k, v), "readings": counts.get(k, 0)} for k, v in types(db).items()]

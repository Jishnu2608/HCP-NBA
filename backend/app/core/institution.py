"""The institutional customer of this deployment (BIZ-03, owner decisions 2026-10-31).

One platform, two domains: **care** (hospitals and providers: patients, care managers, care
coordination, adherence) and **pharma** (pharmaceutical companies: representatives, MLR,
HCP engagement). One institutional customer per deployment for the POC.

- Either domain can be switched off; a switched-off domain's permissions are removed from every
  account (core/permissions.effective_permissions), so neither its pages nor its API answer.
  At least one domain stays on.
- No data crosses between the domains automatically. Each direction is its own setting, off
  by default, and needs both domains on:
  - `care_data_for_pharma`: de-identified adherence of an HCP's consenting patients (groups
    of at least the minimum size) on the representative's HCP 360 and in the engine's HCP
    scoring and reasons.
  - `pharma_data_for_care`: an HCP's engagement with approved pharma education shown to the
    care team as context on a patient recommendation.
  Turning one on needs the documented legal, contractual, consent and governance basis: the
  administrator states it as the reason. Patient consent or de-identification alone is never
  enough.
- Every change is audited with the administrator, the reason, the previous and new values.
"""

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app import audit
from app.models import InstitutionSetting, User

CARE, PHARMA = "care", "pharma"
DOMAINS = (CARE, PHARMA)
SHARING = ("care_data_for_pharma", "pharma_data_for_care")
DEFAULTS: dict[str, Any] = {
    "domains": {CARE: True, PHARMA: True},
    "care_data_for_pharma": False,
    "pharma_data_for_care": False,
}
REASON_MIN, REASON_MAX = 10, 500
DOMAIN_LABEL = {CARE: "Care", PHARMA: "Pharma business"}
SHARING_LABEL = {
    "care_data_for_pharma": "Care data for pharma users (de-identified panel adherence)",
    "pharma_data_for_care": "Pharma engagement data for the care team",
}
DISABLED_SHARING_TEXT = (
    "Not shown: sharing care data with pharma users is off. It needs a documented legal, "
    "contractual, consent and governance basis, recorded by an administrator; patient consent "
    "or de-identification alone is not enough."
)


def current(db: Session) -> dict[str, Any]:
    stored = {row.key: row.value for row in db.query(InstitutionSetting).all()}
    domains = {**DEFAULTS["domains"], **(stored.get("domains") or {})}
    out = {"domains": domains}
    for key in SHARING:
        out[key] = bool(stored.get(key, DEFAULTS[key])) and all(domains.values())
    return out


def disabled_domains(db: Session) -> frozenset[str]:
    return frozenset(d for d, on in current(db)["domains"].items() if not on)


def enabled(db: Session, domain: str) -> bool:
    return domain not in disabled_domains(db)


def sharing(db: Session, key: str) -> bool:
    return current(db)[key]


def view(db: Session) -> dict[str, Any]:
    """The settings with who last changed each and why (administrator page)."""
    rows = {row.key: row for row in db.query(InstitutionSetting).all()}
    names = {
        u.id: u.display_name
        for u in db.query(User).filter(
            User.id.in_({r.updated_by_user_id for r in rows.values() if r.updated_by_user_id})
        )
    }

    def changed(key: str) -> dict | None:
        r = rows.get(key)
        if r is None:
            return None
        return {"by": names.get(r.updated_by_user_id), "at": r.updated_ts, "reason": r.reason}

    return {
        **current(db),
        "labels": {"domains": DOMAIN_LABEL, "sharing": SHARING_LABEL},
        "last_change": {k: changed(k) for k in ("domains", *SHARING)},
    }


def _error(code: str, message: str, http: int = status.HTTP_422_UNPROCESSABLE_CONTENT):
    return HTTPException(http, {"code": code, "message": message})


def update(db: Session, user: User, changes: dict[str, Any], reason: str | None) -> dict:
    """Applies the administrator's changes. Caller commits."""
    reason = (reason or "").strip()
    if len(reason) < REASON_MIN:
        raise _error(
            "reason_required",
            "Say why, in at least 10 characters. Turning sharing on: name the documented "
            "legal, contractual, consent and governance basis.",
        )
    if len(reason) > REASON_MAX:
        raise _error("invalid_field", "Keep the reason to 500 characters.")
    before = current(db)
    domains = dict(before["domains"])
    for d, on in (changes.get("domains") or {}).items():
        if d not in DOMAINS or not isinstance(on, bool):
            raise _error("invalid_field", "Unknown domain.")
        domains[d] = on
    if not any(domains.values()):
        raise _error("invalid_field", "At least one domain stays enabled.")
    after: dict[str, Any] = {"domains": domains}
    for key in SHARING:
        wanted = changes.get(key, before[key])
        if not isinstance(wanted, bool):
            raise _error("invalid_field", "Sharing is on or off.")
        if key in changes and wanted and not all(domains.values()):
            raise _error("invalid_field", "Data can be shared only while both domains are enabled.")
        # Switching a domain off ends sharing in both directions.
        after[key] = wanted and all(domains.values())
    if after == before:
        return view(db)
    for key, value in after.items():
        if value == before[key]:
            continue
        row = db.get(InstitutionSetting, key) or InstitutionSetting(key=key)
        row.value, row.reason, row.updated_by_user_id = value, reason, user.id
        db.merge(row)
    db.flush()
    audit.record(
        db,
        "institution_setting_changed",
        "institution",
        "settings",
        actor=user.username,
        actor_role=user.role,
        reason=reason,
        detail={"previous": before, "new": after},
    )
    return view(db)

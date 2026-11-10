"""Administrator-wide views follow the institution's enabled domains (BIZ-03 follow-up,
2026-11-08).

When the care or the pharma domain is switched off, the aggregate views an administrator reads
(analytics overview, learning, models, holdout, operations workload, simulation charts) show
nothing from it: rows for its audience are removed, its figures are emptied (the response keeps
its shape, so screens render), and `domains_off` lists what is hidden so the screen can say so.
The data itself is untouched; switching the domain back on shows everything again.

Care holds patients; pharma holds HCP engagement. Roles: care managers and patients are care,
representatives and Compliance are pharma; administrators and HCPs belong to both.
"""

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core import institution

TARGET = {institution.CARE: "PATIENT", institution.PHARMA: "HCP"}
ROLE_DOMAIN = {
    "care_manager": institution.CARE,
    "patient": institution.CARE,
    "medical_rep": institution.PHARMA,
    "compliance": institution.PHARMA,
}
# Model names begin with the audience they score.
MODEL_DOMAIN = {"patient": institution.CARE, "hcp": institution.PHARMA}


def off(db: Session) -> frozenset[str]:
    return institution.disabled_domains(db)


def hidden_targets(domains_off: frozenset[str]) -> set[str]:
    return {TARGET[d] for d in domains_off}


def _drop_rows(value: Any, hidden: set[str]) -> Any:
    """Recursively removes list items that belong to a hidden audience (`target_type`)."""
    if isinstance(value, list):
        return [
            _drop_rows(v, hidden)
            for v in value
            if not (isinstance(v, dict) and str(v.get("target_type", "")).upper() in hidden)
        ]
    if isinstance(value, dict):
        return {k: _drop_rows(v, hidden) for k, v in value.items()}
    return value


def overview(payload: dict, domains_off: frozenset[str]) -> dict:
    if not domains_off:
        return {**payload, "domains_off": []}
    hidden = hidden_targets(domains_off)
    out = _drop_rows(payload, hidden)
    prefix = {"PATIENT": "patient_", "HCP": "hcp_"}
    for c in out.get("cycles", []):
        c["stats"] = {
            k: v for k, v in (c.get("stats") or {}).items()
            if not any(k.startswith(prefix[t]) for t in hidden)
        }  # fmt: skip
    if institution.CARE in domains_off:
        a = out.get("adherence") or {}
        out["adherence"] = {**a, "current": [], "trend": [], "patients_by_risk": {}}
        out.setdefault("engagement", {})["like_for_like"] = []
    if institution.PHARMA in domains_off:
        out["hcps"] = {**(out.get("hcps") or {}), "by_segment": []}
    out["domains_off"] = sorted(domains_off)
    return out


def refuse_audience(audience: str, domains_off: frozenset[str]) -> None:
    """Learning and holdout figures of a switched-off audience are not served."""
    for domain, target in TARGET.items():
        if domain in domains_off and audience.upper() == target:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "domain_disabled",
                    "message": f"The {institution.DOMAIN_LABEL[domain]} part is switched off.",
                },
            )


def models(payload: dict, domains_off: frozenset[str]) -> dict:
    def keep(item: dict) -> bool:
        name = str(item.get("name") or item.get("model") or "")
        domain = next((d for p, d in MODEL_DOMAIN.items() if name.startswith(p)), None)
        return domain not in domains_off

    return {
        "models": [m for m in payload.get("models", []) if keep(m)],
        "calibration": [
            c
            for c in _drop_rows(payload.get("calibration", []), hidden_targets(domains_off))
            if not isinstance(c, dict) or keep(c)
        ],  # fmt: skip
        "domains_off": sorted(domains_off),
    }


def workload(rows: list[dict], domains_off: frozenset[str]) -> list[dict]:
    return [r for r in rows if ROLE_DOMAIN.get(r.get("role")) not in domains_off]


def simulation(payload: dict, domains_off: frozenset[str]) -> dict:
    if not domains_off:
        return {**payload, "domains_off": []}
    out = _drop_rows(payload, hidden_targets(domains_off))
    funnel = dict(out.get("funnel") or {})
    if institution.CARE in domains_off:
        funnel.pop("patients", None)
        for c in out.get("cycles", []):
            for key in ("mean_pdc", "adherent_share"):
                c[key] = None
            c["risk"] = {}
    if institution.PHARMA in domains_off:
        funnel.pop("hcps", None)
    out["funnel"] = funnel
    out["domains_off"] = sorted(domains_off)
    return out

"""Identity resolution for patients, demonstrated (2026-11-08): two synthetic member feeds
matched to patient records by fixed rules, as `app.unify` does for HCPs.

The feeds, a health plan eligibility file and a pharmacy claims member file, are derived
deterministically from the synthetic patients with the imperfections real feeds have
("LAST, First" names, initials only, a birth year without the day, a missing ZIP), plus members
the system does not know. Rules, in order:

  P1  surname + first name + date of birth, one record          -> merged, confidence 0.95
  P2  surname + first initial + date of birth + ZIP, one record -> merged, confidence 0.90
  P3  surname + birth year + state, one record                  -> held for review, 0.60
  any rule with more than one record                            -> ambiguous, never merged
  no rule                                                       -> unmatched

Patient records are never changed, created or merged. Real (registered or clinic) patients
have no upstream records. What is shown is minimised for the steward: the name masked, the
birth year only, the first three ZIP digits; candidates by record id. Everything is synthetic.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from random import Random

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.pii import mask_name
from app.models import Patient
from app.models.enums import PatientOrigin
from app.unify import DECIDABLE, STATUS_LABEL, apply_decisions, steward_fields

SOURCES = {
    "eligibility": "Health plan eligibility file",
    "pharmacy": "Pharmacy claims member file",
}
RULES = {
    "P1": ("Surname, first name and date of birth match one record", 0.95, "merged"),
    "P2": ("Surname, first initial, date of birth and ZIP match one record", 0.9, "merged"),
    "P3": ("Only surname, birth year and state match one record", 0.6, "review"),
}
UNKNOWN = ("Ferreira", "Kowalczyk", "Adeyemi", "Sorensen", "Takahashi")


@dataclass
class MemberRecord:
    source: str
    key: str
    name: str
    birth_date: date | None
    birth_year: int | None
    state: str | None
    zip: str | None
    # Generator truth, used only by the tests, never by the matcher.
    truth: str | None = None


@dataclass
class PatientMatch:
    record: MemberRecord
    status: str
    patient_id: str | None = None
    rule: str | None = None
    confidence: float | None = None
    candidates: list[str] = field(default_factory=list)
    rule_status: str | None = None
    decided_by: str | None = None
    decided_at: object = None
    stale_decision: bool = False

    # apply_decisions works on `hcp_id` for both domains.
    @property
    def hcp_id(self) -> str | None:
        return self.patient_id

    @hcp_id.setter
    def hcp_id(self, value: str | None) -> None:
        self.patient_id = value


def _norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


def _parse(name: str) -> tuple[str, str]:
    """(surname, first name or initial) from "LAST, First", "F. Last" or "First Last"."""
    if "," in name:
        last, first = (part.strip() for part in name.split(",", 1))
        return _norm(last), _norm(first)
    words = name.split()
    return _norm(words[-1]), _norm(words[0]) if len(words) > 1 else ""


def member_records(patients: list[Patient]) -> list[MemberRecord]:
    out: list[MemberRecord] = []
    synthetic = sorted(
        (p for p in patients if p.origin == PatientOrigin.SYNTHETIC), key=lambda p: p.patient_id
    )
    for n, p in enumerate(synthetic, start=1):
        rng = Random(f"unify-patient:{p.patient_id}")
        dob = p.birth_date
        if rng.random() < 0.95:
            out.append(
                MemberRecord(
                    "eligibility",
                    f"ELG-{n:05d}",
                    f"{p.last_name.upper()}, {p.first_name}",
                    dob,
                    dob.year if dob else None,
                    p.state,
                    p.zip,
                    p.patient_id,
                )
            )
        roll = rng.random()
        if roll < 0.80:
            name, birth, zip_code = f"{p.first_name} {p.last_name}", dob, p.zip
        elif roll < 0.92:
            name, birth, zip_code = f"{p.first_name[0]}. {p.last_name}", dob, p.zip
        else:
            name, birth, zip_code = f"{p.first_name[0]}. {p.last_name}", None, None
        out.append(
            MemberRecord(
                "pharmacy",
                f"MBR-{n:05d}",
                name,
                birth,
                dob.year if dob else None,
                p.state,
                zip_code,
                p.patient_id,
            )
        )
    rng = Random("unify-patient:unknown")
    states = sorted({p.state for p in synthetic if p.state}) or ["TX"]
    for i, surname in enumerate(UNKNOWN, start=1):
        born = date(rng.randrange(1940, 2000), rng.randrange(1, 13), rng.randrange(1, 28))
        out.append(
            MemberRecord(
                "pharmacy",
                f"MBR-9{i:04d}",
                f"{rng.choice('ABCDEFGHJKLM')}. {surname}",
                born,
                born.year,
                rng.choice(states),
                None,
            )
        )
    return out


def match_all(records: list[MemberRecord], patients: list[Patient]) -> list[PatientMatch]:
    p1: dict[tuple, list[str]] = {}
    p2: dict[tuple, list[str]] = {}
    p3: dict[tuple, list[str]] = {}
    for p in patients:
        last, first = _norm(p.last_name), _norm(p.first_name)
        if p.birth_date:
            p1.setdefault((last, first, p.birth_date), []).append(p.patient_id)
            if p.zip:
                p2.setdefault((last, first[:1], p.birth_date, p.zip[:5]), []).append(p.patient_id)
            if p.state:
                p3.setdefault((last, p.birth_date.year, p.state), []).append(p.patient_id)
    out = []
    for r in records:
        last, first = _parse(r.name)
        tries = [
            (
                "P1",
                p1.get((last, first, r.birth_date), []) if r.birth_date and len(first) > 1 else [],
            ),
            (
                "P2",
                p2.get((last, first[:1], r.birth_date, (r.zip or "")[:5]), [])
                if r.birth_date and r.zip and first
                else [],
            ),
            ("P3", p3.get((last, r.birth_year, r.state), []) if r.birth_year and r.state else []),
        ]
        for rule, candidates in tries:
            if candidates:
                if len(candidates) > 1:
                    out.append(PatientMatch(r, "ambiguous", None, rule, None, sorted(candidates)))
                else:
                    _, confidence, status = RULES[rule]
                    out.append(PatientMatch(r, status, candidates[0], rule, confidence, candidates))
                break
        else:
            out.append(PatientMatch(r, "unmatched"))
    return out


def resolve(db: Session) -> tuple[list[Patient], list[PatientMatch]]:
    patients = list(db.scalars(select(Patient)))
    return patients, match_all(member_records(patients), patients)


def match_out(m: PatientMatch) -> dict:
    """Minimised for the steward: masked name, birth year, ZIP3; candidates by id."""
    return {
        "source": m.record.source,
        "source_label": SOURCES[m.record.source],
        "source_key": m.record.key,
        "name_in_source": mask_name(m.record.name),
        "birth_year": m.record.birth_year,
        "date_of_birth_given": m.record.birth_date is not None,
        "state": m.record.state,
        "zip3": (m.record.zip or "")[:3] or None,
        "status": m.status,
        "status_label": STATUS_LABEL[m.status],
        "rule": m.rule,
        "rule_label": RULES[m.rule][0] if m.rule else None,
        "confidence": m.confidence,
        "patient_id": m.patient_id,
        "candidates": m.candidates,
        **steward_fields(m),
    }


def summary(db: Session) -> dict:
    patients, matches = resolve(db)
    apply_decisions(db, "patient", matches)
    counts = {s: dict.fromkeys(STATUS_LABEL, 0) for s in SOURCES}
    for m in matches:
        counts[m.record.source][m.status] += 1
    merged = {m.patient_id for m in matches if m.status in ("merged", "steward_merged")}
    synthetic = [p for p in patients if p.origin == PatientOrigin.SYNTHETIC]
    return {
        "domain": "patient",
        "sources": [
            {"source": s, "label": label, "counts": counts[s]} for s, label in SOURCES.items()
        ],
        "rules": [
            {"rule": r, "label": label, "confidence": c, "status": st}
            for r, (label, c, st) in RULES.items()
        ],
        "status_labels": STATUS_LABEL,
        "profiles": len(synthetic),
        "profiles_with_merged_sources": len(merged),
        "records": len(matches),
        "exceptions": [match_out(m) for m in matches if m.status != "merged"],
        "decidable_statuses": sorted(DECIDABLE),
    }

"""Which refills count as verified dispensing (care audit F-05).

Claims records and refills the care team recorded are verified. A refill the patient reported
(source "patient") is their account of an event: it is kept and shown as patient-reported, and
counts towards days covered, gaps, quality measures and engine inputs only once a care manager
confirms it. One rule for every reader, so no figure counts a report another leaves out."""

from sqlalchemy import ColumnElement, or_

from app.models import MedicationFill
from app.models.enums import FillSource


def verified() -> ColumnElement[bool]:
    """WHERE clause: the fills that count as dispensing."""
    return or_(
        MedicationFill.source != FillSource.PATIENT, MedicationFill.confirmed_at.is_not(None)
    )


def unconfirmed_report() -> ColumnElement[bool]:
    """WHERE clause: patient-reported refills a care manager has not confirmed."""
    return (MedicationFill.source == FillSource.PATIENT) & MedicationFill.confirmed_at.is_(None)


def is_verified(f: MedicationFill) -> bool:
    return f.source != FillSource.PATIENT or f.confirmed_at is not None

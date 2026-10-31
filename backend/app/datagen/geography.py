"""The synthetic world's places (BIZ-11), applied on every build with the same rules as
migration c7f3a9e2b5d1's data step: synthetic library content with no permitted places is for
the United States (the US-market demo), synthetic library patient content carries the demo
hospital's US clearance, and territories follow the representatives' assignments. Content a
person proposed is never given places."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import jurisdiction
from app.models import CareClearance, Content, Hcp, RepHcp, RepTerritory, Territory
from app.models.enums import TargetType

SYNTHETIC_AUTHORITY = "Synthetic demo hospital clinical governance (synthetic)"
SYNTHETIC_REFERENCE = "SYN-CARE-0001 (synthetic)"


def apply(db: Session) -> dict[str, int]:
    changed = {"content_us": 0, "care_clearances": 0, "territories": 0, "rep_territories": 0}
    library = db.scalars(select(Content).where(Content.origin == "library")).all()
    for c in library:
        if not c.jurisdictions:
            c.jurisdictions = ["US"]
            changed["content_us"] += 1
    cleared = set(db.scalars(select(CareClearance.content_id)))
    for c in library:
        if c.audience == TargetType.PATIENT and c.content_id not in cleared:
            db.add(
                CareClearance(
                    content_id=c.content_id, country="US", decision="cleared",
                    authority=SYNTHETIC_AUTHORITY, reference=SYNTHETIC_REFERENCE,
                )
            )  # fmt: skip
            changed["care_clearances"] += 1
    known = set(db.scalars(select(Territory.territory_id)))
    links = set(db.execute(select(RepTerritory.rep_user_id, RepTerritory.territory_id)).all())
    wanted = set()
    assigned = select(RepHcp.rep_user_id, Hcp).join(Hcp, Hcp.hcp_id == RepHcp.hcp_id)
    for rep_id, hcp in db.execute(assigned):
        country, region = jurisdiction.place_of(hcp)
        if not country:
            continue
        code = jurisdiction.jurisdiction_code(country, region)
        if code not in known:
            db.add(Territory(territory_id=code, country=country, region=region))
            known.add(code)
            changed["territories"] += 1
        wanted.add((rep_id, code))
    db.flush()  # territories before the links that name them
    for rep_id, code in sorted(wanted - links):
        db.add(RepTerritory(rep_user_id=rep_id, territory_id=code))
        changed["rep_territories"] += 1
    db.flush()
    return changed

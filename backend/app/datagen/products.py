"""Synthetic product catalogue and two promotional demo items (BIZ-02, owner decision
2026-10-31). Every product, approval reference and file here is invented and labelled
synthetic: no real medicine, authorisation or claim."""

from datetime import date, datetime, time, timedelta

from sqlalchemy.orm import Session

from app.content import attachments
from app.models import Content, ContentReview, Product, ProductApproval
from app.models.enums import MlrStatus, TargetType

SYNTHETIC_NOTE = "Synthetic demonstration product: invented, not a real medicine."
CLAIM = {"text": "Synthetic claim for demonstration", "reference": "Synthetic study SYN-1"}
SAFETY = "Synthetic safety information for demonstration."
PRODUCTS = [
    (
        "PRD_001", "SYN-Gluco 100 (synthetic)", "Diabetes",
        "Adults with type 2 diabetes (synthetic indication for demonstration).",
        {"US": ("approved", "SYN-US-MA-0001 (synthetic)"), "GB": ("pending", None)},
    ),
    (
        "PRD_002", "SYN-Cardio 25 (synthetic)", "Cardiovascular",
        "Adults with hypertension (synthetic indication for demonstration).",
        {"US": ("approved", "SYN-US-MA-0002 (synthetic)"), "DE": ("not_approved", None)},
    ),
    (
        "PRD_003", "SYN-Lipid 10 (synthetic)", "Cholesterol",
        "Adults with raised cholesterol (synthetic indication for demonstration).",
        {"GB": ("approved", "SYN-UK-MA-0003 (synthetic)"), "US": ("pending", None)},
    ),
]  # fmt: skip
PITCHES = [
    ("PRD_001", "diabetes", "SYN-Gluco 100: synthetic outcomes overview"),
    ("PRD_002", "hypertension", "SYN-Cardio 25: synthetic dosing guide"),
]


def demo_pdf(title: str) -> bytes:
    """A one-page PDF saying it is synthetic demonstration material."""
    text = f"{title} - SYNTHETIC DEMONSTRATION MATERIAL. Not a real product or claim."
    text = text.replace("\\", "").replace("(", "[").replace(")", "]")
    stream = f"BT /F1 12 Tf 50 750 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def seed(db: Session, as_of: date) -> list[Content]:
    """Products with per-country approvals, and two approved promotional items with a PDF each.
    Called once on a fresh build; a rebuild restores the catalogue instead."""
    for pid, name, area, indication, approvals in PRODUCTS:
        db.add(
            Product(
                product_id=pid, name=name, therapy_area=area, indication=indication, synthetic=True
            )
        )
        for country, (status, reference) in approvals.items():
            db.add(
                ProductApproval(product_id=pid, country=country, status=status, reference=reference)
            )
    db.flush()
    from app.content.governance import _next_id

    pitches = []
    for pid, measure, title in PITCHES:
        cid = _next_id(db)
        product = db.get(Product, pid)
        c = Content(
            content_id=cid, version=1, lineage_id=cid, origin="library", title=title,
            body=f"{title}. Synthetic demonstration material for representatives to present.",
            audience=TargetType.HCP, action_type="share_study", topic=f"{measure}_product",
            measure=measure, channels=["email", "portal", "rep_visit"],
            mlr_status=MlrStatus.APPROVED, effective_date=as_of - timedelta(days=420),
            expiry_date=as_of + timedelta(days=700), classification="promotional",
            product_id=pid, product=product.name, jurisdictions=["US"],
            claims=[CLAIM], indication=product.indication, safety_info=SAFETY,
            labelling_note=SYNTHETIC_NOTE,
            submitted_at=datetime.combine(as_of - timedelta(days=434), time(9)),
            decided_at=datetime.combine(as_of - timedelta(days=420), time(11)),
        )  # fmt: skip
        db.add(c)
        db.flush()
        pitches.append(c)
        data = demo_pdf(title)
        from app.models import ContentAttachment
        from app.storage import sha256, store_for

        db.add(
            ContentAttachment(
                content_id=cid, file_name=f"{pid.lower()}-synthetic-overview.pdf",
                media_type=attachments.KINDS["pdf"], size=len(data), sha256=sha256(data),
                storage_key=store_for(db).put(data),
            )
        )  # fmt: skip
        db.flush()
        db.add(
            ContentReview(
                content_id=cid, content_version=1, decision="approve", previous_status="pending",
                resulting_status=MlrStatus.APPROVED, attachments=attachments.snapshot(db, cid),
                comment="Synthetic demonstration approval (seeded).",
            )
        )  # fmt: skip
    db.flush()
    return pitches

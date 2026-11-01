"""Files attached to a content version (BIZ-02, owner decisions 2026-10-31).

- PDF, PowerPoint (PPTX) and legacy PowerPoint (PPT) only, recognised from their bytes (the
  extension must agree), at most `MAX_BYTES` each and `MAX_PER_VERSION` per version.
- Attachments change only while the version is a draft, by its author (library material: by
  Compliance). A new version copies the references; the bytes are never copied or changed.
- An MLR decision records the attachment set it covered (`content_review.attachments`), and
  every read checks the bytes against the recorded SHA-256 and, for approved material, against
  the approved set: approved material can never change silently.
- Bytes are read and written only through the storage interface (app/storage).
- A file is "material" (HCPs may open it with approved content) or "evidence" (supports
  claims; only the author and MLR open it). Claims name their supporting files by id (BIZ-06).
"""

import io
import zipfile

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.models import Content, ContentAttachment, ContentReview, User
from app.models.enums import MlrStatus
from app.storage import StoredFileMissing, sha256, store_for

MAX_BYTES = 15 * 1024 * 1024
MAX_PER_VERSION = 5
KINDS = {
    "pdf": "application/pdf",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ppt": "application/vnd.ms-powerpoint",
}
# A PPTX is a zip: refuse archives that would expand far beyond their size.
ZIP_MAX_MEMBERS, ZIP_MAX_EXPANDED = 5000, 200 * 1024 * 1024
OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")


def _error(code: str, message: str, http: int = status.HTTP_422_UNPROCESSABLE_CONTENT):
    return HTTPException(http, {"code": code, "message": message})


def detect(data: bytes) -> str | None:
    """The file kind from its bytes, or None."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                infos = z.infolist()
                names = {i.filename for i in infos}
                if (
                    len(infos) > ZIP_MAX_MEMBERS
                    or sum(i.file_size for i in infos) > ZIP_MAX_EXPANDED
                ):
                    return None
                if "[Content_Types].xml" in names and "ppt/presentation.xml" in names:
                    return "pptx"
        except zipfile.BadZipFile:
            return None
        return None
    if data.startswith(OLE_SIGNATURE) and "PowerPoint Document".encode("utf-16-le") in data:
        return "ppt"
    return None


def validate(file_name: str, data: bytes) -> tuple[str, str]:
    """(clean file name, media type) for an acceptable upload; refuses anything else."""
    name = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()[:200]
    if not name:
        raise _error("invalid_file", "The file has no name.")
    if not data:
        raise _error("invalid_file", "The file is empty.")
    if len(data) > MAX_BYTES:
        raise _error("file_too_large", "Files may be at most 15 MB.", 413)
    kind = detect(data)
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if kind is None or extension != kind:
        raise _error(
            "invalid_file",
            "Only PDF and PowerPoint (PPTX, PPT) files are accepted, and the file must be what "
            "its name says.",
        )
    return name, KINDS[kind]


def of(db: Session, content_id: str) -> list[ContentAttachment]:
    return list(
        db.scalars(
            select(ContentAttachment)
            .where(ContentAttachment.content_id == content_id)
            .order_by(ContentAttachment.id)
        )
    )


def signature(db: Session, content_id: str) -> list[str]:
    """The attachment set by content, order-independent (revision comparison)."""
    return sorted(a.sha256 for a in of(db, content_id))


KINDS_OF_FILE = ("material", "evidence")


def supports(db: Session, content_id: str) -> dict[int, list[str]]:
    """file id -> keys of the claims it supports."""
    c = db.get(Content, content_id)
    out: dict[int, list[str]] = {}
    for claim in (c.claims if c else None) or []:
        for i in claim.get("evidence") or []:
            out.setdefault(i, []).append(claim.get("key"))
    return out


def snapshot(db: Session, content_id: str) -> list[dict]:
    """The file set a decision covered: each file, its kind and the claims it supports."""
    links = supports(db, content_id)
    return [
        {
            "id": a.id, "file_name": a.file_name, "sha256": a.sha256, "kind": a.kind,
            "claims": links.get(a.id, []),
        }
        for a in of(db, content_id)
    ]  # fmt: skip


def _editable(user: User, c: Content) -> None:
    from app.content import governance

    if not governance.is_author(user, c):
        raise _error("forbidden", "Only the author can change this version's files.", 403)
    if c.mlr_status != MlrStatus.DRAFT:
        raise _error(
            "not_editable",
            f"{governance.label(c)} is no longer a draft: its files no longer change. Open a new "
            "version to change them.",
            status.HTTP_409_CONFLICT,
        )


def add(
    db: Session, user: User, c: Content, file_name: str, data: bytes, kind: str = "material"
) -> ContentAttachment:
    _editable(user, c)
    if kind not in KINDS_OF_FILE:
        raise _error("invalid_field", "A file is material or evidence.")
    if len(of(db, c.content_id)) >= MAX_PER_VERSION:
        raise _error("too_many_files", f"A version may carry at most {MAX_PER_VERSION} files.")
    name, media_type = validate(file_name, data)
    key = store_for(db).put(data)
    a = ContentAttachment(
        content_id=c.content_id, file_name=name, media_type=media_type, size=len(data),
        sha256=sha256(data), storage_key=key, uploaded_by_user_id=user.id, kind=kind,
    )  # fmt: skip
    db.add(a)
    db.flush()
    from app.content import governance

    governance._edited_by(c, user)
    audit.record(
        db, "content_attachment_added", "content", c.content_id, actor=user.username,
        actor_role=user.role,
        detail={
            "attachment_id": a.id, "media_type": media_type, "size": a.size, "sha256": a.sha256,
        },
    )  # fmt: skip
    return a


def remove(db: Session, user: User, c: Content, a: ContentAttachment) -> None:
    _editable(user, c)
    key = a.storage_key
    # Claims stop naming it.
    if c.claims:
        c.claims = [
            {**x, "evidence": [i for i in x.get("evidence") or [] if i != a.id]} for x in c.claims
        ]
    db.delete(a)
    db.flush()
    if db.scalar(select(ContentAttachment.id).where(ContentAttachment.storage_key == key)) is None:
        store_for(db).delete(key)
    audit.record(
        db, "content_attachment_removed", "content", c.content_id, actor=user.username,
        actor_role=user.role, detail={"attachment_id": a.id, "sha256": a.sha256},
    )  # fmt: skip


def copy_to(db: Session, source: Content, target: Content, user: User) -> dict[int, int]:
    """A new version starts with the previous version's files (references only). Returns
    old file id -> new file id, so claims keep their evidence."""
    moved = {}
    for a in of(db, source.content_id):
        copy = ContentAttachment(
            content_id=target.content_id, file_name=a.file_name, media_type=a.media_type,
            size=a.size, sha256=a.sha256, storage_key=a.storage_key, kind=a.kind,
            uploaded_by_user_id=user.id,
        )  # fmt: skip
        db.add(copy)
        db.flush()
        moved[a.id] = copy.id
    return moved


def approved_set(db: Session, c: Content) -> list[dict] | None:
    """The attachment set of the decision that approved this version."""
    review = db.scalar(
        select(ContentReview)
        .where(
            ContentReview.content_id == c.content_id,
            ContentReview.decision.in_(("approve", "confirm_minor")),
        )
        .order_by(ContentReview.id.desc())
    )
    return review.attachments if review is not None else None


class Tampered(Exception):
    pass


def verify_all(db: Session, c: Content) -> None:
    """Every file of the version is present and unchanged (before an approval)."""
    store = store_for(db)
    for a in of(db, c.content_id):
        try:
            data = store.get(a.storage_key)
        except StoredFileMissing as exc:
            raise _error("file_missing", f"{a.file_name} is missing from storage.", 409) from exc
        if sha256(data) != a.sha256:
            raise _error("file_changed", f"{a.file_name} does not match its checksum.", 409)


def read(db: Session, c: Content, a: ContentAttachment, user: User | None = None) -> bytes:
    """The file's bytes, after checking them against the recorded checksum and, for approved
    material, against the set the approval covered. A mismatch is refused and audited."""
    try:
        data = store_for(db).get(a.storage_key)
        problem = None if sha256(data) == a.sha256 else "checksum"
    except StoredFileMissing:
        data, problem = b"", "missing"
    if problem is None and c.mlr_status in (MlrStatus.APPROVED, MlrStatus.SUPERSEDED):
        covered = approved_set(db, c)
        if covered is not None and {
            "id": a.id,
            "file_name": a.file_name,
            "sha256": a.sha256,
        } not in [{k: x.get(k) for k in ("id", "file_name", "sha256")} for x in covered]:
            problem = "not_in_approved_set"
    if problem:
        audit.record(
            db, "content_attachment_integrity_failed", "content", c.content_id,
            actor=user.username if user else "system", actor_role=user.role if user else "system",
            detail={"attachment_id": a.id, "problem": problem},
        )  # fmt: skip
        db.commit()
        raise _error(
            "file_integrity", "This file cannot be shown: it failed its integrity check.", 409
        )
    return data


def attachment_out(a: ContentAttachment, claims: list[str] | None = None) -> dict:
    return {
        "id": a.id,
        "kind": a.kind,
        "claims": claims or [],
        "file_name": a.file_name,
        "media_type": a.media_type,
        "size": a.size,
        "sha256": a.sha256,
        "uploaded_at": a.uploaded_at,
    }


# --- HCP access ------------------------------------------------------------------------------


def open_for_hcp(db: Session, hcp_id: str, c: Content, channel: str) -> bool:
    """Whether this approved material may be shown to the HCP now: approved and in date, for
    HCPs, cleared for the channel and the HCP's country, its product approved there
    (promotional), and the HCP not opted out of promotional contact. Re-checked on every read."""
    return not pitch_failures(db, hcp_id, c, channel)


def pitch_failures(db: Session, hcp_id: str, c: Content, channel: str) -> list[str]:
    """Why this material may not be shown to the HCP on this channel now (gate codes); empty
    when it may. The meeting form lists only material with none (F-05)."""
    from app.commercial import hcp_contact
    from app.core import clock, jurisdiction
    from app.models import Hcp
    from app.models.enums import TargetType
    from app.nba import gates

    hcp = db.get(Hcp, hcp_id)
    if hcp is None:
        return ["unknown_hcp"]
    place = jurisdiction.place_of(hcp)
    failures = gates.content_failures(c, TargetType.HCP, channel, clock.get_today(db), *place)
    if c.classification == "promotional" and hcp_contact.opted_out(db, hcp, channel):
        failures.append(gates.HCP_OPTED_OUT)
    return failures


def hcp_route(db: Session, hcp_id: str, a: ContentAttachment) -> Content | None:
    """The content an HCP reaches this file through, if any: a delivery to them, or the
    approved pitch of a meeting with them that is not cancelled, and only while the material
    stays open for them."""
    from app.commercial.tasks import MODES
    from app.models import HcpTask, Interaction
    from app.models.enums import TargetType

    c = db.get(Content, a.content_id)
    if c is None or a.kind != "material":
        return None
    delivered = db.scalar(
        select(Interaction).where(
            Interaction.target_type == TargetType.HCP,
            Interaction.target_id == hcp_id,
            Interaction.source == "nba",
            Interaction.content_id == c.content_id,
        )
    )
    if delivered is not None and open_for_hcp(db, hcp_id, c, delivered.channel):
        return c
    meeting = db.scalar(
        select(HcpTask).where(
            HcpTask.kind == "meeting",
            HcpTask.hcp_id == hcp_id,
            HcpTask.pitch_content_id == c.content_id,
            HcpTask.status != "cancelled",
        )
    )
    if meeting is not None and open_for_hcp(db, hcp_id, c, MODES.get(meeting.mode or "in_person")):
        return c
    return None


def hcp_files(db: Session, hcp_id: str, c: Content | None, channel: str) -> list[dict] | None:
    """The files an HCP may open with this material (None when it is not open for them)."""
    if c is None or not open_for_hcp(db, hcp_id, c, channel):
        return None
    # Material only: evidence is internal review material (BIZ-06).
    return [
        {"id": a.id, "file_name": a.file_name, "size": a.size, "media_type": a.media_type}
        for a in of(db, c.content_id)
        if a.kind == "material"
    ]

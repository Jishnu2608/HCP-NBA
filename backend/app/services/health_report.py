"""A patient's own health report, as a PDF to take to any doctor (`GET /api/me/report`).

Built only from what the patient already sees in the portal (`care.health_record` with
`for_patient=True`, their own refills, readings and check-ins): no risk score, no care-team-only
note, no engine recommendation. The record comes from the session, never from the request.

Period: the last 12 months for refills, coverage, instructions, consultation answers,
readings and check-ins; current conditions and medications are always listed.

`build` returns plain data (tested on its own); `render` turns it into PDF bytes with
reportlab. Text is set in the PDF base fonts, so it is reduced to Latin-1 first.
"""

from __future__ import annotations

import io
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import mean

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clinical import fills as fill_rules
from app.clinical import plan, vocabulary
from app.core import clock
from app.core.permissions import Permission, can
from app.mail.templates import report_downloaded_email
from app.mail.transport import get_mailer
from app.models import CheckIn, HealthReading, MedicationFill, Patient, User
from app.models.enums import CareNoteKind, CareRequestType, ConditionStatus, ReviewStatus
from app.models.tables import utcnow
from app.services import serializers as out
from app.services.errors import Forbidden
from app.services.self_service import own_health, own_patient

log = logging.getLogger("nba.report")

PERIOD_DAYS = 365
MONTHS = 12
RECENT_READINGS = 6


def _month_starts(today: date) -> list[date]:
    first = today.replace(day=1)
    months = []
    for _ in range(MONTHS):
        months.append(first)
        first = (first - timedelta(days=1)).replace(day=1)
    return list(reversed(months))


def _coverage(fills: list[MedicationFill], today: date) -> list[dict]:
    """Share of each of the last 12 calendar months with medicine on hand, from the refills
    (a refill covers its days of supply; an early refill carries over, as for days covered).
    Days before the first refill are not counted, as for days covered: a month entirely before
    it has no figure."""
    covered: set[date] = set()
    carry = None
    for f in sorted(fills, key=lambda f: f.fill_date):
        start = max(f.fill_date, carry) if carry else f.fill_date
        for n in range(f.days_supply):
            covered.add(start + timedelta(days=n))
        carry = start + timedelta(days=f.days_supply)
    rows = []
    for start in _month_starts(today):
        end = (start + timedelta(days=32)).replace(day=1)
        days = [start + timedelta(days=n) for n in range((end - start).days)]
        first = min((f.fill_date for f in fills), default=None)
        days = [d for d in days if d <= today and first is not None and d >= first]
        on = sum(1 for d in days if d in covered)
        rows.append({"month": start, "days": len(days), "covered": on})
    return rows


def _reading_summary(db: Session, patient_id: str, since: datetime) -> list[dict]:
    current = plan.plan_out(db, patient_id)
    if current is None:
        return []
    items = []
    for m in current["measures"]:
        rows = db.scalars(
            select(HealthReading)
            .where(
                HealthReading.patient_id == patient_id,
                HealthReading.measure == m["key"],
                HealthReading.taken_at >= since,
            )
            .order_by(HealthReading.taken_at)
        ).all()
        components = []
        for c in m["components"]:
            values = [r.values[c["key"]] for r in rows if c["key"] in (r.values or {})]
            target = m["targets"].get(c["key"]) or {}
            within = None
            if values and (target.get("low") is not None or target.get("high") is not None):
                low, high = target.get("low"), target.get("high")
                within = sum(
                    1 for v in values if (low is None or v >= low) and (high is None or v <= high)
                )
            components.append(
                {
                    "label": c["label"],
                    "unit": c["unit"],
                    "count": len(values),
                    "average": round(mean(values), 1) if values else None,
                    "lowest": min(values) if values else None,
                    "highest": max(values) if values else None,
                    "target": target or None,
                    "within_target": within,
                }
            )
        items.append(
            {
                "label": m["label"],
                "count": len(rows),
                "components": components,
                "recent": [
                    {"taken_at": r.taken_at, "values": r.values} for r in rows[-RECENT_READINGS:]
                ],
                "component_keys": [(c["key"], c["unit"]) for c in m["components"]],
            }
        )
    return items


def build(db: Session, user: User) -> dict:
    """Everything the report shows, for the signed-in patient only."""
    if not can(user, Permission.SELF_REPORT_DOWNLOAD):
        raise Forbidden("Your account cannot download a health report.")
    patient: Patient = own_patient(db, user)
    record = own_health(db, user)
    today = clock.get_today(db)
    since_day = today - timedelta(days=PERIOD_DAYS)
    since = datetime.combine(since_day, datetime.min.time())

    conditions = [c for c in record["conditions"] if c["status"] != ConditionStatus.DISMISSED]
    fills = db.scalars(
        select(MedicationFill)
        .where(MedicationFill.patient_id == patient.patient_id)
        .order_by(MedicationFill.fill_date)
    ).all()
    fills_by_therapy: dict[int, list[MedicationFill]] = defaultdict(list)
    for f in fills:
        fills_by_therapy[f.therapy_id].append(f)

    current, stopped = [], []
    for m in record["medications"]:
        status = m["review_status"]
        if status == ReviewStatus.STOPPED:
            if m["end_date"] and m["end_date"] >= since_day:
                stopped.append(m)
            continue
        if status not in (ReviewStatus.CONFIRMED, ReviewStatus.REPORTED):
            continue
        own = fills_by_therapy.get(m["therapy_id"], [])
        current.append(
            m
            | {
                # Days covered come from verified fills only; a refill the patient reported is
                # listed and labelled, not counted until confirmed (care audit F-05).
                "coverage": _coverage([f for f in own if fill_rules.is_verified(f)], today)
                if status == ReviewStatus.CONFIRMED
                else [],
                "refills": [
                    {
                        "date": f.fill_date,
                        "days_supply": f.days_supply,
                        "patient_reported": not fill_rules.is_verified(f),
                    }
                    for f in own
                    if f.fill_date >= since_day
                ],
            }
        )

    # Medicines under the condition they treat; anything else listed after.
    groups = []
    placed: set[int] = set()
    for c in conditions:
        measure = vocabulary.measure_of_condition(c["condition"])
        meds = [m for m in current if measure and m["measure"] == measure]
        placed |= {m["therapy_id"] for m in meds}
        groups.append({"condition": c, "medications": meds})
    other = [m for m in current if m["therapy_id"] not in placed]

    instructions = [
        n
        for n in record["notes"]
        if n["kind"] == CareNoteKind.HCP_INSTRUCTION and n["created_at"] >= since
    ]
    consultations = []
    for r in record["requests"]:
        if r["type"] != CareRequestType.CONSULTATION or r["created_at"] < since:
            continue
        consultations.append(
            {
                "asked_on": r["created_at"],
                "question": r["reason"],
                "status": r["status_label"],
                "hcp": r["assigned_hcp"]["name"] if r["assigned_hcp"] else None,
                "answers": [n for n in r["notes"] if n["kind"] == CareNoteKind.HCP_INSTRUCTION],
            }
        )

    checkins = db.scalars(
        select(CheckIn).where(CheckIn.patient_id == patient.patient_id, CheckIn.day >= since_day)
    ).all()
    medicine_days = {c.day for c in checkins if c.item == plan.MEDICATION}

    return {
        "generated_on": today,
        "period": {"start": since_day, "end": today},
        "patient": {
            "name": f"{patient.first_name} {patient.last_name}".strip(),
            "birth_date": patient.birth_date,
            "sex": patient.sex,
            "location": out.location_label(patient),
            "reference": patient.patient_id,
        },
        "condition_groups": groups,
        "other_medications": other,
        "stopped_medications": stopped,
        "care_team": record["care_team"],
        "instructions": instructions,
        "consultations": consultations,
        "readings": _reading_summary(db, patient.patient_id, since),
        "checkins": {
            "days": len({c.day for c in checkins}),
            "medicine_days": len(medicine_days),
        },
    }


# --- PDF ------------------------------------------------------------------------------------

# A Unicode TrueType font so names and medicines outside Latin-1 print as written: DejaVu Sans
# where it is installed (Linux; the Docker image installs fonts-dejavu-core), Arial on Windows,
# else reportlab's own Vera, which always ships with it but covers fewer letters.
_FONT_CANDIDATES = (
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
)  # fmt: skip


@lru_cache(maxsize=1)
def report_font() -> dict:
    """Registers the report's font once: {"regular", "bold", "chars"} (the code points it can
    draw)."""
    import reportlab
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    bundled = Path(reportlab.__file__).parent / "fonts"
    candidates = [*_FONT_CANDIDATES, (bundled / "Vera.ttf", bundled / "VeraBd.ttf")]
    for regular, bold in candidates:
        if Path(regular).is_file() and Path(bold).is_file():
            pdfmetrics.registerFont(TTFont("ReportSans", str(regular)))
            pdfmetrics.registerFont(TTFont("ReportSans-Bold", str(bold)))
            chars = set(pdfmetrics.getFont("ReportSans").face.charToGlyph)
            return {"regular": "ReportSans", "bold": "ReportSans-Bold", "chars": chars}
    return {"regular": "Helvetica", "bold": "Helvetica-Bold", "chars": set(range(32, 256))}


def _drawable(s: str) -> str:
    """Characters the report font cannot draw become "?" (never an empty box)."""
    chars = report_font()["chars"]
    return "".join(c if ord(c) in chars or c in "\n\t" else "?" for c in s)


def _text(value) -> str:
    """Text the report font can draw, escaped for reportlab's paragraph markup."""
    s = "" if value is None else str(value)
    chars = report_font()["chars"]
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'),
                 ("–", "-"), ("—", "-"), ("≥", ">="), ("≤", "<=")):  # fmt: skip
        if ord(a) not in chars:
            s = s.replace(a, b)
    s = _drawable(s)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _day(d) -> str:
    if d is None:
        return "-"
    if isinstance(d, datetime):
        d = d.date()
    return f"{d:%b} {d.day}, {d.year}"


def _or_dash(x) -> str:
    return "-" if x is None else str(x)


def _pct(x) -> str:
    return "-" if x is None else f"{round(x * 100)}%"


def render(data: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    ink, muted, line, soft, brand = (
        colors.HexColor("#172033"),
        colors.HexColor("#526174"),
        colors.HexColor("#d8e0e8"),
        colors.HexColor("#f6f8fb"),
        colors.HexColor("#2563a6"),
    )
    font = report_font()
    regular, bold = font["regular"], font["bold"]
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "body", parent=base["Normal"], fontName=regular, fontSize=9.5, leading=13, textColor=ink
    )
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=10.5, textColor=muted)
    h1 = ParagraphStyle("h1", parent=body, fontSize=17, leading=21, fontName=bold)
    h2 = ParagraphStyle(
        "h2", parent=body, fontSize=12, leading=15, fontName=bold,
        spaceBefore=10, spaceAfter=4, textColor=brand,
    )  # fmt: skip
    h3 = ParagraphStyle("h3", parent=body, fontName=bold, spaceBefore=4)
    cell = ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11, alignment=TA_LEFT)

    def p(text, style=body):
        return Paragraph(text, style)

    def table(rows, widths, header=True):
        t = Table(
            [[c if not isinstance(c, str) else p(c, cell) for c in r] for r in rows],
            colWidths=widths,
            repeatRows=1 if header else 0,
        )
        style = [
            ("GRID", (0, 0), (-1, -1), 0.4, line),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        if header:
            style += [("BACKGROUND", (0, 0), (-1, 0), soft)]
        t.setStyle(TableStyle(style))
        return t

    width = A4[0] - 30 * mm
    story = []
    pt = data["patient"]
    story += [
        p("Health report", h1),
        p(
            f"Prepared for the patient to share with their own doctor. "
            f"Covers {_day(data['period']['start'])} to {_day(data['period']['end'])}.",
            small,
        ),
        Spacer(1, 6),
    ]
    details = [
        ["Name", _text(pt["name"]), "Date of birth", _day(pt["birth_date"])],
        ["Location", _text(pt["location"] or "-"), "Patient reference", _text(pt["reference"])],
        ["Report date", _day(data["generated_on"]), "Sex", _text(pt["sex"] or "-")],
    ]
    t = Table([[p(f"<b>{a}</b>", cell), p(b, cell), p(f"<b>{c}</b>", cell), p(d, cell)]
               for a, b, c, d in details],
              colWidths=[33 * mm, width / 2 - 33 * mm] * 2)  # fmt: skip
    t.setStyle(
        TableStyle([("BACKGROUND", (0, 0), (-1, -1), soft), ("BOX", (0, 0), (-1, -1), 0.4, line)])
    )
    story.append(t)

    def medication_block(m) -> list:
        status = {
            ReviewStatus.CONFIRMED: "Confirmed by the care team",
            ReviewStatus.REPORTED: "Reported by the patient, not yet reviewed by the care team",
        }.get(m["review_status"], m["review_status"])
        lines = [
            p(
                f"<b>{_text(m['drug_name'])}</b>  <font color='#526174'>{_text(status)}</font>",
                body,
            ),
        ]
        facts = [
            f"Dose: {_text(m.get('dose_instructions') or '-')}",
            f"Schedule: {_text(m.get('schedule') or '-')}",
            f"Since: {_day(m.get('start_date'))}",
        ]
        if m.get("days_supply"):
            facts.append(f"{m['days_supply']}-day supply")
        if m.get("prescriber"):
            facts.append(f"Prescriber: {_text(m['prescriber'])}")
        lines.append(p(" &middot; ".join(facts), small))
        if m["review_status"] == ReviewStatus.CONFIRMED:
            lines.append(
                p(
                    f"Days covered (last 12 months): <b>{_pct(m.get('pdc'))}</b> &middot; "
                    f"Last refill: {_day(m.get('last_fill_date'))} &middot; "
                    f"Days without medicine now: {_or_dash(m.get('gap_days'))}",
                    small,
                )
            )
            cov = m["coverage"]
            if cov:
                head = [f"{c['month']:%b}" for c in cov]
                vals = [
                    f"{round(100 * c['covered'] / c['days'])}%" if c["days"] else "-" for c in cov
                ]
                ct = Table([head, vals], colWidths=[width / len(cov)] * len(cov))
                style = [
                    ("FONTSIZE", (0, 0), (-1, -1), 7),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("GRID", (0, 0), (-1, -1), 0.3, line),
                    ("TEXTCOLOR", (0, 0), (-1, 0), muted),
                ]
                for i, c in enumerate(cov):
                    if not c["days"]:
                        continue
                    share = c["covered"] / c["days"]
                    shade = colors.Color(0.15, 0.39, 0.65, alpha=0.12 + 0.6 * share)
                    style.append(("BACKGROUND", (i, 1), (i, 1), shade))
                ct.setStyle(TableStyle(style))
                lines += [Spacer(1, 2), p("Share of each month with medicine on hand", small), ct]
            if m["refills"]:
                lines.append(
                    p(
                        "Refills: "
                        + ", ".join(
                            f"{_day(r['date'])} ({r['days_supply']} d"
                            + (", patient-reported" if r.get("patient_reported") else "")
                            + ")"
                            for r in m["refills"]
                        ),
                        small,
                    )
                )
        lines.append(Spacer(1, 6))
        return [KeepTogether(lines)]

    story.append(p("Conditions and their medicines", h2))
    if not data["condition_groups"] and not data["other_medications"]:
        story.append(p("No conditions or medicines are on record.", small))
    for g in data["condition_groups"]:
        c = g["condition"]
        state = {
            ConditionStatus.CONFIRMED: f"confirmed {_day(c.get('confirmed_at'))}",
            ConditionStatus.RESOLVED: "resolved",
            ConditionStatus.REPORTED: "reported by the patient, not yet reviewed",
        }.get(c["status"], c["status"])
        hcp = (
            f" &middot; HCP for this condition: {_text(c['routed_hcp'])}"
            if c.get("routed_hcp")
            else ""
        )
        story.append(
            p(f"{_text(c['label'])} <font color='#526174'>({_text(state)}){hcp}</font>", h3)
        )
        if not g["medications"]:
            story.append(p("No medicine recorded for this condition.", small))
        for m in g["medications"]:
            story += medication_block(m)
    if data["other_medications"]:
        story.append(p("Other medicines", h3))
        for m in data["other_medications"]:
            story += medication_block(m)

    if data["stopped_medications"]:
        story.append(p("Medicines stopped in the period", h2))
        story.append(
            table(
                [["Medicine", "Started", "Stopped"]]
                + [
                    [_text(m["drug_name"]), _day(m["start_date"]), _day(m["end_date"])]
                    for m in data["stopped_medications"]
                ],
                [width * 0.5, width * 0.25, width * 0.25],
            )
        )

    story.append(p("Care team", h2))
    team = data["care_team"]
    rows = [["Name", "Role"]]
    rows += [[_text(c["name"]), "Care manager"] for c in team["care_managers"]]
    for h in team["hcps"]:
        specialties = (
            ", ".join(s["label"] for s in h.get("specialties") or []) or "Healthcare professional"
        )
        rows.append(
            [_text(h["name"]), _text(specialties + (" (primary)" if h.get("is_primary") else ""))]
        )
    if len(rows) == 1:
        story.append(p("No care team is recorded.", small))
    else:
        story.append(table(rows, [width * 0.45, width * 0.55]))

    story.append(p("Instructions from the care team", h2))
    if not data["instructions"]:
        story.append(p("No instructions in the period.", small))
    else:
        story.append(
            table(
                [["Date", "From", "Instruction"]]
                + [
                    [
                        _day(n["created_at"]),
                        _text(n["hcp"] or n["author"] or "Care team"),
                        _text(n["text"]),
                    ]
                    for n in data["instructions"]
                ],
                [width * 0.16, width * 0.24, width * 0.6],
            )
        )

    story.append(p("Consultations", h2))
    if not data["consultations"]:
        story.append(p("No consultation was requested in the period.", small))
    for c in data["consultations"]:
        block = [
            p(
                f"<b>{_day(c['asked_on'])}</b> &middot; {_text(c['status'])}"
                + (f" &middot; {_text(c['hcp'])}" if c["hcp"] else ""),
                body,
            ),  # fmt: skip
            p(f"Question: {_text(c['question'] or '-')}", small),
        ]
        for a in c["answers"]:
            block.append(p(f"Answer ({_day(a['created_at'])}): {_text(a['text'])}", small))
        block.append(Spacer(1, 4))
        story.append(KeepTogether(block))

    story.append(p("Health plan readings", h2))
    if not data["readings"]:
        story.append(p("No health plan is set up.", small))
    for r in data["readings"]:
        story.append(
            p(f"{_text(r['label'])} <font color='#526174'>({r['count']} readings)</font>", h3)
        )
        if not r["count"]:
            story.append(p("No readings in the period.", small))
            continue
        rows = [["Part", "Average", "Lowest", "Highest", "Target", "Within target"]]
        for c in r["components"]:
            target = c["target"] or {}
            band = (
                f"{target.get('low', '') if target.get('low') is not None else ''}"
                f" - {target.get('high') if target.get('high') is not None else ''} {c['unit']}"
                if c["target"]
                else "-"
            )
            within = (
                f"{c['within_target']} of {c['count']}" if c["within_target"] is not None else "-"
            )
            rows.append([
                _text(c["label"]), f"{c['average']} {c['unit']}", f"{c['lowest']} {c['unit']}",
                f"{c['highest']} {c['unit']}", _text(band), within,
            ])  # fmt: skip
        story.append(
            table(
                rows,
                [width * 0.2, width * 0.15, width * 0.15, width * 0.15, width * 0.2, width * 0.15],
            )
        )
        recent = "; ".join(
            f"{_day(x['taken_at'])}: "
            + " / ".join(
                f"{x['values'].get(k)}" for k, _ in r["component_keys"] if k in x["values"]
            )
            + f" {r['component_keys'][0][1]}"
            for x in r["recent"]
        )
        story.append(p(f"Latest readings: {_text(recent)}", small))
    ck = data["checkins"]
    story.append(
        p(
            f"Daily check-ins: {ck['days']} days with a check-in; "
            f"medicines confirmed as taken on {ck['medicine_days']} days.",
            small,
        )
    )

    story += [
        Spacer(1, 12),
        p(
            "This report was generated from the patient's portal on "
            f"{_day(data['generated_on'])}. It lists what the patient and their care team "
            "recorded; it is not a substitute for the clinical record, and medicines should be "
            "checked "
            "with the patient before any change. Days covered are calculated from recorded "
            "refills. All data in this proof of concept is synthetic.",
            small,
        ),
    ]

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(regular, 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(
            15 * mm,
            10 * mm,
            f"Health report - {_drawable(pt['name'])}",
        )
        canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=16 * mm,
        title="Health report", author="Next Best Action patient portal",
        subject=f"Health report generated {data['generated_on']}",
    )  # fmt: skip
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def notify(user: User) -> None:
    """Emails the account holder that their report was downloaded. A failure to send never
    undoes the download; it is logged without the address."""
    mailer = get_mailer()
    if mailer is None:
        return
    try:
        mailer.deliver(report_downloaded_email(user.email, user.display_name, utcnow()))
    except Exception as exc:  # noqa: BLE001 - the download itself has succeeded
        log.error("Could not send report notice to user %s: %s", user.id, type(exc).__name__)


def filename(data: dict) -> str:
    return f"my-health-report-{data['generated_on']:%Y-%m-%d}.pdf"

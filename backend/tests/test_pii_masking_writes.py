"""Patient PII masking on write routes (POST, PUT, PATCH, DELETE).

The read crawler (`test_pii_masking.py`) covers every GET route. Here every write route is
called as every role, on the two canary patients, with the smallest body its request schema
accepts. Whatever succeeds is scanned for the canary values exactly as the read crawler does.
Routes that end the caller's session or rebuild the database are skipped (listed below).

`WRITE_ROUTES` is the full list of write routes the masking review has seen: a new route
fails the test until it is added there, so nobody adds one without it being crawled here.
"""

import re

from conftest import auth
from test_pii_masking import ROLES, _canaries, world  # noqa: F401  (module fixture)

from app.main import app

# Never called: the reset replaces the data. The anonymous `/api/auth/*` flows (sign-up, code,
# sign-in, password reset) return only the caller's own account and end the current session
# by design (no session fixation), so they are skipped as a group.
SKIPPED = {"POST /api/admin/reset"}
SKIPPED_PREFIX = "/api/auth/"


def _routes() -> list[tuple[str, str, dict]]:
    out = []
    for path, ops in app.openapi()["paths"].items():
        for method, op in ops.items():
            if method in ("post", "put", "patch", "delete"):
                out.append((method.upper(), path, op))
    return out


def _resolve(schema: dict, components: dict) -> dict:
    while "$ref" in schema:
        schema = components[schema["$ref"].rsplit("/", 1)[1]]
    return schema


def _value(schema: dict, components: dict, name: str = ""):
    """The smallest value a schema accepts (neutral text: what a caller writes is echoed back
    to them, which is not a leak)."""
    schema = _resolve(schema, components)
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            options = [o for o in schema[key] if _resolve(o, components).get("type") != "null"]
            return _value(options[0] if options else schema[key][0], components, name)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        return {
            k: _value(v, components, k) for k, v in props.items() if k in schema.get("required", [])
        }
    if kind == "array":
        return []
    if kind == "boolean":
        return True
    if kind in ("integer", "number"):
        return max(1, schema.get("minimum", 1))
    if schema.get("format") == "date":
        return "2026-01-15"
    if "email" in name:
        return "canary.writer@example.org"
    return "neutral text"[: max(1, schema.get("maxLength", 40))]


def _body(op: dict):
    content = (op.get("requestBody") or {}).get("content", {})
    schema = content.get("application/json", {}).get("schema")
    if schema is None:
        return None
    return _value(schema, app.openapi().get("components", {}).get("schemas", {}))


def _fill(w, path: str) -> list[str]:
    from sqlalchemy import select

    from app.models import CareRequest, Content, Nba

    db = w["db"]
    nba = db.scalar(select(Nba.id).where(Nba.target_id == w["g"]).order_by(Nba.id))
    request = db.scalar(select(CareRequest.id).where(CareRequest.patient_id == w["g"]))
    content = db.scalar(select(Content.content_id).order_by(Content.content_id))
    fill = {
        "user_id": str(w["g_user"]), "nba_id": str(nba or 1), "hcp_id": w["h1"],
        "content_id": content, "request_id": str(request or 1), "interaction_id": "1",
    }  # fmt: skip
    if "{patient_id}" in path:
        return [path.replace("{patient_id}", p) for p in (w["g"], w["z"])]
    return [re.sub(r"{(\w+)}", lambda m: fill.get(m.group(1), "1"), path)]


def test_write_routes_are_all_known():
    seen = {f"{m} {p}" for m, p, _ in _routes()}
    assert seen - WRITE_ROUTES == set(), "new write routes: add them to WRITE_ROUTES"
    assert WRITE_ROUTES - seen == set(), "removed write routes: drop them from WRITE_ROUTES"


def test_no_write_response_carries_pii_a_role_may_not_see(world):  # noqa: F811
    client = world["client"]
    leaks, succeeded = [], set()
    for role in ROLES:
        headers = auth(client, role)
        for method, path, op in _routes():
            if f"{method} {path}" in SKIPPED or path.startswith(SKIPPED_PREFIX):
                continue
            body = _body(op)
            for url in _fill(world, path):
                kwargs = {"json": body} if body is not None else {}
                r = client.request(method, url, headers=headers, **kwargs)
                if r.status_code >= 400:
                    continue
                succeeded.add(f"{method} {path}")
                for label, allowed, values in _canaries(world):
                    if role in allowed:
                        continue
                    hits = [
                        v for v in values
                        if re.search(rf"(?<![\w*]){re.escape(v)}(?!\w)", r.text)
                    ]  # fmt: skip
                    if hits:
                        leaks.append(f"{role} {method} {url}: {label} {hits}")
    assert not leaks, "\n" + "\n".join(sorted(set(leaks)))
    # The crawl must really exercise write routes, not only collect refusals.
    assert len(succeeded) >= 15, sorted(succeeded)
    print(f"{len(succeeded)} write routes answered 2xx to at least one role")


WRITE_ROUTES = {
    "POST /api/admin/bulk-send",
    "PUT /api/admin/config/{key}",
    "POST /api/admin/cycle",
    "POST /api/admin/play-out",
    "PATCH /api/admin/privacy-requests/{request_id}",
    "POST /api/admin/reset",
    "POST /api/admin/specialty-requests/{request_id}/{decision}",
    "DELETE /api/admin/users/{user_id}",
    "DELETE /api/content/{content_id}/attachments/{attachment_id}",
    "PUT /api/admin/users/{user_id}/assignments",
    "PUT /api/admin/users/{user_id}/specialties",
    "PUT /api/admin/users/{user_id}/mlr-qualifications",
    "PATCH /api/admin/users/{user_id}/status",
    "POST /api/ai/diagnostics/aggregate",
    "POST /api/ai/diagnostics/context",
    "POST /api/ai/diagnostics/evaluation/run",
    "POST /api/ai/diagnostics/provider-check",
    "POST /api/ai/diagnostics/report",
    "POST /api/ai/diagnostics/safety",
    "POST /api/ai/{operation}/generations",
    "POST /api/ai/{operation}/patients/{patient_id}/generations",
    "POST /api/auth/login",
    "POST /api/auth/logout",
    "POST /api/auth/password",
    "POST /api/auth/password-reset/complete",
    "POST /api/auth/password-reset/request",
    "POST /api/auth/password-reset/resend",
    "POST /api/auth/password-reset/verify",
    "POST /api/auth/resend-otp",
    "POST /api/auth/signup",
    "POST /api/auth/verify-otp",
    "POST /api/care/conditions/{condition_id}/status",
    "POST /api/care/medications/{therapy_id}/confirm",
    "POST /api/care/medications/{therapy_id}/dismiss",
    "POST /api/care/medications/{therapy_id}/fills",
    "POST /api/care/medications/{therapy_id}/stop",
    "POST /api/care/patients",
    "POST /api/care/patients/{patient_id}/conditions",
    "PUT /api/care/patients/{patient_id}/hcp",
    "POST /api/care/patients/{patient_id}/invite",
    "POST /api/care/patients/{patient_id}/medications",
    "POST /api/care/patients/{patient_id}/notes",
    "PUT /api/care/patients/{patient_id}/plan",
    "PATCH /api/care/requests/{request_id}",
    "POST /api/care/requests/{request_id}/hcp-response",
    "POST /api/content",
    "POST /api/content/{content_id}/care-clearance",
    "POST /api/content/{content_id}/care-clearance/{clearance_id}/revoke",
    "POST /api/territories",
    "PUT /api/territories/{territory_id}/reps",
    "POST /api/territory-requests",
    "POST /api/territory-requests/{request_id}/decision",
    "POST /api/territory/notices/seen",
    "POST /api/me/territory-requests",
    "POST /api/content/{content_id}/attachments",
    "POST /api/products",
    "PATCH /api/products/{product_id}",
    "PUT /api/products/{product_id}/approvals",
    "PATCH /api/content/{content_id}",
    "POST /api/content/{content_id}/claim-review",
    "POST /api/content/{content_id}/messages",
    "POST /api/content/{content_id}/messages/read",
    "POST /api/content/{content_id}/review",
    "POST /api/content/{content_id}/revise",
    "POST /api/content/{content_id}/submit",
    "POST /api/hcp-work",
    "PATCH /api/hcp-work/{task_id}",
    "POST /api/hcps/{hcp_id}/contact",
    "POST /api/hcps/{hcp_id}/contact-preferences",
    "PATCH /api/care/medications/{therapy_id}",
    "PATCH /api/care/conditions/{condition_id}",
    "PATCH /api/me/conditions/{condition_id}",
    "POST /api/me/conditions/{condition_id}/withdraw",
    "PATCH /api/me/medications/{therapy_id}",
    "POST /api/me/medications/{therapy_id}/withdraw",
    "POST /api/invitations",
    "POST /api/invitations/accept",
    "POST /api/invitations/lookup",
    "POST /api/invitations/{invitation_id}/reissue",
    "POST /api/invitations/{invitation_id}/revoke",
    "POST /api/invitations/{invitation_id}/conflict/acknowledge",
    "POST /api/unification/decisions",
    "POST /api/unification/decisions/reopen",
    "PUT /api/admin/institution",
    "PUT /api/me/board",
    "POST /api/me/care-requests",
    "POST /api/me/checkins/medication",
    "POST /api/me/conditions",
    "PUT /api/me/contact-preferences",
    "PUT /api/me/consents/aggregate-insights",
    "PUT /api/me/consents/outreach/{channel}",
    "PUT /api/me/consents/provider-sharing",
    "POST /api/connections/requests",
    "POST /api/connections/{connection_id}/cancel",
    "POST /api/connections/{connection_id}/end",
    "POST /api/connections/{connection_id}/respond",
    "PUT /api/connections/sharing/{hcp_id}",
    "PUT /api/connections/hcp/settings",
    "POST /api/connections/referrals",
    "POST /api/connections/referrals/{connection_id}/revoke",
    "POST /api/connections/referrals/{connection_id}/reissue",
    "POST /api/me/consultations/{request_id}/respond",
    "POST /api/me/inbox/read",
    "POST /api/me/inbox/{interaction_id}/intent",
    "POST /api/me/inbox/{interaction_id}/question",
    "POST /api/me/inbox/{interaction_id}/respond",
    "POST /api/me/meetings/{task_id}/respond",
    "POST /api/me/medications",
    "POST /api/me/plan-requests",
    "POST /api/care/fills/{fill_id}/confirm",
    "POST /api/nba/{nba_id}/recheck",
    "POST /api/me/medications/{therapy_id}/refill",
    "POST /api/me/readings",
    "POST /api/me/report",
    "POST /api/me/specialty-requests",
    "POST /api/me/specialty-requests/seen",
    "POST /api/nba/bulk",
    "POST /api/admin/specialties",
    "PATCH /api/admin/specialties/{code}",
    "PUT /api/me/practice-location",
    "POST /api/invitations/bulk",
    "POST /api/admin/privacy-requests/{request_id}/identity",
    "POST /api/admin/privacy-requests/{request_id}/apply-rectification",
    "POST /api/admin/privacy-requests/{request_id}/apply-restriction",
    "POST /api/admin/privacy-requests/{request_id}/lift-restriction",
    "POST /api/admin/users/{user_id}/verification/resend",
    "POST /api/admin/users/{user_id}/verification/cancel",
    "POST /api/admin/measures",
    "PATCH /api/admin/measures/{code}",
    "POST /api/simulations/estimate",
    "POST /api/simulations",
    "POST /api/simulations/{run_id}/rerun",
    "POST /api/simulations/{run_id}/delete",
    "POST /api/simulations/{run_id}/cancel",
    "POST /api/simulations/{run_id}/retention/keep",
    "PUT /api/content/{content_id}/approval-validity",
    "PUT /api/products/{product_id}/approval-validity",
    "POST /api/admin/users/{user_id}/hcp-location/verify",
    "POST /api/nba/{nba_id}/approve",
    "PATCH /api/nba/{nba_id}/drafts/{draft_id}",
    "POST /api/nba/{nba_id}/outcome",
    "POST /api/nba/{nba_id}/redraft",
    "POST /api/nba/{nba_id}/reject",
    "POST /api/nba/{nba_id}/response-reviewed",
    "POST /api/nba/{nba_id}/send",
    "POST /api/privacy/accept",
    "POST /api/privacy/requests",
    "POST /api/privacy/withdraw",
}

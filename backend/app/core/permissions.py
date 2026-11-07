"""The permission model: account -> role -> permission set.

This is the only place where a role is mapped to what it may do. Endpoints ask for a
permission, never for a role name, so adding or reshaping a role is an edit to
ROLE_PERMISSIONS and nothing else.

Which records a permission applies to (data scope) is decided separately, by the
assignment tables and the filters in core/rbac.py.
"""

from enum import StrEnum

from app.models import User
from app.models.enums import Role


class Permission(StrEnum):
    # Profiles
    PATIENT_READ_ALL = "patient:read:all"
    PATIENT_READ_ASSIGNED = "patient:read:assigned"
    HCP_READ_ALL = "hcp:read:all"
    HCP_READ_ASSIGNED = "hcp:read:assigned"
    # Recommendations
    NBA_READ_ALL = "nba:read:all"
    NBA_READ_PATIENT_ASSIGNED = "nba:read:patient_assigned"
    NBA_READ_HCP_ASSIGNED = "nba:read:hcp_assigned"
    # Blocked or held-back recommendations only, with the person's identity hidden.
    NBA_READ_GATED = "nba:read:gated"
    NBA_REVIEW_PATIENT = "nba:review:patient"
    NBA_REVIEW_HCP = "nba:review:hcp"
    # Originating and sending commercial outreach to an HCP: proposals from HCP 360, meetings,
    # follow-ups, and approving or sending an HCP recommendation. Medical representatives only,
    # for HCPs assigned to them or authorised from another territory (F-02, owner decision
    # 2026-11-01). The administrator reviews and may stop outreach, never originates or sends it.
    HCP_CONTACT_PROPOSE = "hcp:contact:propose"
    # Content
    CONTENT_READ_ALL = "content:read:all"
    CONTENT_READ_APPROVED_HCP = "content:read:approved_hcp"
    CONTENT_READ_APPROVED_PATIENT = "content:read:approved_patient"
    CONTENT_APPROVE = "content:approve"
    # Record which MLR disciplines (medical, legal, regulatory) a reviewer may sign off: an
    # assignment, never a role change, and never itself an approval (Master_Build rule 78).
    MLR_QUALIFICATION_MANAGE = "mlr:qualification:manage"
    # Manage the HCP specialty catalogue and verify HCP practice locations (F1, F5).
    SPECIALTY_MANAGE = "specialty:manage"
    # Manage the Health Plan measurement catalogue and its units (F3).
    MEASURE_MANAGE = "measure:manage"
    # Propose HCP content and revise one's own proposals; the decision stays with MLR.
    CONTENT_PROPOSE = "content:propose"
    # Propose patient education or care-support material (never promotional) and revise
    # one's own proposals; MLR signs it off and the hospital clears it per place (F6).
    CONTENT_PROPOSE_PATIENT = "content:propose:patient"
    # Governance
    AUDIT_READ = "audit:read"
    # Audit detail with account emails and patient / HCP ids left in (others see them masked).
    AUDIT_READ_IDENTIFIED = "audit:read:identified"
    ANALYTICS_READ = "analytics:read"
    MODELS_READ = "models:read"
    ENGINE_OPERATE = "engine:operate"
    CONFIG_MANAGE = "config:manage"
    # The institutional customer's settings (core/institution.py, BIZ-03): which domains are
    # enabled and whether data may cross between them, each change with a stated reason.
    INSTITUTION_MANAGE = "institution:manage"
    # The product catalogue and each product's approval status per country (BIZ-02):
    # regulatory data, kept by Compliance.
    PRODUCT_MANAGE = "product:manage"
    # Authorising a representative to engage an HCP outside their territory (BIZ-11). An
    # engagement decision, never a content decision; a Territory Manager role is production.
    TERRITORY_AUTHORISE = "territory:authorise"
    # Recording the hospital's clinical, legal and governance clearance of care content for a
    # place (BIZ-11), separate from MLR approval.
    CARE_CLEARANCE_RECORD = "care:clearance:record"
    USER_MANAGE = "user:manage"
    # Permanently delete a patient account and the patient's own data (patients only).
    USER_DELETE = "user:delete"
    # Care management of assigned patients: record and confirm conditions and medications,
    # log refills, record instructions, route to an HCP, work care requests, create clinic
    # patients. Scope is the care manager's panel (core/rbac.patient_filter).
    PATIENT_CARE_MANAGE = "patient:care:manage"
    # A person's own record
    SELF_PROFILE_READ = "self:profile:read"
    SELF_INBOX = "self:inbox"
    # An HCP's representative channel: content delivered by their representative and the
    # MLR replies about it, kept apart from patient work (consultations) in the inbox.
    SELF_COMMERCIAL_INBOX = "self:inbox:commercial"
    SELF_CONSENT_MANAGE = "self:consent:manage"
    SELF_PATIENTS_READ = "self:patients:read"
    # A patient's own health profile: report conditions and medications, log refills of
    # confirmed medications, ask to consult an HCP.
    SELF_HEALTH_MANAGE = "self:health:manage"
    # A patient downloading their own health report as a PDF, to share with any doctor
    # (services/health_report.py). Patients only: staff never download someone's report.
    SELF_REPORT_DOWNLOAD = "self:report:download"
    # An HCP asking for their specialties to change (an administrator decides).
    SELF_SPECIALTY_REQUEST = "self:specialty:request"
    # An HCP seeing and answering the consultations care managers routed to them.
    SELF_CONSULTATIONS_MANAGE = "self:consultations:manage"
    # An HCP setting their own contact preferences: each channel, and all promotional contact.
    SELF_CONTACT_PREFERENCES = "self:contact_preferences:manage"
    # An HCP seeing the meetings their representative booked with them, accepting or declining
    # them, and saving one to their calendar (BIZ-01).
    SELF_MEETINGS = "self:meetings:manage"
    # Recording an HCP's contact preferences on their behalf (what they said, or their written
    # request); scope is the HCPs the account may read (core/rbac.hcp_filter). An opt-in so
    # recorded always carries the HCP's statement; nobody but the HCP lifts an opt-out without
    # one (commercial/hcp_contact.py).
    HCP_CONTACT_RECORD = "hcp:contact_preferences:record"
    # Onboarding authority: who may invite whom. One permission per target role, so the
    # whole authority matrix is the set of these permissions in ROLE_PERMISSIONS below.
    # It grants no data access; it is not an organisational hierarchy.
    INVITE_HCP = "invite:hcp"
    INVITE_MEDICAL_REP = "invite:medical_rep"
    INVITE_CARE_MANAGER = "invite:care_manager"
    INVITE_COMPLIANCE = "invite:compliance"
    # A care manager inviting a clinic patient to the portal (bound to the patient record).
    INVITE_PATIENT = "invite:patient"
    # An HCP referring a patient they treat to the app by email (Master_Build rule 88). Not a
    # patient record: the referral becomes a connection request the patient decides on.
    INVITE_PATIENT_REFERRAL = "invite:patient:referral"
    # Patient-HCP connections (clinical/connections.py): a patient finds and asks to connect
    # with their own HCP and decides per HCP what is shared; an HCP answers connection
    # requests. Neither grants any record access by itself.
    SELF_HCP_CONNECT = "self:hcp:connect"
    SELF_PATIENT_CONNECTIONS = "self:patient:connections"
    # See every invitation, not only the ones you sent.
    INVITATION_READ_ALL = "invitation:read:all"
    # Privacy: every account manages its own documents, consents, requests and export;
    # handling other people's privacy requests is separate.
    PRIVACY_SELF = "privacy:self"
    # Submitting one's own privacy request. Not held by the administrator, who handles them.
    PRIVACY_REQUEST = "privacy:request"
    PRIVACY_MANAGE = "privacy:manage"
    # Recover one's own password by email code (auth/recovery.py). Every role except the
    # administrator, whose recovery is a separate, operator procedure (app.auth.rotate).
    SELF_ACCOUNT_RECOVERY = "self:account:recover"
    # Change one's own password while signed in, proving the current one (auth/service.py).
    # Every role except the administrator, whose password the operator rotates (app.auth.rotate).
    SELF_CREDENTIAL_CHANGE = "self:password:change"
    # Export approved recommendations and their delivery outcomes for a CRM or automation
    # system (integration/crm.py), within the reader's own recommendation scope.
    HANDOFF_EXPORT = "handoff:export"
    # AI Case Brief for an assigned patient: read the brief and request a generation
    # (app/ai). The record scope is the reader's patient scope; the AI layer adds no access.
    AI_CASE_BRIEF = "ai:case_brief"
    # Further AI operations (owner approval 2026-10-19), each read-only wording over server
    # facts, within the reader's existing scope; the AI layer adds no access:
    # why a recommendation was chosen (care manager, assigned patients' recommendations);
    AI_DECISION_TRACE = "ai:decision_trace"
    # the same explanation for a medical representative, HCP recommendations of assigned HCPs
    # only (owner request 2026-11-04; the AI source refuses patient recommendations to it);
    AI_DECISION_TRACE_HCP = "ai:decision_trace:hcp"
    # a brief before engaging an assigned HCP (medical representative);
    AI_ENGAGEMENT_BRIEF = "ai:engagement_brief"
    # a read-out of the care manager's own care-request queue;
    AI_QUEUE_BRIEF = "ai:queue_brief"
    # a summary of aggregate audit activity (compliance; counts per action and day only);
    AI_COMPLIANCE_SUMMARY = "ai:compliance_summary"
    # wording over the care-request cycle times computed in code (care manager).
    AI_CYCLE_TIME = "ai:cycle_time"
    # AI context-layer diagnostics: inspect the shared context infrastructure, its policies and
    # AI telemetry, on synthetic fixtures or as a redacted preview read with the reader's own
    # access. Grants no access to any record and no way to act as another role.
    AI_DIAGNOSTICS = "ai:diagnostics"


P = Permission

ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    # Everything a member of staff can do, except approving content: MLR approval stays
    # with Compliance so that the person running the engine cannot clear their own content.
    Role.ADMIN: frozenset(
        {
            P.PATIENT_READ_ALL,
            P.HCP_READ_ALL,
            P.HCP_CONTACT_RECORD,
            P.NBA_READ_ALL,
            P.NBA_REVIEW_PATIENT,
            P.NBA_REVIEW_HCP,
            P.CONTENT_READ_ALL,
            P.AUDIT_READ,
            P.ANALYTICS_READ,
            P.MODELS_READ,
            P.ENGINE_OPERATE,
            P.CONFIG_MANAGE,
            P.INSTITUTION_MANAGE,
            P.TERRITORY_AUTHORISE,
            P.CARE_CLEARANCE_RECORD,
            P.USER_MANAGE,
            P.USER_DELETE,
            P.AUDIT_READ_IDENTIFIED,
            # Admin onboards every professional role, MLR reviewers included (owner decision
            # 2026-10-25). Admin still never approves content (CONTENT_APPROVE is Compliance
            # only); every reviewer invitation is audited with the inviting account. Compliance
            # may also invite reviewers, and the operator's command line can bootstrap the first
            # one (`python -m app.auth.bootstrap_compliance`).
            P.INVITE_HCP,
            P.INVITE_MEDICAL_REP,
            P.INVITE_CARE_MANAGER,
            P.INVITE_COMPLIANCE,
            P.MLR_QUALIFICATION_MANAGE,
            P.SPECIALTY_MANAGE,
            P.MEASURE_MANAGE,
            P.INVITATION_READ_ALL,
            P.PRIVACY_SELF,
            P.PRIVACY_MANAGE,
            P.HANDOFF_EXPORT,
            P.AI_DIAGNOSTICS,
        }
    ),
    Role.COMPLIANCE: frozenset(
        {
            P.CONTENT_READ_ALL,
            P.CONTENT_APPROVE,
            P.PRODUCT_MANAGE,
            # Reviewers onboard further reviewers (peers); see the ADMIN note above.
            P.INVITE_COMPLIANCE,
            P.NBA_READ_GATED,
            P.AUDIT_READ,
            P.ANALYTICS_READ,
            P.MODELS_READ,
            P.PRIVACY_SELF,
            P.PRIVACY_REQUEST,
            P.SELF_ACCOUNT_RECOVERY,
            P.SELF_CREDENTIAL_CHANGE,
            P.AI_COMPLIANCE_SUMMARY,
        }
    ),
    Role.MEDICAL_REP: frozenset(
        {
            P.HCP_READ_ASSIGNED,
            P.HCP_CONTACT_RECORD,
            P.NBA_READ_HCP_ASSIGNED,
            P.NBA_REVIEW_HCP,
            P.HCP_CONTACT_PROPOSE,
            P.CONTENT_READ_APPROVED_HCP,
            P.CONTENT_PROPOSE,
            P.HANDOFF_EXPORT,
            P.AI_ENGAGEMENT_BRIEF,
            P.AI_DECISION_TRACE_HCP,
            P.PRIVACY_SELF,
            P.PRIVACY_REQUEST,
            P.SELF_ACCOUNT_RECOVERY,
            P.SELF_CREDENTIAL_CHANGE,
        }
    ),
    Role.CARE_MANAGER: frozenset(
        {
            P.PATIENT_READ_ASSIGNED,
            P.NBA_READ_PATIENT_ASSIGNED,
            P.NBA_REVIEW_PATIENT,
            P.CONTENT_READ_APPROVED_PATIENT,
            P.PATIENT_CARE_MANAGE,
            P.CONTENT_PROPOSE_PATIENT,
            P.AI_CASE_BRIEF,
            P.AI_DECISION_TRACE,
            P.AI_QUEUE_BRIEF,
            P.AI_CYCLE_TIME,
            # Clinic patients only, for a record this care manager is responsible for.
            P.INVITE_PATIENT,
            P.HANDOFF_EXPORT,
            P.PRIVACY_SELF,
            P.PRIVACY_REQUEST,
            P.SELF_ACCOUNT_RECOVERY,
            P.SELF_CREDENTIAL_CHANGE,
        }
    ),
    # An HCP may bring in the representative and care manager they work with. Never an MLR
    # reviewer (governance stays with the administrator) and never another HCP.
    Role.HCP: frozenset(
        {
            P.SELF_PROFILE_READ,
            P.SELF_INBOX,
            P.SELF_COMMERCIAL_INBOX,
            P.SELF_PATIENTS_READ,
            P.SELF_PATIENT_CONNECTIONS,
            P.INVITE_PATIENT_REFERRAL,
            P.INVITE_MEDICAL_REP,
            P.INVITE_CARE_MANAGER,
            P.SELF_SPECIALTY_REQUEST,
            P.SELF_CONSULTATIONS_MANAGE,
            P.SELF_CONTACT_PREFERENCES,
            P.SELF_MEETINGS,
            P.PRIVACY_SELF,
            P.PRIVACY_REQUEST,
            P.SELF_ACCOUNT_RECOVERY,
            P.SELF_CREDENTIAL_CHANGE,
        }
    ),
    Role.PATIENT: frozenset(
        {
            P.SELF_PROFILE_READ,
            P.SELF_INBOX,
            P.SELF_CONSENT_MANAGE,
            P.SELF_HEALTH_MANAGE,
            P.SELF_REPORT_DOWNLOAD,
            P.SELF_HCP_CONNECT,
            P.PRIVACY_SELF,
            P.PRIVACY_REQUEST,
            P.SELF_ACCOUNT_RECOVERY,
            P.SELF_CREDENTIAL_CHANGE,
        }
    ),
}

# The only role anyone may register as without an invitation.
PUBLIC_SIGNUP_ROLE = Role.PATIENT

# Professional roles can only be granted by an invitation; the permission that allows
# inviting each one. The administrator is never invited or self-created.
PROFESSIONAL_INVITE_PERMISSION: dict[str, Permission] = {
    Role.HCP: P.INVITE_HCP,
    Role.MEDICAL_REP: P.INVITE_MEDICAL_REP,
    Role.CARE_MANAGER: P.INVITE_CARE_MANAGER,
    Role.COMPLIANCE: P.INVITE_COMPLIANCE,
}
PROFESSIONAL_ROLES = frozenset(PROFESSIONAL_INVITE_PERMISSION)
# Every invitable role. A patient may also self-register; a patient invitation is the
# clinic path, always bound to a patient record the inviting care manager prepared.
INVITE_PERMISSION: dict[str, Permission] = {
    **PROFESSIONAL_INVITE_PERMISSION,
    Role.PATIENT: P.INVITE_PATIENT,
}

ROLE_LABELS: dict[str, str] = {
    Role.ADMIN: "Administrator",
    Role.HCP: "Healthcare Professional",
    Role.MEDICAL_REP: "Medical Representative",
    Role.CARE_MANAGER: "Care Manager",
    Role.COMPLIANCE: "Compliance / MLR Reviewer",
    Role.PATIENT: "Patient",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    Role.HCP: "Views their own HCP information and relevant engagement and content.",
    Role.MEDICAL_REP: "Works with assigned HCP engagement and next-best-action recommendations.",
    Role.CARE_MANAGER: "Works with assigned patient adherence cases.",
    Role.COMPLIANCE: "Reviews content approval, compliance decisions and audit history.",
    Role.PATIENT: "Sees the care information their care team recorded, and manages consent.",
}

# Where each role lands after signing in.
ROLE_HOME: dict[str, str] = {
    Role.ADMIN: "/dashboard",
    Role.CARE_MANAGER: "/queue",
    Role.MEDICAL_REP: "/queue",
    Role.COMPLIANCE: "/content",
    Role.PATIENT: "/medications",
    Role.HCP: "/inbox",
}


# The domain each permission belongs to (BIZ-03). A permission in neither set is platform-wide
# (accounts, audit, engine, privacy, the shared recommendation and content views, whose data is
# narrowed by domain in core/rbac.py). Content approval stays platform-wide until care content
# gets its own hospital clearance (BIZ-11).
CARE_PERMISSIONS = frozenset(
    {
        P.PATIENT_READ_ALL,
        P.PATIENT_READ_ASSIGNED,
        P.NBA_READ_PATIENT_ASSIGNED,
        P.NBA_REVIEW_PATIENT,
        P.CONTENT_READ_APPROVED_PATIENT,
        P.PATIENT_CARE_MANAGE,
        P.CONTENT_PROPOSE_PATIENT,
        P.SELF_CONSENT_MANAGE,
        P.SELF_PATIENTS_READ,
        P.SELF_HEALTH_MANAGE,
        P.SELF_REPORT_DOWNLOAD,
        P.SELF_CONSULTATIONS_MANAGE,
        P.INVITE_CARE_MANAGER,
        P.INVITE_PATIENT,
        P.INVITE_PATIENT_REFERRAL,
        P.SELF_HCP_CONNECT,
        P.SELF_PATIENT_CONNECTIONS,
        P.CARE_CLEARANCE_RECORD,
        P.AI_CASE_BRIEF,
        P.AI_DECISION_TRACE,
        P.AI_QUEUE_BRIEF,
        P.AI_CYCLE_TIME,
    }
)
PHARMA_PERMISSIONS = frozenset(
    {
        P.HCP_READ_ALL,
        P.HCP_READ_ASSIGNED,
        P.NBA_READ_HCP_ASSIGNED,
        P.NBA_REVIEW_HCP,
        P.HCP_CONTACT_PROPOSE,
        P.CONTENT_READ_APPROVED_HCP,
        P.CONTENT_PROPOSE,
        P.SELF_COMMERCIAL_INBOX,
        P.SELF_CONTACT_PREFERENCES,
        P.SELF_MEETINGS,
        P.HCP_CONTACT_RECORD,
        P.INVITE_MEDICAL_REP,
        P.AI_ENGAGEMENT_BRIEF,
        P.AI_DECISION_TRACE_HCP,
        P.PRODUCT_MANAGE,
        P.TERRITORY_AUTHORISE,
    }
)
DOMAIN_PERMISSIONS = {"care": CARE_PERMISSIONS, "pharma": PHARMA_PERMISSIONS}
# Roles that work in one domain only: with that domain off, the account has nothing to do.
ROLE_DOMAIN = {
    Role.CARE_MANAGER: "care",
    Role.PATIENT: "care",
    Role.MEDICAL_REP: "pharma",
}


def permissions_for(role: str) -> frozenset[Permission]:
    return ROLE_PERMISSIONS.get(role, frozenset())


def effective_permissions(user: User) -> frozenset[Permission]:
    """The role's permissions less those of a domain this deployment has switched off. The
    disabled domains are attached to the account for the request (api/deps.get_current_user);
    an account loaded elsewhere keeps its role's permissions."""
    perms = permissions_for(user.role)
    for domain in getattr(user, "disabled_domains", ()) or ():
        perms = perms - DOMAIN_PERMISSIONS[domain]
    return perms


def can(user: User, permission: Permission) -> bool:
    return permission in effective_permissions(user)


def can_any(user: User, *permissions: Permission) -> bool:
    return any(can(user, p) for p in permissions)


def can_invite(user: User, role: str) -> bool:
    """The onboarding authority check. False for any role that is not invitable at all."""
    permission = INVITE_PERMISSION.get(role)
    return permission is not None and can(user, permission)


def invitable_roles(user: User) -> list[str]:
    """Roles offered on the general invitation form. Patients are invited from their own
    record by their care manager, never from that form."""
    return [role for role in PROFESSIONAL_INVITE_PERMISSION if can_invite(user, role)]

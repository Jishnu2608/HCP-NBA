// Names of the permissions the API grants (backend/app/core/permissions.py).
//
// The client never decides what a role may do. It receives the signed-in account's
// permission list from the server and uses it only to choose what to show. Every request
// is authorised again on the server, so changing anything here grants nothing.

export const P = {
  PATIENT_READ_ALL: "patient:read:all",
  PATIENT_READ_ASSIGNED: "patient:read:assigned",
  HCP_READ_ALL: "hcp:read:all",
  HCP_READ_ASSIGNED: "hcp:read:assigned",
  NBA_READ_ALL: "nba:read:all",
  NBA_READ_PATIENT_ASSIGNED: "nba:read:patient_assigned",
  NBA_READ_HCP_ASSIGNED: "nba:read:hcp_assigned",
  NBA_READ_GATED: "nba:read:gated",
  NBA_REVIEW_PATIENT: "nba:review:patient",
  NBA_REVIEW_HCP: "nba:review:hcp",
  HCP_CONTACT_PROPOSE: "hcp:contact:propose",
  CONTENT_READ_ALL: "content:read:all",
  CONTENT_READ_APPROVED_HCP: "content:read:approved_hcp",
  CONTENT_READ_APPROVED_PATIENT: "content:read:approved_patient",
  CONTENT_APPROVE: "content:approve",
  MLR_QUALIFICATION_MANAGE: "mlr:qualification:manage",
  SPECIALTY_MANAGE: "specialty:manage",
  MEASURE_MANAGE: "measure:manage",
  CONTENT_PROPOSE: "content:propose",
  CONTENT_PROPOSE_PATIENT: "content:propose:patient",
  AUDIT_READ: "audit:read",
  AUDIT_READ_IDENTIFIED: "audit:read:identified",
  ANALYTICS_READ: "analytics:read",
  MODELS_READ: "models:read",
  ENGINE_OPERATE: "engine:operate",
  CONFIG_MANAGE: "config:manage",
  INSTITUTION_MANAGE: "institution:manage",
  PRODUCT_MANAGE: "product:manage",
  TERRITORY_AUTHORISE: "territory:authorise",
  CARE_CLEARANCE_RECORD: "care:clearance:record",
  USER_MANAGE: "user:manage",
  USER_DELETE: "user:delete",
  PATIENT_CARE_MANAGE: "patient:care:manage",
  SELF_PROFILE_READ: "self:profile:read",
  SELF_INBOX: "self:inbox",
  SELF_COMMERCIAL_INBOX: "self:inbox:commercial",
  SELF_CONSENT_MANAGE: "self:consent:manage",
  SELF_PATIENTS_READ: "self:patients:read",
  SELF_HEALTH_MANAGE: "self:health:manage",
  SELF_REPORT_DOWNLOAD: "self:report:download",
  SELF_SPECIALTY_REQUEST: "self:specialty:request",
  SELF_CONSULTATIONS_MANAGE: "self:consultations:manage",
  SELF_CONTACT_PREFERENCES: "self:contact_preferences:manage",
  SELF_MEETINGS: "self:meetings:manage",
  HCP_CONTACT_RECORD: "hcp:contact_preferences:record",
  INVITE_HCP: "invite:hcp",
  INVITE_MEDICAL_REP: "invite:medical_rep",
  INVITE_CARE_MANAGER: "invite:care_manager",
  INVITE_COMPLIANCE: "invite:compliance",
  INVITE_PATIENT: "invite:patient",
  INVITE_PATIENT_REFERRAL: "invite:patient:referral",
  SELF_HCP_CONNECT: "self:hcp:connect",
  SELF_PATIENT_CONNECTIONS: "self:patient:connections",
  INVITATION_READ_ALL: "invitation:read:all",
  PRIVACY_SELF: "privacy:self",
  PRIVACY_REQUEST: "privacy:request",
  PRIVACY_MANAGE: "privacy:manage",
  HANDOFF_EXPORT: "handoff:export",
  SELF_ACCOUNT_RECOVERY: "self:account:recover",
  SELF_CREDENTIAL_CHANGE: "self:password:change",
  AI_CASE_BRIEF: "ai:case_brief",
  AI_DECISION_TRACE: "ai:decision_trace",
  AI_DECISION_TRACE_HCP: "ai:decision_trace:hcp",
  AI_ENGAGEMENT_BRIEF: "ai:engagement_brief",
  AI_QUEUE_BRIEF: "ai:queue_brief",
  AI_COMPLIANCE_SUMMARY: "ai:compliance_summary",
  AI_CYCLE_TIME: "ai:cycle_time",
  AI_DIAGNOSTICS: "ai:diagnostics",
} as const;

export type Permission = (typeof P)[keyof typeof P];

export const NBA_READ: Permission[] = [
  P.NBA_READ_ALL,
  P.NBA_READ_GATED,
  P.NBA_READ_HCP_ASSIGNED,
  P.NBA_READ_PATIENT_ASSIGNED,
];
export const PATIENT_READ: Permission[] = [P.PATIENT_READ_ALL, P.PATIENT_READ_ASSIGNED];
export const HCP_READ: Permission[] = [P.HCP_READ_ALL, P.HCP_READ_ASSIGNED];
/** Any onboarding authority. Which roles may actually be invited comes from the server. */
export const INVITE_ANY: Permission[] = [
  P.INVITE_HCP,
  P.INVITE_MEDICAL_REP,
  P.INVITE_CARE_MANAGER,
  P.INVITE_COMPLIANCE,
  P.INVITE_PATIENT,
];
export const CONTENT_READ: Permission[] = [
  P.CONTENT_READ_ALL,
  P.CONTENT_READ_APPROVED_HCP,
  P.CONTENT_READ_APPROVED_PATIENT,
];

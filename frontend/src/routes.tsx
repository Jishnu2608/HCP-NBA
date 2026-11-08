// One table of application routes. Each route names the permissions that allow it; the
// navigation menu and the route guards are both derived from this table, so a page cannot
// be linked without being guarded, or guarded differently from how it is linked.
import {
  BarChart3,
  BriefcaseMedical,
  ClipboardList,
  Cpu,
  FileCheck2,
  FileLock2,
  GitMerge,
  HandHeart,
  Share2,
  TrendingUp,
  Inbox,
  Lock,
  MailPlus,
  Pill,
  ScrollText,
  Settings2,
  ShieldCheck,
  Stethoscope,
  UserCog,
  UserRound,
  BadgeCheck,
  ScanSearch,
  Users,
  HeartPulse,
  MapPinned,
  Package,
} from "lucide-react";
import { lazy } from "react";
import type { ComponentType, ReactNode } from "react";
import { matchPath } from "react-router-dom";

// Pages load on first visit, so a role downloads only the screens it opens (the charts
// library, for example, is fetched only with the dashboard). If a page's file is gone
// because a new version was deployed while this tab was open, reload once to pick up the
// new version; if this load already was a reload, let the error surface instead of looping.
function page<T extends { default: ComponentType }>(load: () => Promise<T>) {
  return lazy(() =>
    load().catch((error) => {
      const nav = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
      if (nav?.type !== "reload") window.location.reload();
      throw error;
    }),
  );
}
const Admin = page(() => import("./pages/Admin"));
const Audit = page(() => import("./pages/Audit"));
const ContentLibrary = page(() => import("./pages/Content"));
const ProductsPage = page(() => import("./pages/Products"));
const TerritoriesPage = page(() => import("./pages/Territories"));
const SpecialtiesPage = page(() => import("./pages/Specialties"));
const MeasuresPage = page(() => import("./pages/Measures"));
const ContentDetail = page(() => import("./pages/ContentDetail"));
const NewContent = page(() => import("./pages/ContentDetail").then((m) => ({ default: m.NewContent })));
const Dashboard = page(() => import("./pages/Dashboard"));
const HcpList = page(() => import("./pages/Hcps").then((m) => ({ default: m.HcpList })));
const HcpProfile = page(() => import("./pages/Hcps").then((m) => ({ default: m.HcpProfile })));
const NbaDetail = page(() => import("./pages/NbaDetail"));
const HcpWorkPage = page(() => import("./pages/HcpWork"));
const PatientList = page(() => import("./pages/Patients").then((m) => ({ default: m.PatientList })));
const PatientProfile = page(() => import("./pages/Patients").then((m) => ({ default: m.PatientProfile })));
const MyConsents = page(() => import("./pages/Portal").then((m) => ({ default: m.MyConsents })));
const MyInbox = page(() => import("./pages/Portal").then((m) => ({ default: m.MyInbox })));
const MyMedications = page(() => import("./pages/Portal").then((m) => ({ default: m.MyMedications })));
const MyPatients = page(() => import("./pages/Portal").then((m) => ({ default: m.MyPatients })));
const MyDoctors = page(() => import("./pages/Connections").then((m) => ({ default: m.MyDoctors })));
const MyProfile = page(() => import("./pages/Portal").then((m) => ({ default: m.MyProfile })));
const MyAccount = page(() => import("./pages/MyAccount"));
const RepresentativeInbox = page(() => import("./pages/Portal").then((m) => ({ default: m.RepresentativeInbox })));
const Queue = page(() => import("./pages/Queue"));
const UnderTheHood = page(() => import("./pages/UnderTheHood"));
const AiDiagnostics = page(() => import("./pages/AiDiagnostics"));
const UsersPage = page(() => import("./pages/Users"));
const InvitationsPage = page(() => import("./pages/Invitations"));
const PrivacyPage = page(() => import("./pages/Privacy"));
const PrivacyRequestsPage = page(() => import("./pages/PrivacyRequests"));
const CareRequestsPage = page(() => import("./pages/Care"));
const OutcomesPage = page(() => import("./pages/Outcomes").then((m) => ({ default: m.OutcomesPage })));
const HandoffPage = page(() => import("./pages/Handoff").then((m) => ({ default: m.HandoffPage })));
const UnificationPage = page(() => import("./pages/Unification").then((m) => ({ default: m.UnificationPage })));
import { CONTENT_READ, HCP_READ, INVITE_ANY, NBA_READ, P, PATIENT_READ } from "./permissions";
import type { Permission } from "./permissions";

type Can = (...anyOf: Permission[]) => boolean;

export interface AppRoute {
  path: string;
  /** The account needs at least one of these. */
  anyOf: Permission[];
  element: ReactNode;
  /** Present for routes that appear in the navigation menu. */
  label?: (can: Can) => string;
  /** The page's name in the browser tab when it has no menu label (detail pages). */
  title?: string;
  icon?: ReactNode;
  /** Menu section the item is listed under (a function when it depends on the account). */
  group?: NavGroup | ((can: Can) => NavGroup);
  /** Key in `GET /api/me/attention` whose count is shown next to the menu item: work that
   *  arrived for this account, so nobody has to know which page to open. */
  badge?: string | ((can: Can) => string);
}

export const groupOf = (route: AppRoute, can: Can): NavGroup | undefined =>
  typeof route.group === "function" ? route.group(can) : route.group;

export type NavGroup = "work" | "self" | "governance" | "admin";
export const NAV_GROUPS: Array<{ key: NavGroup; label: string }> = [
  { key: "work", label: "Workspace" },
  { key: "self", label: "My account" },
  { key: "governance", label: "Governance" },
  { key: "admin", label: "Administration" },
];

const icon = (Icon: typeof Users) => <Icon className="h-4 w-4" />;

/** True if an account holding `permissions` may open `path`. Used to decide where to land
 *  after sign-in; the route guard and the API still make the real decision. */
export function mayOpen(path: string | undefined, permissions: Permission[]): boolean {
  if (!path) return false;
  const route = ROUTES.find((r) => matchPath(r.path, path));
  return Boolean(route && route.anyOf.some((p) => permissions.includes(p)));
}

export const ROUTES: AppRoute[] = [
  {
    path: "/dashboard",
    anyOf: [P.ANALYTICS_READ],
    element: <Dashboard />,
    label: () => "Dashboard",
    icon: icon(BarChart3),
    group: "work",
  },
  {
    path: "/queue",
    anyOf: NBA_READ,
    element: <Queue />,
    // Care managers: recommendations to review or send, call outcomes to record and patient
    // responses to look at (the same figures as the queue banner).
    badge: "outreach",
    label: (can) =>
      can(P.NBA_READ_ALL)
        ? "All recommendations"
        : can(P.NBA_READ_GATED)
          ? "Blocked & held back"
          : can(P.NBA_READ_HCP_ASSIGNED)
            ? "HCP queue"
            : "Adherence queue",
    icon: icon(ClipboardList),
    group: "work",
  },
  {
    path: "/patients",
    anyOf: PATIENT_READ,
    element: <PatientList />,
    label: (can) => (can(P.PATIENT_READ_ALL) ? "Patients" : "My patients"),
    icon: icon(Users),
    // Care managers: patients an HCP newly connected with (cleared when the patient is opened).
    badge: "new_connections",
    group: "work",
  },
  {
    path: "/care",
    anyOf: [P.PATIENT_CARE_MANAGE],
    element: <CareRequestsPage />,
    label: () => "Care requests",
    icon: icon(HandHeart),
    group: "work",
    badge: "care_requests",
  },
  {
    path: "/hcps",
    anyOf: HCP_READ,
    element: <HcpList />,
    label: (can) => (can(P.HCP_READ_ALL) ? "HCPs" : "My HCPs"),
    icon: icon(Stethoscope),
    group: "work",
  },
  {
    path: "/hcp-work",
    anyOf: [P.HCP_READ_ASSIGNED],
    element: <HcpWorkPage />,
    label: () => "My HCP work",
    icon: icon(ClipboardList),
    group: "work",
    // HCP requests, and follow-ups and meetings due.
    badge: "hcp_work",
  },
  {
    path: "/outcomes",
    // Analysts see every view; a care manager sees the quality measures of their own panel.
    anyOf: [P.ANALYTICS_READ, P.PATIENT_READ_ALL, P.PATIENT_READ_ASSIGNED],
    element: <OutcomesPage />,
    label: (can) => (can(P.ANALYTICS_READ) ? "Outcomes & learning" : "Quality measures"),
    icon: icon(TrendingUp),
    group: "work",
  },
  {
    path: "/handoff",
    anyOf: [P.HANDOFF_EXPORT],
    element: <HandoffPage />,
    label: () => "CRM hand-off",
    icon: icon(Share2),
    group: "work",
  },
  {
    path: "/content",
    anyOf: CONTENT_READ,
    element: <ContentLibrary />,
    label: (can) =>
      can(P.CONTENT_APPROVE)
        ? "Content & MLR"
        : can(P.CONTENT_READ_ALL) || can(P.CONTENT_PROPOSE) || can(P.CONTENT_PROPOSE_PATIENT)
          ? "Content"
          : "Approved content",
    icon: icon(FileCheck2),
    group: "governance",
    // Submissions to review (MLR); decisions and messages on my proposals (representative).
    badge: "content",
  },
  {
    // Cross-territory authorisations and territories (BIZ-11).
    path: "/territories",
    anyOf: [P.TERRITORY_AUTHORISE],
    element: <TerritoriesPage />,
    label: () => "Territories",
    icon: icon(MapPinned),
    group: "admin",
    badge: "territory_requests",
  },
  {
    path: "/measures",
    anyOf: [P.MEASURE_MANAGE],
    element: <MeasuresPage />,
    label: () => "Health Plan measurements",
    icon: icon(HeartPulse),
    group: "admin",
  },
  {
    path: "/specialties",
    anyOf: [P.SPECIALTY_MANAGE],
    element: <SpecialtiesPage />,
    label: () => "Specialties",
    icon: icon(MapPinned),
    group: "admin",
  },
  {
    // The product catalogue and each product's approval per country (BIZ-02).
    path: "/products",
    anyOf: [P.PRODUCT_MANAGE],
    element: <ProductsPage />,
    label: () => "Products",
    icon: icon(Package),
    group: "governance",
  },
  {
    path: "/audit",
    anyOf: [P.AUDIT_READ],
    element: <Audit />,
    label: () => "Audit log",
    icon: icon(ScrollText),
    group: "governance",
  },
  {
    path: "/users",
    anyOf: [P.USER_MANAGE],
    element: <UsersPage />,
    label: () => "Users & assignments",
    icon: icon(UserCog),
    group: "admin",
    badge: "patients_without_care_manager",
  },
  {
    path: "/admin",
    anyOf: [P.ENGINE_OPERATE],
    element: <Admin />,
    label: () => "Engine",
    icon: icon(Settings2),
    group: "admin",
    badge: "projection_retention",
  },
  {
    path: "/unification",
    anyOf: [P.HCP_READ_ALL],
    element: <UnificationPage />,
    label: () => "Data unification",
    icon: icon(GitMerge),
    group: "admin",
  },
  {
    path: "/under-the-hood",
    anyOf: [P.MODELS_READ],
    element: <UnderTheHood />,
    label: () => "Under the hood",
    icon: icon(Cpu),
    group: "admin",
  },
  {
    path: "/ai-diagnostics",
    anyOf: [P.AI_DIAGNOSTICS],
    element: <AiDiagnostics />,
    label: () => "AI context diagnostics",
    icon: icon(ScanSearch),
    group: "admin",
  },
  {
    path: "/medications",
    anyOf: [P.SELF_CONSENT_MANAGE],
    element: <MyMedications />,
    label: () => "My health",
    icon: icon(Pill),
    group: "self",
  },
  {
    path: "/inbox",
    anyOf: [P.SELF_INBOX],
    element: <MyInbox />,
    label: (can) => (can(P.SELF_CONSENT_MANAGE) ? "Messages" : "Inbox"),
    icon: icon(Inbox),
    group: "self",
    // A patient's messages; an HCP's inbox is their patient work (routed consultations).
    badge: (can) => (can(P.SELF_COMMERCIAL_INBOX) ? "consultations" : "messages"),
  },
  {
    // An HCP's commercial channel: material their representative delivered, and MLR's
    // replies about it, kept apart from patient work.
    path: "/representative",
    anyOf: [P.SELF_COMMERCIAL_INBOX],
    element: <RepresentativeInbox />,
    label: () => "Medical representative",
    icon: icon(BriefcaseMedical),
    group: "self",
    badge: "rep_messages",
  },
  {
    // Patient-HCP connections (Master_Build rule 88): find, request, answer invitations, and
    // decide per doctor what is shared.
    path: "/my-doctors",
    anyOf: [P.SELF_HCP_CONNECT],
    element: <MyDoctors />,
    label: () => "My doctors",
    icon: icon(Stethoscope),
    group: "self",
    badge: "connection_invites",
  },
  {
    path: "/consent",
    anyOf: [P.SELF_CONSENT_MANAGE],
    element: <MyConsents />,
    label: () => "Consent & preferences",
    icon: icon(ShieldCheck),
    group: "self",
  },
  {
    path: "/my-patients",
    anyOf: [P.SELF_PATIENTS_READ],
    element: <MyPatients />,
    label: () => "My patients",
    icon: icon(Users),
    group: "self",
    // Patients' connection requests waiting for this HCP (Master_Build rule 88).
    badge: "connection_requests",
  },
  {
    path: "/profile",
    anyOf: [P.SELF_PATIENTS_READ],
    element: <MyProfile />,
    label: () => "Profile",
    icon: icon(UserRound),
    group: "self",
    // An administrator decided a specialty request the HCP has not looked at yet.
    badge: "specialty_decisions",
  },
  {
    // Staff without a Profile page: own verification and who brought them in (2026-11-08).
    path: "/account",
    anyOf: [P.PATIENT_READ_ASSIGNED, P.HCP_READ_ASSIGNED, P.CONTENT_APPROVE, P.USER_MANAGE],
    element: <MyAccount />,
    label: () => "My account",
    icon: icon(BadgeCheck),
    group: "self",
  },
  {
    // Admin: every invitation, under Administration. HCP: the ones they sent, as "Team".
    // Care manager: the patient portal invitations they sent from patients' records.
    path: "/invitations",
    anyOf: INVITE_ANY,
    element: <InvitationsPage />,
    label: (can) =>
      can(P.INVITATION_READ_ALL) ? "Invitations" : can(P.INVITE_PATIENT) ? "Portal invitations" : "Team",
    icon: icon(MailPlus),
    // Administrators only: professional invitations withheld for an account conflict.
    badge: "invitation_conflicts",
    group: (can) => (can(P.INVITATION_READ_ALL) ? "admin" : "self"),
  },
  {
    path: "/privacy",
    anyOf: [P.PRIVACY_SELF],
    element: <PrivacyPage />,
    label: () => "Data & privacy",
    icon: icon(Lock),
    group: "self",
  },
  {
    path: "/privacy-requests",
    anyOf: [P.PRIVACY_MANAGE],
    element: <PrivacyRequestsPage />,
    label: (can) => (can(P.USER_MANAGE) ? "Requests" : "Privacy requests"),
    icon: icon(FileLock2),
    group: "admin",
    badge: "requests",
  },
  // Detail pages: guarded the same way, not shown in the menu.
  { path: "/nba/:id", anyOf: NBA_READ, element: <NbaDetail />, title: "Recommendation" },
  { path: "/content/new", anyOf: [P.CONTENT_PROPOSE, P.CONTENT_PROPOSE_PATIENT], element: <NewContent />, title: "New content proposal" },
  { path: "/content/:id", anyOf: CONTENT_READ, element: <ContentDetail />, title: "Content item" },
  { path: "/patients/:id", anyOf: PATIENT_READ, element: <PatientProfile />, title: "Patient 360" },
  { path: "/hcps/:id", anyOf: HCP_READ, element: <HcpProfile />, title: "HCP 360" },
];

export const APP_NAME = "Next Best Action";
export const DEFAULT_TITLE = `${APP_NAME} · Healthcare engagement`;
const PUBLIC_TITLES: Record<string, string> = {
  "/login": "Sign in",
  "/signup": "Sign up",
  "/signup/verify": "Verify your email",
  "/denied": "Access restricted",
};

/** The browser-tab title for an address (admin audit ADM-06): "<page> · Next Best Action", so
 *  tabs, history and screen readers can tell pages apart. Legal pages set their own title
 *  (null here). Unknown addresses keep the application's name. */
export function pageTitle(path: string, can: Can): string | null {
  if (matchPath("/legal/:kind", path)) return null;
  const route = ROUTES.find((r) => matchPath(r.path, path));
  const name = route ? (route.label?.(can) ?? route.title) : PUBLIC_TITLES[path];
  return name ? `${name} · ${APP_NAME}` : DEFAULT_TITLE;
}

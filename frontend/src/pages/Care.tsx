// Care management for care managers: the queue of care requests across their panel, the
// care panel on a real patient's 360 page (confirm what the patient reported, record what
// the clinic established, route to an HCP by specialty, invite a clinic patient), and the
// form that sets up a clinic patient. The server checks the panel and the permission on
// every call; nothing here decides access.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ClipboardList,
  HandHeart,
  HeartPulse,
  Mail,
  MessageSquarePlus,
  Pencil,
  Pill,
  Plus,
  RefreshCcw,
  Stethoscope,
  UserPlus,
} from "lucide-react";
import { useCallback, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, patch, post, put, query } from "../api";
import { useAuth } from "../auth";
import type { Json } from "../api";
import { BarList, ChartPanel, ChartTable, SeriesLegend, StackedBar, StreakCard, TrendLines, shortDate, useInsights } from "../charts";
import { BentoGrid, BentoSplit, SectionHeader } from "../layout";
import { ResidenceFields } from "../legal";
import { P } from "../permissions";
import { AiArtifactPanel } from "./AiArtifact";
import { CarePlanEditor } from "./HealthPlan";
import { useToast } from "../toast";
import {
  Alert,
  Badge,
  Button,
  Card,
  DataTable,
  Drawer,
  EmptyState,
  ErrorNote,
  ErrorState,
  KpiGrid,
  LoadingRows,
  PageHeader,
  Segmented,
  Stat,
  Select,
  TextArea,
  TextField,
  fmtDate,
  fmtDateTime,
  num,
  CopyButton,
} from "../ui";
import type { Column } from "../ui";
import { emailHint } from "../emailSuggest";
import {
  CareTeam,
  ConditionForm,
  ConditionList,
  MedicationForm,
  MedicationSummary,
  NoteList,
  REQUEST_LABEL,
  RequestList,
  StatusChip,
  SupplyFields,
  useVocabulary,
  specialtyText,
  todayISO,
  currencyFor,
} from "./HealthForms";

const ORIGIN_LABEL: Record<string, string> = {
  synthetic: "Demo record",
  self_registered: "Self-registered",
  clinic: "Clinic patient",
  invited: "Registered HCP",
};

export function OriginBadge({ origin }: { origin: string | null | undefined }) {
  if (!origin || origin === "synthetic") return null;
  return <Badge tone="info">{ORIGIN_LABEL[origin] ?? origin}</Badge>;
}

/** A review request whose condition or medication still waits for confirm or dismiss. */
const reviewPending = (q: Json) => Boolean(q.entry_pending);

/* ------------------------------------------------------------------ request queue */

type StatusFilter = "active" | "awaiting_hcp" | "hcp_responded" | "closed" | "";

/** The open backlog and the daily arrivals on one scale (counts), with a dated axis. */
function BurnDown({ days }: { days: Json[] }) {
  const t = (d: string) => new Date(`${d}T12:00:00`).getTime();
  const series = [
    {
      key: "open",
      label: "Open at end of day",
      tone: "brand" as const,
      points: days.map((p) => ({ t: t(p.date), value: p.open, tip: { title: fmtDate(p.date), lines: [`${p.open} open`, `${p.new} new`] } })),
    },
    {
      key: "new",
      label: "New that day",
      tone: "warn" as const,
      dashed: true,
      points: days.map((p) => ({ t: t(p.date), value: p.new, tip: { title: fmtDate(p.date), lines: [`${p.new} new`, `${p.open} open`] } })),
    },
  ];
  const first = days[0].date;
  const mid = days[Math.floor(days.length / 2)].date;
  const last = days[days.length - 1].date;
  return (
    <>
      <SeriesLegend series={series} />
      <TrendLines
        label="Open backlog and new requests per day"
        series={series}
        from={t(first)}
        to={t(last)}
        xTicks={[first, mid, last].map((d) => ({ t: t(d), label: shortDate(d) }))}
        height={190}
      />
    </>
  );
}

/** Dated work by when it is due, consultations waiting for an HCP, and the no-overdue
 *  streak, over the care manager's panel (GET /api/insights/care). */
function CareWorkInsights({ onFilter }: { onFilter: (status: StatusFilter) => void }) {
  const navigate = useNavigate();
  const q = useInsights("care");
  const d: Json | undefined = q.data;
  const waiting: Json[] = d?.waiting_with_hcp ?? [];
  return (
    <>
      <SectionHeader title="Due dates and waiting time" description="Work on your panel by due date, and how long consultations have been with an HCP." />
      <BentoGrid>
        <ChartPanel
          span="half"
          title="Follow-ups and dated requests"
          question="When your open dated work falls due. Select a part to show the active list."
          query={q}
          empty={d && !d.follow_ups.open && !d.follow_ups.closed_last_7_days ? "No dated work on your panel." : false}
          note={d && `${num(d.follow_ups.closed_last_7_days)} dated item${d.follow_ups.closed_last_7_days === 1 ? "" : "s"} closed in the last 7 days.`}
          table={
            d && (
              <ChartTable caption="Dated work by due date" head={["Due", "Items"]} rows={d.follow_ups.segments.map((s: Json) => [s.label, s.value])} />
            )
          }
        >
          {d && <StackedBar segments={d.follow_ups.segments} unit="item" onSelect={() => onFilter("active")} />}
        </ChartPanel>
        <ChartPanel
          span="half"
          title="Waiting for an HCP"
          question="Consultations routed to an HCP and not answered yet, longest wait first."
          query={q}
          empty={d && !waiting.length ? "No consultation is waiting for an HCP." : false}
          table={
            <ChartTable
              caption="Consultations waiting for an HCP"
              head={["Patient", "HCP", "Routed", "Days waiting"]}
              rows={waiting.map((w) => [w.patient, w.hcp ?? "—", fmtDate(w.routed_on), w.days_waiting])}
            />
          }
        >
          <BarList
            items={waiting.slice(0, 8).map((w) => ({
              key: String(w.request_id),
              label: w.patient,
              sub: w.hcp ? `With ${w.hcp}` : undefined,
              value: w.days_waiting,
              figure: `${num(w.days_waiting)} day${w.days_waiting === 1 ? "" : "s"}`,
              tone: "warn",
              tip: { title: w.patient, lines: [w.hcp ? `With ${w.hcp}` : null, `Routed ${fmtDate(w.routed_on)}`, `${w.days_waiting} days waiting`] },
              onOpen: () => navigate(`/patients/${w.patient_id}`),
            }))}
          />
        </ChartPanel>
        {d && (
          <div className="md:col-span-2 xl:col-span-12">
            <StreakCard streak={d.streak} label="Days in a row without an overdue item" empty="Your streak starts once your panel has dated work." />
          </div>
        )}
        <ChartPanel
          span="half"
          title="Caseload by risk tier"
          question={`Care requests on your panel by the patient's current risk: completed in the last ${d?.risk_caseload.done_days ?? 30} days, open, and overdue.`}
          query={q}
          empty={d && !d.risk_caseload.tiers.length ? "No care requests on your panel yet." : false}
          table={
            d && (
              <ChartTable
                caption="Caseload by risk tier"
                head={["Risk tier", "Completed", "Open", "Overdue"]}
                rows={d.risk_caseload.tiers.map((t: Json) => [t.label, t.completed, t.open, t.overdue])}
              />
            )
          }
        >
          <div className="space-y-5">
            {(d?.risk_caseload.tiers ?? []).map((t: Json) => (
              <div key={t.key}>
                <p className="mb-1.5 text-sm font-semibold text-ink">{t.label}</p>
                <StackedBar
                  unit="request"
                  segments={[
                    { key: "completed", label: "Completed", value: t.completed, tone: "ok" },
                    { key: "open", label: "Open", value: t.open, tone: "info" },
                    { key: "overdue", label: "Overdue", value: t.overdue, tone: "bad" },
                  ]}
                />
              </div>
            ))}
          </div>
        </ChartPanel>
        <ChartPanel
          span="half"
          title="Open work burn-down"
          question="Requests still open at the end of each day against requests that arrived that day, last 30 days. A falling line means the backlog is shrinking."
          query={q}
          empty={d && !d.burn_down.days.some((p: Json) => p.open || p.new) ? "No care requests on your panel in the last 30 days." : false}
          table={
            d && (
              <ChartTable
                caption="Open backlog and new requests per day"
                head={["Day", "Open at end of day", "New"]}
                rows={[...d.burn_down.days].reverse().map((p: Json) => [fmtDate(p.date), p.open, p.new])}
              />
            )
          }
        >
          {d && <BurnDown days={d.burn_down.days} />}
        </ChartPanel>
      </BentoGrid>
    </>
  );
}

/** The queue brief and cycle-time read-outs, for a care manager who holds those permissions. */
export function CareAiPanels() {
  const { can } = useAuth();
  const queue = can(P.AI_QUEUE_BRIEF);
  const cycle = can(P.AI_CYCLE_TIME);
  if (!queue && !cycle) return null;
  return (
    <div className="mb-6 grid gap-6 xl:grid-cols-2">
      {queue && (
        <AiArtifactPanel
          id="queue-brief"
          operation="queue_brief"
          title="Queue brief"
          description="Your queue in a sentence: counts and the request to start with, both decided by the server."
        />
      )}
      {cycle && (
        <AiArtifactPanel
          id="cycle-time"
          operation="cycle_time"
          title="Cycle times"
          description="How long each step of your care requests takes, computed from their timestamps, with the sample and definitions."
        />
      )}
    </div>
  );
}

export default function CareRequestsPage() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<StatusFilter>("active");
  const [creating, setCreating] = useState(false);
  const close = useCallback(() => setCreating(false), []);
  const list = useQuery({
    queryKey: ["care-requests", status],
    queryFn: () => api(`/care/requests${query({ status })}`),
    placeholderData: (previous) => previous,
  });
  const counts: Record<string, number> = list.data?.counts ?? {};
  const shown = (n: number) => (list.data ? num(n) : "—");
  // The server's own figures (the same ones as the menu count): what needs you now, follow-
  // ups you scheduled for later, consultations with an HCP.
  const work: Record<string, number> = list.data?.work ?? {};
  const needsYou = work.needs_you ?? 0;
  const scheduled = work.scheduled ?? 0;
  const active = needsYou + scheduled + (work.with_hcp ?? 0);
  const columns: Column<Json>[] = [
    {
      key: "patient",
      header: "Patient",
      primary: true,
      className: "min-w-52",
      cell: (r) => (
        <div className="min-w-0">
          <Link
            to={`/patients/${r.patient_id}`}
            onClick={(e) => e.stopPropagation()}
            className="block font-semibold text-ink [overflow-wrap:anywhere] hover:text-primary-ink hover:underline"
          >
            {r.patient_name}
          </Link>
          <div className="tabular text-xs text-ink-subtle">{r.patient_id}</div>
        </div>
      ),
    },
    { key: "type", header: "Request", cell: (r) => <span className="text-ink">{REQUEST_LABEL[r.type] ?? r.type}</span> },
    {
      key: "detail",
      header: "Details",
      hideOnMobile: true,
      cell: (r) => (
        <span className="line-clamp-2 text-ink-muted">
          {r.condition?.label ?? r.medication ?? r.reason ?? "—"}
          {r.assigned_hcp ? ` · ${r.assigned_hcp.name}` : ""}
        </span>
      ),
    },
    {
      key: "created",
      header: "Received / due",
      cell: (r) => (
        <span className="tabular text-ink-muted">
          {r.type === "follow_up" && r.due_date ? `Due ${fmtDate(r.due_date)}` : fmtDate(r.created_at)}
        </span>
      ),
    },
    {
      key: "status",
      header: "Status",
      hideOnMobile: true,
      cell: (r) => (
        <span className="flex flex-wrap gap-1.5">
          {r.overdue && <Badge tone="bad">Overdue</Badge>}
          <StatusChip status={r.status} staff />
        </span>
      ),
    },
  ];
  return (
    <>
      <PageHeader
        title="Care requests"
        subtitle="What your patients reported or asked for. Confirm what they entered, route them to the right healthcare professional, and record follow-up."
        action={
          <Button variant="primary" onClick={() => setCreating(true)}>
            <UserPlus className="h-4 w-4" aria-hidden /> New clinic patient
          </Button>
        }
      />
      <KpiGrid>
        <Stat
          label="Need you now"
          value={shown(needsYou)}
          hint={scheduled ? `${num(scheduled)} follow-up${scheduled === 1 ? "" : "s"} scheduled for later` : "Nothing scheduled for later"}
          tone={needsYou ? "warn" : undefined}
          icon={<ClipboardList className="h-4 w-4" aria-hidden />}
        />
        <Stat label="Waiting for an HCP" value={shown(work.with_hcp ?? 0)} icon={<RefreshCcw className="h-4 w-4" aria-hidden />} />
        <Stat label="Closed" value={shown(counts.closed ?? 0)} tone="ok" icon={<Check className="h-4 w-4" aria-hidden />} />
      </KpiGrid>
      <CareAiPanels />
      <div className="mb-4">
        <Segmented
          label="Filter by status"
          value={status}
          onChange={setStatus}
          options={[
            { value: "active", label: "Active", count: active },
            { value: "hcp_responded", label: "HCP responded", count: counts.hcp_responded ?? 0 },
            { value: "awaiting_hcp", label: "Waiting for HCP", count: counts.awaiting_hcp ?? 0 },
            { value: "closed", label: "Closed", count: counts.closed ?? 0 },
            { value: "", label: "All" },
          ]}
        />
      </div>
      <Card flush className="scroll-mt-20" id="care-request-list">
        {list.isLoading ? (
          <div className="p-5">
            <LoadingRows rows={6} label="Loading care requests" />
          </div>
        ) : list.error ? (
          <ErrorState error={list.error} retry={() => void list.refetch()} title="Care requests could not be loaded" />
        ) : !list.data.items.length ? (
          <EmptyState title="Nothing waiting" icon={<HandHeart className="h-5 w-5" />}>
            Requests appear here when a patient adds a condition or medication, or asks to consult a healthcare
            professional.
          </EmptyState>
        ) : (
          <DataTable
            caption="Care requests"
            columns={columns}
            rows={list.data.items}
            rowKey={(r) => r.id}
            motionSig={(r) => `${r.status}:${r.overdue}`}
            onRowClick={(r) => navigate(`/patients/${r.patient_id}`)}
            mobileAside={(r) => (r.overdue ? <Badge tone="bad">Overdue</Badge> : <StatusChip status={r.status} staff />)}
          />
        )}
      </Card>
      <CareWorkInsights
        onFilter={(next) => {
          setStatus(next);
          document.getElementById("care-request-list")?.scrollIntoView({ behavior: "smooth", block: "start" });
        }}
      />
      {creating && (
        <Drawer title="New clinic patient" onClose={close}>
          <ClinicPatientForm onCreated={(pid) => navigate(`/patients/${pid}`)} />
        </Drawer>
      )}
    </>
  );
}

function ClinicPatientForm({ onCreated }: { onCreated: (patientId: string) => void }) {
  const toast = useToast();
  const [v, setV] = useState({ name: "", date_of_birth: "", country: "", region: null as string | null });
  const [tried, setTried] = useState(false);
  const errors = {
    name: !v.name.trim() ? "Enter the patient's name." : null,
    date_of_birth: !v.date_of_birth ? "Enter the date of birth." : null,
    country: !v.country ? "Choose the country of residence." : null,
    region: v.country === "US" && !v.region ? "Choose the state." : null,
  };
  const create = useMutation({
    mutationFn: () => post("/care/patients", { ...v, name: v.name.trim() }),
    onSuccess: (record: Json) => {
      toast("Clinic patient created. Record their care, then invite them to the portal.");
      onCreated(record.patient_id);
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    setTried(true);
    if (!Object.values(errors).some(Boolean)) create.mutate();
  }
  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <p className="text-sm text-ink-muted">
        For a person seen at the clinic. You become their responsible care manager. Their record starts empty; record
        what the clinic established, then invite them to the portal.
      </p>
      <TextField label="Full name" value={v.name} maxLength={128} required onChange={(e) => setV({ ...v, name: e.target.value })} error={tried ? errors.name : null} />
      <TextField
        label="Date of birth"
        type="date"
        value={v.date_of_birth}
        required
        onChange={(e) => setV({ ...v, date_of_birth: e.target.value })}
        error={tried ? errors.date_of_birth : null}
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <ResidenceFields
          country={v.country}
          region={v.region}
          onChange={(country, region) => setV({ ...v, country, region })}
          errors={tried ? { country: errors.country, region: errors.region } : {}}
        />
      </div>
      <ErrorNote error={create.error} />
      <Button type="submit" variant="primary" busy={create.isPending}>
        Create patient record
      </Button>
    </form>
  );
}

/* ------------------------------------------------------------------ care panel */

type Sheet =
  | { kind: "condition" }
  | { kind: "medication" }
  | { kind: "confirm"; m: Json }
  | { kind: "fill"; m: Json }
  | { kind: "note" }
  | { kind: "hcp"; conditionId?: number; requestId?: number }
  | { kind: "close"; r: Json }
  | { kind: "dismiss"; path: string; what: string }
  | { kind: "response"; r: Json }
  | { kind: "followup"; requestId?: number }
  | { kind: "editMedication"; m: Json }
  | { kind: "editCondition"; c: Json }
  | null;

const emptySupply = { measure: "", days_supply: "30", copay: "0" };

/** Everything a care manager does for one real patient. */
export function CarePanel({ patientId }: { patientId: string }) {
  const { user } = useAuth();
  const client = useQueryClient();
  const toast = useToast();
  const key = ["care-record", patientId];
  const record = useQuery({ queryKey: key, queryFn: () => api(`/care/patients/${patientId}`) });
  const [sheet, setSheet] = useState<Sheet>(null);
  const close = useCallback(() => setSheet(null), []);
  const done = (message: string) => (data: Json) => {
    // Every care endpoint returns the care record (alone, or as `record`). Anything else
    // is refetched rather than written into the cache in the wrong shape.
    const fresh = data?.record ?? data;
    if (fresh && Array.isArray(fresh.conditions)) client.setQueryData(key, fresh);
    else void client.invalidateQueries({ queryKey: key });
    void client.invalidateQueries({ queryKey: ["patient", patientId] });
    void client.invalidateQueries({ queryKey: ["care-requests"] });
    void client.invalidateQueries({ queryKey: ["attention"] });
    setSheet(null);
    toast(message);
  };
  const call = useMutation({
    mutationFn: (v: { method: "post" | "put" | "patch"; path: string; body: unknown; message: string }) =>
      (v.method === "put" ? put : v.method === "patch" ? patch : post)(v.path, v.body),
    onSuccess: (data, v) => done(v.message)(data),
  });
  const run = (method: "post" | "put" | "patch", path: string, body: unknown, message: string) =>
    call.mutate({ method, path, body, message });

  if (record.isLoading) return <LoadingRows rows={5} label="Loading care record" />;
  if (record.error) return <ErrorState error={record.error} retry={() => void record.refetch()} title="The care record could not be loaded" />;
  const r: Json = record.data;
  const busy = call.isPending;

  const sheetTitle: Record<string, string> = {
    condition: "Record a condition",
    medication: "Record a medication",
    confirm: "Confirm medication",
    fill: "Log a refill",
    note: "Add an instruction or follow-up",
    hcp: "Route to a healthcare professional",
    close: "Close request",
    dismiss: "Not added",
    response: "Record the HCP's response",
    followup: "Schedule a follow-up",
    editMedication: "Correct medication details",
    editCondition: "Correct the condition's wording",
  };

  return (
    <section id="care" aria-labelledby="care-title" className="mb-6 scroll-mt-32 space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 id="care-title" className="flex items-center gap-2 text-[17px] font-semibold text-ink">
            <HandHeart className="h-5 w-5 text-ink-subtle" aria-hidden /> Care management
          </h2>
          <p className="mt-0.5 text-sm text-ink-subtle">
            Entries the patient made wait here for your review. Only confirmed medications count for adherence.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => setSheet({ kind: "hcp" })}>
            <Stethoscope className="h-3.5 w-3.5" aria-hidden /> Route to HCP
          </Button>
          <Button size="sm" onClick={() => setSheet({ kind: "note" })}>
            <MessageSquarePlus className="h-3.5 w-3.5" aria-hidden /> Add instruction
          </Button>
        </div>
      </div>

      {(r.possible_duplicates ?? []).length > 0 && (
        // A review aid, never a merge (care audit F-16): another record shares this name and
        // date of birth. Only a record on this panel is identified.
        <Alert tone="warn" title="Possible duplicate record">
          Another patient record has the same name and date of birth:{" "}
          {r.possible_duplicates
            .map((d: Json) => (d.on_your_panel ? `${d.patient_id} (on your panel)` : "a record on another care manager's panel"))
            .join(", ")}
          . Check it is not the same person before recording care. Records are never combined automatically; twins and relatives can
          share these details. Ask an administrator if two records should be combined.
        </Alert>
      )}
      {r.origin === "clinic" && <PortalAccess patientId={patientId} portal={r.portal} onInvited={done("Invitation sent.")} />}

      {/* Conditions and medications lead; the care team and the newest instructions sit
          beside them. Requests grow with the patient's history, so they run full width. */}
      <BentoSplit
        main={
          <>
        <Card
          title="Conditions"
          action={
            <Button size="sm" onClick={() => setSheet({ kind: "condition" })}>
              <Plus className="h-3.5 w-3.5" aria-hidden /> Record
            </Button>
          }
        >
          <ConditionList
            items={r.conditions}
            staff
            actions={(c) => (
              <>
                {c.status === "reported" && (
                  <>
                    <Button size="sm" variant="primary" busy={busy} onClick={() => run("post", `/care/conditions/${c.id}/status`, { status: "confirmed" }, "Condition confirmed.")}>
                      Confirm
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setSheet({ kind: "dismiss", path: `/care/conditions/${c.id}/status`, what: c.label })}>
                      Dismiss
                    </Button>
                  </>
                )}
                {(c.status === "reported" || c.status === "confirmed") && (
                  <Button
                    size="sm"
                    disabled={!!c.routed_hcp}
                    title={c.routed_hcp ? `${c.routed_hcp} is the HCP for this condition` : undefined}
                    onClick={() => setSheet({ kind: "hcp", conditionId: c.id })}
                  >
                    {c.routed_hcp ? `HCP: ${c.routed_hcp}` : "Find HCP"}
                  </Button>
                )}
                {c.status === "confirmed" && (
                  <Button size="sm" variant="ghost" busy={busy} onClick={() => run("post", `/care/conditions/${c.id}/status`, { status: "resolved" }, "Condition marked resolved.")}>
                    Resolve
                  </Button>
                )}
                {c.condition === "other" && (c.status === "reported" || c.status === "confirmed") && (
                  <Button size="sm" variant="ghost" onClick={() => setSheet({ kind: "editCondition", c })}>
                    <Pencil className="h-3.5 w-3.5" aria-hidden /> Edit wording
                  </Button>
                )}
              </>
            )}
          />
        </Card>
      <Card
        title="Medications"
        description="Reported by the patient or recorded by you. Confirm with the supply details to start adherence tracking."
        action={
          <Button size="sm" onClick={() => setSheet({ kind: "medication" })}>
            <Plus className="h-3.5 w-3.5" aria-hidden /> Record
          </Button>
        }
      >
        {!r.medications.length ? (
          <p className="text-sm text-ink-subtle">No medications recorded.</p>
        ) : (
          <ul className="divide-y divide-line">
            {r.medications.map((m: Json) => (
              <li key={m.therapy_id} className="flex flex-col gap-3 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <MedicationSummary m={m} staff />
                  <ReportedFills fills={m.reported_fills} />
                </div>
                <div className="flex shrink-0 flex-wrap gap-2">
                  {m.review_status === "reported" && (
                    <>
                      <Button size="sm" variant="primary" onClick={() => setSheet({ kind: "confirm", m })}>
                        Confirm
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setSheet({ kind: "dismiss", path: `/care/medications/${m.therapy_id}/dismiss`, what: m.drug_name })}>
                        Dismiss
                      </Button>
                    </>
                  )}
                  {m.review_status === "confirmed" && (
                    <Button size="sm" onClick={() => setSheet({ kind: "fill", m })}>
                      <Pill className="h-3.5 w-3.5" aria-hidden /> Log refill
                    </Button>
                  )}
                  {m.review_status === "confirmed" && (
                    <Button size="sm" variant="ghost" onClick={() => setSheet({ kind: "editMedication", m })}>
                      <Pencil className="h-3.5 w-3.5" aria-hidden /> Edit
                    </Button>
                  )}
                  {m.review_status === "confirmed" && (
                    <Button size="sm" variant="ghost" busy={busy} onClick={() => run("post", `/care/medications/${m.therapy_id}/stop`, {}, "Medication stopped.")}>
                      Stop
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>

          </>
        }
        aside={
          <>
            <Card title="Care team">
              <CareTeam team={r.care_team} />
            </Card>
            <Card title="Instructions and follow-up" description="Newest first. Instructions linked to a request also show on it.">
              <NoteList items={r.notes} staff limit={2} seenKey={user ? `care-notes.${user.id}.${patientId}` : undefined} />
            </Card>
          </>
        }
      />

        <Card title="Requests">
          <RequestList
            items={r.requests}
            staff
            tiles
            closedLimit={2}
            actions={(q) =>
              q.status !== "closed" && (
                <>
                  {q.type === "consultation" && (q.status === "open" || q.status === "in_progress") && (
                    <Button size="sm" variant="primary" onClick={() => setSheet({ kind: "hcp", requestId: q.id })}>
                      Route to HCP
                    </Button>
                  )}
                  {q.status === "awaiting_hcp" && q.assigned_hcp && !q.assigned_hcp.in_app && (
                    <Button size="sm" variant="primary" onClick={() => setSheet({ kind: "response", r: q })}>
                      Record HCP response
                    </Button>
                  )}
                  {q.status === "hcp_responded" && (
                    <Button size="sm" onClick={() => setSheet({ kind: "followup", requestId: q.id })}>
                      Schedule follow-up
                    </Button>
                  )}
                  {q.status === "open" && (
                    <Button size="sm" busy={busy} onClick={() => run("patch", `/care/requests/${q.id}`, { status: "in_progress" }, "Marked in progress.")}>
                      Start
                    </Button>
                  )}
                  {/* A review request closes when its entry is confirmed or dismissed above;
                      closing it on its own would hide an entry nobody has reviewed. */}
                  {reviewPending(q) ? (
                    <span className="text-xs text-ink-subtle">Confirm or dismiss the entry above to close this.</span>
                  ) : (
                    <Button size="sm" variant={q.status === "hcp_responded" ? "primary" : "ghost"} onClick={() => setSheet({ kind: "close", r: q })}>
                      {q.status === "hcp_responded" ? "Close with outcome" : q.status === "awaiting_hcp" ? "Withdraw from HCP" : "Close"}
                    </Button>
                  )}
                </>
              )
            }
          />
        </Card>
      <ErrorNote error={call.error} />
      <CarePlanEditor patientId={patientId} />

      {sheet && (
        <Drawer title={sheetTitle[sheet.kind]} onClose={close}>
          {sheet.kind === "condition" && (
            <ConditionForm
              submitLabel="Record condition"
              busy={busy}
              error={call.error}
              onSubmit={(b) => run("post", `/care/patients/${patientId}/conditions`, b, "Condition recorded.")}
            />
          )}
          {sheet.kind === "medication" && <RecordMedication patientId={patientId} currency={currencyFor(r.country)} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "confirm" && <ConfirmMedication m={sheet.m} currency={currencyFor(r.country)} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "fill" && <LogFill m={sheet.m} today={todayISO()} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "note" && <NoteForm patientId={patientId} hcps={r.care_team.hcps} requests={r.requests} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "followup" && (
            <NoteForm patientId={patientId} hcps={r.care_team.hcps} requests={r.requests} initialKind="follow_up" requestId={sheet.requestId} run={run} busy={busy} error={call.error} />
          )}
          {sheet.kind === "close" && <CloseRequest r={sheet.r} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "editMedication" && <EditMedication m={sheet.m} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "editCondition" && (
            <ConditionForm
              wordingOnly
              initial={sheet.c}
              submitLabel="Save wording"
              busy={busy}
              error={call.error}
              onSubmit={(b) => run("patch", `/care/conditions/${sheet.c.id}`, { other_text: b.other_text }, "Condition wording corrected.")}
            />
          )}
          {sheet.kind === "dismiss" && <DismissEntry path={sheet.path} what={sheet.what} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "response" && <RecordHcpResponse r={sheet.r} run={run} busy={busy} error={call.error} />}
          {sheet.kind === "hcp" && (
            <HcpPicker
              patientId={patientId}
              conditions={r.conditions.filter((c: Json) => c.status !== "resolved" && c.status !== "dismissed")}
              conditionId={sheet.conditionId}
              requestId={sheet.requestId}
              run={run}
              busy={busy}
              error={call.error}
            />
          )}
        </Drawer>
      )}
    </section>
  );
}

type Run = (method: "post" | "put" | "patch", path: string, body: unknown, message: string) => void;

function supplyBody(s: typeof emptySupply) {
  return { measure: s.measure || null, days_supply: Number(s.days_supply), copay: Number(s.copay || 0) };
}

function RecordMedication({ patientId, currency, run, busy, error }: { patientId: string; currency: string; run: Run; busy: boolean; error: unknown }) {
  const [supply, setSupply] = useState(emptySupply);
  return (
    <MedicationForm
      audience="staff"
      submitLabel="Record medication"
      busy={busy}
      error={error}
      extra={<SupplyFields value={supply} onChange={setSupply} currency={currency} />}
      onSubmit={(b) => run("post", `/care/patients/${patientId}/medications`, { ...b, ...supplyBody(supply) }, "Medication recorded.")}
    />
  );
}

/** A confirmed medication's details, corrected in place (audited; adherence recalculated when
 *  the supply or dates change). The medicine itself is not changed here. */
function EditMedication({ m, run, busy, error }: { m: Json; run: Run; busy: boolean; error: unknown }) {
  const vocab = useVocabulary();
  const [days, setDays] = useState(String(m.days_supply ?? 30));
  return (
    <MedicationForm
      audience="staff"
      correction
      initial={m}
      submitLabel="Save corrections"
      busy={busy}
      error={error}
      extra={
        <div>
          <Select label="Supply per fill" value={days} onChange={(e) => setDays(e.target.value)}>
            {(vocab.data?.days_supply ?? [30, 60, 90]).map((d) => (
              <option key={d} value={String(d)}>
                {d}-day supply per fill
              </option>
            ))}
          </Select>
          <p className="mt-1.5 text-[13px] text-ink-subtle">
            A changed supply also corrects the refills already recorded with the previous one, and adherence is
            recalculated.
          </p>
        </div>
      }
      onSubmit={(b) =>
        run(
          "patch",
          `/care/medications/${m.therapy_id}`,
          {
            dose_instructions: b.dose_instructions,
            schedule: b.schedule,
            days_supply: Number(days),
            start_date: b.start_date,
            end_date: b.end_date,
            ongoing: b.ongoing,
          },
          "Medication details corrected. Adherence is up to date.",
        )
      }
    />
  );
}

function ConfirmMedication({ m, currency, run, busy, error }: { m: Json; currency: string; run: Run; busy: boolean; error: unknown }) {
  const [supply, setSupply] = useState(emptySupply);
  const [lastRefill, setLastRefill] = useState<string>(m.reported_last_fill ?? "");
  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-line p-4">
        <MedicationSummary m={m} staff />
      </div>
      <SupplyFields value={supply} onChange={setSupply} knownMeasure={m.measure} currency={currency} />
      <TextField
        label="Last refill date"
        type="date"
        min={m.start_date}
        max={todayISO()}
        value={lastRefill}
        onChange={(e) => setLastRefill(e.target.value)}
        hint={
          m.reported_last_fill
            ? "As the patient reported it. Recorded as their first refill when you confirm."
            : "If the patient already takes it. Leave empty if no supply has been collected yet."
        }
      />
      <ErrorNote error={error} />
      <Button
        variant="primary"
        busy={busy}
        onClick={() =>
          run(
            "post",
            `/care/medications/${m.therapy_id}/confirm`,
            { ...supplyBody(supply), last_refill_date: lastRefill || null },
            "Medication confirmed. Adherence is up to date.",
          )
        }
      >
        <Check className="h-4 w-4" aria-hidden /> Confirm medication
      </Button>
    </div>
  );
}

function LogFill({ m, today, run, busy, error }: { m: Json; today: string; run: Run; busy: boolean; error: unknown }) {
  const [day, setDay] = useState(today);
  return (
    <div className="space-y-4">
      <MedicationSummary m={m} staff />
      <TextField label="Fill date" type="date" max={today} min={m.start_date} value={day} onChange={(e) => setDay(e.target.value)} />
      <ErrorNote error={error} />
      <Button variant="primary" busy={busy} onClick={() => run("post", `/care/medications/${m.therapy_id}/fills`, { fill_date: day }, "Refill logged.")}>
        Log refill
      </Button>
    </div>
  );
}

function NoteForm({
  patientId,
  hcps,
  requests,
  initialKind = "hcp_instruction",
  requestId,
  run,
  busy,
  error,
}: {
  patientId: string;
  hcps: Json[];
  requests: Json[];
  initialKind?: "hcp_instruction" | "follow_up";
  requestId?: number;
  run: Run;
  busy: boolean;
  error: unknown;
}) {
  const [kind, setKind] = useState<"hcp_instruction" | "follow_up">(initialKind);
  const [text, setText] = useState("");
  const [hcp, setHcp] = useState("");
  const [about, setAbout] = useState(requestId ? String(requestId) : "");
  const [due, setDue] = useState("");
  const [visible, setVisible] = useState(true);
  const [tried, setTried] = useState(false);
  const followUp = kind === "follow_up";
  const dueMissing = followUp && !due;
  return (
    <form
      className="space-y-4"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        setTried(true);
        if (!text.trim() || dueMissing) return;
        run(
          "post",
          `/care/patients/${patientId}/notes`,
          {
            kind,
            text: text.trim(),
            hcp_id: followUp ? null : hcp || null,
            visible_to_patient: visible,
            request_id: !followUp && about ? Number(about) : null,
            due_date: followUp ? due : null,
          },
          followUp ? "Follow-up scheduled. It is in your care requests until you close it." : "Saved.",
        );
      }}
    >
      <Segmented
        label="Kind"
        value={kind}
        onChange={setKind}
        options={[
          { value: "hcp_instruction", label: "HCP instruction" },
          { value: "follow_up", label: "Follow-up" },
        ]}
      />
      {followUp && (
        <TextField
          label="Due date"
          type="date"
          min={todayISO()}
          value={due}
          required
          onChange={(e) => setDue(e.target.value)}
          hint="You own this follow-up. It stays in your care requests, marked overdue after this date, until you close it."
          error={tried && dueMissing ? "Choose when this follow-up is due." : null}
        />
      )}
      {!followUp && requests.length > 0 && (
        <label className="block text-sm font-medium text-ink">
          About
          <select
            value={about}
            onChange={(e) => setAbout(e.target.value)}
            className="mt-1.5 block h-11 w-full rounded-lg border border-line-strong bg-surface px-3 text-[15px] text-ink shadow-card"
          >
            <option value="">Not about a specific request</option>
            {requests.map((q) => (
              <option key={q.id} value={q.id}>
                {REQUEST_LABEL[q.type] ?? q.type} · {fmtDate(q.created_at)}
                {q.reason ? ` · ${q.reason.slice(0, 40)}` : ""}
              </option>
            ))}
          </select>
        </label>
      )}
      {!followUp && hcps.length > 0 && (
        <label className="block text-sm font-medium text-ink">
          From
          <select
            value={hcp}
            onChange={(e) => setHcp(e.target.value)}
            className="mt-1.5 block h-11 w-full rounded-lg border border-line-strong bg-surface px-3 text-[15px] text-ink shadow-card"
          >
            <option value="">Not from a specific HCP</option>
            {hcps.map((h) => (
              <option key={h.hcp_id} value={h.hcp_id}>
                {h.name} · {specialtyText(h.specialties)}
              </option>
            ))}
          </select>
        </label>
      )}
      <TextArea
        label="Text"
        rows={5}
        maxLength={1000}
        value={text}
        required
        onChange={(e) => setText(e.target.value)}
        error={tried && !text.trim() ? "Write the instruction or follow-up." : null}
      />
      <label className="flex items-center gap-2 text-sm text-ink">
        <input
          type="checkbox"
          aria-label={followUp ? "Tell the patient" : "Show to the patient"}
          checked={visible}
          onChange={(e) => setVisible(e.target.checked)}
          className="h-4 w-4"
        />
        {followUp ? "Tell the patient (they see when you will follow up)" : "Show to the patient"}
      </label>
      <ErrorNote error={error} />
      <Button type="submit" variant="primary" busy={busy}>
        Save
      </Button>
    </form>
  );
}

/** A reported entry that does not belong (a duplicate, an entry error). The patient sees it
 *  as "Not added" with this reason, instead of waiting forever. */
function DismissEntry({ path, what, run, busy, error }: { path: string; what: string; run: Run; busy: boolean; error: unknown }) {
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState(false);
  const condition = path.includes("/conditions/");
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-muted">
        <span className="font-semibold text-ink">{what}</span> will not be added. The patient sees it as “Not added” with
        your reason.
      </p>
      <TextArea
        label="Reason the patient will read"
        rows={3}
        maxLength={300}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder="For example: this is already on your profile."
        error={tried && !reason.trim() ? "Give the reason." : null}
      />
      <ErrorNote error={error} />
      <Button
        variant="danger"
        busy={busy}
        onClick={() => {
          setTried(true);
          if (reason.trim())
            run("post", path, condition ? { status: "dismissed", reason: reason.trim() } : { reason: reason.trim() }, "Marked as not added.");
        }}
      >
        Dismiss
      </Button>
    </div>
  );
}

/** For an HCP who does not use the app: the care manager records what they advised. */
function RecordHcpResponse({ r, run, busy, error }: { r: Json; run: Run; busy: boolean; error: unknown }) {
  const [response, setResponse] = useState<"advice" | "decline">("advice");
  const [message, setMessage] = useState("");
  const [note, setNote] = useState("");
  const [tried, setTried] = useState(false);
  const missing = response === "advice" ? !message.trim() : !note.trim();
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-muted">
        {r.assigned_hcp?.name} does not use the app. Record their answer to “{r.reason}”.
      </p>
      <Segmented
        label="Response"
        value={response}
        onChange={setResponse}
        options={[
          { value: "advice", label: "Advice for the patient" },
          { value: "decline", label: "Could not take it" },
        ]}
      />
      {response === "advice" && (
        <TextArea
          label="Advice, as the patient will read it"
          rows={4}
          maxLength={1000}
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          error={tried && missing ? "Write the advice." : null}
        />
      )}
      <TextArea
        label={response === "advice" ? "Note for the care team (optional)" : "Reason"}
        rows={3}
        maxLength={1000}
        value={note}
        onChange={(e) => setNote(e.target.value)}
        error={tried && missing && response === "decline" ? "Give the reason." : null}
      />
      <ErrorNote error={error} />
      <Button
        variant="primary"
        busy={busy}
        onClick={() => {
          setTried(true);
          if (!missing)
            run(
              "post",
              `/care/requests/${r.id}/hcp-response`,
              { response, message: message.trim() || null, note_to_care_team: note.trim() || null },
              response === "advice" ? "Response recorded. Close the request when done." : "Returned for routing.",
            );
        }}
      >
        Record response
      </Button>
    </div>
  );
}

function CloseRequest({ r, run, busy, error }: { r: Json; run: Run; busy: boolean; error: unknown }) {
  const [resolution, setResolution] = useState("");
  const withdrawing = r.status === "awaiting_hcp";
  const empty = !resolution.trim();
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-muted">{REQUEST_LABEL[r.type]} · received {fmtDate(r.created_at)}</p>
      {withdrawing && (
        <Alert tone="warn" title={`${r.assigned_hcp?.name ?? "The healthcare professional"} has not answered yet`}>
          Withdrawing takes the consultation back. They and the patient see that you withdrew it, with your reason.
        </Alert>
      )}
      <TextArea
        label={withdrawing ? "Why you are withdrawing it" : "What was done"}
        hint="Required. The patient reads this as the outcome of their request."
        required
        rows={4}
        maxLength={500}
        value={resolution}
        onChange={(e) => setResolution(e.target.value)}
      />
      <ErrorNote error={error} />
      <Button
        variant="primary"
        busy={busy}
        disabled={empty}
        onClick={() => run("patch", `/care/requests/${r.id}`, { status: "closed", resolution: resolution.trim() }, withdrawing ? "Consultation withdrawn." : "Request closed.")}
      >
        {withdrawing ? "Withdraw consultation" : "Close request"}
      </Button>
    </div>
  );
}

function HcpPicker({
  patientId,
  conditions,
  conditionId,
  requestId,
  run,
  busy,
  error,
}: {
  patientId: string;
  conditions: Json[];
  conditionId?: number;
  requestId?: number;
  run: Run;
  busy: boolean;
  error: unknown;
}) {
  const [condition, setCondition] = useState<string>(conditionId ? String(conditionId) : conditions[0] ? String(conditions[0].id) : "");
  const options = useQuery({
    queryKey: ["hcp-options", patientId, condition, requestId],
    queryFn: () => api(`/care/patients/${patientId}/hcp-options${query({ condition_id: condition, request_id: requestId })}`),
  });
  // Only the chosen row shows progress.
  const [choosing, setChoosing] = useState<string | null>(null);
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-muted">
        Healthcare professionals whose specialty suits the condition: the specialist first, then primary care. You
        choose; nobody is assigned automatically.
      </p>
      {conditions.length > 0 && (
        <label className="block text-sm font-medium text-ink">
          For condition
          <select
            value={condition}
            onChange={(e) => setCondition(e.target.value)}
            className="mt-1.5 block h-11 w-full rounded-lg border border-line-strong bg-surface px-3 text-[15px] text-ink shadow-card"
          >
            {conditions.map((c) => (
              <option key={c.id} value={c.id}>
                {c.label}
              </option>
            ))}
            {requestId && <option value="">No specific condition (primary care)</option>}
          </select>
        </label>
      )}
      {!conditions.length && <Alert tone="info" title="No condition recorded">Primary care is offered. Record a condition to see specialists.</Alert>}
      {options.data && !options.data.local_match && (options.data.items ?? []).length > 0 && (
        <Alert tone="info" title={`No suitable HCP practises in ${options.data.patient_location ?? "the patient's country"}`}>
          The options below offer remote care to patients in this country.
        </Alert>
      )}
      {options.data && options.data.no_match && (
        <Alert tone="warn" title="No eligible HCP: review by hand">
          No available healthcare professional with a suitable specialty practises in the patient's country or serves it
          remotely. Choose primary care, or ask an administrator.
        </Alert>
      )}
      {options.data && (options.data.excluded ?? []).length > 0 && (
        <p className="text-[13px] text-ink-subtle" data-routing-excluded>
          Not offered: {(options.data.excluded as Json[]).map((e) => `${e.count} ${e.label.toLowerCase()}`).join("; ")}.
        </p>
      )}
      <ErrorNote error={error} />
      {options.isLoading ? (
        <LoadingRows rows={4} label="Loading HCPs" />
      ) : options.error ? (
        <ErrorNote error={options.error} />
      ) : (
        <ul className="divide-y divide-line rounded-xl border border-line">
          {(options.data?.items ?? []).map((h: Json) => (
            <li key={h.hcp_id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <div className="min-w-0">
                <div className="text-sm font-semibold text-ink">{h.name}</div>
                <div className="text-[13px] text-ink-subtle">
                  {h.reason} · {h.location ?? "Location not recorded"}
                </div>
                <div className="mt-1 text-[13px] text-ink-muted">All specialties: {specialtyText(h.specialties)}</div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {h.in_app ? <Badge tone="ok">Answers in the app</Badge> : <Badge tone="neutral">Off-platform: you record their response</Badge>}
                  <Badge tone={h.match === "remote" ? "info" : "neutral"}>{h.match_label}</Badge>
                  {h.declined_this_request && <Badge tone="bad">Declined this consultation</Badge>}
                </div>
                {h.declined_this_request && h.decline_reason && (
                  <p className="mt-1 text-[13px] text-ink-muted">Their reason: “{h.decline_reason}”</p>
                )}
              </div>
              <Button
                size="sm"
                busy={busy && choosing === h.hcp_id}
                disabled={busy && choosing !== h.hcp_id}
                onClick={() => {
                  // Asking an HCP who declined this consultation again is a deliberate choice.
                  if (h.declined_this_request && !window.confirm(`${h.name} already declined this consultation. Ask them again?`)) return;
                  setChoosing(h.hcp_id);
                  run(
                    "put",
                    `/care/patients/${patientId}/hcp`,
                    {
                      hcp_id: h.hcp_id,
                      condition_id: condition ? Number(condition) : null,
                      request_id: requestId ?? null,
                      allow_declined: Boolean(h.declined_this_request),
                    },
                    requestId ? `Routed to ${h.name}. The consultation now waits for their response.` : `${h.name} added to the care team.`,
                  );
                }}
              >
                {h.declined_this_request ? "Ask again" : "Assign"}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

const PORTAL_STATE: Record<string, { tone: "ok" | "warn" | "info" | "neutral"; label: string }> = {
  none: { tone: "neutral", label: "Not invited" },
  invited: { tone: "info", label: "Invitation sent" },
  pending: { tone: "warn", label: "Verifying email" },
  active: { tone: "ok", label: "Active" },
  expired: { tone: "warn", label: "Invitation expired" },
  revoked: { tone: "neutral", label: "Invitation withdrawn" },
};

function PortalAccess({ patientId, portal, onInvited }: { patientId: string; portal: Json; onInvited: (data: Json) => void }) {
  const [email, setEmail] = useState(portal.email ?? "");
  const [link, setLink] = useState<string | null>(null);
  const invite = useMutation({
    mutationFn: () => post(`/care/patients/${patientId}/invite`, { email: email.trim() }),
    onSuccess: (data: Json) => {
      setLink(data.dev_link ?? null);
      onInvited(data);
    },
  });
  const state: string = portal.state;
  let body: ReactNode;
  if (state === "active" || state === "pending") {
    body = (
      <p className="text-sm text-ink-muted">
        {state === "active" ? "Portal account active" : "Account created, waiting for email verification"} ·{" "}
        <span className="break-all font-semibold text-ink">{portal.email}</span>
      </p>
    );
  } else {
    body = (
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          if (email.trim()) invite.mutate();
        }}
      >
        {/* Input and button share one row and one height; the hint sits below both, so it
            never pushes the button out of line. Stacks on phones. */}
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <TextField
            label="Patient's email"
            type="email"
            inputMode="email"
            autoComplete="off"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            hint={emailHint(email, setEmail)}
            className="min-w-0 flex-1"
          />
          <Button type="submit" variant="primary" busy={invite.isPending} className="h-11 w-full shrink-0 sm:w-auto">
            <Mail className="h-4 w-4" aria-hidden /> {state === "invited" ? "Send again" : "Invite to portal"}
          </Button>
        </div>
        <p className="mt-1.5 text-[13px] text-ink-subtle">
          {state === "invited"
            ? `Invitation sent, expires ${fmtDateTime(portal.expires_at)}. Sending again replaces it.`
            : "The invitation is bound to this record. The patient sees what you recorded once they join."}
        </p>
      </form>
    );
  }
  return (
    <Card title="Patient portal" action={<Badge tone={PORTAL_STATE[state]?.tone ?? "neutral"}>{PORTAL_STATE[state]?.label ?? state}</Badge>}>
      {body}
      <ErrorNote error={invite.error} className="mt-3" />
      {link && (
        <Alert tone="info" title="No email was sent (local run without a mail server)" className="mt-3">
          <div className="flex flex-wrap items-center gap-2">
            <code className="break-all text-[13px]">{link}</code>
            <CopyButton text={link} label="Copy link" />
          </div>
        </Alert>
      )}
    </Card>
  );
}

/** Read-only summary for staff who see the patient but do not manage their care. Conditions
 *  and medications pair up; requests grow with the patient's history and run full width. */
/** A patient's report of a refill (care audit F-05): not dispensing, and not counted in days
 * covered until a care manager confirms it. Shown on every patient a care manager owns, the
 * generated demo patients included. */
function ReportedFills({ fills }: { fills?: Json[] }) {
  const client = useQueryClient();
  const toast = useToast();
  const confirm = useMutation({
    mutationFn: (id: number) => post(`/care/fills/${id}/confirm`, {}),
    onSuccess: () => {
      void client.invalidateQueries();
      toast("Refill confirmed. Days covered are updated.");
    },
  });
  if (!fills?.length) return null;
  return (
    <>
      {fills.map((f) => (
        <div key={f.id} className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-warn-line bg-warn-soft px-2.5 py-1.5 text-[13px]">
          <Badge tone="warn">Patient-reported refill</Badge>
          <span className="text-ink">
            {fmtDate(f.fill_date)} · {f.days_supply}-day supply · not counted until you confirm it
          </span>
          <Button size="sm" variant="ghost" busy={confirm.isPending && confirm.variables === f.id} onClick={() => confirm.mutate(f.id)}>
            Confirm refill
          </Button>
        </div>
      ))}
      <ErrorNote error={confirm.error} />
    </>
  );
}

export function HealthSummary({ health, demo = false }: { health: Json; demo?: boolean }) {
  return (
    <section id="care" aria-labelledby="health-title" className="mb-6 scroll-mt-32 space-y-4">
      <h2 id="health-title" className={demo ? "text-lg font-semibold text-ink" : "sr-only"}>
        {demo ? "Care management" : "Health profile"}
      </h2>
      {demo && (
        <p className="-mt-2 text-[13px] text-ink-subtle">
          A generated demo patient: conditions and medications come from the demo history and are shown read-only. Refills the patient reports still wait for your confirmation.
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        <Card title={<span className="flex items-center gap-2"><HeartPulse className="h-4 w-4 text-ink-subtle" aria-hidden /> Conditions</span>}>
          <ConditionList items={health.conditions} staff />
        </Card>
        <Card title="Medications">
          {health.medications.length ? (
            <ul className="space-y-3">
              {health.medications.map((m: Json) => (
                <li key={m.therapy_id}>
                  <MedicationSummary m={m} staff />
                  <ReportedFills fills={m.reported_fills} />
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-ink-subtle">No medications recorded.</p>
          )}
        </Card>
      </div>
      <Card title="Requests">
        <RequestList items={health.requests} staff tiles closedLimit={2} />
      </Card>
    </section>
  );
}

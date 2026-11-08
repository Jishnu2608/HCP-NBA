import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, MessageSquareReply, Play, RotateCcw, Send, Settings2, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { ReactNode } from "react";
import { api, post, put } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { useToast } from "../toast";
import {
  Alert,
  Badge,
  Button,
  Card,
  DataTable,
  ErrorNote,
  ErrorState,
  LoadingRows,
  PageHeader,
  Segmented,
  cx,
  fmtDate,
  fmtDateTime,
  num,
  titleCase,
  TextField,
} from "../ui";
import type { Column } from "../ui";
import { P } from "../permissions";
import { InstitutionSettings } from "./InstitutionSettings";
import { Projections } from "./Projections";
import { SimulationCharts } from "./SimulationCharts";

const CONFIG_HELP: Record<string, string> = {
  mr_time_saved_minutes:
    "Minutes per unit of work, manual and with the platform, for the six activities of the MR time-saved estimate. Initial illustrative estimates; replace them with the customer's measured values.",
  pdc_window_days: "Rolling window, in days, for proportion of days covered.",
  pdc_threshold: "Days-covered level counted as adherent.",
  risk_weights: "Points each driver can add to the 0-100 adherence risk score.",
  risk_gap_days_cap: "Gap length, in days, at which the gap driver reaches full points.",
  risk_cutoffs: "Score at or above which a therapy is high or medium risk.",
  hcp_tiers: "Prescribing-volume percentile cut-offs for high and medium value.",
  frequency_caps: "Contact limits per target. A hard safeguard.",
  nba_due_soon_days: "How many days before run-out a proactive reminder may be raised.",
  nba_channel_cost: "Score points deducted for channels that use staff time.",
  nba_withheld_margin: "How much better a blocked option must score to be reported as held back.",
  nba_hcp_min_score: "Minimum score for an HCP touch. Below this, nothing is recommended.",
  nba_repeat_content_days: "Content sent within this many days is down-weighted.",
  checkin_reminders:
    "Missed check-in reminders: delay after the day ends, at most 2 attempts (the second only retries a failed email), at least 24 hours apart, never in quiet hours (patient local time). Email only with consent.",
  mlr_approval_valid_days:
    "Days an MLR approval lasts when neither the content nor its product sets its own (30 to 1095). Existing approvals keep their end dates.",
  // Every setting carries help (admin audit ADM-10); tests/test_admin_breakpoints.py checks
  // that each engine setting has an entry here.
  refill_lead_days: "Days before a supply runs out that a refill reminder is scheduled.",
  nba_schedule_ahead_days:
    "How many days ahead a contact held back only by the contact limits may be scheduled (0: defer instead).",
  aggregate_min_cohort:
    "Smallest group of consenting patients a de-identified figure may describe (never below 5). A privacy safeguard.",
  panel_adherence_target: "Share of an HCP's patients at the days-covered threshold below which adherence-support material is favoured.",
  persistence_gap_days: "A supply gap longer than this many days ends a course of therapy.",
  holdout: "Randomised share of synthetic patients who get no engine outreach, for comparison. Never real people.",
  auto_cycle: "Run a cycle once a day after this UTC hour.",
};

function ConfigRow({ name, entry }: { name: string; entry: Json }) {
  const client = useQueryClient();
  const toast = useToast();
  const [text, setText] = useState(JSON.stringify(entry.value));
  const save = useMutation({
    mutationFn: () => put(`/admin/config/${name}`, { value: JSON.parse(text) }),
    onSuccess: () => {
      toast(`${titleCase(name)} saved. It applies from the next cycle.`);
      void client.invalidateQueries({ queryKey: ["config"] });
    },
  });
  const changed = text !== JSON.stringify(entry.value);
  const isDefault = JSON.stringify(entry.value) === JSON.stringify(entry.default);
  let valid = true;
  try {
    JSON.parse(text);
  } catch {
    valid = false;
  }
  const inputId = `config-${name}`;
  return (
    <li className="grid gap-3 px-5 py-4 sm:px-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] lg:items-start lg:gap-6">
      <div className="min-w-0">
        <label htmlFor={inputId} className="text-sm font-semibold text-ink">
          {titleCase(name)}
        </label>
        <p className="mt-0.5 text-[13px] leading-5 text-ink-subtle">{CONFIG_HELP[name]}</p>
      </div>
      <div className="min-w-0">
        <input
          id={inputId}
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
          aria-invalid={!valid || undefined}
          className={cx(
            "block h-10 w-full rounded-lg border bg-surface px-3 font-mono text-[13px] text-ink shadow-card",
            "focus:border-primary focus:outline-none focus:ring-[3px] focus:ring-primary/20",
            valid ? "border-line-strong" : "border-bad",
          )}
        />
        {!valid && <p className="mt-1 text-[13px] text-bad">Not valid JSON.</p>}
        {!isDefault && (
          <p className="mt-1 break-all text-[13px] text-warn">Changed from default {JSON.stringify(entry.default)}</p>
        )}
        <ErrorNote error={save.error} className="mt-2" />
      </div>
      <div className="flex gap-2 lg:justify-end">
        <Button disabled={!changed || !valid} busy={save.isPending} onClick={() => save.mutate()}>
          Save
        </Button>
        {changed && (
          <Button variant="ghost" onClick={() => setText(JSON.stringify(entry.value))}>
            Undo
          </Button>
        )}
      </div>
    </li>
  );
}

function Operation({
  icon,
  title,
  children,
  actions,
  tone = "default",
}: {
  icon: ReactNode;
  title: string;
  children: ReactNode;
  actions: ReactNode;
  tone?: "default" | "danger";
}) {
  return (
    <section
      className={cx(
        "flex min-w-0 flex-col rounded-xl border bg-surface p-5 shadow-card sm:p-6",
        tone === "danger" ? "border-bad-line" : "border-line",
      )}
    >
      <span
        className={cx(
          "grid h-10 w-10 place-items-center rounded-[10px]",
          tone === "danger" ? "bg-bad-soft text-bad" : "bg-primary-soft text-primary-ink",
        )}
        aria-hidden
      >
        {icon}
      </span>
      <h2 className="mt-4 text-[15px] font-semibold text-ink">{title}</h2>
      <div className="mt-1.5 flex-1 text-sm leading-6 text-ink-muted">{children}</div>
      <div className="mt-5 flex flex-wrap gap-2">{actions}</div>
    </section>
  );
}

/** A finished operation's result as readable facts rather than raw JSON. */
function Result({ data }: { data: Json }) {
  const flat = Object.entries(data).filter(([, v]) => typeof v !== "object" || v === null);
  const nested = Object.entries(data).filter(([, v]) => typeof v === "object" && v !== null);
  return (
    <div>
      {flat.length > 0 && (
        <dl className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-3 lg:grid-cols-4">
          {flat.map(([k, v]) => (
            <div key={k} className="min-w-0">
              <dt className="truncate text-[13px] text-ink-subtle">{titleCase(k)}</dt>
              <dd className="tabular truncate text-sm font-semibold text-ink">{typeof v === "number" ? num(v, 2).replace(/\.00$/, "") : String(v)}</dd>
            </div>
          ))}
        </dl>
      )}
      {nested.length > 0 && (
        <details className="mt-4">
          <summary className="cursor-pointer text-[13px] font-semibold text-primary-ink">Full details</summary>
          <pre className="scroll-quiet mt-2 max-h-72 overflow-auto rounded-lg bg-subtle p-3 text-xs text-ink-muted">
            {JSON.stringify(Object.fromEntries(nested), null, 2)}
          </pre>
        </details>
      )}
    </div>
  );
}

/** Cycles, play-outs and bulk sends run in the background worker (POST answers 202 with a
 *  job). Wait for the job and return its result, which has the shape these endpoints used to
 *  return. */
// How many of the top ready recommendations "Send top N" approves and sends.
const BULK_LIMIT = 400;

async function runJob(path: string, body?: Json): Promise<Json> {
  const { job } = await post<Json>(path, body);
  const started = Date.now();
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const current = await api<Json>(`/admin/jobs/${job.id}`);
    if (current.status === "succeeded") return current.result;
    if (current.status === "failed" || current.status === "interrupted") {
      throw new Error(current.error ?? `The operation ${current.status}.`);
    }
    if (current.status === "queued" && Date.now() - started > 60_000) {
      throw new Error("Still queued: no worker has picked it up. Start one with `python -m app.worker`.");
    }
  }
}

function EngineOperations() {
  const client = useQueryClient();
  const toast = useToast();
  const { adopt, can } = useAuth();
  const config = useQuery({ queryKey: ["config"], queryFn: () => api("/admin/config") });
  const cycles = useQuery({ queryKey: ["cycles"], queryFn: () => api<Json[]>("/admin/cycles") });
  const [result, setResult] = useState<{ label: string; data: Json } | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  // Bulk send and play-out change data for good: each asks first (admin audit ADM-03, ADM-04).
  // The send confirmation shows what the job would take, read with the job's own query.
  const [sendPreview, setSendPreview] = useState<Json | null>(null);
  const [confirmPlay, setConfirmPlay] = useState(false);
  const preview = useMutation({
    mutationFn: () => api<Json>(`/admin/bulk-send/preview?limit=${BULK_LIMIT}`),
    onSuccess: (data) => setSendPreview(data),
  });
  const [phrase, setPhrase] = useState("");
  // Whether this server allows a demo rebuild at all (local demo, switched on explicitly), and
  // the phrase it requires. The server decides; this only explains it.
  const resetStatus = useQuery({ queryKey: ["reset-status"], queryFn: () => api<Json>("/admin/reset") });
  const resetAllowed = resetStatus.data?.allowed === true;
  const confirmation: string = resetStatus.data?.confirmation ?? "RESET DEMO DATA";
  const run = useMutation({
    mutationFn: (v: { fn: () => Promise<Json>; label: string }) => v.fn(),
    onSuccess: (data, v) => {
      // A reset ends every session; the server sets a new session cookie for this browser.
      const { user, ...shown } = data;
      if (user) adopt({ user });
      setResult({ label: v.label, data: shown });
      setConfirmReset(false);
      setPhrase("");
      toast(`${v.label}: done`);
      void client.invalidateQueries();
    },
  });
  const busy = run.isPending;
  const running = (label: string) => busy && run.variables?.label === label;

  const cycleColumns: Column<Json>[] = [
    {
      key: "cycle",
      header: "Cycle",
      primary: true,
      cell: (c) => (
        <span className="font-semibold text-ink">
          Cycle <span className="tabular">{c.id}</span>
        </span>
      ),
    },
    { key: "date", header: "Cycle date", cell: (c) => <span className="tabular">{fmtDate(c.as_of_date)}</span> },
    { key: "run", header: "Run at", cell: (c) => <span className="tabular text-ink-subtle">{fmtDateTime(c.started_ts)}</span> },
    { key: "pr", header: "Patient ready", align: "right", cell: (c) => <span className="tabular">{num(c.stats?.patient_ready ?? 0)}</span> },
    { key: "pb", header: "Patient blocked", align: "right", cell: (c) => <span className="tabular">{num(c.stats?.patient_blocked ?? 0)}</span> },
    { key: "hr", header: "HCP ready", align: "right", cell: (c) => <span className="tabular">{num(c.stats?.hcp_ready ?? 0)}</span> },
    {
      key: "held",
      header: "Held back",
      align: "right",
      cell: (c) => <span className="tabular">{num((c.stats?.patient_withheld ?? 0) + (c.stats?.hcp_withheld ?? 0))}</span>,
    },
    { key: "sup", header: "Superseded", align: "right", cell: (c) => <span className="tabular">{num(c.stats?.expired_superseded ?? 0)}</span> },
  ];

  return (
    <>
      {/* While an operation runs (a background job for cycles and play-outs): an indeterminate
          bar, only until it finishes. Transform only; removed when it ends. */}
      {busy && (
        <div role="progressbar" aria-label={`${run.variables?.label ?? "Operation"} running`} className="mb-4 h-1 overflow-hidden rounded-full bg-sunken">
          <div className="engine-progress h-full w-1/3 rounded-full bg-primary" />
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <Operation
          icon={<Play className="h-5 w-5" />}
          title="Run a cycle"
          actions={
            <>
              <Button variant="primary" busy={running("Cycle")} disabled={busy} onClick={() => run.mutate({ fn: () => runJob("/admin/cycle"), label: "Cycle" })}>
                <Play className="h-4 w-4" aria-hidden /> Run cycle now
              </Button>
              <Button busy={running("Bulk send") || preview.isPending} disabled={busy || Boolean(sendPreview)} onClick={() => preview.mutate()}>
                <Send className="h-4 w-4" aria-hidden /> Send top {BULK_LIMIT}
              </Button>
            </>
          }
        >
          Recalculates adherence and segments, then regenerates recommendations and drafts for today. Refills the simulated population made on its own since the last run are added first.
          <span className="mt-2 block text-[13px] text-ink-subtle">
            Send top {BULK_LIMIT} is a demo shortcut for patient recommendations: each message still passes the safeguard re-check and is
            audited. HCP outreach is sent only by the HCP&rsquo;s own representative.
          </span>
          <ErrorNote error={preview.error} className="mt-3" />
          {sendPreview && (
            <div className="mt-3 space-y-3 rounded-xl border border-warn-line bg-warn-soft/40 p-3">
              {sendPreview.count ? (
                <p className="text-[13px] font-medium text-ink">
                  Approve and send {num(sendPreview.count)} recommendation{sendPreview.count === 1 ? "" : "s"} now:{" "}
                  all to patients. Each is re-checked against the
                  safeguards and audited; anything delivered cannot be recalled (only a demo reset restores the data).
                </p>
              ) : (
                <p className="text-[13px] font-medium text-ink">Nothing is ready to send: no recommendation is waiting for review and due today.</p>
              )}
              <div className="flex flex-wrap gap-2">
                {sendPreview.count > 0 && (
                  <Button
                    variant="primary"
                    busy={running("Bulk send")}
                    disabled={busy}
                    onClick={() => {
                      run.mutate({ fn: () => runJob("/admin/bulk-send", { limit: BULK_LIMIT }), label: "Bulk send" });
                      setSendPreview(null);
                    }}
                  >
                    <Send className="h-4 w-4" aria-hidden /> Send {num(sendPreview.count)} now
                  </Button>
                )}
                <Button variant="ghost" disabled={busy} onClick={() => setSendPreview(null)}>
                  Cancel
                </Button>
              </div>
            </div>
          )}
        </Operation>

        <Operation
          icon={<MessageSquareReply className="h-5 w-5" />}
          title="Play out responses now"
          actions={
            confirmPlay ? (
              <>
                <Button
                  variant="primary"
                  busy={running("Play out")}
                  disabled={busy}
                  onClick={() => {
                    run.mutate({ fn: () => runJob("/admin/play-out"), label: "Play out" });
                    setConfirmPlay(false);
                  }}
                >
                  <MessageSquareReply className="h-4 w-4" aria-hidden /> Play out and retrain
                </Button>
                <Button variant="ghost" disabled={busy} onClick={() => setConfirmPlay(false)}>
                  Cancel
                </Button>
              </>
            ) : (
              <Button busy={running("Play out")} disabled={busy} onClick={() => setConfirmPlay(true)}>
                <MessageSquareReply className="h-4 w-4" aria-hidden /> Play out now
              </Button>
            )
          }
        >
          Simulated patients and HCPs respond now to what was sent to them; a persuaded patient refills on the day it
          happens. Models retrain and a fresh cycle runs. The date never moves: real people answer in their own inbox,
          and simulated refills follow real days.
          {confirmPlay && (
            <span className="mt-2 flex items-start gap-1.5 text-[13px] font-medium text-warn">
              <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden /> This records simulated responses and
              refills for everything sent, retrains the models and runs a new cycle that replaces today's
              recommendations. It cannot be undone; only a demo reset restores the data.
            </span>
          )}
        </Operation>

        <Operation
          tone="danger"
          icon={<RotateCcw className="h-5 w-5" />}
          title="Reset the demo"
          actions={
            confirmReset ? (
              <>
                <Button
                  variant="danger"
                  busy={running("Reset")}
                  disabled={busy || phrase !== confirmation}
                  onClick={() => run.mutate({ fn: () => post("/admin/reset", { confirm: phrase }), label: "Reset" })}
                >
                  Erase and rebuild
                </Button>
                <Button
                  variant="ghost"
                  disabled={busy}
                  onClick={() => {
                    setConfirmReset(false);
                    setPhrase("");
                  }}
                >
                  Cancel
                </Button>
              </>
            ) : (
              <Button variant="quiet-danger" disabled={busy || !resetAllowed} onClick={() => setConfirmReset(true)}>
                <RotateCcw className="h-4 w-4" aria-hidden /> Reset to seeded data
              </Button>
            )
          }
        >
          Rebuilds the synthetic dataset with history ending today. Registered accounts, real patients and HCPs, and their assignments are kept. A backup is taken first, and the audit, AI and job history is archived unchanged (Audit &gt; Archived history).
          {resetStatus.data && !resetAllowed && (
            <span className="mt-2 block text-[13px] text-ink-subtle">{resetStatus.data.reason}</span>
          )}
          {confirmReset && (
            <>
              <span className="mt-2 flex items-start gap-1.5 text-[13px] font-medium text-bad">
                <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden /> All recommendations, messages and
                outcomes since the start are replaced.
              </span>
              <TextField
                label={`Type ${confirmation} to confirm`}
                value={phrase}
                onChange={(e) => setPhrase(e.target.value)}
                autoComplete="off"
                className="mt-3"
              />
            </>
          )}
        </Operation>
      </div>

      {busy && (
        <Alert tone="info" className="mt-6" title="Working">
          <span className="text-info">This can take up to half a minute at full scale. Keep this page open.</span>
        </Alert>
      )}
      <ErrorNote error={run.error} className="mt-6" />
      {result && !busy && (
        <Card title={`Last operation: ${result.label}`} className="mt-6" action={<Badge tone="ok">Completed</Badge>}>
          <Result data={result.data} />
        </Card>
      )}

      {can(P.INSTITUTION_MANAGE) && <InstitutionSettings />}
      <Card
        flush
        className="mt-6"
        title={
          <span className="flex items-center gap-2">
            <Settings2 className="h-4 w-4 text-ink-subtle" aria-hidden /> Engine settings
          </span>
        }
        description="Every change is written to the audit log and takes effect at the next cycle. Values are JSON."
      >
        {config.isLoading ? (
          <div className="p-5">
            <LoadingRows rows={6} label="Loading settings" />
          </div>
        ) : config.error ? (
          <ErrorState error={config.error} retry={() => void config.refetch()} title="Settings could not be loaded" />
        ) : (
          <ul className="divide-y divide-line border-t border-line">
            {Object.entries(config.data as Record<string, Json>).map(([name, entry]) => (
              <ConfigRow key={`${name}-${JSON.stringify(entry.value)}`} name={name} entry={entry} />
            ))}
          </ul>
        )}
      </Card>

      <div className="mt-8">
        <SimulationCharts />
      </div>

      <Card
        flush
        className="mt-6"
        title={
          <span className="flex items-center gap-2">
            <History className="h-4 w-4 text-ink-subtle" aria-hidden /> Recent cycles
          </span>
        }
      >
        {cycles.isLoading ? (
          <div className="p-5">
            <LoadingRows rows={4} label="Loading cycles" />
          </div>
        ) : cycles.error ? (
          <ErrorState error={cycles.error} retry={() => void cycles.refetch()} title="Cycles could not be loaded" />
        ) : (
          <div className="border-t border-line">
            <DataTable caption="Recent cycles" columns={cycleColumns} rows={cycles.data ?? []} rowKey={(c) => c.id} />
          </div>
        )}
      </Card>
    </>
  );
}

/** The Engine area: today's operations, and forward projections on a synthetic sandbox (F10).
 * The tab is kept in the address (?tab=projections) so it can be linked and reloaded. */
export default function Admin() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "projections" ? "projections" : "operations";
  return (
    <>
      <PageHeader
        title="Engine"
        subtitle={
          tab === "projections"
            ? "Project the engine 30, 60 or 90 simulated days ahead on an isolated copy of the synthetic population, and compare scenarios before changing anything real."
            : "Run a recommendation cycle, let the simulated population respond to what was sent, or restore the seeded starting point. Everything runs on today's date."
        }
      />
      <div className="mb-5">
        <Segmented
          label="Engine area"
          value={tab}
          onChange={(v) => setParams(v === "projections" ? { tab: "projections" } : {}, { replace: true })}
          options={[
            { value: "operations", label: "Operations" },
            { value: "projections", label: "Projections" },
          ]}
        />
      </div>
      {tab === "projections" ? <Projections /> : <EngineOperations />}
    </>
  );
}

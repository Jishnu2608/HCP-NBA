// Engine > Projections (F10): an administrator explicitly runs a forward simulation on an isolated
// copy of the synthetic population and compares scenarios. Nothing here schedules a run, and the
// server checks engine:operate on every call. Results are aggregates on invented people: every
// result view carries the mandatory warning, and the seed band is the observed minimum–maximum,
// never a confidence interval.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Download, FlaskConical, Play, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api, post } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import {
  Alert,
  Badge,
  Button,
  Card,
  ErrorNote,
  LoadingRows,
  Segmented,
  Select,
  Switch,
  TextField,
  fmtDateTime,
  num,
} from "../ui";

const SCENARIO_COLORS = ["var(--scenario-1)", "var(--scenario-2)", "var(--scenario-3)", "var(--scenario-4)", "var(--scenario-5)"];
const STATUS: Record<string, { tone: "ok" | "warn" | "bad" | "info" | "neutral"; label: string }> = {
  queued: { tone: "info", label: "Queued" },
  running: { tone: "info", label: "Running" },
  succeeded: { tone: "ok", label: "Finished" },
  failed: { tone: "bad", label: "Failed" },
  interrupted: { tone: "warn", label: "Interrupted" },
  cancelled: { tone: "neutral", label: "Cancelled" },
};
const CLASS_LABEL: Record<string, string> = {
  observed: "Observed in the sandbox",
  simulated: "Simulated (assumption-driven)",
  derived: "Derived",
};

const duration = (s: number | null | undefined) => {
  if (s == null) return "—";
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
};
const fmt = (v: number | null | undefined) => (v == null ? "—" : Math.abs(v) < 10 && v % 1 !== 0 ? v.toFixed(3) : num(Math.round(v * 10) / 10));

type Scenario = { id: string; template: string; name: string; body: Json };

function defaultBody(template: string, o: Json): Json {
  const engine = o.engine ?? {};
  switch (template) {
    case "review_capacity":
      return { capacity: Object.fromEntries((o.capacity.roles as string[]).map((r) => [r, o.capacity.default])) };
    case "behaviour_sensitivity":
      return { behaviour: { ...o.behaviour.defaults } };
    case "contact_limits":
      return { engine: { frequency_caps: structuredClone(engine.frequency_caps?.current ?? {}) } };
    case "prioritisation":
      return { engine: { risk_cutoffs: structuredClone(engine.risk_cutoffs?.current ?? {}), nba_hcp_min_score: engine.nba_hcp_min_score?.current } };
    case "routing":
      return { routing: { remote_care: "off", blocked_countries: [] } };
    case "reminder_policy":
      return { engine: { checkin_reminders: structuredClone(engine.checkin_reminders?.current ?? {}) } };
    default:
      return {};
  }
}

/** A table whose horizontal scroll region is focusable and labelled, so it can be scrolled by
 * keyboard (axe: scrollable-region-focusable). Same look as the shared Table. */
function ScrollTable({ head, caption, children }: { head: string[]; caption: string; children: ReactNode }) {
  return (
    <div role="region" aria-label={caption} tabIndex={0} className="scroll-quiet overflow-x-auto rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary">
      <table className="w-full border-collapse text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-line">
            {head.map((h, i) => (
              <th key={i} scope="col" className="whitespace-nowrap px-3 py-2.5 text-[13px] font-medium text-ink-subtle">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">{children}</tbody>
      </table>
    </div>
  );
}

function LabeledSwitch({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex items-center gap-2 text-sm font-medium text-ink">
      <Switch label={label} checked={checked} onChange={onChange} />
      {label}
    </label>
  );
}

function NumberInput({ label, value, onChange, min, max, step = 1 }: { label: string; value: number; onChange: (v: number) => void; min?: number; max?: number; step?: number }) {
  return (
    <TextField label={label} type="number" min={min} max={max} step={step} value={Number.isFinite(value) ? String(value) : ""} onChange={(e) => onChange(Number(e.target.value))} />
  );
}

function ScenarioEditor({ s, o, onChange, onRemove }: { s: Scenario; o: Json; onChange: (s: Scenario) => void; onRemove: () => void }) {
  const set = (body: Json) => onChange({ ...s, body });
  const b = s.body;
  const t = (o.templates as Json[]).find((x) => x.key === s.template);
  return (
    <div className="rounded-lg border border-line p-4" data-scenario-editor>
      <div className="flex flex-wrap items-end gap-3">
        <TextField label="Scenario name" value={s.name} maxLength={80} onChange={(e) => onChange({ ...s, name: e.target.value })} className="min-w-56 flex-1" />
        <Badge tone="neutral">{t?.name}</Badge>
        <Button size="sm" variant="ghost" onClick={onRemove} aria-label={`Remove ${s.name}`}>
          <X className="h-4 w-4" aria-hidden /> Remove
        </Button>
      </div>
      <p className="mt-2 text-[13px] text-ink-subtle">{t?.description}</p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {s.template === "review_capacity" &&
          (o.capacity.roles as string[]).map((role) => (
            <NumberInput key={role} label={`Reviews per person per day (${role.replace("_", " ")})`} min={o.capacity.min} max={o.capacity.max} value={b.capacity[role]} onChange={(v) => set({ capacity: { ...b.capacity, [role]: v } })} />
          ))}
        {s.template === "behaviour_sensitivity" &&
          Object.entries(o.behaviour.bounds as Record<string, [number, number]>).map(([key, [lo, hi]]) => (
            <NumberInput
              key={key}
              label={key === "reminder_uplift" ? o.behaviour.uplift_label : `${key.replace(/_/g, " ")} (${lo}–${hi})`}
              min={lo}
              max={hi}
              step={0.05}
              value={b.behaviour[key]}
              onChange={(v) => set({ behaviour: { ...b.behaviour, [key]: v } })}
            />
          ))}
        {s.template === "contact_limits" &&
          Object.entries(b.engine.frequency_caps as Record<string, Json>).flatMap(([target, caps]) =>
            Object.entries(caps as Record<string, number>).map(([k, v]) => (
              <NumberInput
                key={`${target}-${k}`}
                label={`${target === "PATIENT" ? "Patients" : "HCPs"}: ${k.replace(/_/g, " ")}`}
                min={0}
                value={v}
                onChange={(n) => set({ engine: { frequency_caps: { ...b.engine.frequency_caps, [target]: { ...caps, [k]: n } } } })}
              />
            )),
          )}
        {s.template === "prioritisation" && (
          <>
            <NumberInput label="High risk from score" min={0} max={100} value={b.engine.risk_cutoffs.high} onChange={(v) => set({ engine: { ...b.engine, risk_cutoffs: { ...b.engine.risk_cutoffs, high: v } } })} />
            <NumberInput label="Medium risk from score" min={0} max={100} value={b.engine.risk_cutoffs.medium} onChange={(v) => set({ engine: { ...b.engine, risk_cutoffs: { ...b.engine.risk_cutoffs, medium: v } } })} />
            <NumberInput label="HCP minimum score" min={0} step={0.5} value={b.engine.nba_hcp_min_score} onChange={(v) => set({ engine: { ...b.engine, nba_hcp_min_score: v } })} />
          </>
        )}
        {s.template === "routing" && (
          <>
            <Select label="Remote care" value={b.routing.remote_care} onChange={(e) => set({ routing: { ...b.routing, remote_care: e.target.value } })}>
              <option value="as_configured">As each HCP configured it</option>
              <option value="off">Off: same-country HCPs only</option>
            </Select>
            <TextField
              label="Countries no HCP may serve remotely (codes, comma separated)"
              value={(b.routing.blocked_countries as string[]).join(", ")}
              onChange={(e) => set({ routing: { ...b.routing, blocked_countries: e.target.value.split(/[\s,]+/).map((c) => c.trim().toUpperCase()).filter(Boolean) } })}
            />
          </>
        )}
        {s.template === "reminder_policy" && (
          <>
            <LabeledSwitch label="Reminders on" checked={Boolean(b.engine.checkin_reminders.enabled)} onChange={(v: boolean) => set({ engine: { checkin_reminders: { ...b.engine.checkin_reminders, enabled: v } } })} />
            <NumberInput label="Delay after the missed day (hours)" min={0} value={b.engine.checkin_reminders.delay_hours} onChange={(v) => set({ engine: { checkin_reminders: { ...b.engine.checkin_reminders, delay_hours: v } } })} />
            <NumberInput label="Attempts (1 or 2)" min={1} max={2} value={b.engine.checkin_reminders.max_attempts} onChange={(v) => set({ engine: { checkin_reminders: { ...b.engine.checkin_reminders, max_attempts: v } } })} />
          </>
        )}
      </div>
    </div>
  );
}

function NewProjection({ o, active }: { o: Json; active: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const [horizon, setHorizon] = useState<string>(String(o.default_horizon));
  const [seedText, setSeedText] = useState((o.seeds.default as number[]).join(", "));
  const [list, setList] = useState<Scenario[]>(() => [{ id: "s1", template: "no_outreach", name: "No outreach", body: {} }]);
  const [ack, setAck] = useState(false);
  const seeds = seedText.split(/[\s,]+/).filter(Boolean).map(Number);
  const seedsOk = seeds.every((n) => Number.isInteger(n) && n >= 0) && seeds.length >= o.seeds.min && seeds.length <= o.seeds.max && new Set(seeds).size === seeds.length;
  const estimate = useQuery({
    queryKey: ["projection-estimate", horizon, seeds.length, list.length],
    queryFn: () => post<Json>("/simulations/estimate", { horizon_days: Number(horizon), seeds: Math.min(Math.max(seeds.length, o.seeds.min), o.seeds.max), scenario_count: list.length + 1 }),
  });
  useEffect(() => setAck(false), [horizon, seeds.length, list.length]);
  const start = useMutation({
    mutationFn: () =>
      post("/simulations", {
        horizon_days: Number(horizon),
        seeds,
        scenarios: list.map((s) => ({ template: s.template, name: s.name.trim(), ...s.body })),
        acknowledge_cost: ack,
      }),
    onSuccess: () => {
      toast("Projection queued. The background worker runs it.");
      void client.invalidateQueries({ queryKey: ["projections"] });
    },
  });
  const add = (template: string) => {
    const t = (o.templates as Json[]).find((x) => x.key === template);
    let name = t.name;
    for (let n = 2; list.some((s) => s.name === name); n++) name = `${t.name} ${n}`;
    setList([...list, { id: `s${Date.now()}`, template, name, body: defaultBody(template, o) }]);
  };
  const est: Json | undefined = estimate.data;
  const needsAck = Boolean(est?.high_cost);
  return (
    <Card title="New projection" dataAttr="new-projection">
      <div className="grid gap-4 lg:grid-cols-[auto_1fr]">
        <div>
          <p className="mb-1.5 text-sm font-medium text-ink">Horizon</p>
          <Segmented label="Horizon in days" value={horizon} onChange={setHorizon} options={(o.horizons as number[]).map((h) => ({ value: String(h), label: `${h} days` }))} />
        </div>
        <TextField
          label={`Seeds (${o.seeds.min} to ${o.seeds.max} different whole numbers)`}
          value={seedText}
          onChange={(e) => setSeedText(e.target.value)}
          error={seedsOk ? undefined : `Enter ${o.seeds.min} to ${o.seeds.max} different whole numbers.`}
        />
      </div>
      <div className="mt-5 space-y-3">
        <div className="rounded-lg bg-subtle p-3 text-sm">
          <span className="font-semibold text-ink">Baseline: current configuration.</span>{" "}
          <span className="text-ink-subtle">Today's settings; every eligible recommendation is approved and sent through the real checks. Always included.</span>
        </div>
        {list.map((s) => (
          <ScenarioEditor key={s.id} s={s} o={o} onChange={(n) => setList(list.map((x) => (x.id === s.id ? n : x)))} onRemove={() => setList(list.filter((x) => x.id !== s.id))} />
        ))}
        {list.length < o.max_alternatives && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-ink-subtle">Add a scenario:</span>
            {(o.templates as Json[]).map((t) => (
              <Button key={t.key} size="sm" variant="secondary" onClick={() => add(t.key)}>
                <Plus className="h-3.5 w-3.5" aria-hidden /> {t.name}
              </Button>
            ))}
          </div>
        )}
      </div>
      <div className="mt-5 rounded-lg border border-line p-4 text-sm" data-runtime-estimate>
        <p className="font-semibold text-ink">
          {list.length + 1} scenario{list.length ? "s" : ""} × {seeds.length} seeds × {horizon} days, {num(o.synthetic_patients)} synthetic patients
        </p>
        <p className="mt-1 text-ink-muted">
          Estimated runtime: <span className="font-semibold text-ink">{est ? duration(est.seconds) : "…"}</span> {est && <span className="text-ink-subtle">({est.basis_label})</span>}
        </p>
        {needsAck && (
          <label className="mt-3 flex items-start gap-2 text-ink">
            <input type="checkbox" className="mt-1" checked={ack} onChange={(e) => setAck(e.target.checked)} />
            <span>
              <AlertTriangle className="mr-1 inline h-4 w-4 text-warn" aria-hidden />
              This is larger than the default (30 days, 3 seeds, one alternative) and may take about {est ? duration(est.seconds) : "a while"}. While it runs, queued engine jobs on the same worker wait.
            </span>
          </label>
        )}
      </div>
      <ErrorNote error={start.error} className="mt-3" />
      {active && <p className="mt-3 text-sm text-ink-subtle">A projection is already queued or running. One runs at a time.</p>}
      <Button className="mt-4" variant="primary" disabled={!seedsOk || active || (needsAck && !ack) || list.some((s) => !s.name.trim())} busy={start.isPending} onClick={() => start.mutate()}>
        <Play className="h-4 w-4" aria-hidden /> Run projection
      </Button>
    </Card>
  );
}

/** The chart's drawing width follows its container, so text stays readable on a phone. */
function useWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(280, Math.round(entry.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}

function BandChart({ data, colors }: { data: Json; colors: string[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const [box, measured] = useWidth(640);
  const series: Json[] = data.scenarios ?? [];
  const days: number[] = series[0]?.points.map((p: Json) => p.day) ?? [];
  if (!days.length) return <p className="text-sm text-ink-subtle">No values for this metric.</p>;
  const values = series.flatMap((s) => s.points.flatMap((p: Json) => [p.min, p.max]));
  let lo = Math.min(...values, 0);
  let hi = Math.max(...values);
  if (lo === hi) hi = lo + 1;
  const pad = (hi - lo) * 0.08;
  hi += pad;
  if (lo < 0) lo -= pad;
  const W = measured, H = 220, L = 44, R = 12, T = 10, B = 26;
  const x = (d: number) => L + ((d - days[0]) / Math.max(1, days[days.length - 1] - days[0])) * (W - L - R);
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const ticks = [lo, lo + (hi - lo) / 2, hi];
  const line = (pts: Json[], key: string) => pts.map((p, i) => `${i ? "L" : "M"}${x(p.day).toFixed(1)},${y(p[key]).toFixed(1)}`).join(" ");
  const band = (pts: Json[]) => `${line(pts, "max")} ${[...pts].reverse().map((p) => `L${x(p.day).toFixed(1)},${y(p.min).toFixed(1)}`).join(" ")} Z`;
  return (
    <div className="relative" ref={box}>
      <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={`${data.label}: daily mean per scenario with the observed range across seeds`} onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke="var(--chart-grid)" />
            <text x={L - 6} y={y(t) + 4} textAnchor="end" fontSize="12" fill="var(--chart-text)">{fmt(t)}</text>
          </g>
        ))}
        {[days[0], days[Math.floor(days.length / 2)], days[days.length - 1]].map((d, i) => (
          <text key={d} x={x(d)} y={H - 6} textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"} fontSize="12" fill="var(--chart-text)">Day {d}</text>
        ))}
        {series.map((s, i) => (
          <path key={`b${s.scenario_id}`} d={band(s.points)} fill={colors[i]} opacity={0.14} />
        ))}
        {series.map((s, i) => (
          <path key={`l${s.scenario_id}`} d={line(s.points, "mean")} fill="none" stroke={colors[i]} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" strokeDasharray={s.is_baseline ? undefined : i % 2 ? "6 3" : undefined} />
        ))}
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} stroke="var(--chart-text)" strokeDasharray="2 3" />}
        {days.map((d) => (
          <rect key={d} x={x(d) - (W - L - R) / days.length / 2} y={T} width={(W - L - R) / days.length} height={H - T - B} fill="transparent" onMouseEnter={() => setHover(d)} />
        ))}
      </svg>
      {hover != null && (
        <div className="pointer-events-none absolute right-2 top-2 rounded-lg border border-line bg-surface px-3 py-2 text-[13px] shadow-sm" role="status">
          <p className="font-semibold text-ink">Day {hover}</p>
          {series.map((s, i) => {
            const p = s.points.find((q: Json) => q.day === hover);
            return (
              <p key={s.scenario_id} className="text-ink-muted">
                <span className="mr-1.5 inline-block h-2 w-2 rounded-full" style={{ background: colors[i] }} aria-hidden />
                {s.name}: <span className="tabular text-ink">{fmt(p?.mean)}</span> ({fmt(p?.min)}–{fmt(p?.max)})
              </p>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Results({ runId, onDeleted }: { runId: number; onDeleted: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const detail = useQuery({
    queryKey: ["projection", runId],
    queryFn: () => api<Json>(`/simulations/${runId}`),
    refetchInterval: (q) => (["queued", "running"].includes((q.state.data as Json)?.run?.status) ? 4000 : false),
  });
  const d: Json | undefined = detail.data;
  const metricsList: Json[] = d?.metrics ?? [];
  const [metric, setMetric] = useState("outreach_sends");
  const chosen = metricsList.some((m) => m.key === metric) ? metric : metricsList[0]?.key;
  const series = useQuery({
    queryKey: ["projection-series", runId, chosen],
    enabled: Boolean(chosen) && d?.run.status === "succeeded",
    queryFn: () => api<Json>(`/simulations/${runId}/series?metric=${encodeURIComponent(chosen)}`),
  });
  const [table, setTable] = useState(false);
  const [phrase, setPhrase] = useState("");
  const [confirming, setConfirming] = useState(false);
  const remove = useMutation({
    mutationFn: () => post(`/simulations/${runId}/delete`, { confirm: phrase }),
    onSuccess: () => {
      toast("Projection deleted. The deletion is recorded in the audit log.");
      void client.invalidateQueries({ queryKey: ["projections"] });
      onDeleted();
    },
  });
  const cancel = useMutation({
    mutationFn: () => post(`/simulations/${runId}/cancel`, {}),
    onSuccess: () => {
      toast("Cancellation requested. The projection stops before its next simulated day.");
      void client.invalidateQueries({ queryKey: ["projections"] });
      void client.invalidateQueries({ queryKey: ["projection", runId] });
    },
  });
  const keep = useMutation({
    mutationFn: () => post(`/simulations/${runId}/retention/keep`, {}),
    onSuccess: () => {
      toast("Kept. You will be reminded again in 30 days.");
      void client.invalidateQueries({ queryKey: ["projections"] });
      void client.invalidateQueries({ queryKey: ["projection", runId] });
      void client.invalidateQueries({ queryKey: ["attention"] });
    },
  });
  const again = useMutation({
    mutationFn: () => post(`/simulations/${runId}/rerun`, {}),
    onSuccess: () => {
      toast("A new projection with the same settings was queued.");
      void client.invalidateQueries({ queryKey: ["projections"] });
    },
  });
  if (detail.isLoading) return <LoadingRows rows={5} label="Loading projection" />;
  if (!d) return <ErrorNote error={detail.error} />;
  const scenarios: Json[] = d.scenarios;
  const info = metricsList.find((m) => m.key === chosen);
  const groups = ["observed", "simulated"].map((c) => ({ c, items: metricsList.filter((m) => m.classification === c) }));
  const expected = `DELETE PROJECTION ${runId}`;
  return (
    <div className="space-y-4" data-projection-results>
      <Alert tone="warn" title="Projection, not evidence">
        {d.warning}
      </Alert>
      {d.seed_warning && <p className="text-sm text-ink-muted" data-seed-warning>{d.seed_warning}</p>}
      <Card title={`Projection ${runId}`}>
        <dl className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
          {[
            ["Status", STATUS[d.run.status]?.label ?? d.run.status],
            ["Horizon", `${d.run.horizon_days} days from ${d.run.start_date ?? "—"}`],
            ["Seeds", (d.run.seeds as number[]).join(", ")],
            ["Runtime", `${duration(d.run.runtime_seconds)} (estimated ${duration(d.run.estimated_seconds)})`],
            ["Engine version", d.run.engine_version],
            ["Assumptions version", d.run.assumptions_version],
            ["Configuration version", d.run.config_version?.slice(0, 12) ?? "—"],
            ["Snapshot digest", d.run.snapshot_digest?.slice(0, 12) ?? "—"],
          ].map(([k, v]) => (
            <div key={k}>
              <dt className="text-[13px] text-ink-subtle">{k}</dt>
              <dd className="break-all font-medium text-ink">{v}</dd>
            </div>
          ))}
        </dl>
        <div className="mt-4 flex flex-wrap gap-2">
          {d.run.status === "succeeded" && (
            <a className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line px-3 text-sm font-medium text-ink hover:bg-subtle" href={`/api/simulations/${runId}/export.csv`} data-csv-export>
              <Download className="h-4 w-4" aria-hidden /> Export aggregates (CSV)
            </a>
          )}
          {["queued", "running"].includes(d.run.status) && (
            <Button size="sm" variant="secondary" busy={cancel.isPending} disabled={d.run.cancel_requested} onClick={() => cancel.mutate()}>
              <X className="h-4 w-4" aria-hidden /> {d.run.cancel_requested ? "Cancelling…" : "Cancel"}
            </Button>
          )}
          <Button size="sm" variant="secondary" busy={again.isPending} onClick={() => again.mutate()}>
            <RotateCcw className="h-4 w-4" aria-hidden /> Run again
          </Button>
          <Button size="sm" variant="quiet-danger" onClick={() => setConfirming(true)} disabled={["queued", "running"].includes(d.run.status)}>
            <Trash2 className="h-4 w-4" aria-hidden /> Delete
          </Button>
        </div>
        <ErrorNote error={again.error ?? remove.error ?? cancel.error ?? keep.error} className="mt-3" />
        {d.run.retention_due && (
          <Alert tone="info" className="mt-3" title="Retention reminder" data-retention-reminder>
            <p className="mb-2 text-sm">
              This projection is {d.run.retention_age_days} days old. Results are kept until you delete them; keep it if it is still needed, or delete it below.
            </p>
            <Button size="sm" variant="secondary" busy={keep.isPending} onClick={() => keep.mutate()}>
              Keep this projection
            </Button>
          </Alert>
        )}
        {confirming && (
          <Alert tone="warn" className="mt-3" title="Delete this projection?">
            <p className="mb-2 text-sm">Its scenarios, metrics and summaries are removed for good; the deletion is audited. Type {expected} to confirm.</p>
            <div className="flex flex-wrap items-end gap-2">
              <TextField label="Confirmation" value={phrase} onChange={(e) => setPhrase(e.target.value)} />
              <Button size="sm" variant="danger" disabled={phrase !== expected} busy={remove.isPending} onClick={() => remove.mutate()}>
                Delete projection
              </Button>
            </div>
          </Alert>
        )}
      </Card>
      {d.run.status === "succeeded" && (
        <Card title="Compare scenarios over time">
          <div className="flex flex-wrap items-end gap-3">
            <Select label="Metric" value={chosen} onChange={(e) => setMetric(e.target.value)} className="min-w-72">
              {groups.map((g) => (
                <optgroup key={g.c} label={CLASS_LABEL[g.c]}>
                  {g.items.map((m) => (
                    <option key={m.key} value={m.key}>{m.label}</option>
                  ))}
                </optgroup>
              ))}
            </Select>
            {info && <Badge tone={info.classification === "simulated" ? "warn" : "info"}>{CLASS_LABEL[info.classification]}</Badge>}
            <LabeledSwitch label="Table view" checked={table} onChange={setTable} />
          </div>
          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-muted" aria-label="Legend">
            {scenarios.map((s, i) => (
              <span key={s.id} className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-sm" style={{ background: SCENARIO_COLORS[i] }} aria-hidden />
                {s.name}
              </span>
            ))}
            <span>Shaded: {d.band_label}</span>
          </div>
          <div className="mt-2">
            {series.isLoading ? (
              <LoadingRows rows={3} label="Loading series" />
            ) : series.data && table ? (
              <ScrollTable head={["Day", ...scenarios.map((s) => `${s.name} (mean, min–max)`)]} caption={`${info?.label} by day`}>
                {(series.data.scenarios[0]?.points ?? []).map((p: Json, n: number) => (
                  <tr key={p.day}>
                    <td className="px-3 py-1.5 text-sm">{p.day}</td>
                    {series.data.scenarios.map((s: Json) => (
                      <td key={s.scenario_id} className="tabular px-3 py-1.5 text-right text-sm">
                        {fmt(s.points[n]?.mean)} ({fmt(s.points[n]?.min)}–{fmt(s.points[n]?.max)})
                      </td>
                    ))}
                  </tr>
                ))}
              </ScrollTable>
            ) : series.data ? (
              <BandChart data={series.data} colors={SCENARIO_COLORS} />
            ) : null}
          </div>
        </Card>
      )}
      {d.run.status === "succeeded" && <Comparison d={d} />}
      <Assumptions d={d} />
    </div>
  );
}

function Comparison({ d }: { d: Json }) {
  const scenarios: Json[] = d.scenarios;
  const labels: Record<string, Json> = Object.fromEntries((d.metrics as Json[]).map((m) => [m.key, m]));
  const alternatives = scenarios.filter((s) => !s.is_baseline);
  const base = scenarios.find((s) => s.is_baseline);
  const byMetric = (s: Json) => Object.fromEntries((s.summary as Json[]).map((x) => [x.metric, x]));
  const baseRows = base ? byMetric(base) : {};
  const keys = Object.keys(baseRows).filter((k) => !k.includes(":"));
  return (
    <Card title="End of horizon: baseline and differences" flush>
      <div>
        <ScrollTable head={["Metric", "Type", `${base?.name ?? "Baseline"} (mean, min–max)`, ...alternatives.map((a) => `${a.name}: difference`)]} caption="Scenario comparison at the end of the horizon">
          {keys.map((k) => (
            <tr key={k}>
              <td className="px-3 py-2 text-sm text-ink">{labels[k]?.label ?? k}</td>
              <td className="px-3 py-2 text-[13px] text-ink-subtle">{labels[k]?.classification === "simulated" ? "Simulated" : "Observed"}</td>
              <td className="tabular px-3 py-2 text-right text-sm">
                {fmt(baseRows[k].mean)} <span className="text-ink-subtle">({fmt(baseRows[k].observed_min)}–{fmt(baseRows[k].observed_max)})</span>
              </td>
              {alternatives.map((a) => {
                const x = byMetric(a)[k];
                return (
                  <td key={a.id} className="tabular px-3 py-2 text-right text-sm">
                    {x ? (x.no_clear_difference ? <span className="text-ink-subtle">{d.no_clear_difference_label}</span> : `${x.baseline_delta > 0 ? "+" : ""}${fmt(x.baseline_delta)}`) : "—"}
                  </td>
                );
              })}
            </tr>
          ))}
        </ScrollTable>
      </div>
      <p className="px-5 pb-4 pt-2 text-[13px] text-ink-subtle">
        Differences are against the baseline mean. "{d.no_clear_difference_label}" means the difference is no larger than the observed range across seeds.
      </p>
    </Card>
  );
}

function Assumptions({ d }: { d: Json }) {
  const a: Json = d.assumptions ?? {};
  const checkin: Json = a.checkin_model ?? {};
  return (
    <Card title="Assumptions" dataAttr="assumptions">
      <ul className="space-y-2 text-sm text-ink">
        <li><span className="font-medium">Behaviour model:</span> {a.behaviour_model}</li>
        <li>
          <span className="font-medium">Check-ins:</span> patient-level Beta({checkin.parameters?.join(", ")}) at mean {checkin.mean}, concentration {checkin.kappa}; {checkin.applies_to}. {checkin.note}
        </li>
        <li><span className="font-medium">{a.reminder_uplift?.label}:</span> default {a.reminder_uplift?.default}; any other value is a hypothesis, not measured evidence.</li>
        <li><span className="font-medium">Model:</span> {a.model_retraining}</li>
        <li><span className="font-medium">Review:</span> {a.review_policies?.mlr}.</li>
        <li><span className="font-medium">Random draws:</span> {a.common_random_numbers}.</li>
        <li><span className="font-medium">Clinical outcomes:</span> {a.clinical_outcomes}.</li>
      </ul>
      <div className="mt-4 space-y-2">
        {(d.scenarios as Json[]).map((s) => (
          <details key={s.id} className="rounded-lg border border-line p-3 text-sm">
            <summary className="cursor-pointer font-medium text-ink">{s.name}</summary>
            {s.staffing?.reviewers && (
              <p className="mt-2 text-ink-muted">
                Reviewers:{" "}
                {Object.entries(s.staffing.reviewers as Record<string, Json>)
                  .map(([role, r]) => `${role.replace("_", " ")} ${r.active_eligible} active${r.capacity_per_person != null ? ` × ${r.capacity_per_person}/day = ${r.daily_total}` : ""}`)
                  .join("; ")}
              </p>
            )}
            <pre tabIndex={0} aria-label={`Settings of ${s.name}`} className="mt-2 overflow-x-auto rounded bg-subtle p-2 text-[12px] text-ink">{JSON.stringify(s.overrides, null, 2)}</pre>
            {s.staffing?.behaviour_effect && <pre tabIndex={0} aria-label={`Behaviour effects of ${s.name}`} className="mt-2 overflow-x-auto rounded bg-subtle p-2 text-[12px] text-ink">{JSON.stringify(s.staffing.behaviour_effect, null, 2)}</pre>}
          </details>
        ))}
      </div>
    </Card>
  );
}

export function Projections() {
  const options = useQuery({ queryKey: ["projection-options"], queryFn: () => api<Json>("/simulations/options") });
  const runs = useQuery({
    queryKey: ["projections"],
    queryFn: () => api<Json>("/simulations"),
    refetchInterval: (q) => ((q.state.data as Json)?.active ? 4000 : false),
  });
  const items: Json[] = useMemo(() => runs.data?.items ?? [], [runs.data]);
  const [selected, setSelected] = useState<number | null>(null);
  const shown = useMemo(() => selected ?? items.find((r) => r.status === "succeeded")?.id ?? null, [selected, items]);
  if (options.isLoading || runs.isLoading) return <LoadingRows rows={6} label="Loading projections" />;
  if (!options.data) return <ErrorNote error={options.error ?? runs.error} />;
  return (
    <div className="space-y-6" data-projections>
      <p className="flex items-start gap-2 text-sm text-ink-muted">
        <FlaskConical className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
        A projection copies the synthetic population into an isolated sandbox and runs the real engine forward day by day. Nothing reaches the application's records, settings or anyone's inbox. It runs only when you start it.
      </p>
      <NewProjection o={options.data} active={Boolean(runs.data?.active)} />
      <Card title="Projections" flush>
        {items.length === 0 ? (
          <p className="p-5 text-sm text-ink-subtle">No projection yet.</p>
        ) : (
          <div>
            <ScrollTable head={["Run", "Requested by", "Created", "Horizon", "Scenarios", "Seeds", "Status", "Runtime", "Kept for", "Open"]} caption="Projections">
              {items.map((r) => (
                <tr key={r.id} className={r.id === shown ? "bg-subtle" : undefined}>
                  <td className="tabular px-3 py-2 text-sm font-semibold">{r.id}</td>
                  <td className="px-3 py-2 text-sm">{r.requested_by ?? "—"}</td>
                  <td className="px-3 py-2 text-sm">{fmtDateTime(r.created_at)}</td>
                  <td className="tabular px-3 py-2 text-sm">{r.horizon_days} d</td>
                  <td className="tabular px-3 py-2 text-sm">{r.scenario_count}</td>
                  <td className="tabular px-3 py-2 text-sm">{r.seeds.length}</td>
                  <td className="px-3 py-2 text-sm">
                    <Badge tone={STATUS[r.status]?.tone ?? "neutral"}>{STATUS[r.status]?.label ?? r.status}</Badge>
                    {["queued", "running"].includes(r.status) && r.progress && <span className="mt-1 block text-[12px] text-ink-subtle">{r.progress}</span>}
                    {r.status === "failed" && r.error && <span className="mt-1 block text-[12px] text-bad">{r.error}</span>}
                    {r.retention_due && <span className="mt-1 block text-[12px] text-info">Retention reminder</span>}
                  </td>
                  <td className="tabular px-3 py-2 text-sm">{r.runtime_seconds != null ? duration(r.runtime_seconds) : `≈ ${duration(r.estimated_seconds)}`}</td>
                  <td className="tabular px-3 py-2 text-sm">{r.retention_age_days} d</td>
                  <td className="px-3 py-2">
                    <Button size="sm" variant="ghost" onClick={() => setSelected(r.id)}>
                      View
                    </Button>
                  </td>
                </tr>
              ))}
            </ScrollTable>
          </div>
        )}
      </Card>
      {shown != null && <Results key={shown} runId={shown} onDeleted={() => setSelected(null)} />}
    </div>
  );
}

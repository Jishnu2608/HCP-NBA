// The simulation loop on the Engine page (2026-10-31): what each engine cycle produced, how the
// synthetic population's adherence moved, what each play-out did, and how far engine messages
// got (GET /api/insights/simulation). Synthetic world only: labelled as such, never an effect
// claim (Master_Build rule 28).
import { Activity, FlaskConical, Send, Users } from "lucide-react";
import type { Json } from "../api";
import { BarList, ChartPanel, ChartTable, SeriesLegend, StackedColumns, ToneKey, TrendLines, shortDate, useInsights } from "../charts";
import type { ChartTone, ColumnStack } from "../charts";
import { BentoGrid, SectionHeader } from "../layout";
import { num } from "../ui";

const pct = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);

function Key({ parts }: { parts: Array<{ key: string; label: string; tone: ChartTone }> }) {
  return (
    <div className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-muted">
      {parts.map((p) => (
        <span key={p.key} className="inline-flex items-center gap-1.5">
          <ToneKey tone={p.tone} />
          {p.label}
        </span>
      ))}
    </div>
  );
}

const CYCLE_PARTS: Array<{ key: string; label: string; tone: ChartTone }> = [
  { key: "ready", label: "Ready for review", tone: "brand" },
  { key: "held_back", label: "Held back (better option gated)", tone: "warn" },
  { key: "deferred", label: "Deferred by contact limits", tone: "neutral" },
  { key: "blocked", label: "Blocked by a safeguard", tone: "bad" },
];
const RISK_PARTS: Array<{ key: string; label: string; tone: ChartTone }> = [
  { key: "high", label: "High risk", tone: "bad" },
  { key: "medium", label: "Medium risk", tone: "warn" },
  { key: "low", label: "Low risk", tone: "ok" },
];
const PLAY_PARTS: Array<{ key: string; label: string; tone: ChartTone }> = [
  { key: "refilled", label: "Refilled after the message", tone: "ok" },
  { key: "responded", label: "Responded", tone: "brand" },
  { key: "no_response", label: "No response", tone: "neutral" },
];

function stacks(rows: Json[], parts: typeof CYCLE_PARTS, label: (r: Json) => string, pick: (r: Json, key: string) => number, extra?: (r: Json) => string[]): ColumnStack[] {
  return rows.map((r) => {
    const values = parts.map((p) => ({ ...p, value: pick(r, p.key) }));
    return {
      key: label(r) + (r.cycle_id ?? r.job_id),
      label: label(r),
      parts: values,
      tip: { title: label(r), lines: [...values.map((p) => `${p.label}: ${num(p.value)}`), ...(extra?.(r) ?? [])] },
    };
  });
}

export function SimulationCharts() {
  const q = useInsights("simulation");
  const d: Json | undefined = q.data;
  const cycles: Json[] = d?.cycles ?? [];
  const playOuts: Json[] = d?.play_outs ?? [];
  const funnel: Json = d?.funnel ?? {};
  // Several cycles can run on one day: each is named by its number as well as its date.
  const cycleLabel = (c: Json) => `#${c.cycle_id} · ${shortDate(c.as_of_date)}`;
  const withPdc = cycles.filter((c) => c.mean_pdc != null);
  // Cycles in run order on the x axis (several can share a date).
  const order = new Map(withPdc.map((c, i) => [c.cycle_id, i]));
  const adherence = withPdc.length
    ? [
        {
          key: "pdc",
          label: "Average days covered",
          tone: "brand" as ChartTone,
          points: withPdc.map((c) => ({
            t: order.get(c.cycle_id) ?? 0,
            value: Math.round(c.mean_pdc * 1000) / 10,
            tip: { title: `Cycle ${c.cycle_id}, ${shortDate(c.as_of_date)}`, lines: [`Average days covered: ${pct(c.mean_pdc)}`, `Adherent share: ${pct(c.adherent_share)}`] },
          })),
        },
      ]
    : [];
  const patients: Json = funnel.patients ?? { sent: 0, responded: 0, refilled: 0, waiting: 0 };
  const hcps: Json = funnel.hcps ?? { sent: 0, responded: 0, waiting: 0 };
  const sentAny = patients.sent + hcps.sent;
  const latest = playOuts[playOuts.length - 1];
  // A play-out ends with a new cycle: it is named after that cycle, like the cycle chart.
  const playLabel = (p: Json) => (p.cycle_id ? `Play-out · #${p.cycle_id}` : shortDate(p.finished_at));

  return (
    <>
      <SectionHeader
        title="Simulation"
        description="The simulated loop: what each engine cycle produced, how the synthetic population moved, and how simulated people answered. Synthetic data and the simulator's own assumptions, not evidence about real people."
      />
      <BentoGrid>
        <ChartPanel
          span="wide"
          icon={<Activity />}
          title="Cycle by cycle"
          question="What each engine run produced, and how much the safeguards and contact limits held back."
          query={q}
          empty={!cycles.length && "No finished cycle yet. Run one above."}
          table={
            <ChartTable
              caption="Recommendations per engine cycle"
              head={["Cycle", ...CYCLE_PARTS.map((p) => p.label)]}
              rows={cycles.map((c) => [cycleLabel(c), ...CYCLE_PARTS.map((p) => num(c[p.key]))])}
            />
          }
        >
          <Key parts={CYCLE_PARTS} />
          <StackedColumns label="Recommendations per engine cycle" columns={stacks(cycles, CYCLE_PARTS, cycleLabel, (r, k) => r[k] ?? 0)} />
        </ChartPanel>

        <ChartPanel
          span="narrow"
          icon={<Send />}
          title="Engine messages"
          question="How far messages the engine sent have got: answered, and for patients, followed by a refill."
          query={q}
          empty={!sentAny && "No engine message sent yet. Approve and send recommendations first."}
          table={
            <ChartTable
              caption="Engine messages by outcome"
              head={["Audience", "Sent", "Answered", "Refilled", "Waiting"]}
              rows={[
                ["Patients", num(patients.sent), num(patients.responded), num(patients.refilled), num(patients.waiting)],
                ["HCPs", num(hcps.sent), num(hcps.responded), "—", num(hcps.waiting)],
              ]}
            />
          }
        >
          <BarList
            max={Math.max(1, patients.sent, hcps.sent)}
            items={[
              { key: "ps", label: "Patients: sent", value: patients.sent, tone: "neutral", tip: { title: "Patients: sent", lines: [`${num(patients.waiting)} still waiting for an answer`] } },
              { key: "pr", label: "Patients: answered", value: patients.responded, tone: "brand", tip: { title: "Patients: answered" } },
              { key: "pf", label: "Patients: refilled", value: patients.refilled ?? 0, tone: "ok", tip: { title: "Patients: refilled after the message" } },
              { key: "hs", label: "HCPs: sent", value: hcps.sent, tone: "neutral", tip: { title: "HCPs: sent", lines: [`${num(hcps.waiting)} still waiting for an answer`] } },
              { key: "hr", label: "HCPs: answered", value: hcps.responded, tone: "brand", tip: { title: "HCPs: answered" } },
            ]}
          />
        </ChartPanel>

        <ChartPanel
          span="half"
          icon={<Users />}
          title="Population over cycles"
          question="Is the synthetic population getting more or less adherent as the loop runs, and how its risk mix shifts."
          query={q}
          empty={cycles.length < 2 && "Two or more finished cycles are needed to show a change."}
          table={
            <ChartTable
              caption="Population per engine cycle"
              head={["Cycle", "Average days covered", "High", "Medium", "Low"]}
              rows={cycles.map((c) => [cycleLabel(c), pct(c.mean_pdc), num(c.risk.high), num(c.risk.medium), num(c.risk.low)])}
            />
          }
        >
          {adherence.length > 0 && withPdc.length > 1 && (
            <>
              <SeriesLegend series={adherence} />
              <TrendLines
                label="Average days covered per cycle, percent"
                series={adherence}
                unit="%"
                bands={[{ low: 80, high: null, label: "Adherent (80% or more)" }]}
                from={0}
                to={withPdc.length - 1}
                xTicks={[withPdc[0], withPdc[withPdc.length - 1]].map((c) => ({ t: order.get(c.cycle_id) ?? 0, label: cycleLabel(c) }))}
                height={160}
              />
            </>
          )}
          <p className="mb-2 mt-4 text-[13px] font-semibold text-ink-muted">Patients by adherence risk</p>
          <Key parts={RISK_PARTS} />
          <StackedColumns label="Patients by adherence risk per cycle" height={120} columns={stacks(cycles, RISK_PARTS, cycleLabel, (r, k) => r.risk?.[k] ?? 0)} />
        </ChartPanel>

        <ChartPanel
          span="half"
          icon={<FlaskConical />}
          title="Play-out results"
          question="What happened each time the simulated people answered what was sent."
          query={q}
          empty={!playOuts.length && "No play-out yet. Send recommendations, then play out responses above."}
          note={latest ? `The same catch-up also recorded ${num(latest.self_refills)} refills the synthetic population made on its own.` : undefined}
          table={
            <ChartTable
              caption="Responses per play-out"
              head={["Play-out", ...PLAY_PARTS.map((p) => p.label), "Refills on their own"]}
              rows={playOuts.map((p) => [playLabel(p), ...PLAY_PARTS.map((x) => num(p[x.key])), num(p.self_refills)])}
            />
          }
        >
          <Key parts={PLAY_PARTS} />
          <StackedColumns
            label="Responses per play-out"
            columns={stacks(playOuts, PLAY_PARTS, playLabel, (r, k) => r[k] ?? 0, (r) => [`Refills on their own: ${num(r.self_refills)}`])}
          />
        </ChartPanel>
      </BentoGrid>
    </>
  );
}

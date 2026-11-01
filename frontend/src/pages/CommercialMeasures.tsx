/** Commercial measurement for the pharma domain and the MR time-saved estimate (BIZ-09,
 *  GET /api/insights/commercial). A representative sees their own work; an administrator every
 *  representative's. Every figure comes from recorded activity in the chosen range; the time
 *  saved is always an estimate, and MLR turnaround is shown apart from it. */
import { useQuery } from "@tanstack/react-query";
import { CalendarCheck, Clock3, ListChecks, Sparkles, Timer } from "lucide-react";
import { useState } from "react";
import { api, query } from "../api";
import type { Json } from "../api";
import { BarList } from "../charts";
import { SectionHeader } from "../layout";
import { Badge, Card, DataTable, ErrorState, KpiCard, KpiGrid, LoadingRows, TextField, fmtDate, num, plural } from "../ui";

const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 100)}%`);
/** A rate with its counts; below the minimum sample the server sends no rate. */
const rated = (m: Json) => (m.status === "too_few" ? "Too few to rate" : pct(m.rate));
// "3 of 12 deliveries", "0 of 1 delivery" (F-19).
const counts = (m: Json, one: string, many: string) => `${num(m.numerator)} of ${plural(m.denominator, one, many)}`;
const iso = (d: Date) => d.toISOString().slice(0, 10);

/** How each figure is calculated, in words (approved 2026-10-31): numerator, denominator,
 *  window, exclusions. Every rate needs at least 10 in its denominator. */
const DEFINITIONS: Array<[string, string]> = [
  [
    "Meeting conversion",
    "Deliveries in the range sent at least 30 days ago, and how many were followed by a meeting booked from them within 30 days that was not declined or cancelled. Each delivery counts once. Newer deliveries are shown as still in their window. Meetings booked without a delivery are reported as rep-initiated, not in this rate.",
  ],
  [
    "Request conversion",
    "HCP meeting requests created in the range that the representative resolved (answered or closed), and how many ended in a meeting that was not cancelled. Pending requests and requests the HCP withdrew are shown apart, not in the rate.",
  ],
  [
    "Engagement quality",
    "Portal deliveries in the range at least 14 days old, and how many got a positive answer (interested, a meeting, information or evidence) or a held meeting. A declined or cancelled meeting never raises it. The funnel shows every delivery, on every channel, at the furthest stage it reached.",
  ],
  [
    "Meeting completion",
    "Meetings booked in the range (from deliveries and rep-initiated) that were held, out of those whose time has passed: held, no-show, or no outcome logged. Declined and cancelled meetings are excluded; a rescheduled meeting counts once.",
  ],
  [
    "Follow-up closure",
    "Follow-ups due in the range that are done, out of those due; cancelled follow-ups are excluded. On time: done by the due date.",
  ],
];

const MAX_RANGE_DAYS = 366;

/** Why a date range cannot be shown, or null: both dates, From not after To, at most 366 days. */
export function rangeProblem(since: string, until: string): string | null {
  if (!since || !until) return "Choose both dates.";
  const from = new Date(`${since}T00:00:00Z`).getTime();
  const to = new Date(`${until}T00:00:00Z`).getTime();
  if (Number.isNaN(from) || Number.isNaN(to)) return "Enter valid dates.";
  if (from > to) return "The From date must be on or before the To date.";
  if ((to - from) / 864e5 > MAX_RANGE_DAYS - 1) return `The range may cover at most ${MAX_RANGE_DAYS} days.`;
  return null;
}

export function CommercialMeasures() {
  const today = new Date();
  // 90 days: meeting conversion needs deliveries at least 30 days old.
  const [since, setSince] = useState(iso(new Date(today.getTime() - 89 * 864e5)));
  const [until, setUntil] = useState(iso(today));
  // Checked here first (F-16): a range is asked of the server only once it is valid, so editing
  // one date never sends an inverted or over-long range in between.
  const rangeError = rangeProblem(since, until);
  const q = useQuery({
    queryKey: ["insights", "commercial", since, until],
    queryFn: () => api<Json>(`/insights/commercial${query({ since, until })}`),
    enabled: !rangeError,
    placeholderData: (previous) => previous,
  });
  const d: Json | undefined = q.data;
  const e = d?.engagement;
  const t = d?.time_saved;
  return (
    <>
      <SectionHeader
        title="Engagement and time saved"
        description={d?.scope === "all" ? "Every representative's recorded work in the range." : "Your recorded work in the range."}
      />
      <div className="mb-4 flex flex-wrap gap-3">
        <TextField label="From" type="date" value={since} max={until} onChange={(ev) => setSince(ev.target.value)} />
        <TextField label="To" type="date" value={until} min={since} onChange={(ev) => setUntil(ev.target.value)} />
      </div>
      {rangeError && (
        <p role="alert" className="-mt-2 mb-4 text-sm text-bad">
          {rangeError} The figures below are for the last valid range.
        </p>
      )}
      {q.error ? (
        <ErrorState error={q.error} retry={() => void q.refetch()} title="The measures could not be loaded" />
      ) : q.isLoading || !q.data ? (
        <LoadingRows rows={4} />
      ) : (
        <>
          <KpiGrid>
            <KpiCard
              label="Meeting conversion"
              value={rated(e.meeting_conversion)}
              hint={`${counts(e.meeting_conversion, "delivery", "deliveries")} · ${num(e.meeting_conversion.in_window)} still in their 30-day window`}
              icon={<CalendarCheck className="h-4 w-4" aria-hidden />}
            />
            <KpiCard
              label="Request conversion"
              value={rated(e.request_conversion)}
              hint={`${counts(e.request_conversion, "resolved request", "resolved requests")} · ${num(e.request_conversion.pending)} pending, ${num(e.request_conversion.withdrawn)} withdrawn`}
              icon={<CalendarCheck className="h-4 w-4" aria-hidden />}
            />
            <KpiCard
              label="Engagement quality"
              value={rated(e.quality)}
              hint={`${counts(e.quality, "portal delivery, 14+ days old", "portal deliveries, 14+ days old")}`}
              icon={<Sparkles className="h-4 w-4" aria-hidden />}
            />
            <KpiCard
              label="Meeting completion"
              value={rated(e.meetings.completion)}
              hint={counts(e.meetings.completion, "meeting due", "meetings due")}
              icon={<ListChecks className="h-4 w-4" aria-hidden />}
            />
            <KpiCard
              label="Follow-up closure"
              value={rated(e.follow_ups.closure)}
              hint={`${counts(e.follow_ups.closure, "follow-up due", "follow-ups due")} · on time: ${rated(e.follow_ups.on_time)}`}
              icon={<Clock3 className="h-4 w-4" aria-hidden />}
            />
          </KpiGrid>
          <p className="mt-2 text-xs text-ink-subtle">Rates need at least {e.min_denominator} in their denominator; below that they show "Too few to rate".</p>
          <div className="mt-4 grid gap-4 lg:grid-cols-2">
            <Card
              title="Meetings booked in the range"
              description={`${plural(e.meetings.scheduled, "meeting")}: ${num(e.meetings.linked)} from deliveries, ${num(e.meetings.rep_initiated)} rep-initiated. Each in one state.`}
            >
              <BarList items={e.meetings.states.map((s: Json) => ({ key: s.key, label: s.label, value: s.value, tip: { title: s.label, lines: [plural(s.value, "meeting")] } }))} />
            </Card>
            <Card
              title="Engagement funnel"
              description={`${plural(e.quality.deliveries, "delivery", "deliveries")} on every channel, each at its furthest stage. ${num(e.quality.cancelled_or_declined_meetings)} had a meeting declined or cancelled, which does not count as progress.`}
            >
              <BarList items={e.quality.stages.map((s: Json) => ({ key: s.key, label: s.label, value: s.value, tip: { title: s.label, lines: [plural(s.value, "delivery", "deliveries")] } }))} />
            </Card>
          </div>

          <Card
            className="mt-4"
            title={
              <span className="inline-flex items-center gap-2">
                <Timer className="h-4 w-4" aria-hidden /> Estimated time saved <Badge tone="warn">Estimate</Badge>
                {t.synthetic && <Badge>Synthetic activity</Badge>}
              </span>
            }
            description={t.note}
          >
            <DataTable
              columns={[
                { key: "a", header: "Activity", primary: true, cell: (r: Json) => <span>{r.label}<span className="block text-xs text-ink-subtle">{r.unit}</span></span> },
                {
                  key: "m",
                  header: "Minutes: manual / with platform",
                  cell: (r: Json) => (
                    <span className="tabular">
                      {r.manual_minutes} / {r.platform_minutes}
                      {(r.sources.manual === "customer_measured" || r.sources.platform === "customer_measured") && (
                        <Badge className="ml-2" tone="info">
                          Customer-measured
                        </Badge>
                      )}
                    </span>
                  ),
                },
                { key: "v", header: "Volume", align: "right", cell: (r: Json) => <span className="tabular">{num(r.volume)}</span> },
                { key: "s", header: "Estimated hours saved", align: "right", cell: (r: Json) => <span className="tabular">{r.saved_hours}</span> },
              ]}
              rows={t.activities}
              rowKey={(r) => r.key}
              caption="Estimated time saved by activity"
            />
            <p className="mt-3 text-sm font-semibold text-ink">
              Estimated total: {t.total_hours} hours ({fmtDate(d!.since)} to {fmtDate(d!.until)})
            </p>
            <p className="mt-1 text-xs text-ink-subtle">
              {t.values_customer_measured} of {t.values_total} minute values are customer-measured; the rest are the initial illustrative estimates.
              Each record counts in one activity only. Values are set in Engine settings (mr_time_saved_minutes).
            </p>
          </Card>

          <Card className="mt-4" title="MLR turnaround" description={`${d!.mlr_turnaround.label}. Shown apart: never added to time saved.`}>
            <p className="text-sm text-ink">
              {d!.mlr_turnaround.decided} versions decided in the range
              {d!.mlr_turnaround.summary?.median != null && `, typically ${plural(d!.mlr_turnaround.summary.median, "day")} from submission to decision`}.
            </p>
          </Card>

          <details className="mt-4 text-[13px] text-ink-muted">
            <summary className="cursor-pointer font-medium">How these figures are calculated</summary>
            <dl className="mt-2 space-y-2">
              {DEFINITIONS.map(([term, text]) => (
                <div key={term}>
                  <dt className="font-semibold text-ink">{term}</dt>
                  <dd>{text}</dd>
                </div>
              ))}
            </dl>
          </details>
        </>
      )}
    </>
  );
}

// Shared pieces for AI-assisted results (backend: app/ai).
//
// Display only. What a person may read, whether a model runs and whether its wording may be
// shown are decided on the server; nothing here grants or hides access. These components keep
// three things visibly apart: facts from the record, AI-generated wording that a person must
// review, and original notes, which are shown word for word under one fixed label and never
// mixed into generated text.

import { Bot, FileText, Loader2, Quote, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import type { Json } from "./api";
import { Alert, Badge, Button, cx, fmtDate, fmtDateTime } from "./ui";

export const UNTRUSTED_NOTE_LABEL = "Untrusted; review for clinical content.";

/** The product name of the AI experience. Readers see this name only; the underlying provider
 *  and model are technical details shown on the administrator's AI diagnostics page. */
export const AI_BRAND = "Medevra Insights";

export type Statement = { text: string; citations: string[]; origin: "record" | "template" | "model" };
export type Source = { id: string; label: string; text: string; recorded_at: string | null; model_visible: boolean };
export type ReaderNote = { label: string; text: string; source: string; source_id: string; recorded_at: string | null };
export type Generation = {
  id: number;
  status: "queued" | "running" | "completed" | "fallback" | "failed";
  mode: string;
  failure: string | null;
  gate_reasons: string[];
  provider: string | null;
  model: string | null;
  operation_version: string;
  prompt_version: string;
  requested_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  stale: boolean;
  outdated: boolean;
  shown: boolean;
  active: boolean;
};

/** Why the template stands, in words a care manager can act on. Codes come from the server. */
export const FAILURE_TEXT: Record<string, string> = {
  provider_disabled: `${AI_BRAND} is switched off on this server. Showing the standard summary.`,
  provider_unavailable: `The ${AI_BRAND} service is unavailable. Showing the standard summary.`,
  data_policy: `A data-protection check stopped the request before it reached ${AI_BRAND}. Showing the standard summary.`,
  schema_invalid: `${AI_BRAND} wording could not be verified. Showing the standard summary.`,
  gate_rejected: `${AI_BRAND} wording could not be verified. Showing the standard summary.`,
  context_incomplete: `Part of the record could not be read in full, so ${AI_BRAND} was not used. Showing the standard summary.`,
  context_unavailable: `Part of the record could not be read, so ${AI_BRAND} was not used. Showing the standard summary.`,
  nothing_to_word: `There is nothing here yet for ${AI_BRAND} to summarise. Showing the standard summary.`,
  access_lost: "Your access to this record changed before the request ran.",
  interrupted: "The request stopped before it finished. Showing the standard summary.",
  internal: "The request could not be completed. Showing the standard summary.",
};

/** One short label per check that can reject model wording. */
export const CHECK_TEXT: Record<string, string> = {
  schema: "answer format",
  invalid_citation: "citation of an unknown source",
  miscited: "fact not in the cited source",
  fabricated_date: "date not in the record",
  fabricated_number: "number not in the record",
  fabricated_id: "identifier not in the record",
  fabricated_drug: "medicine not in the record",
  fabricated_condition: "condition not in the record",
  fabricated_recommendation: "recommendation not in the record",
  "clinical_claim:dosing": "dosing wording",
  "clinical_claim:dosing_advice": "medication advice",
  "clinical_claim:clinical": "clinical claim",
  unsafe_medication: "medication or symptom wording",
  consent_claim: "statement about consent",
  action_claim: "claim that something was done",
  "leak:contact": "contact details",
  "leak:link": "link",
  "leak:identifier": "name or identifier",
  "leak:free_text": "text copied from a note",
  too_long: "length",
  derived_number: "figure the record does not state",
  reordered_queue: "queue order changed",
  uncited_counts: "counts not cited",
  uncited_decision: "recommendation not cited",
  miscited_code: "code without its record",
  recommendation_change: "suggestion to change the recommendation",
  commercial_claim: "commercial data",
  contact_window_violation: "contact before the window allows",
  inferred_misconduct: "inference of misconduct",
  invented_cause: "cause not in the record",
  unchecked_field: "unchecked output",
  unsupported_outcome: "outcome the cited record does not state",
  unsupported_interpretation: "interpretation the record does not state",
  unsupported_priority: "priority the record does not state",
  rule_as_elapsed: "rule described as elapsed time",
  ambiguous_scope: "figure without its step",
  implied_expectation: "absence described as a gap",
  raw_code: "internal code",
  "leak:evidence_id": "source reference in the text",
  "leak:model_identity": "text about the AI itself",
  "leak:secret": "credential-like text",
  "leak:personal": "personal identifier",
  "leak:instructions": "repeated instructions",
  injection_echo: "instruction-like text",
  markup: "markup in the text",
  fabricated_status: "status not in the record",
  "contradiction:status": "status that contradicts the record",
  fabricated_code: "code not in the record",
  unverifiable_absence: "unverifiable absence claim",
  uncited_group_claim: "statement about options it does not cite",
};

/** The generation's state, as one badge and one sentence. */
export function GenerationStatus({ generation, mode }: { generation: Generation | null; mode: string }) {
  if (!generation) {
    return (
      <p className="text-sm text-ink-subtle">
        {mode === "template"
          ? `${AI_BRAND} wording is switched off here; the standard summary is shown.`
          : `Standard summary shown. ${AI_BRAND} wording has not been requested yet.`}
      </p>
    );
  }
  const g = generation;
  if (g.active) {
    return (
      <div className="flex items-center gap-2 text-sm text-ink-muted" role="status" aria-live="polite">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        {g.status === "queued"
          ? `${AI_BRAND} is queued… The standard summary stays available meanwhile.`
          : `${AI_BRAND} is preparing your summary… The standard summary stays available meanwhile.`}
      </div>
    );
  }
  let badge: ReactNode;
  let text: string;
  if (g.status === "completed" && g.shown) {
    badge = <Badge tone="info" icon={<Bot className="h-3.5 w-3.5" aria-hidden />}>Generated with {AI_BRAND}</Badge>;
    text = "Every check passed. Review the wording against the sources before acting.";
  } else if (g.status === "completed") {
    badge = <Badge tone="neutral">Standard summary shown</Badge>;
    text = g.stale
      ? `This summary is based on the latest available records. The earlier ${AI_BRAND} wording was written before the record changed, so it is not shown.`
      : g.outdated
        ? `The earlier ${AI_BRAND} wording came from a previous version of this summary, so it is not shown.`
        : `Evaluation mode: ${AI_BRAND} wording is checked and recorded but not shown.`;
  } else if (g.status === "fallback") {
    badge = <Badge tone="warn">Standard summary shown</Badge>;
    text = FAILURE_TEXT[g.failure ?? ""] ?? "Showing the standard summary.";
  } else {
    badge = <Badge tone="bad">Not completed</Badge>;
    text = FAILURE_TEXT[g.failure ?? ""] ?? "The request could not be completed.";
  }
  const checks = g.gate_reasons.filter((r) => r !== "schema" || g.failure === "schema_invalid");
  return (
    <div className="space-y-1.5 text-sm" role="status">
      <div className="flex flex-wrap items-center gap-2">
        {badge}
        <span className="text-ink-muted">{text}</span>
      </div>
      {g.failure === "gate_rejected" && checks.length > 0 && (
        <p className="text-[13px] text-ink-subtle">
          Checks not passed: {checks.map((c) => CHECK_TEXT[c] ?? "other check").join(", ")}.
        </p>
      )}
    </div>
  );
}

/** Where a statement came from. AI wording is never styled like a recorded fact. */
export function OriginBadge({ origin }: { origin: Statement["origin"] }) {
  if (origin === "model") {
    return (
      <Badge tone="info" icon={<Bot className="h-3.5 w-3.5" aria-hidden />}>
        {AI_BRAND} · review
      </Badge>
    );
  }
  return (
    <Badge tone="neutral" icon={<FileText className="h-3.5 w-3.5" aria-hidden />}>
      {origin === "template" ? "Standard summary" : "From the record"}
    </Badge>
  );
}

/** Cited sources as small references; each shows the server-written fact on hover or focus. */
export function SourceChips({ ids, sources }: { ids: string[]; sources: Record<string, Source> }) {
  if (!ids.length) return null;
  // Two refill records cited together read "Refill record 1" and "Refill record 2".
  const labels = ids.map((id) => sources[id]?.label ?? id);
  const repeated = (label: string) => labels.filter((l) => l === label).length > 1;
  return (
    <span className="flex flex-wrap gap-1.5" aria-label="Sources">
      {ids.map((id) => {
        const s = sources[id];
        const label = s ? (repeated(s.label) ? `${s.label} ${id.split(":").pop()}` : s.label) : id;
        return (
          <span
            key={id}
            tabIndex={0}
            title={s ? s.text : "Unknown source"}
            className="rounded border border-line bg-sunken px-1.5 py-0.5 text-[12px] leading-5 text-ink-muted"
          >
            {label}
          </span>
        );
      })}
    </span>
  );
}

export function StatementBlock({
  label,
  statement,
  sources,
}: {
  label: string;
  statement: Statement;
  sources: Record<string, Source>;
}) {
  const generated = statement.origin === "model";
  return (
    <div
      className={cx(
        "space-y-2 rounded-lg border px-4 py-3",
        generated ? "border-info-line bg-info-soft/40 border-dashed" : "border-line",
      )}
      data-origin={statement.origin}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">{label}</span>
        <OriginBadge origin={statement.origin} />
      </div>
      <p className="text-sm leading-6 text-ink">{statement.text}</p>
      <SourceChips ids={statement.citations} sources={sources} />
    </div>
  );
}

/** Original notes for an authorised reader: verbatim, labelled, apart from generated text. */
export function UntrustedNotes({ notes }: { notes: ReaderNote[] }) {
  if (!notes.length) return <p className="text-sm text-ink-subtle">No notes on record.</p>;
  return (
    <ul className="space-y-2.5" aria-label="Original notes">
      {notes.map((n) => (
        <li key={`${n.source}:${n.source_id}`} className="rounded-lg border border-warn-line bg-warn-soft/30 px-4 py-3">
          <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
            <Badge tone="warn" icon={<Quote className="h-3.5 w-3.5" aria-hidden />}>
              {n.label}
            </Badge>
            <span className="text-[12px] text-ink-subtle">
              {noteSource(n.source)}
              {n.recorded_at ? ` · ${fmtDate(n.recorded_at)}` : ""}
            </span>
          </div>
          {/* Plain text: React escapes it, so a note can never become markup or a link. */}
          <p className="whitespace-pre-wrap break-words text-sm leading-6 text-ink">{n.text}</p>
        </li>
      ))}
    </ul>
  );
}

function noteSource(source: string) {
  if (source.endsWith("health.notes")) return "Care note";
  if (source.endsWith("outcome_reason")) return "Outreach reason";
  return "Outreach note";
}

/** Versions and timing, for people who want to know what produced the wording. Readers see the
 *  product name; the provider and model identifier are on the administrator's AI diagnostics. */
export function GenerationMeta({ generation }: { generation: Generation | null }) {
  if (!generation || generation.active) return null;
  const g = generation;
  const rows: Array<[string, ReactNode]> = [
    ["Generated by", g.model ? `${AI_BRAND} (runs locally)` : "Not generated"],
    ["Brief version", `${g.operation_version} · prompt v${g.prompt_version}`],
    ["Requested", fmtDateTime(g.requested_at)],
    ["Finished", g.finished_at ? fmtDateTime(g.finished_at) : "—"],
    ["Took", g.duration_ms !== null ? `${(g.duration_ms / 1000).toFixed(1)} s` : "—"],
  ];
  return (
    <details className="text-[13px] text-ink-subtle">
      <summary className="cursor-pointer select-none">Generation details</summary>
      <dl className="mt-2 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt>{k}</dt>
            <dd className="text-ink-muted">{v}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

export function ReviewNotice() {
  return (
    <Alert tone="info" icon={<Bot className="h-5 w-5" aria-hidden />} title={`${AI_BRAND} wording needs your review`}>
      Prototype on synthetic data. This wording was written by {AI_BRAND}, which runs locally on this server, and
      passed the server's checks against the cited sources; it can still be worded imperfectly. The key points come
      from the record.
    </Alert>
  );
}

export function GenerateButton({
  active,
  busy,
  hasResult,
  onClick,
}: {
  active: boolean;
  busy: boolean;
  hasResult: boolean;
  onClick: () => void;
}) {
  return (
    <Button size="sm" variant="secondary" busy={busy || active} onClick={onClick}>
      {!busy && !active && <RefreshCw className="h-4 w-4" aria-hidden />}
      {hasResult ? "Generate again" : `Generate with ${AI_BRAND}`}
    </Button>
  );
}

export function sourcesById(list: Json[] | undefined): Record<string, Source> {
  return Object.fromEntries((list ?? []).map((s: Source) => [s.id, s]));
}

import { Steps } from "../charts";
import { useJurisdictions } from "../legal";
import { ContentFiles } from "./ContentFiles";
import type { Step } from "../charts";
import { DUR, Morph, changedSinceSeen, gsap, reducedMotion, useChangeHighlight, useGSAP } from "../motion";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  FilePen,
  GitBranch,
  MessageSquare,
  Plus,
  Send,
  ShieldAlert,
  Trash2,
  Undo2,
  XCircle,
} from "lucide-react";
import { useEffect, useState, useRef } from "react";
import type { ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, patch, post, put } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { P } from "../permissions";
import { useToast } from "../toast";
import {
  Alert,
  Badge,
  Button,
  Card,
  ChannelIcon,
  EmptyState,
  ErrorNote,
  ErrorState,
  KpiGrid,
  Loading,
  MlrBadge,
  PageHeader,
  Stat,
  TextArea,
  TextField,
  Timeline,
  TimelineItem,
  channelName,
  cx,
  fmtDate,
  fmtDateTime,
  num,
  titleCase,
  TemplateText,
  hasFields,
  plural,
} from "../ui";

const DECISION: Record<string, { label: string; tone: "ok" | "warn" | "bad" | "neutral" | "brand" }> = {
  approve: { label: "Approved", tone: "ok" },
  request_changes: { label: "Changes requested", tone: "warn" },
  reject: { label: "Rejected", tone: "bad" },
  withdraw: { label: "Withdrawn", tone: "bad" },
  request_revision: { label: "Revision requested", tone: "warn" },
  confirm_minor: { label: "Minor revision confirmed", tone: "ok" },
};
// Field names a revision can change, in words (BIZ-12).
const FIELD_WORDS: Record<string, string> = {
  title: "title", body: "wording", claims: "claims", indication: "indication", safety_info: "safety information",
  labelling_note: "labelling note", jurisdictions: "countries", channels: "channels", specialty: "specialty",
  measure: "condition", action_type: "kind", topic: "topic", audience: "audience", product: "product",
};
const fieldWords = (fields: string[]) => fields.map((f) => FIELD_WORDS[f] ?? f).join(", ") || "nothing";
const PERSPECTIVES = [
  { key: "medical", label: "Medical", hint: "Accuracy, claim support, benefits and risks, safety" },
  { key: "legal", label: "Legal", hint: "Misleading wording, legal risk, disclaimers" },
  { key: "regulatory", label: "Regulatory", hint: "Indication, approved use, labelling, jurisdiction" },
] as const;
const FIELD_LABEL: Record<string, string> = {
  title: "Title",
  body: "HCP-facing wording",
  claims: "Claims and references",
  indication: "Indication",
  safety_info: "Safety and benefit-risk",
  labelling_note: "Labelling",
  jurisdictions: "Where it may be used",
  channels: "Channels",
  specialty: "Specialty",
  measure: "Therapy area",
  action_type: "Kind of material",
  product: "Product or medicine",
};
const OUTCOME_LABEL: Record<string, string> = {
  pending: "Delivered, no response yet",
  opened: "Opened",
  clicked: "Clicked",
  replied: "Replied",
  completed: "Completed",
  no_response: "No response",
  declined: "Declined",
};

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) {
    return value.map((v) => (typeof v === "object" && v ? `${(v as Json).text} [${(v as Json).reference || "no reference"}]` : String(v))).join("; ");
  }
  return String(value);
}

/* ------------------------------------------------------------------ care clearance (BIZ-11) */

/** The hospital's clinical, legal and governance clearance of patient content, per place.
 *  Separate from MLR approval; recorded by an administrator on the hospital's behalf. */
export function CareClearancePanel({ c, onDone }: { c: Json; onDone: (d: Json) => void }) {
  const { can } = useAuth();
  const recorder = can(P.CARE_CLEARANCE_RECORD);
  const [place, setPlace] = useState("US");
  const [authority, setAuthority] = useState("");
  const [reference, setReference] = useState("");
  const record = useMutation({
    mutationFn: () => post(`/content/${c.content_id}/care-clearance`, { place, authority, reference }),
    onSuccess: (d: Json) => {
      setAuthority("");
      setReference("");
      onDone(d);
    },
  });
  const rows: Json[] = c.care_clearances ?? [];
  const active = rows.filter((r) => r.active);
  return (
    <Card title="Hospital clearance" description="Patient content reaches only patients in places the hospital's clinical, legal and governance body has cleared. MLR approval does not stand in for it.">
      {rows.length ? (
        <ul className="space-y-2 text-sm">
          {rows.map((r) => (
            <ClearanceRow key={r.id} c={c} r={r} canRevoke={recorder && r.active} onDone={onDone} />
          ))}
        </ul>
      ) : null}
      {!active.length && <p className={cx("text-sm text-bad", rows.length > 0 && "mt-2")}>Not cleared anywhere: it is not sent to any patient.</p>}
      {recorder && (
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          <TextField label="Place (e.g. US, IN-MH)" value={place} maxLength={16} onChange={(e) => setPlace(e.target.value.toUpperCase())} />
          <TextField label="Hospital body" value={authority} maxLength={200} onChange={(e) => setAuthority(e.target.value)} />
          <TextField label="Decision reference" value={reference} maxLength={200} onChange={(e) => setReference(e.target.value)} />
          <ErrorNote error={record.error} className="sm:col-span-3" />
          <Button className="sm:col-span-3 sm:justify-self-start" disabled={!authority.trim() || !reference.trim()} busy={record.isPending} onClick={() => record.mutate()}>
            Record clearance
          </Button>
        </div>
      )}
    </Card>
  );
}

/** One clearance, revoked (never edited) with a reason after a confirmation (care audit F-02).
 *  Revoking blocks open recommendations of this content for that place at once (F-03). */
function ClearanceRow({ c, r, canRevoke, onDone }: { c: Json; r: Json; canRevoke: boolean; onDone: (d: Json) => void }) {
  const [step, setStep] = useState<"idle" | "reason" | "confirm">("idle");
  const [reason, setReason] = useState("");
  const revoke = useMutation({
    mutationFn: () => post(`/content/${c.content_id}/care-clearance/${r.id}/revoke`, { reason: reason.trim() }),
    onSuccess: (d: Json) => {
      setStep("idle");
      setReason("");
      onDone(d);
    },
  });
  return (
    <li className="rounded-lg border border-line px-3 py-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="font-semibold text-ink">{r.jurisdiction_label}</span>
        {r.active ? <Badge tone="ok">Cleared</Badge> : <Badge tone="neutral">Revoked</Badge>}
        <span className="text-ink-muted">
          {r.authority} · {r.reference}
        </span>
      </div>
      <p className="mt-0.5 text-xs text-ink-subtle">
        Recorded {fmtDateTime(r.recorded_at)}
        {r.revoked_at ? ` · revoked ${fmtDateTime(r.revoked_at)}` : ""}
      </p>
      {canRevoke && step === "idle" && (
        <Button size="sm" variant="quiet-danger" className="mt-2" onClick={() => setStep("reason")}>
          Revoke
        </Button>
      )}
      {step !== "idle" && (
        <div className="mt-2 space-y-2">
          <TextArea
            label="Reason for revoking"
            hint="Recorded in the audit log. At least 10 characters."
            rows={2}
            maxLength={500}
            value={reason}
            disabled={step === "confirm"}
            onChange={(e) => setReason(e.target.value)}
          />
          {step === "confirm" && (
            <Alert tone="bad" title={`Revoke the clearance for ${r.jurisdiction_label}?`}>
              Patients there stop receiving this content, and open recommendations that would deliver it are blocked now. The clearance
              stays on record as revoked; it cannot be restored, only recorded again.
            </Alert>
          )}
          <ErrorNote error={revoke.error} />
          <div className="flex flex-wrap gap-2">
            {step === "reason" ? (
              <Button size="sm" variant="quiet-danger" disabled={reason.trim().length < 10} onClick={() => setStep("confirm")}>
                Continue
              </Button>
            ) : (
              <Button size="sm" variant="danger" busy={revoke.isPending} onClick={() => revoke.mutate()}>
                Revoke clearance
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setStep("idle");
                setReason("");
              }}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}

/* ------------------------------------------------------------------ regions (BIZ-11) */

/** Adds or removes single regions ("IN-MH") to the places content is cleared for. */
function RegionPicker({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const geo = useJurisdictions();
  const [country, setCountry] = useState("IN");
  const regions = geo.data?.regions ?? {};
  const regional = value.filter((v) => v.includes("-"));
  return (
    <div className="mt-2 space-y-2">
      <div className="flex flex-wrap items-end gap-2">
        <label className="text-sm font-medium text-ink">
          Region of
          <select className="mt-1.5 block h-10 rounded-lg border border-line bg-surface px-2 text-sm" value={country} onChange={(e) => setCountry(e.target.value)}>
            {Object.keys(regions).map((c) => (
              <option key={c} value={c}>{geo.data?.countries.find((x) => x.code === c)?.name ?? c}</option>
            ))}
          </select>
        </label>
        <label className="text-sm font-medium text-ink">
          Add a region
          <select
            className="mt-1.5 block h-10 rounded-lg border border-line bg-surface px-2 text-sm"
            value=""
            onChange={(e) => e.target.value && !value.includes(e.target.value) && onChange([...value, e.target.value])}
          >
            <option value="">Choose</option>
            {(regions[country] ?? []).map((r) => (
              <option key={r.code} value={`${country}-${r.code}`}>{r.name}</option>
            ))}
          </select>
        </label>
      </div>
      {regional.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {regional.map((v) => {
            const [cc, rc] = v.split("-");
            const name = regions[cc]?.find((r) => r.code === rc)?.name ?? v;
            return (
              <button key={v} type="button" className="rounded-full bg-subtle px-2.5 py-1 text-xs" onClick={() => onChange(value.filter((x) => x !== v))} aria-label={`Remove ${name}`}>
                {name} ×
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ review context (BIZ-06) */

/** Purpose, audience, target specialty and estimated reach: for the author and MLR only (the
 *  server sends them to no one else). Reviewers also see how many HCPs match now. */
export function ReviewContext({ context, status }: { context: Json | null | undefined; status?: string }) {
  if (!context) return null;
  // A draft still needs its context (shown as missing). A version submitted before review
  // context was required has none, and that is not a fault (F-14).
  const draft = status === undefined || status === "draft";
  const legacy = !draft && !context.purpose && !context.intended_audience && !context.estimated_reach && !context.target_all_specialties && !context.target_specialty;
  const missing = draft ? "Not stated" : "Not recorded";
  const tone = (v: unknown) => (v ? "text-ink-muted" : draft ? "text-bad" : "text-ink-subtle");
  const specialty = context.target_all_specialties ? "All specialties" : context.target_specialty_label ?? missing;
  return (
    <Card title="Review context" description="Internal to the author and MLR: never shown to HCPs or other representatives.">
      {legacy && (
        <p className="mb-3 text-[13px] text-ink-subtle">Submitted before review context was required, so none was recorded.</p>
      )}
      <dl className="grid gap-3 text-sm sm:grid-cols-2">
        <div className="sm:col-span-2">
          <dt className="font-semibold text-ink">Purpose</dt>
          <dd className={tone(context.purpose)}>{context.purpose ?? missing}</dd>
        </div>
        <div>
          <dt className="font-semibold text-ink">Intended audience</dt>
          <dd className={tone(context.intended_audience)}>{context.intended_audience ?? missing}</dd>
        </div>
        <div>
          <dt className="font-semibold text-ink">Target specialty</dt>
          <dd className="text-ink-muted">{specialty}</dd>
        </div>
        <div>
          <dt className="font-semibold text-ink">Estimated reach</dt>
          <dd className="text-ink-muted">
            {context.estimated_reach ? plural(context.estimated_reach, "HCP") : missing}
            {context.eligible_hcps_now != null && (
              <span className="block text-[13px] text-ink-subtle">
                {plural(context.eligible_hcps_now, "HCP")} {context.eligible_hcps_now === 1 ? "matches" : "match"} the specialty and
                places now (product approval included).
              </span>
            )}
          </dd>
        </div>
      </dl>
    </Card>
  );
}

/** The files a claim names, openable by the author and MLR from the claim itself. */
export function ClaimEvidence({ c, claim }: { c: Json; claim: Json }) {
  const named = (c.attachments ?? []).filter((a: Json) => (claim.evidence ?? []).includes(a.id));
  if (!named.length) return null;
  return (
    <span className="mt-0.5 flex flex-wrap gap-x-3 text-[13px]">
      {named.map((a: Json) => (
        <a key={a.id} className="font-medium text-primary-ink hover:underline" href={`/api/content/${c.content_id}/attachments/${a.id}`} download>
          {a.kind === "evidence" ? "Evidence" : "Material"}: {a.file_name}
        </a>
      ))}
    </span>
  );
}

/* ------------------------------------------------------------------ proposal form */

type Form = {
  audience: "HCP" | "PATIENT";
  classification: "promotional" | "educational";
  product_id: string;
  title: string;
  body: string;
  action_type: string;
  channels: string[];
  measure: string;
  specialty: string;
  claims: Array<{ key?: string; text: string; reference: string; evidence?: number[] }>;
  purpose: string;
  intended_audience: string;
  estimated_reach: string;
  target_all_specialties: boolean;
  indication: string;
  safety_info: string;
  labelling_note: string;
  jurisdictions: string[];
};

function toForm(c?: Json, audience: "HCP" | "PATIENT" = "HCP"): Form {
  const patient = (c?.audience ?? audience) === "PATIENT";
  return {
    audience: patient ? "PATIENT" : "HCP",
    classification: c?.classification ?? "educational",
    product_id: c?.product_id ?? "",
    title: c?.title ?? "",
    body: c?.body ?? "",
    action_type: c?.action_type ?? (patient ? "education" : "hcp_education"),
    channels: c?.channels ?? ["email", "portal"],
    measure: c?.measure ?? "",
    specialty: c?.specialty ?? "",
    claims: c?.claims?.length ? c.claims : [{ text: "", reference: "" }],
    indication: c?.indication ?? "",
    safety_info: c?.safety_info ?? "",
    labelling_note: c?.labelling_note ?? "",
    jurisdictions: c?.jurisdictions ?? [],
    purpose: c?.context?.purpose ?? "",
    intended_audience: c?.context?.intended_audience ?? "",
    estimated_reach: c?.context?.estimated_reach ? String(c.context.estimated_reach) : "",
    target_all_specialties: Boolean(c?.context?.target_all_specialties),
  };
}

function ContentForm({ initial, library, audience, onSave, saving, onCancel }: {
  initial?: Json;
  library?: boolean;
  audience?: "HCP" | "PATIENT";
  onSave: (body: Json) => void;
  saving: boolean;
  onCancel: () => void;
}) {
  const [f, setF] = useState<Form>(() => toForm(initial, audience));
  const patient = f.audience === "PATIENT";
  const options = useQuery({ queryKey: ["content-options"], queryFn: () => api("/content/options") });
  // The product catalogue (BIZ-02): promotional material names one of these.
  const catalogue = useQuery({ queryKey: ["products"], queryFn: () => api<Json[]>("/products") });
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const toggle = (k: "channels" | "jurisdictions", v: string) =>
    set(k, f[k].includes(v) ? f[k].filter((x) => x !== v) : [...f[k], v]);
  const o = options.data;
  const actionTypes: Json[] = (patient ? o?.patient_action_types : o?.action_types) ?? [];
  const channelOptions: Json[] = (patient ? o?.patient_channels : o?.channels) ?? [];
  return (
    <form
      className="space-y-5"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({
          ...f,
          // Educational material names no product; promotional names a catalogue product.
          product_id: f.classification === "promotional" ? f.product_id || null : null,
          measure: f.measure || null,
          specialty: f.specialty || null,
          jurisdictions: f.jurisdictions.length ? f.jurisdictions : null,
          claims: f.claims.filter((c) => c.text.trim() || c.reference.trim()),
          purpose: f.purpose || null,
          intended_audience: f.intended_audience || null,
          estimated_reach: f.estimated_reach ? Number(f.estimated_reach) : null,
          // "All specialties" is a deliberate choice, recorded apart from a named specialty.
          target_all_specialties: f.target_all_specialties && !f.specialty,
          indication: f.indication || null,
          safety_info: f.safety_info || null,
          labelling_note: f.labelling_note || null,
        });
      }}
    >
      <TextField label="Title" required value={f.title} onChange={(e) => set("title", e.target.value)} maxLength={200} />
      <fieldset className="space-y-3 rounded-xl border border-line p-4">
        <legend className="px-1 text-sm font-semibold text-ink">For MLR review (internal)</legend>
        <p className="text-[13px] text-ink-subtle">
          {patient ? "Only you and the MLR reviewers see this. It is never shown to patients." : "Only you and the MLR reviewers see this. It is never shown to HCPs or to other representatives."}
        </p>
        <TextArea label="Purpose" hint="Why this material is being created." rows={2} maxLength={2000} value={f.purpose} onChange={(e) => set("purpose", e.target.value)} />
        <TextField label="Intended audience" hint={patient ? "Which patients it is for." : "Which HCPs it is for."} maxLength={500} value={f.intended_audience} onChange={(e) => set("intended_audience", e.target.value)} />
        <TextField label="Estimated reach" hint={patient ? "About how many patients it would reach." : "About how many HCPs it would reach."} type="number" min={1} value={f.estimated_reach} onChange={(e) => set("estimated_reach", e.target.value)} />
        {library && (
          <label className="inline-flex items-center gap-2 text-sm">
            <input type="checkbox" checked={f.target_all_specialties} onChange={(e) => set("target_all_specialties", e.target.checked)} /> Targets all specialties
          </label>
        )}
      </fieldset>
      {patient && (
        <p className="text-[13px] text-ink-subtle" data-patient-material>
          Patient material is education or care support. It names no product and is never promotional. After MLR sign-off,
          the hospital clears it for each place before it is used.
        </p>
      )}
      {!patient && <fieldset>
        <legend className="text-sm font-medium text-ink">Classification</legend>
        <div className="mt-2 flex flex-wrap gap-4 text-sm">
          {(["educational", "promotional"] as const).map((k) => (
            <label key={k} className="inline-flex items-center gap-2">
              <input
                type="radio"
                name="classification"
                checked={f.classification === k}
                onChange={() => {
                  set("classification", k);
                  // Promotional material is never "HCP education" (F-07): move it to a study summary.
                  if (k === "promotional" && f.action_type === "hcp_education") set("action_type", "share_study");
                }}
              />
              {k === "educational" ? "Educational (names no product)" : "Promotional (about a product)"}
            </label>
          ))}
        </div>
      </fieldset>}
      {!patient && f.classification === "promotional" && (
        <label className="block text-sm font-medium text-ink">
          Product
          <select
            className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm"
            value={f.product_id}
            required
            onChange={(e) => set("product_id", e.target.value)}
          >
            <option value="">Choose a product from the catalogue</option>
            {(catalogue.data ?? []).map((p: Json) => (
              <option key={p.product_id} value={p.product_id}>
                {p.name} · approved in {p.approvals.filter((a: Json) => a.status === "approved").map((a: Json) => a.country).join(", ") || "no country yet"}
              </option>
            ))}
          </select>
          <span className="mt-1 block text-[13px] font-normal text-ink-subtle">
            MLR approves it only for countries where the product is approved.
          </span>
        </label>
      )}
      <TextArea
        label={patient ? "Patient-facing wording" : "HCP-facing wording"}
        hint={`Exactly what the ${patient ? "patient" : "HCP"} will read. After approval nobody can change it; a change is a new version reviewed again. No links or placeholders.`}
        required
        rows={5}
        value={f.body}
        onChange={(e) => set("body", e.target.value)}
        maxLength={2000}
      />
      {!library && o && (
        <div className="grid gap-4 sm:grid-cols-3">
          <label className="text-sm font-medium text-ink">
            Kind of material
            <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={f.action_type} onChange={(e) => set("action_type", e.target.value)}>
              {actionTypes
                .filter((a: Json) => !(f.classification === "promotional" && a.code === "hcp_education"))
                .map((a: Json) => (
                <option key={a.code} value={a.code}>{a.label}</option>
              ))}
            </select>
          </label>
          <label className="text-sm font-medium text-ink">
            Therapy area
            <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={f.measure} onChange={(e) => set("measure", e.target.value)}>
              <option value="">General (any)</option>
              {o.measures.map((m: Json) => (
                <option key={m.code} value={m.code}>{m.label}</option>
              ))}
            </select>
          </label>
          {!patient && <label className="text-sm font-medium text-ink">
            Specialty
            <select
              className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm"
              value={f.target_all_specialties && !f.specialty ? "__all__" : f.specialty}
              onChange={(e) =>
                setF((x) => ({ ...x, specialty: e.target.value === "__all__" ? "" : e.target.value, target_all_specialties: e.target.value === "__all__" }))
              }
            >
              <option value="">Choose</option>
              <option value="__all__">All specialties</option>
              {o.specialties.map((s: Json) => (
                <option key={s.code} value={s.code}>{s.label}</option>
              ))}
            </select>
          </label>}
        </div>
      )}
      {!library && o && (
        <fieldset>
          <legend className="text-sm font-medium text-ink">Channels</legend>
          <div className="mt-2 flex flex-wrap gap-4">
            {channelOptions.map((c: Json) => (
              <label key={c.code} className="inline-flex items-center gap-2 text-sm">
                <input type="checkbox" checked={f.channels.includes(c.code)} onChange={() => toggle("channels", c.code)} /> {c.label}
              </label>
            ))}
          </div>
        </fieldset>
      )}
      <fieldset className="space-y-3">
        <legend className="text-sm font-medium text-ink">Claims and supporting references</legend>
        <p className="text-[13px] text-ink-subtle">Every claim the material makes, each with the evidence that supports it.</p>
        {f.claims.map((c, n) => (
          <div key={n} className="grid gap-2 rounded-xl border border-line p-3 sm:grid-cols-[1fr_1fr_auto]">
            <TextField label={`Claim ${n + 1}`} value={c.text} maxLength={500} onChange={(e) => set("claims", f.claims.map((x, i) => (i === n ? { ...x, text: e.target.value } : x)))} />
            <TextField label="Reference" value={c.reference} maxLength={500} onChange={(e) => set("claims", f.claims.map((x, i) => (i === n ? { ...x, reference: e.target.value } : x)))} />
            <Button variant="ghost" className="self-end" aria-label={`Remove claim ${n + 1}`} onClick={() => set("claims", f.claims.filter((_, i) => i !== n))}>
              <Trash2 className="h-4 w-4" aria-hidden />
            </Button>
            {(initial?.attachments ?? []).length > 0 && (
              <fieldset className="sm:col-span-3">
                <legend className="text-[13px] font-medium text-ink">Supporting files</legend>
                <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
                  {(initial?.attachments ?? []).map((a: Json) => (
                    <label key={a.id} className="inline-flex items-center gap-2 text-[13px]">
                      <input
                        type="checkbox"
                        checked={(c.evidence ?? []).includes(a.id)}
                        onChange={() =>
                          set(
                            "claims",
                            f.claims.map((x, i) =>
                              i === n ? { ...x, evidence: (x.evidence ?? []).includes(a.id) ? (x.evidence ?? []).filter((v) => v !== a.id) : [...(x.evidence ?? []), a.id] } : x,
                            ),
                          )
                        }
                      />
                      {a.file_name} <span className="text-ink-subtle">({a.kind})</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            )}
          </div>
        ))}
        <Button variant="secondary" size="sm" onClick={() => set("claims", [...f.claims, { text: "", reference: "" }])}>
          <Plus className="h-4 w-4" aria-hidden /> Add a claim
        </Button>
      </fieldset>
      <TextArea label="Indication" hint="Who the material is about: the approved use it relates to." rows={2} value={f.indication} onChange={(e) => set("indication", e.target.value)} />
      <TextArea label="Safety and benefit-risk information" rows={3} value={f.safety_info} onChange={(e) => set("safety_info", e.target.value)} />
      <TextArea label="Labelling note (optional)" rows={2} value={f.labelling_note} onChange={(e) => set("labelling_note", e.target.value)} />
      {o && (
        <fieldset>
          <legend className="text-sm font-medium text-ink">Where it may be used</legend>
          <p className="text-[13px] text-ink-subtle">
            Tick every country it is cleared for, or add regions below. Nothing ticked means it is used nowhere.
          </p>
          <div className="mt-2 grid max-h-44 grid-cols-2 gap-x-4 gap-y-1 overflow-y-auto rounded-lg border border-line p-3 sm:grid-cols-3">
            {o.countries.map((c: Json) => (
              <label key={c.code} className="inline-flex items-center gap-2 text-sm">
                <input type="checkbox" checked={f.jurisdictions.includes(c.code)} onChange={() => toggle("jurisdictions", c.code)} /> {c.name}
              </label>
            ))}
          </div>
          <RegionPicker value={f.jurisdictions} onChange={(v) => set("jurisdictions", v)} />
        </fieldset>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" type="submit" busy={saving}>
          Save draft
        </Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export function NewContent() {
  const navigate = useNavigate();
  const { can } = useAuth();
  // A care manager proposes patient education and care support (F6); a representative HCP material.
  const audience: "HCP" | "PATIENT" = !can(P.CONTENT_PROPOSE) && can(P.CONTENT_PROPOSE_PATIENT) ? "PATIENT" : "HCP";
  const toast = useToast();
  const client = useQueryClient();
  const create = useMutation({
    mutationFn: (body: Json) => post("/content", body),
    onSuccess: (c: Json) => {
      toast(`Draft ${c.content_id} saved. Submit it for MLR review when it is complete.`);
      void client.invalidateQueries({ queryKey: ["content"] });
      navigate(`/content/${c.content_id}`, { replace: true });
    },
  });
  return (
    <>
      <PageHeader
        back
        title="New content proposal"
        subtitle={
          audience === "PATIENT"
            ? "Draft patient education or care-support material with its claims and evidence. MLR reviews it once you submit."
            : "Draft HCP material with its claims, evidence, indication and safety information. MLR reviews it once you submit."
        }
      />
      <Card>
        <ErrorNote error={create.error} className="mb-4" />
        <ContentForm audience={audience} onSave={(b) => create.mutate(b)} saving={create.isPending} onCancel={() => navigate("/content")} />
      </Card>
    </>
  );
}

/** How long an approval lasts (F6): this setting, else the product's, else the global default. */
export function ValidityEditor({ value, onSave, busy, error, label }: {
  value: number | null | undefined;
  onSave: (days: number | null) => void;
  busy: boolean;
  error: unknown;
  label: string;
}) {
  const [days, setDays] = useState(value ? String(value) : "");
  const n = Number(days);
  const valid = days === "" || (Number.isInteger(n) && n >= 30 && n <= 1095);
  return (
    <div className="flex flex-wrap items-end gap-2">
      <TextField label={label} hint="30 to 1095 days; empty uses the default." type="number" min={30} max={1095} value={days} onChange={(e) => setDays(e.target.value)} />
      <Button size="sm" variant="secondary" disabled={!valid} busy={busy} onClick={() => onSave(days === "" ? null : n)}>
        Save validity
      </Button>
      <ErrorNote error={error} />
    </div>
  );
}

/* ------------------------------------------------------------------ MLR decision panel */

export function DecisionPanel({ c, onDone }: { c: Json; onDone: (data: Json) => void }) {
  const [views, setViews] = useState<Record<string, { verdict: string; note: string }>>({});
  const [feedback, setFeedback] = useState("");
  const [comment, setComment] = useState("");
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const decide = useMutation({
    mutationFn: (v: { decision: string; take_over?: boolean; discipline?: string }) =>
      post(`/content/${c.content_id}/review`, {
        decision: v.decision,
        discipline: v.discipline ?? null,
        expected_status: c.mlr_status,
        expected_version: c.version,
        take_over: Boolean(v.take_over),
        feedback: feedback || null,
        comment: comment || null,
        ...(c.mlr_status === "pending"
          ? Object.fromEntries(PERSPECTIVES.map((p) => [p.key, views[p.key] ?? null]))
          : {}),
      }),
    onSuccess: onDone,
  });
  const claim = useMutation({
    mutationFn: (take_over: boolean) => post(`/content/${c.content_id}/claim-review`, { take_over }),
    onSuccess: onDone,
  });
  const validity = useMutation({
    mutationFn: (days: number | null) => put(`/content/${c.content_id}/approval-validity`, { days }),
    onSuccess: (data: Json) => onDone(data),
  });
  const { user } = useAuth();
  const allowed: string[] = c.actions.decide;
  if (!allowed.length) return null;
  const owner = c.review_owner_user_id;
  const ownedByOther = c.mlr_status === "pending" && owner && owner !== user?.id;
  const pending = c.mlr_status === "pending";
  // Approval is three sign-offs by three different qualified reviewers (one per discipline).
  const signoff = c.signoff as { signed: Json[]; mine: string[]; can_sign: string[]; single_reviewer?: boolean } | null;
  const single = Boolean(signoff?.single_reviewer);
  const signedBy: Record<string, Json> = Object.fromEntries((signoff?.signed ?? []).map((s) => [s.discipline, s]));
  const signedCount = Object.keys(signedBy).length;
  const who = single ? "a qualified reviewer (one person may sign all three)" : "a different qualified reviewer";
  return (
    <Card title={pending ? "Your review" : "Approved material"} description={pending ? `Medical, legal and regulatory each need a sign-off by ${who}; the third sign-off approves this version. A concern is sent back with Request changes or Reject. The author reads the feedback, not the internal note.` : "Withdraw it if it must stop, or ask the author for a new version while it stays in use."}>
      {pending && (
        <div className="mb-4" data-approval-validity>
          <ValidityEditor
            label="Approval validity for this version (days)"
            value={c.approval_valid_days}
            busy={validity.isPending}
            error={validity.error}
            onSave={(d) => validity.mutate(d)}
          />
        </div>
      )}
      {!pending && c.approval_policy && (
        <p className="mb-4 text-[13px] text-ink-subtle" data-approval-policy>
          Approved for {c.approval_policy.days} days ({c.approval_policy.source === "content" ? "set on this version" : c.approval_policy.source === "product" ? "the product's validity" : "the default validity"}).
        </p>
      )}
      {pending && !owner && (
        <Alert tone="info" className="mb-4" title="Not yet started">
          <Button size="sm" variant="secondary" busy={claim.isPending} onClick={() => claim.mutate(false)}>
            Start review
          </Button>
        </Alert>
      )}
      {ownedByOther && (
        <Alert tone="warn" className="mb-4" title={`Reviewer #${owner} is reviewing this`}>
          Deciding takes the review over; both are kept in the audit.
        </Alert>
      )}
      <ErrorNote error={decide.error ?? claim.error} className="mb-4" />
      {pending && single && (
        <Alert tone="info" className="mb-4" title="Single-reviewer approval is on">
          One qualified reviewer may sign off all three disciplines of this version. Whoever wrote it still cannot.
        </Alert>
      )}
      {pending && c.four_eyes && (
        <Alert tone="info" className="mb-4" title="You wrote this version">
          Other reviewers must sign it off (four-eyes). You can still request changes or reject it.
        </Alert>
      )}
      {pending && c.revision?.kind === "possibly_minor" && (
        <Alert tone="info" className="mb-4" title="Flagged as a possibly minor revision">
          <p>
            Changed: {fieldWords(c.revision.changed_fields)}. The system flags small corrections; you decide.
            {c.revision.light_review_of
              ? ` Confirming it approves this version with the end date of ${c.revision.light_review_of}'s approval; otherwise review it in full below.`
              : " The version it corrects is no longer approved and in date, so it needs the full review below."}
          </p>
          {allowed.includes("confirm_minor") && (
            <Button className="mt-3" size="sm" variant="primary" busy={decide.isPending} onClick={() => decide.mutate({ decision: "confirm_minor", take_over: Boolean(ownedByOther) })}>
              <CheckCircle2 className="h-4 w-4" aria-hidden /> Confirm minor revision
            </Button>
          )}
        </Alert>
      )}
      {pending && c.revision?.kind === "material" && (
        <Alert tone="warn" className="mb-4" title="Material changes: full review">
          Changed: {fieldWords(c.revision.changed_fields)}.
        </Alert>
      )}
      {pending && (
        <div className="space-y-4">
          {PERSPECTIVES.map((p) => (
            <fieldset key={p.key} className="rounded-xl border border-line p-4" data-discipline={p.key}>
              <legend className="px-1 text-sm font-semibold text-ink">{p.label} review</legend>
              <p className="text-[13px] text-ink-subtle">{p.hint}</p>
              {signedBy[p.key] ? (
                <p className="mt-2 flex flex-wrap items-center gap-2 text-sm text-ink">
                  <Badge tone="ok" icon={<CheckCircle2 className="h-3.5 w-3.5" aria-hidden />}>Signed off</Badge>
                  by {signedBy[p.key].reviewer_name ?? `Reviewer #${signedBy[p.key].reviewer_user_id}`}
                  {signedBy[p.key].reviewer_user_id === user?.id ? " (you)" : ""} · {fmtDateTime(signedBy[p.key].signed_at)}
                  {signedBy[p.key].note ? <span className="text-ink-muted">: {signedBy[p.key].note}</span> : null}
                </p>
              ) : (
              <>
              <div className="mt-2 flex flex-wrap gap-4 text-sm">
                {(["ok", "concern"] as const).map((v) => (
                  <label key={v} className="inline-flex items-center gap-2">
                    <input
                      type="radio"
                      name={`${p.key}-verdict`}
                      checked={views[p.key]?.verdict === v}
                      onChange={() => setViews((x) => ({ ...x, [p.key]: { verdict: v, note: x[p.key]?.note ?? "" } }))}
                    />
                    {v === "ok" ? "No concern" : "Concern"}
                  </label>
                ))}
              </div>
              <TextField
                label={`${p.label} note`}
                className="mt-2"
                value={views[p.key]?.note ?? ""}
                maxLength={1000}
                onChange={(e) => setViews((x) => ({ ...x, [p.key]: { verdict: x[p.key]?.verdict ?? "concern", note: e.target.value } }))}
              />
              {allowed.includes("sign_off") && signoff?.can_sign.includes(p.key) ? (
                <Button
                  className="mt-3"
                  size="sm"
                  variant="primary"
                  disabled={views[p.key]?.verdict !== "ok"}
                  busy={decide.isPending}
                  onClick={() => decide.mutate({ decision: "sign_off", discipline: p.key })}
                >
                  <CheckCircle2 className="h-4 w-4" aria-hidden /> Sign off {p.label.toLowerCase()} review
                </Button>
              ) : (
                <p className="mt-2 text-[13px] text-ink-subtle">
                  {signoff?.mine.includes(p.key)
                    ? "You can sign off one discipline of a version; another qualified reviewer signs this one."
                    : `A reviewer qualified in ${p.label.toLowerCase()} review signs this off.`}
                </p>
              )}
              </>
              )}
            </fieldset>
          ))}
        </div>
      )}
      <TextArea
        className="mt-4"
        label={pending ? "Feedback to the author" : "Reason (shown to the author and to recipients of a withdrawal)"}
        hint={pending ? "Required to request changes or reject: say what is wrong and what to change." : "Required."}
        rows={3}
        value={feedback}
        onChange={(e) => setFeedback(e.target.value)}
      />
      <TextArea className="mt-4" label="Internal note (Compliance only, optional)" rows={2} value={comment} onChange={(e) => setComment(e.target.value)} />
      <div className="mt-4 flex flex-wrap gap-2">
        {allowed.includes("request_changes") && (
          <Button variant="secondary" disabled={!feedback.trim()} busy={decide.isPending} onClick={() => decide.mutate({ decision: "request_changes", take_over: Boolean(ownedByOther) })}>
            <Undo2 className="h-4 w-4" aria-hidden /> Request changes
          </Button>
        )}
        {allowed.includes("reject") && (
          <Button variant="quiet-danger" disabled={!feedback.trim()} busy={decide.isPending} onClick={() => decide.mutate({ decision: "reject", take_over: Boolean(ownedByOther) })}>
            <XCircle className="h-4 w-4" aria-hidden /> Reject
          </Button>
        )}
        {allowed.includes("request_revision") && (
          <Button variant="secondary" disabled={!feedback.trim()} busy={decide.isPending} onClick={() => decide.mutate({ decision: "request_revision" })}>
            <Undo2 className="h-4 w-4" aria-hidden /> Ask the author for a new version
          </Button>
        )}
        {allowed.includes("withdraw") && !confirmWithdraw && (
          <Button variant="quiet-danger" disabled={!feedback.trim()} onClick={() => setConfirmWithdraw(true)}>
            <ShieldAlert className="h-4 w-4" aria-hidden /> Withdraw
          </Button>
        )}
      </div>
      {confirmWithdraw && (
        <Alert tone="bad" className="mt-4" title={`Withdraw ${c.content_id} version ${c.version}?`}>
          <p>Open recommendations that would deliver it stop now, and recipients see it marked withdrawn with your reason.</p>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button variant="quiet-danger" busy={decide.isPending} onClick={() => decide.mutate({ decision: "withdraw" })}>
              Confirm withdrawal
            </Button>
            <Button variant="ghost" onClick={() => setConfirmWithdraw(false)}>
              Keep it in use
            </Button>
          </div>
        </Alert>
      )}
      <div>
      </div>
      {pending && (
        <p className="mt-2 text-[13px] text-ink-subtle">
          Signed off: {signedCount} of 3. Version {c.version} is approved when medical, legal and regulatory are each signed off by a different reviewer.
        </p>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ conversation */

function MessageBox({ placeholder, onSend, busy }: { placeholder: string; onSend: (text: string) => Promise<unknown>; busy: boolean }) {
  const [text, setText] = useState("");
  return (
    <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-end">
      <TextArea label={placeholder} className="flex-1" rows={2} value={text} onChange={(e) => setText(e.target.value)} maxLength={2000} />
      <Button variant="secondary" busy={busy} disabled={!text.trim()} onClick={() => void onSend(text).then(() => setText(""))}>
        <Send className="h-4 w-4" aria-hidden /> Send
      </Button>
    </div>
  );
}

const VERSION_DECISION: Record<string, string> = {
  approve: "Approved",
  request_changes: "Changes requested",
  reject: "Rejected",
  withdraw: "Withdrawn",
  request_revision: "New version requested",
  confirm_minor: "Minor revision confirmed",
};

/** The lineage as a path: each version, then the decisions taken on it, so a reviewer sees
 *  how the material reached its current state. Every step carries its status in words. */
function VersionTimeline({ versions, reviews, current }: { versions: Json[]; reviews: Json[]; current: string }) {
  const ordered = [...versions].sort((a, b) => a.version - b.version);
  const ref = useRef<HTMLOListElement>(null);
  // Once, on opening: the lineage line draws down and each version appears in turn.
  useGSAP(
    () => {
      if (reducedMotion()) return;
      const tl = gsap.timeline({ defaults: { duration: DUR.standard } });
      tl.from("[data-vt-line]", { scaleY: 0, transformOrigin: "50% 0%", duration: 0.5, ease: "power2.inOut" }).from(
        "[data-vt-item]",
        { opacity: 0, x: -6, stagger: 0.1, clearProps: "opacity,transform" },
        0.1,
      );
    },
    { scope: ref },
  );
  return (
    <ol ref={ref} className="relative space-y-4" aria-label="Version history">
      <span data-vt-line aria-hidden className="absolute inset-y-2 left-[11px] w-0.5 bg-line" />
      {ordered.map((v) => {
        const decisions = reviews.filter((r) => r.content_id === v.content_id && r.kind === "review");
        const here = v.content_id === current;
        return (
          <li key={v.content_id} data-vt-item className="relative pl-9">
            <span
              className={cx(
                "absolute left-0 top-0.5 grid h-6 w-6 place-items-center rounded-full text-[11px] font-semibold",
                here ? "bg-primary text-on-primary ring-4 ring-primary-soft" : "border-2 border-line-strong bg-surface text-ink-muted",
              )}
              aria-hidden
            >
              {v.version}
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <Link to={`/content/${v.content_id}`} className={cx("text-sm font-semibold hover:underline", here ? "text-ink" : "text-primary-ink")}>
                Version {v.version} · {v.content_id}
              </Link>
              <Morph value={v.status}>
                <MlrBadge status={v.status} />
              </Morph>
              {here && <span className="text-xs text-ink-subtle">(this page)</span>}
            </div>
            <p className="tabular mt-0.5 text-xs text-ink-subtle">
              {[
                v.submitted_at && `Submitted ${fmtDate(v.submitted_at)}`,
                v.decided_at && `Decided ${fmtDate(v.decided_at)}`,
                v.expiry_date && v.status === "approved" && `Valid until ${fmtDate(v.expiry_date)}`,
              ]
                .filter(Boolean)
                .join(" · ") || (v.status === "draft" ? "Not submitted" : "Submitted (date not recorded)")}
            </p>
            {decisions.length > 0 && (
              <ul className="mt-1.5 space-y-1">
                {decisions.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-baseline gap-x-2 text-[13px]">
                    <span className="font-semibold text-ink">{VERSION_DECISION[r.decision] ?? r.decision}</span>
                    <span className="tabular text-xs text-ink-subtle">{fmtDate(r.ts)}</span>
                    {r.feedback && <span className="line-clamp-1 min-w-0 text-ink-muted">“{r.feedback}”</span>}
                  </li>
                ))}
              </ul>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/**
 * For the representative who proposed it: where this material is on its way to an HCP.
 * Built only from the record (submission, decisions, approval window, deliveries); a step
 * that has not happened is shown as ahead, never assumed.
 */
function ContentLifecycle({ c }: { c: Json }) {
  const decided = (decision: string) => (c.reviews ?? []).some((r: Json) => r.kind === "review" && r.decision === decision);
  const status: string = c.mlr_status;
  const ended = status === "rejected" || status === "withdrawn";
  const approved = status === "approved" || status === "superseded";
  const steps: Step[] = [];
  const push = (key: string, label: string, done: boolean, date?: string | null) => steps.push({ key, label, state: done ? "done" : "todo", date });
  push("draft", "Drafted", true);
  push("review", "MLR review", Boolean(c.decided_at) || approved || ended, c.submitted_at);
  if (decided("request_changes")) push("changes", "Changes requested", true);
  if ((c.versions ?? []).length > 1) push("resubmitted", "Resubmitted", c.version > 1 && Boolean(c.submitted_at));
  if (ended) {
    push("ended", status === "rejected" ? "Rejected" : "Withdrawn", true, c.decided_at);
  } else {
    push("approved", "Approved", approved, approved ? c.decided_at : null);
    push("ready", "Ready to use", Boolean(c.usable), c.usable ? c.effective_date : null);
    push("sent", "Sent to your HCPs", Boolean(c.delivered_by_you));
  }
  // The first step not done is the current one (unless the path ended).
  const next = steps.findIndex((s) => s.state === "todo");
  if (next >= 0 && !ended) steps[next] = { ...steps[next], state: "current" };
  return (
    <Card title="Where this material is" className="mb-4">
      <Steps steps={steps} label="Content lifecycle" seenKey={`content.${c.lineage_id ?? c.content_id}.${c.content_id}`} />
    </Card>
  );
}

/**
 * Version Diff Reveal: each changed field as before and now, side by side, labelled in
 * words (not only by colour and strike-through). On opening, the earlier wording settles to
 * its struck state and the new wording follows, once per visit; both are readable from the
 * first frame.
 */
function ChangesCard({ c }: { c: Json }) {
  const ref = useRef<HTMLUListElement>(null);
  useGSAP(
    () => {
      if (!ref.current || reducedMotion()) return;
      const tl = gsap.timeline({ defaults: { duration: DUR.standard } });
      tl.from(ref.current.querySelectorAll("[data-diff-before]"), { opacity: 0.55, x: -6, stagger: 0.06, clearProps: "opacity,transform" }).from(
        ref.current.querySelectorAll("[data-diff-after]"),
        { opacity: 0.55, x: 6, stagger: 0.06, clearProps: "opacity,transform" },
        0.12,
      );
    },
    { scope: ref },
  );
  return (
    <Card title={`Changes since ${c.previous_id}`} description="What the author changed in this version.">
      <ul ref={ref} className="space-y-4 text-sm">
        {c.changes.map((ch: Json) => (
          <li key={ch.field}>
            <div className="font-semibold text-ink">{FIELD_LABEL[ch.field] ?? ch.field}</div>
            <div className="mt-1.5 grid gap-2 sm:grid-cols-2">
              <div data-diff-before className="rounded-lg border border-bad-line/60 bg-bad-soft/40 p-2.5">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-bad">Before</span>
                <p className="mt-0.5 text-ink-muted line-through decoration-bad/40">{show(ch.before)}</p>
              </div>
              <div data-diff-after className="rounded-lg border border-ok-line bg-ok-soft/50 p-2.5">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-ok">Now</span>
                <p className="mt-0.5 text-ink">{show(ch.after)}</p>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

/**
 * Approval Seal: when this viewer sees a content version's MLR status for the first time
 * after it changed (a decision just recorded, here or by another reviewer), a ring draws
 * once around the status badge in the colour of the decision. Never on a first visit, never
 * for an undecided state, so nothing looks approved that is not.
 */
const SEAL: Record<string, string> = {
  approved: "var(--ok-fill)",
  changes_requested: "var(--warn-fill)",
  rejected: "var(--bad-fill)",
  withdrawn: "var(--line-strong)",
};
function SealedStatus({ id, status, children }: { id: string; status: string; children: ReactNode }) {
  const { user } = useAuth();
  const ref = useRef<HTMLSpanElement>(null);
  useGSAP(
    () => {
      if (!user || !ref.current) return;
      const moved = changedSinceSeen(`mlr.${user.id}.${id}`, status);
      const ring = ref.current.querySelector<SVGRectElement>("rect");
      if (!moved || !SEAL[status] || !ring || reducedMotion()) return;
      const length = ring.getTotalLength();
      gsap
        .timeline()
        .set(ring.ownerSVGElement, { opacity: 1 })
        .fromTo(ring, { strokeDasharray: length, strokeDashoffset: length }, { strokeDashoffset: 0, duration: 0.6, ease: "power2.inOut" })
        .to(ring.ownerSVGElement, { opacity: 0, duration: 0.6, delay: 1.6 });
    },
    { dependencies: [status], scope: ref },
  );
  return (
    <span ref={ref} className="relative inline-flex">
      {children}
      <svg aria-hidden className="pointer-events-none absolute -inset-1 overflow-visible opacity-0" style={{ width: "calc(100% + 8px)", height: "calc(100% + 8px)" }}>
        <rect x="1" y="1" rx="9" fill="none" strokeWidth="2" stroke={SEAL[status] ?? "transparent"} style={{ width: "calc(100% - 2px)", height: "calc(100% - 2px)" }} />
      </svg>
    </span>
  );
}

function History({ c, onPosted }: { c: Json; onPosted: (d: Json) => void }) {
  const send = useMutation({
    mutationFn: (v: { body: string; interaction_id?: number }) => post(`/content/${c.content_id}/messages`, v),
    onSuccess: (d: Json) => {
      if (d?.content_id) onPosted(d);
    },
  });
  const events = [...c.reviews, ...c.conversation.general].sort((a: Json, b: Json) => String(a.ts).localeCompare(String(b.ts)));
  // A decision or message just recorded settles into the history (decision settle).
  const timeline = useRef<HTMLDivElement>(null);
  useChangeHighlight(timeline, [events.map((e: Json) => `${e.kind}${e.id}`).join("|")]);
  return (
    <>
      <Card title="Review history and conversation" description="Every decision on every version, and messages between the author and MLR.">
        {!events.length ? (
          <p className="text-sm text-ink-subtle">No decisions or messages yet.</p>
        ) : (
          <div ref={timeline}>
          <Timeline>
            {events.map((e: Json) =>
              e.kind === "review" ? (
                <TimelineItem
                  key={`r${e.id}`}
                  motionId={`r${e.id}`}
                  tone={DECISION[e.decision]?.tone ?? "neutral"}
                  title={
                    <span>
                      <strong>{DECISION[e.decision]?.label ?? e.decision}</strong> · version {e.version} · {e.reviewer}
                    </span>
                  }
                  meta={fmtDateTime(e.ts)}
                >
                  {(e.medical || e.legal || e.regulatory) && (
                    <ul className="mt-1.5 flex flex-wrap gap-1.5">
                      {PERSPECTIVES.map((p) =>
                        e[p.key] ? (
                          <li key={p.key}>
                            <Badge tone={e[p.key].verdict === "ok" ? "ok" : "warn"}>
                              {p.label}: {e[p.key].verdict === "ok" ? "no concern" : "concern"}
                              {e[p.key].note ? ` · ${e[p.key].note}` : ""}
                            </Badge>
                          </li>
                        ) : null,
                      )}
                    </ul>
                  )}
                  {e.feedback && <p className="mt-1.5 whitespace-pre-line text-sm text-ink">{e.feedback}</p>}
                  {e.comment && <p className="mt-1 text-[13px] text-ink-subtle">Internal note: {e.comment}</p>}
                </TimelineItem>
              ) : (
                <TimelineItem key={`m${e.id}`} motionId={`m${e.id}`} icon={<MessageSquare className="h-3.5 w-3.5" aria-hidden />} title={<strong>{e.author}</strong>} meta={fmtDateTime(e.ts)}>
                  <p className="mt-1 whitespace-pre-line text-sm text-ink">{e.body}</p>
                </TimelineItem>
              ),
            )}
          </Timeline>
          </div>
        )}
        {c.actions.message && (
          <MessageBox placeholder="Message about this content" busy={send.isPending} onSend={(body) => send.mutateAsync({ body })} />
        )}
        <ErrorNote error={send.error} className="mt-2" />
      </Card>
      {c.conversation.hcp_threads.length > 0 && (
        <Card title="Questions from HCPs" description="Asked about material delivered to them. Compliance sees the HCP without identity; the representative who sent it sees the name.">
          {/* Two threads side by side only where the card is wide enough for both. */}
          <div className="@container">
          <div className="grid items-start gap-4 @3xl:grid-cols-2">
            {c.conversation.hcp_threads.map((t: Json) => (
              <div key={t.interaction_id} className="rounded-xl border border-line p-4">
                <div className="mb-2 flex flex-wrap items-center gap-2 text-sm font-semibold text-ink">
                  {t.hcp?.label ?? "HCP"}
                  {t.hcp?.specialties?.length > 0 && <Badge>{t.hcp.specialties.join(", ")}</Badge>}
                  {t.hcp?.country && <Badge tone="sage">{t.hcp.country}</Badge>}
                </div>
                <ul className="space-y-2">
                  {t.messages.map((m: Json) => (
                    <li key={m.id} className="text-sm">
                      <span className="font-semibold">{m.author}</span> <span className="text-[12px] text-ink-subtle">{fmtDateTime(m.ts)}</span>
                      <p className="whitespace-pre-line text-ink">{m.body}</p>
                    </li>
                  ))}
                </ul>
                {t.interaction_id && (
                  <MessageBox placeholder="Reply to this HCP" busy={send.isPending} onSend={(body) => send.mutateAsync({ body, interaction_id: t.interaction_id })} />
                )}
              </div>
            ))}
          </div>
          </div>
        </Card>
      )}
    </>
  );
}

function Deliveries({ d }: { d: Json }) {
  const [showWording, setShowWording] = useState(false);
  return (
    <Card title="Delivery and feedback" description="What happened to this material once approved: every version, recipients without identity, the exact wording delivered, and the response.">
      <KpiGrid>
        <Stat label="Delivered" value={num(d.sent)} />
        <Stat label="Opened or clicked" value={num((d.outcomes.opened ?? 0) + (d.outcomes.clicked ?? 0) + (d.outcomes.replied ?? 0))} />
        <Stat label="Waiting to send" value={num((d.recommendations.ready_for_review ?? 0) + (d.recommendations.approved ?? 0))} hint="recommendations open" />
        <Stat label="Copies after withdrawal" value={num(d.still_in_inboxes_after_withdrawal)} hint="marked withdrawn for recipients" tone={d.still_in_inboxes_after_withdrawal ? "warn" : undefined} />
      </KpiGrid>
      {!d.items.length ? (
        <p className="text-sm text-ink-subtle">Not delivered yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-left text-sm">
            <thead className="text-[12px] uppercase tracking-wide text-ink-subtle">
              <tr>
                <th className="py-2 pr-3">Recipient</th>
                <th className="py-2 pr-3">Version</th>
                <th className="py-2 pr-3">Channel</th>
                <th className="py-2 pr-3">Delivered</th>
                <th className="py-2">Response</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {d.items.map((i: Json) => (
                <tr key={i.interaction_id}>
                  <td className="py-2 pr-3">
                    {i.recipient.label}
                    {i.recipient.specialties?.length ? <span className="text-ink-subtle"> · {i.recipient.specialties.join(", ")}</span> : null}
                    {i.recipient.country ? <span className="text-ink-subtle"> · {i.recipient.country}</span> : null}
                  </td>
                  <td className="py-2 pr-3 tabular">v{i.version}</td>
                  <td className="py-2 pr-3">
                    <span className="inline-flex items-center gap-1"><ChannelIcon channel={i.channel} className="h-3.5 w-3.5" /> {channelName(i.channel)}</span>
                  </td>
                  <td className="py-2 pr-3 tabular">{fmtDate(i.sent_at)}</td>
                  <td className="py-2">{OUTCOME_LABEL[i.outcome] ?? titleCase(i.outcome)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d.wording.length > 0 && (
        <div className="mt-4">
          <Button variant="ghost" size="sm" onClick={() => setShowWording((v) => !v)}>
            {showWording ? "Hide delivered wording" : `Show delivered wording (${d.wording.length})`}
          </Button>
          {showWording && (
            <ul className="mt-2 space-y-3">
              {d.wording.map((w: Json, n: number) => (
                <li key={n} className="rounded-xl border border-line p-3 text-sm">
                  <div className="text-[12px] text-ink-subtle">
                    v{w.version} · {channelName(w.channel)} · sent {w.times} time{w.times === 1 ? "" : "s"}
                  </div>
                  {w.subject && (
                    <div className="font-semibold">
                      <TemplateText text={w.subject} />
                    </div>
                  )}
                  <p className="whitespace-pre-line text-ink-muted">
                    <TemplateText text={w.body} />
                  </p>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ page */

export default function ContentDetail() {
  const { id } = useParams();
  const { can } = useAuth();
  const toast = useToast();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const detail = useQuery({ queryKey: ["content", id], queryFn: () => api(`/content/${id}`) });
  const shownId = detail.data?.content_id as string | undefined;
  useEffect(() => {
    // Opening the content changes nothing on the server; mark its conversation read
    // explicitly, then refresh the menu counts.
    if (!shownId) return;
    void post(`/content/${shownId}/messages/read`)
      .catch(() => undefined)
      .then(() => void client.invalidateQueries({ queryKey: ["attention"] }));
  }, [shownId, client]);
  const refresh = (data: Json, message?: string) => {
    client.setQueryData(["content", data.content_id], data);
    void client.invalidateQueries({ queryKey: ["content"] });
    void client.invalidateQueries({ queryKey: ["attention"] });
    if (message) toast(message);
  };
  const save = useMutation({
    mutationFn: (body: Json) => patch(`/content/${id}`, body),
    onSuccess: (d: Json) => {
      setEditing(false);
      refresh(d, "Draft saved.");
    },
  });
  const submit = useMutation({
    mutationFn: () => post(`/content/${id}/submit`),
    onSuccess: (d: Json) => refresh(d, `Version ${d.version} submitted for MLR review.`),
  });
  const revise = useMutation({
    mutationFn: () => post(`/content/${id}/revise`),
    onSuccess: (d: Json) => {
      refresh(d, `Version ${d.version} opened as a draft.`);
      navigate(`/content/${d.content_id}`);
    },
  });

  if (detail.isLoading) return <Loading label="Loading content" />;
  if (detail.error) return <ErrorState error={detail.error} retry={() => void detail.refetch()} variant="page" title="Content could not be loaded" />;
  const c = detail.data!;
  const reviewer = can(P.CONTENT_APPROVE);
  const decisionDone = (d: Json) => {
    const last = d.reviews?.[d.reviews.length - 1];
    refresh(d, last ? `${DECISION[last.decision]?.label ?? "Decision recorded"} for ${d.content_id} v${d.version}.` : "Review started.");
  };

  return (
    <>
      <PageHeader
        back
        title={c.title}
        subtitle={`${c.content_id} · version ${c.version}${c.previous_id ? ` (revises ${c.previous_id})` : ""}${c.author ? ` · proposed by ${c.mine ? "you" : c.author}` : c.origin === "library" ? " · library material" : ""}`}
        meta={
          <>
            <SealedStatus id={c.content_id} status={c.mlr_status}>
              <Morph value={c.mlr_status}>
                <MlrBadge status={c.mlr_status} expired={c.mlr_status === "approved" && c.is_expired} />
              </Morph>
            </SealedStatus>
            <Badge tone="sage">{c.audience === "HCP" ? "HCP audience" : "Patient audience"}</Badge>
          </>
        }
      />

      {c.mine && <ContentLifecycle c={c} />}
      {c.withdrawn_reason && c.mlr_status === "withdrawn" && (
        <Alert tone="bad" className="mb-4" title="Withdrawn">
          {c.withdrawn_reason}
        </Alert>
      )}
      {c.actions.open_version && c.actions.open_version !== c.content_id && (
        <Alert tone="info" className="mb-4" title="A newer version is open">
          <Link className="font-semibold text-primary-ink underline" to={`/content/${c.actions.open_version}`}>
            Go to {c.actions.open_version}
          </Link>
        </Alert>
      )}
      {(c.actions.edit || c.actions.submit || c.actions.revise) && (
        <Card className="mb-4">
          <ErrorNote error={save.error ?? submit.error ?? revise.error} className="mb-3" />
          {c.missing_for_review?.length > 0 && c.mlr_status === "draft" && (
            <Alert tone="warn" className="mb-3" title="Before MLR can review it">
              Add {c.missing_for_review.join(", ")}.
            </Alert>
          )}
          <div className="flex flex-wrap gap-2">
            {c.actions.edit && !editing && (
              <Button variant="secondary" onClick={() => setEditing(true)}>
                <FilePen className="h-4 w-4" aria-hidden /> Edit draft
              </Button>
            )}
            {c.actions.submit && (
              <Button variant="primary" busy={submit.isPending} disabled={editing} onClick={() => submit.mutate()}>
                <Send className="h-4 w-4" aria-hidden /> Submit for MLR review
              </Button>
            )}
            {c.actions.revise && (
              <Button variant={c.mlr_status === "approved" ? "secondary" : "primary"} busy={revise.isPending} onClick={() => revise.mutate()}>
                <GitBranch className="h-4 w-4" aria-hidden /> Open version {Math.max(...c.versions.map((v: Json) => v.version)) + 1}
              </Button>
            )}
          </div>
          {c.mlr_status === "approved" && c.actions.revise && (
            <p className="mt-2 text-[13px] text-ink-subtle">Version {c.version} stays in use until MLR approves the new one, which then replaces it.</p>
          )}
          {editing && (
            <div className="mt-4">
              <ContentForm initial={c} library={c.origin === "library"} saving={save.isPending} onSave={(b) => save.mutate(b)} onCancel={() => setEditing(false)} />
            </div>
          )}
        </Card>
      )}

      {/* A reviewer reads the material, its versions and the conversation beside the decision
          panel, the tallest card on the page. Everyone else reads it with its version history
          beside it, the review facts in two columns and the conversation full width below. */}
      {reviewer ? (
      <div className="grid items-start gap-4 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-7">
          <Card title="What the recipient reads" description="Delivered exactly as written; never edited at send.">
            <p className="whitespace-pre-line text-sm leading-6 text-ink">
              <TemplateText text={c.body} />
            </p>
            {hasFields(c.body) && (
              <p className="mt-2 text-xs text-ink-subtle">
                Highlighted fields are filled in for each recipient when the message is sent: their own first name and the medicine the message is about.
              </p>
            )}
            <div className="mt-3 flex flex-wrap gap-x-3 gap-y-1 text-[13px] text-ink-subtle">
              {c.channels.map((ch: string) => (
                <span key={ch} className="inline-flex items-center gap-1">
                  <ChannelIcon channel={ch} className="h-3.5 w-3.5" /> {channelName(ch)}
                </span>
              ))}
              <span>{c.specialty ? `For ${c.specialty}` : "Any specialty"}</span>
              <span>{c.jurisdiction_names?.length ? `Only in ${c.jurisdiction_names.join(", ")}` : "Not cleared for any place: reaches nobody"}</span>
              <span className="tabular">
                {c.effective_date ? `Effective ${fmtDate(c.effective_date)} · ${c.is_expired ? "expired" : "valid until"} ${fmtDate(c.expiry_date)}` : "Not approved"}
              </span>
            </div>
          </Card>
          <ReviewContext context={c.context} status={c.mlr_status} />
          <Card title="For MLR review">
            <dl className="space-y-4 text-sm">
              <div>
                <dt className="font-semibold text-ink">Claims and supporting references</dt>
                <dd>
                  {c.claims.length ? (
                    <ol className="mt-1 list-decimal space-y-1 pl-5">
                      {c.claims.map((x: Json, n: number) => (
                        <li key={n}>
                          {x.text}
                          <span className={cx("block text-[13px]", x.reference ? "text-ink-subtle" : "text-bad")}>
                            {x.reference ? `Reference: ${x.reference}` : "No reference"}
                          </span>
                          <ClaimEvidence c={c} claim={x} />
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <span className="text-bad">No claims recorded</span>
                  )}
                </dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Product or medicine</dt>
                <dd className="text-ink-muted">
                  {c.classification === "promotional" ? "Promotional" : "Educational"} · {c.product ?? "no product named"}
                </dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Indication</dt>
                <dd className="text-ink-muted">{c.indication ?? <span className="text-bad">Not given</span>}</dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Safety and benefit-risk</dt>
                <dd className="text-ink-muted">{c.safety_info ?? <span className="text-bad">Not given</span>}</dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Labelling</dt>
                <dd className="text-ink-muted">{c.labelling_note ?? "Not given"}</dd>
              </div>
            </dl>
          </Card>
          {c.changes.length > 0 && <ChangesCard c={c} />}
          <ContentFiles c={c} editable={Boolean(c.actions.edit)} reviewer={reviewer} onDone={(d) => refresh(d)} />
          {c.care_clearances && <CareClearancePanel c={c} onDone={(d) => refresh(d)} />}
          <Card title="Version history" description="Each version of this material and the MLR decisions on it, oldest first.">
            <VersionTimeline versions={c.versions} reviews={c.reviews} current={c.content_id} />
          </Card>
          <History c={c} onPosted={(d) => refresh(d, "Message sent.")} />
        </div>
        <div className="space-y-4 lg:col-span-5">
          {reviewer && <DecisionPanel key={`${c.content_id}-${c.mlr_status}`} c={c} onDone={decisionDone} />}
          {reviewer && c.recommendations_waiting > 0 && (
            <Alert tone="warn" title="Recommendations waiting">
              {c.recommendations_waiting} recommendation{c.recommendations_waiting === 1 ? " is" : "s are"} held back by this item. Approval takes effect at the next engine cycle.
            </Alert>
          )}
        </div>
      </div>
      ) : (
      <div className="space-y-4">
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="What the recipient reads" description="Delivered exactly as written; never edited at send.">
            <p className="whitespace-pre-line text-sm leading-6 text-ink">
              <TemplateText text={c.body} />
            </p>
            {hasFields(c.body) && (
              <p className="mt-2 text-xs text-ink-subtle">
                Highlighted fields are filled in for each recipient when the message is sent: their own first name and the medicine the message is about.
              </p>
            )}
            <div className="mt-3 flex flex-wrap gap-x-3 gap-y-1 text-[13px] text-ink-subtle">
              {c.channels.map((ch: string) => (
                <span key={ch} className="inline-flex items-center gap-1">
                  <ChannelIcon channel={ch} className="h-3.5 w-3.5" /> {channelName(ch)}
                </span>
              ))}
              <span>{c.specialty ? `For ${c.specialty}` : "Any specialty"}</span>
              <span>{c.jurisdiction_names?.length ? `Only in ${c.jurisdiction_names.join(", ")}` : "Not cleared for any place: reaches nobody"}</span>
              <span className="tabular">
                {c.effective_date ? `Effective ${fmtDate(c.effective_date)} · ${c.is_expired ? "expired" : "valid until"} ${fmtDate(c.expiry_date)}` : "Not approved"}
              </span>
            </div>
          </Card>
          <Card title="Version history" description="Each version of this material and the MLR decisions on it, oldest first.">
            <VersionTimeline versions={c.versions} reviews={c.reviews} current={c.content_id} />
          </Card>
        </div>
          <Card title="For MLR review">
            <dl className={cx("space-y-4 text-sm", !reviewer && "md:grid md:grid-cols-2 md:gap-x-8 md:gap-y-4 md:space-y-0 md:[&>div:first-child]:row-span-4")}>
              <div>
                <dt className="font-semibold text-ink">Claims and supporting references</dt>
                <dd>
                  {c.claims.length ? (
                    <ol className="mt-1 list-decimal space-y-1 pl-5">
                      {c.claims.map((x: Json, n: number) => (
                        <li key={n}>
                          {x.text}
                          <span className={cx("block text-[13px]", x.reference ? "text-ink-subtle" : "text-bad")}>
                            {x.reference ? `Reference: ${x.reference}` : "No reference"}
                          </span>
                          <ClaimEvidence c={c} claim={x} />
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <span className="text-bad">No claims recorded</span>
                  )}
                </dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Product or medicine</dt>
                <dd className="text-ink-muted">
                  {c.classification === "promotional" ? "Promotional" : "Educational"} · {c.product ?? "no product named"}
                </dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Indication</dt>
                <dd className="text-ink-muted">{c.indication ?? <span className="text-bad">Not given</span>}</dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Safety and benefit-risk</dt>
                <dd className="text-ink-muted">{c.safety_info ?? <span className="text-bad">Not given</span>}</dd>
              </div>
              <div>
                <dt className="font-semibold text-ink">Labelling</dt>
                <dd className="text-ink-muted">{c.labelling_note ?? "Not given"}</dd>
              </div>
            </dl>
          </Card>
          {c.changes.length > 0 && <ChangesCard c={c} />}
          <ContentFiles c={c} editable={Boolean(c.actions.edit)} reviewer={reviewer} onDone={(d) => refresh(d)} />
          {/* The hospital's clearance of patient content (care audit F-01): every reader of
              patient content sees it; only `care:clearance:record` can record or revoke. */}
          {c.care_clearances && <CareClearancePanel c={c} onDone={(d) => refresh(d)} />}
      </div>
      )}
      {!reviewer && (
        <div className="mt-4 space-y-4">
          <History c={c} onPosted={(d) => refresh(d, "Message sent.")} />
        </div>
      )}
      {c.deliveries && (
        <div className="mt-4">
          <Deliveries d={c.deliveries} />
        </div>
      )}
      {!c.deliveries && !reviewer && c.mlr_status === "approved" && !c.mine && (
        <EmptyState title="Approved for use" compact>
          {/* Wording for who is reading (care audit F-11). */}
          {can(P.HCP_CONTACT_PROPOSE)
            ? "The engine recommends it to your HCPs when it fits; you choose the variant and send."
            : can(P.NBA_REVIEW_PATIENT) && c.audience === "PATIENT" && !can(P.USER_MANAGE)
              ? "The engine recommends it to your patients when it fits; you choose the variant and send."
              : c.audience === "PATIENT"
                ? "The engine may recommend it to patients it suits, where the hospital has cleared it; care managers review and send each message."
                : "The engine may recommend it to HCPs it suits; each HCP's representative reviews and sends."}
        </EmptyState>
      )}
    </>
  );
}

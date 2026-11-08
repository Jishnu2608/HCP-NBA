import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUpRight,
  Ban,
  CalendarClock,
  CheckCircle2,
  Link2,
  Gauge,
  MessageSquare,
  Minus,
  PenLine,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Target,
  UserRound,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import { api, post } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { DUR, gsap, reducedMotion, useChangeHighlight, useGSAP } from "../motion";
import { BentoSplit } from "../layout";
import { AiArtifactPanel } from "./AiArtifact";
import { TaskForm } from "./HcpWork";

const LEARNED: Record<string, string> = {
  interested: "Interested",
  need_info: "Needs more information",
  another_meeting: "Wants another meeting",
  follow_up: "Follow-up required",
  not_now: "Not now",
};
import { P } from "../permissions";
import { useToast } from "../toast";
import {
  Alert,
  Badge,
  Button,
  Card,
  ChannelIcon,
  ErrorNote,
  ErrorState,
  Loading,
  MlrBadge,
  PageHeader,
  Segmented,
  SegmentBadge,
  StatusBadge,
  Table,
  TextArea,
  TextField,
  Timeline,
  TimelineItem,
  cx,
  eventLabel,
  fmtDate,
  fmtDateTime,
  pct,
  titleCase,
  TemplateText,
} from "../ui";

const KIND: Record<string, { label: string; icon: ReactNode }> = {
  who: { label: "Profile signals", icon: <UserRound className="h-4 w-4" aria-hidden /> },
  action: { label: "Why this action", icon: <Target className="h-4 w-4" aria-hidden /> },
  channel: { label: "Why this channel", icon: <MessageSquare className="h-4 w-4" aria-hidden /> },
  timing: { label: "Why now", icon: <CalendarClock className="h-4 w-4" aria-hidden /> },
  // The patient-HCP connection: de-identified panel adherence for an HCP, a prescriber's
  // recent education for a patient. Context, never patient-level detail.
  context: { label: "Across patient and HCP care", icon: <Link2 className="h-4 w-4" aria-hidden /> },
  compliance: { label: "Compliance and consent", icon: <ShieldCheck className="h-4 w-4" aria-hidden /> },
  withheld: { label: "Held back by a safeguard", icon: <ShieldAlert className="h-4 w-4" aria-hidden /> },
};
const KIND_ORDER = ["who", "action", "channel", "context", "timing", "compliance", "withheld"];

const cap = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

function auditTone(action: string): "neutral" | "brand" | "ok" | "warn" | "bad" {
  if (/block|reject|withdraw/.test(action)) return "bad";
  if (/approv/.test(action)) return "brand";
  if (/sent|respon|outcome|fill/.test(action)) return "ok";
  if (/edit|redraft/.test(action)) return "warn";
  return "neutral";
}

/** Scrolls to and focuses the visible element matching `selector` (layouts render some
 *  panels twice, one per width). */
function reveal(selector: string) {
  const el = [...document.querySelectorAll<HTMLElement>(selector)].find((e) => e.offsetParent !== null);
  if (!el) return;
  el.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  el.querySelector<HTMLElement>("button:not([disabled]), textarea, input")?.focus({ preventScroll: true });
}

function Fact({ icon, label, value, hint }: { icon: ReactNode; label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg bg-subtle px-3.5 py-3">
      <dt className="flex items-center gap-1.5 text-[13px] text-ink-subtle">
        {icon}
        {label}
      </dt>
      <dd className="mt-1 text-[15px] font-semibold leading-6 text-ink">{value}</dd>
      {hint && <dd className="text-xs text-ink-subtle">{hint}</dd>}
    </div>
  );
}

/**
 * Gate Check Cascade: the safeguards as they stand now, one chip per gate, from the
 * server's re-check (`gate_now.codes`). Every label and result is readable at once; only
 * the result icons settle in, in order, once per visit. Contact frequency is not part of
 * this pre-check (the server leaves it to approval and send), so it says exactly that.
 */
const MLR_CODES = ["audience_mismatch", "channel_not_allowed", "jurisdiction_mismatch"];
export function GateChecks({ gate, patient }: { gate: Json; patient: boolean }) {
  const ref = useRef<HTMLUListElement>(null);
  const codes: string[] = gate.codes ?? [];
  const mlrFail = codes.some((c) => c.startsWith("mlr_") || MLR_CODES.includes(c));
  const rows: Array<{ key: string; label: string; state: "pass" | "fail" | "later" | "na"; note: string }> = [
    { key: "mlr", label: "MLR approval", state: mlrFail ? "fail" : "pass", note: mlrFail ? "Fails now" : "Approved, in date, for this channel" },
    patient
      ? { key: "consent", label: "Consent", state: codes.includes("consent_missing") ? "fail" : "pass", note: codes.includes("consent_missing") ? "No consent on this channel" : "Granted on this channel" }
      : codes.includes("hcp_opted_out")
        ? { key: "consent", label: "Contact preferences", state: "fail", note: "The HCP opted out of contact on this channel" }
        : codes.includes("hcp_opt_in_missing")
          ? { key: "consent", label: "Contact preferences", state: "fail", note: "Needs the HCP's opt-in where they practise" }
          : { key: "consent", label: "Contact preferences", state: "pass", note: "No opt-out on this channel" },
    ...(patient
      ? [
          {
            // The hospital's own clearance of patient content for the patient's place, separate
            // from MLR approval (care audit F-03).
            key: "clearance",
            label: "Hospital clearance",
            state: (codes.includes("care_clearance_missing") ? "fail" : "pass") as "fail" | "pass",
            note: codes.includes("care_clearance_missing") ? "Not cleared by the hospital for the patient's place" : "Cleared by the hospital for the patient's place",
          },
        ]
      : []),
    ...(patient
      ? [{ key: "therapy", label: "Medication", state: (codes.includes("therapy_inactive") ? "fail" : "pass") as "fail" | "pass", note: codes.includes("therapy_inactive") ? "No longer active" : "Active and confirmed" }]
      : []),
    { key: "frequency", label: "Contact frequency", state: "later", note: "Checked again at approval and send" },
  ];
  useGSAP(
    () => {
      if (!ref.current || reducedMotion()) return;
      gsap.from(ref.current.querySelectorAll("[data-gate-icon]"), { scale: 0.5, opacity: 0, duration: DUR.micro, stagger: 0.09, delay: 0.15, ease: "back.out(2)", clearProps: "transform,opacity" });
    },
    { scope: ref },
  );
  const look = {
    pass: { tone: "border-ok-line bg-ok-soft/50", icon: <CheckCircle2 className="h-4 w-4 text-ok" />, word: "Passes" },
    fail: { tone: "border-bad-line bg-bad-soft/60", icon: <Ban className="h-4 w-4 text-bad" />, word: "Fails" },
    later: { tone: "border-line bg-subtle", icon: <CalendarClock className="h-4 w-4 text-ink-subtle" />, word: "At send" },
    na: { tone: "border-line bg-subtle", icon: <Minus className="h-4 w-4 text-ink-subtle" />, word: "Not applicable" },
  };
  return (
    <ul ref={ref} aria-label="Safeguards now" className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
      {rows.map((r) => (
        <li key={r.key} className={cx("flex min-w-0 items-start gap-2.5 rounded-lg border px-3 py-2.5", look[r.state].tone)}>
          <span data-gate-icon aria-hidden className="mt-0.5 shrink-0">
            {look[r.state].icon}
          </span>
          <span className="min-w-0">
            <span className="block text-[13px] font-semibold text-ink">
              {r.label}: {look[r.state].word}
            </span>
            <span className="block text-xs leading-5 text-ink-muted">{r.note}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The last step before HCP outreach leaves (F-15): names who receives it and how. */
export function SendConfirm({ recipient, channel, busy, onConfirm, onCancel }: { recipient: string; channel: string; busy: boolean; onConfirm: () => void; onCancel: () => void }) {
  return (
    <div role="group" aria-label="Confirm sending" className="space-y-3 rounded-lg border border-primary-line bg-primary-soft p-3">
      <p className="text-sm text-ink">
        Send to <span className="font-semibold">{recipient}</span> by <span className="font-semibold">{channel}</span>? It is
        delivered at once and cannot be recalled.
      </p>
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" busy={busy} onClick={onConfirm}>
          <Send className="h-4 w-4" aria-hidden /> Confirm and send
        </Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

export default function NbaDetail() {
  const { id } = useParams();
  const { can } = useAuth();
  const proposer = can(P.CONTENT_PROPOSE);
  const client = useQueryClient();
  const toast = useToast();
  const detail = useQuery({ queryKey: ["nba-detail", id], queryFn: () => api(`/nba/${id}`) });
  // Decision settle: a decision just taken (approve, send, reject) appears in the audit trail
  // and settles in there, so the reader sees what their action recorded.
  const auditRef = useRef<HTMLDivElement>(null);
  useChangeHighlight(auditRef, [(detail.data?.audit ?? []).map((a: Json) => a.id).join("|")]);
  const [draftId, setDraftId] = useState<number | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [rejecting, setRejecting] = useState(false);
  // HCP outreach is confirmed before it goes (F-15): who receives it and on which channel.
  const [confirmingSend, setConfirmingSend] = useState<"approve" | "send" | null>(null);
  const [learned, setLearned] = useState("");
  const [visitNote, setVisitNote] = useState("");
  const [planNext, setPlanNext] = useState(false);
  const [reason, setReason] = useState("");

  const n: Json = detail.data;
  const draft = n?.drafts.find((d: Json) => d.id === draftId);

  useEffect(() => {
    if (!n) return;
    const selected = n.drafts.find((d: Json) => d.is_selected) ?? n.drafts[0];
    if (selected && (draftId === null || !n.drafts.some((d: Json) => d.id === draftId))) {
      setDraftId(selected.id);
    }
  }, [n, draftId]);

  useEffect(() => {
    if (draft) {
      setSubject(draft.subject ?? "");
      setBody(draft.body);
    }
  }, [draft]);

  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["nba-detail", id] });
    void client.invalidateQueries({ queryKey: ["nba"] });
    // Approving, sending, recording an outcome or reviewing a response changes the menu count.
    void client.invalidateQueries({ queryKey: ["attention"] });
  };
  const act = useMutation({
    mutationFn: (v: { fn: () => Promise<unknown>; done: string }) => v.fn(),
    onSuccess: (_, v) => {
      toast(v.done);
      setRejecting(false);
      setReason("");
    },
    onSettled: refresh,
  });
  const run = (fn: () => Promise<unknown>, done: string) => act.mutate({ fn, done });

  if (detail.isLoading) return <Loading label="Loading recommendation" />;
  if (detail.error) return <ErrorState error={detail.error} retry={() => void detail.refetch()} variant="page" title="This recommendation could not be loaded" />;

  const reviewing = n.can_review && n.status === "ready_for_review";
  const blocked = n.status === "blocked";
  // The safeguards as they stand now (consent, content approval and dates, the medication):
  // shown before anyone acts, not discovered at the approve button.
  const failingNow = Boolean(n.gate_now && !n.gate_now.ok);
  const responseToReview =
    n.status === "responded" && n.can_review && n.target_origin && n.target_origin !== "synthetic" && !n.response_reviewed_ts;
  const humanChannel = n.channel === "phone" || n.channel === "rep_visit";
  const visitWord = n.channel === "phone" ? "call" : "visit";
  const isPatient = n.target_type === "PATIENT";
  const profileLink = n.target_name && (isPatient ? `/patients/${n.target_id}` : `/hcps/${n.target_id}`);
  const grouped = KIND_ORDER.map((kind) => ({
    kind,
    reasons: n.reason_codes.filter((r: Json) => r.kind === kind),
  })).filter((g) => g.reasons.length);

  const regular = grouped.filter((g) => g.kind !== "withheld");

  // Scheduled for a later day (the first day the contact limits allow, or a refill reminder
  // timed before the supply runs out): it can be approved now and sent from that day. The
  // server refuses an early send (409 not_due); the dates are UTC days, as on the server.
  const notDue = Boolean(n.scheduled_for && n.scheduled_for > new Date().toISOString().slice(0, 10));
  const dueNote = notDue && (
    <p className="flex items-start gap-2 text-[13px] text-ink-muted">
      <CalendarClock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      Scheduled for {fmtDate(n.scheduled_for)}. It can be approved now and sent from that day, after every safeguard is
      checked again.
    </p>
  );

  const approve = async (thenSend: boolean) => {
    await post(`/nba/${id}/approve`, { draft_id: draftId });
    if (thenSend) await post(`/nba/${id}/send`);
  };

  // An administrator reviewing HCP outreach may stop it, never approve or send it (F-02).
  const stopOnly = !n.can_review && n.can_reject && (n.status === "ready_for_review" || n.status === "approved") && (
    <Card dataAttr="decision" title="Decision" description="Only the HCP's representative approves and sends outreach. You may stop it.">
      {!rejecting ? (
        <Button variant="quiet-danger" onClick={() => setRejecting(true)}>
          <XCircle className="h-4 w-4" aria-hidden /> Stop this recommendation
        </Button>
      ) : (
        <div className="space-y-3">
          <TextArea label="Reason for stopping" hint="Recorded in the audit trail." value={reason} onChange={(e) => setReason(e.target.value)} rows={3} autoFocus />
          <div className="flex flex-wrap gap-2">
            <Button
              variant="danger"
              busy={act.isPending}
              disabled={reason.trim().length < 3}
              onClick={() => run(() => post(`/nba/${id}/reject`, { reason }), "Recommendation stopped")}
            >
              Confirm
            </Button>
            <Button variant="ghost" onClick={() => setRejecting(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </Card>
  );

  const decision = n.can_review && (
    <Card
      dataAttr="decision"
      title="Decision"
      description={reviewing ? "You are the reviewer for this recommendation." : undefined}
      className={cx(reviewing && "ring-1 ring-primary-line")}
    >
      {reviewing && !rejecting && (
        <div className="flex flex-col gap-2">
          {dueNote}
          {!notDue && confirmingSend !== "approve" && (
            <Button
              variant="primary"
              size="lg"
              disabled={failingNow}
              busy={act.isPending}
              onClick={() =>
                !isPatient && !humanChannel ? setConfirmingSend("approve") : run(() => approve(true), "Recommendation approved and sent")
              }
            >
              <Send className="h-4 w-4" aria-hidden /> {humanChannel ? `Approve and log ${visitWord} now` : "Approve and send"}
            </Button>
          )}
          {confirmingSend === "approve" && (
            <SendConfirm
              recipient={n.target_name ?? n.target_id}
              channel={n.channel_label}
              busy={act.isPending}
              onConfirm={() => run(() => approve(true).finally(() => setConfirmingSend(null)), "Recommendation approved and sent")}
              onCancel={() => setConfirmingSend(null)}
            />
          )}
          <div className="grid grid-cols-2 gap-2">
            <Button busy={act.isPending} disabled={failingNow} onClick={() => run(() => approve(false), "Recommendation approved")}>
              <CheckCircle2 className="h-4 w-4" aria-hidden /> {humanChannel ? `Approve, ${visitWord} later` : "Approve only"}
            </Button>
            <Button variant="quiet-danger" onClick={() => setRejecting(true)}>
              <XCircle className="h-4 w-4" aria-hidden /> Reject
            </Button>
          </div>
        </div>
      )}
      {reviewing && rejecting && (
        <div className="space-y-3">
          <TextArea
            label="Reason for rejecting"
            hint="Recorded in the audit trail."
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            rows={3}
            autoFocus
          />
          <div className="flex flex-wrap gap-2">
            <Button
              variant="danger"
              busy={act.isPending}
              disabled={reason.trim().length < 3}
              onClick={() => run(() => post(`/nba/${id}/reject`, { reason }), "Recommendation rejected")}
            >
              Confirm rejection
            </Button>
            <Button variant="ghost" onClick={() => setRejecting(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}
      {n.status === "approved" && (
        <div className="flex flex-col gap-2">
          {dueNote}
          {confirmingSend === "send" ? (
            <SendConfirm
              recipient={n.target_name ?? n.target_id}
              channel={n.channel_label}
              busy={act.isPending}
              onConfirm={() => run(() => post(`/nba/${id}/send`).finally(() => setConfirmingSend(null)), "Message sent")}
              onCancel={() => setConfirmingSend(null)}
            />
          ) : (
            <Button
              variant="primary"
              size="lg"
              busy={act.isPending}
              disabled={notDue}
              onClick={() =>
                !isPatient && !humanChannel ? setConfirmingSend("send") : run(() => post(`/nba/${id}/send`), humanChannel ? "Logged" : "Message sent")
              }
            >
              <Send className="h-4 w-4" aria-hidden /> {notDue ? `Sends from ${fmtDate(n.scheduled_for)}` : humanChannel ? `Log ${visitWord}` : "Send now"}
            </Button>
          )}
          <Button
            variant="quiet-danger"
            busy={act.isPending}
            onClick={() => run(() => post(`/nba/${id}/reject`, { reason: "Withdrawn after approval" }), "Recommendation withdrawn")}
          >
            Withdraw
          </Button>
        </div>
      )}
      {n.status === "sent" && humanChannel && (
        <div>
          <p className="mb-3 text-sm text-ink-muted">How did the {n.channel_label} go?</p>
          {!isPatient && (
            <div className="mb-3 space-y-2">
              <label className="block text-sm font-medium text-ink">
                What you learned
                <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={learned} onChange={(e) => setLearned(e.target.value)}>
                  <option value="">Nothing further</option>
                  {Object.entries(LEARNED).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <TextArea label="Note (optional)" rows={2} value={visitNote} maxLength={500} onChange={(e) => setVisitNote(e.target.value)} />
            </div>
          )}
          <div className="grid gap-2 sm:grid-cols-3 xl:grid-cols-1">
            {["completed", "no_response", "declined"].map((outcome) => (
              <Button
                key={outcome}
                busy={act.isPending}
                onClick={() =>
                  run(async () => {
                    await post(`/nba/${id}/outcome`, { outcome, reason: learned || null, note: visitNote || null });
                    if (!isPatient && learned) setPlanNext(true);
                  }, "Outcome recorded")
                }
              >
                {titleCase(outcome)}
              </Button>
            ))}
          </div>
        </div>
      )}
      {planNext && n.target_type === "HCP" && (
        <div className="mt-3">
          <p className="mb-2 text-sm text-ink">Plan the next step with this HCP:</p>
          <TaskForm hcpId={n.target_id} contentId={n.content_id} onDone={() => setPlanNext(false)} onCancel={() => setPlanNext(false)} />
        </div>
      )}
      {n.status === "sent" && !humanChannel && (
        <p className="text-sm text-ink-muted">Sent. The response is captured automatically when the recipient reacts.</p>
      )}
      {n.status === "responded" && n.response && (
        <p className="mb-3 text-sm text-ink-muted">
          {n.target_name ?? "The person"} responded: <span className="font-semibold text-ink">{titleCase(n.response.outcome)}</span>
          {n.response.at ? ` · ${fmtDateTime(n.response.at)}` : ""}
        </p>
      )}
      {responseToReview && (
        <Button variant="primary" busy={act.isPending} onClick={() => run(() => post(`/nba/${id}/response-reviewed`), "Response marked as reviewed")}>
          Mark response reviewed
        </Button>
      )}
      {["responded", "rejected", "expired"].includes(n.status) && !responseToReview && (
        <p className="flex items-start gap-2 text-sm text-ink-muted">
          <span className="shrink-0">
            <StatusBadge status={n.status} />
          </span>
          <span className="min-w-0">No further action.</span>
        </p>
      )}
      {blocked && (
        // A block whose cause can change (consent, the hospital's clearance, the medication)
        // is checked again on request (care audit F-04); passing returns it to review only.
        <div className="space-y-2">
          <p className="flex items-start gap-2 text-sm text-ink-muted">
            {/* The badge keeps its width; a long reason wraps beside it. */}
            <span className="shrink-0">
              <StatusBadge status={n.status} />
            </span>
            <span className="min-w-0">Blocked: {n.block_reason ?? "a safeguard fails"}.</span>
          </p>
          <p className="text-[13px] text-ink-subtle">
            If the cause has changed, check again: every safeguard is re-run now. If they all pass, it returns to review; nothing is sent
            automatically. Otherwise the engine reconsiders the patient at its next cycle.
          </p>
          <Button busy={act.isPending} onClick={() => run(() => post(`/nba/${id}/recheck`), "Safeguards checked again")}>
            <RefreshCw className="h-4 w-4" aria-hidden /> Check again
          </Button>
        </div>
      )}
      {failingNow && reviewing && (
        <Alert tone="bad" title="A safeguard fails now" className="mt-3">
          {n.gate_now.reason}. It cannot be approved or sent while this fails; reject it, or check again once the cause changes.
        </Alert>
      )}
      <ErrorNote error={act.error} className="mt-3" />
      <p className="mt-4 flex gap-2 border-t border-line pt-3 text-[13px] leading-5 text-ink-subtle">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
        Content approval, consent and contact limits are checked again at approval and at send.
      </p>
    </Card>
  );

  const content = (
    <Card title="Approved content" description="The only source the message may draw on.">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-sm font-semibold text-ink">{n.content.title}</div>
          <div className="tabular mt-0.5 text-xs text-ink-subtle">
            {n.content.content_id} · version {n.content.version}
          </div>
        </div>
        <MlrBadge status={n.content.mlr_status} expired={n.content.is_expired} />
      </div>
      {/* The approved wording as this recipient will read it (filled on the server); the
          identity-free view keeps the fields as labelled chips. */}
      <p className="mt-3 text-sm leading-6 text-ink-muted">
        <TemplateText text={n.content.body_for_recipient ?? n.content.body} />
      </p>
      <Link to={`/content/${n.content.content_id}`} className="mt-2 inline-block text-[13px] font-semibold text-primary-ink hover:underline">
        Claims, evidence and MLR history
      </Link>
      {n.content.expiry_date && (
        <p className="mt-3 text-[13px] text-ink-subtle">Approval valid until {fmtDate(n.content.expiry_date)}</p>
      )}
    </Card>
  );

  return (
    <>
      <PageHeader
        back
        title={n.target_name ?? `${isPatient ? "Patient" : "HCP"} · identity hidden`}
        meta={
          <div className="flex flex-wrap items-center gap-1.5">
            <SegmentBadge value={n.segment} />
            <StatusBadge status={n.status} />
          </div>
        }
        subtitle={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span>{isPatient ? "Patient recommendation" : "HCP recommendation"}</span>
            {profileLink && (
              <Link to={profileLink} className="inline-flex items-center gap-1 font-semibold text-primary-ink hover:underline">
                Open {isPatient ? "Patient" : "HCP"} 360 <ArrowUpRight className="h-3.5 w-3.5" aria-hidden />
              </Link>
            )}
          </span>
        }
      />

      {blocked && (
        <Alert tone="bad" title="Blocked by a safeguard. This recommendation cannot be sent." className="mb-6">
          <span className="text-bad">{n.block_reason}</span>
        </Alert>
      )}

      {/* Bento layout (8/4): the review panel stays in view beside the long reading column
          (BentoSplit keeps it sticky); below 1280px it sits in the reading order instead. */}
      <BentoSplit
        ratio="8/4"
        main={
        <div className="min-w-0 space-y-6">
          {/* The recommendation, in reading order: action, why, channel, timing,
              compliance, expected outcome, then the primary action. */}
          <section
            aria-labelledby="nba-hero"
            className={cx(
              "overflow-hidden rounded-xl border bg-surface shadow-card",
              blocked ? "border-bad-line" : "border-primary-line",
            )}
          >
            <div className={cx("h-1", blocked ? "bg-bad-fill" : "bg-primary")} aria-hidden />
            <div className="px-5 pb-6 pt-5 sm:px-6">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-[13px] font-semibold text-ink-subtle">
                  <span className={cx("h-2 w-2 rounded-full", blocked ? "bg-bad-fill" : "bg-primary")} aria-hidden />
                  Next best action
                </span>
                <span className="tabular text-[13px] text-ink-subtle">Priority {n.priority.toFixed(1)}</span>
              </div>
              <h2
                id="nba-hero"
                className={cx(
                  "mt-1.5 text-[26px] font-semibold leading-tight tracking-[-0.015em] sm:text-[30px]",
                  blocked ? "text-ink-muted line-through decoration-bad/40 decoration-2" : "text-ink",
                )}
              >
                {cap(n.action_label)}
              </h2>
              {n.content?.classification === "promotional" && (
                <div className="mt-1.5">
                  {/* Promotional material is never presented as education (F-07). */}
                  <Badge tone="warn">Promotional{n.content.product ? ` · ${n.content.product}` : ""}</Badge>
                </div>
              )}
              {(n.rationale_summary || n.block_reason) && (
                <div className="mt-3 max-w-3xl">
                  <div className="text-[13px] font-semibold text-ink-muted">Why this action?</div>
                  <p className={cx("mt-0.5 text-[15px] leading-6", blocked ? "text-bad" : "text-ink")}>
                    {blocked ? n.block_reason : n.rationale_summary}
                  </p>
                </div>
              )}
              <dl className="mt-5 grid grid-cols-2 gap-2.5 lg:grid-cols-4">
                <Fact
                  icon={<ChannelIcon channel={n.channel} className="h-3.5 w-3.5" />}
                  label="Channel"
                  value={cap(n.channel_label)}
                />
                <Fact icon={<CalendarClock className="h-3.5 w-3.5" aria-hidden />} label="Timing" value={n.timing_note} />
                <Fact
                  icon={blocked || failingNow ? <Ban className="h-3.5 w-3.5" aria-hidden /> : <ShieldCheck className="h-3.5 w-3.5" aria-hidden />}
                  label="Compliance"
                  value={
                    <span className={blocked || failingNow ? "text-bad" : "text-ok"}>
                      {blocked ? "Blocked by a safeguard" : failingNow ? "Fails a safeguard now" : n.gate_now ? "All safeguards pass now" : "All safeguards passed"}
                    </span>
                  }
                  hint={failingNow ? n.gate_now.reason : n.content.is_expired ? "Content approval expired" : `MLR ${n.content.mlr_status}`}
                />
                {isPatient ? (
                  <Fact
                    icon={<Gauge className="h-3.5 w-3.5" aria-hidden />}
                    label="Chance of a refill"
                    value={<span className="tabular">{pct(n.predicted?.p_outcome)}</span>}
                    hint={`Response ${pct(n.predicted?.p_engage)}`}
                  />
                ) : (
                  <Fact
                    icon={<Gauge className="h-3.5 w-3.5" aria-hidden />}
                    label="Chance of a response"
                    value={<span className="tabular">{pct(n.predicted?.p_engage)}</span>}
                  />
                )}
              </dl>
              {n.gate_now && <GateChecks gate={n.gate_now} patient={isPatient} />}
              {n.can_review && (reviewing || n.status === "approved") && (
                <div className="mt-5 flex flex-wrap gap-2">
                  <Button variant="primary" onClick={() => reveal("[data-decision]")}>
                    {reviewing ? "Review and decide" : "Send or withdraw"}
                    <ArrowDown className="h-4 w-4" aria-hidden />
                  </Button>
                  {reviewing && n.drafts.length > 0 && (
                    <Button variant="ghost" onClick={() => reveal("[data-draft]")}>
                      <PenLine className="h-4 w-4" aria-hidden /> Read the message
                    </Button>
                  )}
                </div>
              )}
            </div>
          </section>

          {/* The rationale as a bento of evidence: one tile per kind of reason. */}
          <section aria-labelledby="nba-why">
            <h2 id="nba-why" className="mb-3 text-[15px] font-semibold text-ink">
              Why this recommendation
            </h2>
            <div className="stagger grid gap-4 md:grid-cols-2">
              {grouped.map((g) => (
                <div
                  key={g.kind}
                  className={cx(
                    "flex min-w-0 gap-3 rounded-xl border bg-surface p-4 shadow-card sm:p-5",
                    g.kind === "withheld" ? "border-warn-line md:col-span-2" : "border-line",
                    // An odd number of tiles: the last regular tile takes the full row, so no cell is empty.
                    g.kind !== "withheld" && regular.length % 2 === 1 && g === regular[regular.length - 1] && "md:col-span-2",
                  )}
                >
                  <span
                    className={cx(
                      "grid h-8 w-8 shrink-0 place-items-center rounded-lg",
                      g.kind === "withheld" ? "bg-warn-soft text-warn" : "bg-primary-soft text-primary-ink",
                    )}
                  >
                    {KIND[g.kind].icon}
                  </span>
                  <div className="min-w-0">
                    <h3 className="text-[13px] font-semibold text-ink-muted">{KIND[g.kind].label}</h3>
                    <ul className="mt-1 space-y-1 text-sm leading-6 text-ink">
                      {g.reasons.map((r: Json, i: number) => (
                        <li key={i} className="flex flex-wrap items-baseline gap-x-2">
                          <span>{r.text}</span>
                          {r.points !== undefined && (
                            <span className="tabular rounded bg-sunken px-1 text-xs font-medium text-ink-muted">
                              +{r.points} risk pts
                            </span>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              ))}
            </div>
          </section>

          {n.predicted?.drivers && <ModelDrivers drivers={n.predicted.drivers} />}

          {n.drafts.length > 0 && (
            <Card
              dataAttr="draft"
              title="Message draft"
              description={`The wording is MLR-approved content ${n.content.content_id} version ${n.content.version}, delivered exactly as shown. Choose a variant; to change the wording, ${proposer ? "propose a new version of the content" : "ask Compliance to revise the content"}.`}
              action={
                reviewing && (
                  <Button
                    variant="ghost"
                    size="sm"
                    busy={act.isPending}
                    onClick={() => run(() => post(`/nba/${id}/redraft`), "New drafts generated")}
                  >
                    <RefreshCw className="h-4 w-4" aria-hidden /> Regenerate
                  </Button>
                )
              }
            >
              {n.drafts.length > 1 && (
                <div className="mb-4">
                  <Segmented
                    label="Draft variant"
                    value={String(draftId)}
                    onChange={(v) => setDraftId(Number(v))}
                    options={n.drafts.map((d: Json) => ({
                      value: String(d.id),
                      label: `Variant ${d.variant_no}${d.edited ? " · edited" : ""}`,
                    }))}
                  />
                </div>
              )}
              {draft && (
                <div className="space-y-4">
                  {n.channel !== "sms" && (
                    <TextField label="Subject" value={subject} readOnly />
                  )}
                  <TextArea label="Message" value={body} readOnly rows={humanChannel ? 9 : 7} />
                  {!isPatient && !humanChannel && (
                    <p className="text-[13px] text-ink-subtle">
                      The HCP sees the approved signature and, beside it, &ldquo;Sent by&rdquo; with the name of the representative who sends it.
                    </p>
                  )}
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[13px] text-ink-subtle">
                    <span className="flex items-center gap-1.5">
                      <PenLine className="h-3.5 w-3.5 shrink-0" aria-hidden />
                      Worded by {draft.provider}
                      {draft.model ? ` (${draft.model})` : ""}: the approved content in a fixed frame, checked again at send.
                      <Link to={`/content/${n.content.content_id}`} className="font-semibold text-primary-ink hover:underline">
                        Open the content
                      </Link>
                    </span>
                    {n.channel === "sms" && (
                      <span className={cx("tabular font-medium", body.length > 320 && "text-bad")}>{body.length} / 320</span>
                    )}
                  </div>
                </div>
              )}
            </Card>
          )}

          <div className="space-y-6 xl:hidden">
            {decision}
            {stopOnly}
            {content}
          </div>

          <Card title="Options the engine considered" description="Models rank the options. Safeguards decide which are allowed.">
            <Table
              caption="Options considered"
              head={["#", "Action", "Channel", "Content", "Score", "Safeguard result"]}
              align={[undefined, undefined, undefined, undefined, "right", undefined]}
            >
              {n.candidates.map((c: Json) => (
                <tr key={c.rank} className={cx(c.chosen && "bg-primary-soft/60")}>
                  <td className="tabular text-ink-subtle">{c.rank}</td>
                  <td className="min-w-40">
                    <span className="font-medium text-ink">{titleCase(c.action_label)}</span>
                    {c.chosen && (
                      <Badge tone="brand" className="ml-2">
                        Chosen
                      </Badge>
                    )}
                  </td>
                  <td className="whitespace-nowrap text-ink-muted">{titleCase(c.channel_label)}</td>
                  <td className="min-w-48 text-ink-muted">
                    <span className="tabular text-xs text-ink-subtle">{c.content_id}</span> {c.content_title}
                  </td>
                  <td className="tabular text-right">{c.score?.toFixed(1)}</td>
                  <td className="min-w-44">
                    {c.eligible ? (
                      <Badge tone="ok" icon={<CheckCircle2 className="h-3.5 w-3.5" aria-hidden />}>
                        Passed
                      </Badge>
                    ) : (
                      <span className="flex items-start gap-1.5 text-[13px] leading-5 text-bad">
                        <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                        {c.gate_text}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </Table>
            <p className="mt-3 text-[13px] text-ink-subtle">A blocked option is never chosen, whatever its score.</p>
          </Card>

          {isPatient && can(P.AI_DECISION_TRACE) && (
            <AiArtifactPanel
              id="decision-trace"
              operation="decision_trace"
              subjectId={String(n.id)}
              title="Decision trace"
              description="Why the engine chose this option, from its recorded reasons and gate results. It never changes the recommendation."
            />
          )}
          {!isPatient && can(P.AI_DECISION_TRACE_HCP) && (
            <AiArtifactPanel
              id="decision-trace"
              operation="hcp_decision_trace"
              subjectId={String(n.id)}
              title="Decision trace"
              description="Why the engine chose this option for the HCP, from its recorded reasons and gate results. It never changes the recommendation."
            />
          )}

          <Card title="Audit trail">
            {n.audit.length ? (
              <div ref={auditRef}>
              <Timeline>
                {n.audit.map((a: Json) => (
                  <TimelineItem
                    key={a.id}
                    motionId={a.id}
                    tone={auditTone(a.action)}
                    title={
                      <>
                        <span className="font-semibold">{eventLabel(a.action)}</span>
                        <span className="text-ink-muted"> by {a.actor}</span>{" "}
                        <span className="text-ink-subtle">({titleCase(a.actor_role)})</span>
                      </>
                    }
                    meta={
                      <>
                        {fmtDateTime(a.ts)}
                        {a.reason ? ` · ${a.reason}` : ""}
                      </>
                    }
                  />
                ))}
              </Timeline>
              </div>
            ) : (
              <p className="text-sm text-ink-subtle">No events recorded yet.</p>
            )}
          </Card>
        </div>
        }
        aside={
          <aside className="hidden xl:block" aria-label="Review">
            {/* Scrolls itself if taller than the window (high zoom). */}
            <div className="scroll-quiet max-h-[calc(100dvh-7rem)] space-y-6 overflow-y-auto pb-1">
              {decision}
              {stopOnly}
              {content}
            </div>
          </aside>
        }
      />
    </>
  );
}

/** What moved the model's estimates for this option, largest first. The estimates only rank
 *  options that already passed every safeguard; they never decide eligibility. Values are not
 *  shown, only which way each input pushed and how strongly. */
export function ModelDrivers({ drivers }: { drivers: Record<string, Json[]> }) {
  const groups = Object.entries(drivers).filter(([, list]) => list?.length);
  if (!groups.length) return null;
  const biggest = Math.max(...groups.flatMap(([, list]) => list.map((d) => Math.abs(d.effect))), 0.001);
  const title: Record<string, string> = { refill: "Chance of a refill", response: "Chance of a response" };
  return (
    <Card
      title="What the model weighed"
      description="The inputs that moved the estimates most for this option. Estimates rank options that already passed every safeguard; they never decide eligibility. Trained on synthetic data."
    >
      <div className="grid gap-6 md:grid-cols-2">
        {groups.map(([key, list]) => (
          <div key={key} className="min-w-0">
            <h3 className="mb-2 text-[13px] font-semibold text-ink-muted">{title[key] ?? key}</h3>
            <ul className="space-y-2">
              {list.map((d, i) => {
                const up = d.effect >= 0;
                return (
                  <li key={i} className="text-sm">
                    <div className="flex items-baseline justify-between gap-3">
                      <span className="min-w-0 text-ink">{d.label}</span>
                      <span className={cx("shrink-0 text-xs font-medium", up ? "text-ok" : "text-bad")}>
                        {up ? "raises it" : "lowers it"}
                      </span>
                    </div>
                    <div className="mt-1 h-1.5 rounded-full bg-sunken" aria-hidden>
                      <div
                        className={cx("h-full rounded-full", up ? "bg-ok" : "bg-bad")}
                        style={{ width: `${Math.max(6, (Math.abs(d.effect) / biggest) * 100)}%` }}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
    </Card>
  );
}

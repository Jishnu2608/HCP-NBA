// Patient-HCP connections (Master_Build rule 88): a patient finds and asks to connect with their
// own HCP, answers an HCP's referral and decides per HCP what is shared; an HCP refers patients
// and answers their requests. Every action is checked again on the server (quotas, limits,
// ownership); this page only chooses what to show.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Clock3, Link2, Mail, Search, ShieldCheck, Stethoscope, UserPlus } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, post, put } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import {
  Alert,
  Avatar,
  Badge,
  Button,
  Card,
  CopyButton,
  EmptyState,
  ErrorNote,
  ErrorState,
  Loading,
  PageHeader,
  SearchInput,
  Select,
  Switch,
  TextField,
  errorMessage,
  fmtDate,
} from "../ui";

const MINE = ["connections", "mine"];
const HCP_VIEW = ["connections", "hcp"];

function useRefresh() {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: ["connections"] });
    void client.invalidateQueries({ queryKey: ["attention"] });
    void client.invalidateQueries({ queryKey: ["my-patients"] });
  };
}

function HcpLine({ hcp }: { hcp: Json }) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      <Avatar name={hcp.name} size="sm" />
      <div className="min-w-0">
        <div className="truncate text-sm font-semibold text-ink">{hcp.name}</div>
        <div className="truncate text-[13px] text-ink-subtle">
          {[hcp.specialties?.join(", "), hcp.organization, hcp.location].filter(Boolean).join(" · ") || "Healthcare professional"}
        </div>
      </div>
    </div>
  );
}

/** Sharing with one HCP: a separate decision from connecting, withdrawn at once. Health Plan
 * readings are a second, separate choice that needs medication-progress sharing first;
 * stopping progress sharing stops readings sharing too (server rule). */
function SharingSwitch({
  hcp,
  granted,
  readings,
  onDone,
}: {
  hcp: Json;
  granted: boolean;
  readings: boolean;
  onDone: () => void;
}) {
  const toast = useToast();
  const change = useMutation({
    mutationFn: ({ next, scope }: { next: boolean; scope: "progress" | "readings" }) =>
      put(`/connections/sharing/${hcp.hcp_id}`, { granted: next, scope }),
    onSuccess: (_, { next, scope }) => {
      onDone();
      const what = scope === "readings" ? "your Health Plan readings" : "your medication progress";
      toast(next ? `${hcp.name} can now see ${what}.` : `${hcp.name} can no longer see ${what}.`);
    },
  });
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-3">
        <Switch
          checked={granted}
          disabled={change.isPending}
          onChange={(next) => change.mutate({ next, scope: "progress" })}
          label={`Share my medication progress and adherence with ${hcp.name}`}
        />
        <span className="text-sm text-ink-muted">
          {granted ? "Sees your medication progress (days covered, last refill)" : "Does not see your medication progress"}
        </span>
      </div>
      <div className="flex items-center gap-3">
        <Switch
          checked={readings}
          disabled={change.isPending || (!granted && !readings)}
          onChange={(next) => change.mutate({ next, scope: "readings" })}
          label={`Share my Health Plan readings with ${hcp.name}`}
        />
        <span className="text-sm text-ink-muted">
          {readings
            ? "Sees your recent readings (view only)"
            : granted
              ? "Does not see your Health Plan readings"
              : "Share your medication progress first to share readings"}
        </span>
      </div>
      <ErrorNote error={change.error} />
    </div>
  );
}

/** Asked right after accepting a connection: connecting shares nothing by itself. */
function SharePrompt({ hcp, onClose }: { hcp: Json; onClose: () => void }) {
  const refresh = useRefresh();
  const share = useMutation({
    mutationFn: () => put(`/connections/sharing/${hcp.hcp_id}`, { granted: true }),
    onSuccess: () => {
      refresh();
      onClose();
    },
  });
  return (
    <Alert tone="info" title={`Allow ${hcp.name} to view your medication progress?`} icon={<ShieldCheck className="h-4 w-4" />}>
      <p>
        You are connected. Nothing is shared yet. If you agree, {hcp.name} sees how you are getting on with your medicines (days
        covered, last refill). You can stop sharing at any time without ending the connection.
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" variant="primary" busy={share.isPending} onClick={() => share.mutate()}>
          Allow
        </Button>
        <Button size="sm" variant="ghost" onClick={onClose}>
          Not now
        </Button>
      </div>
      <ErrorNote error={share.error} />
    </Alert>
  );
}

function FindDoctor({ quota, onRequested }: { quota: Json; onRequested: () => void }) {
  const toast = useToast();
  const [q, setQ] = useState("");
  const [submitted, setSubmitted] = useState("");
  const results = useQuery({
    queryKey: ["connections", "directory", submitted],
    queryFn: () => api<Json>(`/connections/directory?q=${encodeURIComponent(submitted)}`),
    enabled: submitted.length >= 3,
    retry: false,
  });
  const ask = useMutation({
    mutationFn: (hcp: Json) => post("/connections/requests", { hcp_id: hcp.hcp_id }),
    onSuccess: (_, hcp) => {
      onRequested();
      void results.refetch();
      toast(`Request sent to ${hcp.name}.`);
    },
  });
  const full = quota.pending >= quota.pending_max || quota.this_week >= quota.weekly_max;
  function search(e: FormEvent) {
    e.preventDefault();
    setSubmitted(q.trim());
  }
  return (
    <Card
      title={
        <span className="flex items-center gap-2">
          <Search className="h-4 w-4 text-ink-subtle" aria-hidden /> Find your doctor
        </span>
      }
      description="Search by your doctor's name or practice. Send a request only to a healthcare professional who treats you. The doctor sees your name and year of birth with the request, nothing else."
    >
      <form onSubmit={search} className="flex flex-col gap-2 sm:flex-row">
        <SearchInput label="Doctor's name or practice" placeholder="At least three letters" value={q} onChange={(e) => setQ(e.target.value)} className="flex-1" />
        <Button type="submit" variant="primary" disabled={q.trim().length < 3}>
          Search
        </Button>
      </form>
      <p className="mt-2 text-[13px] text-ink-subtle" data-testid="connection-quota">
        Requests waiting for an answer: {quota.pending} of {quota.pending_max}. Sent this week: {quota.this_week} of {quota.weekly_max}.
        {quota.next_weekly_slot_at ? ` You can send another from ${fmtDate(quota.next_weekly_slot_at)}.` : ""}
      </p>
      {results.error ? <ErrorNote error={results.error} className="mt-3" /> : null}
      {results.data && (
        <ul className="mt-3 divide-y divide-line" aria-label="Search results">
          {results.data.items.length === 0 && <li className="py-3 text-sm text-ink-subtle">No healthcare professional found. Check the spelling, or ask your doctor to invite you.</li>}
          {results.data.items.map((h: Json) => {
            const relation: string | null = h.relation;
            const label =
              relation === "patient_initiated:pending"
                ? "Request sent"
                : relation === "hcp_referral:pending"
                  ? "They invited you"
                  : relation?.endsWith(":accepted")
                    ? "Connected"
                    : relation === "cooldown"
                      ? "Not available now"
                      : !h.accepts_requests
                        ? "Not taking requests"
                        : null;
            return (
              <li key={h.hcp_id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
                <HcpLine hcp={h} />
                {label ? (
                  <Badge tone={relation?.endsWith(":accepted") ? "ok" : "neutral"}>{label}</Badge>
                ) : (
                  <Button size="sm" disabled={full || ask.isPending} busy={ask.isPending && ask.variables?.hcp_id === h.hcp_id} onClick={() => ask.mutate(h)}>
                    Request to connect
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {ask.error ? (
        <Alert tone="warn" className="mt-3" title="Request not sent">
          {errorMessage(ask.error)}
        </Alert>
      ) : null}
    </Card>
  );
}

export function MyDoctors() {
  const toast = useToast();
  const refresh = useRefresh();
  const [prompt, setPrompt] = useState<Json | null>(null);
  const [ending, setEnding] = useState<number | null>(null);
  const view = useQuery({ queryKey: MINE, queryFn: () => api<Json>("/connections/mine") });
  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: Json; hcp?: Json; message?: string }) => post(path, body ?? {}),
    onSuccess: (_, v) => {
      refresh();
      setEnding(null);
      if (v.message) toast(v.message);
      if (v.body?.response === "accept" && v.hcp) setPrompt(v.hcp);
    },
  });
  if (view.isLoading) return <Loading label="Loading your doctors" />;
  if (view.error) return <ErrorState error={view.error} retry={() => void view.refetch()} variant="page" title="Your doctors could not be loaded" />;
  const d = view.data!;
  const items: Json[] = d.items;
  const invites = items.filter((i) => i.status === "pending" && i.source === "hcp_referral");
  const waiting = items.filter((i) => i.status === "pending" && i.source === "patient_initiated");
  const connected = items.filter((i) => i.status === "accepted");
  const closed = items.filter((i) => !["pending", "accepted"].includes(i.status)).slice(0, 5);
  return (
    <>
      <PageHeader
        title="My doctors"
        subtitle="Connect with the healthcare professionals who treat you, and choose for each one whether they see your medication progress. Your care manager stays your care manager."
      />
      <div className="space-y-6">
        {prompt && <SharePrompt hcp={prompt} onClose={() => setPrompt(null)} />}
        {d.paused_until && (
          <Alert tone="warn" title="New requests are paused for now">
            You can send new connection requests again from {fmtDate(d.paused_until)}. Your existing connections are not affected.
          </Alert>
        )}
        {invites.length > 0 && (
          <Card title="Invitations from your doctors" description="A doctor who treats you invited you to connect. Connecting shares nothing until you allow it.">
            <ul className="divide-y divide-line">
              {invites.map((i) => (
                <li key={i.id} className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
                  <HcpLine hcp={i.hcp} />
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="primary" busy={act.isPending} onClick={() => act.mutate({ path: `/connections/${i.id}/respond`, body: { response: "accept" }, hcp: i.hcp })}>
                      Connect
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => act.mutate({ path: `/connections/${i.id}/respond`, body: { response: "decline" }, message: "Invitation declined." })}>
                      Decline
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          </Card>
        )}
        <Card
          title={
            <span className="flex items-center gap-2">
              <Stethoscope className="h-4 w-4 text-ink-subtle" aria-hidden /> Connected doctors
            </span>
          }
        >
          {!connected.length && !d.care_team.length ? (
            <EmptyState title="No connected doctors yet" icon={<Link2 className="h-5 w-5" />}>
              Find your doctor below, or accept an invitation from them.
            </EmptyState>
          ) : (
            <ul className="divide-y divide-line">
              {connected.map((i) => (
                <li key={i.id} className="space-y-3 py-3 first:pt-0 last:pb-0">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <HcpLine hcp={i.hcp} />
                    <Badge tone="ok" icon={<CheckCircle2 className="h-3.5 w-3.5" />}>
                      Connected {fmtDate(i.decided_at)}
                    </Badge>
                  </div>
                  <SharingSwitch hcp={i.hcp} granted={i.sharing} readings={Boolean(i.sharing_readings)} onDone={refresh} />
                  {ending === i.id ? (
                    <Alert tone="warn" title={`End your connection with ${i.hcp.name}?`}>
                      Sharing with {i.hcp.name} stops and they leave your care team, unless your care team still works with them. Your
                      other doctors are not affected.
                      <div className="mt-3 flex flex-wrap gap-2">
                        <Button size="sm" variant="danger" busy={act.isPending} onClick={() => act.mutate({ path: `/connections/${i.id}/end`, message: "Connection ended." })}>
                          End connection
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => setEnding(null)}>
                          Keep it
                        </Button>
                      </div>
                    </Alert>
                  ) : (
                    <Button size="sm" variant="quiet-danger" onClick={() => setEnding(i.id)}>
                      End connection
                    </Button>
                  )}
                </li>
              ))}
              {d.care_team.map((h: Json) => (
                <li key={h.hcp_id} className="space-y-3 py-3 first:pt-0 last:pb-0">
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                    <HcpLine hcp={h} />
                    <Badge tone="neutral">Added by your care team</Badge>
                  </div>
                  <SharingSwitch hcp={h} granted={h.sharing} readings={Boolean(h.sharing_readings)} onDone={refresh} />
                </li>
              ))}
            </ul>
          )}
        </Card>
        {waiting.length > 0 && (
          <Card title="Requests waiting for an answer">
            <ul className="divide-y divide-line">
              {waiting.map((i) => (
                <li key={i.id} className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
                  <HcpLine hcp={i.hcp} />
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="neutral" icon={<Clock3 className="h-3.5 w-3.5" />}>
                      Until {fmtDate(i.expires_at)}
                    </Badge>
                    <Button size="sm" variant="ghost" onClick={() => act.mutate({ path: `/connections/${i.id}/cancel`, message: "Request withdrawn." })}>
                      Withdraw
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
            <p className="mt-2 text-[13px] text-ink-subtle">Withdrawing frees a waiting slot; it does not give back this week's requests.</p>
          </Card>
        )}
        <FindDoctor quota={d.quota} onRequested={refresh} />
        {closed.length > 0 && (
          <Card title="Recently closed">
            <ul className="space-y-2 text-sm text-ink-muted">
              {closed.map((i) => (
                <li key={i.id}>
                  {i.hcp.name}: {CLOSED_LABEL[i.status] ?? i.status} {fmtDate(i.ended_at ?? i.decided_at)}
                </li>
              ))}
            </ul>
          </Card>
        )}
        <ErrorNote error={act.error} />
      </div>
    </>
  );
}

const CLOSED_LABEL: Record<string, string> = {
  declined: "not accepted",
  cancelled: "withdrawn",
  expired: "expired",
  ended: "ended",
};

/** On the patient's home page: a referral to answer, or a nudge to find their doctor. */
export function ConnectionPrompt({ invites, connected }: { invites: number; connected: boolean }) {
  if (invites > 0) {
    return (
      <Alert tone="info" className="mb-6" title="Your doctor invited you to connect" icon={<UserPlus className="h-4 w-4" />} action={<Link className="text-sm font-semibold text-primary" to="/my-doctors">Open My doctors</Link>}>
        Connecting lets them follow updates you choose to share. Nothing is shared until you allow it.
      </Alert>
    );
  }
  if (connected) return null;
  return (
    <Alert tone="info" className="mb-6" title="Is your doctor on the app?" icon={<Stethoscope className="h-4 w-4" />} action={<Link className="text-sm font-semibold text-primary" to="/my-doctors">Find your doctor</Link>}>
      Connect with the doctor who treats you, and choose what they see. You can skip this.
    </Alert>
  );
}

// --- HCP --------------------------------------------------------------------------------

const DECLINE_LABEL: Record<string, string> = {
  not_my_patient: "Not my patient",
  not_taking_patients: "Not taking new patients in the app",
  other: "Another reason",
};
const REFERRAL_LABEL: Record<string, { tone: "neutral" | "ok"; label: string }> = {
  pending: { tone: "neutral", label: "Waiting" },
  accepted: { tone: "ok", label: "Connected" },
  closed: { tone: "neutral", label: "Closed" },
};

export function HcpConnections() {
  const toast = useToast();
  const refresh = useRefresh();
  const [email, setEmail] = useState("");
  const [devLink, setDevLink] = useState<string | null>(null);
  const [reasons, setReasons] = useState<Record<number, string>>({});
  const view = useQuery({ queryKey: HCP_VIEW, queryFn: () => api<Json>("/connections/hcp") });
  const act = useMutation({
    mutationFn: ({ path, body, method = "post" }: { path: string; body?: Json; method?: "post" | "put"; message?: string }) =>
      (method === "put" ? put : post)(path, body ?? {}) as Promise<Json>,
    onSuccess: (data, v) => {
      refresh();
      setDevLink(data?.dev_link ?? null);
      if (v.message) toast(v.message);
    },
  });
  function refer(e: FormEvent) {
    e.preventDefault();
    act.mutate({ path: "/connections/referrals", body: { email }, message: "Invitation sent if the address can receive it." }, { onSuccess: () => setEmail("") });
  }
  if (view.isLoading) return <Loading label="Loading patient connections" rows={3} />;
  if (view.error) return <ErrorState error={view.error} retry={() => void view.refetch()} title="Patient connections could not be loaded" />;
  const d = view.data!;
  return (
    <section aria-labelledby="connections-title" className="mt-8 space-y-4">
      <h2 id="connections-title" className="text-[17px] font-semibold text-ink">
        Patient connections
      </h2>
      <Card
        title={
          <span className="flex items-center gap-2">
            <Mail className="h-4 w-4 text-ink-subtle" aria-hidden /> Invite a patient
          </span>
        }
        description="Invite a patient you treat to join and connect with you. You enter only their email; their care manager keeps their record. You see their medication progress only if they choose to share it."
      >
        <form onSubmit={refer} className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <TextField label="Patient's email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} className="flex-1" />
          <Button type="submit" variant="primary" busy={act.isPending} disabled={!email.trim()}>
            Send invitation
          </Button>
        </form>
        {devLink && (
          <Alert tone="warn" className="mt-3" title="No email was sent (local run)">
            <span className="break-all">{devLink}</span>
            <div className="mt-2">
              <CopyButton text={devLink} label="Copy link" />
            </div>
          </Alert>
        )}
        {d.referrals.length > 0 && (
          <ul className="mt-4 divide-y divide-line" aria-label="Your invitations">
            {d.referrals.map((r: Json) => (
              <li key={r.id} className="flex flex-col gap-2 py-2.5 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <div className="truncate text-sm font-medium text-ink">{r.email}</div>
                  <div className="text-[13px] text-ink-subtle">
                    Sent {fmtDate(r.created_at)}
                    {r.expires_at ? ` · until ${fmtDate(r.expires_at)}` : ""}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={REFERRAL_LABEL[r.status]?.tone ?? "neutral"}>{REFERRAL_LABEL[r.status]?.label ?? r.status}</Badge>
                  {r.can_revoke && (
                    <Button size="sm" variant="ghost" onClick={() => act.mutate({ path: `/connections/referrals/${r.id}/revoke`, message: "Invitation revoked." })}>
                      Revoke
                    </Button>
                  )}
                  {r.can_reissue && (
                    <Button size="sm" variant="ghost" onClick={() => act.mutate({ path: `/connections/referrals/${r.id}/reissue`, message: "A new invitation was sent." })}>
                      Send again
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card
        title="Connection requests from patients"
        action={
          <Switch
            checked={d.accepts_patient_requests}
            onChange={(next) =>
              act.mutate({
                path: "/connections/hcp/settings",
                method: "put",
                body: { accepts_patient_requests: next },
                message: next ? "Patients can send you requests again." : "Requests are paused. Existing connections stay.",
              })
            }
            label="Accept requests from patients"
          />
        }
      >
        {!d.accepts_patient_requests && (
          <p className="mb-3 text-[13px] text-ink-subtle">Paused: patients cannot send you new requests. Your connections and invitations are not affected.</p>
        )}
        {!d.requests.length ? (
          <p className="text-sm text-ink-subtle">No requests waiting.</p>
        ) : (
          <ul className="divide-y divide-line">
            {d.requests.map((r: Json) => (
              <li key={r.id} className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0 md:flex-row md:items-center md:justify-between">
                <div className="flex min-w-0 items-center gap-3">
                  <Avatar name={r.patient} size="sm" />
                  <div className="min-w-0">
                    <div className="truncate text-sm font-semibold text-ink">{r.patient}</div>
                    <div className="text-[13px] text-ink-subtle">
                      {r.birth_year ? `Born ${r.birth_year} · ` : ""}Asked {fmtDate(r.created_at)}
                    </div>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" variant="primary" onClick={() => act.mutate({ path: `/connections/${r.id}/respond`, body: { response: "accept" }, message: "Connected. You see their progress only if they share it." })}>
                    Accept
                  </Button>
                  <Select label="Reason for declining" value={reasons[r.id] ?? "not_my_patient"} onChange={(e) => setReasons({ ...reasons, [r.id]: e.target.value })} className="w-52">
                    {d.decline_reasons.map((code: string) => (
                      <option key={code} value={code}>
                        {DECLINE_LABEL[code] ?? code}
                      </option>
                    ))}
                  </Select>
                  <Button size="sm" variant="ghost" onClick={() => act.mutate({ path: `/connections/${r.id}/respond`, body: { response: "decline", reason: reasons[r.id] ?? "not_my_patient" }, message: "Request declined." })}>
                    Decline
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Connected patients">
        {!d.connections.length ? (
          <p className="text-sm text-ink-subtle">No connected patients yet.</p>
        ) : (
          <ul className="divide-y divide-line">
            {d.connections.map((c: Json) => (
              <li key={c.id} className="flex flex-col gap-1 py-2.5 sm:flex-row sm:items-center sm:justify-between">
                <span className="text-sm font-medium text-ink">{c.patient}</span>
                <span className="flex flex-wrap items-center gap-2 text-[13px] text-ink-subtle">
                  {c.source === "hcp_referral" ? "Your invitation" : "Their request"} · since {fmtDate(c.since)}
                  <Badge tone={c.sharing ? "ok" : "neutral"}>{c.sharing ? "Shares progress" : "Not sharing"}</Badge>
                </span>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <ErrorNote error={act.error} />
    </section>
  );
}

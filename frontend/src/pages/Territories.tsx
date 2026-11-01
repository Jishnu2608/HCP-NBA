/** Cross-territory engagement (BIZ-11). Three separate things: who owns an HCP (their assigned
 *  representative, never changed here), whether another representative may engage them for a
 *  while (decided by an administrator), and whether content may reach them (its own clearance,
 *  untouched by any authorisation). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Map as MapIcon, UserRound } from "lucide-react";
import { useState } from "react";
import { api, post, query } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import { Badge, Button, Card, EmptyState, ErrorNote, ErrorState, LoadingRows, PageHeader, TextArea, TextField, fmtDate } from "../ui";
import type { Tone } from "../ui";

const STATUS_TONE: Record<string, Tone> = { pending: "warn", approved: "ok", rejected: "neutral", expired: "neutral" };

/* ------------------------------------------------------------------ HCP */

/** The HCP's assigned representatives: name and territory, never contact details. */
export function RepresentativeCard() {
  const q = useQuery({ queryKey: ["my-representative"], queryFn: () => api<Json>("/me/representative") });
  if (q.isLoading || q.error) return null;
  const d: Json = q.data;
  return (
    <Card
      className="mb-6"
      title={
        <span className="inline-flex items-center gap-2">
          <UserRound className="h-4 w-4" aria-hidden /> Your representative
        </span>
      }
      description={d.your_territory ? `Your territory: ${d.your_territory}` : undefined}
    >
      {d.assigned.length ? (
        <ul className="space-y-1 text-sm">
          {d.assigned.map((r: Json) => (
            <li key={r.name}>
              <span className="font-semibold text-ink">{r.name}</span>
              {r.territories.length > 0 && <span className="text-ink-muted"> · {r.territories.join(", ")}</span>}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-ink-muted">No representative is assigned to you yet.</p>
      )}
      {(d.authorised ?? []).length > 0 && (
        <div className="mt-3">
          <p className="text-[13px] font-semibold text-ink-muted">Also allowed to contact you, from another territory</p>
          <ul className="mt-1 space-y-1 text-sm">
            {d.authorised.map((r: Json) => (
              <li key={`${r.name}-${r.expires_at}`}>
                <span className="font-semibold text-ink">{r.name}</span>
                {r.territory && <span className="text-ink-muted"> · {r.territory}</span>}
                <span className="text-ink-muted"> · until {fmtDate(r.expires_at)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <OtherTerritory />
    </Card>
  );
}

/** An HCP asks for engagement or information from another territory. */
function OtherTerritory() {
  const client = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["my-territory-requests"], queryFn: () => api<Json>("/me/territory-requests") });
  const [open, setOpen] = useState(false);
  const [territory, setTerritory] = useState("");
  const [details, setDetails] = useState("");
  const ask = useMutation({
    mutationFn: () => post("/me/territory-requests", { territory_id: territory, details }),
    onSuccess: () => {
      setOpen(false);
      setDetails("");
      toast("Request sent. An administrator decides it.");
      void client.invalidateQueries({ queryKey: ["my-territory-requests"] });
    },
  });
  const d: Json | undefined = q.data;
  return (
    <div className="mt-4 border-t border-line pt-3">
      {(d?.requests ?? []).length > 0 && (
        <ul className="mb-2 space-y-1 text-[13px]">
          {d!.requests.map((r: Json) => (
            <li key={r.id}>
              From {r.territory}: <Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge>
              {r.status === "approved" && r.rep && (
                <span className="text-ink-muted">
                  {" "}
                  {r.rep}
                  {r.expires_at ? `, until ${fmtDate(r.expires_at)}` : ""}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {!open ? (
        <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
          Ask for engagement from another territory
        </Button>
      ) : (
        <div className="space-y-2">
          <label className="block text-sm font-medium text-ink">
            Territory
            <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={territory} onChange={(e) => setTerritory(e.target.value)}>
              <option value="">Choose</option>
              {(d?.territories ?? []).map((t: Json) => (
                <option key={t.territory_id} value={t.territory_id}>{t.label}</option>
              ))}
            </select>
          </label>
          <TextArea label="What you would like" rows={2} maxLength={1000} value={details} onChange={(e) => setDetails(e.target.value)} />
          <ErrorNote error={ask.error} />
          <div className="flex gap-2">
            <Button size="sm" variant="primary" disabled={!territory || details.trim().length < 10} busy={ask.isPending} onClick={() => ask.mutate()}>Send request</Button>
            <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
          </div>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ representative */

/** A representative asks to engage an HCP outside their territory (found by NPI only), and sees
 *  who has been authorised for the HCPs they own. */
export function RepCrossTerritory() {
  const client = useQueryClient();
  const toast = useToast();
  const [npi, setNpi] = useState("");
  const [reason, setReason] = useState("");
  const [found, setFound] = useState<Json | null>(null);
  const lookup = useMutation({ mutationFn: () => api<Json>(`/territory/lookup${query({ npi })}`), onSuccess: setFound });
  const ask = useMutation({
    mutationFn: () => post("/territory-requests", { hcp_id: found!.hcp_id, reason }),
    onSuccess: () => {
      setFound(null);
      setNpi("");
      setReason("");
      toast("Request sent. An administrator decides it.");
      void client.invalidateQueries({ queryKey: ["territory-requests"] });
    },
  });
  const mine = useQuery({ queryKey: ["territory-requests"], queryFn: () => api<Json[]>("/territory-requests") });
  const notices = useQuery({ queryKey: ["territory-notices"], queryFn: () => api<Json[]>("/territory/notices") });
  return (
    <Card
      className="mt-6"
      title={
        <span className="inline-flex items-center gap-2">
          <MapIcon className="h-4 w-4" aria-hidden /> Outside your territory
        </span>
      }
      description="Ask to engage an HCP outside your territory. An administrator decides; the HCP's own representative stays their owner, and content still needs its own clearance for the HCP's place."
    >
      {(notices.data ?? []).length > 0 && (
        <div className="mb-4 rounded-lg bg-subtle px-3 py-2 text-[13px]">
          <p className="font-semibold text-ink">Authorised for your HCPs</p>
          <ul>
            {notices.data!.map((n: Json) => (
              <li key={n.id}>
                {n.rep} may engage {n.hcp_name} until {fmtDate(n.expires_at)}. You remain the owner.
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap items-end gap-2">
        <TextField label="HCP's NPI" value={npi} maxLength={10} onChange={(e) => setNpi(e.target.value.replace(/\D/g, ""))} />
        <Button disabled={npi.length !== 10} busy={lookup.isPending} onClick={() => lookup.mutate()}>Find</Button>
      </div>
      <ErrorNote error={lookup.error ?? ask.error} className="mt-2" />
      {found && (
        <div className="mt-3 space-y-2 text-sm">
          <p>
            <span className="font-semibold">{found.name}</span> · {found.specialty ?? "specialty not configured"} · {found.territory ?? "no territory"}
          </p>
          {found.assigned_to_you ? (
            <p className="text-ink-muted">This HCP is already yours.</p>
          ) : found.authorised ? (
            <p className="text-ink-muted">You are already authorised for this HCP.</p>
          ) : (
            <>
              <TextArea label="Why" rows={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} />
              <Button variant="primary" disabled={reason.trim().length < 10} busy={ask.isPending} onClick={() => ask.mutate()}>Ask for authorisation</Button>
            </>
          )}
        </div>
      )}
      {(mine.data ?? []).filter((r) => r.mine).length > 0 && (
        <ul className="mt-4 space-y-1 text-[13px]">
          {mine.data!.filter((r) => r.mine).map((r: Json) => (
            <li key={r.id}>
              {r.hcp_name} ({r.territory}): <Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge>
              {r.expires_at && r.status === "approved" && ` until ${fmtDate(r.expires_at)}`}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ administrator */

function Decide({ r, territories }: { r: Json; territories: Json[] }) {
  const client = useQueryClient();
  const [note, setNote] = useState("");
  const [rep, setRep] = useState("");
  const [days, setDays] = useState("90");
  const covering = territories.find((t) => t.territory_id === r.territory_id)?.reps ?? [];
  const decide = useMutation({
    mutationFn: (approve: boolean) =>
      post(`/territory-requests/${r.id}/decision`, { approve, note: note || null, rep_user_id: rep ? Number(rep) : null, days: Number(days) }),
    onSuccess: () => void client.invalidateQueries(),
  });
  return (
    <div className="mt-2 space-y-2">
      {r.kind === "hcp" && (
        <label className="block text-sm font-medium text-ink">
          Representative from {r.territory}
          <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={rep} onChange={(e) => setRep(e.target.value)}>
            <option value="">Choose</option>
            {covering.map((x: Json) => (
              <option key={x.id} value={x.id}>{x.name}</option>
            ))}
          </select>
        </label>
      )}
      <div className="grid gap-2 sm:grid-cols-[8rem_1fr]">
        <TextField label="Days" type="number" min={1} max={365} value={days} onChange={(e) => setDays(e.target.value)} />
        <TextField label="Note (required to refuse)" maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
      </div>
      <ErrorNote error={decide.error} />
      <div className="flex gap-2">
        <Button size="sm" variant="primary" busy={decide.isPending && decide.variables} disabled={r.kind === "hcp" && !rep} onClick={() => decide.mutate(true)}>Authorise</Button>
        <Button size="sm" variant="quiet-danger" busy={decide.isPending && !decide.variables} disabled={!note.trim()} onClick={() => decide.mutate(false)}>Refuse</Button>
      </div>
    </div>
  );
}

export default function TerritoriesPage() {
  const requests = useQuery({ queryKey: ["territory-requests", "all"], queryFn: () => api<Json[]>("/territory-requests") });
  const territories = useQuery({ queryKey: ["territories"], queryFn: () => api<Json[]>("/territories") });
  const pending = (requests.data ?? []).filter((r) => r.status === "pending");
  const decided = (requests.data ?? []).filter((r) => r.status !== "pending");
  return (
    <>
      <PageHeader
        title="Territories"
        subtitle="Authorise representatives to engage HCPs outside their territory. This decides who may engage, not what may be sent: content and products keep their own clearance, and the HCP's own representative stays the owner."
      />
      {requests.isLoading ? (
        <LoadingRows rows={4} />
      ) : requests.error ? (
        <ErrorState error={requests.error} retry={() => void requests.refetch()} title="Requests could not be loaded" />
      ) : (
        <Card className="mb-6" title="Waiting for a decision" description={`${pending.length} request${pending.length === 1 ? "" : "s"}`}>
          {pending.length === 0 ? (
            <EmptyState title="Nothing waiting" icon={<MapIcon className="h-5 w-5" />}>New requests from HCPs and representatives appear here.</EmptyState>
          ) : (
            <ul className="divide-y divide-line">
              {pending.map((r) => (
                <li key={r.id} className="py-3 text-sm">
                  <span className="font-semibold text-ink">{r.kind === "hcp" ? `${r.hcp_name} asks for ${r.territory}` : `${r.rep} asks to engage ${r.hcp_name} (${r.territory})`}</span>
                  <p className="text-ink-muted">“{r.reason}”</p>
                  <Decide r={r} territories={territories.data ?? []} />
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}
      {decided.length > 0 && (
        <Card className="mb-6" title="Decided">
          <ul className="space-y-1 text-[13px]">
            {decided.map((r) => (
              <li key={r.id}>
                {r.hcp_name} · {r.rep ?? "—"} · {r.territory}: <Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge> by {r.decided_by} on {fmtDate(r.decided_at)}
              </li>
            ))}
          </ul>
        </Card>
      )}
      <Card title="Territories and their representatives">
        <ul className="grid gap-2 sm:grid-cols-2 text-sm">
          {(territories.data ?? []).map((t) => (
            <li key={t.territory_id}>
              <span className="font-semibold text-ink">{t.label}</span>
              <span className="text-ink-muted"> · {t.reps.map((x: Json) => x.name).join(", ") || "no representative"}</span>
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

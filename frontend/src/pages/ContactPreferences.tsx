/** An HCP's contact preferences: promotional contact as a whole and each channel. The HCP sets
 *  their own; a representative or administrator records one on the HCP's behalf, with the HCP's
 *  statement (required by the server for an opt-in, and always for an administrator). An
 *  opt-out applies at once; the server decides and audits every change. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Megaphone } from "lucide-react";
import { useState } from "react";
import { api, post, put } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import { Badge, ChannelIcon, ErrorNote, ErrorState, Loading, Switch, TextArea, fmtDateTime } from "../ui";

function recordedText(r: Json | null) {
  if (!r) return "Nothing recorded";
  const who = r.recorded_by ? ` (${r.recorded_by})` : "";
  return `${r.granted ? "Opted in" : "Opted out"}, ${r.source_label}${who} · ${fmtDateTime(r.recorded_at)}`;
}

export function ContactPreferencesPanel({ hcpId, onBehalf }: { hcpId?: string; onBehalf: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const url = onBehalf ? `/hcps/${hcpId}/contact-preferences` : "/me/contact-preferences";
  const key = ["contact-preferences", hcpId ?? "me"];
  const [statement, setStatement] = useState("");
  const prefs = useQuery({ queryKey: key, queryFn: () => api<Json>(url) });
  const change = useMutation({
    mutationFn: (v: { channel: string | null; granted: boolean }) =>
      onBehalf ? post(url, { ...v, statement: statement.trim() || null }) : put(url, v),
    onSuccess: (data, v) => {
      client.setQueryData(key, data);
      setStatement("");
      toast(v.granted ? "Recorded: opted in" : "Recorded: opted out. Waiting outreach on it has stopped.");
    },
  });
  if (prefs.isLoading) return <Loading label="Loading contact preferences" rows={3} />;
  if (prefs.error) return <ErrorState error={prefs.error} retry={() => void prefs.refetch()} title="Contact preferences could not be loaded" />;
  const p: Json = prefs.data!;
  const promotionalOff = p.promotional && !p.promotional.granted;

  const Row = ({ channel, label, recorded, allowed, reason }: { channel: string | null; label: string; recorded: Json | null; allowed: boolean; reason?: string | null }) => (
    <li className="flex items-center justify-between gap-4 py-3 first:pt-0 last:pb-0">
      <div className="flex min-w-0 items-start gap-3">
        <span className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-subtle text-ink-muted">
          {channel ? <ChannelIcon channel={channel} /> : <Megaphone className="h-4 w-4" aria-hidden />}
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-ink">
            {label}
            {channel && <Badge tone={allowed ? "ok" : "bad"}>{allowed ? "Allowed" : "Not allowed"}</Badge>}
          </div>
          <div className="mt-0.5 text-[13px] text-ink-subtle">{recordedText(recorded)}</div>
          {channel && !allowed && reason && <div className="mt-0.5 text-[13px] text-ink-muted">{reason}</div>}
        </div>
      </div>
      <Switch
        checked={channel ? Boolean(recorded?.granted ?? allowed) : !promotionalOff}
        label={label}
        disabled={change.isPending}
        onChange={(granted) => change.mutate({ channel, granted })}
      />
    </li>
  );

  return (
    <div>
      <p className="mb-3 text-[13px] text-ink-muted">
        {onBehalf
          ? p.opt_in_required
            ? "Where this HCP practises, email, text and phone need their opt-in first."
            : "Contact is allowed until the HCP opts out."
          : p.opt_in_required
            ? "Where you practise, email, text and phone need your opt-in first."
            : "Contact is allowed until you opt out."}{" "}
        An opt-out applies at once, including to outreach already prepared.
      </p>
      <ErrorNote error={change.error} className="mb-3" />
      <ul className="divide-y divide-line">
        <Row channel={null} label="All promotional contact" recorded={p.promotional} allowed={!promotionalOff} />
        {p.channels.map((c: Json) => (
          <Row key={c.channel} channel={c.channel} label={c.label} recorded={c.recorded} allowed={c.allowed} reason={c.reason} />
        ))}
      </ul>
      {onBehalf && (
        <TextArea
          className="mt-4"
          label="The HCP's statement or request reference"
          hint="Required to record an opt-in (the HCP's own words, when and how) and for any change from a written request."
          rows={2}
          maxLength={500}
          value={statement}
          onChange={(e) => setStatement(e.target.value)}
        />
      )}
    </div>
  );
}

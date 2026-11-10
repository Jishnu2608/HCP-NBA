/** The meetings an HCP's representative booked with them (BIZ-01): when (in the time zone it
 *  was booked in, and the HCP's own), how, with whom and about what. The HCP accepts or
 *  declines each; a note with a decline (a reason, or a better time) goes to the
 *  representative. A scheduled meeting can be saved as a calendar file; nothing is sent.
 *  The server decides everything (GET /api/me/meetings, POST …/respond). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MaterialLinks } from "./ContentFiles";
import { CalendarDays, CalendarPlus } from "lucide-react";
import { useState } from "react";
import { api, post } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import { Badge, Button, Card, ErrorNote, ErrorState, Loading, TextArea } from "../ui";
import type { Tone } from "../ui";

const STATE: Record<string, { tone: Tone; label: string }> = {
  waiting: { tone: "warn", label: "Waiting for your answer" },
  accepted: { tone: "ok", label: "Accepted" },
  declined: { tone: "neutral", label: "You declined" },
  cancelled: { tone: "neutral", label: "Cancelled by your representative" },
  cancelled_opt_out: { tone: "neutral", label: "Cancelled: you opted out of this kind of contact" },
  held: { tone: "info", label: "Held" },
  past: { tone: "neutral", label: "Time has passed" },
};

function when(at: string, timeZone?: string) {
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/.test(at) ? at : `${at}Z`);
  return d.toLocaleString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone,
    timeZoneName: "short",
  });
}

/** The booked time in its own zone, and in the reader's when that differs. */
export function MeetingTime({ at, timeZone }: { at: string; timeZone: string | null }) {
  const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const booked = when(at, timeZone ?? "UTC");
  const mine = when(at, local);
  return (
    <div>
      <div className="text-sm font-semibold text-ink">{booked}</div>
      {timeZone && timeZone !== local && mine !== booked && (
        <div className="text-[13px] text-ink-subtle">Your time: {mine}</div>
      )}
    </div>
  );
}

function Meeting({ m }: { m: Json }) {
  const client = useQueryClient();
  const toast = useToast();
  const [declining, setDeclining] = useState(false);
  const [note, setNote] = useState("");
  const respond = useMutation({
    mutationFn: (response: "accept" | "decline") =>
      post(`/me/meetings/${m.id}/respond`, { response, note: response === "decline" ? note.trim() || null : null }),
    onSuccess: (_, response) => {
      setDeclining(false);
      setNote("");
      toast(response === "accept" ? "Meeting accepted" : "Meeting declined. Your representative has been told.");
    },
    // A meeting the representative changed meanwhile: show where it stands now.
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["my-meetings"] });
      void client.invalidateQueries({ queryKey: ["attention"] });
    },
  });
  const state = STATE[m.state] ?? { tone: "neutral" as Tone, label: m.state };
  return (
    <li className="py-4 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <MeetingTime at={m.scheduled_at} timeZone={m.timezone} />
        <Badge tone={state.tone}>{state.label}</Badge>
      </div>
      <div className="mt-1 text-[13px] text-ink-muted">
        {m.mode_label}{m.duration_minutes ? `, ${m.duration_minutes} minutes,` : ""} with {m.representative ?? "your medical representative"}
        {m.content && <> · about “{m.content.title}”</>}
        {m.requested_by_hcp && <> · you asked for this meeting</>}
      </div>
      {m.response_note && <div className="mt-1 text-[13px] text-ink-subtle">Your note: {m.response_note}</div>}
      {m.pitch && (
        <div className="mt-2 rounded-lg bg-subtle px-3 py-2 text-[13px]">
          {m.pitch.available ? (
            <>
              <span className="font-semibold text-ink">Material for this meeting: {m.pitch.title}</span>
              <MaterialLinks files={m.pitch.files} />
            </>
          ) : (
            <span className="text-ink-muted">The material planned for this meeting is no longer available.</span>
          )}
        </div>
      )}
      <ErrorNote error={respond.error} className="mt-2" />
      {m.can_respond && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {m.state !== "accepted" && (
            <Button size="sm" variant="primary" busy={respond.isPending && respond.variables === "accept"} onClick={() => respond.mutate("accept")}>
              Accept
            </Button>
          )}
          {!declining && (
            <Button size="sm" onClick={() => setDeclining(true)}>
              Decline
            </Button>
          )}
          <a
            className="inline-flex items-center gap-1.5 text-[13px] font-medium text-primary-ink hover:underline"
            href={`/api/me/meetings/${m.id}/calendar`}
            download
          >
            <CalendarPlus className="h-4 w-4" aria-hidden />
            Add to calendar
          </a>
        </div>
      )}
      {declining && (
        <div className="mt-3 space-y-2">
          <TextArea
            label="Note for your representative (optional)"
            hint="A reason, or a time that suits you better. With a note, your representative will offer another time."
            value={note}
            maxLength={500}
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="flex gap-2">
            <Button size="sm" variant="primary" busy={respond.isPending} onClick={() => respond.mutate("decline")}>
              Decline the meeting
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setDeclining(false)}>
              Keep it
            </Button>
          </div>
        </div>
      )}
    </li>
  );
}

export function MyMeetings() {
  const q = useQuery({ queryKey: ["my-meetings"], queryFn: () => api<Json>("/me/meetings") });
  if (q.isLoading) return <Loading label="Loading meetings" rows={2} />;
  if (q.error) return <ErrorState error={q.error} retry={() => void q.refetch()} title="Meetings could not be loaded" />;
  const items: Json[] = q.data?.items ?? [];
  const upcoming = items.filter((m) => ["waiting", "accepted"].includes(m.state));
  const earlier = items.filter((m) => !["waiting", "accepted"].includes(m.state)).reverse();
  if (!items.length) return null;
  return (
    <Card
      className="mb-6"
      title={
        <span className="inline-flex items-center gap-2">
          <CalendarDays className="h-4 w-4" aria-hidden />
          Meetings with your representative
        </span>
      }
      description="Accept or decline each meeting. Changing your contact preferences cancels meetings on that kind of contact."
    >
      {upcoming.length ? (
        <ul className="divide-y divide-line">
          {upcoming.map((m) => (
            <Meeting key={m.id} m={m} />
          ))}
        </ul>
      ) : (
        <p className="text-sm text-ink-muted">No upcoming meeting.</p>
      )}
      {earlier.length > 0 && (
        <details className="mt-4">
          <summary className="cursor-pointer text-[13px] font-medium text-ink-muted">Earlier and cancelled ({earlier.length})</summary>
          <ul className="mt-3 divide-y divide-line">
            {earlier.map((m) => (
              <Meeting key={m.id} m={m} />
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}

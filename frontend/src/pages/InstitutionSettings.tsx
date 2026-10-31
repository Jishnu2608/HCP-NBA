/** The institution's domains and data sharing between them (BIZ-03, GET/PUT /api/admin/institution).
 *  Administrators only. Every change needs a reason; turning sharing on needs the documented
 *  legal, contractual, consent and governance basis, written as that reason. The server
 *  validates, applies and audits; this page only collects the change. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2 } from "lucide-react";
import { useState } from "react";
import { api, put } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { useToast } from "../toast";
import { Alert, Button, Card, ErrorNote, ErrorState, LoadingRows, Switch, TextArea, fmtDateTime } from "../ui";

type Draft = { care: boolean; pharma: boolean; care_data_for_pharma: boolean; pharma_data_for_care: boolean };

const SHARING_HINT: Record<string, string> = {
  care_data_for_pharma:
    "De-identified adherence of an HCP's consenting patients (groups of at least the minimum size) on the representative's HCP 360 and in HCP recommendations.",
  pharma_data_for_care: "An HCP's engagement with approved pharma education, shown to the care team as context.",
};

function lastChange(c: Json | null) {
  if (!c) return "Default: never changed";
  return `Changed ${fmtDateTime(c.at)}${c.by ? ` by ${c.by}` : ""}: ${c.reason}`;
}

export function InstitutionSettings() {
  const client = useQueryClient();
  const toast = useToast();
  const { refresh } = useAuth();
  const q = useQuery({ queryKey: ["institution"], queryFn: () => api<Json>("/admin/institution") });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [reason, setReason] = useState("");
  const save = useMutation({
    mutationFn: (d: Draft) =>
      put("/admin/institution", {
        domains: { care: d.care, pharma: d.pharma },
        care_data_for_pharma: d.care_data_for_pharma,
        pharma_data_for_care: d.pharma_data_for_care,
        reason,
      }),
    onSuccess: (data) => {
      client.setQueryData(["institution"], data);
      setDraft(null);
      setReason("");
      toast("Institution settings saved and recorded in the audit log.");
      // Permissions follow the enabled domains: re-read the account and everything shown.
      void refresh();
      void client.invalidateQueries();
    },
  });
  if (q.isLoading) return <LoadingRows rows={4} />;
  if (q.error) return <ErrorState error={q.error} retry={() => void q.refetch()} title="Institution settings could not be loaded" />;
  const s: Json = q.data;
  if (!s?.domains) return null;
  const current: Draft = {
    care: s.domains.care,
    pharma: s.domains.pharma,
    care_data_for_pharma: s.care_data_for_pharma,
    pharma_data_for_care: s.pharma_data_for_care,
  };
  const d = draft ?? current;
  const both = d.care && d.pharma;
  const set = (patch: Partial<Draft>) => {
    const next = { ...d, ...patch };
    // Switching a domain off ends sharing in both directions (the server does the same).
    if (!(next.care && next.pharma)) Object.assign(next, { care_data_for_pharma: false, pharma_data_for_care: false });
    setDraft(next);
  };
  const changed = JSON.stringify(d) !== JSON.stringify(current);
  const turningOn = (d.care_data_for_pharma && !current.care_data_for_pharma) || (d.pharma_data_for_care && !current.pharma_data_for_care);
  const row = (key: keyof Draft, label: string, hint: string, lc: Json | null, disabled = false) => (
    <li className="flex items-start justify-between gap-4 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0">
        <div className="text-sm font-semibold text-ink">{label}</div>
        <div className="mt-0.5 text-[13px] text-ink-muted">{hint}</div>
        <div className="mt-0.5 text-xs text-ink-subtle">{lastChange(lc)}</div>
      </div>
      <Switch checked={d[key]} label={label} disabled={disabled || save.isPending} onChange={(on) => set({ [key]: on } as Partial<Draft>)} />
    </li>
  );
  return (
    <Card
      className="mt-6"
      title={
        <span className="inline-flex items-center gap-2">
          <Building2 className="h-4 w-4" aria-hidden /> Institution
        </span>
      }
      description="One institutional customer per deployment. A switched-off domain's pages and API close for every account. No data crosses between the domains unless turned on here."
    >
      <ul className="divide-y divide-line">
        {row("care", "Care domain", "Patients, care managers, care coordination and adherence.", s.last_change.domains)}
        {row("pharma", "Pharma business domain", "Representatives, MLR, HCP engagement, meetings and the CRM hand-off.", s.last_change.domains)}
        {row("care_data_for_pharma", s.labels.sharing.care_data_for_pharma, SHARING_HINT.care_data_for_pharma, s.last_change.care_data_for_pharma, !both)}
        {row("pharma_data_for_care", s.labels.sharing.pharma_data_for_care, SHARING_HINT.pharma_data_for_care, s.last_change.pharma_data_for_care, !both)}
      </ul>
      {!both && <p className="mt-3 text-[13px] text-ink-subtle">Data sharing needs both domains enabled.</p>}
      {changed && (
        <div className="mt-4 space-y-3">
          {turningOn && (
            <Alert tone="warn" title="Sharing needs a documented basis">
              Name the legal, contractual, consent and governance basis (for example the agreement reference and who approved
              it). Patient consent or de-identification alone is not enough.
            </Alert>
          )}
          <TextArea
            label="Reason (recorded in the audit log)"
            hint="At least 10 characters."
            rows={2}
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          <ErrorNote error={save.error} />
          <div className="flex gap-2">
            <Button variant="primary" disabled={reason.trim().length < 10} busy={save.isPending} onClick={() => save.mutate(d)}>
              Save
            </Button>
            <Button variant="ghost" onClick={() => setDraft(null)}>
              Cancel
            </Button>
          </div>
        </div>
      )}
    </Card>
  );
}

// The governed hand-off to a CRM or marketing-automation system (GET /api/integration/crm/*).
// Read-only: approved recommendations in the reader's own scope, with delivery, outcome and
// what the HCP did next; or (HCP work feed) the HCP requests, follow-ups and meetings. Fixed
// field maps; every preview and download is audited on the server.
import { useQuery } from "@tanstack/react-query";
import { Download, FileJson, ShieldCheck, Table2 } from "lucide-react";
import { useState } from "react";
import { api, query } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { P } from "../permissions";
import {
  Alert,
  Badge,
  Card,
  DataTable,
  EmptyState,
  ErrorNote,
  ErrorState,
  LoadingRows,
  PageHeader,
  Select,
  StatusBadge,
  TextField,
  Toolbar,
  fmtDate,
  fmtDateTime,
} from "../ui";
import { BentoSplit } from "../layout";

const PREVIEW_ROWS = 50;

/** What the HCP did after a delivery, in a few words (codes come from the server). */
function nextStep(r: Json): string {
  const parts: string[] = [];
  if (r.hcp_intent_label) parts.push(r.hcp_intent_label);
  if (r.meeting_status) {
    const answer = r.meeting_hcp_response ? `, ${r.meeting_hcp_response} by the HCP` : "";
    parts.push(`meeting ${r.meeting_status}${r.meeting_at ? ` ${fmtDateTime(r.meeting_at)}` : ""}${answer}`);
  }
  if (r.follow_up_status) parts.push(`follow-up ${r.follow_up_status}${r.follow_up_due ? ` (due ${fmtDate(r.follow_up_due)})` : ""}`);
  return parts.join(" · ") || "—";
}

const KIND_LABEL: Record<string, string> = { hcp_request: "HCP request", follow_up: "Follow-up", meeting: "Meeting" };

export function HandoffPage() {
  const { can } = useAuth();
  const today = new Date().toISOString().slice(0, 10);
  const monthAgo = new Date(Date.now() - 30 * 864e5).toISOString().slice(0, 10);
  const [feed, setFeed] = useState<"recommendations" | "hcp_work">("recommendations");
  const [targetType, setTargetType] = useState("");
  const [status, setStatus] = useState("");
  const [since, setSince] = useState(monthAgo);
  const [until, setUntil] = useState(today);
  const [requested, setRequested] = useState<Record<string, string> | null>(null);
  const fieldMap = useQuery({ queryKey: ["crm-field-map"], queryFn: () => api("/integration/crm/field-map") });
  const work = feed === "hcp_work";
  // The HCP work feed exists for accounts that work HCPs (or see them all).
  const hcpWorker = can(P.HCP_READ_ASSIGNED) || can(P.HCP_READ_ALL);
  const params: Record<string, string> = work ? { feed, status, since, until } : { target_type: targetType, status, since, until };
  const preview = useQuery({
    queryKey: ["crm-preview", requested],
    queryFn: () => api(`/integration/crm/records${query({ ...requested!, limit: 1000 })}`),
    enabled: requested !== null,
  });
  const audiences =
    can(P.NBA_READ_ALL) || (can(P.NBA_READ_HCP_ASSIGNED) && can(P.NBA_READ_PATIENT_ASSIGNED))
      ? ["", "HCP", "PATIENT"]
      : null;
  const downloadUrl = (format: "csv" | "json") =>
    `/api/integration/crm/records${query({ ...params, limit: 5000, format })}`;
  const d: Json | undefined = preview.data;

  return (
    <>
      <PageHeader
        title="CRM hand-off"
        subtitle="Approved recommendations and their delivery outcomes, in the fixed format a CRM or marketing-automation system would read. Nothing is sent anywhere from here: you preview or download, and every request is recorded in the audit log."
      />
      <BentoSplit
        ratio="8/4"
        className="mb-6"
        main={
          <>
            <Card
              title="Export"
              description={
                work
                  ? "HCP requests, follow-ups and meetings changed in the date range, for the HCPs in your scope."
                  : "Recommendations approved in the date range, within your own scope."
              }
            >
              <Toolbar>
                {hcpWorker && (
                  <Select
                    label="Feed"
                    value={feed}
                    onChange={(e) => {
                      setFeed(e.target.value as typeof feed);
                      setStatus("");
                      setRequested(null);
                    }}
                  >
                    <option value="recommendations">Recommendations</option>
                    <option value="hcp_work">HCP work (requests, follow-ups, meetings)</option>
                  </Select>
                )}
                {audiences && !work && (
                  <Select label="Audience" value={targetType} onChange={(e) => setTargetType(e.target.value)}>
                    <option value="">HCPs and patients</option>
                    <option value="HCP">HCPs</option>
                    <option value="PATIENT">Patients</option>
                  </Select>
                )}
                {work ? (
                  <Select label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
                    <option value="">Any status</option>
                    <option value="open">Open</option>
                    <option value="scheduled">Scheduled</option>
                    <option value="done">Done</option>
                    <option value="cancelled">Cancelled</option>
                  </Select>
                ) : (
                  <Select label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
                    <option value="">Approved, sent or responded</option>
                    <option value="approved">Approved, not yet sent</option>
                    <option value="sent">Sent, no response yet</option>
                    <option value="responded">Responded</option>
                  </Select>
                )}
                <TextField label="From" type="date" value={since} max={until} onChange={(e) => setSince(e.target.value)} />
                <TextField label="To" type="date" value={until} min={since} max={today} onChange={(e) => setUntil(e.target.value)} />
              </Toolbar>
              <div className="mt-4 flex flex-wrap gap-2">
                <button
                  type="button"
                  className="inline-flex items-center gap-2 rounded-[10px] bg-primary px-3.5 py-2 text-sm font-semibold text-on-primary hover:bg-primary-hover focus-visible:outline-2 focus-visible:outline-offset-2"
                  onClick={() => setRequested({ ...params })}
                >
                  <Table2 className="h-4 w-4" aria-hidden /> Preview
                </button>
                <a
                  href={downloadUrl("csv")}
                  download
                  className="inline-flex items-center gap-2 rounded-[10px] px-3.5 py-2 text-sm font-semibold text-ink ring-1 ring-line hover:bg-subtle"
                >
                  <Download className="h-4 w-4" aria-hidden /> Download CSV
                </a>
                <a
                  href={downloadUrl("json")}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-2 rounded-[10px] px-3.5 py-2 text-sm font-semibold text-ink ring-1 ring-line hover:bg-subtle"
                >
                  <FileJson className="h-4 w-4" aria-hidden /> Open JSON
                </a>
              </div>
            </Card>
          </>
        }
        aside={
          <>
            <Alert tone="info" icon={<ShieldCheck className="h-4 w-4" />} title="What never leaves the engine">
              Names, dates of birth, contact details, conditions, medicine names, adherence figures, rationale text and the
              delivered wording. A patient's response is reduced to engaged, no response or declined; patients appear only
              under their pseudonymous id. From HCP work only codes, dates and statuses leave: never a representative's
              purpose or notes, or an HCP's own note.
            </Alert>
          </>
        }
      />
      {requested && (
        <Card
          className="mb-6"
          title="Preview"
          description={
            d ? `${d.count} record${d.count === 1 ? "" : "s"}${d.count > PREVIEW_ROWS ? `, first ${PREVIEW_ROWS} shown` : ""}${d.truncated ? " (limit reached: narrow the range)" : ""}.` : undefined
          }
        >
          {preview.isLoading ? (
            <LoadingRows rows={5} />
          ) : preview.error ? (
            <ErrorNote error={preview.error} />
          ) : d.count === 0 ? (
            <EmptyState
              title={d.feed === "hcp_work" ? "No HCP work changed in this range" : "No approved recommendations in this range"}
              icon={<Table2 className="h-5 w-5" />}
            >
              {d.feed === "hcp_work" ? "Requests, follow-ups and meetings for the HCPs in your scope appear here." : "Only recommendations a person approved are handed off."}
            </EmptyState>
          ) : d.feed === "hcp_work" ? (
            <DataTable
              columns={[
                { key: "id", header: "Record", primary: true, cell: (r: Json) => <span className="tabular">{r.record_id}</span> },
                { key: "h", header: "HCP", cell: (r: Json) => <span className="tabular">{r.hcp_id}</span> },
                { key: "k", header: "Kind", cell: (r: Json) => `${KIND_LABEL[r.kind] ?? r.kind}${r.created_by === "hcp" ? " · from the HCP" : ""}` },
                { key: "s", header: "Status", cell: (r: Json) => `${r.status}${r.outcome ? ` · ${r.outcome}` : ""}` },
                {
                  key: "w",
                  header: "When",
                  cell: (r: Json) => (r.meeting_at ? `${fmtDateTime(r.meeting_at)}${r.meeting_mode ? ` · ${r.meeting_mode}` : ""}` : r.due_date ? `Due ${fmtDate(r.due_date)}` : "—"),
                },
                { key: "a", header: "HCP answer", cell: (r: Json) => r.hcp_response ?? "—" },
                { key: "n", header: "Recommendation", cell: (r: Json) => <span className="tabular">{r.recommendation_record ?? "—"}</span> },
              ]}
              rows={d.records.slice(0, PREVIEW_ROWS)}
              rowKey={(r) => r.record_id}
              caption="HCP work records preview"
            />
          ) : (
            <DataTable
              columns={[
                { key: "id", header: "Record", primary: true, cell: (r: Json) => <span className="tabular">{r.record_id}</span> },
                { key: "t", header: "Target", cell: (r: Json) => <span className="tabular">{r.target_id}</span> },
                {
                  key: "a",
                  header: "Action",
                  cell: (r: Json) =>
                    `${r.action_label} · ${r.channel}${r.content_classification === "promotional" ? ` · promotional${r.product_code ? ` (${r.product_code})` : ""}` : ""}`,
                },
                { key: "c", header: "Content", cell: (r: Json) => <span className="tabular">{r.content_id} v{r.content_version}</span> },
                { key: "s", header: "Status", cell: (r: Json) => <StatusBadge status={r.status} /> },
                { key: "d", header: "Approved", cell: (r: Json) => fmtDateTime(r.approved_at) },
                { key: "o", header: "Outcome", cell: (r: Json) => r.outcome ?? "—" },
                { key: "n", header: "Next step", cell: (r: Json) => (r.target_type === "HCP" ? nextStep(r) : "—") },
                { key: "x", header: "Data", cell: (r: Json) => (r.synthetic ? <Badge>Synthetic</Badge> : <Badge tone="info">Real</Badge>) },
              ]}
              rows={d.records.slice(0, PREVIEW_ROWS)}
              rowKey={(r) => r.record_id}
              caption="Hand-off records preview"
            />
          )}
        </Card>
      )}
      <Card
        title={work ? "Field map: HCP work" : "Field map"}
        description="The contract a CRM connector would implement: one tile per field."
      >
        {fieldMap.isLoading ? (
          <LoadingRows rows={6} />
        ) : fieldMap.error ? (
          <ErrorState error={fieldMap.error} retry={() => void fieldMap.refetch()} title="The field map could not be loaded" />
        ) : (
          <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {(work ? fieldMap.data.hcp_work_fields : fieldMap.data.fields).map((f: Json) => (
              <li key={f.name} className="min-w-0 rounded-lg border border-line bg-subtle/40 px-3.5 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <code className="text-[13px] font-semibold text-ink">{f.name}</code>
                  <span className="text-xs text-ink-subtle">{f.type}</span>
                  {f.hcp_only && <Badge>HCP only</Badge>}
                </div>
                <div className="mt-0.5 text-[13px] text-ink-muted">{f.description}</div>
                <div className="mt-1 text-xs text-ink-subtle">Typical CRM use: {f.crm_use}</div>
              </li>
            ))}
          </ul>
        )}
        {fieldMap.data && (
          <p className="mt-4 text-xs text-ink-subtle">
            Up to {fieldMap.data.max_rows} records and {fieldMap.data.max_range_days} days per request. Times are UTC.
            Today: {fmtDate(today)}.
          </p>
        )}
      </Card>
    </>
  );
}

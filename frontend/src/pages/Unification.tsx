// Identity resolution, demonstrated (GET /api/unification): synthetic upstream records matched to
// HCP profiles, or to patient records, by fixed rules. Nothing here changes a profile; records
// that are not a clear match are held, never merged. A data steward (an administrator) may
// accept such a record onto one of its candidates, or reject it; the decision is stored,
// audited and can be reopened (2026-11-08).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database, GitMerge, ListChecks } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, post } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { P } from "../permissions";
import { useToast } from "../toast";
import {
  Alert,
  Badge,
  Button,
  DataTable,
  ErrorNote,
  ErrorState,
  KpiGrid,
  LoadingRows,
  PageHeader,
  Segmented,
  Select,
  Stat,
  fmtDateTime,
  num,
  pct,
} from "../ui";
import type { Tone } from "../ui";
import { BentoCard, BentoGrid } from "../layout";

type Domain = "hcp" | "patient";

const STATUS_TONE: Record<string, Tone> = {
  merged: "ok",
  review: "warn",
  ambiguous: "bad",
  unmatched: "neutral",
  steward_merged: "ok",
  steward_rejected: "neutral",
};

const DECIDABLE = ["review", "ambiguous", "unmatched"];

function received(m: Json, domain: Domain) {
  if (domain === "hcp") {
    return `${m.name_in_source}${m.state ? `, ${m.state}` : ""}${m.npi_in_source ? ` · NPI ${m.npi_in_source}` : ""}`;
  }
  const born = m.birth_year ? `born ${m.birth_year}${m.date_of_birth_given ? "" : " (year only)"}` : "no birth date";
  return `${m.name_in_source} · ${born}${m.state ? ` · ${m.state}` : ""}${m.zip3 ? ` · ZIP ${m.zip3}xx` : ""}`;
}

function StewardActions({ m, domain }: { m: Json; domain: Domain }) {
  const client = useQueryClient();
  const toast = useToast();
  const [target, setTarget] = useState<string>(m.candidates[0] ?? "");
  const key = { domain, source: m.source, source_key: m.source_key };
  const act = useMutation({
    mutationFn: (v: { path: string; body: Json; message: string }) => post(v.path, v.body),
    onSuccess: (data, v) => {
      client.setQueryData(["unification", domain], data);
      toast(v.message);
    },
  });
  if (m.status.startsWith("steward_")) {
    return (
      <div className="space-y-1">
        <div className="text-[13px] text-ink-subtle">
          {m.decided_by ? `By ${m.decided_by}` : "Decided"} {m.decided_at ? `· ${fmtDateTime(m.decided_at)}` : ""}
        </div>
        <Button
          size="sm"
          variant="ghost"
          busy={act.isPending}
          onClick={() => act.mutate({ path: "/unification/decisions/reopen", body: key, message: "Decision removed. The rules' result applies again." })}
        >
          Reopen
        </Button>
        <ErrorNote error={act.error} />
      </div>
    );
  }
  if (!DECIDABLE.includes(m.status)) return null;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {m.candidates.length > 1 && (
          <Select label={`Candidate for ${m.source_key}`} className="w-36" value={target} onChange={(e) => setTarget(e.target.value)}>
            {m.candidates.map((id: string) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </Select>
        )}
        {m.candidates.length > 0 && (
          <Button
            size="sm"
            variant="primary"
            busy={act.isPending && act.variables?.body.decision === "accepted"}
            onClick={() =>
              act.mutate({
                path: "/unification/decisions",
                body: { ...key, decision: "accepted", target_id: target },
                message: `${m.source_key} accepted onto ${target}. The profile itself is unchanged.`,
              })
            }
          >
            Accept
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          busy={act.isPending && act.variables?.body.decision === "rejected"}
          onClick={() => act.mutate({ path: "/unification/decisions", body: { ...key, decision: "rejected" }, message: `${m.source_key} rejected.` })}
        >
          Reject
        </Button>
      </div>
      {m.stale_decision && <div className="text-[13px] text-warn">An earlier decision no longer fits this record and is not applied.</div>}
      <ErrorNote error={act.error} />
    </div>
  );
}

export function UnificationPage() {
  const { can } = useAuth();
  const domains: Domain[] = [...(can(P.HCP_READ_ALL) ? (["hcp"] as Domain[]) : []), ...(can(P.PATIENT_READ_ALL) ? (["patient"] as Domain[]) : [])];
  const [domain, setDomain] = useState<Domain>(domains[0] ?? "hcp");
  const q = useQuery({ queryKey: ["unification", domain], queryFn: () => api<Json>(`/unification?domain=${domain}`) });
  const switcher =
    domains.length > 1 ? (
      <Segmented
        label="Records"
        value={domain}
        onChange={(v) => setDomain(v as Domain)}
        options={[
          { value: "hcp", label: "HCPs" },
          { value: "patient", label: "Patients" },
        ]}
      />
    ) : null;
  const header = (
    <PageHeader
      title="Data unification"
      subtitle="How records from upstream systems resolve to one profile. A demonstration on synthetic feeds: profiles are never changed here, and nothing uncertain is merged unless a data steward decides it."
      action={switcher}
    />
  );
  if (q.isLoading)
    return (
      <>
        {header}
        <LoadingRows rows={6} />
      </>
    );
  if (q.error)
    return (
      <>
        {header}
        <ErrorState error={q.error} retry={() => void q.refetch()} variant="page" title="Unification could not be loaded" />
      </>
    );
  const d: Json = q.data!;
  const total = (...statuses: string[]) => d.sources.reduce((sum: number, s: Json) => sum + statuses.reduce((n, st) => n + (s.counts[st] ?? 0), 0), 0);
  const profile = domain === "hcp" ? "profile" : "patient record";
  return (
    <>
      {header}
      <Alert tone="info" title="Synthetic sources" className="mb-6">
        {domain === "hcp"
          ? `The CRM account list and pharmacy-claims prescriber file are generated from the synthetic HCP profiles with the imperfections real feeds have (missing NPIs, "LAST, First" names, initials, referral-style records), plus prescribers the system does not know. Invited HCPs registered directly and have no upstream records.`
          : `The health plan eligibility file and pharmacy claims member file are generated from the synthetic patients with the imperfections real feeds have ("LAST, First" names, initials, a birth year without the day, missing ZIP codes), plus members the system does not know. Names are masked and only the birth year and first three ZIP digits are shown. Real patients have no upstream records.`}
      </Alert>
      <KpiGrid>
        <Stat label="Records" value={num(d.records)} hint={`${d.sources.length} sources`} icon={<Database className="h-4 w-4" aria-hidden />} />
        <Stat
          label="Merged"
          value={num(total("merged", "steward_merged"))}
          hint={`${d.profiles_with_merged_sources} of ${d.profiles} ${profile}s`}
          tone="brand"
          icon={<GitMerge className="h-4 w-4" aria-hidden />}
        />
        <Stat label="Held or ambiguous" value={num(total("review", "ambiguous"))} hint="for a data steward" />
        <Stat label="Decided by a steward" value={num(total("steward_merged", "steward_rejected"))} hint={`unmatched: ${num(total("unmatched"))}`} />
      </KpiGrid>
      <BentoGrid>
        <BentoCard span="half" icon={<ListChecks />} title="Matching rules" description={`Applied in order; the first rule that finds a ${profile} decides.`}>
          <ol className="space-y-3 text-sm">
            {d.rules.map((r: Json) => (
              <li key={r.rule} className="flex items-start justify-between gap-3">
                <span>
                  <span className="font-semibold text-ink">{r.rule}</span> <span className="text-ink-muted">{r.label}</span>
                </span>
                <Badge tone={STATUS_TONE[r.status]} className="shrink-0">
                  {d.status_labels[r.status]} · {pct(r.confidence)}
                </Badge>
              </li>
            ))}
            <li className="flex items-start justify-between gap-3">
              <span className="text-ink-muted">Any rule that fits more than one {profile}</span>
              <Badge tone="bad" className="shrink-0">
                Ambiguous: never merged
              </Badge>
            </li>
          </ol>
        </BentoCard>
        <BentoCard span="half" icon={<Database />} title="By source">
          <ul className="space-y-4">
            {d.sources.map((s: Json) => (
              <li key={s.source}>
                <div className="text-sm font-semibold text-ink">{s.label}</div>
                <div className="mt-1.5 flex flex-wrap gap-2">
                  {Object.entries(s.counts as Record<string, number>)
                    .filter(([, n]) => n > 0)
                    .map(([status, n]) => (
                      <Badge key={status} tone={STATUS_TONE[status]}>
                        {d.status_labels[status].split(":")[0]} {n}
                      </Badge>
                    ))}
                </div>
              </li>
            ))}
          </ul>
        </BentoCard>
        <BentoCard
          span="full"
          icon={<GitMerge />}
          title="Records not merged by the rules"
          description={`What a data steward looks at. Accept a record onto one of its candidate ${profile}s, or reject it; every decision is audited and can be reopened.`}
        >
          <DataTable
            columns={[
              { key: "k", header: "Record", primary: true, cell: (m: Json) => <span className="tabular">{m.source_key}</span> },
              { key: "s", header: "Source", hideOnMobile: true, cell: (m: Json) => m.source_label },
              { key: "n", header: "As received", cell: (m: Json) => received(m, domain) },
              {
                key: "st",
                header: "Result",
                cell: (m: Json) => (
                  <div className="space-y-1">
                    <Badge tone={STATUS_TONE[m.status]}>{m.status_label}</Badge>
                    {m.rule_status && <div className="text-[13px] text-ink-subtle">Rules: {d.status_labels[m.rule_status].split(":")[0]}</div>}
                  </div>
                ),
              },
              { key: "r", header: "Rule", hideOnMobile: true, cell: (m: Json) => m.rule_label ?? "No rule matched" },
              {
                key: "c",
                header: "Candidates",
                cell: (m: Json) =>
                  m.candidates.length ? (
                    <span className="flex flex-wrap gap-x-2">
                      {m.candidates.map((id: string) => (
                        <Link key={id} to={`/${domain === "hcp" ? "hcps" : "patients"}/${id}`} className="tabular text-primary-ink underline">
                          {id}
                        </Link>
                      ))}
                    </span>
                  ) : (
                    "—"
                  ),
              },
              { key: "a", header: "Steward", cell: (m: Json) => <StewardActions m={m} domain={domain} /> },
            ]}
            rows={d.exceptions}
            rowKey={(m) => `${m.source}:${m.source_key}`}
            caption="Upstream records that the rules did not merge"
          />
        </BentoCard>
      </BentoGrid>
    </>
  );
}

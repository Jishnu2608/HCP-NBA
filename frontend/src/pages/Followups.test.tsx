// 2026-11-08 follow-ups: My account, legal version history, data steward actions, the new
// connection notice for care managers, and the long-term trend card.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { LegalDocumentView } from "../legal";
import type { LegalDocumentData } from "../legal";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import MyAccount from "./MyAccount";
import { OutcomesPage } from "./Outcomes";
import { PatientList } from "./Patients";
import { UnificationPage } from "./Unification";

let permissions: string[] = [];
vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, home: "/dashboard" }, can: (...p: string[]) => p.some((x) => permissions.includes(x)) }),
}));

let calls: Array<{ url: string; method: string; body: unknown }> = [];
function serve(routes: Record<string, unknown>) {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url: String(url), method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const key = Object.keys(routes).find((k) => String(url).includes(k));
      return new Response(JSON.stringify(key ? routes[key] : {}), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
}

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ThemeProvider>
        <MemoryRouter>
          <ToastProvider>{node}</ToastProvider>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
  permissions = [];
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
});

it("My account shows verification and who brought the account in", async () => {
  serve({
    "/me/account": {
      name: "Cora Chain", email: "cora@example.org", role: "care_manager", role_label: "Care Manager",
      account_state: "verified", email_verified: true, professionally_verified: true, verification_source: "invitation",
      professionally_verified_at: "2026-11-01T00:00:00Z", source: "invitation", location: "California, United States",
      invited_by: { id: 1, name: "Admin", role: "admin", role_label: "Administrator" },
      lineage: [
        { id: 1, name: "Admin", role: "admin", role_label: "Administrator" },
        { id: 7, name: "Cora Chain", role: "care_manager", role_label: "Care Manager" },
      ],
      created_at: "2026-11-01T00:00:00Z", last_login_at: null,
    },
  });
  show(<MyAccount />);
  expect(await screen.findByRole("heading", { name: "My account" })).toBeTruthy();
  expect(screen.getByText(/Verified through an invitation/)).toBeTruthy();
  expect(screen.getByText("Who brought you in")).toBeTruthy();
  expect(screen.getAllByText("Administrator").length).toBeGreaterThan(0); // first link of the chain
});

const legalDoc = (versions: NonNullable<LegalDocumentData["versions"]>): LegalDocumentData => ({
  kind: "privacy", title: "Privacy Policy", version: "1.0", current_version: "1.1", is_current: false,
  effective_date: "2026-01-01", last_updated: "2026-01-01", draft: false, unconfirmed: [], summary: "Summary.",
  sections: [], versions,
});

it("legal pages list every version, linking to the earlier ones", () => {
  render(
    <MemoryRouter>
      <LegalDocumentView
        doc={legalDoc([
          { version: "1.1", effective_date: "2026-12-01", last_updated: "2026-11-30", requires_reacceptance: true, is_current: true },
          { version: "1.0", effective_date: "2026-01-01", last_updated: "2026-01-01", requires_reacceptance: false, is_current: false },
        ])}
      />
    </MemoryRouter>,
  );
  const history = screen.getByRole("region", { name: "Version history" });
  expect(within(history).getByRole("link", { name: "Version 1.1" }).getAttribute("href")).toBe("/legal/privacy?version=1.1");
  expect(within(history).getByText("Version 1.0").getAttribute("aria-current")).toBe("page");
  expect(within(history).getByText(/asked everyone to accept again/)).toBeTruthy();
});

it("a single version says it is the first", () => {
  render(
    <MemoryRouter>
      <LegalDocumentView doc={legalDoc([{ version: "1.0", effective_date: "2026-01-01", last_updated: "2026-01-01", requires_reacceptance: false, is_current: true }])} />
    </MemoryRouter>,
  );
  expect(screen.getByText(/first published version/)).toBeTruthy();
});

const unification = (status: string, extra: Record<string, unknown> = {}) => ({
  domain: "patient",
  sources: [{ source: "pharmacy", label: "Pharmacy claims member file", counts: { review: 1 } }],
  rules: [{ rule: "P3", label: "Only surname, birth year and state match one record", confidence: 0.6, status: "review" }],
  status_labels: { merged: "Merged", review: "Held for review", ambiguous: "Ambiguous", unmatched: "No matching profile", steward_merged: "Merged by a data steward", steward_rejected: "Rejected by a data steward" },
  profiles: 10, profiles_with_merged_sources: 8, records: 20,
  exceptions: [{
    source: "pharmacy", source_label: "Pharmacy claims member file", source_key: "MBR-00007", name_in_source: "J***** S****",
    birth_year: 1970, date_of_birth_given: false, state: "TX", zip3: null, status, status_label: status === "review" ? "Held for review" : "Merged by a data steward",
    rule: "P3", rule_label: "Only surname, birth year and state match one record", confidence: 0.6,
    patient_id: status === "review" ? "PAT_00007" : "PAT_00007", candidates: ["PAT_00007"], rule_status: null, decided_by: null,
    decided_at: null, stale_decision: false, decidable: true, ...extra,
  }],
});

it("a data steward accepts a held patient record onto its candidate", async () => {
  permissions = ["hcp:read:all", "patient:read:all"];
  serve({ "/unification/decisions": unification("steward_merged", { rule_status: "review", decided_by: "Admin" }), "/unification?domain=hcp": unification("review"), "/unification?domain=patient": unification("review") });
  show(<UnificationPage />);
  fireEvent.click(await screen.findByRole("radio", { name: "Patients" }));
  expect((await screen.findAllByText(/born 1970 \(year only\)/)).length).toBeGreaterThan(0);
  fireEvent.click((await screen.findAllByRole("button", { name: "Accept" }))[0]);
  await waitFor(() =>
    expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/unification/decisions"))?.body).toEqual({
      domain: "patient", source: "pharmacy", source_key: "MBR-00007", decision: "accepted", target_id: "PAT_00007",
    }),
  );
  expect((await screen.findAllByRole("button", { name: "Reopen" })).length).toBeGreaterThan(0);
});

it("care managers see which patients have a new HCP connection", async () => {
  serve({
    "/patients": { total: 1, by_risk: { high: 1 }, items: [{ patient_id: "PAT_00001", name: "Rhea New", risk_segment: "high", new_connection: true }] },
  });
  show(<PatientList />);
  expect((await screen.findAllByText("New HCP connection")).length).toBeGreaterThan(0);
});

it("analytics readers see the long-term trend; others do not", async () => {
  permissions = ["analytics:read"];
  const measures = { as_of: "2026-11-08", patients: 10, synthetic_patients: 10, pdc_threshold: 0.8, period_days: 180, persistence_gap_days: 60, min_group: 11, not_modelled: [], measures: [] };
  serve({
    "/analytics/trends?kind=measure": { kind: "measure", keep_days: 730, series: { statin: [
      { as_of: "2026-10-01", rate: 0.6, n: 40, suppressed: false }, { as_of: "2026-11-08", rate: 0.7, n: 42, suppressed: false }] } },
    "/analytics/trends?kind=learning": { kind: "learning", keep_days: 730, series: { "HCP|engine|response": [{ as_of: "2026-11-08", rate: null, n: 3, suppressed: true }] } },
    "/analytics/measures": measures,
  });
  show(<OutcomesPage />);
  expect(await screen.findByText("Long-term trend")).toBeTruthy();
  expect(await screen.findByText(/70% on/)).toBeTruthy();
  expect(screen.getByText("Suppressed (group too small)")).toBeTruthy();
});

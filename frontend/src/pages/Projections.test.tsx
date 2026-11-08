import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { Projections } from "./Projections";

const WARNING =
  "Projection based on synthetic data and stated simulation assumptions. Results describe simulated software behaviour and are not clinical evidence or proof of real-world effectiveness.";
const BAND = "Observed range across simulation seeds (minimum–maximum)";

const OPTIONS = {
  horizons: [30, 60, 90],
  default_horizon: 30,
  seeds: { min: 3, max: 10, default: [11, 22, 33] },
  max_alternatives: 4,
  templates: [
    { key: "no_outreach", name: "No outreach", description: "Nothing is sent." },
    { key: "review_capacity", name: "Limited review capacity", description: "Fixed reviews per day." },
  ],
  policies: ["approve_all_eligible", "capacity_limited", "none"],
  capacity: { roles: ["care_manager", "medical_rep"], min: 1, max: 500, default: 20 },
  behaviour: {
    defaults: { response_multiplier: 1, refill_multiplier: 1, checkin_mean: 0.7, reminder_uplift: 0 },
    bounds: { response_multiplier: [0.5, 1.5], refill_multiplier: [0.5, 1.5], checkin_mean: [0.3, 0.95], reminder_uplift: [0, 0.3] },
    uplift_label: "Hypothetical uplift (assumption)",
    checkin_model: { distribution: "beta", kappa: 10, parameters_at_default: [7, 3] },
  },
  engine: {},
  routing: { remote_care: ["as_configured", "off"], max_blocked_countries: 20 },
  synthetic_patients: 300,
  warning: WARNING,
  band_label: BAND,
};
const RUN = {
  id: 7, status: "succeeded", requested_by: "Admin", created_at: "2026-11-08T09:00:00", horizon_days: 30,
  seeds: [1, 2, 3], scenario_count: 2, runtime_seconds: 140, estimated_seconds: 150, retention_age_days: 0,
  engine_version: "f10-4", config_version: "abc", assumptions_version: "1", snapshot_digest: "def", start_date: "2026-11-08",
};
const DETAIL = {
  run: RUN,
  warning: WARNING,
  band_label: BAND,
  seed_warning: "Few seeds: the observed range is based on only 3 runs and says little about uncertainty. It is not a confidence or prediction interval.",
  no_clear_difference_label: "No clear difference",
  assumptions: {
    behaviour_model: "Invented traits.",
    checkin_model: { parameters: [7, 3], mean: 0.7, kappa: 10, applies_to: "planned patients", note: "A simulation assumption." },
    reminder_uplift: { default: 0, label: "Hypothetical uplift (assumption)" },
    review_policies: { mlr: "the sandbox never approves or rejects MLR content" },
  },
  metrics: [
    { key: "outreach_sends", label: "Outreach sent in the sandbox", classification: "observed", aggregation: "sum" },
    { key: "simulated_mean_pdc", label: "Simulated adherence (assumption-driven)", classification: "simulated", aggregation: "last" },
  ],
  scenarios: [
    { id: 1, position: 0, name: "Current configuration", is_baseline: true, overrides: {}, staffing: null,
      summary: [{ metric: "outreach_sends", mean: 40, observed_min: 38, observed_max: 42, baseline_delta: null, no_clear_difference: null }] },
    { id: 2, position: 1, name: "No outreach", is_baseline: false, overrides: {}, staffing: null,
      summary: [{ metric: "outreach_sends", mean: 0, observed_min: 0, observed_max: 0, baseline_delta: -40, no_clear_difference: false }] },
  ],
};
const SERIES = {
  metric: "outreach_sends", label: "Outreach sent in the sandbox", classification: "observed", band_label: BAND,
  scenarios: [
    { scenario_id: 1, name: "Current configuration", is_baseline: true, points: [{ day: 1, mean: 30, min: 29, max: 31 }, { day: 2, mean: 3, min: 2, max: 4 }] },
    { scenario_id: 2, name: "No outreach", is_baseline: false, points: [{ day: 1, mean: 0, min: 0, max: 0 }, { day: 2, mean: 0, min: 0, max: 0 }] },
  ],
};

let calls: Array<{ method: string; path: string; body: unknown }> = [];
let estimate = { seconds: 150, basis: "rough", basis_label: "Rough estimate: no measured run yet", high_cost: false };

beforeEach(() => {
  calls = [];
  estimate = { seconds: 150, basis: "rough", basis_label: "Rough estimate: no measured run yet", high_cost: false };
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      calls.push({ method, path: url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
      if (url.includes("/simulations/options")) return reply(OPTIONS);
      if (url.includes("/simulations/estimate")) return reply(estimate);
      if (url.includes("/series")) return reply(SERIES);
      if (url.match(/\/simulations\/7$/)) return reply(DETAIL);
      if (url.endsWith("/simulations") && method === "GET") return reply({ items: [RUN], active: false });
      if (url.endsWith("/simulations") && method === "POST") return reply({ ...RUN, id: 8, status: "queued" }, 202);
      if (url.endsWith("/delete")) return reply({ deleted: 7 });
      return reply({}, 200);
    }),
  );
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <MemoryRouter>
      <ThemeProvider>
        <QueryClientProvider client={client}>
          <ToastProvider>
            <Projections />
          </ToastProvider>
        </QueryClientProvider>
      </ThemeProvider>
    </MemoryRouter>,
  );
}

describe("Projections", () => {
  it("shows the mandatory warning, the seed caveat and the band label on results", async () => {
    renderPage();
    expect(await screen.findByText(WARNING)).toBeTruthy();
    expect(screen.getByText(/not a confidence or prediction interval/)).toBeTruthy();
    expect(await screen.findByText(`Shaded: ${BAND}`)).toBeTruthy();
    expect(screen.getAllByText("Observed in the sandbox").length).toBeGreaterThan(0);
    expect(screen.getByText(/Beta\(7, 3\)/)).toBeTruthy();
  });

  it("starts a projection only on an explicit click, with the seeds and scenarios entered", async () => {
    renderPage();
    const button = await screen.findByRole("button", { name: /Run projection/ });
    expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/simulations"))).toBe(false);
    await userEvent.click(button);
    const sent = calls.find((c) => c.method === "POST" && c.path.endsWith("/simulations"));
    expect(sent?.body).toMatchObject({ horizon_days: 30, seeds: [11, 22, 33], scenarios: [{ template: "no_outreach", name: "No outreach" }] });
  });

  it("needs the runtime warning acknowledged for a large run", async () => {
    estimate = { seconds: 9000, basis: "rough", basis_label: "Rough estimate: no measured run yet", high_cost: true };
    renderPage();
    const button = await screen.findByRole("button", { name: /Run projection/ });
    await screen.findByText(/larger than the default/);
    expect((button as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole("checkbox"));
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });

  it("deletes only after the exact phrase is typed", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^Delete$/ }));
    const confirm = screen.getByRole("button", { name: "Delete projection" });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    const alert = confirm.closest("[role=alert], div") as HTMLElement;
    await userEvent.type(within(alert.parentElement as HTMLElement).getByLabelText("Confirmation"), "DELETE PROJECTION 7");
    expect((confirm as HTMLButtonElement).disabled).toBe(false);
    await userEvent.click(confirm);
    expect(calls.find((c) => c.path.endsWith("/simulations/7/delete"))?.body).toEqual({ confirm: "DELETE PROJECTION 7" });
  });
});

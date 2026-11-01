// Commercial measurement and the MR time-saved estimate (BIZ-09, 2026-10-31): labelled
// estimates, customer-measured values marked, MLR turnaround shown apart, empty data handled.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { CommercialMeasures } from "./CommercialMeasures";

const activity = (key: string, over: Record<string, unknown> = {}) => ({
  key, label: `Activity ${key}`, unit: "per send", manual_minutes: 15, platform_minutes: 2, saved_per_unit: 13,
  volume: 3, saved_minutes: 39, saved_hours: 0.7, sources: { manual: "default_estimate", platform: "default_estimate" }, ...over,
});

const body = (over: Record<string, unknown> = {}) => ({
  since: "2026-10-02", until: "2026-10-31", scope: "own",
  engagement: {
    min_denominator: 10,
    meeting_conversion: { numerator: 3, denominator: 12, rate: 0.25, status: "rated", window_days: 30, deliveries: 13, in_window: 1 },
    request_conversion: { numerator: 4, denominator: 10, rate: 0.4, status: "rated", requests: 13, pending: 2, withdrawn: 1 },
    meetings: {
      scheduled: 2, linked: 1, rep_initiated: 1, states: [{ key: "held", label: "Held", value: 1 }], rep_initiated_states: [],
      completion: { numerator: 1, denominator: 1, rate: null, status: "too_few" },
    },
    follow_ups: {
      closure: { numerator: 6, denominator: 12, rate: 0.5, status: "rated" },
      on_time: { numerator: 5, denominator: 12, rate: 0.4167, status: "rated" },
    },
    quality: {
      deliveries: 13, stages: [{ key: "positive", label: "Positive answer", value: 3 }], cancelled_or_declined_meetings: 2,
      window_days: 14, channels: ["portal"], numerator: 3, denominator: 12, rate: 0.25, status: "rated",
    },
  },
  time_saved: {
    label: "Estimate", total_minutes: 264, total_hours: 4.4, values_total: 12, values_customer_measured: 1, synthetic: true,
    note: "Estimated time saved. Not a measured result and not an industry benchmark. Based on synthetic activity: illustrative only.",
    activities: [activity("find_material"), activity("find_hcps", { sources: { manual: "customer_measured", platform: "default_estimate" } })],
  },
  mlr_turnaround: { label: "Elapsed time, not representative time", decided: 2, summary: { n: 2, median: null } },
  ...over,
});

function serve(data: unknown) {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(data), { status: 200, headers: { "content-type": "application/json" } })));
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <CommercialMeasures />
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

it("labels the time saved as an estimate, marks synthetic activity and customer-measured values", async () => {
  serve(body());
  show();
  expect(await screen.findByText("Estimated time saved")).toBeTruthy();
  expect(screen.getByText("Estimate")).toBeTruthy();
  expect(screen.getByText("Synthetic activity")).toBeTruthy();
  expect(screen.getByText(/Not a measured result/)).toBeTruthy();
  // One activity has a customer-measured value (the table also renders a phone layout).
  expect(screen.getAllByText("Customer-measured").length).toBeGreaterThanOrEqual(1);
  expect(screen.getByText(/1 of 12 minute values are customer-measured/)).toBeTruthy();
  expect(screen.getByText(/Estimated total: 4.4 hours/)).toBeTruthy();
  expect(screen.getByText(/never added to time saved/)).toBeTruthy();
  expect(screen.getAllByText("25%").length).toBeGreaterThanOrEqual(1);
});

it("shows the counts and Too few to rate below the minimum sample", async () => {
  serve(body());
  show();
  expect((await screen.findAllByText("Too few to rate")).length).toBeGreaterThanOrEqual(1);
  // F-19: "1 of 1 meeting due", not "meetings".
  expect(screen.getByText(/1 of 1 meeting due/)).toBeTruthy();
  expect(screen.getByText(/3 of 12 deliveries · 1 still in their 30-day window/)).toBeTruthy();
  expect(screen.getByText(/4 of 10 resolved requests · 2 pending, 1 withdrawn/)).toBeTruthy();
  expect(screen.getByText(/2 had a meeting declined or cancelled/)).toBeTruthy();
});

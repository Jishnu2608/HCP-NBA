// The simulation charts on the Engine page (2026-10-31).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { SimulationCharts } from "./SimulationCharts";

function serve(body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } })),
  );
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <SimulationCharts />
        </MemoryRouter>
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

const cycle = (id: number, date: string, pdc: number) => ({
  cycle_id: id, as_of_date: date, ready: 40, blocked: 6, held_back: 4, deferred: 9, mean_pdc: pdc,
  adherent_share: 0.7, risk: { high: 80, medium: 40, low: 180 },
});

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

it("draws cycles, population, play-outs and the message funnel, labelled as simulated", async () => {
  serve({
    cycles: [cycle(1, "2026-10-17", 0.78), cycle(2, "2026-10-30", 0.8)],
    play_outs: [{ job_id: 4, cycle_id: 2, finished_at: "2026-10-30T10:00:00Z", refilled: 12, responded: 30, no_response: 50, self_refills: 54 }],
    funnel: { patients: { sent: 92, waiting: 0, responded: 42, refilled: 12 }, hcps: { sent: 8, waiting: 2, responded: 3, refilled: null } },
  });
  show();
  expect(await screen.findByText("Cycle by cycle")).toBeTruthy();
  expect(screen.getByText(/not evidence about real people/)).toBeTruthy();
  expect(await screen.findByRole("group", { name: "Recommendations per engine cycle" })).toBeTruthy();
  expect(screen.getByRole("group", { name: "Average days covered per cycle, percent" })).toBeTruthy();
  expect(screen.getByRole("group", { name: "Responses per play-out" })).toBeTruthy();
  expect(screen.getByText(/54 refills the synthetic population made on its own/)).toBeTruthy();
  expect(screen.getByText("Patients: refilled")).toBeTruthy();
});

it("says what is missing instead of drawing empty or one-point charts", async () => {
  serve({
    cycles: [cycle(1, "2026-10-17", 0.78)],
    play_outs: [],
    funnel: { patients: { sent: 0, waiting: 0, responded: 0, refilled: 0 }, hcps: { sent: 0, waiting: 0, responded: 0, refilled: null } },
  });
  show();
  expect(await screen.findByText(/Two or more finished cycles are needed/)).toBeTruthy();
  expect(screen.getByText(/No play-out yet/)).toBeTruthy();
  expect(screen.getByText(/No engine message sent yet/)).toBeTruthy();
});

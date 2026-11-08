import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import Admin from "./Admin";

vi.mock("../auth", () => ({ useAuth: () => ({ adopt: vi.fn(), can: () => true }) }));

type Reply = { status: number; body: unknown };

function mockServer(replies: Record<string, Reply>) {
  const calls: Array<{ method: string; path: string; body: unknown }> = [];
  // The Engine page now has Operations and Projections tabs; the tab control measures itself.
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      const method = init?.method ?? "GET";
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const reply = replies[`${method} ${path}`] ?? { status: 200, body: path.endsWith("cycles") ? [] : {} };
      return new Response(JSON.stringify(reply.body), { status: reply.status, headers: { "content-type": "application/json" } });
    }),
  );
  return calls;
}

function renderAdmin() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter>
            <Admin />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

beforeEach(() => {
  document.cookie = "nba_csrf=test-token";
  vi.unstubAllGlobals();
});

describe("Reset the demo", () => {
  it("is unavailable, with the server's reason, when the server does not allow it", async () => {
    mockServer({
      "GET /api/admin/reset": {
        status: 200,
        body: { allowed: false, reason: "Demo reset is switched off (NBA_DEMO_RESET_ENABLED is not true).", confirmation: "RESET DEMO DATA" },
      },
    });
    renderAdmin();
    expect(await screen.findByText(/switched off/)).toBeTruthy();
    expect((screen.getByRole("button", { name: /Reset to seeded data/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("needs the exact confirmation phrase and sends it to the server", async () => {
    const calls = mockServer({
      "GET /api/admin/reset": { status: 200, body: { allowed: true, reason: null, confirmation: "RESET DEMO DATA" } },
      "POST /api/admin/reset": { status: 200, body: { as_of_date: "2026-10-25", archived: { audit_log: 3 } } },
    });
    const user = renderAdmin();
    const open = await screen.findByRole("button", { name: /Reset to seeded data/ });
    await screen.findByText(/Rebuilds the synthetic dataset/);
    await vi.waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false));
    await user.click(open);
    const erase = screen.getByRole("button", { name: "Erase and rebuild" }) as HTMLButtonElement;
    expect(erase.disabled).toBe(true);
    await user.type(screen.getByLabelText(/Type RESET DEMO DATA to confirm/), "reset demo data");
    expect(erase.disabled).toBe(true); // wrong case: still refused in the browser too
    await user.clear(screen.getByLabelText(/Type RESET DEMO DATA to confirm/));
    await user.type(screen.getByLabelText(/Type RESET DEMO DATA to confirm/), "RESET DEMO DATA");
    expect(erase.disabled).toBe(false);
    await user.click(erase);
    await vi.waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/api/admin/reset")).toBe(true));
    const sent = calls.find((c) => c.method === "POST" && c.path === "/api/admin/reset");
    expect(sent?.body).toEqual({ confirm: "RESET DEMO DATA" });
  });
});

// Admin audit ADM-03 and ADM-04 (2026-10-30): both operations change data for good, so each asks
// first; nothing is posted until the administrator confirms.
const JOB = { status: 202, body: { job: { id: 7, kind: "x", status: "queued" } } };

describe("Send top 400", () => {
  it("shows what would be sent and posts nothing until confirmed", async () => {
    const calls = mockServer({
      "GET /api/admin/bulk-send/preview?limit=400": { status: 200, body: { limit: 400, count: 137, patients: 137, hcps: 0 } },
      "POST /api/admin/bulk-send": JOB,
    });
    const user = renderAdmin();
    await user.click(await screen.findByRole("button", { name: /Send top 400/ }));
    expect(await screen.findByText(/Approve and send 137 recommendations now: all to patients/)).toBeTruthy();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText(/Approve and send 137/)).toBeNull();
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    await user.click(screen.getByRole("button", { name: /Send top 400/ }));
    await user.click(await screen.findByRole("button", { name: "Send 137 now" }));
    await vi.waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/api/admin/bulk-send")).toBe(true));
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/admin/bulk-send")?.body).toEqual({ limit: 400 });
  });

  it("offers no send when nothing is ready", async () => {
    const calls = mockServer({
      "GET /api/admin/bulk-send/preview?limit=400": { status: 200, body: { limit: 400, count: 0, patients: 0, hcps: 0 } },
    });
    const user = renderAdmin();
    await user.click(await screen.findByRole("button", { name: /Send top 400/ }));
    expect(await screen.findByText(/Nothing is ready to send/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Send d+ now$/ })).toBeNull();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });
});

describe("Play out responses", () => {
  it("explains the effects and posts only after confirmation", async () => {
    const calls = mockServer({ "POST /api/admin/play-out": JOB });
    const user = renderAdmin();
    await user.click(await screen.findByRole("button", { name: /Play out now/ }));
    expect(screen.getByText(/retrains the models and runs a new cycle/)).toBeTruthy();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    await user.click(screen.getByRole("button", { name: /Play out now/ }));
    await user.click(screen.getByRole("button", { name: /Play out and retrain/ }));
    await vi.waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/api/admin/play-out")).toBe(true));
  });
});

describe("Engine settings (ADM-10)", () => {
  it("explains every setting, including the three that had no help", async () => {
    const entry = (value: unknown) => ({ value, default: value });
    mockServer({
      "GET /api/admin/config": {
        status: 200,
        body: { refill_lead_days: entry(3), nba_schedule_ahead_days: entry(7), aggregate_min_cohort: entry(11) },
      },
    });
    renderAdmin();
    expect(await screen.findByText(/Days before a supply runs out that a refill reminder is scheduled/)).toBeTruthy();
    expect(screen.getByText(/held back only by the contact limits may be scheduled/)).toBeTruthy();
    expect(screen.getByText(/Smallest group of consenting patients .*never below 5/)).toBeTruthy();
  });
});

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

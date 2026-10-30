import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { AccountPanel } from "./Users";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1 }, can: () => true }),
}));

const HCP_ACCOUNT = {
  id: 7, name: "Ivo Lind", email: "ivo.lind@example.org", role: "hcp", status: "active",
  source: "invitation", email_verified: true, professionally_verified: true, permissions: [],
  lineage: [], hcp: null, created_at: "2026-10-01T09:00:00", last_login_at: null,
  assignment: { kind: null, count: 0 },
};

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

it("tells the administrator a disabled HCP leaves the care team, and how many it left", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      const body =
        init?.method === "PATCH"
          ? { ...HCP_ACCOUNT, status: "disabled", care_team_links_ended: 3 }
          : path.endsWith("/impact")
            ? { real_patients: 0, open_requests: 0, to: null, consultations: 1, care_team_patients: 3 }
            : HCP_ACCOUNT;
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter>
            <AccountPanel id={7} onDeleted={() => {}} />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: /Disable account/ }));
  expect(await screen.findByText(/leaves the care team of 3 patients/)).toBeTruthy();
  expect(screen.getByText(/does not restore these links/)).toBeTruthy();
  // The confirmation's own button carries the same label once the first one is replaced.
  await user.click(screen.getByRole("button", { name: /Disable account/ }));
  expect(await screen.findByText(/Removed from the care team of 3 patients/)).toBeTruthy();
});

// Admin audit ADM-14 (2026-10-30): disabling a representative names the HCPs that would have
// no active representative and offers to move them to another one.
it("offers to move a disabled representative's uncovered HCPs to another representative", async () => {
  const REP = { ...HCP_ACCOUNT, id: 9, name: "Kiran Mehta", role: "medical_rep", assignment: { kind: "hcps", count: 2 } };
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (init?.method === "PATCH") sent.push(JSON.parse(String(init.body)));
      const body =
        init?.method === "PATCH"
          ? { ...REP, status: "disabled", hcps_reassigned: 2 }
          : path.endsWith("/impact")
            ? {
                real_patients: 0, open_requests: 0, to: null, consultations: 0, care_team_patients: 0,
                hcps_without_rep: [{ hcp_id: "HCP_0002", name: "Dr. Rajan Iyer" }, { hcp_id: "HCP_0024", name: "Dr. Sharon Garcia" }],
                reps_available: [{ id: 42, name: "Medical Rep 01" }],
              }
            : REP;
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter>
            <AccountPanel id={9} onDeleted={() => {}} />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: /Disable account/ }));
  expect(await screen.findByText(/2 HCPs would have no active representative/)).toBeTruthy();
  expect(screen.getByText(/Dr. Rajan Iyer, Dr. Sharon Garcia/)).toBeTruthy();
  await user.selectOptions(screen.getByLabelText("Move these HCPs to"), "42");
  await user.click(screen.getByRole("button", { name: /Disable account/ }));
  await vi.waitFor(() => expect(sent).toEqual([{ status: "disabled", reassign_hcps_to: 42 }]));
  expect(await screen.findByText(/2 HCPs moved to the chosen representative/)).toBeTruthy();
});

// HCP read-only view of shared Health Plan readings (owner decision 2026-11-08), the patient's
// separate readings switch, and the administrators' account-conflict notice on invitations.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../toast";
import { MyDoctors } from "./Connections";
import Invitations from "./Invitations";
import { MyPatients } from "./Portal";

let permissions: string[] = [];
vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1 }, can: (...p: string[]) => p.some((x) => permissions.includes(x)) }),
}));

let calls: Array<{ url: string; method: string; body: unknown }> = [];

function serve(routes: Record<string, unknown>) {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const key = Object.keys(routes).find((k) => url.includes(k));
      return new Response(JSON.stringify(key ? routes[key] : {}), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
}

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>{node}</ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}

beforeEach(() => {
  vi.unstubAllGlobals();
  permissions = [];
});

function stubResize() {
  vi.stubGlobal("ResizeObserver", NoResize);
}

const doctor = { hcp_id: "HCP_A", name: "Dr. Asha Rao", specialties: [], organization: null, location: null, country: "GB", country_label: "United Kingdom", accepts_requests: true };
const connected = (sharing: boolean, readings: boolean) => ({
  items: [{ id: 9, source: "patient_initiated", status: "accepted", hcp: doctor, decided_at: "2026-11-01T00:00:00Z", can_end: true, sharing, sharing_readings: readings }],
  care_team: [],
  quota: { pending: 0, pending_max: 3, this_week: 0, weekly_max: 5, next_weekly_slot_at: null },
  paused_until: null,
});

it("the readings switch is a separate choice that needs progress sharing first", async () => {
  serve({ "/connections/mine": connected(false, false) });
  show(<MyDoctors />);
  const readings = await screen.findByRole("switch", { name: "Share my Health Plan readings with Dr. Asha Rao" });
  expect(readings.getAttribute("aria-checked")).toBe("false");
  expect((readings as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("Share your medication progress first to share readings")).toBeTruthy();
});

it("granting readings sends the readings scope only", async () => {
  serve({ "/connections/sharing/": connected(true, true), "/connections/mine": connected(true, false) });
  show(<MyDoctors />);
  const readings = await screen.findByRole("switch", { name: "Share my Health Plan readings with Dr. Asha Rao" });
  expect((readings as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(readings);
  await waitFor(() =>
    expect(calls.find((c) => c.method === "PUT" && c.url.endsWith("/connections/sharing/HCP_A"))?.body).toEqual({
      granted: true,
      scope: "readings",
    }),
  );
});

const patientRow = (pid: string, name: string, shared: boolean) => ({ patient_id: pid, name, therapies: [], readings_shared: shared });

it("an HCP sees readings only for patients who share them, view only", async () => {
  serve({
    "/me/patients/PAT_1/readings": {
      patient_id: "PAT_1", name: "Rhea Shares", days: 14,
      measures: [{
        key: "blood_pressure", label: "Blood pressure",
        components: [{ key: "systolic" }, { key: "diastolic" }],
        readings: [{ taken_at: "2026-11-07T09:00:00Z", values: { systolic: 128, diastolic: 82 }, unit: "mmHg", entered_values: { systolic: 128, diastolic: 82 }, entered_unit: "mmHg" }],
      }],
    },
    "/me/patients": [patientRow("PAT_1", "Rhea Shares", true), patientRow("PAT_2", "Omar Progress", false)],
  });
  show(<MyPatients />);
  const section = await screen.findByRole("region", { name: "Health Plan readings shared with you" });
  expect((await within(section).findAllByText("128 / 82 mmHg")).length).toBeGreaterThan(0);
  // Only the sharing patient's readings are requested; nothing is written.
  expect(calls.some((c) => c.url.includes("/me/patients/PAT_2/readings"))).toBe(false);
  expect(calls.every((c) => c.method === "GET")).toBe(true);
  expect(within(section).queryByRole("button", { name: /add|edit|delete/i })).toBeNull();
});

it("with nobody sharing readings, nothing is requested", async () => {
  serve({ "/me/patients": [patientRow("PAT_2", "Omar Progress", false)] });
  show(<MyPatients />);
  expect(await screen.findByText("No patient shares readings with you")).toBeTruthy();
  expect(calls.some((c) => c.url.includes("/readings"))).toBe(false);
});

const invitation = (over: Record<string, unknown>) => ({
  id: 41, email: "someone@example.org", role: "care_manager", role_label: "Care Manager", status: "pending",
  delivery: "email", created_at: "2026-11-08T09:00:00Z", expires_at: "2026-11-15T09:00:00Z", accepted_at: null,
  revoked_at: null, replaced_by_id: null, invited_by: { name: "Iris Inviter" }, inviter_role_label: "Healthcare Professional",
  accepted_user: null, patient_id: null, specialties: [], can_manage: true, ...over,
});

it("administrators see an account conflict and can acknowledge it", async () => {
  permissions = ["invitation:read:all", "user:manage", "invite:hcp"];
  serve({
    "/conflict/acknowledge": { invitation: invitation({ account_conflict: true, conflict_acknowledged_at: "2026-11-08T10:00:00Z" }) },
    "/invitations/options": [],
    "/invitations": { items: [invitation({ account_conflict: true, conflict_acknowledged_at: null })], counts: { pending: 1 }, total: 1 },
  });
  stubResize();
  show(<Invitations />);
  expect((await screen.findAllByText("Account conflict: not sent")).length).toBeGreaterThan(0);
  fireEvent.click((await screen.findAllByRole("button", { name: "Acknowledge" }))[0]);
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/invitations/41/conflict/acknowledge"))).toBe(true),
  );
});

it("an inviter's list carries no conflict field and shows no notice", async () => {
  permissions = ["invite:care_manager", "invite:medical_rep"];
  serve({
    "/invitations/options": [],
    "/invitations": { items: [invitation({})], counts: { pending: 1 }, total: 1 },
  });
  stubResize();
  show(<Invitations />);
  expect((await screen.findAllByText("someone@example.org")).length).toBeGreaterThan(0);
  expect(screen.queryByText(/Account conflict/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
});

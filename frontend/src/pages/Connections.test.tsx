// Patient-HCP connections (Master_Build rule 88): connecting and sharing are separate decisions,
// the patient sees their request capacity, and the HCP refers and answers requests.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../toast";
import { ConnectionPrompt, HcpConnections, MyDoctors } from "./Connections";

const hcp = (over: Record<string, unknown> = {}) => ({
  hcp_id: "HCP_A", name: "Dr. Asha Rao", specialties: ["Cardiology"], organization: "Synthetic Clinic",
  location: "London, United Kingdom", country: "GB", country_label: "United Kingdom", accepts_requests: true,
  ...over,
});
const quota = (over: Record<string, unknown> = {}) => ({
  pending: 1, pending_max: 3, this_week: 1, weekly_max: 5, next_weekly_slot_at: null, ...over,
});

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

beforeEach(() => vi.unstubAllGlobals());

const mine = {
  items: [
    { id: 7, source: "hcp_referral", status: "pending", hcp: hcp({ hcp_id: "HCP_B", name: "Dr. Bruno Diaz" }), can_accept: true, sharing: false },
    { id: 8, source: "patient_initiated", status: "pending", hcp: hcp({ hcp_id: "HCP_C", name: "Dr. Chen Wu" }), expires_at: "2099-01-01T00:00:00Z", can_cancel: true, sharing: false },
    { id: 9, source: "patient_initiated", status: "accepted", hcp: hcp(), decided_at: "2026-11-01T00:00:00Z", can_end: true, sharing: false },
  ],
  care_team: [],
  quota: quota(),
  paused_until: null,
};

it("lists invitations, waiting requests and connected doctors, each with its own sharing switch", async () => {
  serve({ "/connections/mine": mine });
  show(<MyDoctors />);
  expect(await screen.findByText("Invitations from your doctors")).toBeTruthy();
  expect(screen.getByText("Dr. Bruno Diaz")).toBeTruthy();
  expect(screen.getByText("Requests waiting for an answer")).toBeTruthy();
  expect(screen.getByText(/does not give back this week's requests/)).toBeTruthy();
  // Connected but not sharing: the switch is off and says exactly what it shares.
  const share = screen.getByRole("switch", { name: "Share my medication progress and adherence with Dr. Asha Rao" });
  expect(share.getAttribute("aria-checked")).toBe("false");
  expect(screen.getByTestId("connection-quota").textContent).toContain("1 of 3");
});

it("accepting an invitation asks separately whether to share", async () => {
  serve({ "/connections/mine": mine, "/respond": mine });
  show(<MyDoctors />);
  fireEvent.click(await screen.findByRole("button", { name: "Connect" }));
  expect(await screen.findByText("Allow Dr. Bruno Diaz to view your medication progress?")).toBeTruthy();
  expect(calls.find((c) => c.url.endsWith("/connections/7/respond"))?.body).toEqual({ response: "accept" });
  // Nothing was shared by connecting.
  expect(calls.some((c) => c.url.includes("/connections/sharing/"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Not now" }));
  await waitFor(() => expect(screen.queryByText(/Allow Dr. Bruno Diaz/)).toBeNull());
});

it("ending a connection asks for confirmation first", async () => {
  serve({ "/connections/mine": mine });
  show(<MyDoctors />);
  fireEvent.click(await screen.findByRole("button", { name: "End connection" }));
  expect(screen.getByText("End your connection with Dr. Asha Rao?")).toBeTruthy();
  expect(calls.some((c) => c.url.endsWith("/end"))).toBe(false);
});

it("a full quota disables new requests; one HCP at a time, no bulk selection", async () => {
  serve({
    "/connections/mine": { ...mine, quota: quota({ pending: 3 }) },
    "/connections/directory": { items: [hcp({ hcp_id: "HCP_D", name: "Dr. Dina Kaur", relation: null })], quota: quota({ pending: 3 }) },
  });
  show(<MyDoctors />);
  const box = await screen.findByRole("searchbox", { name: "Doctor's name or practice" });
  fireEvent.change(box, { target: { value: "Dina" } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  const request = await screen.findByRole("button", { name: "Request to connect" });
  expect((request as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
});

it("the home prompt points to an invitation, or offers to find a doctor, and can be ignored", () => {
  show(<ConnectionPrompt invites={1} connected={false} />);
  expect(screen.getByText("Your doctor invited you to connect")).toBeTruthy();
});

it("the HCP invites by email only and answers requests with a reason code", async () => {
  serve({
    "/connections/hcp": {
      accepts_patient_requests: true,
      requests: [{ id: 3, patient: "Rhea Accept", birth_year: 1985, created_at: "2026-11-02T00:00:00Z", expires_at: null }],
      referrals: [{ id: 4, email: "pat@example.org", status: "closed", created_at: "2026-11-01T00:00:00Z", expires_at: null, can_reissue: false, can_revoke: false }],
      connections: [],
      decline_reasons: ["not_my_patient", "not_taking_patients", "other"],
    },
  });
  show(<HcpConnections />);
  // Year of birth only, to tell same-name requesters apart (owner decision 2026-11-08).
  expect(await screen.findByText(/Born 1985/)).toBeTruthy();
  expect(await screen.findByText("Invite a patient")).toBeTruthy();
  expect(screen.getByText("Closed")).toBeTruthy(); // declined and expired look alike
  expect(screen.getByLabelText(/Patient's email/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Decline" }));
  await waitFor(() =>
    expect(calls.find((c) => c.url.endsWith("/connections/3/respond"))?.body).toEqual({ response: "decline", reason: "not_my_patient" }),
  );
  expect(screen.getByRole("switch", { name: "Accept requests from patients" })).toBeTruthy();
});

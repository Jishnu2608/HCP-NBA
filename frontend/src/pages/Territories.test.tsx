// BIZ-11 (2026-10-31): the HCP's representative card, cross-territory requests and decisions,
// India's regions in the residence form, and the hospital clearance of patient content.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ResidenceFields } from "../legal";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { CareClearancePanel } from "./ContentDetail";
import TerritoriesPage, { RepCrossTerritory, RepresentativeCard } from "./Territories";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, permissions: [] }, can: () => true }),
}));

let routes: Record<string, unknown> = {};
let posted: Array<{ url: string; body: unknown }> = [];

beforeEach(() => {
  posted = [];
  vi.unstubAllGlobals();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") posted.push({ url, body: JSON.parse(String(init.body ?? "{}")) });
      const key = Object.keys(routes).find((k) => url.includes(k));
      return new Response(JSON.stringify(key ? routes[key] : {}), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
});

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter>{node}</MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

it("shows the assigned representative's name and territory, never contact details", async () => {
  routes = {
    "/me/representative": { assigned: [{ name: "Medical Rep 01", territories: ["California, United States"] }], your_territory: "California, United States" },
    "/me/territory-requests": { requests: [], territories: [] },
  };
  show(<RepresentativeCard />);
  expect(await screen.findByText("Medical Rep 01")).toBeTruthy();
  expect(screen.getByText(/Your territory: California/)).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/@|phone/i);
});

it("says so when no representative is assigned", async () => {
  routes = { "/me/representative": { assigned: [], your_territory: null }, "/me/territory-requests": { requests: [], territories: [] } };
  show(<RepresentativeCard />);
  expect(await screen.findByText("No representative is assigned to you yet.")).toBeTruthy();
});

it("a representative finds an HCP by NPI and asks with a reason", async () => {
  routes = {
    "/territory/lookup": { hcp_id: "HCP_0009", name: "Dr. A Test", specialty: "Cardiology", territory: "Texas, United States", assigned_to_you: false, authorised: false },
    "/territory/notices": [],
    "/territory-requests": [],
  };
  show(<RepCrossTerritory />);
  await userEvent.type(screen.getByLabelText("HCP's NPI"), "1234567890");
  await userEvent.click(screen.getByRole("button", { name: "Find" }));
  expect(await screen.findByText("Dr. A Test")).toBeTruthy();
  await userEvent.type(screen.getByLabelText("Why"), "The HCP asked for our outcomes data.");
  await userEvent.click(screen.getByRole("button", { name: "Ask for authorisation" }));
  await waitFor(() => expect(posted.some((p) => p.url.endsWith("/territory-requests"))).toBe(true));
  expect(posted[0].body).toEqual({ hcp_id: "HCP_0009", reason: "The HCP asked for our outcomes data." });
});

it("an HCP's request needs a representative from the requested territory before authorising", async () => {
  routes = {
    "/territory-requests": [{ id: 4, kind: "hcp", status: "pending", hcp_name: "Dr. B", territory: "Maharashtra, India", territory_id: "IN-MH", reason: "Regional study" }],
    "/territories": [{ territory_id: "IN-MH", label: "Maharashtra, India", reps: [{ id: 7, name: "Rep Mumbai" }] }],
  };
  show(<TerritoriesPage />);
  const authorise = await screen.findByRole("button", { name: "Authorise" });
  expect((authorise as HTMLButtonElement).disabled).toBe(true);
  await userEvent.selectOptions(screen.getByLabelText(/Representative from/), "7");
  await userEvent.click(authorise);
  await waitFor(() => expect(posted.some((p) => p.url.endsWith("/territory-requests/4/decision"))).toBe(true));
  expect(posted.find((p) => p.url.endsWith("/decision"))!.body).toMatchObject({ approve: true, rep_user_id: 7, days: 90 });
});

it("offers India's states and union territories in the residence form", async () => {
  routes = {
    "/legal/jurisdictions": {
      countries: [{ code: "IN", name: "India" }], us_states: [],
      regions: { IN: [{ code: "MH", name: "Maharashtra" }, { code: "DL", name: "Delhi" }] },
      region_words: { IN: "State or union territory" },
    },
  };
  show(<ResidenceFields country="IN" region={null} onChange={() => undefined} errors={{}} />);
  expect(await screen.findByText("State or union territory")).toBeTruthy();
  expect(screen.getByRole("option", { name: "Delhi" })).toBeTruthy();
});

it("patient content shows where the hospital cleared it, and nowhere means not sent", () => {
  show(<CareClearancePanel c={{ content_id: "CNT_010", care_clearances: [] }} onDone={() => undefined} />);
  expect(screen.getByText(/Not cleared anywhere/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Record clearance" })).toBeTruthy();
});

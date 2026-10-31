// The institutional model (BIZ-03, 2026-10-31): domain and data-sharing settings with a reason,
// the HCP 360 notice when care data is not shared, and the screen for a switched-off domain.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { PanelAdherenceOff } from "./HcpContext";
import { InstitutionSettings } from "./InstitutionSettings";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, permissions: [] }, can: () => true, refresh: async () => undefined, logout: async () => undefined }),
}));

const settings = {
  domains: { care: true, pharma: true },
  care_data_for_pharma: false,
  pharma_data_for_care: false,
  labels: { sharing: { care_data_for_pharma: "Care data for pharma users", pharma_data_for_care: "Pharma engagement data for the care team" } },
  last_change: { domains: null, care_data_for_pharma: null, pharma_data_for_care: null },
};
let sent: Record<string, unknown>[] = [];

beforeEach(() => {
  sent = [];
  vi.unstubAllGlobals();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "PUT") sent.push(JSON.parse(String(init.body)));
      return new Response(JSON.stringify(settings), { status: 200, headers: { "content-type": "application/json" } });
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

it("turning sharing on asks for the documented basis and sends it as the reason", async () => {
  show(<InstitutionSettings />);
  await userEvent.click(await screen.findByRole("switch", { name: "Care data for pharma users" }));
  expect(screen.getByText("Sharing needs a documented basis")).toBeTruthy();
  const save = screen.getByRole("button", { name: "Save" });
  expect((save as HTMLButtonElement).disabled).toBe(true);
  await userEvent.type(screen.getByLabelText(/Reason/), "Agreement DSA-7 approved by the DPO");
  await userEvent.click(save);
  await waitFor(() => expect(sent.length).toBe(1));
  expect(sent[0]).toMatchObject({ care_data_for_pharma: true, reason: "Agreement DSA-7 approved by the DPO" });
});

it("switching a domain off also switches sharing off and disables it", async () => {
  show(<InstitutionSettings />);
  await userEvent.click(await screen.findByRole("switch", { name: "Pharma business domain" }));
  expect(screen.getByText("Data sharing needs both domains enabled.")).toBeTruthy();
  expect((screen.getByRole("switch", { name: "Care data for pharma users" }) as HTMLButtonElement).disabled).toBe(true);
});

it("the HCP 360 says why care data is not shown", () => {
  show(<PanelAdherenceOff text="Not shown: sharing care data with pharma users is off." />);
  expect(screen.getByText("Patient adherence context: not shared")).toBeTruthy();
  expect(screen.getByText(/sharing care data with pharma users is off/)).toBeTruthy();
});

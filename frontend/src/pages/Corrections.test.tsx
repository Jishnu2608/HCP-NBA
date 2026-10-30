// 2026-10-31: corrections to recorded entries, model drivers on the recommendation page, and
// Dashboard cards opening pre-filtered lists.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { ConditionForm, MedicationForm } from "./HealthForms";
import { ModelDrivers } from "./NbaDetail";
import Queue from "./Queue";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, permissions: [] }, can: () => true }),
}));

const calls: string[] = [];
beforeEach(() => {
  calls.length = 0;
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      calls.push(String(input));
      const body = String(input).includes("/api/nba") ? { items: [], counts: {}, total: 0 } : {};
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
});

function show(node: React.ReactNode, at = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter initialEntries={[at]}>{node}</MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  return userEvent.setup();
}

describe("correcting a recorded entry", () => {
  const METFORMIN = {
    therapy_id: 3, drug_name: "metformin", dose_instructions: "500 mg with dinner", schedule: "once daily",
    start_date: "2026-01-10", end_date: null, days_supply: 30, reported_last_fill: null,
  };

  it("keeps the medicine fixed and sends the corrected details", async () => {
    const sent: unknown[] = [];
    const user = show(
      <MedicationForm audience="staff" correction initial={METFORMIN} busy={false} error={null} submitLabel="Save corrections" onSubmit={(b) => sent.push(b)} />,
    );
    const name = screen.getByLabelText(/Medication name/) as HTMLInputElement;
    expect(name.value).toBe("metformin");
    expect(name.readOnly).toBe(true);
    expect(screen.queryByLabelText(/Last refill date/)).toBeNull();
    const dose = screen.getByLabelText(/Dose and instructions/);
    await user.clear(dose);
    await user.type(dose, "1000 mg with dinner");
    await user.click(screen.getByRole("button", { name: "Save corrections" }));
    expect(sent).toEqual([
      { name: "metformin", dose_instructions: "1000 mg with dinner", schedule: "once daily", start_date: "2026-01-10", end_date: null, ongoing: true, last_refill_date: null },
    ]);
  });

  it("lets the care team change only the wording of an 'Other' condition", async () => {
    const sent: unknown[] = [];
    const user = show(
      <ConditionForm wordingOnly initial={{ condition: "other", other_text: "Asthma" }} busy={false} error={null} submitLabel="Save wording" onSubmit={(b) => sent.push(b)} />,
    );
    expect(screen.queryByLabelText("Condition")).toBeNull();
    const text = screen.getByLabelText(/Name of the condition/);
    await user.clear(text);
    await user.type(text, "Mild asthma");
    await user.click(screen.getByRole("button", { name: "Save wording" }));
    expect(sent).toEqual([{ condition: "other", other_text: "Mild asthma" }]);
  });
});

it("shows what moved the model's estimates, without values", () => {
  show(
    <ModelDrivers
      drivers={{
        refill: [
          { label: "Refills after this kind of action", effect: 0.82 },
          { label: "Days without supply", effect: -0.31 },
        ],
        response: [{ label: "Channel: phone", effect: 0.4 }],
      }}
    />,
  );
  expect(screen.getByText("What the model weighed")).toBeTruthy();
  expect(screen.getByText("Chance of a refill")).toBeTruthy();
  expect(screen.getByText("Refills after this kind of action")).toBeTruthy();
  expect(screen.getAllByText("raises it")).toHaveLength(2);
  expect(screen.getByText("lowers it")).toBeTruthy();
  expect(screen.getByText(/never decide eligibility/)).toBeTruthy();
});

it("opens the queue already filtered from a Dashboard card's address", async () => {
  show(<Queue />, "/queue?status=blocked&audience=PATIENT");
  await vi.waitFor(() => expect(calls.some((u) => u.includes("/api/nba"))).toBe(true));
  const list = calls.find((u) => u.includes("/api/nba?"))!;
  expect(list).toContain("status=blocked");
  expect(list).toContain("target_type=PATIENT");
  expect(list).not.toContain("status=ready_for_review");
});

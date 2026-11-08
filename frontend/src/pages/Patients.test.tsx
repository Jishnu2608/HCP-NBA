import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { PatientList } from "./Patients";

vi.mock("../auth", () => ({ useAuth: () => ({ can: () => false }) }));

function page(offset: number, total: number) {
  const size = Math.min(100, total - offset);
  return {
    total,
    by_risk: { high: total },
    items: Array.from({ length: size }, (_, i) => ({
      patient_id: `PAT_${String(offset + i + 1).padStart(5, "0")}`,
      name: `P***** ${offset + i + 1}`,
      risk_segment: "high",
    })),
  };
}

beforeEach(() => {
  vi.unstubAllGlobals();
  // jsdom has no ResizeObserver (the table measures its container).
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

it("pages through every patient the server says the reader may see", async () => {
  const requested: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requested.push(url);
      const offset = Number(new URL(url, "http://x").searchParams.get("offset") ?? 0);
      return new Response(JSON.stringify(page(offset, 230)), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PatientList />
        </MemoryRouter>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  const user = userEvent.setup();
  expect(await screen.findByText("1–100 of 230")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText("101–200 of 230")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText("201–230 of 230")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Next" }) as HTMLButtonElement).disabled).toBe(true);
  expect(requested.some((u) => u.includes("offset=200") && u.includes("limit=100"))).toBe(true);
  // Renders 230 rows over three pages: allow for a busy CI runner (the default is 5 s).
}, 15_000);

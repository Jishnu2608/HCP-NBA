// The CRM hand-off page (BIZ-07, 2026-10-31): what the HCP did next on each recommendation, and
// the HCP work feed (requests, follow-ups, meetings).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { HandoffPage } from "./Handoff";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  // A representative: works assigned HCPs and reads their own recommendations.
  useAuth: () => ({
    user: { id: 1, permissions: [] },
    can: (p: string) => ["hcp:read:assigned", "nba:read:hcp_assigned", "handoff:export"].includes(p),
  }),
}));

const field = (name: string) => ({ name, type: "string", description: name, crm_use: "x", hcp_only: false });
const recommendation = {
  record_id: "NBA-7", target_type: "HCP", target_id: "HCP_0001", action_label: "Share a study", channel: "portal",
  content_id: "CNT_044", content_version: 1, status: "responded", approved_at: "2026-10-30T10:00:00Z", outcome: "replied",
  hcp_intent: "request_meeting", hcp_intent_label: "Requests a meeting", meeting_status: "scheduled",
  meeting_at: "2099-02-03T16:00:00Z", meeting_hcp_response: "accepted", follow_up_status: null, follow_up_due: null, synthetic: true,
};
const task = {
  record_id: "TASK-9", hcp_id: "HCP_0001", kind: "meeting", created_by: "rep", status: "scheduled", outcome: null,
  meeting_at: "2099-02-03T16:00:00Z", meeting_mode: "video", due_date: "2099-02-03", hcp_response: "accepted", recommendation_record: "NBA-7",
};
let urls: string[] = [];

beforeEach(() => {
  urls = [];
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      urls.push(url);
      const body = url.includes("field-map")
        ? { fields: [field("record_id"), field("hcp_intent")], hcp_work_fields: [field("record_id"), field("hcp_response")], max_rows: 5000, max_range_days: 366 }
        : url.includes("feed=hcp_work")
          ? { count: 1, feed: "hcp_work", records: [task] }
          : { count: 1, feed: "recommendations", records: [recommendation] };
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
});

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <HandoffPage />
        </MemoryRouter>
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

it("shows what the HCP did next on a recommendation", async () => {
  show();
  await userEvent.click(screen.getByRole("button", { name: /Preview/ }));
  expect((await screen.findAllByText(/Requests a meeting · meeting scheduled/)).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/accepted by the HCP/).length).toBeGreaterThan(0);
});

it("switches to the HCP work feed, its records and its field map", async () => {
  show();
  await userEvent.selectOptions(await screen.findByLabelText("Feed"), "hcp_work");
  expect(await screen.findByText("Field map: HCP work")).toBeTruthy();
  expect(screen.getAllByText("hcp_response").length).toBeGreaterThan(0);
  await userEvent.click(screen.getByRole("button", { name: /Preview/ }));
  expect((await screen.findAllByText("TASK-9")).length).toBeGreaterThan(0);
  expect(urls.some((u) => u.includes("feed=hcp_work"))).toBe(true);
  expect(screen.getByRole("link", { name: /Download CSV/ }).getAttribute("href")).toContain("feed=hcp_work");
});

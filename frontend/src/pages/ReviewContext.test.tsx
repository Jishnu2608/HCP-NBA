// BIZ-06 (2026-10-31): the MLR review context, evidence linked from each claim, and uploads
// marked as material or evidence.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../toast";
import { ClaimEvidence, ReviewContext } from "./ContentDetail";
import { ContentFiles } from "./ContentFiles";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, permissions: [] }, can: () => true }),
}));

let posted: FormData[] = [];
beforeEach(() => {
  posted = [];
  vi.unstubAllGlobals();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.body instanceof FormData) posted.push(init.body);
      return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
});

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>{node}</ToastProvider>
    </QueryClientProvider>,
  );
}

it("shows the four context fields and the reviewer's reach check", () => {
  show(
    <ReviewContext
      context={{
        purpose: "Help HCPs discuss barriers", intended_audience: "Primary-care HCPs", target_specialty: null,
        target_specialty_label: null, target_all_specialties: true, estimated_reach: 40, eligible_hcps_now: 37,
      }}
    />,
  );
  expect(screen.getByText("Help HCPs discuss barriers")).toBeTruthy();
  expect(screen.getByText("Primary-care HCPs")).toBeTruthy();
  expect(screen.getByText("All specialties")).toBeTruthy();
  expect(screen.getByText(/40 HCPs/)).toBeTruthy();
  expect(screen.getByText(/37 HCPs match/)).toBeTruthy();
  expect(screen.getByText(/never shown to HCPs/)).toBeTruthy();
});

it("shows nothing when the server sends no context (anyone outside the review)", () => {
  show(<ReviewContext context={null} />);
  expect(screen.queryByText("Review context")).toBeNull();
});

it("links each claim to the files it names", () => {
  const c = { content_id: "CNT_060", attachments: [{ id: 4, kind: "evidence", file_name: "study.pdf" }, { id: 5, kind: "material", file_name: "deck.pdf" }] };
  show(<ClaimEvidence c={c} claim={{ key: "c1", evidence: [4, 5] }} />);
  expect(screen.getByRole("link", { name: "Evidence: study.pdf" }).getAttribute("href")).toBe("/api/content/CNT_060/attachments/4");
  expect(screen.getByRole("link", { name: "Material: deck.pdf" })).toBeTruthy();
});

it("an evidence upload is sent with kind=evidence", async () => {
  show(<ContentFiles c={{ content_id: "CNT_060", attachments: [], attachment_limits: { max_bytes: 15728640, max_files: 5 } }} editable reviewer={false} onDone={() => undefined} />);
  await userEvent.click(screen.getByRole("button", { name: /Add evidence/ }));
  await userEvent.upload(screen.getByLabelText("Choose a file") as HTMLInputElement, new File(["%PDF-1.4"], "study.pdf", { type: "application/pdf" }));
  await waitFor(() => expect(posted.length).toBe(1));
  expect(posted[0].get("kind")).toBe("evidence");
});

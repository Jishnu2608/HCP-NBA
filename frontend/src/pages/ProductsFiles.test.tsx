// BIZ-02 (2026-10-31): the product catalogue, a version's files and the HCP's meeting material.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { ContentFiles, MaterialLinks } from "./ContentFiles";
import Products from "./Products";

let canManage = true;
vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, permissions: [] }, can: (p: string) => (p === "product:manage" ? canManage : true) }),
}));

let calls: Array<{ url: string; method: string; body: unknown }> = [];
const catalogue = [
  {
    product_id: "PRD_001", name: "SYN-Gluco 100 (synthetic)", therapy_area: "Diabetes", indication: "Synthetic", synthetic: true,
    approvals: [
      { country: "US", country_name: "United States", region: null, status: "approved", status_label: "Approved", reference: "SYN-1", recorded_at: "2026-10-01T00:00:00Z" },
      { country: "GB", country_name: "United Kingdom", region: null, status: "pending", status_label: "Pending", reference: null, recorded_at: "2026-10-01T00:00:00Z" },
    ],
  },
];

beforeEach(() => {
  calls = [];
  canManage = true;
  vi.unstubAllGlobals();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET", body: init?.body });
      const body = url.includes("/products") ? catalogue : url.includes("/content/options") ? { countries: [{ code: "US", name: "United States" }] } : {};
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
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

it("shows each product's status per country and marks synthetic products", async () => {
  show(<Products />);
  expect(await screen.findByText(/United States: Approved/)).toBeTruthy();
  expect(screen.getByText(/United Kingdom: Pending/)).toBeTruthy();
  expect(screen.getByText("Synthetic")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Record" })).toBeTruthy();
});

it("offers no changes to a reader without product:manage", async () => {
  canManage = false;
  show(<Products />);
  await screen.findByText(/United States: Approved/);
  expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
  expect(screen.queryByRole("button", { name: /New product/ })).toBeNull();
});

const version = {
  content_id: "CNT_050",
  attachments: [
    { id: 1, file_name: "overview.pdf", size: 2048, sha256: "a".repeat(64), media_type: "application/pdf" },
    { id: 2, file_name: "slipped.pdf", size: 2048, sha256: "b".repeat(64), media_type: "application/pdf" },
  ],
  approved_attachments: [{ id: 1, file_name: "overview.pdf", sha256: "a".repeat(64) }],
  attachment_limits: { max_bytes: 15 * 1024 * 1024, max_files: 5 },
};

it("tells reviewers which files the approval covered", () => {
  show(<ContentFiles c={version} editable={false} reviewer onDone={() => undefined} />);
  expect(screen.getByText("In the approved set")).toBeTruthy();
  expect(screen.getByText("Not in the approved set")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Add a file/ })).toBeNull();
});

it("an author uploads a file to a draft as multipart form data", async () => {
  show(<ContentFiles c={{ ...version, approved_attachments: null }} editable reviewer={false} onDone={() => undefined} />);
  const input = screen.getByLabelText("Choose a file") as HTMLInputElement;
  await userEvent.upload(input, new File(["%PDF-1.4"], "deck.pdf", { type: "application/pdf" }));
  await waitFor(() => expect(calls.some((c) => c.url.endsWith("/content/CNT_050/attachments") && c.method === "POST")).toBe(true));
  expect(calls.find((c) => c.method === "POST")!.body).toBeInstanceOf(FormData);
});

it("HCP material links open through the HCP route", () => {
  show(<MaterialLinks files={[{ id: 7, file_name: "pitch.pdf", size: 4096 }]} />);
  expect(screen.getByRole("link", { name: /pitch.pdf/ }).getAttribute("href")).toBe("/api/me/materials/7");
});

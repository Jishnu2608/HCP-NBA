// Business-side audit fixes (2026-11-01, docs/Reports/BUSINESS_SIDE_FULL_E2E_AUDIT.md): the
// frontend half of F-05, F-06, F-09, F-10, F-11, F-14, F-15, F-16, F-18, F-19, F-20 and F-21.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { Segmented, plural } from "../ui";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import { rangeProblem } from "./CommercialMeasures";
import { NewContent, ReviewContext } from "./ContentDetail";
import { TaskForm } from "./HcpWork";
import { SendConfirm } from "./NbaDetail";
import { ContentIntent, RepresentativeInbox } from "./Portal";
import Products from "./Products";
import { RepresentativeCard } from "./Territories";

// Which permissions the signed-in test account holds; everything unless a test narrows it.
const perms = vi.hoisted(() => ({ deny: new Set<string>() }));
vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1, permissions: [] }, can: (...p: string[]) => p.some((x) => !perms.deny.has(x)) }),
}));

let routes: Record<string, unknown> = {};
let posted: Array<{ url: string; body: unknown }> = [];

beforeEach(() => {
  posted = [];
  perms.deny.clear();
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST" || init?.method === "PUT") posted.push({ url, body: JSON.parse(String(init.body ?? "{}")) });
      const key = Object.keys(routes)
        .sort((a, b) => b.length - a.length)
        .find((k) => url.includes(k));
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

// --- F-19 ------------------------------------------------------------------------------------------

it("F-19 counts use the right form of the noun", () => {
  expect(plural(1, "delivery", "deliveries")).toBe("1 delivery");
  expect(plural(3, "delivery", "deliveries")).toBe("3 deliveries");
  expect(plural(1, "HCP")).toBe("1 HCP");
  expect(plural(0, "HCP")).toBe("0 HCPs");
});

// --- F-16 ------------------------------------------------------------------------------------------

it("F-16 an invalid date range is caught before any request", () => {
  expect(rangeProblem("2026-08-01", "2026-11-01")).toBeNull();
  expect(rangeProblem("2026-12-01", "2026-01-01")).toMatch(/on or before/);
  expect(rangeProblem("2024-01-01", "2026-11-01")).toMatch(/366 days/);
  expect(rangeProblem("", "2026-11-01")).toMatch(/both dates/);
});

// --- F-14 ------------------------------------------------------------------------------------------

it("F-14 legacy approved content shows neutral wording, a draft still shows what is missing", () => {
  const empty = { purpose: null, intended_audience: null, target_specialty: null, target_all_specialties: false, estimated_reach: null };
  show(<ReviewContext context={empty} status="approved" />);
  expect(screen.getByText(/Submitted before review context was required/)).toBeTruthy();
  expect(screen.queryByText("Not stated")).toBeNull();
  const purpose = screen.getAllByText("Not recorded")[0];
  expect(purpose.className).not.toMatch(/text-bad/);
});

it("F-14 a draft's missing context stays marked", () => {
  show(<ReviewContext context={{ purpose: null, intended_audience: null, estimated_reach: 1, eligible_hcps_now: 1 }} status="draft" />);
  expect(screen.getAllByText("Not stated")[0].className).toMatch(/text-bad/);
  // F-19: "1 HCP", "1 HCP matches".
  expect(screen.getByText("1 HCP")).toBeTruthy();
  expect(screen.getByText(/1 HCP matches the specialty and places now/)).toBeTruthy();
});

// --- F-15 ------------------------------------------------------------------------------------------

it("F-15 sending asks first, naming the recipient and the channel", async () => {
  const confirm = vi.fn();
  const cancel = vi.fn();
  show(<SendConfirm recipient="Dr. Elena Marsh" channel="email" busy={false} onConfirm={confirm} onCancel={cancel} />);
  expect(screen.getByText(/Send to/).textContent).toMatch(/Dr\. Elena Marsh.*email/);
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(cancel).toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: /Confirm and send/ }));
  expect(confirm).toHaveBeenCalled();
});

// --- F-10 ------------------------------------------------------------------------------------------

it("F-10 the HCP's note sits above the answers and goes with the chosen answer", async () => {
  routes = { "/me/inbox/7/intent": { ok: true } };
  show(<ContentIntent item={{ id: 7, intent: null }} />);
  const note = screen.getByLabelText(/Add a note/);
  const answer = screen.getByRole("button", { name: "Request a meeting" });
  expect(note.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await userEvent.type(note, "Tuesdays after 3pm suit me.");
  await userEvent.click(answer);
  await waitFor(() => expect(posted.length).toBe(1));
  expect(posted[0].body).toEqual({ intent: "request_meeting", note: "Tuesdays after 3pm suit me." });
});

// --- F-09 ------------------------------------------------------------------------------------------

it("F-09 the HCP sees the representative authorised from another territory and until when", async () => {
  routes = {
    "/me/representative": {
      assigned: [{ name: "Medical Rep 01", territories: ["Massachusetts, United States"] }],
      authorised: [{ name: "Medical Rep 06", territory: "Texas, United States", expires_at: "2027-01-30T00:00:00Z" }],
      your_territory: "Massachusetts, United States",
    },
    "/me/territory-requests": {
      requests: [{ id: 2, territory: "Texas, United States", status: "approved", rep: "Medical Rep 06", expires_at: "2027-01-30T00:00:00Z" }],
      territories: [],
    },
  };
  show(<RepresentativeCard />);
  expect(await screen.findByText(/Also allowed to contact you/)).toBeTruthy();
  expect(screen.getAllByText(/Medical Rep 06/).length).toBeGreaterThan(0);
  expect(document.body.textContent).toMatch(/until Jan 30, 2027/);
  expect(document.body.textContent).not.toMatch(/@/);
});

// --- F-05 / F-06 -----------------------------------------------------------------------------------

it("F-05 / F-06 the meeting form offers only presentable material, explains the rest and defaults to the HCP's zone", async () => {
  routes = {
    "/hcps/HCP_0001/meeting-options": {
      mode: "in_person",
      hcp_time_zone: "America/New_York",
      time_zones: ["America/Chicago", "America/New_York", "Asia/Kolkata", "UTC"],
      allowed: [{ content_id: "CNT_044", version: 1, title: "SYN-Gluco 100: synthetic outcomes overview", classification: "promotional" }],
      not_allowed: [{ content_id: "CNT_048", version: 2, title: "SYN-Audit 10: synthetic efficacy overview", reason: "Content is not cleared for this channel" }],
    },
  };
  show(<TaskForm hcpId="HCP_0001" defaultKind="meeting" onDone={() => undefined} onCancel={() => undefined} />);
  const zone = (await screen.findByLabelText("Time zone")) as HTMLSelectElement;
  await waitFor(() => expect(zone.value).toBe("America/New_York"));
  expect(screen.getByRole("option", { name: /America\/New York \(the HCP's\)/ })).toBeTruthy();
  expect(screen.queryByRole("option", { name: /Asia\/Calcutta/ })).toBeNull();
  const pitch = screen.getByLabelText(/Approved material to present/);
  expect(pitch.textContent).toMatch(/SYN-Gluco 100/);
  expect(pitch.textContent).not.toMatch(/SYN-Audit 10/);
  expect(screen.getByText(/1 approved item cannot be presented/)).toBeTruthy();
  expect(document.body.textContent).toMatch(/SYN-Audit 10: synthetic efficacy overview: Content is not cleared for this channel/);
});

// --- F-11 / F-18 -----------------------------------------------------------------------------------

it("F-11 / F-18 products show readable places and a therapy-area list", async () => {
  routes = {
    "/products": [
      {
        product_id: "PRD_004", name: "SYN-Audit 10 (synthetic)", therapy_area: "Cardiovascular", indication: "Synthetic", synthetic: true,
        approvals: [{ country: "US", country_name: "United States", region: "MA", place_label: "Massachusetts, United States", status: "not_approved", status_label: "Not approved", reference: null }],
      },
    ],
    "/content/options": { countries: [{ code: "US", name: "United States" }], regions: {}, therapy_areas: ["Diabetes", "Cardiovascular", "Cholesterol"] },
    "/legal/jurisdictions": { countries: [{ code: "US", name: "United States" }], us_states: [], regions: { US: [{ code: "MA", name: "Massachusetts" }] } },
  };
  show(<Products />);
  expect(await screen.findByText(/Massachusetts, United States: Not approved/)).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/\(MA\)/);
  expect(screen.getAllByText("Synthetic").length).toBeGreaterThan(0);
  await userEvent.click(screen.getByRole("button", { name: /New product/ }));
  const area = screen.getByLabelText("Therapy area") as HTMLSelectElement;
  expect(area.tagName).toBe("SELECT");
  expect(Array.from(area.options).map((o) => o.value)).toEqual(["", "Diabetes", "Cardiovascular", "Cholesterol"]);
});

// --- F-21 ------------------------------------------------------------------------------------------

it("F-21 a segmented filter that overflows its strip says so and fades the hidden edge", async () => {
  const width = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth");
  const scroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollWidth");
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 300 });
  Object.defineProperty(HTMLElement.prototype, "scrollWidth", { configurable: true, get: () => 600 });
  try {
    show(
      <Segmented
        label="View"
        value="a"
        onChange={() => undefined}
        options={["a", "b", "c", "d", "e", "f"].map((v) => ({ value: v, label: `Option ${v}`, count: 1 }))}
      />,
    );
    const group = screen.getByRole("radiogroup", { name: "View" });
    const strip = group.parentElement!;
    await act(async () => undefined);
    expect(strip.dataset.overflow).toBe("true");
    expect(strip.className).toMatch(/mask-image/);
  } finally {
    if (width) Object.defineProperty(HTMLElement.prototype, "clientWidth", width);
    if (scroll) Object.defineProperty(HTMLElement.prototype, "scrollWidth", scroll);
  }
});

// --- F-20 ------------------------------------------------------------------------------------------

it("F-20 the approved signature stays and the sending representative is named beside it", async () => {
  routes = {
    "/me/inbox": [
      {
        id: 11, channel: "email", ts: "2026-11-01T09:14:00Z", subject: "Spotting non-adherence early",
        body: ["Dear Dr. Marsh,", "", "Practical signals.", "", "Kind regards,", "Medical Engagement Team"].join("\n"),
        status: "opened", responded: null, can_refill: false, channel_note: null, content_notice: null,
        product: null, intent: null, content_title: "Spotting non-adherence early", content_version: 1, sent_by: "Medical Rep 01", attachments: [], conversation: [], can_ask: false,
      },
    ],
    "/insights/hcp": { by_product: { products: [] } },
    "/me/meetings": { items: [] },
    "/me/representative": { assigned: [], authorised: [], your_territory: null },
    "/me/territory-requests": { requests: [], territories: [] },
  };
  perms.deny.add("self:consent:manage"); // an HCP, not a patient
  show(<RepresentativeInbox />);
  expect(await screen.findByText(/Medical Engagement Team/)).toBeTruthy();
  expect(screen.getByText("Sent by Medical Rep 01")).toBeTruthy();
});

// --- F-07 ------------------------------------------------------------------------------------------

it("F-07 choosing promotional never leaves the material labelled HCP education", async () => {
  routes = {
    "/content/options": {
      action_types: [
        { code: "hcp_education", label: "HCP education" },
        { code: "share_study", label: "Study summary" },
        { code: "rep_visit", label: "Detail aid for a rep visit" },
      ],
      channels: [{ code: "email", label: "Email" }], measures: [{ code: "diabetes", label: "Type 2 diabetes" }],
      specialties: [], countries: [{ code: "US", name: "United States" }], therapy_areas: [],
    },
    "/products": [{ product_id: "PRD_001", name: "SYN-Gluco 100 (synthetic)", approvals: [{ country: "US", status: "approved" }] }],
    "/legal/jurisdictions": { countries: [{ code: "US", name: "United States" }], us_states: [], regions: {} },
  };
  show(<NewContent />);
  const kind = (await screen.findByLabelText("Kind of material")) as HTMLSelectElement;
  await waitFor(() => expect(kind.options.length).toBe(3));
  expect(kind.value).toBe("hcp_education");
  await userEvent.click(screen.getByLabelText("Promotional (about a product)"));
  expect(kind.value).toBe("share_study");
  expect(Array.from(kind.options).map((o) => o.value)).not.toContain("hcp_education");
});

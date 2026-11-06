// The MLR decision panel under BIZ-12 (2026-10-31): a possibly minor revision is confirmed with
// one click, material changes say so, and a reviewer who wrote the version cannot approve it.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { DecisionPanel } from "./ContentDetail";

vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 9, permissions: [] }, can: () => true }),
}));

const pending = (over: Record<string, unknown>) => ({
  content_id: "CNT_050", version: 2, mlr_status: "pending", review_owner_user_id: 9, four_eyes: false,
  revision: null, actions: { decide: ["approve", "request_changes", "reject"] }, ...over,
});

let posted: Array<{ url: string; body: Record<string, unknown> }> = [];

beforeEach(() => {
  posted = [];
  vi.unstubAllGlobals();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.body) posted.push({ url, body: JSON.parse(String(init.body)) });
      return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
});

function show(c: Record<string, unknown>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <DecisionPanel c={c} onDone={() => undefined} />
    </QueryClientProvider>,
  );
}

it("confirms a possibly minor revision with one click", async () => {
  show(
    pending({
      revision: { kind: "possibly_minor", changed_fields: ["body"], light_review_of: "CNT_012" },
      actions: { decide: ["approve", "confirm_minor", "request_changes", "reject"] },
    }),
  );
  expect(screen.getByText("Flagged as a possibly minor revision")).toBeTruthy();
  expect(screen.getByText(/Changed: wording/)).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: /Confirm minor revision/ }));
  await waitFor(() => expect(posted.some((p) => p.body.decision === "confirm_minor")).toBe(true));
});

it("says a material revision needs the full review and offers no light confirmation", () => {
  show(pending({ revision: { kind: "material", changed_fields: ["claims", "safety_info"], light_review_of: null } }));
  expect(screen.getByText("Material changes: full review")).toBeTruthy();
  expect(screen.getByText(/claims, safety information/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Confirm minor revision/ })).toBeNull();
});

it("tells the reviewer who wrote the version that another reviewer must approve it", () => {
  show(pending({ four_eyes: true, actions: { decide: ["request_changes", "reject"] } }));
  expect(screen.getByText("You wrote this version")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Approve version/ })).toBeNull();
  expect(screen.getByRole("button", { name: /Request changes/ })).toBeTruthy();
});

// Separate medical, legal and regulatory sign-off (rule 78): one discipline per reviewer, and no
// single "Approve" control.
it("signs off one discipline and shows who signed the others", async () => {
  show(
    pending({
      actions: { decide: ["sign_off", "request_changes", "reject"] },
      signoff: {
        signed: [{ discipline: "medical", reviewer_user_id: 4, reviewer_name: "Priya Nair", signed_at: "2026-11-04T10:00:00Z", note: null }],
        mine: ["legal", "regulatory"],
        can_sign: ["legal", "regulatory"],
      },
    }),
  );
  expect(screen.queryByRole("button", { name: /Approve version/ })).toBeNull();
  expect(screen.getByText(/Priya Nair/)).toBeTruthy();
  expect(screen.getByText(/Signed off: 1 of 3/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Sign off medical review/ })).toBeNull();
  const legal = screen.getByRole("button", { name: /Sign off legal review/ });
  expect((legal as HTMLButtonElement).disabled).toBe(true);
  const fieldset = legal.closest("fieldset") as HTMLElement;
  await userEvent.click(fieldset.querySelector('input[type="radio"]') as HTMLElement);
  await userEvent.click(legal);
  await waitFor(() =>
    expect(posted.some((p) => p.body.decision === "sign_off" && p.body.discipline === "legal")).toBe(true),
  );
});

it("offers no sign-off in a discipline the reviewer is not qualified for", () => {
  show(pending({ actions: { decide: ["sign_off", "request_changes", "reject"] }, signoff: { signed: [], mine: ["medical"], can_sign: ["medical"] } }));
  expect(screen.getByRole("button", { name: /Sign off medical review/ })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Sign off legal review/ })).toBeNull();
  expect(screen.getAllByText(/qualified in (legal|regulatory) review signs this off/)).toHaveLength(2);
});

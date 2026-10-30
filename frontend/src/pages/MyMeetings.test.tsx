// The HCP's meetings with their representative (BIZ-01, 2026-10-31).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../toast";
import { MyMeetings } from "./MyMeetings";

const meeting = (over: Record<string, unknown>) => ({
  id: 1, scheduled_at: "2099-03-02T10:00:00Z", timezone: "Europe/London", mode: "in_person",
  mode_label: "In person", representative: "Medical Rep 01", content: { content_id: "CNT_044", title: "Outcomes study" },
  requested_by_hcp: true, state: "waiting", response: null, responded_at: null, response_note: null, can_respond: true,
  ...over,
});

let calls: Array<{ url: string; body: unknown }> = [];

function serve(items: unknown[]) {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const body = url.endsWith("/respond") ? meeting({ state: "declined" }) : { items };
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MyMeetings />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.unstubAllGlobals());

it("shows when, how, with whom and about what, with accept, decline and a calendar file", async () => {
  serve([meeting({}), meeting({ id: 2, state: "cancelled_opt_out", can_respond: false })]);
  show();
  expect(await screen.findByText("Meetings with your representative")).toBeTruthy();
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
  expect(screen.getAllByText(/In person with Medical Rep 01/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/Outcomes study/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/GMT|BST|UTC/).length).toBeGreaterThan(0);
  expect(screen.getByRole("button", { name: "Accept" })).toBeTruthy();
  expect(screen.getByRole("link", { name: /Add to calendar/ }).getAttribute("href")).toBe("/api/me/meetings/1/calendar");
  expect(screen.getByText(/Earlier and cancelled \(1\)/)).toBeTruthy();
  expect(screen.getByText("Cancelled: you opted out of this kind of contact")).toBeTruthy();
});

it("a decline carries the optional note for the representative", async () => {
  serve([meeting({})]);
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Decline" }));
  fireEvent.change(screen.getByLabelText(/Note for your representative/), { target: { value: "Thursday suits me" } });
  fireEvent.click(screen.getByRole("button", { name: "Decline the meeting" }));
  await waitFor(() => expect(calls.some((c) => c.url.endsWith("/me/meetings/1/respond"))).toBe(true));
  const sent = calls.find((c) => c.url.endsWith("/respond"))!;
  expect(sent.body).toEqual({ response: "decline", note: "Thursday suits me" });
});

it("shows nothing when no meeting was ever booked", async () => {
  serve([]);
  show();
  await waitFor(() => expect(screen.queryByText("Loading meetings")).toBeNull());
  expect(screen.queryByText("Meetings with your representative")).toBeNull();
});

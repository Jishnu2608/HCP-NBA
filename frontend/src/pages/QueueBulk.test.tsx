// Bulk approve-and-send (F7): confirmation first, then one line per item with its outcome.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { useState } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { BulkBar } from "./Queue";

let posted: Array<Record<string, unknown>> = [];
beforeEach(() => {
  posted = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.body) posted.push(JSON.parse(String(init.body)));
      const body = {
        completed: 1, skipped: 1, blocked: 0, failed: 0,
        results: [
          { id: 1, outcome: "completed", reason: "Approved and sent." },
          { id: 2, outcome: "skipped", reason: "Contact limit reached for this person.", next_allowed: "2026-11-12" },
        ],
      };
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
});

function Harness() {
  const [selected, setSelected] = useState<number[]>([]);
  return <BulkBar rows={[{ id: 1, status: "ready_for_review" }, { id: 2, status: "approved" }, { id: 3, status: "sent" }]} selected={selected} setSelected={setSelected} />;
}

it("selects the ready items, asks for confirmation and lists every outcome", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Harness />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await userEvent.click(screen.getByRole("button", { name: /Select all ready on this page/ }));
  expect(screen.getByText("2 selected")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: /Approve and send/ }));
  expect(posted).toHaveLength(0);
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(posted[0]?.ids).toEqual([1, 2]));
  expect(await screen.findByText(/1 sent, 1 skipped, 0 blocked, 0 failed/)).toBeTruthy();
  expect(screen.getByText(/Next allowed 2026-11-12/)).toBeTruthy();
});

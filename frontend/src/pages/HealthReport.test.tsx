import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../toast";
import { HealthReportButtons } from "./HealthReport";

function renderButtons() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <HealthReportButtons />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

beforeEach(() => {
  document.cookie = "nba_csrf=test-token";
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("HealthReportButtons", () => {
  it("posts with the CSRF header and saves the PDF without storing it in the browser", async () => {
    const calls: Array<{ path: string; method?: string; csrf?: string | null }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ path: String(input), method: init?.method, csrf: new Headers(init?.headers).get("X-CSRF-Token") });
        return new Response(new Blob(["%PDF-1.4"], { type: "application/pdf" }), {
          status: 200,
          headers: { "content-type": "application/pdf" },
        });
      }),
    );
    const created = vi.fn(() => "blob:report");
    const revoked = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: created, revokeObjectURL: revoked }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const user = renderButtons();
    await user.click(screen.getByRole("button", { name: /download my report/i }));
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(calls).toEqual([{ path: "/api/me/report", method: "POST", csrf: "test-token" }]);
    const file = (created.mock.calls[0] as unknown as [File])[0];
    expect(file.type).toBe("application/pdf");
    expect(file.name).toMatch(/^my-health-report-\d{4}-\d{2}-\d{2}\.pdf$/);
    expect(JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage })).toBe("{}{}");
    click.mockRestore();
  });

  it("says when the download limit is reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: { code: "rate_limited", message: "Too many attempts." } }), {
            status: 429,
            headers: { "content-type": "application/json" },
          }),
      ),
    );
    const user = renderButtons();
    await user.click(screen.getByRole("button", { name: /download my report/i }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/several reports recently/);
  });
});

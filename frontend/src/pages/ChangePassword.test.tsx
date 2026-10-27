import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChangePasswordDialog } from "./ChangePassword";

type Reply = { status: number; body: unknown };

function mockServer(replies: Reply[]) {
  const calls: Array<{ path: string; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ path: String(input), body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const reply = replies.shift() ?? { status: 200, body: {} };
      return new Response(JSON.stringify(reply.body), {
        status: reply.status,
        headers: { "content-type": "application/json" },
      });
    }),
  );
  return calls;
}

const CURRENT = "Current-pass-2026";
const NEW = "Brand-new-pass-2027";

function renderDialog() {
  const onClose = vi.fn();
  const onChanged = vi.fn();
  render(<ChangePasswordDialog onClose={onClose} onChanged={onChanged} />);
  return { onClose, onChanged, user: userEvent.setup() };
}

async function fill(user: ReturnType<typeof userEvent.setup>, current = CURRENT, next = NEW, confirm = NEW) {
  await user.type(screen.getByLabelText(/^current password/i), current);
  await user.type(screen.getByLabelText(/^new password/i), next);
  await user.type(screen.getByLabelText(/^confirm new password/i), confirm);
}

beforeEach(() => {
  document.cookie = "nba_csrf=test-token";
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("ChangePasswordDialog", () => {
  it("sends the three fields once and signs out on success, keeping nothing in the browser", async () => {
    const calls = mockServer([{ status: 200, body: { changed: true, signed_out: true } }]);
    const { user, onChanged } = renderDialog();
    await fill(user);
    await user.click(screen.getByRole("button", { name: "Change password" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
    expect(calls).toEqual([
      { path: "/api/auth/password", body: { current_password: CURRENT, password: NEW, confirm_password: NEW } },
    ]);
    const stored = JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage }) + document.cookie;
    expect(stored).not.toContain(CURRENT);
    expect(stored).not.toContain(NEW);
  });

  it("shows a wrong current password and clears that field", async () => {
    mockServer([
      { status: 400, body: { detail: { code: "wrong_password", message: "Your current password is incorrect." } } },
    ]);
    const { user, onChanged } = renderDialog();
    await fill(user);
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("Your current password is incorrect.")).toBeTruthy();
    expect((screen.getByLabelText(/^current password/i) as HTMLInputElement).value).toBe("");
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("cannot be submitted until the new password meets the rules and matches", async () => {
    const calls = mockServer([]);
    const { user } = renderDialog();
    await fill(user, CURRENT, "short", "short");
    expect((screen.getByRole("button", { name: "Change password" }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls).toEqual([]);
  });

  it("closes without sending anything", async () => {
    const calls = mockServer([]);
    const { user, onClose } = renderDialog();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalled();
    expect(calls).toEqual([]);
  });
});

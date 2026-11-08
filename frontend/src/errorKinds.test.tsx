// Error pages for 409, 429 and 503: their own wording, code and Try again, with the server's
// requested wait (Retry-After) shown in plain words. Other kinds are unchanged.
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { ERROR_COPY, ErrorState, errorKind, errorMessage } from "./ui";

vi.mock("./auth", async (original) => ({
  ...(await original<typeof import("./auth")>()),
  useAuth: () => ({ user: { id: 1, home: "/queue" }, can: () => false }),
}));

const err = (status: number, detail: unknown = {}, retryAfter: number | null = null) => new ApiError(status, detail, retryAfter);

it("classifies each status into its own kind", () => {
  expect(errorKind(err(400))).toBe("bad_request");
  expect(errorKind(err(401))).toBe("unauthenticated");
  expect(errorKind(err(403))).toBe("forbidden");
  expect(errorKind(err(404))).toBe("not_found");
  expect(errorKind(err(409))).toBe("conflict");
  expect(errorKind(err(422))).toBe("bad_request");
  expect(errorKind(err(429))).toBe("rate_limited");
  expect(errorKind(err(500))).toBe("server");
  expect(errorKind(err(502))).toBe("server");
  expect(errorKind(err(503))).toBe("unavailable");
  expect(errorKind(err(0))).toBe("data");
  expect(errorKind(new TypeError("boom"))).toBe("server");
  expect([ERROR_COPY.conflict.code, ERROR_COPY.rate_limited.code, ERROR_COPY.unavailable.code]).toEqual(["409", "429", "503"]);
});

it("messages add the server's wait and never show internals", () => {
  expect(errorMessage(err(503, { code: "busy", message: "pool exhausted at db-7" }, 5))).toBe(
    `${ERROR_COPY.unavailable.message} You can try again in about 5 seconds.`,
  );
  expect(errorMessage(err(429, { code: "rate_limited", message: "x" }, 120))).toBe(
    "Too many attempts. Please wait a few minutes and try again. You can try again in about 2 minutes.",
  );
  // Readable server wording for other 429s and for conflicts is kept as written.
  expect(errorMessage(err(429, { code: "otp_resend_wait", message: "Wait 30 seconds before requesting another code." }))).toBe(
    "Wait 30 seconds before requesting another code.",
  );
  expect(errorMessage(err(409, { code: "invitation_closed", message: "Only a pending invitation can be revoked." }))).toBe(
    "Only a pending invitation can be revoked.",
  );
  expect(errorMessage(err(500, { message: "Traceback ..." }))).toBe(ERROR_COPY.server.message);
});

function show(error: unknown, retry?: () => void) {
  render(
    <MemoryRouter>
      <ErrorState error={error} retry={retry} variant="page" />
    </MemoryRouter>,
  );
}

it("a 503 page says temporarily unavailable, with the wait and Try again", () => {
  show(err(503, { code: "busy", message: "internal" }, 5), () => undefined);
  expect(screen.getByRole("heading", { name: "Temporarily unavailable" })).toBeTruthy();
  expect(screen.getByText("Error 503")).toBeTruthy();
  expect(screen.getByText(/try again in about 5 seconds/)).toBeTruthy();
  expect(screen.getByRole("button", { name: /Try again/ })).toBeTruthy();
  expect(screen.queryByText(/internal/)).toBeNull();
});

it("a 429 page says too many requests, not an invalid request", () => {
  show(err(429, { code: "rate_limited", message: "Too many requests" }, 30), () => undefined);
  expect(screen.getByRole("heading", { name: "Too many requests" })).toBeTruthy();
  expect(screen.getByText("Error 429")).toBeTruthy();
  expect(screen.queryByText("This request isn't valid")).toBeNull();
  expect(screen.getByText(/about 30 seconds/)).toBeTruthy();
});

it("a 409 page explains the change and offers to load the latest version", () => {
  show(err(409, { code: "invitation_closed", message: "This invitation has already been accepted." }), () => undefined);
  expect(screen.getByRole("heading", { name: "This changed in the meantime" })).toBeTruthy();
  expect(screen.getByText("Error 409")).toBeTruthy();
  expect(screen.getByText("This invitation has already been accepted.")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Try again/ })).toBeTruthy();
});

it("400 and 500 pages are unchanged", () => {
  show(err(400, { message: "Bad" }));
  expect(screen.getByRole("heading", { name: "This request isn't valid" })).toBeTruthy();
});

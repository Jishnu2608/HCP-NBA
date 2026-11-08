// P1 — Loading, empty and error states (plan area G), forced by faking server answers for one
// request in this browser only. The server and its data are not changed.
import { test, expect } from "./fixtures";

const json = (status: number, body: unknown) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

test("a slow answer shows a loading state, never a blank page", async ({ as }) => {
  const page = await as("cm");
  await page.route("**/api/patients?*", async (route) => {
    await new Promise((r) => setTimeout(r, 3000));
    await route.continue();
  });
  await page.goto("/patients");
  await expect(page.getByRole("status").filter({ hasText: /\S/ }).or(page.getByText(/loading/i)).first()).toBeVisible({ timeout: 1500 });
  await expect(page.getByRole("table").first()).toBeVisible({ timeout: 15_000 });
});

test("a server error shows the error state, and Try again recovers", async ({ as }) => {
  const page = await as("cm");
  let fail = true;
  await page.route("**/api/patients?*", (route) => (fail ? route.fulfill(json(500, { detail: "boom" })) : route.continue()));
  await page.goto("/patients");
  await expect(page.getByText(/patients could not be loaded/i)).toBeVisible();
  fail = false;
  await page.getByRole("button", { name: /try again/i }).click();
  await expect(page.getByRole("table").first()).toBeVisible();
});

test("an empty answer shows the empty state", async ({ as }) => {
  const page = await as("cm");
  await page.route("**/api/patients?*", (route) => route.fulfill(json(200, { total: 0, by_risk: {}, items: [] })));
  await page.goto("/patients");
  await expect(page.getByText(/no patients in this view/i)).toBeVisible();
});

test("a session that ends mid-visit sends the user to sign-in", async ({ as }) => {
  const page = await as("cm");
  await page.goto("/patients");
  await expect(page.getByRole("table").first()).toBeVisible();
  await page.route("**/api/**", (route) =>
    route.fulfill(json(401, { detail: { code: "not_authenticated", message: "Sign in to continue." } })),
  );
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /care requests/i }).click();
  await expect(page).toHaveURL(/\/login$|\/$/, { timeout: 15_000 });
});

test("a refused request shows the access message, not a crash", async ({ as }) => {
  const page = await as("cm");
  await page.route("**/api/care/requests*", (route) =>
    route.fulfill(json(403, { detail: { code: "forbidden", message: "Your account is not permitted to do this." } })),
  );
  await page.goto("/care");
  await expect(page.getByText(/not permitted|access restricted|could not be loaded/i).first()).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
});

test("an engine operation that is already running shows the busy message", async ({ as }) => {
  const page = await as("admin");
  await page.route("**/api/admin/cycle", (route) =>
    route.fulfill(json(409, { detail: { code: "job_active", message: "Another engine operation is already queued or running.", job: null } })),
  );
  await page.goto("/admin");
  await page.getByRole("button", { name: /run cycle now/i }).click();
  await expect(page.getByText(/already queued or running/i)).toBeVisible();
});

// 429, 503 and 409 have their own pages: their own title and code, the server's requested wait
// in plain words, and Try again; never "This request isn't valid" or a 500.
for (const [status, heading, code, wait] of [
  [429, "Too many requests", "Error 429", /about 30 seconds/],
  [503, "Temporarily unavailable", "Error 503", /about 5 seconds/],
  [409, "This changed in the meantime", "Error 409", null],
] as const) {
  test(`a ${status} answer shows its own page and Try again recovers`, async ({ as }) => {
    const page = await as("cm");
    let fail = true;
    const detail = { code: status === 409 ? "conflict" : status === 429 ? "rate_limited" : "busy", message: "Server wording." };
    await page.route("**/api/patients?*", (route) =>
      fail
        ? route.fulfill({ ...json(status, { detail }), headers: wait ? { "Retry-After": status === 429 ? "30" : "5" } : {} })
        : route.continue(),
    );
    await page.goto("/patients");
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    await expect(page.getByText(code)).toBeVisible();
    await expect(page.getByText("This request isn't valid")).toHaveCount(0);
    if (wait) await expect(page.getByText(wait)).toBeVisible();
    fail = false;
    await page.getByRole("button", { name: /try again/i }).click();
    await expect(page.getByRole("table").first()).toBeVisible();
  });
}

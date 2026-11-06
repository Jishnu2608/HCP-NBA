// P0 — Core journeys (plan area B): sign-in, the review queue, the patient list and masking, and
// MLR separation of duties. J3 (reviewer invitation) runs in auth.setup.ts; the demo reset (J9)
// runs last, in zz-destructive-reset.spec.ts, because it ends every session.
import path from "node:path";
import { AUTH_DIR, test, expect } from "./fixtures";
import { account, credentials, signIn } from "./support";

test.describe("J1 sign-in and sign-out", () => {
  test("a wrong password shows one generic message and no session", async ({ page }) => {
    const { email } = account("cm01");
    await page.goto("/login");
    await page.getByLabel(/email/i).fill(email);
    await page.getByLabel(/^password/i).fill("Not-the-password-1");
    await page.getByRole("button", { name: /^sign in$/i }).click();
    await expect(page.getByText(/incorrect email or password/i)).toBeVisible();
    await expect(page).toHaveURL(/\/login$/);
    expect((await page.context().cookies()).some((c) => c.name === "nba_session")).toBe(false);
  });

  test("an unknown email gets exactly the same message", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel(/email/i).fill("nobody-here@example.org");
    await page.getByLabel(/^password/i).fill("Not-the-password-1");
    await page.getByRole("button", { name: /^sign in$/i }).click();
    await expect(page.getByText(/incorrect email or password/i)).toBeVisible();
  });

  test("signing in and out returns to the public site", async ({ page }) => {
    await signIn(page, "rep01");
    await expect(page).toHaveURL(/\/queue$/);
    await page.getByRole("button", { name: /sign out/i }).first().click();
    await expect(page).toHaveURL(/\/login$|\/$/);
    await page.goto("/queue");
    await expect(page).not.toHaveURL(/\/queue$/);
  });
});

test.describe("J4 review queue", () => {
  test("a care manager approves and sends a ready recommendation, and it is recorded", async ({ as, api }) => {
    const cm = await api("cm");
    const list = await (await cm.get("/api/nba?status=ready_for_review&limit=200")).json();
    const today = new Date().toISOString().slice(0, 10);
    const item = list.items.find(
      (n: { channel: string; scheduled_for?: string }) =>
        ["sms", "email", "portal"].includes(n.channel) && (!n.scheduled_for || n.scheduled_for <= today),
    );
    test.skip(!item, "no written-channel recommendation due today in the seeded data");
    const page = await as("cm");
    await page.goto("/queue");
    await expect(page.getByRole("table").first().or(page.getByRole("list").first())).toBeVisible();
    await page.goto(`/nba/${item.id}`);
    await expect(page.getByText(/why now|reason/i).first()).toBeVisible();
    await page.getByRole("button", { name: /^approve and send/i }).click();
    await expect(page.getByText(/approved and sent|message sent/i).first()).toBeVisible();
    const after = await (await cm.get(`/api/nba/${item.id}`)).json();
    expect(["sent", "responded"]).toContain(after.status);
    const audit = await (await api("admin")).get(`/api/audit?nba_id=${item.id}&limit=50`);
    const actions = (await audit.json()).items.map((a: { action: string }) => a.action);
    expect(actions).toEqual(expect.arrayContaining(["nba_approved", "nba_sent"]));
  });

  test("a rep cannot act on a patient recommendation, even by a direct request", async ({ api }) => {
    const cm = await api("cm");
    const list = await (await cm.get("/api/nba?status=ready_for_review&limit=5")).json();
    test.skip(!list.items.length, "no ready patient recommendation");
    const rep = await api("rep");
    const response = await rep.post(`/api/nba/${list.items[0].id}/approve`, { data: {} });
    expect([403, 404]).toContain(response.status());
  });
});

test.describe("J5 patient list and masking", () => {
  test("admin pages through every patient; names are masked for admin", async ({ as }) => {
    const page = await as("admin");
    await page.goto("/patients");
    const pager = page.getByRole("navigation", { name: "Pagination" });
    await expect(pager).toBeVisible();
    await expect(pager.getByText(/^1–100 of \d+/)).toBeVisible();
    const names = await page.getByRole("table").first().getByRole("link").allInnerTexts();
    expect(names.length).toBeGreaterThan(0);
    for (const name of names.slice(0, 20)) expect(name, "admin sees masked names").toMatch(/\*/);
    await pager.getByRole("button", { name: "Next" }).click();
    await expect(pager.getByText(/^101–200 of \d+/)).toBeVisible();
  });

  test("a care manager sees own patients unmasked, can search by id and filter by risk", async ({ as, api }) => {
    const mine = await (await (await api("cm")).get("/api/patients?limit=3")).json();
    const page = await as("cm");
    await page.goto("/patients");
    const table = page.getByRole("table").first();
    await expect(table).toBeVisible();
    const first = (await table.getByRole("link").first().innerText()).trim();
    expect(first, "a care manager sees own patients unmasked").not.toMatch(/\*/);
    await page.getByLabel("Search patients").fill(mine.items[0].patient_id);
    await expect(table.getByRole("row")).toHaveCount(2); // header + one patient
    await page.getByLabel("Search patients").fill("");
    await page.getByRole("radio", { name: /high risk/i }).or(page.getByRole("button", { name: /high risk/i })).first().click();
    await expect(table.getByText(/medium|low/i)).toHaveCount(0);
  });
});

test.describe("J8 MLR separation of duties", () => {
  test("only Compliance gets the approve control, and the server refuses admin's forced approval", async ({ as, api }) => {
    const reviewer = await api("reviewer");
    const all = await (await reviewer.get("/api/content")).json();
    const items = Array.isArray(all) ? all : all.items;
    const pending = items.find((c: { mlr_status?: string; status?: string }) => (c.mlr_status ?? c.status) === "pending");
    test.skip(!pending, "no pending content in the seeded data");
    const mlr = await as("reviewer");
    await mlr.goto(`/content/${pending.content_id}`);
    await expect(mlr.getByRole("button", { name: /^sign off medical review/i })).toBeVisible();

    const admin = await as("admin");
    await admin.goto(`/content/${pending.content_id}`);
    await expect(admin.getByRole("heading").first()).toBeVisible();
    await expect(admin.getByRole("button", { name: /^sign off/i })).toHaveCount(0);
    const forced = await (await api("admin")).post(`/api/content/${pending.content_id}/review`, {
      data: {
        decision: "approve",
        medical: { verdict: "ok", note: "" },
        legal: { verdict: "ok", note: "" },
        regulatory: { verdict: "ok", note: "" },
      },
    });
    expect(forced.status(), "admin approval must be refused by the server").toBe(403);
  });

  // Rule 78: three different qualified reviewers sign medical, legal and regulatory; the third
  // sign-off approves the version. No reviewer can approve alone.
  test("three reviewers sign off medical, legal and regulatory and the version is approved", async ({ api, browser }) => {
    const reviewer = await api("reviewer");
    const all = await (await reviewer.get("/api/content")).json();
    const items = Array.isArray(all) ? all : all.items;
    const pending = items.filter((c: { mlr_status?: string; status?: string }) => (c.mlr_status ?? c.status) === "pending");
    test.skip(pending.length === 0, "no pending content in the seeded data");
    const target = pending[pending.length - 1];
    const signers: Array<[string, "medical" | "legal" | "regulatory"]> = [
      ["reviewer", "medical"],
      ["reviewer2", "legal"],
      ["reviewer3", "regulatory"],
    ];
    for (const [who, discipline] of signers) {
      const context = await browser.newContext({ storageState: path.join(AUTH_DIR, `${who}.json`), baseURL: credentials().base_url });
      const page = await context.newPage();
      await page.goto(`/content/${target.content_id}`);
      await expect(page.getByRole("button", { name: /^approve version/i })).toHaveCount(0);
      const box = page.locator(`fieldset[data-discipline="${discipline}"]`);
      const sign = box.getByRole("button", { name: new RegExp(`^sign off ${discipline} review`, "i") });
      await expect(sign).toBeDisabled();
      await box.getByRole("radio", { name: "No concern" }).check();
      await expect(sign).toBeEnabled();
      // Wait for the sign-off itself to be saved before moving on.
      const [saved] = await Promise.all([
        page.waitForResponse((r) => r.url().endsWith(`/api/content/${target.content_id}/review`) && r.request().method() === "POST"),
        sign.click(),
      ]);
      expect(saved.status(), await saved.text()).toBe(200);
      if (discipline === "regulatory") await expect(page.getByText(/MLR approved/i).first()).toBeVisible();
      else await expect(box.getByText(/Signed off/)).toBeVisible();
      await context.close();
    }
    const after = await (await reviewer.get(`/api/content/${target.content_id}`)).json();
    expect(after.mlr_status ?? after.status).toBe("approved");
  });
});

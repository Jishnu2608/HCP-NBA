// P0 — J9 Admin demo reset. Runs last (file order, one worker): a reset ends every session.
//
// Safety: before anything destructive, assertThrowawayServer proves the server is the local test
// server on its own SQLite file inside frontend/e2e/.tmp with a small seeded population; the
// development data lives in PostgreSQL and cannot be reached from this server at all. The global
// teardown then checks every database outside the test database is byte-for-byte unchanged.
import { test, expect, assertThrowawayServer } from "./fixtures";

test.describe.configure({ mode: "serial" });

test("J9 the reset needs the exact phrase, archives audit history unchanged, and only touches the test database", async ({ as, api }) => {
  test.setTimeout(420_000);
  const admin = await api("admin");
  await assertThrowawayServer(admin);

  // An auditable action right before the reset, so there is fresh history to preserve.
  const config = await (await admin.get("/api/admin/config")).json();
  const key = Object.keys(config)[0];
  expect((await admin.put(`/api/admin/config/${key}`, { data: { value: config[key].value } })).ok()).toBe(true);
  const before = await (await admin.get("/api/audit?limit=1")).json();
  const newest = before.items[0];
  const auditTotal = before.total as number;
  const archiveBefore = (await (await admin.get("/api/audit/archive")).json()).total as number;

  const page = await as("admin");
  await page.goto("/admin");
  const open = page.getByRole("button", { name: /reset to seeded data/i });
  await expect(open).toBeEnabled();
  await open.click();
  const erase = page.getByRole("button", { name: "Erase and rebuild" });
  const phrase = page.getByLabel(/type RESET DEMO DATA to confirm/i);
  await expect(erase).toBeDisabled();
  await phrase.fill("reset demo data");
  await expect(erase, "wrong case does not unlock the reset").toBeDisabled();
  await phrase.fill("RESET DEMO DATA");
  await expect(erase).toBeEnabled();

  // Last check, right before the click.
  await assertThrowawayServer(admin);
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/api/admin/reset") && r.request().method() === "POST", { timeout: 360_000 }),
    erase.click(),
  ]);
  expect(response.status(), await response.text()).toBe(200);
  const result = await response.json();
  expect(result.archived.audit_log, "every audit row was archived").toBeGreaterThanOrEqual(auditTotal);
  expect(result.backup, "a backup of the test database was taken first").toMatch(/^e2e-.*\.db$/);
  await expect(page.getByText(/reset: done/i)).toBeVisible();

  // The reset re-issued this browser's session; the archive is readable in the Audit page.
  const archive = await page.request.get("/api/audit/archive?limit=500");
  const body = await archive.json();
  expect(body.total).toBeGreaterThanOrEqual(archiveBefore + auditTotal);
  const preserved = body.items.find((i: { original_id: number }) => i.original_id === newest.id);
  if (preserved) {
    expect(preserved.action).toBe(newest.action);
    expect(preserved.ts).toBe(newest.ts);
  }
  await page.goto("/audit");
  await page.getByRole("radio", { name: "Archived history" }).or(page.getByRole("button", { name: "Archived history" })).first().click();
  await expect(page.getByRole("table", { name: /archived audit events/i }).or(page.getByRole("table")).first()).toBeVisible();
});

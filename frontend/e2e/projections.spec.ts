// Forward simulation (F10), end to end in the browser against the real API and worker, on the
// throwaway test server only. Covers: the Engine > Projections tab, creating a projection with an
// alternative scenario and per-person capacity, the runtime estimate, progress, cancelling a
// separate run, results (scenario comparison, observed and simulated labels, the mandatory
// warning, the seed-range label), the aggregate CSV and its contents, retention reminders, audited
// deletion with typed confirmation, access refused for other roles, and axe in both themes.
import AxeBuilder from "@axe-core/playwright";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { APIRequestContext, Page } from "@playwright/test";
import { assertThrowawayServer, authFile, expect, test } from "./fixtures";
import { credentials } from "./support";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PYTHON = path.resolve(HERE, "..", "..", "backend", ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const WARNING =
  "Projection based on synthetic data and stated simulation assumptions. Results describe simulated software behaviour and are not clinical evidence or proof of real-world effectiveness.";
const BAND = "Observed range across simulation seeds (minimum–maximum)";

test.describe.configure({ mode: "serial" });

async function runs(api: APIRequestContext) {
  return (await (await api.get("/api/simulations")).json()).items as Array<Record<string, any>>;
}

async function waitFor(api: APIRequestContext, id: number, statuses: string[], timeout: number) {
  await expect
    .poll(async () => (await runs(api)).find((r) => r.id === id)?.status, { timeout, intervals: [2000] })
    .toMatch(new RegExp(`^(${statuses.join("|")})$`));
}

/** Clicks Run projection once it is enabled and returns the id the server gave the new run. */
async function start(page: Page): Promise<number> {
  const button = page.getByRole("button", { name: "Run projection" });
  await expect(button).toBeEnabled({ timeout: 30_000 });
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/api/simulations") && r.request().method() === "POST"),
    button.click(),
  ]);
  expect(response.status()).toBe(202);
  return (await response.json()).id as number;
}

async function openProjections(page: Page) {
  await page.goto("/admin?tab=projections");
  await expect(page.getByRole("heading", { name: "New projection" })).toBeVisible();
}

/** Ages a projection in the throwaway database (only the test server's own SQLite file). */
function age(runId: number, days: number) {
  const db = credentials().db_path;
  expect(path.resolve(db).startsWith(path.resolve(HERE, ".tmp")), "only the e2e database").toBe(true);
  const script = [
    "import sqlite3, sys",
    "c = sqlite3.connect(sys.argv[1])",
    "c.execute(\"UPDATE simulation_run SET created_at = datetime('now', ?) WHERE id = ?\", (f'-{sys.argv[3]} days', int(sys.argv[2])))",
    "c.commit()",
  ].join("\n");
  const done = spawnSync(PYTHON, ["-I", "-c", script, db, String(runId), String(days)], { encoding: "utf-8" });
  expect(done.status, done.stderr).toBe(0);
}

let mainRun = 0;

test("an administrator opens Engine > Projections and sees the form and estimate", async ({ as, api }) => {
  await assertThrowawayServer(await api("admin"));
  const page = await as("admin");
  await page.goto("/admin");
  await page.getByRole("radio", { name: "Projections" }).click();
  await expect(page).toHaveURL(/tab=projections/);
  await expect(page.getByText("Baseline: current configuration.")).toBeVisible();
  await expect(page.getByText(/Estimated runtime:/)).toBeVisible();
  await expect(page.getByText(/Rough estimate|Based on/)).toBeVisible();
});

test("a separate projection is cancelled while it runs; nothing of it is kept", async ({ as, api }) => {
  test.setTimeout(240_000);
  const admin = await api("admin");
  const page = await as("admin");
  await openProjections(page);
  // Behaviour sensitivity with a changed response multiplier.
  await page.getByRole("button", { name: /Remove No outreach/ }).click();
  await page.getByRole("button", { name: "Behaviour sensitivity" }).click();
  await page.getByLabel(/response multiplier/i).fill("1.5");
  const id = await start(page);
  await expect(page.getByText("Projection queued.", { exact: false })).toBeVisible();
  await waitFor(admin, id, ["running"], 60_000);
  await page.getByRole("row", { name: new RegExp(`^${id}\\b`) }).getByRole("button", { name: "View" }).click();
  await page.getByRole("button", { name: /^Cancel$/ }).click();
  await waitFor(admin, id, ["cancelled"], 120_000);
  const detail = await (await admin.get(`/api/simulations/${id}`)).json();
  expect(detail.run.status).toBe("cancelled");
  expect(detail.scenarios.every((s: any) => s.summary.length === 0)).toBe(true);
  const audit = await (await admin.get(`/api/audit?action=simulation_cancelled&entity_id=${id}`)).json();
  expect(audit.items.length).toBe(1);
});

test("a projection with a capacity scenario runs to completion with visible progress", async ({ as, api }) => {
  test.setTimeout(900_000);
  const admin = await api("admin");
  const page = await as("admin");
  await openProjections(page);
  await page.getByRole("button", { name: /Remove No outreach/ }).click();
  await page.getByRole("button", { name: "Limited review capacity" }).click();
  await page.getByLabel("Scenario name").fill("=Two reviews per person");
  await page.getByLabel(/Reviews per person per day \(care manager\)/).fill("2");
  await page.getByLabel(/Reviews per person per day \(medical rep\)/).fill("2");
  await expect(page.getByText(/2 scenarios × 3 seeds × 30 days/)).toBeVisible();
  mainRun = await start(page);
  // A second one is refused while it is active (button disabled; the API answers 409).
  await expect(page.getByText("A projection is already queued or running.")).toBeVisible();
  expect((await admin.post("/api/simulations", { data: {} })).status()).toBe(409);
  await waitFor(admin, mainRun, ["running"], 60_000);
  await page.reload();
  await expect(page.getByText(/seed \d of 3, day \d+ of 30/).first()).toBeVisible({ timeout: 60_000 });
  await waitFor(admin, mainRun, ["succeeded"], 840_000);
});

test("results compare scenarios with labels, the warning and the seed range", async ({ as }) => {
  const page = await as("admin");
  await openProjections(page);
  await page.getByRole("row", { name: new RegExp(`^${mainRun}\\b`) }).getByRole("button", { name: "View" }).click();
  await expect(page.getByText(WARNING)).toBeVisible();
  await expect(page.getByText(/not a confidence or prediction interval/)).toBeVisible();
  await expect(page.getByText(`Shaded: ${BAND}`)).toBeVisible();
  await expect(page.getByText("=Two reviews per person").first()).toBeVisible();
  // Observed and simulated metrics are labelled.
  await page.getByLabel("Metric").selectOption("simulated_mean_pdc");
  await expect(page.getByText("Simulated (assumption-driven)").first()).toBeVisible();
  await page.getByLabel("Metric").selectOption("reviews_done");
  await expect(page.getByText("Observed in the sandbox").first()).toBeVisible();
  await expect(page.getByRole("img", { name: /daily mean per scenario/ })).toBeVisible();
  await page.getByRole("switch", { name: "Table view" }).click();
  await expect(page.getByRole("table", { name: /by day/ })).toBeVisible();
  // End-of-horizon comparison.
  const comparison = page.getByRole("table", { name: "Scenario comparison at the end of the horizon" });
  await expect(comparison).toBeVisible();
  await expect(comparison.getByRole("row", { name: /Due recommendations left by review capacity/ })).toBeVisible();
  await expect(page.getByText(/Hypothetical uplift \(assumption\)/).first()).toBeVisible();
});

test("the aggregate CSV carries reproducibility data, no person and no live formula", async ({ as }) => {
  const page = await as("admin");
  await openProjections(page);
  await page.getByRole("row", { name: new RegExp(`^${mainRun}\\b`) }).getByRole("button", { name: "View" }).click();
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: /Export aggregates/ }).click()]);
  const text = fs.readFileSync((await download.path()) as string, "utf-8");
  expect(text).toContain(WARNING);
  expect(text).toContain("Hypothetical uplift (assumption)");
  for (const field of ["engine_version", "snapshot_digest", "config_version", "assumptions_version", "seeds"]) {
    expect(text).toContain(`run,${field},`);
  }
  expect(text).toContain("'=Two reviews per person");
  expect(text).not.toMatch(/(^|,)=Two reviews/m);
  for (const marker of ["PAT_", "HCP_", "@"]) expect(text).not.toContain(marker);
});

test("a projection kept for 90 days raises a reminder for administrators until kept", async ({ as, api }) => {
  test.setTimeout(120_000);
  const admin = await api("admin");
  age(mainRun, 91);
  // The embedded worker's next pass issues the reminder.
  await expect
    .poll(async () => (await (await admin.get("/api/me/attention")).json()).projection_retention ?? 0, { timeout: 60_000 })
    .toBeGreaterThan(0);
  expect(((await (await (await api("cm")).get("/api/me/attention")).json()) as Record<string, number>).projection_retention).toBeUndefined();
  const page = await as("admin");
  await openProjections(page);
  await page.getByRole("row", { name: new RegExp(`^${mainRun}\\b`) }).getByRole("button", { name: "View" }).click();
  await expect(page.getByText("Retention reminder").first()).toBeVisible();
  await page.getByRole("button", { name: "Keep this projection" }).click();
  await expect(page.getByRole("button", { name: "Keep this projection" })).toHaveCount(0);
  const audit = await (await admin.get(`/api/audit?action=simulation_retention_reminder&entity_id=${mainRun}`)).json();
  expect(audit.items.length).toBe(1);
});

test("Projections pass axe in light and dark", async ({ browser }, info) => {
  for (const scheme of ["light", "dark"] as const) {
    const context = await browser.newContext({ colorScheme: scheme, storageState: authFile("admin"), baseURL: credentials().base_url });
    const page = await context.newPage();
    await openProjections(page);
    await page.getByRole("row", { name: new RegExp(`^${mainRun}\\b`) }).getByRole("button", { name: "View" }).click();
    await expect(page.getByText(WARNING)).toBeVisible();
    await page.waitForLoadState("networkidle");
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    await context.close();
    const blocking = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    if (results.violations.length) {
      await info.attach(`axe-${scheme}.json`, { body: JSON.stringify(results.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.map((n) => n.target) })), null, 2), contentType: "application/json" });
    }
    expect(blocking.map((v) => v.id), `axe ${scheme}`).toEqual([]);
  }
});

test("deleting needs the typed phrase and is audited", async ({ as, api }) => {
  const admin = await api("admin");
  const page = await as("admin");
  await openProjections(page);
  await page.getByRole("row", { name: new RegExp(`^${mainRun}\\b`) }).getByRole("button", { name: "View" }).click();
  await page.getByRole("button", { name: /^Delete$/ }).click();
  const confirm = page.getByRole("button", { name: "Delete projection" });
  await expect(confirm).toBeDisabled();
  await page.getByLabel("Confirmation").fill("delete it");
  await expect(confirm).toBeDisabled();
  await page.getByLabel("Confirmation").fill(`DELETE PROJECTION ${mainRun}`);
  await confirm.click();
  await expect(page.getByText(/Projection deleted/)).toBeVisible();
  expect((await admin.get(`/api/simulations/${mainRun}`)).status()).toBe(404);
  const audit = await (await admin.get(`/api/audit?action=simulation_deleted&entity_id=${mainRun}`)).json();
  expect(audit.items.length).toBe(1);
  expect(JSON.stringify(audit.items[0])).not.toContain("PAT_");
});

test("other roles cannot reach projections in the browser or the API", async ({ as, api }) => {
  for (const persona of ["cm", "rep", "hcp", "patient", "reviewer"] as const) {
    const page = await as(persona);
    await page.goto("/admin?tab=projections");
    await expect(page.getByRole("heading", { name: "Access restricted" })).toBeVisible();
    await expect(page.getByText("New projection")).toHaveCount(0);
    const client = await api(persona);
    for (const [method, url] of [["get", "/api/simulations"], ["get", "/api/simulations/options"], ["post", "/api/simulations"], ["get", "/api/simulations/1/export.csv"], ["post", "/api/simulations/1/cancel"], ["post", "/api/simulations/1/delete"]] as const) {
      const response = method === "get" ? await client.get(url) : await client.post(url, { data: { confirm: "DELETE PROJECTION 1" } });
      expect(response.status(), `${persona} ${method} ${url}`).toBe(403);
    }
  }
});

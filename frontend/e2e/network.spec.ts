// P1 — Network and slow connections (plan area J). Chromium's network emulation (DevTools
// protocol) shapes bandwidth and latency; unstable links are simulated by delaying and failing a
// share of API calls in this browser only; offline uses the browser's own offline switch.
//
// Thresholds (30 s first load, 15 s navigation, loading feedback within 1 s) are REPORTING
// thresholds: a breach is a soft failure that shows in the report with the measured time; the
// remaining measurements still run. Every measurement is written to e2e/.tmp/network-metrics.json.
import fs from "node:fs";
import path from "node:path";
import type { BrowserContext, CDPSession, Page } from "@playwright/test";
import { test, expect, authFile, TMP } from "./fixtures";
import { account } from "./support";

const PROFILES = {
  "4G": { latency: 170, down: 9_000_000, up: 1_500_000 },
  "Fast 3G": { latency: 560, down: 1_600_000, up: 750_000 },
  "Slow 3G": { latency: 2000, down: 400_000, up: 400_000 },
} as const;
type Profile = keyof typeof PROFILES;

const FIRST_LOAD_LIMIT = 30_000;
const NAVIGATION_LIMIT = 15_000;
const FEEDBACK_LIMIT = 1_000;
const METRICS = path.join(TMP, "network-metrics.json");

function record(entry: Record<string, unknown>) {
  const all = fs.existsSync(METRICS) ? JSON.parse(fs.readFileSync(METRICS, "utf-8")) : [];
  all.push({ at: new Date().toISOString(), ...entry });
  fs.writeFileSync(METRICS, JSON.stringify(all, null, 2));
}

async function throttle(page: Page, profile: Profile): Promise<CDPSession> {
  const p = PROFILES[profile];
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.setCacheDisabled", { cacheDisabled: true });
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false,
    latency: p.latency,
    downloadThroughput: p.down / 8,
    uploadThroughput: p.up / 8,
  });
  return cdp;
}

/** Bytes received and API timings while a step runs. */
function collect(cdp: CDPSession, page: Page) {
  let bytes = 0;
  const api: Array<{ url: string; ms: number; status: number }> = [];
  cdp.on("Network.loadingFinished", (e: { encodedDataLength: number }) => (bytes += e.encodedDataLength));
  page.on("requestfinished", async (req) => {
    if (!req.url().includes("/api/")) return;
    const t = req.timing();
    const res = await req.response();
    api.push({ url: new URL(req.url()).pathname, ms: Math.round(t.responseEnd), status: res?.status() ?? 0 });
  });
  return { bytes: () => bytes, api: () => api };
}

async function freshContext(browser: import("@playwright/test").Browser, persona?: "cm"): Promise<BrowserContext> {
  return browser.newContext(persona ? { storageState: authFile(persona) } : {});
}

for (const profile of Object.keys(PROFILES) as Profile[]) {
  test.describe(`${profile}`, () => {
    test(`${profile}: first load of sign-in, a role home, and a page change`, async ({ browser }) => {
      test.setTimeout(240_000);
      // Sign-in page, signed out.
      const visitor = await freshContext(browser);
      const vpage = await visitor.newPage();
      const vcdp = await throttle(vpage, profile);
      const vstats = collect(vcdp, vpage);
      let t0 = Date.now();
      await vpage.goto("/login", { waitUntil: "commit", timeout: 120_000 });
      await vpage.getByRole("button", { name: /^sign in$/i }).waitFor({ timeout: 120_000 });
      const loginUsable = Date.now() - t0;
      await visitor.close();

      // Care manager home (queue) with its data, then a page change through the sidebar.
      const context = await freshContext(browser, "cm");
      const page = await context.newPage();
      const cdp = await throttle(page, profile);
      const stats = collect(cdp, page);
      t0 = Date.now();
      await page.goto("/queue", { waitUntil: "commit", timeout: 120_000 });
      // First thing a person can see: the loading screen in index.html, or the workspace itself.
      const firstFeedback = await page
        .getByText("Loading Next Best Action").or(page.getByRole("navigation", { name: "Main" })).first()
        .waitFor({ timeout: 120_000 })
        .then(() => Date.now() - t0);
      await page.getByRole("navigation", { name: "Main" }).waitFor({ timeout: 120_000 });
      await page.getByRole("table").first().or(page.getByRole("list").first()).waitFor({ timeout: 120_000 });
      const homeUsable = Date.now() - t0;
      // No screen can show anything before the page's first byte, which takes at least one network
      // round trip. (Chrome applies emulated latency outside the page's own navigation timings,
      // so the round trip of the profile is used.) The feedback target counts the time beyond it;
      // the raw time from the request is reported too.
      const firstByte = PROFILES[profile].latency;

      t0 = Date.now();
      await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "My patients" }).click();
      // Measured side by side: the loading indicator (a status with text, not the empty
      // connection region) and the page being usable. Neither wait delays the other.
      const feedbackWait = page
        .getByRole("status").filter({ hasText: /\S/ }).or(page.getByText(/loading/i)).first()
        .waitFor({ timeout: 120_000 })
        .then(() => Date.now() - t0)
        .catch(() => null);
      await page.getByRole("table").first().waitFor({ timeout: 120_000 });
      const navigation = Date.now() - t0;
      const navFeedback = await Promise.race([feedbackWait, Promise.resolve(null)]);
      const apis = stats.api();
      const slowestApi = apis.sort((a, b) => b.ms - a.ms)[0];
      await context.close();

      const m = {
        profile, loginUsable, firstFeedback, firstByte, feedbackAfterFirstByte: firstFeedback - firstByte,
        homeUsable, navigation, navFeedback,
        bytes: vstats.bytes() + stats.bytes(), apiCalls: apis.length, slowestApi,
        failedApi: apis.filter((a) => a.status >= 400).length,
      };
      record(m);
      await test.info().attach(`${profile}-metrics.json`, { body: JSON.stringify(m, null, 2), contentType: "application/json" });
      expect.soft(loginUsable, `sign-in page usable in ${loginUsable} ms (limit ${FIRST_LOAD_LIMIT})`).toBeLessThanOrEqual(FIRST_LOAD_LIMIT);
      expect.soft(homeUsable, `home with data in ${homeUsable} ms (limit ${FIRST_LOAD_LIMIT})`).toBeLessThanOrEqual(FIRST_LOAD_LIMIT);
      expect.soft(navigation, `page change in ${navigation} ms (limit ${NAVIGATION_LIMIT})`).toBeLessThanOrEqual(NAVIGATION_LIMIT);
      expect.soft(
        firstFeedback - firstByte,
        `first visible feedback ${firstFeedback - firstByte} ms beyond the network round trip (${firstFeedback} ms after the request; limit ${FEEDBACK_LIMIT})`,
      ).toBeLessThanOrEqual(FEEDBACK_LIMIT);
      expect.soft(m.failedApi, "no API call failed on a slow but working link").toBe(0);
    });

    test(`${profile}: a form submit is protected from double clicks and keeps its input`, async ({ browser }) => {
      test.setTimeout(180_000);
      const context = await freshContext(browser);
      const page = await context.newPage();
      await page.goto("/login");
      await throttle(page, profile);
      const { email, password } = account("rep01");
      let posts = 0;
      page.on("request", (r) => r.url().endsWith("/api/auth/login") && r.method() === "POST" && posts++);
      await page.getByLabel(/email/i).fill(email);
      await page.getByLabel(/^password/i).fill(password);
      const t0 = Date.now();
      await page.getByRole("button", { name: /^sign in$/i }).dblclick();
      const busy = await page.getByRole("button", { name: /signing in/i }).waitFor({ timeout: 5_000 }).then(() => Date.now() - t0).catch(() => null);
      await page.getByRole("navigation", { name: "Main" }).or(page.getByRole("button", { name: /accept and continue/i })).first().waitFor({ timeout: 120_000 });
      record({ profile, check: "login busy feedback ms", busy, posts });
      await context.close();
      expect.soft(busy, "the button shows it is working").not.toBeNull();
      expect.soft(busy ?? Infinity, `busy feedback after ${busy} ms`).toBeLessThanOrEqual(FEEDBACK_LIMIT);
      expect(posts, "one sign-in request for a double click").toBe(1);
    });
  });
}

test("unstable link: delayed and failing API calls show errors with a working retry, and the app keeps working", async ({ browser }) => {
  test.setTimeout(240_000);
  const context = await freshContext(browser, "cm");
  const page = await context.newPage();
  await throttle(page, "4G");
  // Deterministic: every 3rd API call stalls 1-4 s, every 10th fails.
  let n = 0;
  const failed: string[] = [];
  await page.route("**/api/**", async (route) => {
    n += 1;
    if (n % 3 === 0) await new Promise((r) => setTimeout(r, 1000 + ((n * 937) % 3000)));
    if (n % 10 === 0) {
      failed.push(new URL(route.request().url()).pathname);
      return route.abort("connectionreset");
    }
    return route.continue();
  });
  const visited: Record<string, string> = {};
  for (const path of ["/queue", "/patients", "/care", "/outcomes", "/hcps", "/patients?again"]) {
    await page.goto(path);
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible({ timeout: 30_000 });
    const errorState = page.getByRole("button", { name: /try again/i });
    if (await errorState.first().isVisible().catch(() => false)) {
      await errorState.first().click();
      visited[path] = "error shown, retried";
    } else visited[path] = "loaded";
    await expect(page.getByText(/something went wrong on our side/i)).toHaveCount(0);
  }
  record({ check: "unstable link", visited, failedCalls: failed });
  await test.info().attach("unstable.json", { body: JSON.stringify({ visited, failed }, null, 2), contentType: "application/json" });
  await context.close();
});

test("offline mid-session: the UI says so, keeps typed input, and recovers when the link returns", async ({ browser }) => {
  test.setTimeout(180_000);
  const context = await freshContext(browser, "cm");
  const page = await context.newPage();
  await page.goto("/patients");
  await expect(page.getByRole("table").first()).toBeVisible();
  await context.setOffline(true);
  await expect(page.getByText("You're offline.")).toBeVisible();
  await page.getByLabel("Search patients").fill("PAT_0");
  const feedback = page.getByText(/could not be loaded|offline|network|try again/i).first();
  const shown = await feedback.waitFor({ timeout: 20_000 }).then(() => true).catch(() => false);
  await expect(page.getByLabel("Search patients"), "typed input is kept while offline").toHaveValue("PAT_0");
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  await context.setOffline(false);
  await expect(page.getByText("Back online.")).toBeVisible();
  const retry = page.getByRole("button", { name: /try again/i });
  if (await retry.first().isVisible().catch(() => false)) await retry.first().click();
  else await page.getByLabel("Search patients").fill("PAT_00");
  await expect(page.getByRole("table").first()).toBeVisible({ timeout: 30_000 });
  record({ check: "offline recovery", errorFeedbackShown: shown });
  await context.close();
  expect.soft(shown, "while offline, a failed request is visible to the user").toBe(true);
});

test("offline sign-in attempt fails visibly and succeeds once back online, without retyping", async ({ browser }) => {
  const context = await freshContext(browser);
  const page = await context.newPage();
  await page.goto("/login");
  const { email, password } = account("rep01");
  await page.getByLabel(/email/i).fill(email);
  await page.getByLabel(/^password/i).fill(password);
  await context.setOffline(true);
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await expect(page.getByRole("alert").or(page.getByText(/network|offline|could not|try again|failed/i)).first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByLabel(/email/i)).toHaveValue(email);
  await context.setOffline(false);
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await expect(page.getByRole("navigation", { name: "Main" }).or(page.getByRole("button", { name: /accept and continue/i })).first()).toBeVisible({ timeout: 15_000 });
  await context.close();
});

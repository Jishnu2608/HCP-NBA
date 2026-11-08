// Owner decisions 2026-11-08, end to end against the real API on the throwaway test server only:
//  1. An HCP reads a patient's Health Plan readings only while that patient explicitly shares
//     readings with that HCP (separately from medication progress); view only; withdrawal
//     hides them at once; no other role gets them.
//  2. A professional invitation to an email that already has a patient account stays refused:
//     the inviter gets the ordinary answer, the administrator sees an acknowledgeable notice.
import AxeBuilder from "@axe-core/playwright";
import { request as playwrightRequest } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";
import { assertThrowawayServer, devCode, enterCode, expect, test, tickAll } from "./fixtures";
import { account, credentials } from "./support";

test.describe.configure({ mode: "serial" });

const PATIENT_EMAIL = () => account("pat00001").email;

async function me(api: APIRequestContext) {
  return (await (await api.get("/api/auth/me")).json()) as Record<string, any>;
}

/** A new (non-demo) patient signed up through the real form; demo records refuse plans. */
async function signUp(page: Page, email: string) {
  await page.goto("/signup");
  await page.getByLabel("Full name").fill("Rhea Readings");
  await page.getByLabel("Date of birth").fill("1988-05-06");
  await page.getByLabel(/^email/i).fill(email);
  await page.getByLabel(/^password/i).fill("Rhea-pass-12345");
  await page.getByLabel(/^confirm password/i).fill("Rhea-pass-12345");
  await page.getByLabel(/country of residence/i).selectOption("IE");
  await tickAll(page);
  await page.getByRole("button", { name: /^create account$/i }).click();
  await enterCode(page, await devCode(page));
  await page.getByRole("button", { name: /verify and continue/i }).click();
  await expect(page).toHaveURL(/\/medications$/, { timeout: 15_000 });
}

/** An API client with this page's session and CSRF header. */
async function apiOf(page: Page): Promise<APIRequestContext> {
  const state = await page.context().storageState();
  const csrf = state.cookies.find((c) => c.name === "nba_csrf")?.value ?? "";
  const base = credentials().base_url;
  return playwrightRequest.newContext({ baseURL: base, storageState: state, extraHTTPHeaders: { "X-CSRF-Token": csrf, Origin: base } });
}

/** The patient connected with the seeded HCP (an HCP referral the patient accepts). */
async function connect(hcp: APIRequestContext, patient: APIRequestContext, hcpId: string, email: string) {
  const accepted = async () =>
    ((await (await patient.get("/api/connections/mine")).json()).items as any[]).find(
      (i) => i.hcp.hcp_id === hcpId && i.status === "accepted",
    );
  if (await accepted()) return;
  const referral = await hcp.post("/api/connections/referrals", { data: { email } });
  expect(referral.status(), await referral.text()).toBe(201);
  const pending = ((await (await patient.get("/api/connections/mine")).json()).items as any[]).find(
    (i) => i.hcp.hcp_id === hcpId && i.status === "pending",
  );
  const ok = await patient.post(`/api/connections/${pending.id}/respond`, { data: { response: "accept" } });
  expect(ok.status(), await ok.text()).toBe(200);
  expect(await accepted()).toBeTruthy();
}

/** A Health Plan with blood pressure, set by whichever seeded care manager has the patient. */
async function ensurePlan(cms: APIRequestContext[], pid: string) {
  for (const cm of cms) {
    if ((await cm.get(`/api/care/patients/${pid}`)).status() !== 200) continue;
    const r = await cm.put(`/api/care/patients/${pid}/plan`, {
      data: { measures: [{ key: "blood_pressure" }], checkin_quota: 1 },
    });
    expect(r.status(), await r.text()).toBe(200);
    return;
  }
  throw new Error("no seeded care manager has the e2e patient");
}

test("an HCP sees shared readings only with explicit readings consent, view only", async ({ as, api, page }) => {
  const hcpApi = await api("hcp");
  await assertThrowawayServer(hcpApi);
  const email = `e2e.readings.${Date.now()}@example.org`;
  await signUp(page, email);
  const patient = page;
  const patientApi = await apiOf(page);
  const hcpId = (await me(hcpApi)).hcp_id as string;
  const pid = (await me(patientApi)).patient_id as string;
  await connect(hcpApi, patientApi, hcpId, email);
  await ensurePlan([await api("cm"), await api("cm2")], pid);
  const reading = await patientApi.post("/api/me/readings", {
    data: { measure: "blood_pressure", values: { systolic: 131, diastolic: 84 } },
  });
  expect(reading.status(), await reading.text()).toBe(201);
  // Start from no sharing with this HCP.
  await patientApi.put(`/api/connections/sharing/${hcpId}`, { data: { granted: false } });
  const readingsUrl = `/api/me/patients/${pid}/readings`;
  expect((await hcpApi.get(readingsUrl)).status()).toBe(404); // connected only

  // The patient shares progress, then readings, in the browser.
  await patient.goto("/my-doctors");
  const progress = patient.getByRole("switch", { name: /^Share my medication progress and adherence with / }).first();
  const readingsSwitch = patient.getByRole("switch", { name: /^Share my Health Plan readings with / }).first();
  await expect(readingsSwitch).toBeDisabled();
  await progress.click();
  await expect(progress).toHaveAttribute("aria-checked", "true");
  expect((await hcpApi.get(readingsUrl)).status()).toBe(404); // progress sharing alone
  await expect(readingsSwitch).toBeEnabled();
  await readingsSwitch.click();
  await expect(readingsSwitch).toHaveAttribute("aria-checked", "true");
  const axePatient = await new AxeBuilder({ page: patient }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(axePatient.violations.filter((v) => ["serious", "critical"].includes(v.impact ?? ""))).toEqual([]);

  // The HCP sees the reading, and nothing to add, edit or delete.
  const hcp = await as("hcp");
  await hcp.goto("/my-patients");
  const section = hcp.getByRole("region", { name: "Health Plan readings shared with you" });
  await expect(section.locator(":text('131 / 84 mmHg'):visible").first()).toBeVisible();
  await expect(section.getByRole("button", { name: /add|edit|delete|record/i })).toHaveCount(0);
  for (const method of ["post", "put", "delete"] as const) {
    expect((await hcpApi[method](readingsUrl)).status()).toBe(405);
  }
  const axeHcp = await new AxeBuilder({ page: hcp }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(axeHcp.violations.filter((v) => ["serious", "critical"].includes(v.impact ?? ""))).toEqual([]);

  // No other role gets this view.
  for (const persona of ["rep", "cm", "cm2", "admin", "reviewer", "patient"] as const) {
    expect((await (await api(persona)).get(readingsUrl)).status(), persona).toBe(403);
  }

  // Withdrawing readings hides them at once; progress stays shared.
  await readingsSwitch.click();
  await expect(readingsSwitch).toHaveAttribute("aria-checked", "false");
  expect((await hcpApi.get(readingsUrl)).status()).toBe(404);
  await hcp.reload();
  await expect(hcp.getByText("No patient shares readings with you")).toBeVisible();
  await expect(progress).toHaveAttribute("aria-checked", "true");

  // The views and the consent changes are in the audit log.
  const adminApi = await api("admin");
  for (const action of ["hcp_readings_viewed", "consent_granted", "consent_withdrawn"]) {
    const page = await (await adminApi.get(`/api/audit?action=${action}&limit=5`)).json();
    expect(page.total, action).toBeGreaterThan(0);
  }
});

test("a professional invitation to a patient's email stays refused and only the admin is told", async ({ as, api }) => {
  const hcpApi = await api("hcp");
  await assertThrowawayServer(hcpApi);
  const taken = await hcpApi.post("/api/invitations", { data: { email: PATIENT_EMAIL(), role: "care_manager" } });
  const fresh = await hcpApi.post("/api/invitations", {
    data: { email: `e2e.fresh.cm.${Date.now()}@example.org`, role: "care_manager" },
  });
  expect(taken.status()).toBe(201);
  expect(fresh.status()).toBe(201);
  const strip = (b: any) => {
    const rest = { ...b.invitation };
    for (const k of ["id", "email", "created_at", "expires_at"]) delete rest[k];
    return { keys: Object.keys(b).sort(), rest };
  };
  expect(strip(await taken.json())).toEqual(strip(await fresh.json()));
  const takenId = (await taken.json()).invitation.id as number;

  // The inviter's Team page shows an ordinary pending invitation.
  const hcp = await as("hcp");
  await hcp.goto("/invitations");
  await expect(hcp.locator(`:text("${PATIENT_EMAIL()}"):visible`).first()).toBeVisible();
  await expect(hcp.getByText(/Account conflict/)).toHaveCount(0);

  // The administrator sees the notice and the menu count, and acknowledges it.
  const admin = await as("admin");
  await admin.goto("/invitations");
  await expect(admin.locator(':text("Account conflict: not sent"):visible').first()).toBeVisible();
  const before = (await (await (await api("admin")).get("/api/me/attention")).json()).invitation_conflicts as number;
  expect(before).toBe(1);
  const [ack] = await Promise.all([
    admin.waitForResponse((r) => r.url().endsWith(`/api/invitations/${takenId}/conflict/acknowledge`)),
    // The fresh test database holds this one conflict only.
    admin.locator('button:has-text("Acknowledge"):visible').first().click(),
  ]);
  expect(ack.status()).toBe(200);
  const after = (await (await (await api("admin")).get("/api/me/attention")).json()).invitation_conflicts as number;
  expect(after).toBe(before - 1);
  expect((await hcpApi.post(`/api/invitations/${takenId}/conflict/acknowledge`)).status()).toBe(403);

  // The patient account is unchanged; the HCP referral path still works (covered above).
  const patientMe = await me(await api("patient"));
  expect(patientMe.role).toBe("patient");
});

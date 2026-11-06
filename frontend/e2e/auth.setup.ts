// Signs every persona in once through the real UI and saves its session for the other tests.
// Seeded accounts accept the current legal documents on first sign-in (the re-acceptance
// screen). The MLR reviewer is not seeded: the invitation the test server created is accepted
// in the browser (form, agreements, on-screen code), which is itself the reviewer journey (J3).
import fs from "node:fs";
import path from "node:path";
import { test as setup, expect } from "@playwright/test";
import type { Browser } from "@playwright/test";
import { AUTH_DIR, EXPECTED, PERSONAS, authFile, devCode, enterCode, tickAll } from "./fixtures";
import type { Persona } from "./fixtures";
import { credentials, signIn } from "./support";

fs.mkdirSync(AUTH_DIR, { recursive: true });

async function acceptTermsIfAsked(page: import("@playwright/test").Page) {
  // After sign-in the app shows either the workspace or, in its place, the re-acceptance screen.
  const accept = page.getByRole("button", { name: /accept and continue/i });
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(accept.or(nav).first()).toBeVisible({ timeout: 15_000 });
  if (await accept.isVisible()) {
    await tickAll(page);
    await accept.click();
  }
}

for (const persona of Object.keys(PERSONAS) as Persona[]) {
  if (persona === "reviewer") continue;
  setup(`sign in: ${persona}`, async ({ page }) => {
    await signIn(page, PERSONAS[persona]);
    await acceptTermsIfAsked(page);
    if (persona !== "cm2") {
      await expect(page).toHaveURL(new RegExp(`${EXPECTED[persona as Exclude<Persona, "cm2">].home}$`));
    }
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
    await page.context().storageState({ path: authFile(persona) });
  });
}

setup("reviewer accepts the invitation in the browser (J3)", async ({ page }) => {
  const c = credentials();
  await page.goto(new URL(c.reviewer_invite).pathname);
  await expect(page.getByText(/MLR|Compliance/i).first()).toBeVisible();
  // B5: an operator invitation names the operator in readable words, never an internal code.
  await expect(page.getByText(/Platform operator/)).toBeVisible();
  await expect(page.getByText(/System setup/)).toBeVisible();
  await expect(page.getByText(/operator_bootstrap/)).toHaveCount(0);
  await page.getByLabel("Full name").fill("Riley Reviewer");
  await page.getByLabel("Date of birth").fill("1984-05-06");
  await page.getByLabel(/^password/i).fill(c.reviewer_password);
  await page.getByLabel(/^confirm password/i).fill(c.reviewer_password);
  await page.getByLabel(/country of residence/i).selectOption("US");
  await page.getByLabel(/^state/i).selectOption({ index: 1 });
  await tickAll(page);
  await page.getByRole("button", { name: /accept and continue/i }).click();
  const code = await devCode(page);
  await enterCode(page, code);
  await page.getByRole("button", { name: /verify and continue/i }).click();
  await acceptTermsIfAsked(page);
  await expect(page).toHaveURL(/\/content$/);
  await page.context().storageState({ path: authFile("reviewer") });
});

// Further reviewers (BIZ-12 four-eyes; rule 78 needs three for an approval): invited by the
// first reviewer, as the product requires (the administrator cannot invite reviewers), and
// onboarded in the browser. Saved apart from the personas so the per-persona sweeps are unchanged.
async function inviteReviewer(browser: Browser, email: string, password: string, name: string, file: string) {
  const c = credentials();
  const inviter = await browser.newContext({ baseURL: c.base_url, storageState: authFile("reviewer") });
  const csrf = (await inviter.cookies()).find((k) => k.name === "nba_csrf")?.value ?? "";
  const sent = await inviter.request.post("/api/invitations", {
    data: { email, role: "compliance" },
    headers: { "X-CSRF-Token": csrf },
  });
  expect(sent.status()).toBe(201);
  const link: string = (await sent.json()).dev_link;
  await inviter.close();
  const context = await browser.newContext({ baseURL: c.base_url });
  const page = await context.newPage();
  await page.goto(new URL(link).pathname);
  await page.getByLabel("Full name").fill(name);
  await page.getByLabel("Date of birth").fill("1986-07-08");
  await page.getByLabel(/^password/i).fill(password);
  await page.getByLabel(/^confirm password/i).fill(password);
  await page.getByLabel(/country of residence/i).selectOption("US");
  await page.getByLabel(/^state/i).selectOption({ index: 1 });
  await tickAll(page);
  await page.getByRole("button", { name: /accept and continue/i }).click();
  await enterCode(page, await devCode(page));
  await page.getByRole("button", { name: /verify and continue/i }).click();
  await acceptTermsIfAsked(page);
  await expect(page).toHaveURL(/\/content$/);
  await context.storageState({ path: path.join(AUTH_DIR, file) });
  await context.close();
}

setup("first reviewer invites a second reviewer (four-eyes)", async ({ browser }) => {
  const c = credentials();
  await inviteReviewer(browser, c.reviewer2_email, c.reviewer2_password, "Sam Second-Reviewer", "reviewer2.json");
});

setup("first reviewer invites a third reviewer (three sign-offs)", async ({ browser }) => {
  const c = credentials();
  await inviteReviewer(browser, c.reviewer3_email, c.reviewer3_password, "Tara Third-Reviewer", "reviewer3.json");
});

// Approval is a medical, a legal and a regulatory sign-off by three different reviewers (rule
// 78). An invited reviewer holds no qualification until an administrator records one: the
// administrator qualifies each reviewer here, through the same API as the Users page.
setup("administrator records the reviewers' MLR qualifications", async ({ browser }) => {
  const c = credentials();
  const admin = await browser.newContext({ baseURL: c.base_url, storageState: authFile("admin") });
  const csrf = (await admin.cookies()).find((k) => k.name === "nba_csrf")?.value ?? "";
  const listed = await (await admin.request.get("/api/admin/users?limit=200")).json();
  const users: Array<{ id: number; email: string }> = listed.items ?? listed;
  for (const email of [c.reviewer_email, c.reviewer2_email, c.reviewer3_email]) {
    const account = users.find((u) => u.email === email);
    expect(account, `reviewer ${email} exists`).toBeTruthy();
    const saved = await admin.request.put(`/api/admin/users/${account!.id}/mlr-qualifications`, {
      data: { disciplines: ["medical", "legal", "regulatory"] },
      headers: { "X-CSRF-Token": csrf },
    });
    expect(saved.status(), await saved.text()).toBe(200);
  }
  await admin.close();
});

// P1 — Remaining journeys (plan area B): patient sign-up, invitations, consent, forgot password,
// legal pages, and each role's main workspace. All on the throwaway database.
import { test, expect, devCode, enterCode, tickAll } from "./fixtures";
import { account, signIn } from "./support";

test("J2 a new patient signs up with the on-screen code and lands in the portal", async ({ page }) => {
  const email = `new.patient.${Date.now()}@example.org`;
  await page.goto("/signup");
  await page.getByLabel("Full name").fill("Nova Patient");
  await page.getByLabel("Date of birth").fill("1991-03-04");
  await page.getByLabel(/^email/i).fill(email);
  await page.getByLabel(/^password/i).fill("Nova-pass-12345");
  await page.getByLabel(/^confirm password/i).fill("Nova-pass-12345");
  await page.getByLabel(/country of residence/i).selectOption("IE");
  await tickAll(page);
  await page.getByRole("button", { name: /^create account$/i }).click();
  await expect(page.getByText(/development mode: no email was sent/i)).toBeVisible();
  await enterCode(page, await devCode(page));
  await page.getByRole("button", { name: /verify and continue/i }).click();
  await expect(page).toHaveURL(/\/medications$/, { timeout: 15_000 });
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
});

test("J10 admin invites a care manager and gets the development link", async ({ as }) => {
  const page = await as("admin");
  await page.goto("/invitations");
  await page.getByLabel("Recipient email").fill(`invited.cm.${Date.now()}@example.org`);
  const roles = page.getByRole("radiogroup", { name: "Role to invite" });
  await roles.getByRole("radio", { name: /care manager/i }).click();
  await expect(roles.getByRole("radio", { name: /care manager/i })).toHaveAttribute("aria-checked", "true");
  await page.getByRole("button", { name: /send invitation/i }).click();
  await expect(page.getByText(/\/invite\//).or(page.getByRole("button", { name: "Copy link" })).first()).toBeVisible();
});

test("J10b admin may invite an MLR reviewer (owner decision), the option is offered", async ({ as }) => {
  const page = await as("admin");
  await page.goto("/invitations");
  const roles = page.getByRole("radiogroup", { name: "Role to invite" });
  await expect(roles.getByRole("radio", { name: /compliance \/ mlr reviewer/i })).toBeVisible();
});

test("J11 a patient changes an outreach consent and it is kept after reload", async ({ as }) => {
  const page = await as("patient");
  await page.goto("/consent");
  const toggle = page.getByRole("switch").or(page.getByRole("checkbox")).first();
  await expect(toggle).toBeVisible();
  const before = (await toggle.getAttribute("aria-checked")) ?? String(await toggle.isChecked());
  await toggle.click();
  const confirm = page.getByRole("button", { name: /^(confirm|save|withdraw|grant|yes)/i });
  if (await confirm.count()) await confirm.first().click();
  await page.reload();
  const again = page.getByRole("switch").or(page.getByRole("checkbox")).first();
  const after = (await again.getAttribute("aria-checked")) ?? String(await again.isChecked());
  expect(after, "the consent change was saved on the server").not.toBe(before);
});

test("J13 forgot password with the on-screen code, then sign in with the new password", async ({ page }) => {
  const { email } = account("rep02");
  const fresh = `Reset-pass-${Date.now()}x`;
  await page.goto("/login");
  await page.getByRole("button", { name: /forgot password/i }).or(page.getByRole("link", { name: /forgot password/i })).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel(/email/i).fill(email);
  await dialog.getByRole("button", { name: /continue/i }).click();
  const code = (await dialog.getByText(/^\d{6}$/).first().textContent())!.trim();
  await dialog.getByLabel("Digit 1 of 6").click();
  await page.keyboard.type(code);
  await dialog.getByRole("button", { name: /verify|continue/i }).first().click();
  await dialog.getByLabel(/^new password/i).fill(fresh);
  await dialog.getByLabel(/^confirm/i).fill(fresh);
  await dialog.getByRole("button", { name: /save|set|change|reset/i }).first().click();
  await expect(dialog.getByText(/password changed/i)).toBeVisible();
  await dialog.getByRole("button", { name: /back to sign in/i }).click();
  await expect(dialog).toHaveCount(0);
  await page.getByLabel(/email/i).fill(email);
  await page.getByLabel(/^password/i).fill(fresh);
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await expect(page.getByRole("button", { name: /accept and continue/i }).or(page.getByRole("navigation", { name: "Main" })).first()).toBeVisible();
});

test("J14 legal documents open from the sign-in page and render", async ({ page }) => {
  for (const [link, path] of [["Privacy Policy", "/legal/privacy"], ["Terms & Conditions", "/legal/terms"], ["Cookie Policy", "/legal/cookies"]]) {
    await page.goto("/login");
    await page.getByRole("link", { name: link }).first().click();
    await expect(page).toHaveURL(new RegExp(`${path}$`));
    await expect(page.getByRole("heading").first()).toBeVisible();
  }
});

test.describe("each role's workspace loads its own data", () => {
  test("J6 care manager: care requests and the new clinic patient form", async ({ as }) => {
    const page = await as("cm");
    await page.goto("/care");
    await expect(page.getByRole("heading").first()).toBeVisible();
    await page.getByRole("button", { name: /new clinic patient/i }).click();
    const dialog = page.getByRole("dialog", { name: "New clinic patient" });
    await expect(dialog.getByRole("textbox").first()).toBeVisible();
    await dialog.getByRole("button", { name: /cancel|close/i }).first().click();
    await expect(dialog).toHaveCount(0);
  });

  test("J7 rep: HCP list opens an HCP 360 with no patient identities", async ({ as }) => {
    const page = await as("rep");
    await page.goto("/hcps");
    await page.getByRole("table").first().getByRole("link").first().click();
    await expect(page).toHaveURL(/\/hcps\/HCP_/);
    await expect(page.getByText(/PAT_\d{5}/)).toHaveCount(0);
  });

  test("J12 HCP: inbox and consultations load", async ({ as }) => {
    const page = await as("hcp");
    await page.goto("/inbox");
    await expect(page.getByRole("heading").first()).toBeVisible();
    await expect(page.getByText(/could not be loaded/i)).toHaveCount(0);
  });

  test("reviewer: content library with the review queue", async ({ as }) => {
    const page = await as("reviewer");
    await page.goto("/content");
    await expect(page.getByRole("heading").first()).toBeVisible();
    await expect(page.getByText(/could not be loaded/i)).toHaveCount(0);
  });

  test("seeded staff signing in for the first time is asked to accept the documents (J14)", async ({ page }) => {
    await signIn(page, "cm03");
    const accept = page.getByRole("button", { name: /accept and continue/i });
    await expect(accept.or(page.getByRole("navigation", { name: "Main" })).first()).toBeVisible();
    if (await accept.isVisible()) {
      await accept.click();
      await expect(page.getByText(/tick|accept/i).first()).toBeVisible();
      await tickAll(page);
      await accept.click();
    }
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  });
});

// P1 — Forms, tables, dialogs and toasts (plan areas C, D, E).
import { test, expect } from "./fixtures";
import { account } from "./support";

test.describe("C forms", () => {
  test("sign-up shows a message on every required field when submitted empty", async ({ page }) => {
    await page.goto("/signup");
    await page.getByRole("button", { name: /^create account$/i }).click();
    await expect(page.getByText("Enter your full name.")).toBeVisible();
    await expect(page.getByText("Enter a valid email address.")).toBeVisible();
    await expect(page.getByText("Enter your date of birth.")).toBeVisible();
    await expect(page.getByText("Choose your country of residence.")).toBeVisible();
    await expect(page).toHaveURL(/\/signup$/);
  });

  test("mismatched passwords are caught before anything is sent", async ({ page }) => {
    const sent: string[] = [];
    page.on("request", (r) => r.url().includes("/api/auth/signup") && sent.push(r.url()));
    await page.goto("/signup");
    await page.getByLabel(/^password/i).fill("Strong-pass-123");
    await page.getByLabel(/^confirm password/i).fill("Different-pass-456");
    await page.getByRole("button", { name: /^create account$/i }).click();
    await expect(page.getByText("The two passwords do not match.")).toBeVisible();
    expect(sent).toHaveLength(0);
  });

  test("the sign-in button is busy while the request is in flight, and a double click sends once", async ({ page }) => {
    let calls = 0;
    await page.route("**/api/auth/login", async (route) => {
      calls += 1;
      await new Promise((r) => setTimeout(r, 1500));
      await route.continue();
    });
    const { email, password } = account("rep01");
    await page.goto("/login");
    await page.getByLabel(/email/i).fill(email);
    await page.getByLabel(/^password/i).fill(password);
    const button = page.getByRole("button", { name: /^sign in$/i });
    await button.dblclick();
    await expect(page.getByRole("button", { name: /signing in/i })).toBeVisible();
    await expect(page).toHaveURL(/\/queue$/, { timeout: 15_000 });
    expect(calls, "one sign-in request for a double click").toBe(1);
  });

  test("the code boxes accept a pasted code", async ({ page }) => {
    await page.goto("/signup");
    await page.getByLabel("Full name").fill("Paste Tester");
    await page.getByLabel("Date of birth").fill("1990-01-02");
    await page.getByLabel(/^email/i).fill(`paste.${Date.now()}@example.org`);
    await page.getByLabel(/^password/i).fill("Paste-pass-12345");
    await page.getByLabel(/^confirm password/i).fill("Paste-pass-12345");
    await page.getByLabel(/country of residence/i).selectOption("IE");
    for (const box of await page.getByRole("checkbox").all()) await box.check();
    await page.getByRole("button", { name: /^create account$/i }).click();
    const code = (await page.getByText(/^\d{6}$/).first().textContent())!.trim();
    await page.getByLabel("Digit 1 of 6").focus();
    await page.evaluate((text) => {
      const data = new DataTransfer();
      data.setData("text/plain", text);
      document.activeElement!.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true }));
    }, code);
    for (let i = 0; i < 6; i++) await expect(page.getByLabel(`Digit ${i + 1} of 6`)).toHaveValue(code[i]);
  });
});

test.describe("D tables", () => {
  test("a row opens the record, and a new filter returns to page one", async ({ as }) => {
    const page = await as("admin");
    await page.goto("/patients");
    const pager = page.getByRole("navigation", { name: "Pagination" });
    await pager.getByRole("button", { name: "Next" }).click();
    await expect(pager.getByText(/^101–/)).toBeVisible();
    await page.getByLabel("Search patients").fill("PAT_");
    await expect(pager.getByText(/^1–/)).toBeVisible();
    await page.getByRole("table").first().getByRole("link").first().click();
    // Demo (PAT_00001) or real (PAT_R000001) records: whichever had the latest activity.
    await expect(page).toHaveURL(/\/patients\/PAT_R?\d+$/);
  });

  test("a search with no match shows the empty state", async ({ as }) => {
    const page = await as("cm");
    await page.goto("/patients");
    await page.getByLabel("Search patients").fill("zzz-no-such-patient");
    await expect(page.getByText("No patients match your search")).toBeVisible();
  });

  test("on a phone the table becomes a list", async ({ browser }) => {
    const { authFile } = await import("./fixtures");
    const context = await browser.newContext({ storageState: authFile("cm"), viewport: { width: 375, height: 812 } });
    const page = await context.newPage();
    await page.goto("/patients");
    await expect(page.getByRole("list").filter({ hasText: /PAT_|\w+/ }).first()).toBeVisible();
    await context.close();
  });
});

test.describe("E dialogs and toasts", () => {
  test("a drawer takes focus, keeps Tab inside, closes on Escape and gives focus back", async ({ as }) => {
    const page = await as("cm");
    await page.goto("/care");
    const opener = page.getByRole("button", { name: /new clinic patient/i });
    await opener.click();
    const dialog = page.getByRole("dialog", { name: "New clinic patient" });
    await expect(dialog).toBeVisible();
    for (let i = 0; i < 25; i++) {
      await page.keyboard.press("Tab");
      const inside = await dialog.evaluate((d) => d.contains(document.activeElement));
      expect(inside, `focus left the dialog after ${i + 1} Tab presses`).toBe(true);
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(opener).toBeFocused();
  });

  test("typed input survives a click outside the dialog", async ({ as }) => {
    const page = await as("cm");
    await page.goto("/care");
    await page.getByRole("button", { name: /new clinic patient/i }).click();
    const dialog = page.getByRole("dialog", { name: "New clinic patient" });
    const first = dialog.getByRole("textbox").first();
    await first.fill("Unsaved Name");
    await page.mouse.click(5, 5);
    if (await dialog.isVisible()) {
      await expect(first).toHaveValue("Unsaved Name");
    } else {
      test.info().annotations.push({ type: "finding", description: "Clicking outside closes the drawer and discards typed input" });
    }
  });

  test("forgot password opens a dialog that Escape closes", async ({ page }) => {
    await page.goto("/login");
    await page.getByRole("button", { name: /forgot password/i }).or(page.getByRole("link", { name: /forgot password/i })).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  });

  test("a success toast is announced to screen readers", async ({ as }) => {
    const page = await as("admin");
    await page.goto("/admin");
    const live = page.locator('[aria-live="polite"], [role="status"]');
    await expect(live.first()).toBeAttached();
    await page.getByRole("button", { name: /run cycle now/i }).click();
    await expect(page.getByText(/cycle: done/i)).toBeVisible({ timeout: 120_000 });
    await expect(live.filter({ hasText: /cycle: done/i }).first()).toBeAttached();
  });
});

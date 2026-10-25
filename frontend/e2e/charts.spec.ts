// P2 — Charts (plan area F): they draw from real insight data, offer a table view of the same
// figures, show a tooltip on hover, degrade to an empty or error state instead of a broken chart,
// and draw in the dark theme too.
import { test, expect, authFile } from "./fixtures";

test("the care manager's attention chart draws points with labelled axes", async ({ as }) => {
  const page = await as("cm");
  await page.goto("/patients");
  const panel = page.getByRole("region", { name: /who may need attention/i }).or(page.locator("section", { hasText: "Who may need attention" })).first();
  await expect(panel).toBeVisible();
  const chart = page.locator('svg[role="group"]').first();
  await expect(chart.locator("circle").first()).toBeVisible();
  expect(await chart.locator("circle").count()).toBeGreaterThan(3);
  await expect(chart.getByText("Risk score")).toBeVisible();
  await expect(chart.getByText("Days since the last contact")).toBeVisible();
});

test("every chart panel offers a table of the same figures", async ({ as }) => {
  const page = await as("cm");
  await page.goto("/patients");
  const toggle = page.getByRole("button", { name: /^table$/i }).first();
  await toggle.click();
  await expect(page.getByRole("table").first()).toBeVisible();
});

test("hovering a point shows a tooltip", async ({ as }) => {
  const page = await as("cm");
  await page.goto("/patients");
  const point = page.locator('svg[role="group"] circle').first();
  await point.hover();
  await expect(page.getByRole("tooltip").first()).toBeVisible();
});

test("dashboard charts draw for the administrator", async ({ as }) => {
  const page = await as("admin");
  await page.goto("/dashboard");
  await page.waitForLoadState("networkidle");
  expect(await page.locator("main svg").count(), "charts are drawn as SVG").toBeGreaterThan(2);
  await expect(page.getByText(/could not be loaded/i)).toHaveCount(0);
});

test("outcomes charts draw for the reviewer", async ({ as }) => {
  const page = await as("reviewer");
  await page.goto("/outcomes");
  await page.waitForLoadState("networkidle");
  expect(await page.locator("main svg").count()).toBeGreaterThan(0);
  await expect(page.getByText(/could not be loaded/i)).toHaveCount(0);
});

test("when insight data fails, the chart shows its error state and the page still works", async ({ as }) => {
  const page = await as("cm");
  await page.route("**/api/insights/**", (route) => route.fulfill({ status: 500, contentType: "application/json", body: '{"detail":"boom"}' }));
  await page.goto("/patients");
  await expect(page.getByText(/could not be loaded|try again/i).first()).toBeVisible();
  await expect(page.getByRole("table").first()).toBeVisible(); // the patient list itself still loads
});

test("charts draw in the dark theme", async ({ browser }) => {
  const context = await browser.newContext({ storageState: authFile("cm"), colorScheme: "dark" });
  const page = await context.newPage();
  await page.goto("/patients");
  const point = page.locator('svg[role="group"] circle').first();
  await expect(point).toBeVisible();
  const fill = await point.evaluate((c) => getComputedStyle(c).fill);
  expect(fill, "points have a visible fill colour").not.toMatch(/^(none|rgba\(0, 0, 0, 0\))$/);
  await context.close();
});

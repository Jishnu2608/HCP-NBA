// P1 — Accessibility (plan area I). axe-core on key pages in both themes: serious and critical
// violations fail the test; moderate and minor ones are attached to the report as findings.
// Plus keyboard checks: the skip link, visible focus, labelled form fields.
import AxeBuilder from "@axe-core/playwright";
import { test, expect, authFile } from "./fixtures";
import type { Persona } from "./fixtures";

const PAGES: Array<[Persona | null, string]> = [
  [null, "/login"], [null, "/signup"], [null, "/legal/privacy"],
  ["admin", "/dashboard"], ["admin", "/patients"], ["admin", "/admin"], ["admin", "/audit"], ["admin", "/users"],
  ["cm", "/queue"], ["cm", "/care"], ["rep", "/hcps"], ["rep", "/hcp-work"], ["hcp", "/inbox"],
  ["patient", "/medications"], ["patient", "/consent"], ["reviewer", "/content"],
];

for (const scheme of ["light", "dark"] as const) {
  for (const [persona, path] of PAGES) {
    test(`axe ${scheme}: ${persona ?? "visitor"} ${path}`, async ({ browser }, info) => {
      const context = await browser.newContext({
        colorScheme: scheme,
        ...(persona ? { storageState: authFile(persona) } : {}),
      });
      const page = await context.newPage();
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      await context.close();
      const blocking = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      const minor = results.violations.filter((v) => !blocking.includes(v));
      if (minor.length) {
        await info.attach("minor-violations.json", { body: JSON.stringify(minor.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length })), null, 2), contentType: "application/json" });
      }
      const summary = blocking.map((v) => `${v.impact} ${v.id} (${v.nodes.length}): ${v.help} — e.g. ${v.nodes[0]?.target.join(" ")}`);
      expect(summary, summary.join("\n")).toEqual([]);
    });
  }
}

test("the first Tab reaches a working Skip to content link", async ({ as }) => {
  const page = await as("cm");
  await page.goto("/queue");
  // Wait for the workspace (not the "Restoring your session" screen) before the first Tab.
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  await page.waitForLoadState("networkidle");
  await page.locator("body").focus();
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#main$/);
});

test("keyboard focus is always visible", async ({ as }) => {
  const page = await as("admin");
  await page.goto("/patients");
  const invisible: string[] = [];
  for (let i = 0; i < 20; i++) {
    await page.keyboard.press("Tab");
    const info = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      if (!el || el === document.body) return null;
      const s = getComputedStyle(el);
      const visible = (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) > 0) || s.boxShadow !== "none";
      return { visible, name: (el.getAttribute("aria-label") || el.textContent || el.tagName).trim().slice(0, 40) };
    });
    if (info && !info.visible) invisible.push(info.name);
  }
  expect(invisible, `no visible focus on: ${invisible.join(", ")}`).toEqual([]);
});

test("every visible form field on sign-up has a label", async ({ page }) => {
  await page.goto("/signup");
  const unlabelled = await page.evaluate(() =>
    Array.from(document.querySelectorAll("input:not([type=hidden]), select, textarea"))
      .filter((el) => {
        const e = el as HTMLInputElement;
        return !(e.labels && e.labels.length) && !e.getAttribute("aria-label") && !e.getAttribute("aria-labelledby");
      })
      .map((el) => (el as HTMLInputElement).name || el.id || el.outerHTML.slice(0, 60)),
  );
  expect(unlabelled).toEqual([]);
});

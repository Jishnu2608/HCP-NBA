// P1 — Responsive layout and themes (plan area H): no sideways scrolling, no clipped controls,
// the sidebar collapses on phones, and light and dark themes both apply. No screenshot baselines.
import { test, expect, authFile } from "./fixtures";
import type { Persona } from "./fixtures";
import type { Page } from "@playwright/test";

const VIEWPORTS = { phone: { width: 375, height: 812 }, tablet: { width: 768, height: 1024 }, laptop: { width: 1280, height: 800 }, wide: { width: 1440, height: 900 } };
const PAGES: Array<[Persona, string]> = [
  ["admin", "/dashboard"], ["admin", "/admin"], ["admin", "/patients"], ["admin", "/audit"],
  ["cm", "/queue"], ["cm", "/care"], ["rep", "/hcps"], ["hcp", "/inbox"], ["patient", "/medications"],
  ["reviewer", "/content"],
];

async function layoutProblems(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const problems: string[] = [];
    const width = document.documentElement.clientWidth;
    if (document.documentElement.scrollWidth > width + 1) problems.push(`page scrolls sideways (${document.documentElement.scrollWidth} > ${width})`);
    for (const el of Array.from(document.querySelectorAll("button, a[href], input, select"))) {
      const r = el.getBoundingClientRect();
      const style = getComputedStyle(el);
      if (!r.width || !r.height || style.visibility === "hidden") continue;
      // Ignore controls inside horizontally scrollable regions (wide tables scroll by design).
      let scrollParent = el.parentElement;
      let inScroller = false;
      while (scrollParent) {
        const s = getComputedStyle(scrollParent);
        if (/(auto|scroll)/.test(s.overflowX) && scrollParent.scrollWidth > scrollParent.clientWidth) { inScroller = true; break; }
        scrollParent = scrollParent.parentElement;
      }
      if (!inScroller && (r.right > width + 1 || r.left < -1)) {
        problems.push(`${el.tagName.toLowerCase()} "${(el.textContent || el.getAttribute("aria-label") || "").trim().slice(0, 40)}" is cut off (${Math.round(r.left)}–${Math.round(r.right)} of ${width})`);
      }
    }
    return problems;
  });
}

for (const [name, viewport] of Object.entries(VIEWPORTS)) {
  test.describe(`layout at ${name} ${viewport.width}px`, () => {
    for (const [persona, path] of PAGES) {
      test(`${persona} ${path}`, async ({ browser }) => {
        const context = await browser.newContext({ storageState: authFile(persona), viewport });
        const page = await context.newPage();
        await page.goto(path);
        await page.waitForLoadState("networkidle");
        const problems = await layoutProblems(page);
        await context.close();
        expect(problems, problems.join("\n")).toEqual([]);
      });
    }
  });
}

test("on a phone the sidebar is hidden behind a menu button that opens it", async ({ browser }) => {
  const context = await browser.newContext({ storageState: authFile("cm"), viewport: VIEWPORTS.phone });
  const page = await context.newPage();
  await page.goto("/queue");
  await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("navigation", { name: "Main" }).last()).toBeVisible();
  await page.getByRole("button", { name: "Close navigation" }).click();
  await context.close();
});

for (const scheme of ["light", "dark"] as const) {
  test(`the ${scheme} theme applies on the main pages`, async ({ browser }) => {
    const context = await browser.newContext({ storageState: authFile("admin"), colorScheme: scheme });
    const page = await context.newPage();
    for (const path of ["/login", "/dashboard", "/patients"]) {
      await page.goto(path);
      const theme = await page.evaluate(() => document.documentElement.dataset.theme);
      expect(theme, `${path} data-theme`).toBe(scheme);
      const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
      const [r, g, b] = (bg.match(/\d+/g) ?? ["0", "0", "0"]).map(Number);
      const light = (r + g + b) / 3 > 128;
      expect(light, `${path} background ${bg} matches ${scheme}`).toBe(scheme === "light");
    }
    await context.close();
  });
}

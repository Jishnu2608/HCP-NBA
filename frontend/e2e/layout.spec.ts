// P2 — Layout: on desktop widths, the columns of every bento grid end level. A column that stops
// well short of its neighbour leaves a hole in the page (the CRM hand-off field map, the care
// management medications beside the instructions). Every sidebar page and the main detail pages
// are measured for every persona; the findings are written to e2e/.tmp/layout.json.
import fs from "node:fs";
import path from "node:path";
import type { Page } from "@playwright/test";
import { test, expect, TMP } from "./fixtures";
import type { Persona } from "./fixtures";

const WIDTHS = [1440, 1920];
// Larger than a card's padding and the grid gap: a real hole, not rounding.
const TOLERANCE = 40;

type Finding = { persona: string; path: string; width: number; grid: string; gap: number };

/** Sidebar links, plus the first detail page each list links to. */
async function pagesOf(page: Page): Promise<string[]> {
  const nav = page.getByRole("navigation", { name: "Main" });
  const links = await nav.locator("a[href^='/']").evaluateAll((as) => as.map((a) => a.getAttribute("href")!));
  const paths = [...new Set(links)];
  for (const [list, detail] of [
    ["/patients", /^\/patients\/[^/]+$/],
    ["/hcps", /^\/hcps\/[^/]+$/],
    ["/queue", /^\/nba\/\d+$/],
    ["/content", /^\/content\/\d+$/],
  ] as const) {
    if (!paths.includes(list)) continue;
    await page.goto(list);
    await page.waitForLoadState("networkidle");
    const hrefs = await page.locator("main a[href^='/']").evaluateAll((as) => as.map((a) => a.getAttribute("href")!));
    const first = hrefs.find((h) => detail.test(h));
    if (first) paths.push(first);
  }
  return paths;
}

/** Side-by-side cards (bordered panels) whose bottom edges differ by more than the tolerance.
 * A panel kept in view while its neighbour scrolls (position: sticky) is intended, not a hole. */
async function unevenGrids(page: Page): Promise<{ grid: string; gap: number }[]> {
  return page.evaluate((tolerance) => {
    const found: { grid: string; gap: number }[] = [];
    const isBox = (el: Element) => {
      const s = getComputedStyle(el);
      return parseFloat(s.borderTopWidth) > 0 && parseFloat(s.borderBottomWidth) > 0 && s.borderTopStyle !== "none";
    };
    const sticky = (el: Element) => getComputedStyle(el).position === "sticky";
    /** Bottom of the lowest panel in a cell (the cell itself, or panels up to three levels in). */
    const panelBottom = (cell: Element): number | null => {
      if (isBox(cell)) return cell.getBoundingClientRect().bottom;
      let level: Element[] = [cell];
      for (let depth = 0; depth < 3; depth++) {
        level = level.flatMap((e) => Array.from(e.children));
        const boxes = level.filter((e) => isBox(e) && (e as HTMLElement).offsetHeight > 0);
        if (boxes.length) return Math.max(...boxes.map((e) => e.getBoundingClientRect().bottom));
      }
      return null;
    };
    const name = (el: Element) => {
      const heading = el.querySelector("h1,h2,h3")?.textContent?.trim().slice(0, 40);
      return heading ? `"${heading}"` : el.className.toString().slice(0, 60);
    };
    for (const grid of Array.from(document.querySelectorAll("main *"))) {
      if (getComputedStyle(grid).display !== "grid") continue;
      const cells = Array.from(grid.children).filter((c) => (c as HTMLElement).offsetHeight > 0);
      const rows = new Map<number, Element[]>();
      for (const c of cells) {
        const top = Math.round(c.getBoundingClientRect().top / 8);
        rows.set(top, [...(rows.get(top) ?? []), c]);
      }
      for (const row of rows.values()) {
        if (row.length < 2 || row.some((c) => sticky(c) || Array.from(c.children).some(sticky))) continue;
        const measured = row.map((c) => [c, panelBottom(c)] as const).filter(([, b]) => b !== null);
        if (measured.length < 2) continue;
        const bottoms = measured.map(([, b]) => b as number);
        const gap = Math.round(Math.max(...bottoms) - Math.min(...bottoms));
        if (gap > tolerance) found.push({ grid: measured.map(([c]) => name(c)).join(" | "), gap });
      }
    }
    return found;
  }, TOLERANCE);
}

const PERSONAS: Persona[] = ["admin", "cm", "rep", "hcp", "patient", "reviewer"];

test.describe.configure({ timeout: 300_000 });

for (const persona of PERSONAS) {
  test(`bento columns end level for ${persona}`, async ({ as }) => {
    const page = await as(persona);
    await page.setViewportSize({ width: WIDTHS[0], height: 1000 });
    await page.goto("/");
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
    const findings: Finding[] = [];
    for (const p of await pagesOf(page)) {
      for (const width of WIDTHS) {
        await page.setViewportSize({ width, height: 1000 });
        await page.goto(p);
        await page.waitForLoadState("networkidle");
        await page.waitForTimeout(600); // entrance animations
        for (const f of await unevenGrids(page)) findings.push({ persona, path: p, width, ...f });
        // Full-page captures for a person to look over (git-ignored).
        if (width === WIDTHS[0])
          await page.screenshot({ path: path.join(TMP, "layout", persona, `${p.replaceAll("/", "_")}.png`), fullPage: true });
      }
    }
    fs.mkdirSync(TMP, { recursive: true });
    const file = path.join(TMP, "layout.json");
    const all = fs.existsSync(file) ? (JSON.parse(fs.readFileSync(file, "utf-8")) as Finding[]) : [];
    fs.writeFileSync(file, JSON.stringify([...all.filter((f) => f.persona !== persona), ...findings], null, 2));
    expect(findings, JSON.stringify(findings, null, 2)).toEqual([]);
  });
}

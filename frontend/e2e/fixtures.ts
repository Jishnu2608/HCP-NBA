// Shared fixtures: signed-in pages and API clients per persona, a guard that refuses destructive
// steps unless the server is the throwaway test server, and small helpers.
import { test as base, expect, request as playwrightRequest } from "@playwright/test";
import type { APIRequestContext, Browser, Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { credentials } from "./support";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const AUTH_DIR = path.join(HERE, ".tmp", "auth");
export const TMP = path.join(HERE, ".tmp");

/** Personas and the seeded (or invited) account each one signs in as. */
export const PERSONAS = {
  admin: "admin",
  cm: "cm01",
  cm2: "cm02",
  rep: "rep01",
  hcp: "hcp0001",
  patient: "pat00001",
  reviewer: "reviewer",
} as const;
export type Persona = keyof typeof PERSONAS;

export const authFile = (p: Persona) => path.join(AUTH_DIR, `${p}.json`);

/** Home page and the exact sidebar entries each persona must see (Main navigation). */
export const EXPECTED: Record<Exclude<Persona, "cm2">, { home: string; nav: string[] }> = {
  admin: {
    home: "/dashboard",
    nav: ["Dashboard", "Patients", "HCPs", "Outcomes & learning", "CRM hand-off", "Audit log", "Users & assignments",
      "Engine", "Data unification", "Under the hood", "AI context diagnostics", "Invitations", "Privacy requests"],
  },
  cm: { home: "/queue", nav: ["My patients", "Care requests", "Quality measures", "CRM hand-off"] },
  rep: { home: "/queue", nav: ["My HCPs", "My HCP work", "CRM hand-off"] },
  hcp: { home: "/inbox", nav: ["Inbox", "Medical representative", "My patients", "Invitations"] },
  patient: { home: "/medications", nav: ["My health", "Messages", "Consent & preferences"] },
  reviewer: { home: "/content", nav: ["Audit log", "Invitations", "Products"] },
};

async function apiFor(p: Persona): Promise<APIRequestContext> {
  const state = JSON.parse(fs.readFileSync(authFile(p), "utf-8")) as { cookies: { name: string; value: string }[] };
  const csrf = state.cookies.find((c) => c.name === "nba_csrf")?.value ?? "";
  return playwrightRequest.newContext({
    baseURL: credentials().base_url,
    storageState: authFile(p),
    extraHTTPHeaders: { "X-CSRF-Token": csrf, Origin: credentials().base_url },
  });
}

async function pageFor(browser: Browser, p: Persona): Promise<Page> {
  const context = await browser.newContext({ storageState: authFile(p), baseURL: credentials().base_url });
  return context.newPage();
}

type Fixtures = {
  /** A page signed in as the persona (its own browser context). */
  as: (p: Persona) => Promise<Page>;
  /** An API client with the persona's session cookie and CSRF header: server-side checks. */
  api: (p: Persona) => Promise<APIRequestContext>;
};

export const test = base.extend<Fixtures>({
  as: async ({ browser }, use) => {
    const opened: Page[] = [];
    await use(async (p) => {
      const page = await pageFor(browser, p);
      opened.push(page);
      return page;
    });
    for (const page of opened) await page.context().close();
  },
  api: async ({}, use) => {
    const opened: APIRequestContext[] = [];
    await use(async (p) => {
      const ctx = await apiFor(p);
      opened.push(ctx);
      return ctx;
    });
    for (const ctx of opened) await ctx.dispose();
  },
});

export { expect };

/**
 * Refuses to continue unless the server under test is the throwaway one: loopback port of the
 * test server, a SQLite database, a database file inside frontend/e2e/.tmp, and a small seeded
 * population (the development database is PostgreSQL with thousands of patients). Call before
 * any destructive step (demo reset, sends, account changes).
 */
export async function assertThrowawayServer(api: APIRequestContext): Promise<void> {
  const c = credentials();
  expect(c.base_url, "tests only target the local test server").toMatch(/^http:\/\/127\.0\.0\.1:8100$/);
  expect(path.resolve(c.db_path).startsWith(path.resolve(TMP)), "test database is inside e2e/.tmp").toBe(true);
  const ready = await (await api.get("/api/ready")).json();
  expect(ready.backend, "test server uses SQLite, never the PostgreSQL development database").toBe("sqlite");
  const meta = await api.get("/api/meta");
  if (meta.ok()) {
    const body = await meta.json();
    expect(body.database).toBe("sqlite");
    expect(body.row_counts.patient, "small seeded population, not the development data").toBeLessThan(2000);
  }
}

/** The six-digit development code shown on screen (local run without a mail server). */
export async function devCode(page: Page): Promise<string> {
  const box = page.getByText(/^\d{6}$/).first();
  await expect(box).toBeVisible();
  return (await box.textContent())!.trim();
}

/** Types a code into the six digit boxes. */
export async function enterCode(page: Page, code: string): Promise<void> {
  await page.getByLabel("Digit 1 of 6").click();
  await page.keyboard.type(code);
}

/** Ticks every unticked checkbox on the page (agreements and re-acceptance). */
export async function tickAll(page: Page): Promise<void> {
  for (const box of await page.getByRole("checkbox").all()) {
    if (!(await box.isChecked())) await box.check();
  }
}

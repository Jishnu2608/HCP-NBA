// P0 — Role access and navigation (plan area A). Every check of a hidden control is paired with a
// direct request to the server: a missing button is never accepted as proof of authorization.
import { test, expect, EXPECTED } from "./fixtures";
import type { Persona } from "./fixtures";
import { signIn } from "./support";

/** Every guarded page and the sidebar label that opens it (labels differ per role). */
const GUARDED = [
  "/dashboard", "/queue", "/patients", "/care", "/hcps", "/hcp-work", "/outcomes", "/handoff",
  "/content", "/audit", "/users", "/admin", "/unification", "/under-the-hood", "/ai-diagnostics",
  "/medications", "/inbox", "/representative", "/consent", "/my-patients", "/profile",
  "/account", "/invitations", "/privacy", "/privacy-requests",
];

const SIDEBAR: Record<Exclude<Persona, "cm2">, string[]> = {
  admin: ["Dashboard", "All recommendations", "Patients", "HCPs", "Outcomes & learning", "CRM hand-off",
    "My account", "Data & privacy", "Content", "Audit log", "Territories", "Health Plan measurements", "Specialties",
    "Users & assignments", "Engine", "Data unification",
    "Under the hood", "AI context diagnostics", "Invitations", "Requests"],
  cm: ["Adherence queue", "My patients", "Care requests", "Quality measures", "CRM hand-off",
    "My account", "Portal invitations", "Data & privacy", "Content"],
  rep: ["HCP queue", "My HCPs", "My HCP work", "CRM hand-off", "My account", "Data & privacy", "Content"],
  hcp: ["Inbox", "Medical representative", "My patients", "Profile", "Team", "Data & privacy"],
  patient: ["My health", "Messages", "My doctors", "Consent & preferences", "Data & privacy"],
  reviewer: ["Dashboard", "Blocked & held back", "Outcomes & learning", "My account", "Team", "Data & privacy",
    "Content & MLR", "Products", "Audit log", "Under the hood"],
};

/** Server routes that must refuse each persona (status 401/403/404), whatever the UI shows. */
const SERVER_REFUSES: Record<Exclude<Persona, "cm2">, Array<[string, string, unknown?]>> = {
  admin: [["POST", "/api/content/CNT_001/review", { decision: "approve" }], ["POST", "/api/ai/case_brief/generations", {}]],
  cm: [["GET", "/api/admin/users"], ["GET", "/api/audit"], ["GET", "/api/hcps"], ["POST", "/api/admin/reset", { confirm: "RESET DEMO DATA" }],
    ["PUT", "/api/admin/config/frequency_caps", { value: {} }]],
  rep: [["GET", "/api/patients"], ["GET", "/api/admin/users"], ["GET", "/api/audit"], ["POST", "/api/admin/bulk-send", {}]],
  hcp: [["GET", "/api/patients"], ["GET", "/api/hcps"], ["GET", "/api/audit"], ["GET", "/api/admin/users"]],
  patient: [["GET", "/api/patients"], ["GET", "/api/audit"], ["GET", "/api/admin/users"], ["GET", "/api/content"]],
  reviewer: [["GET", "/api/patients"], ["GET", "/api/hcps"], ["GET", "/api/admin/users"], ["POST", "/api/admin/cycle", {}]],
};

const clean = (s: string) => s.replace(/\s+\d+\s+need attention$/i, "").replace(/\s+/g, " ").trim();

for (const persona of Object.keys(SIDEBAR) as Array<Exclude<Persona, "cm2">>) {
  test.describe(`access: ${persona}`, () => {
    test("lands on its home page and sees exactly its sidebar", async ({ as }) => {
      const page = await as(persona);
      await page.goto("/");
      await expect(page).toHaveURL(new RegExp(`${EXPECTED[persona].home}$`));
      const nav = page.getByRole("navigation", { name: "Main" });
      const labels = (await nav.getByRole("link").allInnerTexts()).map(clean);
      expect(labels).toEqual(SIDEBAR[persona]);
    });

    test("every page outside its sidebar shows Access restricted, with no page content", async ({ as }) => {
      const page = await as(persona);
      await page.goto("/");
      const nav = page.getByRole("navigation", { name: "Main" });
      const allowed = new Set(
        (await nav.getByRole("link").evaluateAll((links) => links.map((a) => new URL((a as HTMLAnchorElement).href).pathname))),
      );
      const refused: string[] = [];
      for (const path of GUARDED.filter((p) => !allowed.has(p))) {
        await page.goto(path);
        const restricted = page.getByRole("heading", { name: "Access restricted" });
        if (!(await restricted.isVisible({ timeout: 0 }).catch(() => false))) {
          await expect(restricted.or(page.getByRole("heading", { name: "Page not found" })), `${persona} at ${path}`).toBeVisible();
        }
        await expect(page.getByRole("table")).toHaveCount(0);
        refused.push(path);
      }
      expect(refused.length).toBeGreaterThan(0);
    });

    test("the server refuses its forbidden operations directly", async ({ api }) => {
      const client = await api(persona);
      for (const [method, url, body] of SERVER_REFUSES[persona]) {
        const response = await client.fetch(url, { method, data: body });
        expect([401, 403, 404, 422], `${persona} ${method} ${url} -> ${response.status()}`).toContain(response.status());
        if (response.status() === 422) {
          // A validation error must not mean the permission check was skipped: retry with a
          // well-formed body and expect a refusal.
          throw new Error(`${persona} ${method} ${url} answered 422 before refusing`);
        }
      }
    });
  });
}

test.describe("record isolation (IDOR)", () => {
  test("a care manager cannot open another care manager's patient, in the UI or the API", async ({ api, as }) => {
    const mine = await (await (await api("cm")).get("/api/patients?limit=1")).json();
    const pid = mine.items[0].patient_id as string;
    const other = await as("cm2");
    await other.goto(`/patients/${pid}`);
    await expect(other.getByText(/not found|access restricted/i).first()).toBeVisible();
    await expect(other.getByText(mine.items[0].name)).toHaveCount(0);
    const direct = await (await api("cm2")).get(`/api/patients/${pid}`);
    expect(direct.status()).toBe(404);
  });

  test("a patient cannot open another patient's record", async ({ api, as }) => {
    const any = await (await (await api("admin")).get("/api/patients?limit=5")).json();
    const someoneElse = any.items.map((p: { patient_id: string }) => p.patient_id).find((id: string) => id !== "PAT_00001");
    const page = await as("patient");
    await page.goto(`/patients/${someoneElse}`);
    await expect(page.getByText(/not found|access restricted/i).first()).toBeVisible();
    expect([403, 404]).toContain((await (await api("patient")).get(`/api/patients/${someoneElse}`)).status());
  });
});

test.describe("signed-out visitors", () => {
  for (const path of ["/dashboard", "/patients", "/admin", "/audit", "/medications"]) {
    test(`${path} sends a signed-out visitor to sign-in`, async ({ page }) => {
      await page.goto(path);
      await expect(page).toHaveURL(/\/login$|\/$/);
      await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
    });
  }

  test("the API answers 401 without a session", async ({ request }) => {
    for (const url of ["/api/patients", "/api/audit", "/api/admin/users", "/api/me/health"]) {
      expect((await request.get(url)).status(), url).toBe(401);
    }
  });

  test("an unknown address shows Page not found", async ({ as }) => {
    const page = await as("cm");
    await page.goto("/this-page-does-not-exist");
    await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  });
});

test("after sign-out, Back shows no data and the old session is dead on the server", async ({ page, request }) => {
  await signIn(page, "cm01");
  const accept = page.getByRole("button", { name: /accept and continue/i });
  await expect(accept.or(page.getByRole("navigation", { name: "Main" })).first()).toBeVisible();
  await page.goto("/patients");
  await expect(page.getByRole("table").first()).toBeVisible();
  const session = (await page.context().cookies()).find((c) => c.name === "nba_session")!.value;
  await page.getByRole("button", { name: /sign out/i }).first().click();
  await expect(page).toHaveURL(/\/login$|\/$/);
  await page.goBack();
  await expect(page.getByRole("table")).toHaveCount(0);
  const stale = await request.get("/api/patients", { headers: { Cookie: `nba_session=${session}` } });
  expect(stale.status()).toBe(401);
});

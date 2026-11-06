// Shared helpers for the browser tests. Credentials come from the file the test server writes
// for this run (generated passwords, git-ignored); they are never hard-coded or printed.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Page } from "@playwright/test";

export interface Credentials {
  admin_email: string;
  admin_password: string;
  demo_password: string;
  demo_domain: string;
  base_url: string;
  reviewer_email: string;
  reviewer_password: string;
  reviewer_invite: string;
  reviewer2_email: string;
  reviewer2_password: string;
  reviewer3_email: string;
  reviewer3_password: string;
  db_path: string;
}

export function credentials(): Credentials {
  const file = path.resolve(path.dirname(fileURLToPath(import.meta.url)), ".tmp", "credentials.json");
  return JSON.parse(fs.readFileSync(file, "utf-8")) as Credentials;
}

/** Email and password of a seeded account: "admin", or a demo username such as "cm01". */
export function account(username: string): { email: string; password: string } {
  const c = credentials();
  if (username === "admin") return { email: c.admin_email, password: c.admin_password };
  return { email: `${username}@${c.demo_domain}`, password: c.demo_password };
}

/** Signs in through the real sign-in form. */
export async function signIn(page: Page, username: string): Promise<void> {
  const { email, password } = account(username);
  await page.goto("/login");
  await page.getByLabel(/email/i).fill(email);
  await page.getByLabel(/^password/i).fill(password);
  await page.getByRole("button", { name: /^sign in$/i }).click();
}

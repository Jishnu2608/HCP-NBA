// Browser end-to-end tests (Playwright). They run against the real API and the built frontend,
// served by e2e/start_server.py on a throwaway SQLite database with generated passwords, on
// 127.0.0.1:8100 only. Your configured database, .env secrets and mail server are never used.
//
//   npm run build        (the server serves frontend/dist)
//   npm run e2e          (starts the server, runs the tests, stops the server)
//   npm run e2e:report   (opens the last HTML report)
import { defineConfig, devices } from "@playwright/test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const PORT = process.env.E2E_PORT ?? "8100";
const BASE_URL = `http://127.0.0.1:${PORT}`;
const python = path.resolve(
  HERE,
  "..",
  "backend",
  ".venv",
  process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  outputDir: "./e2e/.tmp/results",
  // Journeys share one seeded database: run them one after another, in a fixed order.
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [
    ["list"],
    ["html", { outputFolder: "./e2e/.tmp/report", open: "never" }],
    ["json", { outputFile: "./e2e/.tmp/results.json" }],
  ],
  use: {
    baseURL: BASE_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  globalSetup: "./e2e/global-setup.ts",
  globalTeardown: "./e2e/global-teardown.ts",
  projects: [
    // Signs every persona in once (and accepts the reviewer's invitation) and saves sessions.
    { name: "setup", testMatch: /auth\.setup\.ts$/ },
    { name: "chromium", use: { ...devices["Desktop Chrome"] }, dependencies: ["setup"] },
  ],
  webServer: {
    command: `"${python}" e2e/start_server.py`,
    url: `${BASE_URL}/api/ready`,
    // Seeding, training and the first cycle take a while on a fresh database.
    timeout: 300_000,
    reuseExistingServer: false,
    stdout: "ignore",
    stderr: "pipe",
    env: { E2E_PORT: PORT },
  },
});

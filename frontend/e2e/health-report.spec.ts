// P1 — A patient downloads their own health report as a PDF from My health; staff see no button
// and the server refuses them.
import { test, expect } from "./fixtures";

test("the patient downloads their health report as a PDF", async ({ as }) => {
  const page = await as("patient");
  await page.goto("/medications");
  const button = page.getByRole("button", { name: /download my report/i });
  await expect(button).toBeVisible();
  const [download] = await Promise.all([page.waitForEvent("download"), button.click()]);
  expect(download.suggestedFilename()).toMatch(/^my-health-report-\d{4}-\d{2}-\d{2}\.pdf$/);
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(chunk as Buffer);
  expect(Buffer.concat(chunks).subarray(0, 4).toString()).toBe("%PDF");
  await expect(page.getByText(/report downloaded/i)).toBeVisible();
});

test("staff cannot download a patient report", async ({ as, api }) => {
  const page = await as("cm");
  await page.goto("/queue");
  await expect(page.getByRole("button", { name: /download my report/i })).toHaveCount(0);
  const client = await api("cm");
  expect((await client.post("/api/me/report")).status()).toBe(403);
});

// After the run: every database outside the test database must be exactly as before. A demo
// reset in the test database leaves a backup of that throwaway file (backups/e2e-*.db); it is
// removed here. Any other change fails the run loudly.
import fs from "node:fs";
import path from "node:path";
import { FINGERPRINT_FILE, ROOT, backupFiles, fingerprints } from "./global-setup";

export default function globalTeardown(): void {
  const before = JSON.parse(fs.readFileSync(FINGERPRINT_FILE, "utf-8")) as {
    databases: Record<string, string | null>;
    backups: string[];
  };
  for (const name of backupFiles()) {
    if (!before.backups.includes(name) && /^e2e-\d{8}T\d{6}Z\.db(-wal|-shm)?$/.test(name)) {
      fs.rmSync(path.join(ROOT, "backups", name), { force: true });
    }
  }
  const after = fingerprints();
  const changed = Object.keys(before.databases).filter((k) => before.databases[k] !== after[k]);
  const strayBackups = backupFiles().filter((n) => !before.backups.includes(n));
  fs.writeFileSync(
    path.join(path.dirname(FINGERPRINT_FILE), "fingerprints-after.json"),
    JSON.stringify({ databases: after, changed, strayBackups }, null, 2),
  );
  if (changed.length || strayBackups.length) {
    throw new Error(
      `Databases outside the test database changed: ${changed.join(", ") || "none"}; ` +
        `unexpected backup files: ${strayBackups.join(", ") || "none"}`,
    );
  }
  console.log(`[e2e] Database fingerprints unchanged: ${Object.keys(after).join(", ")}`);
}

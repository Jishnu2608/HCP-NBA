// Before any test: fingerprint every database outside the test database, so the teardown can
// prove the suite never touched them. The SQLite files in data/ are hashed; the PostgreSQL
// development database is fingerprinted by row counts of its key tables when reachable.
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(HERE, "..", "..");
export const FINGERPRINT_FILE = path.join(HERE, ".tmp", "fingerprints.json");

function sha256(file: string): string {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

/** Row counts of the development PostgreSQL database, or null when it is not reachable. */
function postgresFingerprint(): string | null {
  const psql = "C:/Program Files/PostgreSQL/18/bin/psql.exe";
  if (!fs.existsSync(psql)) return null;
  try {
    return execFileSync(
      psql,
      [
        "-h", "localhost", "-U", "nba_test", "-d", "nba_app_ai", "-w", "-At", "-c",
        "select (select count(*) from audit_log)||'/'||(select count(*) from \"user\")||'/'||" +
          "(select count(*) from patient)||'/'||(select count(*) from nba)||'/'||" +
          "(select count(*) from history_archive)",
      ],
      { encoding: "utf-8", timeout: 15_000 },
    ).trim();
  } catch {
    return null;
  }
}

export function fingerprints(): Record<string, string | null> {
  const out: Record<string, string | null> = {};
  for (const name of ["nba_demo.db", "nba_demodb_ai.db"]) {
    const file = path.join(ROOT, "data", name);
    out[`data/${name}`] = fs.existsSync(file) ? sha256(file) : null;
  }
  out["postgresql nba_app_ai (row counts)"] = postgresFingerprint();
  return out;
}

export function backupFiles(): string[] {
  const dir = path.join(ROOT, "backups");
  return fs.existsSync(dir) ? fs.readdirSync(dir).sort() : [];
}

export default function globalSetup(): void {
  fs.mkdirSync(path.dirname(FINGERPRINT_FILE), { recursive: true });
  fs.writeFileSync(FINGERPRINT_FILE, JSON.stringify({ databases: fingerprints(), backups: backupFiles() }, null, 2));
}

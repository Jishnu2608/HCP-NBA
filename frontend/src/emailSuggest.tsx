// "Did you mean ...?" for mistyped email domains (gmial.com, outlok.com, gmail.con). Only a
// suggestion for the person typing: nothing is blocked, and the server never sees it. Whether the
// address is real is proved by the emailed verification code.
import type { ReactNode } from "react";

const PROVIDERS = [
  "gmail.com", "googlemail.com",
  "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com",
  "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com", "rocketmail.com",
  "icloud.com", "me.com", "mac.com",
  "aol.com", "protonmail.com", "proton.me", "zoho.com", "gmx.com", "gmx.de",
  "yandex.com", "mail.com", "rediffmail.com",
  "comcast.net", "verizon.net", "att.net",
];

// Mistyped endings of otherwise unknown domains (company.con -> company.com).
const ENDINGS: Record<string, string> = {
  con: "com", cmo: "com", ocm: "com", vom: "com", xom: "com", cpm: "com", comm: "com", coom: "com",
  nte: "net", ner: "net", ogr: "org", prg: "org",
};

/** Edit distance counting a swap of two neighbouring letters as one edit (gmial -> gmail). */
function distance(a: string, b: string): number {
  const d = Array.from({ length: a.length + 1 }, (_, i) =>
    Array.from({ length: b.length + 1 }, (_, j) => (i === 0 ? j : j === 0 ? i : 0)),
  );
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
        d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
      }
    }
  }
  return d[a.length][b.length];
}

/** The corrected address, or null when the domain looks right (or nothing can be said). */
export function suggestEmail(email: string): string | null {
  const value = email.trim();
  const at = value.lastIndexOf("@");
  if (at < 1 || at === value.length - 1) return null;
  const local = value.slice(0, at);
  const domain = value.slice(at + 1).toLowerCase();
  if (PROVIDERS.includes(domain)) return null;

  // "gmail" with no ending at all.
  const bare = PROVIDERS.find((p) => p.split(".")[0] === domain);
  if (bare) return `${local}@${bare}`;

  let best: string | null = null;
  let bestDistance = Infinity;
  for (const provider of PROVIDERS) {
    const dist = distance(domain, provider);
    if (dist < bestDistance) [best, bestDistance] = [provider, dist];
  }
  // Close enough to be a typo, not a different, real domain (gmx.com is not gmail.com).
  if (best && bestDistance > 0 && bestDistance <= (domain.length >= 9 ? 2 : 1)) return `${local}@${best}`;

  const dot = domain.lastIndexOf(".");
  const ending = dot > 0 ? ENDINGS[domain.slice(dot + 1)] : undefined;
  return ending ? `${local}@${domain.slice(0, dot)}.${ending}` : null;
}

/** The field hint for an email input: "Did you mean ...?" while the domain looks mistyped (one
 * click applies the fix), otherwise `fallback`. */
export function emailHint(email: string, onAccept: (email: string) => void, fallback?: ReactNode): ReactNode {
  const suggestion = suggestEmail(email);
  if (!suggestion) return fallback;
  return (
    <span role="status">
      Did you mean{" "}
      <button
        type="button"
        onClick={() => onAccept(suggestion)}
        className="font-medium text-primary-ink underline underline-offset-2 hover:no-underline"
      >
        {suggestion}
      </button>
      ?
    </span>
  );
}

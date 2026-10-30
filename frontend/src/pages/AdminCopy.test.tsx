// Admin audit ADM-06, ADM-07, ADM-12 and ADM-13 (2026-10-30): page titles and wording the
// administrator reads.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { P } from "../permissions";
import { DEFAULT_TITLE, pageTitle } from "../routes";
import { ThemeProvider } from "../theme";
import { ToastProvider } from "../toast";
import ContentLibrary from "./Content";
import Invitations from "./Invitations";
import UnderTheHood from "./UnderTheHood";

// The Administrator's view: governance reading without MLR approval or content proposal.
const ADMIN = new Set<string>([P.CONTENT_READ_ALL, P.INVITATION_READ_ALL, P.USER_MANAGE, P.INVITE_HCP]);
vi.mock("../auth", async (original) => ({
  ...(await original<typeof import("../auth")>()),
  useAuth: () => ({ user: { id: 1 }, can: (...anyOf: string[]) => anyOf.some((p) => ADMIN.has(p)) }),
}));

function serve(replies: Record<string, unknown>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input).split("?")[0];
      const body = path in replies ? replies[path] : {};
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }),
  );
}

function show(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <MemoryRouter>{page}</MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

describe("page titles (ADM-06)", () => {
  const can = (...anyOf: string[]) => anyOf.some((p) => ADMIN.has(p));
  it("names each page after its menu label or detail kind", () => {
    expect(pageTitle("/users", can)).toBe("Users & assignments · Next Best Action");
    expect(pageTitle("/admin", () => true)).toBe("Engine · Next Best Action");
    expect(pageTitle("/patients/PAT_00001", can)).toBe("Patient 360 · Next Best Action");
    expect(pageTitle("/hcps/HCP_0001", can)).toBe("HCP 360 · Next Best Action");
    expect(pageTitle("/nba/12", can)).toBe("Recommendation · Next Best Action");
    expect(pageTitle("/login", can)).toBe("Sign in · Next Best Action");
  });
  it("follows the label the account sees, and leaves legal pages and unknown addresses alone", () => {
    expect(pageTitle("/hcps", () => true)).toBe("HCPs · Next Best Action");
    expect(pageTitle("/hcps", () => false)).toBe("My HCPs · Next Best Action");
    expect(pageTitle("/legal/terms", can)).toBeNull();
    expect(pageTitle("/no-such-page", can)).toBe(DEFAULT_TITLE);
  });
});

it("tells the administrator the Content page is the whole library (ADM-07)", async () => {
  serve({ "/api/content": [] });
  show(<ContentLibrary />);
  expect(await screen.findByText(/The whole content library with its MLR status/)).toBeTruthy();
  expect(screen.queryByText(/cleared for use with your audience/)).toBeNull();
});

it("labels an invitation's specialties as those chosen at invitation (ADM-12)", async () => {
  serve({
    "/api/invitations/options": [],
    "/api/invitations": {
      counts: { accepted: 1 },
      items: [
        {
          id: 1, email: "mira@example.org", role: "hcp", role_label: "Healthcare Professional", status: "accepted",
          specialties: [], created_at: "2026-10-06T10:49:00Z", expires_at: "2026-10-09T10:49:00Z",
          accepted_user: { name: "Mira Kapoor", professionally_verified: true, verification_source: "invitation" },
        },
      ],
    },
  });
  show(<Invitations />);
  expect((await screen.findAllByText(/At invitation: Specialty not configured/)).length).toBeGreaterThan(0);
});

it("does not claim reviewers edit the wording (ADM-13)", async () => {
  serve({ "/api/meta": {}, "/api/admin/models": [] });
  show(<UnderTheHood />);
  expect(await screen.findByText(/chooses a wording variant or rejects/)).toBeTruthy();
  expect(screen.queryByText(/approves, edits or rejects/)).toBeNull();
});

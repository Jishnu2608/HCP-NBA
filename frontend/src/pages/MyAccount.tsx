// A staff member's own account (2026-11-08): email and professional verification, and who
// brought them in, back to the administrator or the platform. Care managers, representatives,
// Compliance and administrators; HCPs have their Profile page.
import { useQuery } from "@tanstack/react-query";
import { BadgeCheck, MailCheck, ShieldAlert } from "lucide-react";
import { api } from "../api";
import type { Json } from "../api";
import { Badge, Card, ErrorState, Field, Loading, PageHeader, PersonName, fmtDate, fmtDateTime } from "../ui";
import { BentoGrid, BentoCell } from "../layout";
import { Lineage } from "./Users";

const SOURCE: Record<string, string> = {
  invitation: "Verified through an invitation from a verified account",
  system: "Verified by the platform",
};

export default function MyAccount() {
  const account = useQuery({ queryKey: ["my-account"], queryFn: () => api<Json>("/me/account") });
  if (account.isLoading) return <Loading label="Loading your account" rows={4} />;
  if (account.error) return <ErrorState error={account.error} retry={() => void account.refetch()} variant="page" title="Your account could not be loaded" />;
  const a = account.data!;
  return (
    <>
      <PageHeader title="My account" subtitle="Your verification status and who brought you onto the platform. Only you see this page." />
      <BentoGrid>
        <BentoCell span="half">
          <Card title="Account">
            <dl className="grid gap-4 sm:grid-cols-2">
              <Field label="Name">
                <PersonName name={a.name} verified={a.professionally_verified} source={a.verification_source} />
              </Field>
              <Field label="Role">{a.role_label}</Field>
              <Field label="Email">{a.email}</Field>
              <Field label="Location">{a.location}</Field>
              <Field label="Member since">{fmtDate(a.created_at)}</Field>
              <Field label="Last sign-in">{a.last_login_at ? fmtDateTime(a.last_login_at) : null}</Field>
            </dl>
          </Card>
        </BentoCell>
        <BentoCell span="half">
          <Card title="Verification">
            <ul className="space-y-3">
              <li className="flex items-center gap-2.5">
                <MailCheck className="h-4 w-4 text-ink-muted" aria-hidden />
                <span className="text-sm text-ink">Email address</span>
                {a.email_verified ? <Badge tone="ok">Verified</Badge> : <Badge tone="warn">Not verified</Badge>}
              </li>
              <li className="flex flex-wrap items-center gap-2.5">
                {a.professionally_verified ? (
                  <BadgeCheck className="h-4 w-4 text-ink-muted" aria-hidden />
                ) : (
                  <ShieldAlert className="h-4 w-4 text-ink-muted" aria-hidden />
                )}
                <span className="text-sm text-ink">Professional verification</span>
                {a.professionally_verified ? <Badge tone="ok">Verified</Badge> : <Badge tone="neutral">Not verified</Badge>}
              </li>
            </ul>
            {a.professionally_verified && (
              <p className="mt-3 text-[13px] text-ink-muted">
                {SOURCE[a.verification_source] ?? "Verified"}
                {a.professionally_verified_at ? ` on ${fmtDate(a.professionally_verified_at)}` : ""}.
              </p>
            )}
          </Card>
        </BentoCell>
        <BentoCell span="full">
          <Card title="Who brought you in" description="Each account was invited by the one above it.">
            <Lineage chain={a.lineage ?? []} source={a.source} />
          </Card>
        </BentoCell>
      </BentoGrid>
    </>
  );
}

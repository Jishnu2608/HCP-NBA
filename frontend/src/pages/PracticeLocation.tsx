// An HCP's practice location and the countries they serve remotely (F1, F5). Routing offers an
// HCP only to patients in their country, or in a country they name here for remote care.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { put } from "../api";
import type { Json } from "../api";
import { ResidenceFields, useJurisdictions } from "../legal";
import { useToast } from "../toast";
import { Badge, Button, Card, ErrorNote, TextField } from "../ui";

const STATUS: Record<string, { label: string; tone: "ok" | "neutral" | "warn" }> = {
  verified: { label: "Verified by an administrator", tone: "ok" },
  confirmed: { label: "Entered by you", tone: "neutral" },
  synthetic: { label: "Demo record", tone: "neutral" },
  missing: { label: "Not recorded: patients cannot be routed to you", tone: "warn" },
};

export function PracticeLocationCard({ practice }: { practice: Json }) {
  const client = useQueryClient();
  const toast = useToast();
  const options = useJurisdictions();
  const [form, setForm] = useState({
    organization: practice.organization ?? "",
    city: practice.city ?? "",
    country: practice.country ?? "",
    region: practice.region ?? null,
    remote_care: Boolean(practice.remote_care),
    remote_countries: (practice.remote_countries ?? []) as string[],
  });
  useEffect(() => {
    setForm((f) => ({ ...f, country: practice.country ?? f.country }));
  }, [practice.country]);
  const save = useMutation({
    mutationFn: () => put("/me/practice-location", form),
    onSuccess: () => {
      toast("Practice location saved.");
      void client.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const status = STATUS[practice.location_status] ?? STATUS.missing;
  const countries = (options.data?.countries ?? []).filter((c) => c.code !== form.country);
  return (
    <Card className="mt-6" title="Practice location" description="Where you practise. Patients are routed to you only in this country, or in countries you serve remotely.">
      <p className="mb-3"><Badge tone={status.tone}>{status.label}</Badge></p>
      <div className="grid gap-3 sm:grid-cols-2">
        <TextField label="Organisation" value={form.organization} maxLength={128} onChange={(e) => setForm({ ...form, organization: e.target.value })} />
        <TextField label="City" value={form.city} maxLength={64} onChange={(e) => setForm({ ...form, city: e.target.value })} />
        <ResidenceFields country={form.country} region={form.region} errors={{}} onChange={(country, region) => setForm({ ...form, country, region })} />
      </div>
      <label className="mt-4 inline-flex items-center gap-2 text-sm">
        <input type="checkbox" checked={form.remote_care} onChange={(e) => setForm({ ...form, remote_care: e.target.checked })} />
        I also see patients remotely in other countries
      </label>
      {form.remote_care && (
        <fieldset className="mt-2 flex flex-wrap gap-3 text-sm">
          <legend className="mb-1 text-[13px] text-ink-subtle">Countries you serve remotely</legend>
          {countries.map((c) => (
            <label key={c.code} className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={form.remote_countries.includes(c.code)}
                onChange={(e) =>
                  setForm({
                    ...form,
                    remote_countries: e.target.checked ? [...form.remote_countries, c.code] : form.remote_countries.filter((x) => x !== c.code),
                  })
                }
              />
              {c.name}
            </label>
          ))}
        </fieldset>
      )}
      <ErrorNote error={save.error} className="mt-3" />
      <Button className="mt-3" variant="primary" disabled={!form.country} busy={save.isPending} onClick={() => save.mutate()}>
        Save practice location
      </Button>
    </Card>
  );
}

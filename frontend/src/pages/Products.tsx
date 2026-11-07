/** The product catalogue (BIZ-02, GET/POST/PATCH /api/products, PUT …/approvals). Compliance
 *  keeps each product and its regulatory status per country: approved, pending or not
 *  approved. A country with nothing recorded is not approved, and approval in one country
 *  never implies another. Promotional content names a product and is approved and delivered
 *  only where that product is approved. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useJurisdictions } from "../legal";
import { Package, Plus } from "lucide-react";
import { useState } from "react";
import { api, post, put } from "../api";
import type { Json } from "../api";
import { useAuth } from "../auth";
import { P } from "../permissions";
import { useToast } from "../toast";
import { Badge, Button, Card, EmptyState, ErrorNote, ErrorState, LoadingRows, PageHeader, TextArea, TextField, fmtDate } from "../ui";
import type { Tone } from "../ui";
import { ValidityEditor } from "./ContentDetail";

const TONE: Record<string, Tone> = { approved: "ok", pending: "warn", not_approved: "neutral" };

function ApprovalForm({ product, countries }: { product: Json; countries: Json[] }) {
  const client = useQueryClient();
  const toast = useToast();
  const [country, setCountry] = useState("US");
  const [region, setRegion] = useState("");
  const geo = useJurisdictions();
  const regions = geo.data?.regions?.[country] ?? [];
  const [state, setState] = useState("approved");
  const [reference, setReference] = useState("");
  const save = useMutation({
    mutationFn: () => put(`/products/${product.product_id}/approvals`, { country, region: region || null, status: state, reference: reference || null }),
    onSuccess: () => {
      setReference("");
      toast("Approval status recorded.");
      void client.invalidateQueries({ queryKey: ["products"] });
    },
  });
  return (
    <div className="mt-3 grid gap-2 sm:grid-cols-[10rem_10rem_10rem_1fr_auto] sm:items-end">
      <label className="text-sm font-medium text-ink">
        Country
        <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={country} onChange={(e) => { setCountry(e.target.value); setRegion(""); }}>
          {countries.map((c) => (
            <option key={c.code} value={c.code}>{c.name}</option>
          ))}
        </select>
      </label>
      <label className="text-sm font-medium text-ink">
        Region
        <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={region} disabled={!regions.length} onChange={(e) => setRegion(e.target.value)}>
          <option value="">Whole country</option>
          {regions.map((r) => (
            <option key={r.code} value={r.code}>{r.name}</option>
          ))}
        </select>
      </label>
      <label className="text-sm font-medium text-ink">
        Status
        <select className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={state} onChange={(e) => setState(e.target.value)}>
          <option value="approved">Approved</option>
          <option value="pending">Pending</option>
          <option value="not_approved">Not approved</option>
        </select>
      </label>
      <TextField label="Reference" hint="Required for an approval, e.g. the authorisation number." value={reference} maxLength={200} onChange={(e) => setReference(e.target.value)} />
      <Button busy={save.isPending} onClick={() => save.mutate()}>Record</Button>
      <ErrorNote error={save.error} className="sm:col-span-5" />
    </div>
  );
}

/** How long MLR approvals of this product's material last (F6). */
function ProductValidity({ product }: { product: Json }) {
  const client = useQueryClient();
  const toast = useToast();
  const save = useMutation({
    mutationFn: (days: number | null) => put(`/products/${product.product_id}/approval-validity`, { days }),
    onSuccess: () => {
      toast("Validity saved.");
      void client.invalidateQueries({ queryKey: ["products"] });
    },
  });
  return (
    <div className="mt-4 border-t border-line pt-4">
      <ValidityEditor label="MLR approval validity (days)" value={product.approval_valid_days} busy={save.isPending} error={save.error} onSave={(d) => save.mutate(d)} />
    </div>
  );
}

export default function Products() {
  const { can } = useAuth();
  const client = useQueryClient();
  const manage = can(P.PRODUCT_MANAGE);
  const q = useQuery({ queryKey: ["products"], queryFn: () => api<Json[]>("/products") });
  const options = useQuery({ queryKey: ["content-options"], queryFn: () => api<Json>("/content/options"), enabled: manage });
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ name: "", therapy_area: "", indication: "" });
  const create = useMutation({
    mutationFn: () => post("/products", form),
    onSuccess: () => {
      setAdding(false);
      setForm({ name: "", therapy_area: "", indication: "" });
      void client.invalidateQueries({ queryKey: ["products"] });
    },
  });
  const countries: Json[] = options.data?.countries ?? [{ code: "US", name: "United States" }];
  return (
    <>
      <PageHeader
        title="Products"
        subtitle="Each product and where it may be promoted. Nothing recorded for a country means not approved there. Promotional material is approved and delivered only where its product is approved."
        action={
          manage && !adding ? (
            <Button variant="primary" onClick={() => setAdding(true)}>
              <Plus className="h-4 w-4" aria-hidden /> New product
            </Button>
          ) : undefined
        }
      />
      {adding && (
        <Card className="mb-6" title="New product">
          <div className="grid gap-3 sm:grid-cols-2">
            <TextField label="Name" value={form.name} maxLength={120} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            {/* The same therapy areas as the content library (F-18). */}
            <label className="text-sm font-medium text-ink">
              Therapy area
              <select
                className="mt-1.5 h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm"
                value={form.therapy_area}
                onChange={(e) => setForm({ ...form, therapy_area: e.target.value })}
              >
                <option value="">Choose</option>
                {(options.data?.therapy_areas ?? []).map((t: string) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <TextArea className="mt-3" label="Indication" rows={2} value={form.indication} maxLength={2000} onChange={(e) => setForm({ ...form, indication: e.target.value })} />
          <ErrorNote error={create.error} className="mt-3" />
          <div className="mt-3 flex gap-2">
            <Button variant="primary" busy={create.isPending} onClick={() => create.mutate()}>Save</Button>
            <Button variant="ghost" onClick={() => setAdding(false)}>Cancel</Button>
          </div>
        </Card>
      )}
      {q.isLoading ? (
        <LoadingRows rows={4} />
      ) : q.error ? (
        <ErrorState error={q.error} retry={() => void q.refetch()} title="Products could not be loaded" />
      ) : !q.data?.length ? (
        <EmptyState title="No products yet" icon={<Package className="h-5 w-5" />}>Compliance adds products and their approval status per country.</EmptyState>
      ) : (
        <div className="space-y-4">
          {q.data.map((p: Json) => (
            <Card
              key={p.product_id}
              title={
                <span className="inline-flex flex-wrap items-center gap-2">
                  {p.name}
                  {p.synthetic && <Badge>Synthetic</Badge>}
                </span>
              }
              description={`${p.therapy_area} · ${p.indication}`}
            >
              {p.approvals.length ? (
                <ul className="flex flex-wrap gap-2">
                  {p.approvals.map((a: Json) => (
                    <li key={`${a.country}-${a.region ?? ""}`}>
                      <Badge tone={TONE[a.status]}>
                        {a.place_label ?? a.country_name}: {a.status_label}
                      </Badge>
                      {a.reference && <span className="ml-1 text-xs text-ink-subtle">{a.reference} · {fmtDate(a.recorded_at)}</span>}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-ink-muted">No country recorded: not approved anywhere.</p>
              )}
              {manage && <ApprovalForm product={p} countries={countries} />}
              {manage && <ProductValidity product={p} />}
            </Card>
          ))}
        </div>
      )}
    </>
  );
}

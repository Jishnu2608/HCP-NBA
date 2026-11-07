// The Health Plan measurement catalogue (F3): add measurement types, choose which units a
// reading may be entered in (only through validated conversions), relabel, deactivate. A type
// that has readings keeps its parts and canonical unit, so history keeps its meaning.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, patch, post } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import { Badge, Button, Card, ErrorNote, LoadingRows, PageHeader, Table, TextField } from "../ui";

const EMPTY = { code: "", label: "", category: "general", canonical_unit: "", partKey: "", partLabel: "", min: "", max: "", step: "1" };

export default function Measures() {
  const client = useQueryClient();
  const toast = useToast();
  const list = useQuery({ queryKey: ["measures-admin"], queryFn: () => api<Json>("/admin/measures") });
  const [f, setF] = useState(EMPTY);
  const done = (message: string) => () => {
    toast(message);
    void client.invalidateQueries({ queryKey: ["measures-admin"] });
  };
  const add = useMutation({
    mutationFn: () =>
      post("/admin/measures", {
        code: f.code.trim(),
        label: f.label.trim(),
        category: f.category,
        canonical_unit: f.canonical_unit.trim(),
        components: [{ key: f.partKey.trim() || f.code.trim(), label: f.partLabel.trim() || f.label.trim(), min: Number(f.min), max: Number(f.max), step: Number(f.step) || 1 }],
        units: [f.canonical_unit.trim()],
      }),
    onSuccess: () => {
      setF(EMPTY);
      done("Measurement type added.")();
    },
  });
  const change = useMutation({
    mutationFn: (v: { code: string; body: Json }) => patch(`/admin/measures/${encodeURIComponent(v.code)}`, v.body),
    onSuccess: done("Measurement type saved."),
  });
  const rules: Json[] = list.data?.conversions ?? [];
  const ruleFor = (unit: string, canonical: string) => rules.find((r) => r.from === unit && r.to === canonical);
  const ready = /^[a-z][a-z0-9_]{1,31}$/.test(f.code) && f.label.trim().length >= 2 && f.canonical_unit.trim() && f.min !== "" && f.max !== "" && Number(f.min) < Number(f.max);
  return (
    <>
      <PageHeader
        title="Health Plan measurements"
        subtitle="The measurements a care manager can add to a plan, and the units a reading may be entered in. Other units are offered only through a validated conversion; what the patient entered is always kept."
      />
      <Card title="Add a measurement type">
        <div className="grid gap-3 sm:grid-cols-3">
          <TextField label="Code (stable, lowercase)" value={f.code} maxLength={32} onChange={(e) => setF({ ...f, code: e.target.value })} />
          <TextField label="Label" value={f.label} maxLength={64} onChange={(e) => setF({ ...f, label: e.target.value })} />
          <label className="text-sm font-medium text-ink">
            Category
            <select className="mt-1.5 block h-11 w-full rounded-lg border border-line bg-surface px-3 text-sm" value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
              {(list.data?.categories ?? ["general"]).map((c: string) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </label>
          <TextField label="Unit" value={f.canonical_unit} maxLength={16} onChange={(e) => setF({ ...f, canonical_unit: e.target.value })} />
          <TextField label="Lowest recordable value" type="number" value={f.min} onChange={(e) => setF({ ...f, min: e.target.value })} />
          <TextField label="Highest recordable value" type="number" value={f.max} onChange={(e) => setF({ ...f, max: e.target.value })} />
        </div>
        <ErrorNote error={add.error} className="mt-3" />
        <Button className="mt-3" variant="primary" disabled={!ready} busy={add.isPending} onClick={() => add.mutate()}>
          Add
        </Button>
      </Card>
      <Card className="mt-6" title="Catalogue">
        <ErrorNote error={change.error} className="mb-3" />
        {list.isLoading ? (
          <LoadingRows rows={4} label="Loading measurements" />
        ) : (
          <Table head={["Measurement", "Unit", "Other units", "Readings", "Status", ""]} caption="Measurement types">
            {(list.data?.items ?? []).map((m: Json) => (
              <tr key={m.key}>
                <td className="px-3 py-2 text-sm">
                  <span className="font-semibold text-ink">{m.label}</span>
                  <span className="block text-[13px] text-ink-subtle">{m.key} · {m.components.map((c: Json) => `${c.label} ${c.min}–${c.max}`).join(", ")}</span>
                </td>
                <td className="px-3 py-2 text-sm">{m.canonical_unit}</td>
                <td className="px-3 py-2 text-sm">
                  <div className="flex flex-wrap gap-2">
                    {rules
                      .filter((r) => r.to === m.canonical_unit)
                      .map((r) => {
                        const on = m.units.includes(r.from);
                        return (
                          <label key={r.id} className="inline-flex items-center gap-1.5 text-[13px]" title={r.label}>
                            <input
                              type="checkbox"
                              checked={on}
                              onChange={() =>
                                change.mutate({
                                  code: m.key,
                                  body: {
                                    units: on ? m.units.filter((u: string) => u !== r.from) : [...m.units, r.from],
                                    ...(on && m.default_unit === r.from ? { default_unit: m.canonical_unit } : {}),
                                  },
                                })
                              }
                            />
                            {r.from}
                          </label>
                        );
                      })}
                    {!rules.some((r) => r.to === m.canonical_unit) && <span className="text-[13px] text-ink-subtle">No validated conversion</span>}
                  </div>
                  {m.units.length > 1 && (
                    <label className="mt-1 block text-[13px]">
                      Default{" "}
                      <select aria-label={`Default unit of ${m.label}`} className="rounded border border-line bg-surface px-1" value={m.default_unit} onChange={(e) => change.mutate({ code: m.key, body: { default_unit: e.target.value } })}>
                        {m.units.map((u: string) => (
                          <option key={u} value={u} title={ruleFor(u, m.canonical_unit)?.label}>{u}</option>
                        ))}
                      </select>
                    </label>
                  )}
                </td>
                <td className="px-3 py-2 text-right text-sm">{m.readings}</td>
                <td className="px-3 py-2">{m.active ? <Badge tone="ok">Active</Badge> : <Badge tone="neutral">Deactivated</Badge>}</td>
                <td className="px-3 py-2">
                  <Button size="sm" variant="ghost" onClick={() => change.mutate({ code: m.key, body: { active: !m.active } })}>
                    {m.active ? "Deactivate" : "Reactivate"}
                  </Button>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </>
  );
}

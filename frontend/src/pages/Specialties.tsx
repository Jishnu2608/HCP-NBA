// The HCP specialty catalogue (F5): add, relabel, deactivate or reactivate. Codes are never
// deleted, so HCPs, content and requests that name a deactivated specialty keep its label.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, patch, post } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import { Badge, Button, Card, ErrorNote, LoadingRows, PageHeader, Table, TextField } from "../ui";

export default function Specialties() {
  const client = useQueryClient();
  const toast = useToast();
  const list = useQuery({ queryKey: ["specialties-admin"], queryFn: () => api<Json[]>("/admin/specialties") });
  const [code, setCode] = useState("");
  const [label, setLabel] = useState("");
  const [editing, setEditing] = useState<Record<string, string>>({});
  const done = (message: string) => () => {
    toast(message);
    void client.invalidateQueries({ queryKey: ["specialties-admin"] });
    void client.invalidateQueries({ queryKey: ["specialties"] });
  };
  const add = useMutation({
    mutationFn: () => post("/admin/specialties", { code, label }),
    onSuccess: () => {
      setCode("");
      setLabel("");
      done("Specialty added.")();
    },
  });
  const change = useMutation({
    mutationFn: (v: { code: string; body: Json }) => patch(`/admin/specialties/${encodeURIComponent(v.code)}`, v.body),
    onSuccess: done("Specialty saved."),
  });
  return (
    <>
      <PageHeader title="Specialties" subtitle="The specialties HCPs can hold and care managers route by. A specialty in use is deactivated, never deleted." />
      <Card title="Add a specialty">
        <div className="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
          <TextField label="Code (stable, for example Nephrology)" value={code} maxLength={64} onChange={(e) => setCode(e.target.value)} />
          <TextField label="Label shown to people" value={label} maxLength={128} onChange={(e) => setLabel(e.target.value)} />
          <Button variant="primary" disabled={code.trim().length < 2 || label.trim().length < 2} busy={add.isPending} onClick={() => add.mutate()}>
            Add
          </Button>
        </div>
        <ErrorNote error={add.error} className="mt-3" />
      </Card>
      <Card className="mt-6" title="Catalogue">
        <ErrorNote error={change.error} className="mb-3" />
        {list.isLoading ? (
          <LoadingRows rows={4} label="Loading specialties" />
        ) : (
          <Table head={["Specialty", "Label", "HCPs", "Content", "Status", ""]} caption="Specialties">
            {(list.data ?? []).map((s) => (
              <tr key={s.code}>
                <td className="px-3 py-2 text-sm">{s.code}</td>
                <td className="px-3 py-2">
                  <input
                    aria-label={`Label of ${s.code}`}
                    className="w-full rounded border border-line bg-surface px-2 py-1 text-sm"
                    value={editing[s.code] ?? s.label}
                    onChange={(e) => setEditing({ ...editing, [s.code]: e.target.value })}
                  />
                </td>
                <td className="px-3 py-2 text-right text-sm">{s.hcps}</td>
                <td className="px-3 py-2 text-right text-sm">{s.content}</td>
                <td className="px-3 py-2">{s.active ? <Badge tone="ok">Active</Badge> : <Badge tone="neutral">Deactivated</Badge>}</td>
                <td className="flex flex-wrap gap-2 px-3 py-2">
                  {editing[s.code] !== undefined && editing[s.code] !== s.label && (
                    <Button size="sm" variant="secondary" onClick={() => change.mutate({ code: s.code, body: { label: editing[s.code] } })}>
                      Save label
                    </Button>
                  )}
                  <Button size="sm" variant="ghost" onClick={() => change.mutate({ code: s.code, body: { active: !s.active } })}>
                    {s.active ? "Deactivate" : "Reactivate"}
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

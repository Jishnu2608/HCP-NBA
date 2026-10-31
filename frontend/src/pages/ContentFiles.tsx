/** A content version's files (BIZ-02): PDF and PowerPoint, part of what MLR approves. The
 *  author adds or removes them while the version is a draft; afterwards they never change (a
 *  new version starts with the same files). Reviewers see each file's checksum and whether it
 *  is in the set the approval covered. The server validates the file type from its bytes. */
import { useMutation } from "@tanstack/react-query";
import { FileText, Paperclip, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { api, uploadFile } from "../api";
import type { Json } from "../api";
import { useToast } from "../toast";
import { Badge, Button, Card, ErrorNote } from "../ui";

export const fileSize = (n: number) => (n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

export function ContentFiles({ c, editable, reviewer, onDone }: { c: Json; editable: boolean; reviewer: boolean; onDone: (data: Json) => void }) {
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const files: Json[] = c.attachments ?? [];
  const approved: Json[] | null = c.approved_attachments ?? null;
  const limits = c.attachment_limits ?? { max_bytes: 15 * 1024 * 1024, max_files: 5 };
  const [kind, setKind] = useState<"material" | "evidence">("material");
  const add = useMutation({
    mutationFn: (file: File) => uploadFile(`/content/${c.content_id}/attachments`, file, { kind }),
    onSuccess: (data) => {
      onDone(data);
      toast("File added to this version.");
    },
  });
  const remove = useMutation({
    mutationFn: (id: number) => api(`/content/${c.content_id}/attachments/${id}`, { method: "DELETE" }),
    onSuccess: (data) => onDone(data),
  });
  if (!files.length && !editable) return null;
  const covered = (f: Json) => approved?.some((a) => a.id === f.id && a.sha256 === f.sha256);
  return (
    <Card
      title={
        <span className="inline-flex items-center gap-2">
          <Paperclip className="h-4 w-4" aria-hidden /> Files
        </span>
      }
      description={
        editable
          ? `PDF or PowerPoint, up to ${fileSize(limits.max_bytes)} each and ${limits.max_files} per version. They are reviewed with the wording and never change once submitted.`
          : "Reviewed and approved with this version. They never change: a new version is reviewed again."
      }
    >
      <ErrorNote error={add.error ?? remove.error} className="mb-3" />
      {files.length > 0 && (
        <ul className="divide-y divide-line">
          {files.map((f) => (
            <li key={f.id} className="flex flex-wrap items-center justify-between gap-3 py-2.5">
              <a className="inline-flex min-w-0 items-center gap-2 text-sm font-medium text-primary-ink hover:underline" href={`/api/content/${c.content_id}/attachments/${f.id}`} download>
                <FileText className="h-4 w-4 shrink-0" aria-hidden />
                <span className="truncate">{f.file_name}</span>
                <Badge tone={f.kind === "evidence" ? "info" : "neutral"}>{f.kind === "evidence" ? "Evidence" : "Material"}</Badge>
                {f.claims?.length > 0 && <span className="shrink-0 text-xs font-normal text-ink-subtle">supports {f.claims.join(", ")}</span>}
                <span className="shrink-0 text-xs font-normal text-ink-subtle">{fileSize(f.size)}</span>
              </a>
              <span className="flex items-center gap-2">
                {reviewer && approved && (covered(f) ? <Badge tone="ok">In the approved set</Badge> : <Badge tone="bad">Not in the approved set</Badge>)}
                {reviewer && <code className="text-xs text-ink-subtle" title="SHA-256">{String(f.sha256).slice(0, 12)}…</code>}
                {editable && (
                  <Button size="sm" variant="ghost" aria-label={`Remove ${f.file_name}`} busy={remove.isPending && remove.variables === f.id} onClick={() => remove.mutate(f.id)}>
                    <Trash2 className="h-4 w-4" aria-hidden />
                  </Button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
      {editable && files.length < limits.max_files && (
        <>
          <input
            ref={input}
            type="file"
            className="sr-only"
            aria-label="Choose a file"
            accept=".pdf,.pptx,.ppt,application/pdf,application/vnd.openxmlformats-officedocument.presentationml.presentation,application/vnd.ms-powerpoint"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) add.mutate(file);
              e.target.value = "";
            }}
          />
          <div className="mt-3 flex flex-wrap gap-2">
            <Button size="sm" busy={add.isPending && kind === "material"} onClick={() => { setKind("material"); input.current?.click(); }}>
              <Upload className="h-4 w-4" aria-hidden /> Add material
            </Button>
            <Button size="sm" busy={add.isPending && kind === "evidence"} onClick={() => { setKind("evidence"); input.current?.click(); }}>
              <Upload className="h-4 w-4" aria-hidden /> Add evidence
            </Button>
          </div>
          <p className="mt-1 text-xs text-ink-subtle">Material can be opened by HCPs once approved; evidence supports claims and stays with you and MLR.</p>
        </>
      )}
    </Card>
  );
}

/** For an HCP: the files of approved material they may open now (GET /api/me/materials/:id).
 *  The server re-checks approval, validity, country and product approval on every open. */
export function MaterialLinks({ files }: { files: Json[] | null | undefined }) {
  if (!files?.length) return null;
  return (
    <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
      {files.map((f) => (
        <li key={f.id}>
          <a className="inline-flex items-center gap-1.5 text-[13px] font-medium text-primary-ink hover:underline" href={`/api/me/materials/${f.id}`} download>
            <FileText className="h-4 w-4" aria-hidden /> {f.file_name}
            <span className="text-xs font-normal text-ink-subtle">{fileSize(f.size)}</span>
          </a>
        </li>
      ))}
    </ul>
  );
}

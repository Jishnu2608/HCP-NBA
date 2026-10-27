// "Download my report": the patient's own health report as a PDF (POST /api/me/report), to take
// to any doctor, including one who does not use this platform. The server builds the file from
// the signed-in patient's record only; nothing is stored in the browser. Where the device can
// share files (most phones), "Share" opens the system share sheet with the same PDF.
import { useMutation } from "@tanstack/react-query";
import { FileDown, Share2 } from "lucide-react";
import { useState } from "react";
import { ApiError, postForFile } from "../api";
import { useToast } from "../toast";
import { Button, ErrorNote } from "../ui";

function reportName(): string {
  const d = new Date();
  const day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return `my-health-report-${day}.pdf`;
}

function canShareFiles(): boolean {
  try {
    const probe = new File([""], "probe.pdf", { type: "application/pdf" });
    return typeof navigator.canShare === "function" && navigator.canShare({ files: [probe] });
  } catch {
    return false;
  }
}

function save(file: File) {
  const url = URL.createObjectURL(file);
  const a = document.createElement("a");
  a.href = url;
  a.download = file.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Long enough for the browser to start the download, then the copy in memory is released.
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export function HealthReportButtons() {
  const toast = useToast();
  const [shareable] = useState(canShareFiles);
  const report = useMutation({
    mutationFn: async (how: "download" | "share") => {
      const blob = await postForFile("/me/report");
      const file = new File([blob], reportName(), { type: "application/pdf" });
      if (how === "share") {
        try {
          await navigator.share({ files: [file], title: "My health report" });
        } catch (e) {
          // Closing the share sheet is not an error.
          if (e instanceof DOMException && e.name === "AbortError") return how;
          throw e;
        }
      } else {
        save(file);
      }
      return how;
    },
    onSuccess: (how) => toast(how === "share" ? "Report ready to share." : "Report downloaded. We emailed you a notice."),
  });
  const limited = report.error instanceof ApiError && report.error.status === 429;
  return (
    <div className="flex flex-col items-end gap-2">
      <div className="flex flex-wrap justify-end gap-2">
        <Button
          busy={report.isPending && report.variables === "download"}
          disabled={report.isPending}
          onClick={() => report.mutate("download")}
          title="A PDF of your conditions, medicines, care team and the last 12 months, for any doctor"
        >
          <FileDown className="h-4 w-4" aria-hidden /> Download my report
        </Button>
        {shareable && (
          <Button
            variant="ghost"
            busy={report.isPending && report.variables === "share"}
            disabled={report.isPending}
            onClick={() => report.mutate("share")}
          >
            <Share2 className="h-4 w-4" aria-hidden /> Share
          </Button>
        )}
      </div>
      {limited ? (
        <p role="alert" className="text-[13px] text-warn">
          You have downloaded several reports recently. Try again in a little while.
        </p>
      ) : (
        <ErrorNote error={report.error} />
      )}
    </div>
  );
}

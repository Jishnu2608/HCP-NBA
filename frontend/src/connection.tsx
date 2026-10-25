// Connection state for everyone, signed in or not. While the browser is offline a banner says
// so (pages cannot load and changes cannot be saved); when the connection returns it says the
// page is refreshing, and React Query refetches what is on screen (refetchOnReconnect).
// Requests are never paused silently: main.tsx sets networkMode "always", so a request made
// offline fails with api.ts's "The server could not be reached" and the page shows its own error
// state with Try again, in addition to this banner.
import { CheckCircle2, WifiOff } from "lucide-react";
import { useEffect, useState } from "react";
import { cx } from "./ui";

type State = "online" | "offline" | "back";

export function useConnection(): State {
  const [state, setState] = useState<State>(() =>
    typeof navigator !== "undefined" && navigator.onLine === false ? "offline" : "online",
  );
  useEffect(() => {
    let timer: number | undefined;
    const offline = () => {
      window.clearTimeout(timer);
      setState("offline");
    };
    const online = () => {
      setState("back");
      timer = window.setTimeout(() => setState("online"), 4000);
    };
    window.addEventListener("offline", offline);
    window.addEventListener("online", online);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("offline", offline);
      window.removeEventListener("online", online);
    };
  }, []);
  return state;
}

export function ConnectionBanner() {
  const state = useConnection();
  return (
    // Always in the page so screen readers announce changes; empty while the connection is fine.
    <div role="status" aria-live="polite" className="pointer-events-none fixed inset-x-4 top-3 z-[60] flex justify-center">
      {state !== "online" && (
        <div
          className={cx(
            "pointer-events-auto flex max-w-md items-start gap-2.5 rounded-xl border px-4 py-3 text-sm shadow-overlay",
            state === "offline" ? "border-warn-line bg-warn-soft text-warn" : "border-ok-line bg-ok-soft text-ok",
          )}
        >
          {state === "offline" ? (
            <WifiOff className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          ) : (
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          )}
          <span>
            {state === "offline" ? (
              <>
                <span className="font-semibold">You're offline.</span> Pages can't load and changes can't be saved until
                the connection returns.
              </>
            ) : (
              <>
                <span className="font-semibold">Back online.</span> Refreshing this page.
              </>
            )}
          </span>
        </div>
      )}
    </div>
  );
}

// Change one's own password while signed in (every role except the administrator; the server
// decides by permission). The server checks the current password, hashes the new one and ends
// every session, this one included, so the dialog ends by signing out. The passwords live only
// in this form's state while it is open and are sent once, in the request body; nothing is
// kept, stored in the browser or logged.
import { useState } from "react";
import type { FormEvent } from "react";
import { ApiError, post } from "../api";
import { Button, ErrorNote, PasswordField, cx } from "../ui";
import { Modal, passwordRules } from "./ForgotPassword";

export function ChangePasswordDialog({ onClose, onChanged }: { onClose: () => void; onChanged: () => void }) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const rules = passwordRules(password);
  const mismatch = confirm.length > 0 && confirm !== password;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await post("/auth/password", { current_password: current, password, confirm_password: confirm });
      setCurrent("");
      setPassword("");
      setConfirm("");
      onChanged();
    } catch (e) {
      // The current password is asked again after any failure; the new one only if it was refused.
      setCurrent("");
      if (e instanceof ApiError && ["weak_password", "password_mismatch", "password_reused"].includes(e.code ?? "")) {
        setPassword("");
        setConfirm("");
      }
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="Change password" onClose={onClose}>
      <form onSubmit={(e) => void submit(e)} className="space-y-5">
        <p className="text-sm text-ink-muted">
          After the change you are signed out everywhere, this browser included. Sign in again with the new password.
        </p>
        <PasswordField
          label="Current password"
          autoComplete="current-password"
          value={current}
          onChange={(e) => setCurrent(e.target.value)}
          required
          autoFocus
        />
        <PasswordField
          label="New password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
        <ul className="space-y-1 text-[13px]" aria-label="Password requirements">
          {rules.map((r) => (
            <li key={r.label} className={cx("flex items-center gap-2", r.met ? "text-ok" : "text-ink-subtle")}>
              <span aria-hidden>{r.met ? "✓" : "•"}</span>
              {r.label}
              <span className="sr-only">{r.met ? "(met)" : "(not met yet)"}</span>
            </li>
          ))}
        </ul>
        <PasswordField
          label="Confirm new password"
          autoComplete="new-password"
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
          error={mismatch ? "The two passwords do not match." : undefined}
          required
        />
        <ErrorNote error={error} />
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            busy={busy}
            disabled={!current || !rules.every((r) => r.met) || confirm !== password}
          >
            Change password
          </Button>
        </div>
      </form>
    </Modal>
  );
}

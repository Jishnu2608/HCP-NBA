# Break-glass recovery of the administrator account

This procedure is for when normal recovery is impossible:

- the only administrator is locked out or disabled;
- the administrator has lost access to the registered mailbox, so a password reset email cannot arrive;
- the account is suspected compromised;
- no other account can restore access.

There is no web endpoint for it, no secret URL, no master password and no stored recovery credential. The procedure needs operator access to the server, or deployment environment, that holds this database. That access is the authorisation. Everything below is done on that server.

## Prerequisites

- **A change or incident ticket** (for example `CHG-1234`) approved by someone other than the operator, stating why recovery is needed.
- **Shell access** to the application host, with the project's `.env`, so the command reaches the same database as the running application.
- **A verified operator identity:** the operator signs in to the host with their own named account (no shared login). The name they type into the command must match.
- **A backup** of the database taken just before, so the change can be rolled back. PostgreSQL: `python -m app.backup`; SQLite: copy the file. For PostgreSQL see `docs/postgresql.md`.

## Steps

1. Stop accepting sign-ins if the account is suspected compromised. For example, put the application into maintenance mode, or block the public address at the proxy.
2. From `backend`, run:

   ```bash
   .venv\Scripts\python -m app.auth.break_glass --operator "Full Name" --ticket CHG-1234 --reason "Only administrator locked out; mailbox lost"
   ```

   - Add `--email new.admin@example.org` only when the old mailbox is lost. The address must not belong to another account.
   - Type `RECOVER ADMINISTRATOR` when asked. A scripted run that was reviewed in the ticket may use `--yes` instead.
3. The command prints a one-time password once. It is not stored or logged anywhere. Transfer it to the administrator by a channel the ticket names (in person, or by phone after a call-back). Never send it by email or chat.
4. In the same transaction the command:
   - sets that password on the system administrator;
   - re-activates and verifies the account;
   - invalidates pending verification tokens;
   - ends every open administrator session;
   - writes an `admin_break_glass_recovery` audit record. The record holds the operator, the ticket and the reason, never the password.
5. The administrator signs in immediately and changes the password from their profile. The one-time password is a recovery credential, not a working one.

## Post-recovery security review (same day)

- Read the audit log from the start of the incident to now. Check for sign-ins, role-relevant changes, invitations, privacy actions and exports that nobody recognises.
- Revoke any invitation the administrator did not send.
- If the account was compromised, also:
  - rotate `NBA_ADMIN_PASSWORD` in `.env` and run `python -m app.auth.rotate`;
  - rotate `NBA_SECRET_KEY`, which ends every session for every user;
  - review SMTP credentials.
- Record the outcome in the ticket and close it.

## Risks

- Anyone with shell access to the host can run this command. Keep host access limited to named operators, and review the host's own access logs together with the application audit log.
- The one-time password is visible on the operator's terminal. Clear the scrollback after handing it over.
- Changing the email (`--email`) redirects future password resets. Confirm the new address with the administrator in person first.

## Rollback

If recovery was run by mistake, or against the wrong database:

1. Stop the application.
2. Restore the backup taken in the prerequisites.
3. Start the application again.

The audit row from the mistaken run is in that database too, so it disappears with the restore. Record the mistaken run in the ticket instead.

## What this does not do

- It never creates a new administrator.
- It never changes any other account.
- It never weakens normal sign-in: rate limits, verification and password rules stay unchanged.

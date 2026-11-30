# Account-based synchronization with Supabase

## Version 0.1.6 compatibility update

Version 0.1.6 writes patient sync format 5 (the format 3 layout with optional device placement
dates). Before anyone installs 0.1.6, apply
[`007_patient_snapshot_v5.sql`](../deployment/supabase/007_patient_snapshot_v5.sql) to the
configured project, then run
[`verify_patient_snapshot_v5.sql`](../deployment/supabase/verify_patient_snapshot_v5.sql).
Like the 0.1.5 update, it only adds format 5 to the existing push validator and aborts if it
cannot recognize that validator.

Version 0.1.6 reads formats 1–5, so it accepts records written by 0.1.5 (format 4) and by
development builds (formats 2–3). Version 0.1.5 cannot read format 5: update every Mac and
Windows install to 0.1.6 before syncing new records.

The desktop app contains only the Supabase project URL and publishable key. Workspace, account,
and device identities are discovered after authentication and are not compiled into the client.

## Provision accounts

Tracker accounts are invite-only. In **Supabase Dashboard → Authentication → Sign In / Providers**,
turn off **Allow new users to sign up** and keep email confirmation enabled. Invite users from
**Authentication → Users → Add user → Send invitation**. Never put a secret or service-role key in
the desktop application.

Each invited account receives one private workspace the first time it signs in. Workspaces are not
shared in this release. An installation generates a random device ID and enrolls itself after a
successful sign-in; the user no longer selects Laptop, Work computer, Desktop, or another
pre-registered profile. An account can have up to ten active devices.

## Connect a computer

1. Open the app and enter the invited tracker account email and password.
2. If local patient records already exist, choose **Yes** to associate and upload them or **No** to
   archive the local profile and restart with an empty database. The archive is retained under the
   app data directory's `archived-profiles` folder.
3. Wait for **Sync: Synced** before editing the same patient on another computer.
4. On another computer, install the app and sign in with the same account. Its empty local database
   downloads that account's records automatically.

One computer is bound to one account. To use a different account, archive/reset its local profile
first; this prevents records from different accounts being mixed. The remembered refresh token is
stored in Windows Credential Manager or macOS Keychain. A remembered account can use its local
cache offline. Explicit sign-out removes the token and locks the clinical workspace until the same
account signs in again. This is an application lock, not database encryption.

## Device management

Open the sync status and choose **Manage account devices** to review device labels and last-seen
times or revoke a computer. Revocation blocks future cloud requests immediately. It cannot erase
records already cached on a lost computer, so operating-system login controls and full-disk
encryption remain required.

## Everyday behavior

The app remains local-first. Saved changes enter a durable outbox, startup and scheduled sync run
in the background, **Sync now** requests an immediate exchange, and shutdown attempts one final
complete sync. Network failures leave local work queued. Concurrent edits to one patient require
explicit whole-patient conflict review; there is no unsafe narrative field merge.

## Deployment

Apply the SQL files in numeric order. `006_account_sync.sql` is additive: it preserves existing
workspaces, devices, clinical entities, receipts, and the existing push/pull RPC signatures while
adding account bootstrap, device listing, device revocation, timestamps, and the ten-device limit.
Run `verify_account_sync.sql` in a non-production verification session; it rolls back its fabricated
accounts and devices.

The legacy owner's membership continues to point at the existing workspace. Updated legacy clients
recover their existing device and workspace IDs from local SQLite and reuse the known credential
entry. A successful account sign-in then rewrites connection metadata to version 2 without reseeding
or resetting the pull cursor.

Sync and local backups remain separate. A database restore or server rollback can still require
deliberate cursor repair. Deployment must comply with hospital privacy, security, retention, backup,
and vendor-approval policies.

# Cross-device synchronization

## Current implementation

The supported production synchronization path is the desktop application's account-based Supabase
adapter. Each account owns one private workspace. Every installation retains its own SQLite cache
and automatically enrolls a generated device identity after sign-in; users do not select or
pre-register named computers. Devices exchange versioned patient snapshots through authenticated
Supabase RPC calls. The SQLite file is never synchronized through Google Drive, OneDrive, Dropbox,
or a network share.

The implementation includes:

- local schema revisions `0013_sync_foundation`, `0014_clinical_sync`, and
  `0015_guided_rounds`;
- account-discovered workspace identity and automatic device enrollment;
- a durable transactional outbox;
- immutable operation IDs for safe retries;
- ordered pull cursors and deletion tombstones;
- Windows Credential Manager storage for refresh tokens;
- background Qt network work with GUI-thread reconciliation;
- a final complete sync attempt during validated application shutdown;
- explicit patient-level conflict review; and
- offline-first startup and editing.

See [Supabase setup](SupabaseSetup.md) for pairing instructions and deployed-schema verification.

## Data flow

```text
local save
  -> patient snapshot and outbox operation commit together
  -> background worker pushes queued operations
  -> Supabase validates workspace, device, identity, and base version
  -> client pulls ordered changes after its saved cursor
  -> GUI thread saves pending edits, applies remote changes, and refreshes views
```

A failed request leaves local work queued. A response is accepted only when operation identities,
change ordering, and cursor progression match the synchronization contract.

## Conflict policy

Concurrent changes to the same patient never use silent last-write-wins behavior. The server keeps
the accepted version, while the losing local operation and server payload are retained in local
conflict history. The user must choose the complete local or server patient version.

Automatic field-level merging is intentionally unsupported because narrative clinical data cannot
be safely combined without proving that edits are independent.

## Security boundary

- Every request uses HTTPS.
- Supabase authentication establishes the invited user session; public signup remains disabled.
- Privileged RPCs explicitly check `auth.uid()`, workspace ownership, and non-revoked device
  membership; execute access is granted only to `authenticated`.
- Each account has one isolated workspace and up to ten active devices.
- The desktop application contains only public project routing information.
- Passwords are never written to configuration, logs, or the clinical database.
- Refresh tokens are stored in Windows Credential Manager.
- Routine errors never include clinical payloads, credentials, or raw server response bodies.

Deployment must still comply with the hospital's privacy, security, retention, backup, and vendor
approval policies.

## Local versus synchronized data

Synchronized:

- versioned patient snapshots and deletion state;
- operation and change identities needed for conflict-safe replication.

Device-local:

- SQLite cache and WAL files;
- configuration and logs;
- recovery snapshots and verified backups;
- refresh tokens and device pairing state.

The account settings surface lists device audit metadata and supports revocation. Revocation blocks
future sync but does not remotely erase an existing SQLite cache. Explicit sign-out deletes the
stored refresh token and locks the clinical UI. A remembered session may unlock the cache offline;
the local database is not encrypted by this application-level lock.

Backup/restore remains separate from synchronization. Restoring a database or rolling back the
server may require deliberate cursor or pairing repair.

## Non-goals

- Synchronizing the SQLite file itself.
- Giving the desktop client administrator or service-role credentials.
- Silent conflict resolution.
- Synchronizing device-local recovery snapshots.
- Supporting the retired synthetic HTTP or standalone FastAPI/PostgreSQL rehearsal servers.
- Shared/team workspaces or multiple account profiles on one computer.

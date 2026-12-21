# Backup Protection

Use **Protection** to schedule backups, check a remote copy, and test a
restore before you need one. A successful local backup, a verified offsite
copy and a successful restore drill answer three different questions.

You'll find it in two equivalent places (both render the same panel):

- **WordPress**: site detail → top **Backups** tab, or **Settings → Backups**.
- **Services**: application detail → **Settings → Backups**.

The global **Backups** page remains the archive / storage-management and
cost-settings view.

## What "protection" means

- **Automatic** — one toggle turns on a daily (or custom) schedule.
- **Visible** — a list *and* a calendar show what succeeded and what failed.
- **Measurable** — every backup shows its size and an estimated storage cost.
- **Restorable** — one-click restore (full / files only / database only), with a
  safety backup taken first by default.
- **Smart** — periodic full backups plus daily incrementals, retention, and
  compression tiers.
- **Connected** — each run is a job on the unified job bus (visible in **Jobs**),
  and failures raise a notification.

## The three cards

1. **Protection status** — the master on/off switch, a status pill
   (Protected / Pending / Degraded / Failed / Off), KPIs (next backup, monthly cost,
   storage used), and a **Back up now** button (works even when protection is
   off — it takes a one-off backup).
2. **Schedule** — frequency (Daily / Weekly / Custom with a cron preview),
   retention (keep last *N* backups **and** delete older than *N* days — both
   rules apply), how often a **full** backup is taken, the compression tier, and
   an optional **remote copy**.
3. **Backup history** — a list or calendar of every run. Click a row for a
   detail drawer (metadata, cost, verify/restore/delete); restore opens a
   drawer where you pick the scope and safety options.

## Smart backups

- **Full vs incremental** (applications): the first run, and every
  `full_every_n_days`, is a **full** backup; the days in between are
  **incremental** (`tar --listed-incremental`), so daily storage growth stays
  small. Restoring an incremental automatically replays its full + intervening
  increments.
- **Compression tiers**: `fast` (gzip), `balanced` (zstd ‑3, the default), and
  `max` (zstd ‑19). If `zstd` isn't installed, ServerKit falls back to gzip.
- **Retention**: a backup is kept only if it's within the last *N* backups **and**
  newer than *N* days. The most recent successful backup is **never** deleted,
  and the full/increments a kept backup depends on are protected from cleanup.
- **Remote copy** uploads the run to S3 or B2 and checks the primary archive.
  If the upload or verification fails, the backup job fails and the policy
  shows **Degraded**. The local restore point remains available. Check the run
  in **Jobs** and the offsite status in **Backup history**.

When the original destination and archive checksum are recorded, ServerKit
queues a separate `backup.offsite.retry` job after five minutes, with up to
three attempts. It reuses the same object keys and rechecks an existing copy
without repeating the local backup. It stops if the destination or local
archive has changed. Resolve storage errors before relying on an offsite copy.

## Cost

ServerKit is free and open-source — **"cost" means your own storage cost, not a
ServerKit charge**:

- **Local** = your server's disk. It's **free by default** ($0/GB); set a
  `$/GB/month` rate only if you want to attribute server-disk cost.
- **S3 / B2** = your real cloud-provider bill (sensible list-price defaults:
  S3 `$0.023`, B2 `$0.006` per GB/month).

Set the rates under **Backups → Settings → Storage cost rates**. The panel shows
both the raw **storage used** (GB on your server) and an estimated **monthly
cost**; the global page adds an **estimated** and **projected** (at full
retention) monthly cost.

## Restore (≤ 3 clicks)

Open a backup from the history → **Restore** → choose the scope and confirm:

- **Full site** (files + database), **Files only**, or **Database only**
  (WordPress). Applications restore files.
- **Create a safety backup first** is on by default. If the snapshot cannot
  be created or read, the restore stops before it overwrites the target.
  Correct the reported problem and retry. Disabling this option skips that
  protection for the current restore.
- **Maintenance mode** during restore (WordPress, on by default).

Restore runs as a `restore.run` job; you're notified on completion.

## How restore proof works

Each backup records the strongest check it has passed.

| Level | What it means |
|-------|---------------|
| `none` | No successful verification yet. Check the run for an error. |
| `listed` | The archive is readable or a legacy remote existence check passed. Review any checksum warning. |
| `hashed` | The primary archive matches its recorded SHA-256. |
| `drilled` | A scratch restore completed and passed the recorded checks. |

Application, file, database and WordPress policy backups check readability
and the primary archive's hash. Directory backups use `manifest.json`.
Single-file backups use `<archive>.manifest.json` so runs sharing one directory
have separate manifests. The run also stores the primary checksum.

Choose **Off**, **Weekly** or **Monthly** under **Schedule**. An hourly sweep
checks for due policies and queues one drill at a time. Use **Run drill now**
to test the latest successful backup immediately. The application endpoint
requires a developer with write access to that application. The generic
policy endpoint, used for other kinds including WordPress, requires an admin.

Read **Last restore drill** and expand the drill in **Backup history** to
see what was tested. Doctor reports overdue drills and verification problems.
Insufficient space produces a skipped result. Successful drills clean up
their scratch files. A daily sweep removes failed drill directories older
than 24 hours.

- Applications replay the full backup and intervening increments with GNU tar
  in a scratch directory. A missing required archive or unreadable sample
  fails the drill. New increments record their immediate parent so a missing
  database row also breaks the chain.
- File drills count restored files and bytes and read a sample. WordPress
  drills report the scope tested. A backup declaring both files and database
  requires both. A files-only drill provides no evidence about database recovery.
- Database drills require a host-local MySQL or PostgreSQL engine on its
  default port and the ability to create and drop a temporary database.
  A drill needs a readable table listing with at least one table. Empty
  databases cannot earn this proof. A passing drill does not test application
  startup or validate business data.
- When the local archive is missing, a **manual** drill can download a full
  application, files or database backup into temporary storage and compare
  it with the original SHA-256. This can incur network charges. Scheduled
  drills, multi-artifact WordPress restores and incremental replay require
  the local artifacts. A drill leaves the production target unchanged.

For **remote copies**, a weekly check compares the primary object's size and
checks the ETag against MD5 for single-part uploads. Multipart uploads receive
the `size_only` label. The first weekly sweep of each month samples one object
per destination for a download and comparison with its stored SHA-256.

Drill/verify failures and recoveries notify admins **once per transition**
(`backup.drill_failed` / `backup.verify_failed` and their recovery notices), not
on every sweep. The diagnostic support bundle includes a scrubbed
`restore_confidence` summary (levels + states only, no paths or secrets).

## Under the hood

- **Models**: `BackupPolicy` (one per target) and `BackupRun` (one per run, the
  history's source of truth) — `backend/app/models/backup_policy.py`,
  `backup_run.py`.
- **Services**: `backup_policy_service.py` (policy CRUD, schedule wiring, the
  `backup.policy.run` / `restore.run` job handlers, retention),
  `backup_cost_service.py` (cost), and the smart-backup helpers in
  `backup_service.py`. Restore proof lives in `backup_verify_service.py`
  (manifest + tier-1 verifier), `backup_drill_service.py` (`backup.drill.run` +
  cadence/orphan sweeps, `RestoreDrill` model), `backup_offsite_service.py`
  (`backup.offsite.verify`), and `backup_alert_service.py` (edge-triggered
  drill/verify notices).
- **Scheduling**: the policy's cron is mirrored into a `ScheduledJob` on the
  unified job bus, so firing is observable and retryable like any other job.

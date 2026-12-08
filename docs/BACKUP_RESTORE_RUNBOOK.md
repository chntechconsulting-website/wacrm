# WA!CRM Backup and Restore Runbook

Last updated: 2026-12-07

This runbook covers the application data needed to rebuild the CRM after a
database loss, corrupted upload, or failed deployment:

| Data | Location | Backed up by |
|---|---|---|
| MySQL database (`wa_crm`) | MySQL server | `backend/scripts/backup.py` via `mysqldump` |
| Uploaded files (documents, photos, invoices, recordings) | `backend/uploads/` by default | `backend/scripts/backup.py` via `tar.gz` |
| Configuration / secrets | `backend/.env` | **Not** included; keep in the team password manager |
| Frontend build | `frontend/dist/` | Rebuild with `npm run build`; do not back up |

Backups **do not** include `.env`, the virtualenv, or the database server
installation. Those are deployment configuration and must be versioned
separately in the password manager or infrastructure repo.

## 1. Run a backup

From the repository root:

```powershell
backend\venv\Scripts\python.exe backend\scripts\backup.py --retention-days 14
```

The script writes to `<repo>/backups/` by default:

- `wacrm-db-YYYYMMDD-HHMMSS.sql.gz`
- `wacrm-uploads-YYYYMMDD-HHMMSS.tar.gz`

It uses `mysqldump --single-transaction` for a consistent InnoDB snapshot and
passes the password through `MYSQL_PWD` so it is not visible in the process
list. Archives older than the retention window are pruned after a successful
run. The output directory must not be inside `backend/uploads/`.

Requirements on the server:

- MySQL client tools (`mysqldump`) on `PATH`.
- Enough free disk for at least two full backup generations.
- The database user must be able to read the schema; `--no-tablespaces`
  avoids needing the `PROCESS` privilege.

Options:

```text
--output-dir DIR       backup destination (default <repo>/backups)
--uploads-dir DIR      uploads source (default backend/uploads)
--retention-days N     prune archives older than N days (0 disables)
--skip-db              database-only or uploads-only runs
--skip-uploads
```

## 2. Schedule it

### Linux (cron)

```cron
# Daily at 02:15, keep 14 days locally.
15 2 * * * cd /opt/wa-crm && backend/venv/bin/python backend/scripts/backup.py --retention-days 14 >> /var/log/wacrm-backup.log 2>&1
```

### Windows (Task Scheduler)

Create a daily task that runs:

```text
C:\path\to\Wa CRM\backend\venv\Scripts\python.exe "C:\path\to\Wa CRM\backend\scripts\backup.py" --retention-days 14
```

Start in: `C:\path\to\Wa CRM`.

### Off-site copy

Local backups do not survive disk loss. After each successful run, copy the
directory to off-site storage (S3-compatible bucket, NAS, or encrypted
remote). Example with `rclone`:

```cron
30 2 * * * rclone copy /opt/wa-crm/backups remote:wacrm-backups --min-age 10m
```

Use server-side encryption and a retention policy at the remote too. Verify
the remote copy at least monthly by restoring it, not by listing filenames.

## 3. Restore procedure

> Restore into a staging database first. Never test a restore over the live
> database during business hours.

### 3.1 Stop writes

```bash
sudo systemctl stop wacrm-api      # or the service name used on the server
```

If the API is served by a process manager, stop both the API and any worker
that writes call recordings or reminders.

### 3.2 Restore the database

```bash
gunzip -c backups/wacrm-db-YYYYMMDD-HHMMSS.sql.gz | mysql \
  --host 127.0.0.1 --user root -p wa_crm
```

For a staging restore, create an empty `wa_crm_restore` database first and
import into it. Confirm the dump contains the expected tables before pointing
the application at it:

```sql
SELECT COUNT(*) FROM information_schema.tables
WHERE table_schema = 'wa_crm_restore';
SELECT COUNT(*) FROM users;
SELECT COUNT(*) FROM leads;
```

### 3.3 Restore uploads

```bash
sudo mv backend/uploads backend/uploads.before-restore
sudo tar -xzf backups/wacrm-uploads-YYYYMMDD-HHMMSS.tar.gz -C backend
sudo chown -R wacrm:wacrm backend/uploads
```

The archive stores the directory as `uploads/`, so extract it from
`backend/`. Keep the previous directory until the application has been
smoke-tested; it is the fastest rollback for a bad archive.

### 3.4 Restart and verify

```bash
sudo systemctl start wacrm-api
curl -fsS https://<your-domain>/api/health
```

`/api/health` must return `{"status":"ok","database":"ok"}`. Then verify:

1. Sign in with a non-admin test account.
2. Open a lead with an attachment and confirm the file downloads.
3. Open the WhatsApp inbox and confirm recent messages render.
4. Check the latest invoice/quotation numbers are present and continue from
   the correct sequence.
5. Check the audit log has entries before the restore timestamp and new
   entries after sign-in.

If anything is wrong, stop the API, restore the previous database and
`uploads.before-restore` directory, and investigate offline.

## 4. Restore drill

Run a drill **quarterly** and before any major deployment:

- [ ] Run `backup.py` manually and record archive sizes and duration.
- [ ] Restore the newest database dump into a disposable staging schema.
- [ ] Extract the uploads archive into a temp directory and open three files.
- [ ] Confirm row counts are within the expected range of production.
- [ ] Confirm `/api/health` and a real login work against the restored data.
- [ ] Record the drill date, restore duration, and any errors in the ops log.
- [ ] Delete the staging schema and temp uploads afterwards.

A backup that has never been restored is an assumption, not a backup.

## 5. Failure handling

`backup.py` exits non-zero and prints `BACKUP FAILED: ...` when the dump or
archive fails. Configure the scheduler to alert on a non-zero exit code and on
a missing archive for more than 26 hours. Common causes:

| Symptom | Cause | Fix |
|---|---|---|
| `mysqldump was not found` | MySQL client tools missing | Install `mysql-client` / MySQL Shell and add to `PATH` |
| `Access denied` | Wrong DB credentials in `.env` | Verify `DATABASE_URL`; use a backup user with read access |
| `The backup output directory must not be inside uploads` | Misconfigured `--output-dir` | Move backups outside `backend/uploads` |
| Archive much smaller than usual | Dump failed midway | Check disk space and MySQL error log, rerun manually |
| No recent archive | Scheduler disabled or host down | Check task history and alerting |

## 6. Scope and RPO

- **Recovery point objective:** up to 24 hours with a daily schedule. Reduce
  the interval or enable MySQL binary logs if the business needs less.
- **Recovery time objective:** typically 30–90 minutes for this dataset,
  dominated by the uploads archive and index rebuild.
- **Not covered:** email/SMTP history, third-party provider state (Meta,
  DooCTI, WAQuote), DNS, TLS certificates, and the Caddy configuration.
  Document those separately with the infrastructure owner.

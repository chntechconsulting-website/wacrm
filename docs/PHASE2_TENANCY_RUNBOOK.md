# Phase 2 Tenancy Runbook

**Status:** Phase 2 scripts are implemented and rehearsed on an exact scratch
copy. **Production has not been changed.** A production apply still requires a
verified backup, a successful restore test, a maintenance window, and explicit
approval.

**Deployment-order warning:** Phase 3 ORM code queries `tenant_id` on every
tenant-owned model. It must be deployed **only after** Phase 2 `--apply` and
`--verify` have completed on that database. Deploying the Phase 3 backend first
breaks production queries with `Unknown column 'users.tenant_id'` (and the same
error on every other tenant table). The pre-Phase-2 deploy must contain Phase 1
and Phase 2 application code only, or Phase 3 must remain disabled.

**Scope:** Add nullable `tenant_id` columns and tenant-first indexes to every
tenant-owned CRM table, backfill the existing CHN rows with `tnt_chn`, add the
`platform_plans` and `platform_subscriptions` base tables, and record the
migration in `wacrm_schema_migrations`.

**Non-goals:** This phase does **not** add `NOT NULL`, does not replace global
unique constraints, does not change CRM router authorization, does not move
uploads/recordings, and does not seed prices, plans, trials or subscriptions.

---

## 1. Inventory and schema decisions

| Item | Value |
|---|---|
| Source database | `wa_crm` on MySQL 8.0.46 |
| Tables before Phase 2 | 69 |
| Tenant-owned tables | **67** |
| Global tables | `wahrms_bundles`, `wacrm_schema_migrations` |
| Platform tables after Phase 2 | 8 (`platform_companies`, `platform_plans`, `platform_subscriptions`, `superadmins`, `superadmin_sessions`, `superadmin_login_attempts`, `superadmin_password_resets`, `superadmin_audit_logs`) |
| Tenant column | `tenant_id VARCHAR(64) NULL` |
| Tenant value for CHN | `tnt_chn` |
| Migration key | `2026_phase2_tenancy_v1` |
| Tenant rows at rehearsal | 7,556 |

The four Meta tables (`meta_connections`, `meta_import_jobs`,
`meta_lead_events`, `meta_lead_forms`) exist in the live schema but are not
SQLAlchemy models. They are included in the explicit 67-table inventory and are
migrated.

The `tenant_id` width matches `platform_companies.tenant_id`
(`String(64), unique`). This avoids a type mismatch if a foreign key is added
in a later phase.

### Index plan

Every tenant table receives `ix_<table>_tenant_id`. In addition, 46 composite
indexes are created for hot paths, including:

- `leads(tenant_id, status)`, `leads(tenant_id, assigned_to)`,
  `leads(tenant_id, created_at)`
- `lead_activities(tenant_id, lead_id)`,
  `lead_activities(tenant_id, created_at)`
- `followups(tenant_id, lead_id)`, `followups(tenant_id, followup_date)`
- `call_logs(tenant_id, lead_id)`, `call_logs(tenant_id, started_at)`
- `users(tenant_id, username)`, `employees(tenant_id, email)`
- `quotations(tenant_id, status)`, `payments(tenant_id, lead_id)`
- notification, workflow, integration, Meta and channel-partner hot paths.

See `TENANT_COMPOSITE_INDEXES` in `backend/migrations/phase2_tenancy.py` for the
authoritative list.

---

## 2. Files

- `backend/migrations/phase2_tenancy.py` — idempotent plan/apply/verify/rollback.
- `backend/migrations/phase2_scratch_copy.py` — guarded read-only MySQL copy
  helper for rehearsals.
- `backend/models/platform.py` — adds `PlatformPlan` and
  `PlatformSubscription`, with nullable money fields and no seed pricing.
- `backend/models/__init__.py` — model registration for `create_all`.
- `backend/tests/test_phase2_tenancy_migration.py` — 14 isolated SQLite tests.
- `docs/PHASE2_TENANCY_RUNBOOK.md` — this document.

The application's startup `create_all` creates the eight platform tables. The
tenancy script deliberately does **not** create platform tables, so it can be
run with a narrow DDL account and cannot accidentally create a partial CRM
schema.

---

## 3. Command reference

All commands are run from the repository root.

```powershell
# Read-only plan (default). Never prints a password.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py --plan

# Plan a scratch database by overriding only the database name.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --plan --database wa_crm_phase2_dryrun

# Apply or repair.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --apply --database wa_crm_phase2_dryrun

# Read-only verification.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --verify --database wa_crm_phase2_dryrun

# Non-destructive rollback: drop Phase 2 indexes and the migration key only.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --rollback --database wa_crm_phase2_dryrun

# Destructive rollback: also drop the nullable tenant_id columns.
# Refused if any non-CHN tenant value exists.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --rollback --drop-columns --confirm-destructive `
    --database wa_crm_phase2_dryrun
```

Useful flags:

- `--database-url` — full SQLAlchemy URL. It is masked in output. Prefer
  `--database` when only the database name changes.
- `--json-report PATH` — write a machine-readable report (no secrets).
- `--verbose` — print every tenant table in the plan.
- `--allow-schema-drift` — **dev/test only**; unknown tables are reported but
  never modified.
- `--skip-registry-check` — **dev/test only**; apply without the CHN
  `platform_companies` row. Never use for production.

Safety behavior:

- Dry-run performs only `SELECT`/`information_schema` reads.
- Apply refuses if any tenant table already has a non-CHN `tenant_id`.
- Apply refuses without the CHN registry row unless explicitly overridden.
- Apply refuses if an existing `tenant_id` column is `NOT NULL` or not
  `VARCHAR(64)`; those require manual repair.
- Apply checks row-count parity before and after.
- Destructive rollback refuses if non-CHN tenant values or unmanaged indexes
  reference `tenant_id`.

---

## 4. Scratch rehearsal procedure

The rehearsal used an exact read-only copy, not a synthetic schema.

### 4.1 Copy production

```powershell
backend\venv\Scripts\python.exe backend\migrations\phase2_scratch_copy.py `
    --target-database wa_crm_phase2_dryrun
```

The helper refuses to overwrite an existing target without
`--confirm-replace`, refuses the source database name, and requires the target
name to end in `_dryrun`, `_restore_check` or `_rehearsal`. It compares table
names, row counts, columns, indexes, foreign keys and table options.

### 4.2 Create platform tables and seed CHN

On the scratch copy only, run the Phase 1/2 backend once against the scratch
database so `Base.metadata.create_all()` creates the platform tables, then run
the registry seed against the same database:

```powershell
# Set DATABASE_URL to the scratch copy in the process environment, then:
backend\venv\Scripts\python.exe backend\migrations\seed_platform_company_chn.py --apply
```

Do not run this step against production until the Phase 1/2 application deploy
is approved. In production, the normal backend startup creates the platform
tables, and the seed is the same additive script used in Phase 1.

### 4.3 Plan, apply, verify

```powershell
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --plan --database wa_crm_phase2_dryrun
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --apply --database wa_crm_phase2_dryrun
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --verify --database wa_crm_phase2_dryrun
```

### 4.4 Idempotency and rollback rehearsal

```powershell
# Second apply must create nothing and backfill nothing.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --apply --database wa_crm_phase2_dryrun

# Non-destructive rollback, then re-apply.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --rollback --database wa_crm_phase2_dryrun
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --apply --database wa_crm_phase2_dryrun

# Destructive rollback, then re-apply.
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --rollback --drop-columns --confirm-destructive `
    --database wa_crm_phase2_dryrun
backend\venv\Scripts\python.exe backend\migrations\phase2_tenancy.py `
    --apply --database wa_crm_phase2_dryrun
```

### 4.5 CHN smoke test

Point a temporary backend process at the scratch database only, then exercise
the real CRM endpoints. The rehearsal covered:

- `GET /` (health)
- `POST /api/auth/login`
- `GET /api/auth/me`
- `GET /api/leads?page=1&page_size=5`
- `GET /api/users`
- `GET /api/reports/dashboard`
- `GET /api/finance/dashboard/stats`

All returned HTTP 200 with real CHN data. No production database was used.

---

## 5. Production apply procedure (future, gated)

Do not start until approval is recorded.

1. **Freeze and announce the maintenance window.** Stop CRM writes and
   schedulers. Keep the app available read-only only if explicitly approved.
2. **Take a verified backup.**
   - Database dump with routines/triggers/events, UTF-8, consistent snapshot.
   - Uploads archive and SHA-256 manifest (the migration does not move files,
     but the rollback boundary must include them).
   - Record SHA-256 checksums and free disk space.
3. **Restore-test the backup** into a scratch database such as
   `wa_crm_restore_check`, then run the copy-parity check. Do not proceed if
   table or row counts differ.
4. **Record baseline counts** for all 67 tenant tables, plus the per-domain
   totals for leads, customers, quotations, payments and call logs.
5. **Deploy the Phase 1/2 application code only** (requires separate
   deployment approval). Startup `create_all` creates the eight platform tables;
   it does not add `tenant_id` to existing CRM tables. Do **not** deploy Phase 3
   ORM/routers in this step: they select `tenant_id` before the columns exist.
   If the artifact contains Phase 3 code, keep it disabled or use a Phase 2-only
   build.
6. **Seed CHN** with
   `backend/migrations/seed_platform_company_chn.py --apply`.
7. **Run the read-only plan**:
   `phase2_tenancy.py --plan`. Confirm:
   - 67 tenant targets and zero missing/unexpected tables;
   - CHN registry READY;
   - 67 columns, 67 tenant indexes, 46 composite indexes and the expected
     backfill row count.
8. **Apply:**
   `phase2_tenancy.py --apply`.
9. **Verify immediately:**
   `phase2_tenancy.py --verify`. Require zero NULL tenants, zero parent/child
   mismatches, all indexes present and zero row-count drift.
10. **Smoke the CHN CRM** with a real admin login: `/api/auth/me`, leads,
    customers, quotations/proformas, payments, follow-ups, reports, finance and
    support workflows.
11. **Record the result** (migration key, timestamps, counts, operator, backup
    checksum) and only then resume writes.

### Important transitional behavior

The current application code does not yet write `tenant_id` on new rows. After
Phase 2, a row created by the legacy single-tenant code (for example an audit
log written during the smoke test) can have `tenant_id IS NULL`. This is why:

- Phase 2 verification must run during the write-paused window, immediately
  after apply.
- Phase 3 must add tenant-aware writes and authorization before a second tenant
  is onboarded.
- Re-running `--apply` is safe and repairs new CHN NULL rows by backfilling
  `tnt_chn`; the foreign-tenant guard prevents it from touching another
  tenant's data.

Do not tighten `tenant_id` to `NOT NULL` until Phase 3 code sets it on every
insert and the constraint-tightening gate is approved.

### Phase 3 behavior after this runbook (local implementation)

- Authenticated CRM requests and scoped background jobs automatically filter and
  stamp tenant rows. Legacy `NULL` rows are visible only to `tnt_chn`.
- Public inbound integrations (Meta, WhatsApp, WhatsApp Ads/coexistence, IVR,
  Website, WAHRMS Channel Partner, DooCTI) write as `tnt_chn` until Phase 6 adds
  per-tenant credentials. Public DooCTI lead/contact/recording/reconciliation,
  config and call-control feeds, the `/crm/call` webphone proxy, and Meta/IVR
  status feeds are also legacy-bound. Integration Hub and Channel Partner admin
  routes return `403` for non-legacy tenants.
- Recordings and the four non-recording upload categories are served only
  through signed `/api/...` URLs. `/uploads/*` fails closed with `404`. The
  storage resolver defaults to the legacy tree; `TENANT_STORAGE_WRITE` and
  `TENANT_STORAGE_DUAL_READ` stay legacy/false until the upload copy is verified.
- Finance reference IDs (customer, invoice, handoff, lead, payment, refund) are
  re-checked inside the request tenant; a foreign ID is rejected and same-tenant
  flows are unchanged. IVR initiate/manual call endpoints return `404` for a
  foreign lead. Lead mutation routes (WON, convert-to-support, won-amount,
  support-assign, support-status) reject foreign lead IDs. Support
  POC/interaction/leave records and finance/support
  handoff mutations are tenant-scoped. Activity and field-visit writes reject
  foreign lead/customer/employee IDs, and employee-monitoring foreign employee
  IDs return `404`. The raw-SQL admin purge is explicitly scoped, and the
  activity department snapshot is tenant-filtered.
- The reverse proxy must proxy `/api` to FastAPI and must **not** serve
  `/uploads` from disk. That proxy change and the Phase 3 deploy require
  separate approval.
- The every-router audit is complete: the FastAPI included-router tree exposes
  **172 dynamic routes**. Every authenticated route is covered by the IDOR
  suite or automatic ORM scoping plus an existing visibility suite. The
  intentional exceptions are Channel Partner and Integration Hub admin routes
  (router-level `403` for non-legacy tenants), public Proforma/WA Quote routes
  (legacy-tenant-bound), and the import-revoke foreign-key check (deliberately
  global for referential integrity). The matrix also covers authenticated IVR
  call detail/update/disconnect/AI-summary/recording routes, lead
  assign/retry-sync, proforma-payment GET/POST, waquote lead-context and
  document/download/generate routes, WhatsApp `by-lead`, employee DELETE, user
  toggle-status/reassign-reports, notification DELETE, delete-request reject,
  import-batch revoke, WhatsApp Ad detail/resolve, Meta page management and
  Integration Hub mutations.
- Phase 3 remains open until per-tenant integration credentials,
  tenant-scoped unique constraints and the tenant upload storage migration are
  complete. The current local matrix is
  `backend.tests.test_phase3_tenant_isolation`: **45 tests, OK**, plus finance
  (67), call/IVR (182), activity/department/import (65), support/activity
  (72), workflow/handoff (64), field-visit/employee-monitoring (16) and
  storage/upload (57) regression batches.
  The upload resolver, dry-run tooling and approval gates are in
  `docs/TENANT_UPLOAD_MIGRATION_PLAN.md`; no production file has been moved.

### Phase 3 deployment order (future, gated)

Phase 3 code must never run against a Phase 2-less schema. The only safe order is:

1. Complete Phase 2 apply and `--verify` on the write-paused production window.
2. Confirm zero NULL tenants, zero parent/child mismatches, all 113 indexes, and
   zero row-count drift.
3. Deploy the Phase 3 backend in a separate approved change. Keep the global
   `TENANT_ENFORCEMENT` flag at its default until that deploy is smoke-tested;
   authenticated requests and scoped jobs still enforce tenant filtering through
   the per-session override. Keep `TENANT_STORAGE_WRITE=legacy` and
   `TENANT_STORAGE_DUAL_READ=false`; the upload-tree copy/cutover is a separate
   approved change.
4. Apply the reverse-proxy change in the same approved window: proxy `/api` to
   FastAPI and return `404` for direct `/uploads/*`.
5. Smoke CHN again: login, `auth/me`, leads, finance invoice/PDF, signed media,
   IVR call log, reports and one background job.
6. Do not onboard a second tenant until Phase 6 supplies per-tenant integration
   credentials and the remaining global unique constraints and upload-tree
   migration are approved.

---

## 6. Rollback

| Level | Command | Effect |
|---|---|---|
| Non-destructive | `--rollback` | Drops the 113 Phase 2 indexes and removes the migration key. Columns and data stay; the legacy app keeps working. |
| Destructive | `--rollback --drop-columns --confirm-destructive` | Also drops the 67 nullable columns. Refused if any non-CHN tenant value or unmanaged index exists. Row counts must remain unchanged. |
| Full restore | Restore the verified dump + uploads archive | Use if schema/data integrity is in doubt or destructive rollback is refused. |

After an index-only rollback, a re-apply recreates all indexes without touching
data. After a destructive rollback, a re-apply re-adds all columns, indexes and
the CHN backfill.

---

## 7. Rehearsal evidence (2026-11-26)

Environment: MySQL 8.0.46, exact copy of `wa_crm`, temporary scratch database
`wa_crm_phase2_dryrun`. No production writes.

### Copy parity

- Source: 69 tables, 7,556 tenant rows.
- Scratch: table names, row counts, 1,251 column metadata rows, 547 index
  metadata rows, foreign keys and table options all matched.
- The only raw `SHOW CREATE TABLE` difference was MySQL's redundant
  `CHARACTER SET utf8mb4` annotation after restore; column charset/collation
  metadata was identical.

### Migration

- Plan: 67 tenant tables, 67 columns, 67 plain indexes, 46 composite indexes,
  7,556 rows to backfill; CHN registry READY.
- Apply: 67 columns, 67 plain indexes, 46 composite indexes, 7,556 rows
  backfilled; row parity `7,556 -> 7,556`.
- Verify: 67 tables, 7,556 rows, **0 NULL tenant ids, 0 parent/child
  mismatches**, migration key present.
- Independent SQL check: all 67 `tenant_id` columns nullable `VARCHAR(64)`,
  only `tnt_chn` values, all 113 Phase 2 indexes present, source and scratch
  row counts identical.
- Second apply: `columns_added=0`, `simple_indexes=0`,
  `composite_indexes=0`, `rows_backfilled=0`, `already_applied=True`.
- Index-only rollback: 113 indexes dropped, columns/data retained, row parity
  `7,556 -> 7,556`; re-apply recreated 67 + 46 indexes with no column change.
- Destructive rollback: 113 indexes and 67 columns dropped; the original
  69-table schema metadata and 7,598 total rows (including global tables)
  matched production again. Re-apply restored 67 columns, 113 indexes and the
  7,556-row backfill; verify passed.
- CHN smoke: login, `/api/auth/me`, leads, users, reports dashboard and finance
  dashboard returned HTTP 200. The smoke created one audit row with NULL
  `tenant_id`, as expected from legacy writes; the next `--apply` backfilled
  it and `--verify` returned 0 NULLs again.

### Automated tests and final verification (2026-11-26, after the last rehearsal re-apply)

- `backend.tests.test_phase2_tenancy_migration`: **14 tests, OK**.
- `backend.tests.test_superadmin_phase1`: **24 tests, OK** after the Phase 2
  model changes.
- CRM regression batch: **56 tests, 54 passed**. The only two failures are the
  pre-existing `test_billing_visibility` assertions `53925.0 != 0.0` and
  `73925.0 not found in [20000.0]`, identical to the clean-HEAD baseline and
  unrelated to Phase 2.
- Read-only production check: **69 tables, 0 `tenant_id` columns, 0
  `platform_*` tables, no Phase 2 migration key**. The tenant-owned row total
  was 7,572 versus 7,556 when the rehearsal snapshot was taken, reflecting
  normal live CRM activity, not any migration write.

No Git operation, deployment, DNS change, or production database change was
performed.

---

## 8. Production approval checklist

- [ ] Named approver and rollback owner recorded.
- [ ] Maintenance window announced; writes and schedulers paused.
- [ ] Verified backup checksum recorded.
- [ ] Restore test passed with parity.
- [ ] Baseline counts recorded for all 67 tenant tables.
- [ ] Phase 1/2 deployment approval recorded separately.
- [ ] CHN registry seeded.
- [ ] `--plan` shows 67 targets, 0 missing/unexpected, CHN registry READY.
- [ ] `--apply` row parity passed.
- [ ] `--verify` shows 0 NULL tenants and 0 mismatches.
- [ ] CHN smoke passed.
- [ ] Result and backup checksum archived.
- [ ] Writes resumed only after sign-off.

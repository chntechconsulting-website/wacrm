# WA!CRM SaaS Migration & Rollback Plan

**Status:** Phases 1–4 are implemented and tested locally (Phase 4 scope: company onboarding, plans, subscriptions, module entitlements and quota enforcement); nothing is deployed. Phase 2 scripts are rehearsed on an exact scratch copy, but a production Phase 2 apply is **not started** and requires explicit approval, a verified production backup, a restore test, and a maintenance window. Phase 3/4 backend code must not be deployed before Phase 2 because it queries `tenant_id` columns that production does not have yet.

**Scope:** Introduce a multi-tenant SaaS platform without duplicating the CRM application or database, and add a separate Super Admin portal at `admin.wapluscrm.in`. The existing CHN CRM at `wapluscrm.in` must keep working unchanged.

> This document is a plan and an inventory. No production data, DNS, Nginx, or database change has been applied as part of this document.

---

## 1. Current Architecture Inventory

### 1.1 Backend

| Area | Current implementation |
|---|---|
| Framework | FastAPI (`backend/main.py`), all CRM routes under `/api` (`settings.API_V1_STR`) |
| Database | MySQL via SQLAlchemy 2.x + PyMySQL; `Base.metadata.create_all()` on startup; additive `ALTER TABLE` statements in `main.py` |
| Authentication | Single `users` table, bcrypt passwords, HS256 JWT signed with one `SECRET_KEY`, token stored by the browser as `crm_token` in `localStorage` |
| Authorization | Role strings on `users`/`employees` plus database-driven `roles` / `role_permissions`; `require_roles`, `require_permission`, hierarchy helpers |
| Files | `settings.UPLOAD_DIR = "uploads"` mounted publicly at `/uploads`; payment proofs under `backend/uploads/finance_payment_proofs`; production also stores call recordings and attachments |
| Background work | In-process asyncio schedulers launched from `startup_db_client()`: lead auto-assignment (60s), WhatsApp ad attribution resolver (300s), follow-up reminders (60s), trial reminders (900s), DooCTI recording sync (20s), stale-call reconciler (60s), CDR reconciliation (1800s), Channel Partner sync (`WAHRMS_..._POLL_INTERVAL_SECONDS`), plus `BackgroundTasks` used by channel-partner routes |
| Integrations | Meta Lead Ads, WhatsApp Cloud API, WhatsApp ad leads, WhatsApp coexistence, DooCTI IVR/CDR, Channel Partner (WA HRMS), website lead API, proforma/waquote external APIs |
| Mobile | Flutter client at `mobile/`, uses the same `/api` auth and endpoints |
| CORS | Currently `allow_origins=["*"]`, `allow_origin_regex=".*"`, `allow_credentials=False` |
| Secrets | Environment variables (`backend/.env`), Fernet encryption helpers already exist for Meta tokens and Channel Partner secrets |

### 1.2 Frontend

- Single Vite + React 19 SPA (`frontend/index.html` → `src/main.jsx` → `App.jsx`), React Router BrowserRouter.
- Company CRM auth context stores `crm_token` / `crm_user` in `localStorage`.
- Existing shared Axios client (`src/services/api.js`) attaches the CRM token and redirects to `/login` on 401.
- CRM has a route `/admin` (`AdminPanelPage`) which belongs to the **company** Admin, not the SaaS Super Admin. It must not be confused with the new portal.
- No multi-page build today; the production build is a single `index.html`.

### 1.3 Nginx

- `nginx/nginx.conf` and `nginx/crm_vhost.conf` serve the CRM SPA with `try_files $uri $uri/ /index.html`, proxy `/api`, `/uploads`, `/ws`, `/webhooks`, and `/doocti` to `127.0.0.1:8000`.
- No `admin.*` server block exists.

### 1.4 Database tables (69 at Phase 2 rehearsal)

Production currently has **no tenant/company registry**, no `tenant_id` columns and no `platform_*` tables. The only company-like values are:

- `quotations.company_id` — document issuer brand (`wahrms` / `chn-tech`), **not** a tenant key.
- `quotations.wahrms_bundles` — product catalog (global reference).
- `channel_partner_*.organization_id` — WA HRMS organization identifier, **not** a tenant key.

#### Tenant-owned tables (must receive `tenant_id`)

| Domain | Tables |
|---|---|
| Identity | `users`, `employees`, `roles`, `role_permissions`, `teams`, `employee_office_sim` |
| Leads & sales | `leads`, `lead_enquiries`, `lead_assignments`, `lead_status_history`, `auto_assign_configs`, `lead_activities`, `excel_import_batches`, `sales_targets`, `trial_reminder_deliveries` |
| Customers & support | `customers`, `customer_pocs`, `followups`, `brochure_enquiries`, `support_interactions`, `employee_leaves`, `support_coverage_assignments`, `support_client_assignments` |
| Communication | `call_logs`, `conversations`, `messages`, `notifications` |
| Documents & finance | `quotations`, `payments`, `customer_subscriptions`, `subscription_history`, `refund_requests`, `proforma_payment_events`, `finance_handoffs`, `support_handoffs`, `workflow_timeline_events` |
| Integrations | `integration_configs`, `integration_logs`, `meta_connections`, `meta_import_jobs`, `meta_lead_events`, `meta_lead_forms`, `meta_pages`, `whatsapp_ad_attributions`, `whatsapp_webhook_events`, `whatsapp_coexistence_connections`, `whatsapp_coexistence_events`, `whatsapp_smb_contacts` |
| Channel partner | `channel_partners`, `channel_partner_logins`, `channel_partner_applications`, `channel_partner_leads`, `channel_partner_client_attributions`, `channel_partner_coupons`, `channel_partner_commissions`, `channel_partner_payouts`, `channel_partner_integration`, `channel_partner_sync_runs`, `channel_partner_sync_checkpoints`, `channel_partner_webhook_events`, `channel_partner_webhook_rejections` |
| Monitoring & audit | `employee_activity_logs`, `employee_presence`, `field_visits`, `monitoring_settings`, `deletion_requests`, `audit_logs` |

The four `meta_*` tables exist in the live schema but are not SQLAlchemy models;
the Phase 2 migration discovers and migrates them through schema introspection.

#### Global reference tables (no `tenant_id`)

- `wahrms_bundles` — product catalog.
- `wacrm_schema_migrations` — migration ledger.

#### Platform-owned tables (new, never exposed through CRM APIs)

- `platform_companies` — tenant registry and company profile (Phase 1 foundation).
- `superadmins`, `superadmin_sessions`, `superadmin_login_attempts`, `superadmin_password_resets`, `superadmin_audit_logs`.
- Phase 2 adds the `platform_plans` and `platform_subscriptions` base tables with
  nullable money fields and **no seeded prices, trials or subscriptions**.
- Phase 4 adds `platform_modules` and `platform_company_modules`, plus nullable
  `max_users` / `max_leads` / `max_storage_gb` quotas on `platform_plans`.
- Planned Phase 5–6: `platform_subscription_history`, `platform_invoices`, `platform_payments`, `platform_notifications`, `platform_notification_deliveries`, `platform_support_requests`, `platform_settings`.

### 1.5 Critical gap analysis

1. **No tenant identity** in any CRM table, JWT, file path, or background job.
2. **Global unique constraints** conflict with multi-tenancy: `users.username`, `employees.username`, `employees.email`, lead/customer phone dedupe, and `integration_configs.integration_type` are currently global.
3. **Files are public** under `/uploads`; there is no ownership check on download.
4. **Jobs scan global tables**; they will process every tenant's rows unless scoped.
5. **Integrations are singleton rows** (`integration_configs.integration_type` unique) and env vars are process-wide.
6. **Audit logs** have no tenant column and are editable by anyone with DB access (no append-only control).
7. **CORS/secrets**: wildcard CORS and shared `SECRET_KEY`; the Super Admin portal needs a separate token namespace and stricter browser policy.
8. **Company login branding** is static WA!CRM.
9. **Mobile APIs** have no tenant context beyond the user token.

---

## 2. Target Architecture

### 2.1 Tenancy model

**Shared database, shared schema, `tenant_id` discriminator, platform tables separate.**

- One CRM application and one database. No per-tenant database and no second CRM app.
- Every tenant-owned table receives a nullable `tenant_id VARCHAR(64)` that matches `platform_companies.tenant_id` (`String(64), unique`). The internal numeric `platform_companies.id` remains a separate primary key. Phase 2 keeps the column nullable until Phase 3 writes every new row with a tenant.
- Platform tables live in the same schema but are never reachable from CRM routers.
- Global reference tables stay shared.
- Optional later migration to schema-per-tenant is not required and is out of scope.

### 2.2 Tenant context rules

1. Tenant identity is resolved **server-side** on every request:
   - Company user: from the validated JWT (`tenant_id` claim) and confirmed against `users.tenant_id` / `employees.tenant_id`.
   - Super Admin: platform context only; optional support-access context is a separate, explicit, audited grant.
2. A `tenant_id` supplied in a query string, body, header, or path is **ignored** for authorization. It may only be used as a Super Admin filter.
3. A reusable dependency (`get_tenant_context`) and a query helper (`tenant_query(model, tenant)`) must be used by all CRM routers.
4. The JWT includes `tenant_id`, `user_id`, `role`, and a `tenant_version`/`session_version` for revocation. Changing a user's company invalidates the token.
5. Cross-tenant access returns **404** (not 403) for tenant-owned resources to avoid existence leaks.

### 2.3 Auth separation

- Separate `superadmins` table, password hashes, lockout counters, sessions and reset tokens.
- Separate signing key (`SUPERADMIN_SECRET_KEY`) and `token_type="superadmin_access"` claim.
- CRM `get_current_user` rejects Super Admin tokens; Super Admin dependency rejects CRM tokens.
- Separate browser storage keys: CRM `crm_token`; Super Admin `sa_token` in `sessionStorage`.
- No public Super Admin registration. Bootstrap only through a CLI using environment variables and a generated one-time password.
- Company Admin is never auto-promoted.

### 2.4 Files and recordings

1. New writes go to `uploads/tenants/{tenant_id}/{category}/{...}`. The
   canonical `/uploads/<category>/<owner>/<file>` URL stays unchanged; only the
   physical path moves. See `docs/TENANT_UPLOAD_MIGRATION_PLAN.md`.
2. Replace the public `/uploads` static mount with tenant-authorized download routes (or a signed-URL service). Public assets such as the platform logo stay in a global folder.
3. Migration copies existing files into `uploads/tenants/tnt_chn/...`, records a checksummed JSONL mapping, verifies SHA-256 checksums, and only then removes old paths after a separate purge approval.
4. Call recordings, payment proofs, quotations, imports, and exports all pass through the same ownership check.
5. Nginx must not serve tenant files directly without an auth subrequest; Phase 3 decides between FastAPI streaming and `X-Accel-Redirect` with `auth_request`.

### 2.5 Background jobs

- Each scheduler iterates active tenants or queries with an explicit tenant filter.
- Long jobs record a per-tenant checkpoint and are idempotent.
- Job logs include `tenant_id`.
- A global scheduler must never load another tenant's rows into memory.
- Per-tenant integration credentials are resolved inside the tenant loop, never from process-wide singleton config.

### 2.6 Exports, reports, mobile

- Export/report queries always include `tenant_id`; generated files are tenant-prefixed and access-controlled.
- Mobile login returns the tenant branding and the same tenant-scoped token. Existing mobile endpoints keep their paths.
- The Flutter app must not be able to select a tenant by request parameter.

### 2.7 Company registry (Phase 1 foundation)

`platform_companies` stores the tenant profile and lifecycle status. In Phase 1 it is read-only in the Super Admin UI (list/detail) and is **not yet linked** to CRM tables. The existing CHN company is registered by an additive seed script:

```
backend/migrations/seed_platform_company_chn.py
```

Rollback is a single `DELETE FROM platform_companies WHERE tenant_id = 'tnt_chn';`.

---

## 3. Migration Sequence for the Existing CHN Tenant

### 3.1 Pre-flight (no writes)

1. Freeze deployments and announce a maintenance window.
2. Record baseline counts and checksums:
   - `SELECT COUNT(*)` for every tenant-owned table.
   - Per-tenant totals for leads, customers, quotations, payments, call logs.
   - `SHOW CREATE TABLE` for all tables.
   - SHA-256 manifest of the uploads tree.
3. Verify disk space for DB dump + uploads copy + 30% headroom.
4. Confirm the application version and config snapshot (`.env` keys, not values, in the report).

### 3.2 Backup (mandatory, verified)

```bash
# Database (structure + data, routines/triggers)
mysqldump --single-transaction --routines --triggers --events \
  --default-character-set=utf8mb4 -u <user> -p <db> > wa_crm_pre_saas_YYYYMMDD.sql

# Files
tar -czf uploads_pre_saas_YYYYMMDD.tar.gz uploads/

# Verify
sha256sum wa_crm_pre_saas_YYYYMMDD.sql uploads_pre_saas_YYYYMMDD.tar.gz
mysql -u <user> -p -e "CREATE DATABASE wa_crm_restore_check;"
mysql -u <user> -p wa_crm_restore_check < wa_crm_pre_saas_YYYYMMDD.sql
# Compare table counts against the baseline.
```

A backup is not accepted until a restore into a scratch database succeeds and row counts match.

### 3.3 Additive schema (reversible)

1. Create the eight platform tables (`create_all` or explicit DDL), including the Phase 2 `platform_plans` and `platform_subscriptions` base tables.
2. Seed `platform_companies` with CHN only. Do **not** seed plans, prices, trials or subscriptions; those are entered through the Phase 4 Super Admin APIs from approved commercial terms. No pricing or subscription seed data is created by the application.
3. Add nullable `tenant_id VARCHAR(64)` columns to all 67 tenant-owned tables.
4. Add indexes: `(tenant_id)`, and composite indexes for hot paths (`leads(tenant_id, status)`, `leads(tenant_id, assigned_to)`, `call_logs(tenant_id, created_at)`, `followups(tenant_id, followup_date)`, etc.).
5. Do **not** add `NOT NULL` or swap unique constraints yet.

### 3.4 Backfill

1. Insert the CHN tenant row and obtain its numeric `id` and public `tenant_uid`.
2. Backfill in dependency order:
   `users` → `employees` → `roles`/`role_permissions` → `teams` → `leads` → `lead_*` → `customers`/`customer_pocs` → `followups` → `quotations`/`payments`/finance → communication → integrations → channel partner → monitoring/audit.
3. Every child row derives `tenant_id` from its parent (e.g. `lead_assignments.tenant_id = leads.tenant_id`), not from a guess.
4. Validate: zero rows with `tenant_id IS NULL` in every table.
5. Reconcile parent/child mismatches to zero.

### 3.5 Constraint tightening (after code is tenant-aware)

1. Add `NOT NULL` to `tenant_id`.
2. Replace global uniques with composite uniques:
   - `users(username, tenant_id)`, `employees(username, tenant_id)`, `employees(email, tenant_id)`.
   - `integration_configs(integration_type, tenant_id)`.
   - Lead/customer dedupe indexes prefixed by `tenant_id`.
3. Add foreign keys only where the ORM and MySQL settings support them; otherwise enforce in services and tests.
4. Keep the CHN `tenant_id` value stable forever (printed and stored in the deployment record).

### 3.6 Application rollout

1. Deploy backend with tenant enforcement **on** but a feature flag allowing the legacy single tenant only for CHN.
2. Deploy the CRM frontend unchanged; tenant branding is resolved from `/auth/me`.
3. Run smoke tests (Section 5) before removing the flag.
4. Keep the old application image available for rollback.

### 3.7 Rollback

| Stage | Rollback |
|---|---|
| Before `NOT NULL` / unique swaps | Stop app, drop new columns/tables or restore DB dump; code revert. Low risk. |
| After constraint tightening | Restore the verified SQL dump and uploads archive; redeploy the previous image. Any writes after the dump are lost, so the maintenance window must cover the whole cutover. |
| After tenant-aware writes begin | Restore dump + uploads, or run a reverse mapping only if new tenants were not yet onboarded. Do not attempt partial reverse migration under load. |

**Point of no return:** first write by a second tenant. Before that, CHN-only data can be restored cleanly.

### 3.8 Production guardrails

- No production migration without a named approver, backup checksum, restore test, and rollback owner.
- Run during a maintenance window with writes paused.
- Keep the DB user least-privileged; migration DDL uses a separate privileged account.
- Never log secrets, tokens, or full connection strings.

---

## 4. Phased Delivery Plan and Gates

| Phase | Scope | Gate (must pass before next phase) |
|---|---|---|
| **1** | Architecture audit, migration plan, admin subdomain entry, Super Admin auth/session/reset/2FA, dashboard shell, company registry foundation, audit log, system health | Tests: CRM admin rejected by `/api/superadmin/*`; token separation both ways; login/lockout/reset; dashboard real values; frontend build; no CRM regression. **Implemented locally; awaiting approval.** |
| **2** | Tenant schema, `tenant_id` backfill, CHN migration, platform plans/subscriptions base tables | Restore-tested production backup; zero NULL tenants; row-count parity; CHN smoke test; rollback rehearsal. **Scripts implemented and rehearsed on an exact scratch copy (14 tests OK, 113 indexes, 7,556 rows backfilled, 0 NULLs, smoke passed); production apply awaits approval.** |
| **3** | Backend tenant isolation all routers, file/recording authorization, tenant-aware jobs, exports/reports, mobile | Automated cross-tenant IDOR suite for every router; file access matrix; job isolation tests. **Implemented locally: 45 union-scope tests, 6 file-access tests, 20 recording tests, tenant-aware jobs, exports, public DooCTI/Meta/IVR binding and legacy integration isolation. A 172-route dynamic inventory was audited; every authenticated surface is covered by the suite or a router-level guard, and public integration surfaces are legacy-bound. The upload resolver and dry-run migration tooling default to the legacy tree. Not complete: the approved upload-tree copy/cutover and production deployment remain.** |
| **4** | Companies CRUD/onboarding, plans, subscriptions, module access | Create company → invite admin → login → module gates; plan-limit enforcement tests. |
| **5** | Users, billing, usage monitoring, branding/domains | Limit enforcement, invoice/payment separation from CRM Finance, usage accuracy. |
| **6** | Integrations, notifications, support access, audit log UI, system health, settings | Per-tenant credential isolation; support-access expiry/audit; notification targeting. |
| **7** | Security testing, full regression, deployment readiness | OWASP-style checks, IDOR matrix, load test, backup/restore drill, sign-off report. |

**Rules:** Do not mark a phase complete without implementation and executed tests. Do not commit, push, deploy, or change DNS/Nginx without explicit user approval.

---

## 5. Regression Test Matrix (CHN preservation)

| # | Test | Expected |
|---|---|---|
| 1 | `admin.wapluscrm.in` opens Super Admin login | Login page, no CRM sidebar/routes |
| 2 | `wapluscrm.in` opens CRM login | Unchanged CRM |
| 3 | Company Admin calls `/api/superadmin/*` | `401/403`, no data |
| 4 | Super Admin token calls `/api/auth/me` | `401` |
| 5 | Existing employee logins | Same credentials work |
| 6 | Sales / Support / Finance workflows | Existing suites pass |
| 7 | Quotations / proformas / invoices / payments | Existing suites + document download |
| 8 | Channel Partner / Meta Ads / Website lead ingestion | Webhook and sync tests |
| 9 | IVR / call recordings | Recording link + playback authorization |
| 10 | Flutter login and core APIs | Login, leads, calls, recordings |
| 11 | Subscription limits / disabled modules | Server-side `403`/`402` before data access |
| 12 | Tenant A cannot read/write Tenant B | IDOR matrix passes |
| 13 | Audit logs | Platform actions recorded, secrets absent |
| 14 | Domain SSL and SPA refresh | `curl -I` and deep-link refresh |

---

## 6. Security Controls

- Separate Super Admin identity, key, token type, storage keys, and audit trail.
- bcrypt password hashing; minimum 12-character policy with complexity; forced change after bootstrap/reset.
- Session table with expiry, revocation, IP/user-agent, last seen; logout-all.
- Failed-login lockout (default 5 attempts / 15 minutes), generic error messages.
- Password reset: single-use SHA-256 hashed token, 30-minute expiry, all sessions revoked, generic response.
- Optional TOTP 2FA with encrypted secret at rest and one-time setup display.
- Every `/api/superadmin/*` request resolves the Super Admin from the token; no role header/body trust.
- Explicit CORS allowlist for `wapluscrm.in`, `admin.wapluscrm.in`, localhost dev ports; no credentialed wildcard.
- No secrets in frontend bundles, API responses, logs, or audit details.
- Audit logs are append-only in the application; DB-level grants should deny UPDATE/DELETE to the app user in Phase 7.
- Rate limiting for login/reset endpoints at the Nginx or application layer (Phase 3/7).
- Support access is explicit, time-limited, reason-required, visible, and audited (Phase 6).

---

## 7. Open Decisions / Risks

1. **`tenant_id` type (decided in Phase 2):** opaque `VARCHAR(64)` matching `platform_companies.tenant_id`, with the numeric `platform_companies.id` kept as the internal primary key. No foreign key is added in Phase 2.
2. **Role/permission rows:** global templates vs per-tenant copies. Current tables are editable, so per-tenant copies are safer; they must be seeded on onboarding.
3. **Public uploads:** removing the static mount may affect external consumers (Meta media fetch, WhatsApp media). Audit consumers before Phase 3.
4. **Process-wide integration env vars:** must become per-tenant DB settings; migration order matters.
5. **In-process schedulers:** running multiple Uvicorn workers would duplicate jobs. Use a single scheduler owner or a DB lock before scaling out.
6. **CORS tightening:** mobile and server-to-server integrations are unaffected, but any unlisted browser origin will break. Capture the production origin list first.
7. **Password reset email:** SMTP is not configured in the repository. Phase 1 supports SMTP environment variables and **never logs or returns the reset link** when delivery is unavailable; operators recover access with `backend/scripts/bootstrap_superadmin.py --reset-password`. Production must configure SMTP before go-live.
8. **Audit immutability:** application-level only until DB grants/triggers are added.
9. **CHN migration window:** required even for additive columns because backfill and unique-index swaps touch every row.

---

## 8. Phase 1 Implementation Record (local only)

### Backend

- `backend/models/platform.py` — Super Admin identity, sessions, login attempts, password resets, audit log, company registry.
- `backend/services/superadmin_auth.py` — token/session/lockout/reset/2FA logic.
- `backend/services/superadmin_audit.py` — append-only platform audit helper.
- `backend/utils/totp.py` — RFC 6238 TOTP.
- `backend/routers/superadmin/` — auth, dashboard, companies, audit, health APIs.
- `backend/scripts/bootstrap_superadmin.py` — secure first-account bootstrap / password reset / 2FA reset.
- `backend/migrations/seed_platform_company_chn.py` — additive CHN registry seed.

### Frontend

- `frontend/admin.html` — separate Super Admin entry (noindex, separate root).
- `frontend/src/superadmin/**` — dedicated auth context/API client, host guard,
  login/2FA/forgot/reset/forced-change screens, protected layout with the exact
  15-item sidebar, dashboard, companies (search/filter/detail), audit logs
  (filters/expandable details), system health (auto-refresh), security page
  (2FA, sessions, login history), and honest phase placeholders.
- `frontend/vite.config.js` — multi-page build plus dev `/superadmin` rewrite.

### Deployment artifacts

- `nginx/admin_vhost.conf` — example `admin.wapluscrm.in` server block that
  serves only `admin.html` and proxies only `/api/superadmin/` (not applied).
- `docs/SUPERADMIN_DEPLOYMENT.md` — DNS, TLS, env, bootstrap, verification and
  rollback steps.
- `backend/.env.example` — Super Admin, SMTP, CORS and portal URL settings.

### Verification (local, temporary SQLite database)

- `backend.tests.test_superadmin_phase1`: **24 tests, OK**.
- Frontend production build: `dist/index.html` and `dist/admin.html` both emitted.
- CRM regression batch: 56 tests, 54 passed; the two `test_billing_visibility`
  failures reproduce unchanged from clean `git archive HEAD` and pre-date Phase 1.
- Live smoke on a disposable SQLite database: bootstrap, sign-in, dashboard,
  companies list/detail, audit-log expand, system health, session list and login
  history all served real DB values; CHN registry seed applied and rendered.
- Full 2FA lifecycle exercised in a browser (setup, enable, challenge-only login,
  verify, disable).
- Isolation checks: Super Admin token rejected by `/api/auth/me` and `/api/users`
  (401); CRM tokens rejected by `/api/superadmin/*` (automated tests).
- Forgot-password returns an identical generic message for known and unknown
  logins, stores only a 64-character token hash, and logs no reset token or link.
- Smoke backend, Vite server and temporary database were stopped/removed.

No Git operation, deployment, DNS change, or production database change was performed.

---

## 9. Phase 2 Implementation Record (local rehearsal only)

**Status:** scripts implemented and rehearsed against exact copy `wa_crm_phase2_dryrun`. Production is untouched and still has 69 tables, no `tenant_id` columns and no `platform_*` tables.

### Files

- `backend/migrations/phase2_tenancy.py` — read-only `--plan`, idempotent `--apply`, `--verify`, index-only and guarded destructive `--rollback`; records `2026_phase2_tenancy_v1` in `wacrm_schema_migrations`.
- `backend/migrations/phase2_scratch_copy.py` — guarded read-only MySQL dump/restore with exact table, column, index, foreign-key and table-option parity checks.
- `backend/models/platform.py` — `PlatformPlan` and `PlatformSubscription` base tables, nullable money fields, no seed data.
- `backend/models/__init__.py` — model registration for startup `create_all`.
- `backend/tests/test_phase2_tenancy_migration.py` — 14 isolated SQLite tests.
- `docs/PHASE2_TENANCY_RUNBOOK.md` — inventory, commands, rehearsal evidence, production procedure, rollback and approval checklist.

### Rehearsal evidence

- Exact copy created from production `wa_crm` (MySQL 8.0.46): 69 tables, 7,556 tenant rows, parity on tables, rows, 1,251 column metadata rows, 547 index metadata rows, foreign keys and table options.
- Plan: 67 tenant tables, 67 columns, 67 plain indexes, 46 composite indexes, 7,556 rows to backfill, CHN registry READY.
- Apply: 67 columns, 67 plain indexes, 46 composite indexes, 7,556 rows backfilled; parity `7,556 -> 7,556`.
- Verify: 0 NULL tenants, 0 parent/child mismatches, migration key present.
- Re-apply: no schema or data change, `already_applied=True`.
- Index-only rollback removed 113 indexes with data intact; destructive rollback removed 113 indexes and 67 columns and restored the original 69-table metadata; re-apply fully restored Phase 2.
- CHN smoke through the real FastAPI app: `/`, login, `/api/auth/me`, leads, users, reports dashboard and finance dashboard all HTTP 200 with real data.
- Legacy writes produced one NULL `audit_logs` row; the next `--apply` backfilled it and `--verify` returned 0 NULLs, confirming the documented repair path for the Phase 2→3 window.

### Automated tests

- `backend.tests.test_phase2_tenancy_migration`: **14 tests, OK**.
- `backend.tests.test_superadmin_phase1`: **24 tests, OK** after the Phase 2 model changes.
- CRM regression batch rerun: **56 tests, 54 passed**. The only failures remain
  `test_billing_visibility` `53925.0 != 0.0` and
  `73925.0 not found in [20000.0]`, identical to the clean-HEAD baseline.
- Read-only production check after the rehearsal: 69 tables, 0 `tenant_id`
  columns, 0 `platform_*` tables, no Phase 2 migration key. The tenant-owned row
  total was 7,572 versus 7,556 at snapshot time, reflecting normal live CRM
  activity rather than migration writes.

No production backup, migration, deployment, DNS/Nginx change, or Git operation was performed for Phase 2. A production apply requires the approval checklist in `docs/PHASE2_TENANCY_RUNBOOK.md`.

---

## 10. Phase 3 Implementation Record (local only)

**Status:** implemented and tested locally against isolated SQLite databases and
the local demo. **Not complete and not deployed.** Production still has no
`tenant_id` columns, so this code must not be deployed before Phase 2 is applied.

### Implemented

- `TenantMixin` on 63 mapped tenant models; `tenant_id` is stamped on ORM
  inserts and cross-tenant writes raise `TenantIsolationError`.
- Session-scoped tenant context (`backend/services/tenant_context.py`) and
  automatic ORM read/write scoping (`backend/services/tenant_scoping.py`).
  Legacy `NULL` rows are visible only to CHN via
  `coalesce(tenant_id, 'tnt_chn')`.
- CRM JWTs carry `tenant_id`; token/user tenant mismatches are rejected and old
  tokens resolve the tenant from the user row.
- Tenant-aware background work: follow-up reminders, trial reminders,
  auto-assignment, WhatsApp Ads attribution resolution, stale-call reconciler,
  CDR reconciliation, recent and deep recording sweeps, Channel Partner webhook
  processing, sync runs, polling and backfill.
- Export stats and CSV/XLSX exports are tenant-scoped; the destructive admin
  purge is explicitly scoped and requires tenant context.
- Signed, tenant-bound recording playback through
  `/api/ivr/media/recordings/...`. The public `/uploads/recordings/*` path is
  blocked.
- Signed, tenant-bound non-recording uploads through `/api/media/...` for
  `profiles`, `field_visits`, `support_interactions` and
  `finance_payment_proofs`. Authenticated JSON responses are rewritten with a
  short-lived `sig` that binds the exact canonical path and tenant; the owner
  row is re-checked under the signed tenant. The public `/uploads` static mount
  is removed.
- Upload ingestion stores canonical `/uploads/<category>/<owner>/<file>` paths
  when clients echo a signed URL back (field visits, support attachments,
  finance payment proofs).
- Public inbound writes are explicitly bound to `tnt_chn`: Meta leadgen,
  WhatsApp, WhatsApp Ads/coexistence, IVR, Website brochure/lead, WAHRMS
  Channel Partner, DooCTI CDR/call-completion, Proforma/WA Quote payment
  webhooks, QuoteTask webhooks and the external Proforma API. The public
  DooCTI lead lookup, contacts, recording sync, reconciliation, config
  GET/PUT, call-control endpoints and the `/crm/call` webphone proxy are also
  legacy-bound, so they cannot read or terminate another tenant's calls.
- Public Meta integration status and IVR `config-status` feeds are legacy-bound
  and cannot count or list another tenant's pages, leads or telephony
  configuration. Office-SIM endpoints are authenticated and inherit the request
  tenant.
- Integration Hub and Channel Partner admin surfaces fail closed for non-legacy
  tenants until Phase 6 supplies per-tenant credentials.
- Finance and IVR references are re-checked inside the request tenant:
  `FinanceService._require_scoped_row` rejects a foreign customer, invoice,
  finance handoff or lead supplied to manual/online payment and refund creation;
  a foreign refund id returns `404`; `/api/ivr/call` and `/api/ivr/manual-call`
  return `404` for a foreign lead. Same-tenant references continue to work.
- The only runtime raw-SQL read paths were audited. The admin purge carries an
  explicit `coalesce(tenant_id, legacy)` predicate on every statement. The
  import-revoke foreign-key check stays deliberately global because it is an
  integrity guard that must fail closed, and it exposes only table/column names
  and counts. The activity department snapshot now resolves the creator employee
  inside the activity's tenant on the flush connection.

### Existing limitations that keep Phase 3 open

- The IDOR suite now covers leads, customers, follow-ups, notifications,
  employees, user administration, roles, office SIM, team insights, admin
  dashboards, finance invoice detail/PDF/CSV/GST reports, subscription
  change/add-on/renew, refunds and payment/refund reference guards,
  finance/support handoffs, brochure enquiries, field visits, sales targets,
  deletion requests, WhatsApp conversations, exports/files, public DooCTI feeds
  and call control, and integrations. Nested lead subroutes (proformas, purchase
  details, assignments, support assignment, notes, status, delete, follow-up
  creation, WON, convert-to-support, won-amount, support-assign and
  support-status) reject foreign lead IDs, and admin team creation rejects a
  foreign manager ID. Support POC/interaction/leave routes reject foreign
  records, and finance/support handoff detail, payment confirmation,
  clarification, rejection, proof upload, invoice download, status update and
  manager reassignment are covered. Activity and field-visit writes reject
  foreign lead/customer/employee references, and employee-monitoring foreign
  employee IDs return `404` instead of an empty dashboard. The sales report
  dashboards are covered for their cross-tenant `salesperson_id` parameter
  (foreign id returns `403`).
- The authenticated IDOR matrix was closed for the remaining parameterised
  routes: lead `assign` and `channel-partner/retry-sync`; `proforma-payment`
  GET/POST (the POST returns `400` with a "not found" message rather than
  `404`); waquote `lead-context`; WhatsApp `by-lead`; employee DELETE; user
  `toggle-status` and `reassign-reports`; notification DELETE; delete-request
  `reject`; Excel import-batch `revoke`; WhatsApp Ad attribution detail and
  `resolve-attribution`; Meta page list/connect/disconnect/delete/sync/refresh;
  Integration Hub configure/connect/disconnect/test; waquote document detail,
  lead-matches, link-lead, sync-destination, update, quotation/proforma/invoice
  downloads and generate-proforma; and the authenticated IVR call detail,
  update-status, disconnect/terminate/reject, AI summary, recording-status and
  recording upload/download routes. The workflow deal timeline now validates the
  lead and returns `404` instead of an empty `200` list.
- The every-router audit walked the FastAPI included-router tree and inventoried
  **172 dynamic routes** (paths containing a parameter). Every authenticated
  route is either exercised by the IDOR suite or inherits the automatic ORM
  scoping plus an existing visibility suite. The intentional exceptions are:
  Channel Partner admin routes (router-level `require_channel_partner_integration_access`,
  `403` for non-legacy tenants), Integration Hub routes (guarded through
  `get_or_create_config`, `403` for non-legacy tenants), public Proforma/WA
  Quote integration routes (bound to the legacy tenant), and the import-revoke
  foreign-key blocker check (deliberately global to preserve referential
  integrity; exposes only table/column names and counts).
- Per-tenant integration credentials do not exist yet; inbound integrations are
  still the single legacy/CHN configuration. A second tenant must not be
  onboarded until Phase 6, or it will share the CHN integration.
- Global unique constraints still prevent per-tenant duplicates for values such
  as `users.username`, `employees.email`, `integration_configs.integration_type`
  and `meta_pages.page_id`.
- Files are still physically stored under the legacy shared upload tree. The
  resolver in `backend/services/tenant_storage.py` supports legacy, dual-read
  and tenant write modes, and `backend/scripts/tenant_upload_migration.py`
  provides inventory, dry-run copy and checksum verification. Both default to
  the safe legacy path; no production file has been moved or copied. The
  approval gates are in `docs/TENANT_UPLOAD_MIGRATION_PLAN.md`.
- Production Nginx/Caddy must not serve `/uploads` directly. It must proxy
  `/api` (including `/api/media` and `/api/ivr/media`) to FastAPI and return
  `404` for `/uploads`; this deployment change is not applied.
- `TENANT_ENFORCEMENT` defaults to `false`; authenticated requests and scoped
  jobs enforce tenant filtering through a per-session override.

### Automated tests executed locally

- `backend.tests.test_phase3_tenant_isolation`: **45 tests, OK**.
- `backend.tests.test_media_access`: **6 tests, OK**.
- `backend.tests.test_mobile_recording`: **20 tests, OK**.
- `backend.tests.test_tenant_storage`: **7 tests, OK** (legacy default, tenant
  write, dual-read precedence/fallback, traversal and tenant-id validation).
- `backend.tests.test_tenant_upload_migration`: **9 tests, OK** (inventory,
  owner-tenant lookup, quarantine, dry-run copy, checksum verifier, tamper and
  missing-file detection, traversal rejection). No production file was touched.
- Storage/upload regression batch (`test_tenant_storage`,
  `test_tenant_upload_migration`, `test_media_access`, `test_profile_api`,
  `test_field_visit_uploads_and_leads`, `test_support_history_coverage`,
  `test_proforma_payment_mode_workflow`): **57 tests, OK** after wiring the
  resolver into profile, field-visit, support, finance-proof and recording
  writers/readers.
- Support/activity/field-visit batch (`test_admin_department_segregation`,
  `test_employee_monitoring_scoping`, `test_field_visit_uploads_and_leads`,
  `test_customer_pocs`, `test_support_history_coverage`,
  `test_support_reassignment`, `test_support_assigned_leads`,
  `test_support_team_call_logs`): **72 tests, OK** after the reference guards.
- Employee-monitoring foreign-employee matrix plus existing hierarchy scoping:
  **7 tests, OK**.
- Field-visit upload/lead regression: **16 tests, OK**.
- Workflow/handoff batch (`test_proforma_payment_mode_workflow`,
  `test_proforma_payment_won`, `test_payment_confirmed_won_conversion`,
  `test_trial_and_conversion_workflow`,
  `test_sales_support_status_separation`,
  `test_sales_support_purchase_handover`): **64 tests, OK** after the handoff
  mutation coverage.
- Finance regression batch (`test_finance_dashboard`, `test_payment_status`,
  `test_payment_confirmed_won_conversion`, `test_proforma_payment_won`,
  `test_proforma_payment_mode_workflow`, `test_invoice_document_status`,
  `test_sales_revenue_unassigned_invoices`, `test_sales_kpi_consistency`):
  **67 tests, OK** after the cross-tenant reference guards.
- Call/IVR regression batch (`test_recording_mapping`, `test_mobile_recording`,
  `test_doocti_integration`, `test_office_sim`, `test_mobile_call_attempt`,
  `test_mobile_call_dedupe`, `test_call_logs_date_filter`, `test_media_access`,
  `test_support_team_call_logs`): **182 tests, OK** after the storage resolver.
- Activity/department/import batch (`test_admin_department_segregation`,
  `test_dashboard_department_isolation`, `test_sales_support_status_separation`,
  `test_followup_department_ownership`, `test_support_history_coverage`,
  `test_sales_support_purchase_handover`, `test_team_insights_accuracy`,
  `test_excel_import_revoke`): **65 tests, OK** after the activity tenant guard.
- `backend.tests.test_channel_partner_integration`,
  `test_whatsapp_ad_leads`, `test_whatsapp_coexistence`,
  `test_brochure_download_people`, `test_recording_mapping`: **139 tests, OK**
  in the combined run after the final tenant-scoping edits.
- `backend.tests.test_profile_api`, `test_field_visit_uploads_and_leads`,
  `test_support_history_coverage`, `test_proforma_payment_mode_workflow`:
  **35 tests, OK** after the signed-upload change.
- Phase 1 and Phase 2 rerun after the final Phase 3 edits:
  `test_superadmin_phase1` + `test_phase2_tenancy_migration`: **38 tests, OK**
  (24 + 14). The Phase 2 suite still applies only to a schema without Phase 3
  ORM metadata.

No production backup, migration, deployment, DNS/Nginx change, or Git operation
was performed for Phase 3.

---

## 11. Phase 4 Implementation Record (local only)

**Status:** implemented and tested locally against isolated SQLite databases.
Not deployed. Production still has no `platform_*` tables and no `tenant_id`
columns, so Phase 4 cannot run there until Phase 1/2 are applied.

### Entitlement rules

- A company with no company row, no current subscription, a subscription without
  a plan, or a plan with an empty module list is **unrestricted**.
- Only `TRIAL` and `ACTIVE` subscriptions are current. `PAST_DUE`, `SUSPENDED`,
  `CANCELLED` and `EXPIRED` do not grant CRM access.
- `NULL` quota columns mean unlimited. `max_users` and `max_leads` are enforced
  when creating users and new leads and return HTTP `402` on exhaustion.
  `max_storage_gb` is stored and surfaced in the UI, but storage enforcement is
  Phase 5.
- Module gating runs before router code in authenticated CRM request resolution
  and `require_permission`. A disabled module returns HTTP `403`.
- Subscription lifecycle syncs company status: `TRIAL -> TRIAL`,
  `ACTIVE -> ACTIVE`, `PAST_DUE`/`SUSPENDED -> SUSPENDED`,
  `CANCELLED`/`EXPIRED -> EXPIRED`.
- Company deletion is a soft deactivation (`DEACTIVATED`, `is_active=false`);
  no tenant CRM data is deleted. Plans are archived, never hard-deleted, so
  subscription history survives.

### Backend files

- `backend/models/platform.py` — `PlatformModule`, `PlatformCompanyModule`, and
  nullable quota columns on `PlatformPlan`.
- `backend/services/tenant_entitlements.py` — entitlement snapshot/cache,
  effective module map, path-to-module mapping, company-active check, user and
  lead quota checks.
- `backend/services/platform_onboarding.py` — tenant/slug/subscription number
  generation, subscription creation and status sync, first company Admin
  creation, module overrides.
- `backend/services/platform_presenters.py` — company/plan/subscription/module
  serializers, company quota fields, `subscription_metrics()`.
- `backend/services/platform_dashboard.py` — real dashboard aggregates, enriched
  recent companies and subscription metrics.
- `backend/routers/superadmin/plans.py` — plan CRUD and archive.
- `backend/routers/superadmin/subscriptions.py` — subscription CRUD, cancel,
  status sync and `/summary`.
- `backend/routers/superadmin/modules.py` — module catalog and company
  entitlement overrides.
- `backend/routers/superadmin/companies.py` — company CRUD, onboarding, status
  changes, soft deactivation, current-subscription lookup and `plan_id` filter.
- `backend/services/auth.py`, `backend/routers/auth.py` and
  `backend/services/permission_service.py` — company-active and module gating.
- `backend/routers/users.py` and `backend/services/reinquiry_service.py` — user
  and lead quota enforcement.
- `backend/tests/test_superadmin_phase4.py` — isolated Phase 4 test suite.

### Super Admin API surface

- `GET /api/superadmin/dashboard` — real company/user/CRM/storage/subscription
  metrics and recent companies/audit activities.
- `GET|POST /api/superadmin/companies`, `PATCH|DELETE /api/superadmin/companies/{id}`,
  `POST /api/superadmin/companies/{id}/status`,
  `GET /api/superadmin/companies/{id}/subscription`.
- `GET|POST /api/superadmin/plans`, `GET|PATCH|DELETE /api/superadmin/plans/{id}`.
- `GET|POST /api/superadmin/subscriptions`,
  `GET|PATCH /api/superadmin/subscriptions/{id}`,
  `POST /api/superadmin/subscriptions/{id}/cancel`,
  `GET /api/superadmin/subscriptions/summary`.
- `GET /api/superadmin/modules`,
  `GET|PUT /api/superadmin/companies/{id}/modules`,
  `PATCH|DELETE /api/superadmin/companies/{id}/modules/{module_key}`.

Onboarding creates the platform company, an optional subscription and optional
module overrides, and an optional first CRM Admin login. A generated initial
password is returned once as `admin.initial_password` and is excluded from the
platform audit trail.

### Frontend wiring

- `frontend/src/superadmin/api.js` — `platformApi` for dashboard, companies,
  plans, subscriptions and modules.
- `frontend/src/superadmin/pages/Companies.jsx` — real server-side search,
  status/plan filters, pagination, onboarding, one-time admin credentials,
  editing, lifecycle status changes, soft deactivation and quota drawer.
- `frontend/src/superadmin/pages/Plans.jsx` — real plan list/filter, create/edit,
  module bundles, quota fields, archive flow and catalogue table.
- `frontend/src/superadmin/pages/Subscriptions.jsx` — real summary KPIs,
  server-side filters/pagination, create/update/cancel and detail modal.
- `frontend/src/superadmin/pages/ModuleManagement.jsx` — real module catalog,
  company selector, plan/override/effective states, per-module toggle/reset and
  reset-all-to-plan-defaults.
- `frontend/src/superadmin/pages/Dashboard.jsx` — real dashboard and
  subscription-summary data, real recent companies/audit activities, health and
  storage panels, and navigation-only quick actions. Mock charts, fake MRR and
  demo forms were removed.
- `frontend/src/superadmin/components/AdminLayout.jsx` — fake sidebar counts and
  prototype/demo labels removed; the exact 15-item sidebar order is unchanged.
- `frontend/src/superadmin/superadmin.css` — real-data layout helpers.

The UI uses only real platform APIs. No pricing, tenants, MRR, module adoption or
subscription values are invented. Dashboard MRR is derived only from explicit
subscription amounts (monthly face value, yearly divided by 12, custom cycles
excluded); a missing amount is never replaced with a guess. Billing, invoices and
payments remain `available: false` until Phase 5.

### Verification executed locally

- `backend.tests.test_superadmin_phase4`: **17 tests, OK** — onboarding with
  one-time admin password, plan CRUD/archive, module catalog and overrides,
  subscription create/update/cancel/summary, company status sync, suspend and
  reactivate with login/token blocking, user/lead quota enforcement, dashboard
  metrics, company `plan_id` filtering, company quota fields, and MRR/ARR
  normalization for monthly, yearly and unpriced subscriptions.
- Phase 1–3 rerun after Phase 4:
  `test_superadmin_phase1` + `test_phase2_tenancy_migration` +
  `test_phase3_tenant_isolation`: **83 tests, OK** (24 + 14 + 45).
- Media/storage regression batch: `test_media_access`, `test_tenant_storage`,
  `test_tenant_upload_migration`, `test_mobile_recording`: **42 tests, OK**.
- Frontend `npm run build`: passed; `dist/index.html` and `dist/admin.html` were
  emitted.

### Phase 4 limitations

- Per-tenant integration credentials remain Phase 6. A second tenant still
  shares the CHN integration configuration, so it must not be onboarded for live
  integration traffic yet.
- Storage quota is not enforced; only user and lead quotas are.
- Billing, invoices, payments and subscription history are Phase 5.
- Global unique constraints still block per-tenant duplicates for values such as
  `users.username`, `employees.email`, `integration_configs.integration_type`
  and `meta_pages.page_id`.
- `TENANT_ENFORCEMENT` still defaults to `false`; authenticated requests and
  scoped jobs apply tenant filtering through a per-session override.
- Production deployment, Phase 2 apply, upload migration, DNS/Nginx changes and
  Git operations remain blocked until explicit approval and verified backups.

No production backup, migration, deployment, DNS/Nginx change, file move, or Git
operation was performed for Phase 4.

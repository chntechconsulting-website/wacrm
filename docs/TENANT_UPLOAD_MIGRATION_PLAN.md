# Tenant Upload-Tree Migration Plan

**Status:** design plus local tooling. No production file has been moved, copied or deleted.
`backend/services/tenant_storage.py` provides the legacy/dual-read/tenant write
resolver and `backend/scripts/tenant_upload_migration.py` provides inventory,
dry-run copy and checksum verification. Both default to the legacy tree.
Execution requires a verified backup, an approved maintenance window and explicit
approval, under the same policy as the Phase 2 schema migration.

## 1. Why this migration is needed

Phase 3 already prevents cross-tenant *reads* through signed, path-bound and
tenant-bound URLs. Files are still stored in one shared tree:

```
uploads/profiles/<employee_id>/...
uploads/field_visits/<employee_id>/...
uploads/support_interactions/<interaction_id>/...
uploads/finance_payment_proofs/<handoff_id>/...
uploads/recordings/<call_id>/...
```

The physical layout therefore does not prove ownership. A future route, script,
backup restore or operator mistake can expose another tenant's file because the
directories are not separated. The target is one directory tree per tenant,
while keeping the stored canonical URL stable.

## 2. Target layout

```
uploads/
  platform/                                  # global assets, never tenant-owned
  tenants/
    tnt_chn/                                 # platform_companies.tenant_id
      profiles/<employee_id>/<file>
      field_visits/<employee_id>/<file>
      support_interactions/<interaction_id>/<file>
      finance_payment_proofs/<handoff_id>/<file>
      recordings/<call_id>/<file>
```

Rules:

- The directory name is the registered `platform_companies.tenant_id`, not a
  company name, username or client-supplied value. It must match
  `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`.
- Legacy `NULL` tenant rows are treated as `tnt_chn` and migrate under
  `tenants/tnt_chn/`.
- The canonical database/API URL remains
  `/uploads/<category>/<owner_id>/<filename>`. Existing rows do not need a URL
  rewrite, and external consumers that understand signed `/api/media/...` URLs
  keep working.
- The signed media route resolves the new tree first, then the legacy tree
  during the dual-read window. It never trusts the URL alone: it still decodes
  the signature, re-checks the owner row under the signed tenant and rejects
  traversal.
- `uploads/platform/...` is only for non-tenant assets such as the platform
  logo. It is never served through the tenant media route.

## 3. Ownership resolution

| Category | Owner table | Tenant source |
|---|---|---|
| `profiles` | `employees` | `employees.tenant_id`, fallback `tnt_chn` |
| `field_visits` | `employees` | `employees.tenant_id`, fallback `tnt_chn` |
| `support_interactions` | `support_interactions` | row `tenant_id`, fallback `tnt_chn` |
| `finance_payment_proofs` | `finance_handoffs` | row `tenant_id`, fallback `tnt_chn` |
| `recordings` | `call_logs` | row `tenant_id`, fallback `tnt_chn` |

A file whose owner row does not exist, whose owner is ambiguous, or whose
directory shape is not canonical is **not moved**. It is written to the
quarantine report and remains readable only through the legacy path until an
operator resolves it.

## 4. Migration manifest

The migration writes a JSONL manifest outside the tenant tree, for example
`uploads/tenant_upload_manifest_YYYYMMDD.jsonl`. One line per file:

```json
{
  "canonical_path": "/uploads/profiles/20/avatar.png",
  "legacy_relpath": "profiles/20/avatar.png",
  "target_relpath": "tenants/tnt_chn/profiles/20/avatar.png",
  "category": "profiles",
  "owner_id": 20,
  "tenant_id": "tnt_chn",
  "size": 18422,
  "sha256": "…",
  "mtime_utc": "2026-11-27T10:00:00Z",
  "status": "copied",
  "error": null
}
```

The manifest is the mapping table. It is checksummed and archived with the
pre-migration backup. It is never placed inside a tenant directory.

## 5. Execution phases

### Phase 0 — Read-only inventory

1. Verify a current database dump and uploads archive exist and restore-test the
   archive on a scratch host.
2. Record disk space: legacy tree + full new copy + 30% headroom.
3. Run `--inventory` only. It lists every file, resolves owners, reports
   orphans, non-canonical names, symlinks, zero-byte files, duplicate checksums
   and per-tenant byte counts.
4. Freeze the expected counts and total bytes for the maintenance window.

### Phase 1 — Dry run on an exact copy

1. Restore the uploads archive and a scratch copy of the database.
2. Run `--dry-run --copy-to <scratch>`; no production path is touched.
3. Run `--verify <scratch>` and require:
   - every movable file has a target,
   - SHA-256 and size match for every file,
   - zero checksum mismatches,
   - zero orphan files silently skipped,
   - per-tenant counts and bytes match the inventory,
   - manifest lines parse and contain no path traversal.
4. Start the scratch backend with the new tree and exercise signed URLs for all
   five categories, including an expired token and a foreign-tenant token.

### Phase 2 — Production copy (no cutover)

1. During the approved maintenance window, run `--copy` against production.
   The legacy tree is untouched.
2. Re-run the inventory immediately before copying, then copy in small batches
   with a manifest flush after each batch.
3. Run `--verify` against the production target. Do not proceed on any mismatch.
4. Keep the application on `TENANT_STORAGE_WRITE=legacy` and
   `TENANT_STORAGE_DUAL_READ=true`.

### Phase 3 — Dual-read

1. Enable dual-read: resolve `tenants/<tenant>/<category>/<owner>/<file>`
   first, then the legacy path.
2. Run authenticated smoke tests for every category and tenant.
3. Watch 404s and checksum-mismatch logs. A file that exists in both trees with
   different hashes is an incident, not a preference decision.

### Phase 4 — Write cutover

1. Set `TENANT_STORAGE_WRITE=tenant` so new uploads go under the tenant tree.
2. Re-run the inventory after the write cutover and copy any files created
   during the dual-read window.
3. Verify again. Legacy files remain in place.

### Phase 5 — Legacy purge (separate approval)

1. Keep the legacy tree and the pre-migration archive for the agreed retention
   period.
2. Purge only after two clean verification runs and explicit approval.
3. Record the purge in the migration log with file counts and hashes.

## 6. Rollback

| Point | Action |
|---|---|
| Before write cutover | Delete the new copy; keep serving legacy. No database change. |
| After write cutover, before purge | Set `TENANT_STORAGE_WRITE=legacy`; dual-read still finds the legacy files. Copy any new tenant-tree files back to legacy if the old code path must run. |
| After legacy purge | Restore the uploads archive and apply the inverse of the manifest. Database URLs never changed, so no DB rollback is needed for files. |

No phase may delete the legacy tree until the restore test and the retention
window have both passed.

## 7. Safety checks

- Reject `..`, absolute paths, backslashes, NUL bytes, empty segments and
  symlinks before any copy.
- Resolve both roots and require the target to stay under the tenant root.
- Copy through a temporary file in the destination directory, fsync, then
  atomically rename.
- Never overwrite an existing target with a different checksum; quarantine and
  stop the batch.
- Do not follow symlinks; report them.
- Do not read or write files through the public `/uploads` path.
- Keep the database read-only during inventory. The migration does not update
  stored URLs.
- Record the operator, host, start/end time and manifest hash in the change log.

## 8. Application changes required before execution

1. Add a storage resolver with `legacy`, `dual` and `tenant` modes, defaulting to
   `legacy` until the approved cutover. **Implemented in
   `backend/services/tenant_storage.py` (`TENANT_STORAGE_WRITE`,
   `TENANT_STORAGE_DUAL_READ`, both legacy-safe by default).**
2. Point the four non-recording upload writers and the recording upload path at
   the resolver. Keep canonical URLs unchanged. **Implemented for profiles,
   field visits, support interactions, finance payment proofs and recordings.**
3. Extend the signed media route and the IVR recording route to use the resolver.
   **Implemented.**
4. Add a dry-run migration command and manifest verifier; no production path is
   writable without `--copy`/`--cutover` and an explicit confirmation flag.
   **Implemented as `backend/scripts/tenant_upload_migration.py`
   (`--inventory`, `--copy-to`, `--verify`; `--copy` requires
   `--confirm-production`).**
5. Add tests for traversal, symlinks, checksum mismatch, dual-read precedence,
   orphan quarantine and rollback. **Implemented in
   `backend/tests/test_tenant_storage.py` and
   `backend/tests/test_tenant_upload_migration.py`.**
6. Re-run `test_media_access`, `test_phase3_tenant_isolation`,
   `test_recording_mapping`, `test_mobile_recording`,
   `test_profile_api`, `test_field_visit_uploads_and_leads`,
   `test_support_history_coverage` and the finance payment-proof suites on the
   exact copy before any production copy. **Local runs pass; the exact-copy run
   is still an execution gate.**

## 9. Approval gates

- Verified database dump + uploads archive with SHA-256 values.
- Restore test of both on a scratch host.
- Dry-run manifest with zero mismatches and zero unexplained orphans.
- Maintenance window approved for the copy/dual-read/cutover sequence.
- Explicit user approval for each production phase.
- Rollback owner and retention period recorded.

Until all gates pass, Phase 3 remains open on the tenant upload-tree migration.

## 10. Local tooling commands

Run from `backend/` with the approved database and upload root. The first two
commands only read the source tree; the third verifies a copied tree.

```powershell
.\venv\Scripts\python.exe -m scripts.tenant_upload_migration --inventory
.\venv\Scripts\python.exe -m scripts.tenant_upload_migration --copy-to D:\scratch\uploads
.\venv\Scripts\python.exe -m scripts.tenant_upload_migration --verify D:\scratch\uploads --manifest D:\scratch\uploads\tenant_upload_manifest_copy_*.jsonl
```

Production copy remains gated and requires `--copy --confirm-production` during
the approved maintenance window. Reader/writer mode is controlled by
`TENANT_STORAGE_WRITE=legacy|tenant` and `TENANT_STORAGE_DUAL_READ=true|false`;
the defaults keep the legacy tree.

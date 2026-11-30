"""Tenant-aware storage resolver for tenant-owned upload files.

The canonical URL stored in the database remains
``/uploads/<category>/<owner_id>/<filename>``. Only the physical location is
selected here:

* ``legacy`` (default) keeps the historical shared tree and does not change any
  behaviour::

      uploads/<category>/<owner_id>/<filename>

* ``tenant`` writes new files under the registered tenant::

      uploads/tenants/<tenant_id>/<category>/<owner_id>/<filename>

``TENANT_STORAGE_DUAL_READ`` reads the tenant tree first and then the legacy
tree, which is required while old files still live in the legacy tree. During a
clean cutover with dual-read disabled, ``TENANT_STORAGE_WRITE=tenant`` reads
only the tenant tree.

No function here moves, copies or deletes a file. The migration tool is a
separate, explicitly gated command (see ``docs/TENANT_UPLOAD_MIGRATION_PLAN.md``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterator, Optional, Tuple

from config import settings

TENANT_UPLOAD_ROOT = "tenants"
TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

UPLOAD_CATEGORIES = (
    "profiles",
    "field_visits",
    "support_interactions",
    "finance_payment_proofs",
    "recordings",
)

_TENANT_STORAGE_MODES = ("legacy", "tenant")


class UnsafeUploadPath(ValueError):
    """Raised when a tenant id, category, owner id or filename is not safe."""


def validate_tenant_id(tenant_id: object) -> str:
    value = str(tenant_id or "").strip()
    if not TENANT_ID_RE.match(value):
        raise UnsafeUploadPath("Invalid tenant id for upload storage.")
    return value


def _validate_category(category: object) -> str:
    value = str(category or "").strip()
    if value not in UPLOAD_CATEGORIES:
        raise UnsafeUploadPath("Unsupported upload category.")
    return value


def _validate_owner_id(owner_id: object) -> str:
    raw = str(owner_id).strip()
    if not raw.isdigit() or int(raw) <= 0:
        raise UnsafeUploadPath("Invalid upload owner id.")
    return str(int(raw))


def safe_upload_filename(filename: object) -> str:
    value = str(filename or "").strip()
    if (
        not value
        or value in (".", "..")
        or "/" in value
        or "\\" in value
        or "\x00" in value
    ):
        raise UnsafeUploadPath("Invalid upload filename.")
    return value


def storage_mode() -> str:
    mode = str(getattr(settings, "TENANT_STORAGE_WRITE", "legacy") or "legacy").lower()
    return mode if mode in _TENANT_STORAGE_MODES else "legacy"


def dual_read_enabled() -> bool:
    return bool(getattr(settings, "TENANT_STORAGE_DUAL_READ", False))


def _resolve_under(root: Path, relative: Path) -> Path:
    root_resolved = root.resolve()
    candidate = (root_resolved / relative).resolve()
    if root_resolved != candidate and root_resolved not in candidate.parents:
        raise UnsafeUploadPath("Upload path escapes the upload root.")
    return candidate


def legacy_storage_dir(
    category: object,
    owner_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Path:
    root = Path(upload_root or settings.UPLOAD_DIR)
    relative = Path(_validate_category(category)) / _validate_owner_id(owner_id)
    return _resolve_under(root, relative)


def tenant_storage_dir(
    tenant_id: object,
    category: object,
    owner_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Path:
    root = Path(upload_root or settings.UPLOAD_DIR)
    relative = (
        Path(TENANT_UPLOAD_ROOT)
        / validate_tenant_id(tenant_id)
        / _validate_category(category)
        / _validate_owner_id(owner_id)
    )
    return _resolve_under(root, relative)


def legacy_file_path(
    category: object,
    owner_id: object,
    filename: object,
    *,
    upload_root: Optional[Path] = None,
) -> Path:
    return legacy_storage_dir(category, owner_id, upload_root=upload_root) / safe_upload_filename(
        filename
    )


def tenant_file_path(
    tenant_id: object,
    category: object,
    owner_id: object,
    filename: object,
    *,
    upload_root: Optional[Path] = None,
) -> Path:
    directory = tenant_storage_dir(
        tenant_id, category, owner_id, upload_root=upload_root
    )
    return directory / safe_upload_filename(filename)


def storage_directory_for_write(
    category: object,
    owner_id: object,
    tenant_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Path:
    """Return (and create) the directory a new upload must be written to."""
    if storage_mode() == "tenant":
        directory = tenant_storage_dir(
            tenant_id, category, owner_id, upload_root=upload_root
        )
    else:
        directory = legacy_storage_dir(category, owner_id, upload_root=upload_root)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def storage_path_for_write(
    category: object,
    owner_id: object,
    filename: object,
    tenant_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Path:
    directory = storage_directory_for_write(
        category, owner_id, tenant_id, upload_root=upload_root
    )
    return directory / safe_upload_filename(filename)


def read_candidates(
    category: object,
    owner_id: object,
    filename: object,
    tenant_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Tuple[Path, ...]:
    """Return the read order for one canonical upload path."""
    candidates = []
    if dual_read_enabled() or storage_mode() == "tenant":
        candidates.append(
            tenant_file_path(
                tenant_id,
                category,
                owner_id,
                filename,
                upload_root=upload_root,
            )
        )
    if dual_read_enabled() or storage_mode() == "legacy":
        candidates.append(
            legacy_file_path(
                category,
                owner_id,
                filename,
                upload_root=upload_root,
            )
        )
    return tuple(candidates)


def resolve_stored_upload(
    category: object,
    owner_id: object,
    filename: object,
    tenant_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Optional[Path]:
    """Return the first existing file for this canonical path, or ``None``."""
    for candidate in read_candidates(
        category,
        owner_id,
        filename,
        tenant_id,
        upload_root=upload_root,
    ):
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def canonical_upload_url(category: object, owner_id: object, filename: object) -> str:
    """Stable URL stored in the database and returned to clients."""
    return (
        f"/uploads/{_validate_category(category)}/"
        f"{_validate_owner_id(owner_id)}/{safe_upload_filename(filename)}"
    )


def iter_stored_files(
    category: object,
    owner_id: object,
    *,
    upload_root: Optional[Path] = None,
) -> Iterator[Path]:
    """Yield files in the legacy category/owner directory (inventory helper)."""
    directory = legacy_storage_dir(category, owner_id, upload_root=upload_root)
    if not directory.is_dir():
        return
    for entry in sorted(directory.iterdir()):
        if entry.is_file() and not entry.is_symlink():
            yield entry

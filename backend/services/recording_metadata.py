"""Shared helpers for normalizing call-recording identity and cache metadata.

The API and the provider sync services use these helpers so the persisted
recording identity (status, stable version and file size) stays consistent.
"""

from __future__ import annotations

import hashlib
from typing import Optional


def is_verified_recording_status(raw_status: Optional[str]) -> bool:
    """True when a stored status confirms playable audio was verified."""
    value = str(raw_status or "").strip().upper()
    return value in ("AVAILABLE", "RECORDING_AVAILABLE", "SYNCED")


def build_recording_version(
    url: Optional[str] = None,
    recording_id: Optional[str] = None,
    checksum: Optional[str] = None,
    duration: Optional[int] = None,
) -> Optional[str]:
    """Return a stable version string for a recording.

    Uploaded files use their SHA-256 checksum. Provider recordings derive a
    deterministic fingerprint from the stored object URL, identity and
    confirmed duration so replacing the artifact invalidates client caches
    without changing on every request.
    """
    clean_checksum = str(checksum or "").strip().lower()
    if clean_checksum:
        return clean_checksum
    clean_url = str(url or "").strip()
    clean_id = str(recording_id or "").strip()
    if not clean_url and not clean_id:
        return None
    duration_part = ""
    if duration is not None:
        try:
            duration_part = str(int(duration))
        except (TypeError, ValueError):
            duration_part = ""
    basis = f"{clean_url}|{clean_id}|{duration_part}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()

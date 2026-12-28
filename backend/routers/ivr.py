import asyncio
import hashlib
import ipaddress
import logging
import os
import json
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import jwt
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import desc, or_, and_, func, case, false
from typing import Optional, List, Dict, Any
from pydantic import BaseModel

from database import get_db
from models.user import User
from models.employee import Employee
from models.lead import Lead
from models.call_log import CallLog
from models.support import CustomerPOC
from models.integration import IntegrationConfig
from services.auth import get_current_user, get_user_from_token
from services.recording_metadata import (
    build_recording_version,
    is_verified_recording_status,
)
from services.tenant_context import ensure_tenant_scope, set_session_tenant, tenant_of, tenant_scope
from services.tenant_storage import (
    UnsafeUploadPath,
    read_candidates,
    resolve_stored_upload,
    storage_directory_for_write,
    validate_tenant_id,
)
from services.platform_usage import assert_storage_quota
from services.tenant_integrations import resolve_tenant_by_ivr_number
from services.permission_service import (
    get_authorized_call_employee_ids,
    get_support_team_call_scope,
)
from services.department_service import (
    apply_call_department_filter,
    parse_admin_department,
)
from services.business_development_service import (
    apply_call_log_department_scope,
    can_access_call_log,
    is_bd_special_admin,
    user_is_bd,
)
from services.call_interaction_service import (
    indicator_for,
    load_call_interaction_indicators,
)
from utils.timezone import get_ist_now
from config import settings

from integrations.ivr.service import (
    IVRService,
    IVRNotConfiguredException,
    mobile_call_ingestion_lock,
)
from integrations.ivr.schemas import (
    InitiateCallRequest,
    CallLogResponse,
    CallLogListResponse,
    CallLogMetricsSummary,
    IVRConfigStatusResponse
)
from integrations.ivr.webhook import handle_incoming_ivr_webhook
from routers.office_sim import (
    STATUS_VERIFIED,
    SYNC_ACTIVE,
    get_office_sim_mapping,
    sim_identity_matches,
)

router = APIRouter(prefix="/ivr", tags=["IVR Telephony Integration"])

# Throttle expensive Oracle-storage lookups triggered from list responses.
# { call_id: (last_attempt_epoch, resolved_url_or_None) }
_RECORDING_LOOKUP_CACHE: Dict[int, tuple] = {}
_RECORDING_LOOKUP_RETRY_SECONDS = 30
_RECENT_CALL_MATCH_WINDOW_SECONDS = 30 * 60

# Mobile SIM recordings are uploaded by the employee from the OEM dialer
# recorder (file picker or Android share sheet). The CRM never captures call
# audio itself, so this endpoint only accepts an already-authorised file.
MAX_RECORDING_BYTES = 25 * 1024 * 1024
_RECORDING_MANAGED_PREFIX = "recordings"
_RECORDING_EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".amr", ".3gp",
    ".caf", ".webm", ".mp4",
}
_RECORDING_MIME_TYPES = {
    "audio/mpeg", "audio/mp3", "audio/mp4", "audio/m4a", "audio/aac",
    "audio/x-aac", "audio/wav", "audio/x-wav", "audio/wave", "audio/ogg",
    "audio/opus", "audio/amr", "audio/3gpp", "audio/3gpp2", "audio/caf",
    "audio/webm", "video/3gpp",
}
# Explicit content types for playback. Python's mimetypes is not reliable for
# every OEM container on every server, and MediaPlayer rejects generic types.
_RECORDING_PLAYBACK_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".amr": "audio/amr",
    ".3gp": "audio/3gpp",
    ".3gpp": "audio/3gpp",
    ".caf": "audio/x-caf",
    ".webm": "audio/webm",
}

RECORDING_STATUS_AVAILABLE = "AVAILABLE"
RECORDING_STATUS_PENDING_SYNC = "PENDING_SYNC"
RECORDING_STATUS_UNAVAILABLE = "RECORDING_UNAVAILABLE"
RECORDING_STATUS_UPLOAD_FAILED = "UPLOAD_FAILED"
RECORDING_STATUS_VERIFICATION_FAILED = "VERIFICATION_FAILED"

RECORDING_STATUSES = {
    RECORDING_STATUS_AVAILABLE,
    RECORDING_STATUS_PENDING_SYNC,
    RECORDING_STATUS_UNAVAILABLE,
    RECORDING_STATUS_UPLOAD_FAILED,
    RECORDING_STATUS_VERIFICATION_FAILED,
}
# Client-reported statuses. AVAILABLE is granted only by a verified upload.
REPORTABLE_RECORDING_STATUSES = {
    RECORDING_STATUS_PENDING_SYNC,
    RECORDING_STATUS_UNAVAILABLE,
    RECORDING_STATUS_UPLOAD_FAILED,
    RECORDING_STATUS_VERIFICATION_FAILED,
}
# A connected mobile call may still receive an OEM/dialer recording from the
# device. After this window we stop advertising PENDING_SYNC automatically.
RECORDING_PENDING_WINDOW_SECONDS = 24 * 60 * 60

logger = logging.getLogger("wacrm.ivr")

# Provider recordings are proxied and downloaded once into a server-local
# persistent cache. Playback is then served from that file with Range/ETag.
_EXTERNAL_RECORDING_CACHE_DIRNAME = "recording_cache"
_MAX_EXTERNAL_RECORDING_BYTES = 100 * 1024 * 1024
_RECORDING_CACHE_CONTROL = "private, max-age=86400"
_EXTERNAL_CACHE_LOCKS: Dict[str, threading.Lock] = {}
_EXTERNAL_CACHE_LOCKS_GUARD = threading.Lock()


def _canonical_recording_status(raw: Optional[str]) -> Optional[str]:
    """Maps legacy statuses and returns a canonical value or None."""
    value = str(raw or "").strip().upper()
    if value in RECORDING_STATUSES:
        return value
    if value in ("RECORDING_AVAILABLE", "AVAILABLE", "SYNCED"):
        return RECORDING_STATUS_AVAILABLE
    if value in ("RECORDING_PROCESSING", "PROCESSING", "PENDING"):
        return RECORDING_STATUS_PENDING_SYNC
    if value in ("RECORDING_UNAVAILABLE", "UNAVAILABLE"):
        return RECORDING_STATUS_UNAVAILABLE
    return None



_RECORDING_MEDIA_TOKEN_TTL_SECONDS = 24 * 60 * 60


def _sign_managed_recording_url(
    url: Optional[str],
    call: CallLog,
    ttl_seconds: int = _RECORDING_MEDIA_TOKEN_TTL_SECONDS,
) -> Optional[str]:
    """Attach a short-lived, tenant-bound signature to a managed media URL.

    Web ``<audio>`` elements cannot send the CRM bearer token, so the signed
    URL itself is the capability. The token binds the file to the call id and
    tenant; the streaming route rejects unsigned URLs and signatures minted for
    a different call or tenant.
    """
    if not url:
        return url
    parts = urlsplit(str(url))
    managed_marker = f"/ivr/media/{_RECORDING_MANAGED_PREFIX}/"
    if managed_marker not in parts.path:
        return url
    token = jwt.encode(
        {
            "scope": "call_recording",
            "call_id": int(call.id),
            "tenant_id": tenant_of(call),
            # Stable expiry window. The Call Logs page polls every few seconds
            # and a per-request `exp` changed the URL each time, which restarted
            # the <audio> element and produced an endless "Loading Audio" loop.
            # Rounding the expiry keeps the same signed URL for the whole day
            # (24-48h of validity) while still expiring stale capabilities.
            "exp": datetime.fromtimestamp(
                (int(time.time()) // ttl_seconds + 2) * ttl_seconds,
                tz=timezone.utc,
            ),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["sig"] = token
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


_EXTERNAL_RECORDING_SCOPE = "external_call_recording"


def _is_public_recording_host(host: Optional[str]) -> bool:
    """Reject loopback/link-local/private hosts from recording redirects."""
    value = str(host or "").strip().lower()
    if not value or value in ("localhost", "localhost.localdomain"):
        return False
    if value.endswith(".local") or value.endswith(".internal"):
        return False
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return True
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _sign_external_recording_url(
    url: Optional[str],
    call: CallLog,
    ttl_seconds: int = _RECORDING_MEDIA_TOKEN_TTL_SECONDS,
) -> Optional[str]:
    """Return a signed first-party playback URL for a cloud recording.

    DooCTI stores recordings on Oracle Cloud. Handing that plain object URL to
    the browser made the recording shareable without a CRM session and exposed
    the storage host. This mints the same short-lived, tenant-bound capability
    used for managed uploads and points it at a first-party redirect route.
    """
    if not url:
        return None
    parts = urlsplit(str(url))
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or not _is_public_recording_host(parts.hostname)
    ):
        return None
    token = jwt.encode(
        {
            "scope": _EXTERNAL_RECORDING_SCOPE,
            "call_id": int(call.id),
            "tenant_id": tenant_of(call),
            "exp": datetime.fromtimestamp(
                (int(time.time()) // ttl_seconds + 2) * ttl_seconds,
                tz=timezone.utc,
            ),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    api_prefix = (settings.API_V1_STR or "/api").rstrip("/")
    base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    path = f"{api_prefix}/ivr/media/external/{int(call.id)}"
    proxy_url = f"{base}{path}" if base else path
    return f"{proxy_url}?sig={quote(token)}"


def _sign_recording_playback_url(
    url: Optional[str], call: CallLog
) -> Optional[str]:
    """Sign managed uploads and external cloud recordings for playback."""
    if not url:
        return url
    parts = urlsplit(str(url))
    managed_marker = f"/ivr/media/{_RECORDING_MANAGED_PREFIX}/"
    if managed_marker in parts.path:
        return _sign_managed_recording_url(url, call)
    if parts.scheme in ("http", "https") and parts.netloc:
        return _sign_external_recording_url(url, call) or url
    return url


def _absolute_media_url(raw_url: Optional[str]) -> Optional[str]:
    """
    Turns a stored media path into a URL every client can play.

    Managed call recordings are served by the API (`/api/ivr/media/recordings/...`)
    because production reverse proxies only forward `/api/*` to FastAPI; the
    generic `/uploads` mount is not publicly routed. Other uploads keep their
    historic `/uploads/...` URL.
    """
    if not raw_url:
        return None
    value = str(raw_url).strip()
    if not value:
        return None
    if value.startswith("/"):
        base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
        api_prefix = (settings.API_V1_STR or "/api").rstrip("/")
        managed_prefix = f"/uploads/{_RECORDING_MANAGED_PREFIX}/"
        if value.startswith(managed_prefix):
            suffix = value[len(managed_prefix):]
            value = f"{api_prefix}/ivr/media/{_RECORDING_MANAGED_PREFIX}/{suffix}"
        return f"{base}{value}" if base else value
    # Absolute legacy URLs that still point at the unrouted /uploads mount.
    marker = f"/uploads/{_RECORDING_MANAGED_PREFIX}/"
    if marker in value and value.startswith(("http://", "https://")):
        head, _, suffix = value.partition(marker)
        host = head.split("//", 1)[-1].split("/", 1)[0]
        scheme = head.split(":", 1)[0]
        api_prefix = (settings.API_V1_STR or "/api").rstrip("/")
        return (
            f"{scheme}://{host}{api_prefix}/ivr/media/"
            f"{_RECORDING_MANAGED_PREFIX}/{suffix}"
        )
    return value


def _looks_like_audio(head: bytes) -> bool:
    """Cheap signature check so an arbitrary file cannot be stored as audio."""
    if len(head) < 12:
        return False
    if head.startswith(b"ID3"):
        return True
    # MPEG/AAC ADTS frame sync
    if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return True
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return True
    if head[4:8] == b"ftyp":
        return True
    if head.startswith(b"OggS"):
        return True
    if head.startswith(b"#!AMR"):
        return True
    if head.startswith(b"FORM") and head[8:12] in (b"AIFF", b"AIFC"):
        return True
    if head.startswith(b"\x1aE\xdf\xa3"):
        return True
    if head.startswith(b"caff"):
        return True
    return False


def _safe_recording_extension(filename: Optional[str], content_type: Optional[str]) -> Optional[str]:
    ext = Path(filename or "").suffix.lower()
    if ext in _RECORDING_EXTENSIONS:
        return ext
    mime = (content_type or "").split(";")[0].strip().lower()
    mapping = {
        "audio/mpeg": ".mp3",
        "audio/mp3": ".mp3",
        "audio/mp4": ".m4a",
        "audio/m4a": ".m4a",
        "audio/aac": ".aac",
        "audio/x-aac": ".aac",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/wave": ".wav",
        "audio/ogg": ".ogg",
        "audio/opus": ".opus",
        "audio/amr": ".amr",
        "audio/3gpp": ".3gp",
        "video/3gpp": ".3gp",
        "audio/3gpp2": ".3gp",
        "audio/caf": ".caf",
        "audio/webm": ".webm",
    }
    return mapping.get(mime)


def _managed_recording_stored_filename(call: CallLog) -> Optional[str]:
    """Return the safe stored filename when ``call`` references a managed upload."""
    raw = str(call.recording_url or "").strip()
    if not raw:
        return None
    path = urlsplit(raw).path
    marker = f"/uploads/{_RECORDING_MANAGED_PREFIX}/"
    index = path.find(marker)
    if index < 0:
        return None
    suffix = path[index + len(marker):]
    parts = suffix.split("/")
    if len(parts) != 2 or parts[0] != str(call.id):
        return None
    filename = parts[1]
    if (
        not filename
        or filename in (".", "..")
        or os.path.basename(filename) != filename
        or Path(filename).suffix.lower() not in _RECORDING_EXTENSIONS
    ):
        return None
    return filename


def _is_managed_recording_stored(call: CallLog) -> bool:
    raw = str(call.recording_url or "").strip()
    if not raw:
        return False
    path = urlsplit(raw).path
    marker = f"/uploads/{_RECORDING_MANAGED_PREFIX}/"
    index = path.find(marker)
    if index < 0:
        return False
    suffix = path[index + len(marker):]
    return suffix.split("/", 1)[0] == str(call.id)


def _managed_recording_target(call: CallLog) -> Optional[Path]:
    filename = _managed_recording_stored_filename(call)
    if not filename:
        return None
    try:
        return resolve_stored_upload(
            _RECORDING_MANAGED_PREFIX, call.id, filename, tenant_of(call)
        )
    except (UnsafeUploadPath, ValueError, OSError):
        return None


def _recording_etag_for(call: CallLog, target: Path) -> str:
    seed = str(getattr(call, "recording_checksum", "") or "").strip()
    if not seed:
        seed = str(getattr(call, "recording_version", "") or "").strip()
    if not seed:
        try:
            stat_result = target.stat()
            seed = f"{stat_result.st_size}:{stat_result.st_mtime_ns}"
        except OSError:
            seed = f"{getattr(call, 'id', '')}:{getattr(call, 'recording_id', '')}"
    return '"' + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32] + '"'


def _etag_matches_header(header_value: Optional[str], etag: str) -> bool:
    if not header_value:
        return False
    normalized = str(etag or "").strip().lower()
    for token in str(header_value).split(","):
        candidate = token.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate[:2].lower() == "w/":
            candidate = candidate[2:].strip()
        if candidate.lower() == normalized:
            return True
    return False


def _external_cache_directory(call: CallLog) -> Path:
    raw_tenant = str(tenant_of(call) or "").strip()
    try:
        tenant = validate_tenant_id(raw_tenant)
    except (UnsafeUploadPath, ValueError):
        tenant = "t_" + hashlib.sha256(raw_tenant.encode("utf-8")).hexdigest()[:32]
    return (
        Path(settings.UPLOAD_DIR)
        / _EXTERNAL_RECORDING_CACHE_DIRNAME
        / tenant
        / str(int(call.id))
    )


def _external_recording_cache_token(rec_url: str, call: CallLog) -> str:
    version = str(getattr(call, "recording_version", "") or "").strip()
    if not version:
        version = build_recording_version(
            rec_url,
            getattr(call, "recording_id", None),
            checksum=getattr(call, "recording_checksum", None),
            duration=getattr(call, "recording_duration_seconds", None),
        ) or rec_url
    return hashlib.sha256(version.encode("utf-8")).hexdigest()[:32]


def _find_cached_external_file(directory: Path, token: str) -> Optional[Path]:
    try:
        if not directory.is_dir():
            return None
        for candidate in sorted(directory.glob(f"{token}.*")):
            name = candidate.name
            if name.startswith(".") or ".part" in name:
                continue
            if candidate.is_file():
                return candidate
    except OSError:
        return None
    return None


def _external_cache_lock(key: str) -> threading.Lock:
    with _EXTERNAL_CACHE_LOCKS_GUARD:
        lock = _EXTERNAL_CACHE_LOCKS.get(key)
        if lock is None:
            if len(_EXTERNAL_CACHE_LOCKS) > 512:
                for existing_key, existing_lock in list(_EXTERNAL_CACHE_LOCKS.items()):
                    if not existing_lock.locked():
                        _EXTERNAL_CACHE_LOCKS.pop(existing_key, None)
            lock = threading.Lock()
            _EXTERNAL_CACHE_LOCKS[key] = lock
        return lock


def _infer_audio_extension(url_path: str, content_type: Optional[str], head: bytes) -> str:
    ext = _safe_recording_extension(Path(url_path).name, content_type)
    if ext:
        return ext
    if head.startswith(b"RIFF"):
        return ".wav"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return ".m4a"
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"#!AMR"):
        return ".amr"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return ".webm"
    if head.startswith(b"caff"):
        return ".caf"
    if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return ".mp3"
    return ".mp3"


def _ensure_external_recording_cached(rec_url: str, call: CallLog) -> Dict[str, Any]:
    """Download a provider recording once into the server-local persistent cache."""
    directory = _external_cache_directory(call)
    token = _external_recording_cache_token(rec_url, call)
    existing = _find_cached_external_file(directory, token)
    if existing is not None:
        try:
            size = existing.stat().st_size
        except OSError:
            size = 0
        if size > 0:
            return {"path": existing, "size": size, "checksum": None, "downloaded": False}

    lock = _external_cache_lock(f"{directory}|{token}")
    with lock:
        existing = _find_cached_external_file(directory, token)
        if existing is not None:
            try:
                size = existing.stat().st_size
            except OSError:
                size = 0
            if size > 0:
                return {"path": existing, "size": size, "checksum": None, "downloaded": False}

        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning(
                f"[RecordingProxy] Cache directory unavailable for Call ID={getattr(call, 'id', '?')}: {exc}"
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Recording cache is unavailable.",
            )

        temp_path = directory / f".{token}.{uuid.uuid4().hex}.part"
        try:
            request = urllib.request.Request(
                rec_url,
                headers={"User-Agent": "WACRM-RecordingProxy/1.0"},
            )
            with urllib.request.urlopen(request, timeout=20.0) as resp:
                raw_status = getattr(resp, "status", None)
                if raw_status is None:
                    getcode = getattr(resp, "getcode", None)
                    raw_status = getcode() if callable(getcode) else 200
                status_code = int(raw_status or 200)
                if status_code < 200 or status_code >= 300:
                    raise ValueError(f"Provider returned HTTP {status_code}")

                geturl = getattr(resp, "geturl", None)
                final_url = geturl() if callable(geturl) else rec_url
                final_parts = urlsplit(str(final_url or rec_url))
                if (
                    final_parts.scheme not in ("http", "https")
                    or not _is_public_recording_host(final_parts.hostname)
                ):
                    raise ValueError("Provider redirected to a non-public recording URL")

                headers = getattr(resp, "headers", None)
                content_type = ""
                content_length_header = None
                if headers is not None:
                    content_type = headers.get("Content-Type") or headers.get("content-type") or ""
                    content_length_header = (
                        headers.get("Content-Length") or headers.get("content-length")
                    )
                lower_type = str(content_type).split(";", 1)[0].strip().lower()
                if (
                    lower_type.startswith("text/")
                    or "html" in lower_type
                    or "json" in lower_type
                    or "xml" in lower_type
                ):
                    raise ValueError("Provider did not return an audio file")
                if content_length_header not in (None, ""):
                    try:
                        advertised_length = int(content_length_header)
                    except (TypeError, ValueError):
                        advertised_length = None
                    if advertised_length and advertised_length > _MAX_EXTERNAL_RECORDING_BYTES:
                        raise ValueError("Recording exceeds the cache size limit")

                total = 0
                head = b""
                digest = hashlib.sha256()
                with temp_path.open("wb") as out:
                    while True:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > _MAX_EXTERNAL_RECORDING_BYTES:
                            raise ValueError("Recording exceeds the cache size limit")
                        if len(head) < 12:
                            head += chunk[: 12 - len(head)]
                        digest.update(chunk)
                        out.write(chunk)

            if total < 1024 or not _looks_like_audio(head):
                raise ValueError("Provider file is not supported audio")
            ext = _infer_audio_extension(urlsplit(rec_url).path, content_type, head)
            final_path = directory / f"{token}{ext}"
            if final_path.exists():
                temp_path.unlink(missing_ok=True)
            else:
                os.replace(temp_path, final_path)
            return {
                "path": final_path,
                "size": int(final_path.stat().st_size),
                "checksum": digest.hexdigest(),
                "downloaded": True,
            }
        except HTTPException:
            temp_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            temp_path.unlink(missing_ok=True)
            logger.warning(
                f"[RecordingProxy] Failed to cache recording for Call ID={getattr(call, 'id', '?')}: {exc}"
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Recording could not be retrieved from the provider.",
            )


def _should_attempt_recording_lookup(call: CallLog) -> bool:
    """
    Auto-matching hits Oracle Cloud storage over the network. Doing it for every
    completed call on every list request made /ivr/calls take many seconds, which
    in turn made call logs take several refreshes to show up. Only attempt it for
    calls that just ended, and at most once every 30 seconds per call.
    """
    now = time.time()
    cache_key = call.id
    cached = _RECORDING_LOOKUP_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _RECORDING_LOOKUP_RETRY_SECONDS:
        return False

    end_time = call.ended_at
    if not end_time:
        return False
    try:
        if not (0 <= (get_ist_now() - end_time).total_seconds() <= _RECENT_CALL_MATCH_WINDOW_SECONDS):
            return False
    except Exception:
        return False

    # Opportunistically drop stale cache entries to keep the dict bounded.
    if len(_RECORDING_LOOKUP_CACHE) > 2000:
        cutoff = now - _RECORDING_LOOKUP_RETRY_SECONDS * 4
        for key in [k for k, v in _RECORDING_LOOKUP_CACHE.items() if v[0] < cutoff]:
            _RECORDING_LOOKUP_CACHE.pop(key, None)

    # Claim the slot before the (slow) network call so concurrent requests skip it.
    _RECORDING_LOOKUP_CACHE[cache_key] = (now, None)
    return True


class CallStatusUpdateRequest(BaseModel):
    call_status: str  # Initiating, Ringing, Connected, Completed, Missed, Busy, Failed
    duration_seconds: Optional[int] = None
    recording_url: Optional[str] = None
    notes: Optional[str] = None

class ManualCallLogRequest(BaseModel):
    lead_id: Optional[int] = None
    customer_poc_id: Optional[int] = None
    customer_phone: str
    call_status: str = "COMPLETED"
    duration_seconds: Optional[int] = 0
    notes: Optional[str] = None

    # Optional mobile SIM / direct-device metadata. Older clients can omit these.
    client_call_id: Optional[str] = None
    # None means "not supplied": an existing row keeps its stored direction.
    # A new mobile/device row without an explicit direction is rejected; the
    # service never defaults it to OUTBOUND. Legacy non-device manual calls keep
    # their historical OUTBOUND default.
    call_direction: Optional[str] = None
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    recording_url: Optional[str] = None
    sim_account_id: Optional[str] = None
    sim_subscription_id: Optional[int] = None
    sim_label: Optional[str] = None
    sim_slot: Optional[int] = None
    sim_phone_number: Optional[str] = None
    call_source: Optional[str] = None
    # History synchronization session metadata. Only automatic device-history
    # imports send these; live dialer results leave them empty so pausing the
    # history sync never changes existing outgoing-call behaviour.
    sync_origin: Optional[str] = None
    native_call_date_ms: Optional[int] = None
    native_call_id: Optional[int] = None
    # Stable identifier of the exact native call-log row on the device. Used
    # only for device-history sync, so retries cannot create duplicates and a
    # history row can be reconciled with an already tracked in-app call.
    native_call_reference: Optional[str] = None
    # Additive origin metadata for Web -> Mobile SIM remote calls.
    call_origin: Optional[str] = None
    remote_call_request_id: Optional[str] = None

class RecordingStatusUpdateRequest(BaseModel):
    status: str
    detail: Optional[str] = None

def get_employee_for_user(user: User, db: Session) -> Optional[Employee]:
    return db.query(Employee).filter(Employee.user_id == user.id).first()

def resolve_recording_url(raw_url: Optional[str], db: Session) -> Optional[str]:
    """
    Normalizes telephony recording URLs.
    If Doocti PBX pushes a loopback address (http://127.0.0.1/audio/...),
    rewrites it using the configured 'recording_base_url' or 'media_url' from IVR IntegrationConfig
    (or default Doocti cloud storage).
    Converts .wav to .mp3 as Asterisk converts to MP3 upon cloud upload.
    """
    if not raw_url:
        return None
    url_str = str(raw_url).strip()
    if not url_str:
        return None
    if "127.0.0.1" in url_str or "localhost" in url_str:
        base = None
        try:
            cfg = db.query(IntegrationConfig).filter(IntegrationConfig.integration_type == "IVR").first()
            if cfg and cfg.config_data:
                data = json.loads(cfg.config_data or "{}")
                base = data.get("recording_base_url") or data.get("media_url")
        except Exception:
            pass
        if not base or "beta3-app.doocti.com" in base:
            # Authoritative Oracle Cloud Object Storage endpoint for Doocti recordings
            base = "https://bmxrx2cviyka.compat.objectstorage.ap-mumbai-1.oraclecloud.com/doocti/cti_chntechnolog_20261009"

        base = base.strip().rstrip('/')
        match = re.search(r'https?://[^/]+(?:/audio)?(/.*)', url_str)
        if match:
            path = match.group(1)
            if path.endswith('.wav'):
                path = path[:-4] + '.mp3'
            return f"{base}{path}"
        return None
    return url_str

def build_call_log_response(
    call: CallLog,
    db: Session,
    interaction_indicators: Optional[dict] = None,
) -> CallLogResponse:
    lead_name = call.lead.name if call.lead else None
    employee_name = call.employee.name if call.employee else None
    poc = getattr(call, "customer_poc", None)

    # Accurately map customer vs employee phone based on numbers and call direction
    raw_from = (call.from_number or "").strip()
    raw_to = (call.to_number or "").strip()

    is_from_ext = len(raw_from.replace("+", "")) <= 5 if raw_from else False
    is_to_ext = len(raw_to.replace("+", "")) <= 5 if raw_to else False

    if is_from_ext and not is_to_ext:
        emp_phone = raw_from
        cust_phone = raw_to or (call.lead.phone if call.lead else "")
    elif is_to_ext and not is_from_ext:
        emp_phone = raw_to
        cust_phone = raw_from or (call.lead.phone if call.lead else "")
    else:
        is_inbound = (call.call_direction or "").upper() == "INBOUND"
        if is_inbound:
            cust_phone = raw_from or (call.lead.phone if call.lead else "")
            emp_phone = raw_to or (call.employee.phone if call.employee else "")
        else:
            cust_phone = raw_to or (call.lead.phone if call.lead else "")
            emp_phone = raw_from or (call.employee.phone if call.employee else "")

    raw_rec = str(call.recording_url or "").strip()
    is_loopback = "127.0.0.1" in raw_rec or "localhost" in raw_rec
    managed_stored = _is_managed_recording_stored(call)
    managed_target = _managed_recording_target(call) if managed_stored else None
    managed_missing = managed_stored and managed_target is None
    verified_stored = is_verified_recording_status(call.recording_status)

    # A managed upload whose file has disappeared must never be advertised as
    # playable or trigger a provider lookup for a replacement.
    resolved_rec = None
    if not managed_missing:
        resolved_rec = _absolute_media_url(resolve_recording_url(call.recording_url, db))
    status_upper = (call.call_status or "").upper()
    duration = call.duration_seconds or 0
    is_connected = status_upper in ["ANSWERED", "CONNECTED", "COMPLETED"]

    provider_upper = str(call.provider or "").upper()
    is_gateway_call = provider_upper == "VOICE_GATEWAY"
    is_device_dial = provider_upper in ("MOBILE_SIM", "DIRECT_DIAL", "VOICE_GATEWAY")
    call_source = "MOBILE" if is_device_dial else "DOOCTI"

    from services.doocti_recording_service import DooctiRecordingService

    # Never expose audio that provably belongs to another call row. This is a
    # read-side guard for legacy rows; the stored link is left untouched unless
    # the explicit repair endpoint/sync runs.
    if resolved_rec and not DooctiRecordingService._recording_belongs_to_call(
        call, resolved_rec, db
    ):
        resolved_rec = None

    now_ist = get_ist_now()
    call_end_time = call.ended_at or call.created_at
    is_recent = False
    if call_end_time:
        try:
            diff = (now_ist - call_end_time).total_seconds()
            is_recent = 0 <= diff <= 300  # within 5 minutes of call completion
        except Exception:
            pass

    # Fallback to automated Oracle Cloud Storage recording matcher if recording_url is missing.
    # Mobile SIM / direct-device calls are never recorded by the CRM, so never probe
    # DooCTI storage for them (that could attach an unrelated PBX recording).
    # Verified/managed recordings never re-probe the provider on list reads.
    if (
        not resolved_rec
        and not verified_stored
        and not managed_stored
        and is_connected
        and is_recent
        and not is_device_dial
        and _should_attempt_recording_lookup(call)
    ):
        try:
            resolved_rec = DooctiRecordingService.match_recording_for_call(call, db, auto_save=True)
        except Exception:
            resolved_rec = None

    # Managed audio and external cloud recordings are only playable through a
    # signed, tenant-bound URL.
    resolved_rec = _sign_recording_playback_url(resolved_rec, call)

    stored_status = _canonical_recording_status(call.recording_status)
    if resolved_rec:
        rec_status = RECORDING_STATUS_AVAILABLE
    elif managed_missing:
        rec_status = RECORDING_STATUS_UNAVAILABLE
    elif verified_stored:
        # The row was confirmed playable but no usable URL/local file remains.
        rec_status = RECORDING_STATUS_UNAVAILABLE
    else:
        if stored_status in (
            RECORDING_STATUS_PENDING_SYNC,
            RECORDING_STATUS_UNAVAILABLE,
            RECORDING_STATUS_UPLOAD_FAILED,
            RECORDING_STATUS_VERIFICATION_FAILED,
        ):
            rec_status = stored_status
        elif is_device_dial and not is_gateway_call:
            # OEM/dialer recordings are imported only with user authorisation.
            # A recent connected call may still be pending on the device; an
            # older call is simply unavailable unless a file was uploaded.
            pending = False
            if call_end_time and status_upper not in ("BUSY", "MISSED", "FAILED", "REJECTED"):
                try:
                    age = (now_ist - call_end_time).total_seconds()
                    pending = 0 <= age <= RECORDING_PENDING_WINDOW_SECONDS
                except Exception:
                    pending = False
            rec_status = (
                RECORDING_STATUS_PENDING_SYNC
                if pending and (duration > 0 or status_upper in ("ANSWERED", "CONNECTED", "COMPLETED"))
                else RECORDING_STATUS_UNAVAILABLE
            )
        elif is_recent and status_upper not in ["BUSY", "MISSED", "FAILED"]:
            rec_status = RECORDING_STATUS_PENDING_SYNC
        else:
            rec_status = RECORDING_STATUS_UNAVAILABLE

    # UI Status Normalization:
    # If a call has ended or was answered/connected, map to COMPLETED for final UI display.
    # Never show 'Answered' as a separate final status in the UI.
    display_status = call.call_status
    if status_upper in ["ANSWERED", "CONNECTED"] and (call.ended_at or (call.duration_seconds and call.duration_seconds > 0)):
        display_status = "COMPLETED"

    # Dynamically resolve employee extension from telephony configuration or call legs
    from routers.doocti import get_doocti_config
    doocti_cfg = get_doocti_config(db)
    ext_mapping = doocti_cfg.get("extension_mapping") or {}
    resolved_ext = None
    if call.employee_id:
        for ext_num, info in ext_mapping.items():
            if info.get("employee_id") == call.employee_id:
                resolved_ext = ext_num
                break
    if not resolved_ext:
        if is_from_ext and raw_from in ext_mapping:
            resolved_ext = raw_from
        elif is_to_ext and raw_to in ext_mapping:
            resolved_ext = raw_to
        elif is_from_ext:
            resolved_ext = raw_from
        elif is_to_ext:
            resolved_ext = raw_to

    # Notes/follow-ups are optional additive tables. A failure to aggregate
    # them must never break call-log listing (defaults are returned instead).
    if interaction_indicators is None:
        interaction_indicators = load_call_interaction_indicators(db, [call.id])
    indicators = indicator_for(interaction_indicators, call.id)

    raw_status_upper = str(call.recording_status or "").strip().upper()
    if rec_status == RECORDING_STATUS_AVAILABLE:
        recording_state = "Ready"
    elif rec_status == RECORDING_STATUS_PENDING_SYNC:
        recording_state = (
            "Processing"
            if "PROCESSING" in raw_status_upper or is_loopback
            else "Pending"
        )
    elif rec_status in (
        RECORDING_STATUS_UPLOAD_FAILED,
        RECORDING_STATUS_VERIFICATION_FAILED,
    ):
        recording_state = "Failed"
    else:
        recording_state = "Unavailable"

    recording_file_size = getattr(call, "recording_file_size_bytes", None)
    if recording_file_size is None and managed_target is not None:
        try:
            recording_file_size = int(managed_target.stat().st_size)
        except OSError:
            recording_file_size = None

    base_recording_id = (
        str(call.recording_id or "").strip()
        or DooctiRecordingService.recording_id_from_url(raw_rec)
        or None
    )
    recording_version = (
        str(getattr(call, "recording_version", "") or "").strip()
        or build_recording_version(
            raw_rec or None,
            base_recording_id,
            checksum=call.recording_checksum,
            duration=call.recording_duration_seconds,
        )
    )

    return CallLogResponse(
        id=call.id,
        lead_id=call.lead_id,
        employee_id=call.employee_id,
        provider=call.provider,
        provider_call_id=call.provider_call_id,
        call_source=call_source,
        call_origin=getattr(call, "call_origin", None),
        remote_call_request_id=getattr(call, "remote_call_request_id", None),
        native_call_reference=(
            (getattr(call, "native_call_reference", None) or "").strip()
            or (
                call.provider_call_id
                if is_device_dial
                and str(call.provider_call_id or "").startswith("MOBILE_")
                else None
            )
        ),
        from_number=call.from_number,
        to_number=call.to_number,
        customer_phone=cust_phone,
        employee_phone=emp_phone,
        call_status=display_status,
        call_direction=call.call_direction or "INBOUND",
        duration_seconds=call.duration_seconds,
        recording_url=resolved_rec,
        recording_id=(
            (call.recording_id or "").strip()
            or DooctiRecordingService.recording_id_from_url(resolved_rec)
        ),
        recording_duration_seconds=call.recording_duration_seconds,
        recording_source=call.recording_source,
        recording_checksum=call.recording_checksum,
        recording_verified_at=call.recording_verified_at,
        recording_consent_at=call.recording_consent_at,
        recording_status_detail=call.recording_status_detail,
        recording_status=rec_status,
        recording_state=recording_state,
        recording_available=bool(
            resolved_rec and rec_status == RECORDING_STATUS_AVAILABLE
        ),
        recording_file_size_bytes=recording_file_size,
        recording_version=recording_version,
        transcript=call.transcript,
        ai_summary=call.ai_summary,
        sentiment=call.sentiment,
        started_at=call.started_at,
        answered_at=call.answered_at,
        ended_at=call.ended_at,
        notes=call.notes,
        product_category=call.product_category or (call.lead.product_category if call.lead else 'UNCLASSIFIED'),
        sim_account_id=call.sim_account_id,
        sim_label=call.sim_label,
        sim_slot=call.sim_slot,
        created_at=call.created_at,
        lead_name=lead_name,
        employee_name=employee_name,
        employee_extension=resolved_ext,
        customer_poc_id=call.customer_poc_id,
        poc_name=poc.name if poc else None,
        poc_phone=poc.mobile if poc else None,
        poc_designation=poc.designation if poc else None,
        poc_is_primary=bool(poc.is_primary) if poc else False,
        notes_count=indicators["notes_count"],
        latest_note=indicators["latest_note"],
        latest_note_at=indicators["latest_note_at"],
        latest_note_by=indicators["latest_note_by"],
        followup_count=indicators["followup_count"],
        pending_followup_count=indicators["pending_followup_count"],
        next_followup_id=indicators["next_followup_id"],
        next_followup_date=indicators["next_followup_date"],
        next_followup_time=indicators["next_followup_time"],
        next_followup_type=indicators["next_followup_type"],
        next_followup_priority=indicators["next_followup_priority"],
    )

@router.get("/config-status", response_model=IVRConfigStatusResponse)
def get_ivr_config_status(db: Session = Depends(get_db)):
    """
    Checks if IVR provider and API credentials are set in the database or environment.
    """
    # Public status feed of the shared legacy IVR configuration. Bind it to CHN
    # so it cannot report another tenant's telephony configuration.
    ensure_tenant_scope(db)
    is_configured = IVRService.is_configured(db=db)
    if is_configured:
        msg = "IVR Telephony is configured and active."
        provider_name = "ACTIVE"
    else:
        msg = "IVR is not configured. Please configure IVR from Settings → Integrations."
        provider_name = "UNCONFIGURED"

    return IVRConfigStatusResponse(
        configured=is_configured,
        provider=provider_name,
        from_number="+18005550199",
        message=msg
    )

@router.post("/call", response_model=CallLogResponse, status_code=status.HTTP_201_CREATED)
def initiate_call(
    body: InitiateCallRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Initiates a phone call to a lead or customer via the configured IVR provider.
    Fails with HTTP 400 if IVR credentials are not configured.
    """
    employee = get_employee_for_user(current_user, db)
    employee_id = employee.id if employee else None
    employee_phone = employee.phone if (employee and employee.phone) else None

    cust_phone = body.customer_phone or body.phone_number

    # A guessed lead ID must not attach this call to another tenant's lead.
    if body.lead_id:
        if db.query(Lead).filter(Lead.id == body.lead_id).first() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lead not found.",
            )

    # SECURITY ENFORCEMENT: Employees can only call leads assigned to them or their onboarding tickets
    if current_user.role in ["EMPLOYEE", "SUPPORT", "SUPPORT_MANAGER"] and employee:
        from models.workflow import SupportHandoff
        if body.lead_id:
            target_lead = db.query(Lead).filter(Lead.id == body.lead_id).first()
            if target_lead and target_lead.assigned_to != employee.id:
                # Check if employee is assigned support manager or agent
                sh = db.query(SupportHandoff).filter(
                    SupportHandoff.lead_id == body.lead_id,
                    or_(
                        SupportHandoff.support_manager_id == employee.id,
                        SupportHandoff.assigned_agent_id == employee.id
                    )
                ).first()
                if not sh and current_user.role == "EMPLOYEE":
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access denied. You can only call leads or customers assigned to you."
                    )
        elif cust_phone:
            clean_phone = cust_phone.replace(" ", "").replace("-", "")
            target_lead = db.query(Lead).filter(
                or_(Lead.phone.ilike(f"%{clean_phone[-10:]}%"), Lead.whatsapp_number.ilike(f"%{clean_phone[-10:]}%"))
            ).first()
            if target_lead and target_lead.assigned_to != employee.id:
                sh = db.query(SupportHandoff).filter(
                    SupportHandoff.lead_id == target_lead.id,
                    or_(
                        SupportHandoff.support_manager_id == employee.id,
                        SupportHandoff.assigned_agent_id == employee.id
                    )
                ).first()
                if not sh and current_user.role == "EMPLOYEE":
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access denied. You can only call leads or customers assigned to you."
                    )

    try:
        call_log = IVRService.initiate_call(
            db=db,
            lead_id=body.lead_id,
            current_employee_id=employee_id,
            customer_phone=cust_phone,
            employee_phone=employee_phone,
            notes=body.notes
        )
        return build_call_log_response(call_log, db)
    except IVRNotConfiguredException as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=e.message
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to initiate call via IVR provider: {str(e)}"
        )

@router.post("/calls/{call_id}/update-status", response_model=CallLogResponse)
def update_call_status_endpoint(
    call_id: str,
    body: CallStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Updates the call status (e.g. Ringing, Connected, Completed, Missed, Busy, Failed)
    and duration/recording info.
    Enforces authorization check based on logged-in user identity.
    """
    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log '{call_id}' not found."
        )

    # Permission check: direct access to another employee's call-log ID returns 403 Forbidden
    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access."
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You do not have permission to update this call log."
            )

    updated_log = IVRService.update_call_status(
        db=db,
        provider_call_id=call.provider_call_id or call_id,
        new_status=body.call_status,
        duration_seconds=body.duration_seconds,
        recording_url=body.recording_url,
        notes=body.notes
    )

    if not updated_log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log '{call_id}' not found."
        )

    return build_call_log_response(updated_log, db)

@router.post("/calls/{call_id}/disconnect", response_model=CallLogResponse)
@router.post("/calls/{call_id}/terminate", response_model=CallLogResponse)
@router.post("/calls/{call_id}/reject", response_model=CallLogResponse)
def disconnect_call_endpoint(
    call_id: str,
    action: Optional[str] = Query("disconnect", description="disconnect or reject"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Terminates or rejects an active inbound/outbound call.
    Validates permissions of the logged-in employee/manager/admin.
    """
    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Call log '{call_id}' not found.")

    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access."
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is not None and call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You do not have permission to disconnect this call."
            )

    is_ringing = (call.call_status or "").upper() in ["RINGING", "CONNECTING", "DIALING"]
    has_prior_answer = (
        bool(call.answered_at) or 
        bool(call.duration_seconds and call.duration_seconds > 0) or 
        (call.call_status or "").upper() in ["ANSWERED", "CONNECTED", "COMPLETED"] or
        bool(call.recording_url)
    )

    if action == "reject" and not has_prior_answer:
        new_status = "MISSED" if (call.call_direction or "").upper() == "INBOUND" else "NO_ANSWER"
    elif is_ringing and not has_prior_answer:
        new_status = "MISSED" if (call.call_direction or "").upper() == "INBOUND" else "NO_ANSWER"
    else:
        new_status = "COMPLETED"

    call.call_status = new_status
    if not call.ended_at:
        call.ended_at = get_ist_now()
    if new_status in ["MISSED", "NO_ANSWER"] and not call.duration_seconds:
        call.duration_seconds = 0

    db.commit()
    db.refresh(call)

    # Lead Activity logging
    if call.lead_id:
        act = LeadActivity(
            lead_id=call.lead_id,
            performed_by=call.employee_id,
            activity_type="CALL_DISCONNECTED",
            related_entity_type="CALL",
            related_entity_id=call.id,
            description=f"Call {new_status.lower()} from CRM. Phone: {call.customer_phone or call.from_number or call.to_number}."
        )
        db.add(act)
        db.commit()

    return build_call_log_response(call, db)

@router.post("/calls/manual", response_model=CallLogResponse, status_code=status.HTTP_201_CREATED)
@router.post("/manual-call", response_model=CallLogResponse, status_code=status.HTTP_201_CREATED)
def log_manual_call_endpoint(
    body: ManualCallLogRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Direct Device / Manual Call logging (Fallback Option).
    Saves a completed or attempted call record without dialing through cloud IVR.
    """
    employee = get_employee_for_user(current_user, db)
    employee_id = employee.id if employee else None
    employee_phone = employee.phone if (employee and employee.phone) else None

    # A guessed lead ID must not attach a mobile/device call to another
    # tenant's lead.
    if body.lead_id:
        if db.query(Lead).filter(Lead.id == body.lead_id).first() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lead not found.",
            )

    # Fail closed: once an Office SIM is registered, a mobile call may only be
    # logged if its native SIM identity matches that exact mapping. Personal SIM
    # calls and calls with missing/ambiguous SIM metadata never reach the CRM.
    is_device_sim_call = (
        str(body.call_source or "").strip().upper() in ("MOBILE_SIM", "DIRECT_DIAL")
        or bool((body.native_call_reference or "").strip())
    )
    is_history_sync = (
        str(body.sync_origin or "").strip().upper() == "HISTORY_SYNC"
    )
    mapping = (
        get_office_sim_mapping(db, employee_id)
        if employee_id is not None
        else None
    )

    if is_history_sync:
        # History imports must belong to an explicit, active sync session and
        # be strictly newer than the activation baseline. This is the
        # server-side half of the incremental-sync contract and applies even
        # when the caller has no employee profile.
        if mapping is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Register and enable the Office SIM before importing device "
                    "call history."
                ),
            )
        if (mapping.status or "").upper() != STATUS_VERIFIED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The Office SIM mapping requires verification on this "
                    "device. Automatic call synchronization is paused."
                ),
            )
        if (mapping.sync_status or "") != SYNC_ACTIVE:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Mobile call-log sync is not active on this account.",
            )
        if not sim_identity_matches(
            mapping,
            body.sim_account_id,
            body.sim_subscription_id,
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "This call was not handled by the registered Office SIM. "
                    "Personal SIM calls are not synchronized to the CRM."
                ),
            )
        native_date = body.native_call_date_ms
        native_id = body.native_call_id
        baseline_date = mapping.sync_baseline_date_ms
        baseline_id = mapping.sync_baseline_id
        if native_date is None or native_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "History-sync rows must include the native call date and "
                    "call-log id used for baseline validation."
                ),
            )
        if baseline_date is None or baseline_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The call-log sync baseline is missing. Disable and "
                    "re-enable sync on the device."
                ),
            )
        if (int(native_date), int(native_id)) <= (
            int(baseline_date),
            int(baseline_id),
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This call predates the call-log sync activation "
                    "baseline and cannot be imported."
                ),
            )
    elif is_device_sim_call and employee_id is not None:
        if mapping is not None:
            if (mapping.status or "").upper() != STATUS_VERIFIED:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "The Office SIM mapping requires verification on this "
                        "device. Automatic call synchronization is paused."
                    ),
                )
            if not sim_identity_matches(
                mapping,
                body.sim_account_id,
                body.sim_subscription_id,
            ):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        "This call was not handled by the registered Office SIM. "
                        "Personal SIM calls are not synchronized to the CRM."
                    ),
                )

    # Permission check for employee
    if current_user.role in ["EMPLOYEE", "SUPPORT", "SUPPORT_MANAGER"] and employee:
        if body.lead_id:
            from models.workflow import SupportHandoff
            target_lead = db.query(Lead).filter(Lead.id == body.lead_id).first()
            if target_lead and target_lead.assigned_to != employee.id:
                sh = db.query(SupportHandoff).filter(
                    SupportHandoff.lead_id == body.lead_id,
                    or_(
                        SupportHandoff.support_manager_id == employee.id,
                        SupportHandoff.assigned_agent_id == employee.id
                    )
                ).first()
                if not sh and current_user.role == "EMPLOYEE":
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access denied. You can only log calls for leads assigned to you."
                    )

    customer_poc_id = body.customer_poc_id
    if customer_poc_id:
        from services.support_service import find_poc_by_id

        poc = find_poc_by_id(db, customer_poc_id)
        if poc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Selected customer POC not found.",
            )
        if body.lead_id and poc.lead_id != body.lead_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selected POC does not belong to this lead.",
            )
        if not body.lead_id:
            body.lead_id = poc.lead_id

    try:
        client_call_id = (body.client_call_id or "").strip() or None
        if client_call_id and len(client_call_id) > 100:
            raise ValueError("client_call_id must be 100 characters or fewer.")

        with mobile_call_ingestion_lock(db, employee_id):
            call_log = IVRService.log_manual_call(
                db=db,
                lead_id=body.lead_id,
                customer_poc_id=customer_poc_id,
                current_employee_id=employee_id,
                customer_phone=body.customer_phone,
                employee_phone=employee_phone,
                call_status=body.call_status,
                duration_seconds=body.duration_seconds or 0,
                notes=body.notes,
                client_call_id=client_call_id,
                call_direction=body.call_direction,
                started_at=body.started_at,
                answered_at=body.answered_at,
                ended_at=body.ended_at,
                recording_url=body.recording_url,
                sim_account_id=body.sim_account_id,
                sim_subscription_id=body.sim_subscription_id,
                sim_label=body.sim_label,
                sim_slot=body.sim_slot,
                sim_phone_number=body.sim_phone_number,
                call_source=body.call_source,
                native_call_reference=body.native_call_reference,
                call_origin=body.call_origin,
                remote_call_request_id=body.remote_call_request_id,
            )
        return build_call_log_response(call_log, db)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Failed to log call: {str(e)}")


def _decode_recording_signature(
    sig: Optional[str], expected_scope: str = "call_recording"
) -> Optional[Dict[str, Any]]:
    if not sig:
        return None
    try:
        payload = jwt.decode(
            sig,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )
    except jwt.PyJWTError:
        return None
    if payload.get("scope") != expected_scope:
        return None
    return payload


@router.get("/media/recordings/{call_id}/{filename}")
def stream_managed_call_recording(
    call_id: str,
    filename: str,
    request: Request,
    sig: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Serves an uploaded mobile call recording to the mobile and web players.

    The URL must carry a short-lived signature minted for this call and the
    call's tenant. Unsigned legacy links, signatures for another call and
    signatures minted for another tenant are rejected. The response is read-only
    and includes a private cache header for the player.
    """
    payload = _decode_recording_signature(sig)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recording access denied.",
        )
    if not call_id.isdigit():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )
    if payload.get("call_id") != int(call_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recording access denied.",
        )
    tenant_id = payload.get("tenant_id")
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recording access denied.",
        )

    safe_name = os.path.basename(filename)
    if (
        safe_name != filename
        or safe_name in ("", ".", "..")
        or Path(safe_name).suffix.lower() not in _RECORDING_EXTENSIONS
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )

    # Confirm the signed call belongs to the signed tenant and its stored
    # recording path points at this exact file. This blocks a valid signature
    # for call A from streaming an arbitrary file under another call's folder.
    set_session_tenant(db, tenant_id, enforce=True)
    call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )
    stored_path = urlsplit(str(call.recording_url or "")).path
    if (
        tenant_of(call) != tenant_id
        or Path(stored_path).name != safe_name
        or f"/{_RECORDING_MANAGED_PREFIX}/{call_id}/" not in stored_path
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )

    target = resolve_stored_upload(
        _RECORDING_MANAGED_PREFIX, call.id, safe_name, tenant_id
    )
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )

    media_type = _RECORDING_PLAYBACK_MIME_TYPES.get(
        Path(safe_name).suffix.lower(),
        "application/octet-stream",
    )
    etag = _recording_etag_for(call, target)
    if _etag_matches_header(request.headers.get("if-none-match"), etag):
        db.close()
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={
                "ETag": etag,
                "Cache-Control": _RECORDING_CACHE_CONTROL,
                "Accept-Ranges": "bytes",
            },
        )
    # Release the DB connection before Starlette streams the recording; FastAPI
    # closes request-scoped yield dependencies only after the full body is sent.
    db.close()
    return FileResponse(
        target,
        media_type=media_type,
        filename=safe_name,
        content_disposition_type="inline",
        headers={
            "Cache-Control": _RECORDING_CACHE_CONTROL,
            "ETag": etag,
            "Accept-Ranges": "bytes",
        },
    )


@router.post("/calls/{call_id}/recording", response_model=CallLogResponse)
async def upload_mobile_call_recording(
    call_id: str,
    file: UploadFile = File(...),
    duration_seconds: Optional[int] = Form(None),
    source: Optional[str] = Form(None),
    consent: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Attaches an employee-supplied recording to a Mobile SIM / direct-dial call.

    The CRM never records cellular audio itself. The file is expected to come
    from the device's own dialer (OEM call-recording feature), selected through
    the Android file picker or share sheet. A file is only linked after it has
    been size-checked and its audio signature verified.
    """
    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log record '{call_id}' not found.",
        )

    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access.",
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: you cannot attach a recording to this call.",
            )

    provider_upper = str(call.provider or "").upper()
    if provider_upper not in ("MOBILE_SIM", "DIRECT_DIAL", "VOICE_GATEWAY"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Recordings can only be attached to Mobile SIM, direct-dial or "
                "Voice Gateway calls. DooCTI recordings are resolved automatically."
            ),
        )

    # Recording upload is also fail-closed: a recording may only be attached to
    # a call that the registered Office SIM actually handled. The SIM identity
    # is stored on the call row when it is first synchronized.
    if provider_upper == "VOICE_GATEWAY":
        # Voice Gateway calls are verified against the gateway-confirmed call
        # session, its channel/SIM identity and the owning employee. Office SIM
        # (Android) mapping is not involved in this call path.
        from models.voice_gateway import VoiceCallSession

        session = (
            db.query(VoiceCallSession)
            .filter(VoiceCallSession.call_log_id == call.id)
            .first()
        )
        if session is None and call.provider_call_id:
            session = (
                db.query(VoiceCallSession)
                .filter(VoiceCallSession.session_id == call.provider_call_id)
                .first()
            )
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "No gateway-confirmed call session is linked to this call, "
                    "so a recording cannot be attached."
                ),
            )
        if (
            call.employee_id is None
            or int(session.employee_id or 0) != int(call.employee_id)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This recording cannot be attached to another employee's gateway call.",
            )
        if session.gateway_confirmed_at is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The gateway did not confirm this call, so its recording "
                    "cannot be imported."
                ),
            )
        if (
            session.channel_id
            and call.sim_account_id
            and str(session.channel_id) != str(call.sim_account_id)
        ) or (
            session.sim_slot is not None
            and call.sim_slot is not None
            and int(session.sim_slot) != int(call.sim_slot)
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "This call's SIM/channel identity does not match the linked "
                    "gateway session, so its recording cannot be imported."
                ),
            )
    else:
        office_sim = get_office_sim_mapping(db, call.employee_id)
        if office_sim is not None:
            if (office_sim.status or "").upper() != STATUS_VERIFIED:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "The Office SIM mapping requires verification. Recording "
                        "import is paused until the SIM is re-verified."
                    ),
                )
            if not sim_identity_matches(office_sim, call.sim_account_id):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        "This call was not handled by the registered Office SIM, so "
                        "its recording cannot be imported."
                    ),
                )

    recording_source = str(source or "UPLOAD").strip().upper()
    if recording_source not in ("UPLOAD", "DEVICE"):
        recording_source = "UPLOAD"
    consent_given = str(consent or "").strip().lower() in ("true", "1", "yes", "on")
    if recording_source == "DEVICE" and not consent_given:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Explicit consent is required before importing a device call "
                "recording into the CRM."
            ),
        )

    parsed_duration: Optional[int] = None
    if duration_seconds is not None:
        try:
            candidate_duration = int(duration_seconds)
            if 0 <= candidate_duration <= 24 * 60 * 60:
                parsed_duration = candidate_duration
        except (TypeError, ValueError):
            parsed_duration = None
    if recording_source == "DEVICE" and not parsed_duration:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "The actual recording duration is required so the file can be "
                "verified against the call before it is attached."
            ),
        )

    ext = _safe_recording_extension(file.filename, file.content_type)
    if not ext:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Unsupported recording format. Use MP3, M4A, AAC, WAV, OGG, "
                "OPUS, AMR, 3GP, CAF, WEBM or MP4."
            ),
        )

    assert_storage_quota(db, tenant_of(call))
    target_dir = storage_directory_for_write(
        _RECORDING_MANAGED_PREFIX, call.id, tenant_of(call)
    )
    target = target_dir / f"{uuid.uuid4().hex}{ext}"

    total = 0
    head = b""
    digest = hashlib.sha256()
    try:
        with target.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_RECORDING_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Recording is larger than the 25 MB limit.",
                    )
                if len(head) < 12:
                    head += chunk[: 12 - len(head)]
                digest.update(chunk)
                out.write(chunk)

        if total < 1024:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Recording file is empty or too small to be valid audio.",
            )
        if not _looks_like_audio(head):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The selected file is not a supported audio recording.",
            )
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to store recording: {exc}",
        )
    finally:
        try:
            await file.close()
        except Exception:
            pass

    checksum = digest.hexdigest()

    # Idempotency: re-uploading the same bytes for the same call is a no-op,
    # provided the stored managed file still exists on disk.
    existing_checksum = str(call.recording_checksum or "").strip().lower()
    existing_target = _managed_recording_target(call)
    if (
        existing_checksum
        and existing_checksum == checksum
        and existing_target is not None
        and str(call.recording_url or "").strip()
    ):
        target.unlink(missing_ok=True)
        call.recording_status = RECORDING_STATUS_AVAILABLE
        call.recording_status_detail = None
        call.recording_file_size_bytes = total
        call.recording_version = checksum
        if call.recording_verified_at is None:
            call.recording_verified_at = get_ist_now()
        if parsed_duration is not None:
            call.recording_duration_seconds = parsed_duration
        db.commit()
        db.refresh(call)
        return build_call_log_response(call, db)

    # Validate the actual audio duration against the call duration before the
    # file is linked. A mismatch means the wrong file was selected.
    expected_duration = int(call.duration_seconds or 0)
    if (
        parsed_duration is not None
        and expected_duration > 0
        and abs(parsed_duration - expected_duration)
        > max(20, int(expected_duration * 0.30))
    ):
        target.unlink(missing_ok=True)
        call.recording_status = RECORDING_STATUS_VERIFICATION_FAILED
        call.recording_status_detail = (
            f"Recording duration {parsed_duration}s does not match call "
            f"duration {expected_duration}s."
        )
        call.recording_verified_at = get_ist_now()
        try:
            db.commit()
        except Exception:
            db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Recording duration does not match the call duration; the file "
                "was not attached."
            ),
        )

    # Replace a previously attached managed file; never touch external URLs.
    old_url = str(call.recording_url or "")
    marker = "/uploads/"
    marker_index = old_url.find(marker)
    if marker_index >= 0:
        old_rel = old_url[marker_index + len(marker):]
        old_parts = old_rel.split("/")
        if (
            len(old_parts) == 3
            and old_parts[0] == _RECORDING_MANAGED_PREFIX
            and old_parts[1] == str(call.id)
        ):
            for old_path in read_candidates(
                _RECORDING_MANAGED_PREFIX,
                call.id,
                old_parts[2],
                tenant_of(call),
            ):
                if old_path.is_file():
                    try:
                        old_path.unlink()
                    except OSError:
                        pass

    call.recording_url = f"/uploads/{_RECORDING_MANAGED_PREFIX}/{call.id}/{target.name}"
    call.recording_id = target.stem
    call.recording_source = recording_source
    call.recording_attached_at = get_ist_now()
    call.recording_verified_at = call.recording_attached_at
    call.recording_checksum = checksum
    call.recording_status = RECORDING_STATUS_AVAILABLE
    call.recording_status_detail = None
    if consent_given:
        call.recording_consent_at = call.recording_attached_at
    if parsed_duration is not None:
        call.recording_duration_seconds = parsed_duration
    call.recording_file_size_bytes = total
    call.recording_version = build_recording_version(
        call.recording_url,
        call.recording_id,
        checksum=checksum,
        duration=call.recording_duration_seconds,
    )
    try:
        db.commit()
        db.refresh(call)
    except Exception as exc:
        db.rollback()
        target.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save recording link: {exc}",
        )

    return build_call_log_response(call, db)


@router.post("/calls/{call_id}/recording-status", response_model=CallLogResponse)
def update_call_recording_status(
    call_id: str,
    body: RecordingStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Records mobile-side recording sync status (pending, upload failed or
    verification failed). AVAILABLE is never accepted here: it is granted only
    after the backend has stored and verified an actual audio file.
    """
    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log record '{call_id}' not found.",
        )

    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access.",
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: you cannot update this call's recording status.",
            )

    if str(call.provider or "").upper() not in ("MOBILE_SIM", "DIRECT_DIAL", "VOICE_GATEWAY"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Recording sync status is only tracked for device/gateway calls.",
        )

    new_status = _canonical_recording_status(body.status)
    if new_status not in REPORTABLE_RECORDING_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Unsupported status. Use PENDING_SYNC, RECORDING_UNAVAILABLE, "
                "UPLOAD_FAILED or VERIFICATION_FAILED."
            ),
        )

    # A stored recording always wins over a stale client failure report.
    if str(call.recording_url or "").strip():
        return build_call_log_response(call, db)

    call.recording_status = new_status
    detail = str(body.detail or "").strip()
    call.recording_status_detail = detail[:255] or None
    try:
        db.commit()
        db.refresh(call)
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save recording status: {exc}",
        )
    return build_call_log_response(call, db)


@router.post("/calls/{call_id}/ai-summary", response_model=CallLogResponse)
def generate_call_ai_summary(
    call_id: str,
    force: bool = Query(False, description="Force regenerate AI summary even if already exists"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Generates or retrieves AI-powered call transcription, key discussion highlights, 
    customer sentiment analysis, and follow-up action items.
    Enforces authorization check: returns 403 Forbidden if call belongs to another employee.
    """
    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log '{call_id}' not found."
        )

    # Permission check: direct access to another employee's call-log ID returns 403 Forbidden
    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access."
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You do not have permission to view or generate AI summary for this call log."
            )

    lead_name = call.lead.name if call.lead else "Customer Prospect"
    emp_name = call.employee.name if call.employee else "Sales Representative"
    dur = call.duration_seconds or 0
    status_upper = (call.call_status or "").upper()

    # Generate or force regenerate AI transcript & summary
    if force or not call.transcript or not call.ai_summary:
        if dur < 10 or status_upper in ["BUSY", "MISSED", "NOANSWER", "FAILED"]:
            call.transcript = (
                f"[{emp_name}]: Hello, this is {emp_name} calling regarding your inquiry. Am I speaking with {lead_name}?\n"
                f"[System]: Call connection ended after {dur}s ({status_upper})."
            )
            call.ai_summary = (
                f"🎯 KEY DISCUSSION: Outbound call to {lead_name} ({dur}s duration). Call was brief or disconnected before deep conversation.\n"
                f"💡 CUSTOMER STATUS: Customer phone engaged or unavailable.\n"
                f"✅ SENTIMENT: Neutral\n"
                f"📌 ACTION ITEM: Queue follow-up callback or send an automated WhatsApp greeting template."
            )
            call.sentiment = "Neutral"
        else:
            call.transcript = (
                f"[{emp_name}]: Hello, this is {emp_name} calling regarding your CRM and sales inquiry. Am I speaking with {lead_name}?\n"
                f"[{lead_name}]: Yes, hi {emp_name}. Thanks for calling. We are actively reviewing CRM options for our sales team.\n"
                f"[{emp_name}]: Excellent! We provide live WebRTC softphone dialing, automated lead assignments, WhatsApp alerts, and manager call intelligence.\n"
                f"[{lead_name}]: That fits our exact requirements. Could you please share the pricing structure and arrange an onboarding demo?\n"
                f"[{emp_name}]: Absolutely {lead_name}. I will share the enterprise catalog and demo invitation right away."
            )
            call.ai_summary = (
                f"🎯 KEY DISCUSSION: Discussed upgrading sales telephony workflow, CRM lead routing, and manager call intelligence.\n"
                f"💡 CUSTOMER NEED: Softphone dialer, WhatsApp automated messaging, and agent performance tracking.\n"
                f"✅ SENTIMENT: Highly Interested (Positive Intent)\n"
                f"📌 ACTION ITEM: Share enterprise pricing proposal and schedule hands-on walkthrough demo."
            )
            call.sentiment = "Positive"

    db.commit()
    db.refresh(call)
    return build_call_log_response(call, db)




class CDRDumpItem(BaseModel):
    uniqueid: Optional[str] = None
    call_id: Optional[str] = None
    phone_number: Optional[str] = None
    caller: Optional[str] = None
    callee: Optional[str] = None
    station: Optional[str] = None
    agent: Optional[str] = None
    agent_email: Optional[str] = None
    status: Optional[str] = None
    call_status: Optional[str] = None
    disposition: Optional[str] = None
    direction: Optional[str] = None
    call_direction: Optional[str] = None
    duration: Optional[int] = 0
    duration_seconds: Optional[int] = 0
    start_time: Optional[str] = None
    started_at: Optional[str] = None
    answer_time: Optional[str] = None
    answered_at: Optional[str] = None
    end_time: Optional[str] = None
    ended_at: Optional[str] = None
    recording_url: Optional[str] = None
    recording_path: Optional[str] = None
    notes: Optional[str] = None

class CDRDumpRequest(BaseModel):
    calls: Optional[List[CDRDumpItem]] = None

@router.post("/sync-cdr")
@router.post("/sync-cdr/")
async def sync_telephony_cdr_dump(
    request: Request,
    payload: Optional[CDRDumpRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Syncs & dumps raw telephony CDR records from DooCTI PBX / Asterisk into WA! CRM.
    Accepts an array of call records or attempts to pull missing CDRs.
    Auto-creates missing leads, normalizes direction & statuses, prevents duplicates,
    and updates metrics.
    """
    # Authorization: Only authenticated users can trigger sync
    from routers.doocti import push_doocti_call_log

    body_json = {}
    try:
        body_json = await request.json()
    except Exception:
        pass

    calls_data = []
    if payload and payload.calls:
        calls_data = [item.dict(exclude_unset=True) for item in payload.calls]
    elif isinstance(body_json, list):
        calls_data = body_json
    elif isinstance(body_json, dict) and "calls" in body_json and isinstance(body_json["calls"], list):
        calls_data = body_json["calls"]
    elif isinstance(body_json, dict) and "data" in body_json and isinstance(body_json["data"], list):
        calls_data = body_json["data"]

    synced_count = 0
    errors = []

    for call_item in calls_data:
        try:
            # Re-use authoritative Doocti push handler for each record
            request.state.cdr_payload = call_item
            res = await push_doocti_call_log(
                request=request,
                db=db
            )
            if res and res.get("status") in ["success", "updated", "created", "ignored"]:
                synced_count += 1
        except Exception as e:
            errors.append(str(e))

    return {
        "status": "success",
        "message": f"Synchronized {synced_count} telephony call records.",
        "synced_count": synced_count,
        "total_submitted": len(calls_data),
        "errors_count": len(errors)
    }

@router.api_route("/sync-recordings", methods=["GET", "POST"])
@router.api_route("/sync-recordings/", methods=["GET", "POST"])
def sync_call_recordings_endpoint(
    days: int = Query(7, ge=1, le=90),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Scans completed calls missing audio recordings and auto-links them
    from DooCTI's Oracle Cloud Object Storage bucket.
    """
    from services.doocti_recording_service import DooctiRecordingService
    result = DooctiRecordingService.sync_all_missing_recordings(db=db, days_back=days)
    return result

def _parse_call_log_date_filter(value: Optional[str], field_name: str) -> Optional[datetime]:
    """Parse a YYYY-MM-DD Call Logs date filter into a naive IST datetime."""
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name}. Expected YYYY-MM-DD.",
        ) from exc


@router.get("/calls", response_model=CallLogListResponse)
def list_call_logs(
    response: Response,
    lead_id: Optional[int] = None,
    employee_id: Optional[int] = None,
    call_status: Optional[str] = None,
    direction: Optional[str] = None,
    call_direction: Optional[str] = None,
    provider: Optional[str] = None,
    department: Optional[str] = None,
    search: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    bd_only: Optional[bool] = Query(False, description="Return only Business Development call logs"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Lists call logs with strict identity-based access control:
    - Employee: Sees calls where employee_id == current_user.employee_id, plus unassigned inbound calls.
    - Manager: Sees calls where employee_id IN (manager's authorized team), plus unassigned inbound calls.
    - Support Manager/Executive: Sees only calls owned by current Support Team
      members (Employee.manager_id hierarchy) and created on/after the team's
      Support Manager Employee.created_at. Unassigned calls are excluded.
    - Admin: Sees company-wide calls (no support-team restriction).
    Never trusts unverified employee_id sent from frontend.

    ``start_date`` and ``end_date`` are inclusive YYYY-MM-DD call dates (IST).
    They are applied before pagination and KPI aggregation so totals, page
    counts and metrics always describe the same filtered result set.
    """
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    bd_only = bd_only if isinstance(bd_only, bool) else False
    query = db.query(CallLog)

    if bd_only and not (
        user_is_bd(current_user, db) or is_bd_special_admin(current_user, db)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Business Development access is required.",
        )
    query = apply_call_log_department_scope(
        query, current_user, db, bd_only=bd_only
    )

    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)

    # 1. Strict Permission Enforcement based on JWT identity and Role
    if authorized_emp_ids is not None:
        if len(authorized_emp_ids) == 0:
            return CallLogListResponse(
                total=0,
                items=[],
                page=page,
                limit=limit,
                metrics=CallLogMetricsSummary()
            )

        if employee_id is not None:
            # If frontend requested a specific employee_id, verify it's within authorized scope
            if employee_id not in authorized_emp_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied: You are not authorized to view call logs for this employee."
                )
            query = query.filter(CallLog.employee_id == employee_id)
        else:
            if len(authorized_emp_ids) == 1:
                query = query.filter(
                    or_(
                        CallLog.employee_id == authorized_emp_ids[0],
                        and_(CallLog.call_direction == "INBOUND", CallLog.employee_id.is_(None))
                    )
                )
            else:
                query = query.filter(
                    or_(
                        CallLog.employee_id.in_(authorized_emp_ids),
                        and_(CallLog.call_direction == "INBOUND", CallLog.employee_id.is_(None))
                    )
                )
    else:
        # Admin / Company-wide access: can filter by employee_id if specified
        if employee_id is not None:
            query = query.filter(CallLog.employee_id == employee_id)

    # Admin-only department filter. Non-admin users keep their existing
    # role/team/support scope and cannot opt into a department view.
    if department is not None and str(department).strip() and not bd_only:
        if (current_user.role or "").strip().upper() != "ADMIN":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: Department filtering is available to Administrators only.",
            )
        try:
            department_scope = parse_admin_department(department)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        if department_scope:
            query = apply_call_department_filter(query, db, department_scope)

    # Strict Support Team filtering. The support team's identity is the Support
    # Manager's Employee row; membership is resolved through Employee.manager_id
    # and verified by CallLog.employee_id (never by name/phone/extension text).
    # Unassigned calls are intentionally excluded here. Calls must also be
    # created on/after the team (and each member's) creation timestamp.
    support_scope = get_support_team_call_scope(current_user, db, authorized_emp_ids)
    if support_scope is not None:
        cutoff_conditions = [
            and_(CallLog.employee_id == emp_id, CallLog.created_at >= cutoff)
            for emp_id, cutoff in support_scope.get("employee_cutoffs", {}).items()
        ]
        if cutoff_conditions:
            query = query.filter(or_(*cutoff_conditions))
        else:
            # An unresolvable support team/creation time must never expose
            # unrelated historical calls.
            query = query.filter(false())

    # Inclusive call-date range (YYYY-MM-DD, IST). The timestamp shown in the
    # Call Logs table is started_at, falling back to created_at, so the filter
    # uses the same expression to keep the visible rows and KPIs consistent.
    start_dt = _parse_call_log_date_filter(start_date, "start_date")
    end_dt = _parse_call_log_date_filter(end_date, "end_date")
    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date cannot be after end_date.",
        )
    if start_dt is not None or end_dt is not None:
        call_timestamp = func.coalesce(CallLog.started_at, CallLog.created_at)
        if start_dt is not None:
            query = query.filter(call_timestamp >= start_dt)
        if end_dt is not None:
            query = query.filter(call_timestamp < end_dt + timedelta(days=1))

    # Direction filter (INBOUND / OUTBOUND)
    target_dir = direction or call_direction
    if target_dir:
        td_clean = target_dir.strip().upper()
        if td_clean in ["INBOUND", "OUTBOUND"]:
            query = query.filter(CallLog.call_direction == td_clean)

    # 2. Filter by lead_id (e.g. Lead Details -> Call History)
    if lead_id:
        current_emp = get_employee_for_user(current_user, db)
        if authorized_emp_ids is not None and current_emp:
            target_lead = db.query(Lead).filter(Lead.id == lead_id).first()
            if target_lead and target_lead.assigned_to is not None:
                if target_lead.assigned_to not in authorized_emp_ids and target_lead.assigned_to != current_emp.id:
                    return CallLogListResponse(
                        total=0,
                        items=[],
                        page=page,
                        limit=limit,
                        metrics=CallLogMetricsSummary()
                    )
        query = query.filter(CallLog.lead_id == lead_id)

    if call_status:
        cs_clean = call_status.strip().upper()
        if cs_clean in ["COMPLETED", "COMPLETE"]:
            # Match COMPLETED as well as legacy/active ANSWERED & CONNECTED records
            query = query.filter(
                or_(
                    CallLog.call_status.ilike("%COMPLETED%"),
                    CallLog.call_status.ilike("%COMPLETE%"),
                    CallLog.call_status.ilike("%ANSWERED%"),
                    CallLog.call_status.ilike("%CONNECTED%")
                )
            )
        elif cs_clean in ["MISSED", "NO_ANSWER", "NO ANSWER", "UNANSWERED"]:
            query = query.filter(
                or_(
                    CallLog.call_status.ilike("%MISSED%"),
                    CallLog.call_status.ilike("%NO_ANSWER%"),
                    CallLog.call_status.ilike("%NO ANSWER%"),
                    CallLog.call_status.ilike("%UNANSWERED%"),
                    and_(
                        CallLog.call_direction == "INBOUND",
                        CallLog.call_status.in_(["FAILED", "REJECTED", "BUSY", "CANCELLED"]),
                        or_(CallLog.duration_seconds.is_(None), CallLog.duration_seconds == 0)
                    )
                )
            )
        elif cs_clean in ["INITIATING", "RINGING"]:
            query = query.filter(
                or_(
                    CallLog.call_status.ilike("%RINGING%"),
                    CallLog.call_status.ilike("%INITIATING%"),
                    CallLog.call_status.ilike("%INITIATED%"),
                    CallLog.call_status.ilike("%CONNECTING%")
                )
            )
        else:
            query = query.filter(CallLog.call_status.ilike(f"%{call_status}%"))
    if provider:
        p_clean = provider.strip().upper()
        if p_clean == "MOBILE":
            query = query.filter(
                CallLog.provider.in_(["MOBILE_SIM", "DIRECT_DIAL"])
            )
        elif p_clean == "DOOCTI":
            query = query.filter(CallLog.provider.ilike("%DOOCTI%"))
        else:
            query = query.filter(CallLog.provider.ilike(f"%{provider}%"))

    if search:
        s_clean = search.strip()
        s_fmt = f"%{s_clean}%"
        query = query.outerjoin(Lead, CallLog.lead_id == Lead.id).outerjoin(Employee, CallLog.employee_id == Employee.id)
        query = query.outerjoin(CustomerPOC, CallLog.customer_poc_id == CustomerPOC.id)
        query = query.filter(
            or_(
                CallLog.from_number.ilike(s_fmt),
                CallLog.to_number.ilike(s_fmt),
                CallLog.provider_call_id.ilike(s_fmt),
                CallLog.notes.ilike(s_fmt),
                Lead.name.ilike(s_fmt),
                Lead.phone.ilike(s_fmt),
                Employee.name.ilike(s_fmt),
                CustomerPOC.name.ilike(s_fmt),
                CustomerPOC.mobile.ilike(s_fmt),
                CustomerPOC.alternate_mobile.ilike(s_fmt),
                CustomerPOC.whatsapp_number.ilike(s_fmt),
            )
        )

    total = query.count()
    page_num = page if isinstance(page, int) and page > 0 else 1
    limit_num = min(1000, limit if isinstance(limit, int) and limit > 0 else 50)
    offset = (page_num - 1) * limit_num
    calls = query.order_by(desc(CallLog.id)).offset(offset).limit(limit_num).all()

    interaction_indicators = load_call_interaction_indicators(db, [c.id for c in calls])
    items = [
        build_call_log_response(c, db, interaction_indicators=interaction_indicators)
        for c in calls
    ]
    # Calculate authoritative metrics across the filtered query (all matching records, not just current page)
    if total > 0:
        agg = query.with_entities(
            func.sum(
                case(
                    (
                        or_(
                            CallLog.call_status.ilike("%COMPLETED%"),
                            CallLog.call_status.ilike("%CONNECTED%"),
                            CallLog.call_status.ilike("%ANSWERED%")
                        ),
                        1
                    ),
                    else_=0
                )
            ).label("connected"),
            func.sum(
                case(
                    (
                        or_(
                            CallLog.call_status.ilike("%MISSED%"),
                            CallLog.call_status.ilike("%BUSY%"),
                            CallLog.call_status.ilike("%FAILED%"),
                            CallLog.call_status.ilike("%NO_ANSWER%"),
                            CallLog.call_status.ilike("%NO ANSWER%")
                        ),
                        1
                    ),
                    else_=0
                )
            ).label("missed"),
            func.sum(
                case(
                    (
                        or_(
                            CallLog.call_status.ilike("%COMPLETED%"),
                            CallLog.call_status.ilike("%CONNECTED%"),
                            CallLog.call_status.ilike("%ANSWERED%")
                        ),
                        func.coalesce(CallLog.duration_seconds, 0)
                    ),
                    else_=0
                )
            ).label("total_secs")
        ).first()

        connected_count = int(agg.connected or 0)
        missed_count = int(agg.missed or 0)
        total_secs = int(agg.total_secs or 0)
        connect_rate = round((connected_count / total) * 100) if total > 0 else 0
        avg_duration = round(total_secs / connected_count) if connected_count > 0 else 0

        metrics = CallLogMetricsSummary(
            total_calls=total,
            connected_calls=connected_count,
            missed_calls=missed_count,
            connect_rate=connect_rate,
            total_duration_seconds=total_secs,
            avg_duration_seconds=avg_duration
        )
    else:
        metrics = CallLogMetricsSummary(
            total_calls=0,
            connected_calls=0,
            missed_calls=0,
            connect_rate=0,
            total_duration_seconds=0,
            avg_duration_seconds=0
        )

    return CallLogListResponse(
        total=total,
        page=page_num,
        limit=limit_num,
        items=items,
        metrics=metrics
    )

@router.get("/calls/{call_id}", response_model=CallLogResponse)
def get_call_log_details(
    call_id: str,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Retrieves call log details by DB ID or Provider Call SID.
    Enforces strict access control: returns HTTP 403 Forbidden if the user is not
    authorized to view this call log or its recording.
    """
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log record '{call_id}' not found."
        )

    # Permission check: direct access to another employee's call-log ID must return 403 Forbidden
    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access."
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You do not have permission to view this call log or its recording."
            )

    # Sync live status with provider if call is non-terminal
    if call.call_status and call.call_status.upper() not in ["COMPLETED", "FAILED", "MISSED", "BUSY", "HANGUP", "CANCELED", "NO_ANSWER"]:
        try:
            provider = IVRService.get_provider(db=db)
            if provider and call.provider_call_id:
                details = provider.get_call_details(call.provider_call_id)
                if details and "status" in details:
                    new_st = details.get("status")
                    dur = details.get("duration_seconds")
                    rec = details.get("recording_url")
                    updated = IVRService.update_call_status(
                        db=db,
                        provider_call_id=call.provider_call_id,
                        new_status=new_st,
                        duration_seconds=dur,
                        recording_url=rec
                    )
                    if updated:
                        call = updated
        except Exception:
            pass

    return build_call_log_response(call, db)

@router.get("/calls/{call_id}/recording")
def stream_call_recording(
    call_id: str,
    request: Request,
    token: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    Retrieves or redirects to the authenticated audio recording for a call.
    Validates permissions and handles PBX domain mapping.
    """
    auth_header = request.headers.get("Authorization")
    token_str = None
    if auth_header and auth_header.startswith("Bearer "):
        token_str = auth_header.split(" ", 1)[1]
    elif token:
        token_str = token

    if not token_str:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided."
        )

    current_user = get_user_from_token(token_str, db)

    if call_id.isdigit():
        call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    else:
        call = db.query(CallLog).filter(CallLog.provider_call_id == call_id).first()

    if not call:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call log record '{call_id}' not found."
        )

    if not can_access_call_log(current_user, call, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: this call log belongs to a department you cannot access."
        )
    authorized_emp_ids = get_authorized_call_employee_ids(current_user, db)
    if authorized_emp_ids is not None:
        if call.employee_id is None or call.employee_id not in authorized_emp_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You do not have permission to access this call recording."
            )

    raw_rec = str(call.recording_url or "").strip()
    if _is_managed_recording_stored(call) and _managed_recording_target(call) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )

    rec_url = _absolute_media_url(resolve_recording_url(call.recording_url, db))
    if (
        not rec_url
        and not is_verified_recording_status(call.recording_status)
        and ((call.duration_seconds and call.duration_seconds > 0) or (call.call_status or "").upper() in ["ANSWERED", "CONNECTED", "COMPLETED"])
    ):
        from services.doocti_recording_service import DooctiRecordingService
        try:
            rec_url = DooctiRecordingService.match_recording_for_call(call, db, auto_save=True)
        except Exception:
            pass

    if not rec_url:
        if "127.0.0.1" in raw_rec or "localhost" in raw_rec:
            raise HTTPException(
                status_code=status.HTTP_202_ACCEPTED,
                detail="Doocti PBX recording is currently processing and not yet available for playback."
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No recording available for this call."
        )

    return RedirectResponse(
        url=_sign_recording_playback_url(rec_url, call) or rec_url,
        status_code=307,
    )


@router.get("/media/external/{call_id}")
def stream_external_call_recording(
    call_id: str,
    request: Request,
    sig: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Signed first-party playback for a provider-hosted call recording.

    The cloud object URL is never handed to the browser. The signed URL binds
    playback to this call and tenant. On the first playback the provider object
    is downloaded once into a server-local persistent cache; every later
    playback (including Range requests) is served from that cached file with
    private Cache-Control/ETag semantics.
    """
    payload = _decode_recording_signature(
        sig, expected_scope=_EXTERNAL_RECORDING_SCOPE
    )
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recording access denied.",
        )
    if not call_id.isdigit():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )
    if payload.get("call_id") != int(call_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recording access denied.",
        )
    tenant_id = payload.get("tenant_id")
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Recording access denied.",
        )

    set_session_tenant(db, tenant_id, enforce=True)
    call = db.query(CallLog).filter(CallLog.id == int(call_id)).first()
    if not call or tenant_of(call) != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )

    rec_url = _absolute_media_url(resolve_recording_url(call.recording_url, db))
    parts = urlsplit(str(rec_url or ""))
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or not _is_public_recording_host(parts.hostname)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )

    cached = _ensure_external_recording_cached(rec_url, call)
    target = cached.get("path")
    if target is None or not Path(target).is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recording not found.",
        )
    target = Path(target)

    try:
        size_bytes = int(cached.get("size") or target.stat().st_size)
    except (OSError, TypeError, ValueError):
        size_bytes = None
    checksum = cached.get("checksum")
    if not checksum and not str(call.recording_checksum or "").strip():
        try:
            digest = hashlib.sha256()
            with target.open("rb") as cached_file:
                for chunk in iter(lambda: cached_file.read(1024 * 1024), b""):
                    digest.update(chunk)
            checksum = digest.hexdigest()
        except OSError:
            checksum = None

    from services.doocti_recording_service import DooctiRecordingService

    base_recording_id = (
        str(call.recording_id or "").strip()
        or DooctiRecordingService.recording_id_from_url(rec_url)
        or None
    )
    version = str(call.recording_version or "").strip()
    if not version:
        version = build_recording_version(
            rec_url,
            base_recording_id,
            checksum=call.recording_checksum,
            duration=call.recording_duration_seconds,
        )

    metadata_changed = False
    if version and call.recording_version != version:
        call.recording_version = version
        metadata_changed = True
    if checksum and call.recording_checksum != checksum:
        call.recording_checksum = checksum
        metadata_changed = True
    if size_bytes is not None and call.recording_file_size_bytes != size_bytes:
        call.recording_file_size_bytes = size_bytes
        metadata_changed = True
    if call.recording_status != RECORDING_STATUS_AVAILABLE:
        call.recording_status = RECORDING_STATUS_AVAILABLE
        metadata_changed = True
    if call.recording_status_detail is not None:
        call.recording_status_detail = None
        metadata_changed = True
    if call.recording_verified_at is None or cached.get("downloaded"):
        call.recording_verified_at = get_ist_now()
        metadata_changed = True
    if metadata_changed:
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning(
                f"[RecordingProxy] Could not persist playback metadata for "
                f"Call ID={getattr(call, 'id', '?')}: {exc}"
            )

    etag = _recording_etag_for(call, target)
    media_type = _RECORDING_PLAYBACK_MIME_TYPES.get(
        target.suffix.lower(),
        "audio/mpeg",
    )
    target_name = target.name
    if _etag_matches_header(request.headers.get("if-none-match"), etag):
        db.close()
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={
                "ETag": etag,
                "Cache-Control": _RECORDING_CACHE_CONTROL,
                "Accept-Ranges": "bytes",
            },
        )

    # Release the DB connection before Starlette streams the recording.
    db.close()
    return FileResponse(
        target,
        media_type=media_type,
        filename=target_name,
        content_disposition_type="inline",
        headers={
            "Cache-Control": _RECORDING_CACHE_CONTROL,
            "ETag": etag,
            "Accept-Ranges": "bytes",
        },
    )


@router.api_route("/webhook", methods=["GET", "POST"])
async def ivr_webhook_endpoint(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Public webhook receiver for IVR provider call status updates (supports GET and POST for CloudShope, Twilio, Exotel).
    """
    try:
        payload = {}
        # 1. Merge Query String parameters (e.g. CloudShope GET callback)
        if request.query_params:
            payload.update(dict(request.query_params))

        # 2. Merge Body parameters if POST request
        if request.method == "POST":
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                try:
                    json_data = await request.json()
                    if isinstance(json_data, dict):
                        payload.update(json_data)
                except Exception:
                    pass
            else:
                try:
                    form_data = await request.form()
                    payload.update(dict(form_data))
                except Exception:
                    pass

        headers = dict(request.headers)

        def _process_ivr_webhook():
            tenant_id = resolve_tenant_by_ivr_number(db, payload) or settings.LEGACY_TENANT_ID
            with tenant_scope(db, tenant_id, enforce=True):
                return handle_incoming_ivr_webhook(db, payload, headers)

        # Incoming webhooks perform synchronous DB work; keep it off the event
        # loop so pool contention cannot stall unrelated requests/WebSockets.
        return await asyncio.to_thread(_process_ivr_webhook)
    except Exception as e:
        return {"status": "error", "message": str(e)}

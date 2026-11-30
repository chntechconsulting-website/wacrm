"""Tenant-bound capability URLs for tenant-owned uploads.

Files under ``/uploads`` are not public. API responses are rewritten so every
protected upload URL carries a short-lived signature that binds the exact file
path to the tenant that was authorised to see it. The signed URL can be used by
``<img>``/``<audio>``/download links, which cannot send the CRM bearer token.

Recordings use their own signature scheme in ``routers.ivr`` and are never
handled here.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import jwt
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from config import settings

MEDIA_SCOPE = "media_file"
MEDIA_ROUTE_PREFIX = "/api/media/"
LEGACY_UPLOAD_PREFIX = "/uploads/"
PROTECTED_UPLOAD_CATEGORIES = (
    "profiles",
    "field_visits",
    "support_interactions",
    "finance_payment_proofs",
    # Business Development document signing uploads (owner = document row id).
    "bd_documents",
)
MEDIA_TOKEN_TTL_SECONDS = 24 * 60 * 60

# Matches a protected upload URL anywhere inside a JSON string. Only relative
# URLs are rewritten: API responses use stored relative paths, while an
# absolute URL may point at another host and must never be re-pointed here.
_PROTECTED_URL_RE = re.compile(
    r"(?P<origin>https?://[^/\"'\\\s<>]+)?"
    r"(?P<path>/uploads/(?:"
    + "|".join(PROTECTED_UPLOAD_CATEGORIES)
    + r")/[^\"'\\\s<>]+)"
)


def canonical_upload_path(value: object) -> Optional[str]:
    """Return the canonical ``/uploads/<category>/<owner>/<file>`` path.

    ``None`` is returned for anything that is not an exactly-shaped protected
    upload path. Both legacy ``/uploads/...`` URLs and already rewritten
    ``/api/media/...`` URLs are accepted so clients may send back a signed URL
    when they submit an upload reference.
    """
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        path = unquote(urlsplit(raw).path or "")
    except ValueError:
        return None

    for prefix in (LEGACY_UPLOAD_PREFIX, MEDIA_ROUTE_PREFIX):
        if path.startswith(prefix):
            rest = path[len(prefix):]
            break
    else:
        return None

    segments = rest.split("/")
    if len(segments) != 3:
        return None
    category, owner_id, filename = segments
    if category not in PROTECTED_UPLOAD_CATEGORIES:
        return None
    if not owner_id.isdigit():
        return None
    for segment in segments:
        if (
            not segment
            or segment in (".", "..")
            or "\\" in segment
            or "\x00" in segment
        ):
            return None
    return f"{LEGACY_UPLOAD_PREFIX}{category}/{owner_id}/{filename}"


def split_canonical_path(canonical: str) -> Tuple[str, int, str]:
    """Split a canonical path into ``(category, owner_id, filename)``."""
    parts = canonical.strip("/").split("/")
    return parts[1], int(parts[2]), parts[3]


def sign_media_url(
    url: Optional[str],
    tenant_id: Optional[str],
    ttl_seconds: int = MEDIA_TOKEN_TTL_SECONDS,
) -> Optional[str]:
    """Rewrite a protected upload URL to a signed ``/api/media/...`` URL.

    Non-protected values (external URLs, recordings, arbitrary text) are
    returned unchanged.
    """
    if not url or not tenant_id:
        return url
    canonical = canonical_upload_path(url)
    if not canonical:
        return url

    token = jwt.encode(
        {
            "scope": MEDIA_SCOPE,
            "path": canonical,
            "tenant_id": str(tenant_id),
            "exp": datetime.utcnow() + timedelta(seconds=ttl_seconds),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )

    parts = urlsplit(str(url))
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "sig"]
    query.append(("sig", token))
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            f"{MEDIA_ROUTE_PREFIX}{canonical[len(LEGACY_UPLOAD_PREFIX):]}",
            urlencode(query),
            parts.fragment,
        )
    )


def decode_media_signature(sig: Optional[str]) -> Optional[dict]:
    """Decode a media capability token, returning ``None`` when invalid."""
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
    if payload.get("scope") != MEDIA_SCOPE:
        return None
    if not payload.get("path") or not payload.get("tenant_id"):
        return None
    return payload


def sign_media_urls_in_text(text: str, tenant_id: Optional[str]) -> Tuple[str, bool]:
    """Sign every protected upload URL inside a response body."""
    if not text or not tenant_id:
        return text, False

    changed = False

    def _replace(match: re.Match) -> str:
        nonlocal changed
        if match.group("origin"):
            return match.group(0)
        path = match.group("path")
        signed = sign_media_url(path, tenant_id)
        if signed and signed != path:
            changed = True
            return signed
        return match.group(0)

    return _PROTECTED_URL_RE.sub(_replace, text), changed


class SignedUploadURLMiddleware(BaseHTTPMiddleware):
    """Rewrites protected upload URLs in authenticated JSON responses.

    Authentication dependencies run inside ``call_next`` and set
    ``request.state.tenant_id``. The response body is only touched when it is
    JSON, successful, and actually contains a protected upload URL.
    """

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        tenant_id = getattr(request.state, "tenant_id", None)
        if not tenant_id or not (200 <= response.status_code < 300):
            return response
        content_type = response.headers.get("content-type", "")
        if "application/json" not in content_type.lower():
            return response

        chunks = [chunk async for chunk in response.body_iterator]
        body = b"".join(
            chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8")
            for chunk in chunks
        )
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            async def replay() -> bytes:
                for chunk in chunks:
                    yield chunk

            response.body_iterator = replay()
            return response

        signed_text, changed = sign_media_urls_in_text(text, tenant_id)
        if not changed:
            async def replay() -> bytes:
                for chunk in chunks:
                    yield chunk

            response.body_iterator = replay()
            return response

        signed_body = signed_text.encode("utf-8")
        response.headers["content-length"] = str(len(signed_body))

        async def replay_signed() -> bytes:
            yield signed_body

        response.body_iterator = replay_signed()
        return response

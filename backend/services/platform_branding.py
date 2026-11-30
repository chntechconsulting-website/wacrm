"""Tenant branding and real custom-domain verification.

Branding is stored on the platform company row. A custom domain is only marked
``VERIFIED`` after a live DNS check finds the expected verification TXT record;
an A/AAAA record alone leaves the domain ``PENDING``. No certificate, proxy or
DNS record is ever created by the application.
"""

import logging
import re
import socket
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.platform import (
    DOMAIN_STATUS_FAILED,
    DOMAIN_STATUS_NOT_CONFIGURED,
    DOMAIN_STATUS_PENDING,
    DOMAIN_STATUS_VERIFIED,
    PlatformCompany,
)

logger = logging.getLogger("wacrm.platform.branding")

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_hex_color(value: Any, field_name: str = "colour") -> Optional[str]:
    if value is None:
        return None
    clean = str(value).strip()
    if not clean:
        return None
    if not _HEX_COLOR_RE.match(clean):
        raise ValueError(f"{field_name} must be a hex colour such as #1D4ED8.")
    return clean.upper()


def normalize_hostname(value: Any, *, allow_single_label: bool = False) -> Optional[str]:
    if value is None:
        return None
    clean = str(value).strip().lower()
    if not clean:
        return None
    if "://" in clean:
        raise ValueError("Enter a hostname without http:// or https://.")
    clean = clean.rstrip(".")
    if "/" in clean or " " in clean or ":" in clean:
        raise ValueError("Enter a hostname without a path, port or spaces.")
    if len(clean) > 253:
        raise ValueError("Hostname is too long.")
    labels = clean.split(".")
    if len(labels) < 2 and not allow_single_label:
        raise ValueError("Enter a fully-qualified domain such as crm.example.com.")
    for label in labels:
        if not _LABEL_RE.match(label):
            raise ValueError(f"'{label}' is not a valid hostname label.")
    return clean


def verification_token(company: PlatformCompany) -> str:
    return f"wacrm-verify={company.tenant_id}"


def verification_record_name(company: PlatformCompany) -> Optional[str]:
    if not company.domain:
        return None
    return f"_wacrm-verify.{company.domain}"


def _resolve_addresses(host: str) -> List[str]:
    """Return real A/AAAA addresses for a hostname."""
    addresses = set()
    try:
        for family, _type, _proto, _canon, sockaddr in socket.getaddrinfo(
            host, None, type=socket.SOCK_STREAM
        ):
            if family in (socket.AF_INET, socket.AF_INET6) and sockaddr:
                addresses.add(str(sockaddr[0]))
    except (OSError, UnicodeError):
        return []
    return sorted(addresses)


def _resolve_txt(host: str) -> List[str]:
    """Return real TXT records for a hostname, or an empty list."""
    try:
        import dns.resolver  # type: ignore

        answers = dns.resolver.resolve(host, "TXT", lifetime=5)
    except Exception:
        return []
    records: List[str] = []
    for answer in answers:
        try:
            parts = getattr(answer, "strings", None)
            if parts:
                if isinstance(parts[0], (bytes, bytearray)):
                    records.append(b"".join(parts).decode("utf-8", errors="replace"))
                else:
                    records.append("".join(str(part) for part in parts))
            else:
                records.append(str(answer).strip('"'))
        except Exception:
            continue
    return records


def check_domain_dns(company: PlatformCompany) -> Dict[str, Any]:
    """Run a live DNS check and return the observed values."""
    now = datetime.utcnow()
    company.domain_last_checked_at = now
    if not company.domain:
        company.domain_status = DOMAIN_STATUS_NOT_CONFIGURED
        company.domain_verified_at = None
        return {
            "domain": None,
            "status": company.domain_status,
            "addresses": [],
            "txt_records": [],
            "expected_txt": None,
            "verified": False,
            "checked_at": now,
        }

    addresses = _resolve_addresses(company.domain)
    txt_records = _resolve_txt(company.domain)
    record_name = verification_record_name(company)
    record_txt = _resolve_txt(record_name) if record_name else []
    expected = verification_token(company)
    txt_verified = any(expected in record for record in record_txt)

    if txt_verified:
        company.domain_status = DOMAIN_STATUS_VERIFIED
        company.domain_verified_at = company.domain_verified_at or now
    elif addresses:
        company.domain_status = DOMAIN_STATUS_PENDING
        company.domain_verified_at = None
    else:
        company.domain_status = DOMAIN_STATUS_FAILED
        company.domain_verified_at = None

    return {
        "domain": company.domain,
        "status": company.domain_status,
        "addresses": addresses,
        "txt_records": record_txt or txt_records,
        "expected_txt": expected,
        "verification_record": record_name,
        "verified": txt_verified,
        "checked_at": now,
    }


def _ensure_domain_available(
    db: Session,
    company: PlatformCompany,
    domain: Optional[str],
    subdomain: Optional[str],
) -> None:
    for field_name, value in (("domain", domain), ("subdomain", subdomain)):
        if not value:
            continue
        existing = (
            db.query(PlatformCompany.id)
            .filter(
                func.lower(getattr(PlatformCompany, field_name)) == value.lower(),
                PlatformCompany.id != company.id,
            )
            .first()
        )
        if existing is not None:
            raise ValueError(f"{field_name.title()} '{value}' is already assigned.")


def branding_payload(company: PlatformCompany) -> Dict[str, Any]:
    expected = verification_token(company)
    record_name = verification_record_name(company)
    return {
        "company_id": company.id,
        "tenant_id": company.tenant_id,
        "company_name": company.name,
        "company_status": company.status,
        "logo_url": company.logo_url,
        "brand_primary_color": company.brand_primary_color,
        "brand_accent_color": company.brand_accent_color,
        "login_header": company.login_header,
        "domain": company.domain,
        "subdomain": company.subdomain,
        "domain_status": company.domain_status,
        "domain_verified_at": company.domain_verified_at,
        "domain_last_checked_at": company.domain_last_checked_at,
        "expected_url": f"https://{company.domain}" if company.domain else None,
        "verification": {
            "record_type": "TXT",
            "record_name": record_name,
            "record_value": expected if company.domain else None,
        },
        "updated_at": company.updated_at,
    }


def update_branding(
    db: Session,
    company: PlatformCompany,
    changes: Dict[str, Any],
) -> PlatformCompany:
    if "brand_primary_color" in changes:
        company.brand_primary_color = normalize_hex_color(
            changes["brand_primary_color"], "Primary colour"
        )
    if "brand_accent_color" in changes:
        company.brand_accent_color = normalize_hex_color(
            changes["brand_accent_color"], "Accent colour"
        )
    if "login_header" in changes:
        value = changes["login_header"]
        company.login_header = (str(value).strip()[:255] or None) if value is not None else None
    if "logo_url" in changes:
        value = changes["logo_url"]
        company.logo_url = (str(value).strip()[:500] or None) if value is not None else None

    new_domain = company.domain
    new_subdomain = company.subdomain
    if "domain" in changes:
        new_domain = normalize_hostname(changes["domain"])
    if "subdomain" in changes:
        new_subdomain = normalize_hostname(
            changes["subdomain"], allow_single_label=True
        )

    _ensure_domain_available(db, company, new_domain, new_subdomain)

    domain_changed = new_domain != company.domain
    if domain_changed:
        company.domain = new_domain
        company.domain_verified_at = None
        company.domain_last_checked_at = None
        company.domain_status = (
            DOMAIN_STATUS_PENDING if new_domain else DOMAIN_STATUS_NOT_CONFIGURED
        )
    company.subdomain = new_subdomain
    db.flush()
    return company

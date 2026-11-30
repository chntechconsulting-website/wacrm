"""RFC 6238 TOTP helper for optional Super Admin two-factor authentication.

Uses only the Python standard library (hmac/hashlib/base64) so no extra
dependency is required. Secrets are 160-bit base32 values; codes are six
digits over a 30-second window.
"""

import base64
import hashlib
import hmac
import os
import struct
import time
from typing import Optional
from urllib.parse import quote, urlencode

DEFAULT_DIGITS = 6
DEFAULT_PERIOD = 30


def generate_totp_secret() -> str:
    """Return a new unpadded base32 secret (160 bits of entropy)."""
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def normalize_secret(secret: str) -> bytes:
    if not secret:
        raise ValueError("TOTP secret is required")
    cleaned = "".join(secret.split()).upper().rstrip("=")
    padding = "=" * (-len(cleaned) % 8)
    return (cleaned + padding).encode("ascii")


def time_step(for_time: Optional[float] = None, period: int = DEFAULT_PERIOD) -> int:
    return int((time.time() if for_time is None else for_time) // period)


def totp_at(
    secret: str,
    for_time: Optional[float] = None,
    period: int = DEFAULT_PERIOD,
    digits: int = DEFAULT_DIGITS,
) -> str:
    """Compute the TOTP code for a given moment (defaults to now)."""
    key = normalize_secret(secret)
    counter = time_step(for_time, period)
    message = struct.pack(">Q", counter)
    digest = hmac.new(key, message, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**digits)).zfill(digits)


def verify_totp(
    secret: str,
    code: str,
    window: int = 1,
    for_time: Optional[float] = None,
    period: int = DEFAULT_PERIOD,
    digits: int = DEFAULT_DIGITS,
) -> bool:
    """Validate a code, accepting one period before/after clock drift."""
    candidate = "".join((code or "").split())
    if not candidate.isdigit() or len(candidate) != digits:
        return False
    now = time.time() if for_time is None else for_time
    for offset in range(-window, window + 1):
        check_time = now + (offset * period)
        if hmac.compare_digest(candidate, totp_at(secret, check_time, period, digits)):
            return True
    return False


def provisioning_uri(secret: str, account_name: str, issuer: str) -> str:
    """Build an otpauth:// URI suitable for an authenticator QR code."""
    cleaned = "".join(secret.split()).upper().rstrip("=")
    label = f"{issuer}:{account_name}"
    params = urlencode(
        {
            "secret": cleaned,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": DEFAULT_DIGITS,
            "period": DEFAULT_PERIOD,
        }
    )
    return f"otpauth://totp/{quote(label, safe='')}?{params}"

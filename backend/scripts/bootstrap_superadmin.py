"""Bootstrap or recover the WA!CRM platform Super Admin account.

Usage (from the repository root, using the backend virtualenv):

    backend\\venv\\Scripts\\python.exe backend\\scripts\\bootstrap_superadmin.py \
        --email admin@yourcompany.com

The script generates a strong one-time password when --password is omitted,
forces a password change on first login, and prints the credential exactly
once. There is no public registration endpoint and no default password in the
source tree.

Recovery operations:

    --reset-password   Set a new (generated or supplied) password and revoke
                       every active session.
    --disable-2fa      Clear TOTP configuration if the authenticator is lost.
    --unlock           Clear failed-login lockout state.
"""

import argparse
import os
import secrets
import sys
from datetime import datetime

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from sqlalchemy import or_

import models  # noqa: F401 - registers every model on Base.metadata
from config import settings
from database import Base, SessionLocal, engine
from models.platform import SuperAdmin, SuperAdminSession
from services.auth import hash_password
from services.superadmin_auth import (
    find_superadmin_by_login,
    reset_login_counters,
    validate_password_strength,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create or recover the WA!CRM platform Super Admin account."
    )
    parser.add_argument(
        "--username",
        default=os.getenv(
            "SUPERADMIN_BOOTSTRAP_USERNAME",
            settings.SUPERADMIN_BOOTSTRAP_USERNAME or "superadmin",
        ),
        help="Super Admin username (default: env or 'superadmin').",
    )
    parser.add_argument(
        "--email",
        default=os.getenv(
            "SUPERADMIN_BOOTSTRAP_EMAIL",
            settings.SUPERADMIN_BOOTSTRAP_EMAIL or "",
        ),
        help="Super Admin email (required for creation).",
    )
    parser.add_argument("--full-name", default="Platform Super Admin")
    parser.add_argument(
        "--password",
        default=None,
        help="Optional password. A strong random password is generated when omitted.",
    )
    parser.add_argument(
        "--reset-password",
        action="store_true",
        help="Reset an existing account's password and revoke all sessions.",
    )
    parser.add_argument(
        "--disable-2fa",
        action="store_true",
        help="Disable TOTP on an existing account.",
    )
    parser.add_argument(
        "--unlock",
        action="store_true",
        help="Clear failed-login / lockout state on an existing account.",
    )
    parser.add_argument(
        "--no-force-change",
        action="store_true",
        help="Do not force a password change on next login (not recommended).",
    )
    return parser


def _generate_password() -> str:
    # 24 random bytes ~ 32 URL-safe characters. Always satisfies the policy.
    return secrets.token_urlsafe(24)


def _print_credentials(
    username: str, password: str, reset: bool, force_change: bool = True
) -> None:
    action = "Password reset" if reset else "Super Admin created"
    print("=" * 72)
    print(action)
    print(f"  Username: {username}")
    print(f"  Password: {password}")
    if force_change:
        print("  A password change is required on first login.")
    print("  Store this credential in a password manager and delete this output.")
    print("=" * 72)


def main() -> int:
    args = _build_parser().parse_args()

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        existing = None
        if args.email:
            existing = find_superadmin_by_login(args.email, db)
        if existing is None and args.username:
            existing = find_superadmin_by_login(args.username, db)

        if existing is None:
            email = (args.email or "").strip()
            username = (args.username or "").strip()
            if not email or "@" not in email:
                print(
                    "ERROR: --email is required when creating the first Super Admin "
                    "(or set SUPERADMIN_BOOTSTRAP_EMAIL).",
                    file=sys.stderr,
                )
                return 2
            if not username:
                print("ERROR: --username cannot be empty.", file=sys.stderr)
                return 2
            if find_superadmin_by_login(username, db) is not None:
                print(
                    "ERROR: that username already exists with another email.",
                    file=sys.stderr,
                )
                return 2

            password = args.password or _generate_password()
            try:
                validate_password_strength(password)
            except ValueError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2

            admin = SuperAdmin(
                username=username,
                email=email.lower(),
                full_name=(args.full_name or "").strip() or None,
                hashed_password=hash_password(password),
                is_active=True,
                must_change_password=not args.no_force_change,
                password_changed_at=datetime.utcnow(),
            )
            db.add(admin)
            db.commit()
            db.refresh(admin)
            _print_credentials(
                admin.username,
                password,
                reset=False,
                force_change=admin.must_change_password,
            )
            return 0

        changed = False

        if args.reset_password:
            password = args.password or _generate_password()
            try:
                validate_password_strength(password)
            except ValueError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
            existing.hashed_password = hash_password(password)
            existing.password_changed_at = datetime.utcnow()
            existing.must_change_password = not args.no_force_change
            reset_login_counters(existing)
            db.query(SuperAdminSession).filter(
                SuperAdminSession.superadmin_id == existing.id,
                SuperAdminSession.revoked_at.is_(None),
            ).update(
                {
                    SuperAdminSession.revoked_at: datetime.utcnow(),
                    SuperAdminSession.revoked_reason: "CLI_PASSWORD_RESET",
                }
            )
            db.commit()
            changed = True
            _print_credentials(
                existing.username,
                password,
                reset=True,
                force_change=existing.must_change_password,
            )

        if args.disable_2fa:
            existing.totp_enabled = False
            existing.totp_secret = None
            db.commit()
            changed = True
            print(f"Two-factor authentication disabled for {existing.username}.")

        if args.unlock:
            reset_login_counters(existing)
            existing.is_locked = False
            db.commit()
            changed = True
            print(f"Lockout cleared for {existing.username}.")

        if not changed:
            print(
                f"Super Admin '{existing.username}' already exists. "
                "Use --reset-password, --disable-2fa, or --unlock to recover it.",
                file=sys.stderr,
            )
            return 1

        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

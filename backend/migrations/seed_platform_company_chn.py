"""Register the existing CHN CRM as the first tenant in the platform registry.

This is an ADDITIVE Phase 1 seed. It inserts one row into
``platform_companies`` and does not alter any CRM table, user, lead, file or
integration. Phase 2 backfills the actual ``tenant_id`` columns.

Preview (default):

    backend\\venv\\Scripts\\python.exe backend\\migrations\\seed_platform_company_chn.py

Apply:

    backend\\venv\\Scripts\\python.exe backend\\migrations\\seed_platform_company_chn.py --apply

Rollback:

    DELETE FROM platform_companies WHERE tenant_id = 'tnt_chn';
"""

import argparse
import os
import sys

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base, SessionLocal, engine
from models.platform import COMPANY_STATUS_ACTIVE, PlatformCompany

CHN_TENANT_ID = "tnt_chn"
CHN_SLUG = "chn"


def build_company() -> PlatformCompany:
    return PlatformCompany(
        tenant_id=CHN_TENANT_ID,
        name="CHN Consulting",
        legal_name=None,
        slug=CHN_SLUG,
        email=None,
        contact_person=None,
        contact_number=None,
        address=None,
        city=None,
        state=None,
        country="India",
        gstin=None,
        website="https://wapluscrm.in",
        domain="wapluscrm.in",
        subdomain="www",
        timezone="Asia/Kolkata",
        currency="INR",
        date_format="DD/MM/YYYY",
        status=COMPANY_STATUS_ACTIVE,
        is_active=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Additively register the existing CHN CRM as tenant tnt_chn."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the registry row. Without this flag the script only previews.",
    )
    args = parser.parse_args()

    if not args.apply:
        print("DRY RUN - no database change will be made.")
        print("Planned platform_companies row:")
        for key in (
            "tenant_id",
            "name",
            "slug",
            "domain",
            "timezone",
            "currency",
            "status",
        ):
            print(f"  {key}: {getattr(build_company(), key)}")
        print("Re-run with --apply to insert the row.")
        return 0

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        existing = (
            db.query(PlatformCompany)
            .filter(
                (PlatformCompany.tenant_id == CHN_TENANT_ID)
                | (PlatformCompany.slug == CHN_SLUG)
            )
            .first()
        )
        if existing is not None:
            print(
                "CHN registry row already exists: "
                f"id={existing.id}, tenant_id={existing.tenant_id}, "
                f"status={existing.status}"
            )
            return 0

        company = build_company()
        db.add(company)
        db.commit()
        db.refresh(company)
        print(
            "Registered CHN tenant: "
            f"id={company.id}, tenant_id={company.tenant_id}, "
            f"slug={company.slug}, status={company.status}"
        )
        print("No CRM table, user, lead, file or integration was modified.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

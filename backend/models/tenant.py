"""Shared tenant discriminator for tenant-owned CRM models.

Every CRM table that belongs to a company inherits ``TenantMixin``. Platform
tables (``platform_*``, ``superadmin*``), the global ``wahrms_bundles``
catalog and the global authentication tables (``user_two_factor``,
``login_throttle``) deliberately do not. Phase 2 added the database columns;
Phase 3 adds the mapped attribute so the ORM and tenant scoping can use it.

The column stays nullable during the Phase 2 -> Phase 3 transition. Phase 4
tightens it to ``NOT NULL`` once every writer sets it and onboarding is live.
"""

from sqlalchemy import Column, String
from sqlalchemy.orm import declared_attr


class TenantMixin:
    """Adds the shared ``tenant_id`` discriminator to a CRM model."""

    @declared_attr
    def tenant_id(cls):  # noqa: N805 - SQLAlchemy declared_attr convention
        return Column(String(64), nullable=True, index=True)

"""Aggregate router for the protected platform API (``/api/superadmin``)."""

from fastapi import APIRouter

from routers.superadmin import (
    audit,
    auth,
    billing,
    branding,
    companies,
    dashboard,
    integrations,
    modules,
    notifications,
    plans,
    settings,
    subscriptions,
    support,
    system_health,
    usage,
    users,
)

router = APIRouter()
router.include_router(auth.router)
router.include_router(dashboard.router)
router.include_router(companies.router)
router.include_router(plans.router)
router.include_router(subscriptions.router)
router.include_router(modules.router)
router.include_router(billing.router)
router.include_router(usage.router)
router.include_router(branding.router)
router.include_router(notifications.router)
router.include_router(support.router)
router.include_router(users.router)
router.include_router(integrations.router)
router.include_router(settings.router)
router.include_router(system_health.router)
router.include_router(audit.router)

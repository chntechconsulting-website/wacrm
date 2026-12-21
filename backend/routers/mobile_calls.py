"""Call via Mobile SIM router aggregator."""

from fastapi import APIRouter

from routers import (
    mobile_call_callbacks,
    mobile_call_device_calls,
    mobile_call_requests,
    mobile_calls_devices,
)

router = APIRouter(prefix="/mobile-calls", tags=["Mobile Calls"])
router.include_router(mobile_calls_devices.router)
router.include_router(mobile_call_requests.router)
router.include_router(mobile_call_callbacks.router)
router.include_router(mobile_call_device_calls.router)

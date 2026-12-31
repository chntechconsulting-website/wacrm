"""Strict request models for the WA HRMS Onboarding API proxy.

The upstream API checks request bodies strictly (unknown fields are refused
with HTTP 400), so every model uses ``extra="forbid"``. Cross-field rules
(capture methods, add-on seats, workspace availability) stay with WA HRMS,
which returns the authoritative 400 response.
"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

STRICT = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OnboardingQuoteRequest(BaseModel):
    model_config = STRICT

    planId: str
    billingCycle: str
    employeeCount: int
    serviceType: Optional[str] = None
    addOns: Optional[List[str]] = None
    addOnSeats: Optional[Dict[str, int]] = None
    locationCount: Optional[int] = None
    couponCode: Optional[str] = None
    contactEmail: Optional[str] = None
    gstin: Optional[str] = None
    manualDiscountBps: Optional[int] = None
    orderId: Optional[str] = None


class OnboardingCreateRequest(BaseModel):
    model_config = STRICT

    companyName: str
    contactName: str
    contactEmail: str
    contactPhone: str
    stateCode: str
    planId: str
    serviceType: str
    billingCycle: str
    employeeCount: int
    requestedSubdomain: str
    salesAgentName: str
    notes: str

    captureMethods: Optional[List[str]] = None
    gstin: Optional[str] = None
    addressLine1: Optional[str] = None
    addressLine2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    addOns: Optional[List[str]] = None
    addOnSeats: Optional[Dict[str, int]] = None
    locationCount: Optional[int] = None
    trialDays: Optional[int] = None
    couponCode: Optional[str] = None
    manualDiscountBps: Optional[int] = None
    leadRef: Optional[str] = None


class OnboardingUpdateRequest(BaseModel):
    """PATCH /{id}: send only the fields to change (exclude_unset)."""

    model_config = STRICT

    companyName: Optional[str] = None
    contactName: Optional[str] = None
    contactEmail: Optional[str] = None
    contactPhone: Optional[str] = None
    stateCode: Optional[str] = None
    planId: Optional[str] = None
    serviceType: Optional[str] = None
    billingCycle: Optional[str] = None
    employeeCount: Optional[int] = None
    requestedSubdomain: Optional[str] = None
    salesAgentName: Optional[str] = None
    notes: Optional[str] = None
    captureMethods: Optional[List[str]] = None
    gstin: Optional[str] = None
    addressLine1: Optional[str] = None
    addressLine2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    addOns: Optional[List[str]] = None
    addOnSeats: Optional[Dict[str, int]] = None
    locationCount: Optional[int] = None
    trialDays: Optional[int] = None
    couponCode: Optional[str] = None
    manualDiscountBps: Optional[int] = None
    leadRef: Optional[str] = None


class PaymentLinkPreviewRequest(BaseModel):
    model_config = STRICT

    days: Optional[int] = None


class SendLinkRequest(BaseModel):
    model_config = STRICT

    days: Optional[int] = None
    extraApproverIds: Optional[List[str]] = None
    note: Optional[str] = None


class ResendLinkRequest(BaseModel):
    model_config = STRICT

    days: Optional[int] = None


class LinkExpiryRequest(BaseModel):
    model_config = STRICT

    days: int


class ExtendTrialRequest(BaseModel):
    model_config = STRICT

    days: int
    reason: str = Field(min_length=1)


class HoldRequest(BaseModel):
    model_config = STRICT

    onHold: bool
    reason: Optional[str] = None


class CancelRequest(BaseModel):
    model_config = STRICT

    reason: Optional[str] = None


class AddNoteRequest(BaseModel):
    model_config = STRICT

    note: str
    channel: Literal["note", "call", "email", "whatsapp", "meeting"]


class OnboardingSettingsUpdateRequest(BaseModel):
    model_config = STRICT

    linkValidityDays: Optional[int] = None
    selfServeTrialEnabled: Optional[bool] = None
    trialDays: Optional[int] = None


class IntegrationUpdateRequest(BaseModel):
    model_config = STRICT

    base_url: Optional[str] = None
    api_key: Optional[str] = None
    clear_api_key: bool = False
    webhook_secret: Optional[str] = None
    clear_webhook_secret: bool = False

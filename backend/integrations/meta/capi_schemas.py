"""Pydantic request schemas for the Meta Conversions API admin endpoints."""

from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class MetaCapiConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    dataset_id: Optional[str] = None
    # Write-only: the stored token is never returned by the API.
    access_token: Optional[str] = None
    clear_access_token: Optional[bool] = None
    test_event_code: Optional[str] = None
    lead_event_source: Optional[str] = None
    api_version: Optional[str] = None
    # {"native": {"LEAD_CREATED": "Lead", ...}, "ctwa": {...}}
    event_names: Optional[Dict[str, Any]] = None


class MetaCapiTestRequest(BaseModel):
    lead_id: Optional[int] = None


class MetaCapiBackfillRequest(BaseModel):
    days: int = Field(default=7, ge=1, le=7)
    limit: int = Field(default=200, ge=1, le=1000)

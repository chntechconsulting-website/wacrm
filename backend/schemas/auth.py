from pydantic import BaseModel
from typing import Optional
from datetime import datetime

class LoginRequest(BaseModel):
    username: str
    password: str

class UserOut(BaseModel):
    id: int
    employee_id: Optional[int] = None
    name: Optional[str] = None
    email: Optional[str] = None
    username: str
    department: Optional[str] = None
    role: str
    status: str = "ACTIVE"
    is_active: bool = True
    created_at: Optional[datetime] = None
    last_login: Optional[datetime] = None
    employee_name: Optional[str] = None
    employee_email: Optional[str] = None
    photo_url: Optional[str] = None
    permissions: Optional[dict] = None

    # Business Development capabilities. These are display hints only; every
    # BD API enforces the same rules on the server.
    bd_access: bool = False
    bd_special_admin: bool = False
    is_bd: bool = False
    is_bd_manager: bool = False

    class Config:
        from_attributes = True

class TokenResponse(BaseModel):
    access_token: Optional[str] = None
    token_type: str = "bearer"
    user: Optional[UserOut] = None
    # Present when the password was correct but a TOTP code is still required.
    two_factor_required: bool = False
    challenge_token: Optional[str] = None


class TwoFactorStatusResponse(BaseModel):
    enabled: bool
    confirmed_at: Optional[datetime] = None


class TwoFactorSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class TwoFactorCodeRequest(BaseModel):
    code: str


class TwoFactorVerifyRequest(BaseModel):
    challenge_token: str
    code: str


class TwoFactorDisableRequest(BaseModel):
    password: str
    code: str


class TwoFactorEnableResponse(BaseModel):
    recovery_codes: list[str]


TokenResponse.model_rebuild()

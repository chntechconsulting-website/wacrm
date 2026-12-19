from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status, Request, Response
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from database import get_db
from config import settings
from models.user import User
from models.employee import Employee
from pydantic import BaseModel
from schemas.auth import (
    LoginRequest,
    TokenResponse,
    UserOut,
    TwoFactorStatusResponse,
    TwoFactorSetupResponse,
    TwoFactorCodeRequest,
    TwoFactorVerifyRequest,
    TwoFactorDisableRequest,
    TwoFactorEnableResponse,
)
from services.auth import verify_password, hash_password, create_access_token, get_current_user, build_user_out
from services import user_security
from services.audit import log_audit
from services.tenant_context import resolve_user_tenant, set_session_tenant
from services.tenant_entitlements import assert_company_active

router = APIRouter(prefix="/auth", tags=["Authentication"])

def find_user_by_login(login_input: str, db: Session) -> User:
    # 1. Try username
    user = db.query(User).filter(User.username == login_input).first()
    if user:
        return user
    # 2. Try employee email
    emp = db.query(Employee).filter(Employee.email == login_input).first()
    if emp and emp.user_id:
        return db.query(User).filter(User.id == emp.user_id).first()
    return None


def _request_is_https(request: Request) -> bool:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def _set_auth_cookie(response: Response, request: Request, access_token: str) -> None:
    """Store the CRM JWT in a hardened, HttpOnly cookie.

    The browser frontend never persists the token in localStorage, so an XSS
    payload cannot read it. The API still accepts a Bearer token for native
    mobile clients, but the web session is cookie-only.
    """
    response.set_cookie(
        key="crm_token",
        value=access_token,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=_request_is_https(request),
        samesite="lax",
        path="/",
    )


def _clear_auth_cookie(response: Response) -> None:
    response.delete_cookie(
        key="crm_token",
        path="/",
        httponly=True,
        samesite="lax",
    )


def _complete_login(
    db: Session,
    user: User,
    request: Optional[Request],
    response: Optional[Response],
    audit_detail: str,
) -> TokenResponse:
    """Issue the real session after password (and any second factor) succeeds."""
    tenant_id = resolve_user_tenant(user)
    set_session_tenant(db, tenant_id)
    if request is not None:
        request.state.tenant_id = tenant_id
    assert_company_active(db, tenant_id)

    user.last_login = datetime.utcnow()
    db.commit()

    emp = db.query(Employee).filter(Employee.user_id == user.id).first()
    emp_id = emp.id if emp else None

    if emp:
        try:
            from models.monitoring import EmployeeActivityLog, EmployeePresence

            act = EmployeeActivityLog(
                employee_id=emp.id,
                activity_type="LOGIN",
                description=f"Employee {emp.name} logged in to CRM",
                timestamp=datetime.utcnow(),
            )
            db.add(act)

            presence = (
                db.query(EmployeePresence)
                .filter(EmployeePresence.employee_id == emp.id)
                .first()
            )
            if not presence:
                presence = EmployeePresence(employee_id=emp.id)
                db.add(presence)
            presence.last_seen = datetime.utcnow()
            presence.ip_address = request.client.host if request and request.client else None
            db.commit()
        except Exception:
            db.rollback()

    access_token = create_access_token(
        data={
            "sub": user.username,
            "user_id": user.id,
            "employee_id": emp_id,
            "role": user.role,
            "tenant_id": tenant_id,
        }
    )

    log_audit(
        db=db,
        user_id=user.id,
        username=user.username,
        action="LOGIN",
        entity_type="USER",
        entity_id=user.id,
        details=audit_detail,
        ip_address=request.client.host if request and request.client else None,
    )

    user_out = build_user_out(user, db)
    if request is not None and response is not None:
        _set_auth_cookie(response, request, access_token)

    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        user=user_out,
    )

@router.post("/login", response_model=TokenResponse)
def login(
    request_data: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    login_str = request_data.username.strip()
    password = request_data.password

    # Throttle both the account and the source address before touching the
    # password. A locked account gets the same generic response either way.
    user_security.assert_login_allowed(db, login_str, request)

    user = find_user_by_login(login_str, db)
    if not user or not verify_password(password, user.hashed_password):
        user_security.register_login_failure(db, login_str, request)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username/email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account disabled. Please contact system administrator."
        )

    # Password was correct. Do not create a session yet if 2FA is enabled.
    if user_security.is_two_factor_enabled(db, user.id):
        user_security.clear_login_failures(db, login_str, request)
        return TokenResponse(
            two_factor_required=True,
            challenge_token=user_security.create_challenge_token(user),
        )

    user_security.clear_login_failures(db, login_str, request)
    return _complete_login(
        db,
        user,
        request,
        response,
        f"User {user.username} logged in successfully.",
    )

@router.post("/token", response_model=TokenResponse)
def login_for_access_token(
    form_data: OAuth2PasswordRequestForm = Depends(),
    request: Request = None,
    response: Response = None,
    db: Session = Depends(get_db),
):
    login_str = form_data.username.strip()
    user_security.assert_login_allowed(db, login_str, request)

    user = find_user_by_login(login_str, db)
    if not user or not verify_password(form_data.password, user.hashed_password):
        user_security.register_login_failure(db, login_str, request)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username/email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account disabled. Please contact system administrator."
        )

    if user_security.is_two_factor_enabled(db, user.id):
        # The OAuth2 password form has no second-factor field. Web users are
        # sent through /auth/login; native clients must use the web flow once
        # 2FA is enabled.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Two-factor authentication is enabled for this account. "
                "Sign in through the CRM web app."
            ),
        )

    user_security.clear_login_failures(db, login_str, request)
    return _complete_login(
        db,
        user,
        request,
        response,
        f"User {user.username} logged in via OAuth2 token endpoint.",
    )

@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return build_user_out(current_user, db)


@router.get("/2fa/status", response_model=TwoFactorStatusResponse)
def two_factor_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return user_security.two_factor_status(db, current_user.id)


@router.post("/2fa/setup", response_model=TwoFactorSetupResponse)
def start_two_factor_setup(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return user_security.begin_setup(db, current_user)


@router.post("/2fa/enable", response_model=TwoFactorEnableResponse)
def enable_two_factor(
    body: TwoFactorCodeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    codes = user_security.confirm_setup(db, current_user, body.code)
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="TWO_FACTOR_ENABLED",
        entity_type="USER",
        entity_id=current_user.id,
        details=f"User {current_user.username} enabled TOTP two-factor authentication.",
        ip_address=request.client.host if request.client else None,
    )
    return TwoFactorEnableResponse(recovery_codes=codes)


@router.post("/2fa/verify", response_model=TokenResponse)
def verify_two_factor(
    body: TwoFactorVerifyRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    user = user_security.user_from_challenge_token(body.challenge_token, db)
    throttle_login = f"2fa:{user.id}"
    user_security.assert_login_allowed(db, throttle_login, request)

    if not user_security.verify_user_code(db, user.id, body.code):
        user_security.register_login_failure(db, throttle_login, request)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That authentication code is not valid.",
        )

    user_security.clear_login_failures(db, throttle_login, request)
    return _complete_login(
        db,
        user,
        request,
        response,
        f"User {user.username} completed two-factor authentication.",
    )


@router.post("/2fa/disable")
def disable_two_factor(
    body: TwoFactorDisableRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    user_security.disable_two_factor(
        db, current_user, body.password, body.code
    )
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="TWO_FACTOR_DISABLED",
        entity_type="USER",
        entity_id=current_user.id,
        details=f"User {current_user.username} disabled TOTP two-factor authentication.",
        ip_address=request.client.host if request.client else None,
    )
    return {"message": "Two-factor authentication disabled."}


@router.post("/logout")
def logout(
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="LOGOUT",
        entity_type="USER",
        entity_id=current_user.id,
        details=f"User {current_user.username} logged out."
    )
    # Best-effort revocation of the employee's registered Android device for
    # Call via Mobile SIM. Logout must keep working even on older databases
    # where the additive mobile-call tables have not been migrated yet.
    try:
        from models.employee import Employee
        from services.mobile_call_service import revoke_employee_devices

        employee = (
            db.query(Employee).filter(Employee.user_id == current_user.id).first()
        )
        if employee is not None:
            revoke_employee_devices(
                db,
                employee.id,
                actor_user_id=current_user.id,
                reason="LOGOUT",
                username=current_user.username,
            )
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Mobile device revocation on logout skipped: %s", exc)
    _clear_auth_cookie(response)
    return {"message": "Logged out successfully"}

class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str

@router.post("/change-password")
def change_password(
    body: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect."
        )
    if len(body.new_password) < 6:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be at least 6 characters long."
        )
    current_user.hashed_password = hash_password(body.new_password)
    db.commit()
    log_audit(
        db=db,
        user_id=current_user.id,
        username=current_user.username,
        action="PASSWORD_CHANGE",
        entity_type="USER",
        entity_id=current_user.id,
        details=f"User {current_user.username} changed their password."
    )
    return {"message": "Password changed successfully."}

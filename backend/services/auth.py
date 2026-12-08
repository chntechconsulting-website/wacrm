import bcrypt
import jwt
from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from database import get_db
from config import settings
from models.user import User
from models.employee import Employee
from schemas.auth import UserOut
from services.tenant_context import (
    TenantIsolationError,
    resolve_user_tenant,
    set_session_tenant,
)
from services.tenant_entitlements import (
    assert_company_active,
    assert_module_enabled,
    module_for_path,
)

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/auth/login",
    auto_error=False,
)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))
    except Exception:
        return False

def hash_password(password: str) -> str:
    pwd_bytes = password.encode('utf-8')
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(pwd_bytes, salt).decode('utf-8')

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt

def get_user_from_token(
    token_str: str,
    db: Session,
    request: Optional[Request] = None,
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token_str, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise credentials_exception
        # Defense in depth: platform Super Admin tokens are never accepted by
        # company CRM endpoints, even if both signing keys were misconfigured
        # to the same value.
        if payload.get("token_type") in (
            "superadmin_access",
            "superadmin_2fa",
            "crm_2fa",
        ):
            raise credentials_exception
    except jwt.PyJWTError:
        raise credentials_exception

    user = None
    user_id = payload.get("user_id") or payload.get("uid")
    if user_id:
        try:
            user = db.query(User).filter(User.id == int(user_id)).first()
        except (TypeError, ValueError):
            user = None
    if user is None:
        user = db.query(User).filter(User.username == username).first()
    if user is None:
        raise credentials_exception

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account disabled. Please contact system administrator."
        )

    try:
        effective_tenant = resolve_user_tenant(user, payload.get("tenant_id"))
    except TenantIsolationError:
        raise credentials_exception
    set_session_tenant(db, effective_tenant)
    if request is not None:
        # The response middleware uses this to sign tenant-owned upload URLs
        # for the authenticated caller.
        request.state.tenant_id = effective_tenant

    # A suspended/expired/deactivated company cannot use the CRM, and a
    # module that is not part of the company's plan is blocked before the
    # router executes. Tenants with no platform registry row are unaffected.
    assert_company_active(db, effective_tenant)
    assert_module_enabled(
        db,
        effective_tenant,
        module_for_path(request.url.path if request is not None else None),
    )

    return user

def get_current_user(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    # Native mobile clients keep using Authorization: Bearer. The web frontend
    # sends no JavaScript-readable token at all; its HttpOnly cookie is read
    # here, so an XSS payload cannot exfiltrate the session.
    token = token or request.cookies.get("crm_token")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return get_user_from_token(token, db, request=request)

def require_admin(current_user: User = Depends(get_current_user)):
    if current_user.role != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Admin permission required."
        )
    return current_user

def require_manager_or_admin(current_user: User = Depends(get_current_user)):
    if current_user.role not in ["ADMIN", "MANAGER"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Manager or Admin permission required."
        )
    return current_user

def require_roles(allowed_roles: List[str]):
    def role_checker(current_user: User = Depends(get_current_user)):
        if current_user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: Operation not permitted for role: {current_user.role}"
            )
        return current_user
    return role_checker

def build_user_out(user: User, db: Session) -> UserOut:
    from services.permission_service import get_user_permissions
    employee = db.query(Employee).filter(Employee.user_id == user.id).first()
    emp_id = employee.id if employee else None
    name = employee.name if employee else user.username
    email = employee.email if employee else None
    user_status = "ACTIVE" if user.is_active else "INACTIVE"
    user_perms = get_user_permissions(user, db)

    # Return the employee's real department for every role. The previous
    # inline fallback forced every non-admin to SALES, which made Support and
    # Finance users look like Sales users to the frontend.
    from services.hierarchy_service import get_department_for_role
    dept = user.department or (employee.department if employee else None)
    if not dept:
        dept = get_department_for_role(user.role)

    from services.business_development_service import (
        is_bd_special_admin,
        user_is_bd,
    )
    from services.hierarchy_service import normalize_role

    bd_user = user_is_bd(user, db)
    bd_special = is_bd_special_admin(user, db)
    bd_manager = (
        normalize_role(user.role) == "BD_MANAGER"
        or bool(employee and normalize_role(employee.role) == "BD_MANAGER")
    )

    return UserOut(
        id=user.id,
        employee_id=emp_id,
        name=name,
        email=email,
        username=user.username,
        department=dept,
        role=user.role,
        status=user_status,
        is_active=user.is_active,
        created_at=user.created_at,
        last_login=user.last_login,
        employee_name=name,
        employee_email=email,
        photo_url=employee.photo_url if employee else None,
        permissions=user_perms,
        bd_access=bd_user or bd_special,
        bd_special_admin=bd_special,
        is_bd=bd_user,
        is_bd_manager=bd_manager,
    )

def require_permission(module: str, action: str):
    """
    FastAPI Security Dependency:
    Enforces dynamic database-driven permissions on every protected endpoint.
    Returns HTTP 403 Forbidden if current user's role lacks the requested permission.
    """
    def permission_checker(
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db)
    ):
        from services.permission_service import user_has_permission
        from services.tenant_entitlements import assert_module_enabled
        assert_module_enabled(
            db,
            getattr(current_user, "tenant_id", None) or settings.LEGACY_TENANT_ID,
            module,
        )
        if not user_has_permission(current_user, module, action, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: You do not have permission to {action} in module '{module}'."
            )
        return current_user
    return permission_checker


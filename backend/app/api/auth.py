"""登录认证接口：用户名 + 密码换 JWT。"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.rate_limit import limiter
from backend.app.schema import ApiResponse, TokenOut
from backend.app.security import create_access_token, get_current_user, verify_password
from backend.app.services.audit import record_audit
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me")
def read_current_user(current_user: User = Depends(get_current_user)):
    """返回当前登录用户基本信息与权限角色。"""
    return ApiResponse(
        data={
            "user": {
                "id": current_user.id,
                "username": current_user.username,
                "role": current_user.role.value,
                "tenant_id": current_user.tenant_id,
                "disabled": current_user.disabled,
            }
        }
    )


@router.post("/token", response_model=ApiResponse[TokenOut])
@limiter.limit("5/minute")
def login_for_token(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    session: Session = Depends(get_db),
):
    """校验用户名/密码，签发访问令牌；失败返回 401。"""
    user = session.scalar(select(User).where(User.username == form.username))
    if user is None or user.disabled or not verify_password(form.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # 登录成功也计入审计（含来源 IP）
    record_audit(session, user, "login", "user", user.id, request=request)
    return ApiResponse(
        data=TokenOut(
            access_token=create_access_token(user.id, user.role.value),
            token_type="bearer",
        )
    )

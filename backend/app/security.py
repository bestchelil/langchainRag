"""认证与授权：密码哈希、JWT 签发/校验、当前用户依赖、RBAC 依赖工厂。

安全要点：
- 密码只存 argon2 哈希（pwdlib 推荐配置），不存明文、不做对称加密。
- JWT 用 HS256 签名，密钥来自 Settings.jwt_secret_key（生产从 KMS 注入）。
- get_current_user 每次请求都查库，保证禁用（disabled）用户立即失效。
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.db.models import Role, User
from backend.db.session import get_db

# pwdlib 推荐的密码哈希方案（当前为 Argon2id），内部自动处理盐与参数。
password_hash = PasswordHash.recommended()
# OAuth2 密码模式：tokenUrl 指向登录接口，供 /docs 的 Authorize 按钮使用。
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/token")


def hash_password(raw: str) -> str:
    """把明文密码哈希化，用于入库与建用户脚本。"""
    return password_hash.hash(raw)


def verify_password(raw: str, hashed: str) -> bool:
    """校验明文密码与哈希是否匹配。"""
    return password_hash.verify(raw, hashed)


def create_access_token(username: str, role: str) -> str:
    """签发 JWT：sub=用户名，role=角色，exp=过期时间。

    管理员（admin）账号签发的 token 不带 exp 声明，即永不过期；
    其他角色按 settings.jwt_expire_minutes 过期。
    """
    settings = get_settings()
    # 装载负载
    payload: dict = {"sub": username, "role": role}
    # 如果不是管理员，则装载过期时间
    if role != Role.admin.value:
        # 计算过期时间
        expire = datetime.now(UTC) + timedelta(minutes=settings.jwt_expire_minutes)
        payload["exp"] = expire
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


# JWT 的校验 + RBAC 链路
def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],  # ← 从 Authorization: Bearer 提取
    session: Annotated[Session, Depends(get_db)],  # ← 嵌套 DB 依赖
) -> User:
    """解析 Bearer token 并加载对应用户；无效/过期/禁用一律 401。"""
    settings = get_settings()
    credentials_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效或过期的凭据",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        # algorithms->算法签名    jwt.decode ->dict[str, Any]
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError:
        raise credentials_exc from None
    # 这里的get就是对dict的get方法，返回key对应的value，如果key不存在则返回None
    username = payload.get("sub")
    if not username:
        raise credentials_exc
    # scalar->Any   执行statement（标量（SQL语句））
    user = session.scalar(select(User).where(User.username == username))
    if user is None or user.disabled:
        raise credentials_exc
    return user


def require_role(*allowed: Role):
    """RBAC 依赖工厂：返回一个校验当前用户角色的依赖。
    用法：Depends(require_role(Role.admin, Role.uploader))
    """

    def checker(current_user: Annotated[User, Depends(get_current_user)]) -> User:
        if current_user.role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="权限不足")
        return current_user

    return checker

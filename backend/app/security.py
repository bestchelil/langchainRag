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
from backend.db.knowledge_models import KbRole, KnowledgeBase, KnowledgeBaseMember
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


def create_access_token(user_id: str, role: str) -> str:
    """为所有角色签发有有效期的 JWT；旧的无 exp 令牌不再被接受。"""
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "sub_type": "user_id",
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
    }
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
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub"]},
        )
    except jwt.PyJWTError:
        raise credentials_exc from None
    # 显式区分新令牌，避免旧用户名恰好与某个用户 ID 相同而被误认。
    user_id = payload.get("sub")
    if payload.get("sub_type") != "user_id" or not isinstance(user_id, str) or not user_id:
        raise credentials_exc
    user = session.scalar(select(User).where(User.id == user_id))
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


def require_kb_role(*allowed: KbRole):
    """知识库级 RBAC 依赖工厂：校验租户边界、知识库存在性及成员角色。"""

    def checker(
        knowledge_base_id: str,
        current_user: Annotated[User, Depends(get_current_user)],
        session: Annotated[Session, Depends(get_db)],
    ) -> User:
        kb = session.get(KnowledgeBase, knowledge_base_id)
        if kb is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
        if kb.tenant_id and current_user.tenant_id and kb.tenant_id != current_user.tenant_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="跨租户访问被拒绝")
        if current_user.role == Role.admin:
            return current_user
        member = session.scalar(
            select(KnowledgeBaseMember).where(
                KnowledgeBaseMember.knowledge_base_id == knowledge_base_id,
                KnowledgeBaseMember.user_id == current_user.id,
            )
        )
        if member is None or member.role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无该知识库操作权限")
        return current_user

    return checker

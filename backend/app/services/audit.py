"""审计日志写入：把敏感操作（登录/上传/删除）落库，供追责与合规审查。"""

from fastapi import Request
from sqlalchemy.orm import Session

from backend.db.models import AuditLog, User


# 审计日志记录
def record_audit(
    session: Session,
    user: User,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    detail: str | None = None,
    request: Request | None = None,
) -> None:
    """新增一条审计记录并立即提交。"""
    entry = AuditLog(
        user_id=user.id,
        username=user.username,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
        ip=request.client.host if request and request.client else None,
    )
    session.add(entry)
    session.commit()

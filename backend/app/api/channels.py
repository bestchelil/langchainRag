"""IM Channels 管理与 Webhook 回调路由（飞书 / 企业微信 / 钉钉）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.security import require_kb_role
from backend.app.services.channels import (
    ChannelAuthError,
    ChannelPayloadError,
    handle_channel_webhook,
)
from backend.app.services.connectors.crypto import (
    ConnectorCryptoError,
    decrypt_secrets,
    encrypt_secrets,
    mask_secrets,
)
from backend.db.integration_models import ImChannel, ImChannelSessionMap
from backend.db.knowledge_models import KbRole
from backend.db.models import User
from backend.db.session import get_db

router = APIRouter(tags=["channels"])
_VALID_PLATFORMS = frozenset({"feishu", "wecom", "dingtalk"})


class CreateChannelRequest(BaseModel):
    platform: str = Field(min_length=1, max_length=24)
    name: str = Field(min_length=1, max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


def _serialize_channel(row: ImChannel, *, settings: Settings) -> dict[str, Any]:
    try:
        plain = decrypt_secrets(row.secrets_encrypted, settings=settings)
    except ConnectorCryptoError:
        plain = {}
    masked = mask_secrets(plain)
    return {
        "id": row.id,
        "knowledge_base_id": row.knowledge_base_id,
        "platform": row.platform,
        "name": row.name,
        "config": dict(row.config_json or {}),
        "secret_keys": sorted(masked.keys()),
        "secrets_masked": masked,
        "enabled": bool(row.enabled),
        "last_event_at": row.last_event_at.isoformat() if row.last_event_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/knowledge-bases/{knowledge_base_id}/channels")
def list_channels(
    knowledge_base_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor, KbRole.viewer)),
    settings: Settings = Depends(get_settings),
):
    rows = session.scalars(
        select(ImChannel)
        .where(ImChannel.knowledge_base_id == knowledge_base_id)
        .order_by(ImChannel.created_at.desc())
    ).all()
    return [_serialize_channel(r, settings=settings) for r in rows]


@router.post("/knowledge-bases/{knowledge_base_id}/channels", status_code=201)
def create_channel(
    knowledge_base_id: str,
    payload: CreateChannelRequest,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
    settings: Settings = Depends(get_settings),
):
    plat = payload.platform.strip().lower()
    if plat not in _VALID_PLATFORMS:
        raise HTTPException(status_code=422, detail=f"不支持的 IM 平台: {payload.platform}")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="渠道名称不能为空")
    encrypted = encrypt_secrets(payload.secrets, settings=settings)
    row = ImChannel(
        knowledge_base_id=knowledge_base_id,
        platform=plat,
        name=name,
        config_json=dict(payload.config),
        secrets_encrypted=encrypted,
        enabled=payload.enabled,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _serialize_channel(row, settings=settings)


@router.delete("/knowledge-bases/{knowledge_base_id}/channels/{channel_id}", status_code=204)
def delete_channel(
    knowledge_base_id: str,
    channel_id: str,
    session: Session = Depends(get_db),
    _: User = Depends(require_kb_role(KbRole.owner, KbRole.editor)),
):
    row = session.scalar(
        select(ImChannel).where(
            ImChannel.id == channel_id,
            ImChannel.knowledge_base_id == knowledge_base_id,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="IM 渠道不存在")
    session.execute(delete(ImChannelSessionMap).where(ImChannelSessionMap.channel_id == row.id))
    session.delete(row)
    session.commit()


@router.post("/channels/webhook/{channel_id}")
async def channel_webhook_endpoint(
    channel_id: str,
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if not getattr(settings, "channels_enabled", False):
        raise HTTPException(status_code=503, detail="IM Channels 服务未启用")
    channel = session.get(ImChannel, channel_id)
    if channel is None or not channel.enabled:
        raise HTTPException(status_code=404, detail="IM 渠道不存在或已禁用")

    raw_body = await request.body()
    client_ip = request.client.host if request.client else None
    try:
        return handle_channel_webhook(
            session,
            channel=channel,
            headers=dict(request.headers),
            raw_body=raw_body,
            settings=settings,
            client_ip=client_ip,
        )
    except ChannelAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from None
    except ChannelPayloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

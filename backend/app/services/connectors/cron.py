"""标准 5 段 Cron 表达式解析、校验与分钟级时间匹配工具。"""

from __future__ import annotations

from datetime import UTC, datetime

_FIELD_BOUNDS: tuple[tuple[str, int, int], ...] = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 7),
)


def _parse_cron_field(raw: str, *, name: str, min_val: int, max_val: int) -> set[int]:
    if not raw:
        raise ValueError(f"Cron {name} 字段不能为空")
    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Cron {name} 字段包含空片段: {raw}")
        if "/" in part:
            base, step_str = part.split("/", 1)
            try:
                step = int(step_str)
            except ValueError as exc:
                raise ValueError(f"Cron {name} 步长无效: {part}") from exc
            if step < 1:
                raise ValueError(f"Cron {name} 步长必须 >= 1: {part}")
        else:
            base, step = part, 1

        if base == "*":
            lo, hi = min_val, max_val
        elif "-" in base:
            lo_str, hi_str = base.split("-", 1)
            try:
                lo, hi = int(lo_str), int(hi_str)
            except ValueError as exc:
                raise ValueError(f"Cron {name} 范围无效: {part}") from exc
            if lo > hi or lo < min_val or hi > max_val:
                raise ValueError(f"Cron {name} 范围越界 [{min_val}..{max_val}]: {part}")
        else:
            try:
                val = int(base)
            except ValueError as exc:
                raise ValueError(f"Cron {name} 数值无效: {part}") from exc
            if val < min_val or val > max_val:
                raise ValueError(f"Cron {name} 数值越界 [{min_val}..{max_val}]: {part}")
            if "/" in part:
                lo, hi = val, max_val
            else:
                lo, hi = val, val

        for v in range(lo, hi + 1, step):
            values.add(v)
    return values


def validate_cron_expr(expr: str) -> str:
    """校验并返回规范化 5 段 Cron 表达式（分 时 日 月 周）。"""
    cleaned = " ".join(str(expr or "").strip().split())
    parts = cleaned.split(" ")
    if len(parts) != 5:
        raise ValueError("cron_expr 必须是 5 段标准格式：分 时 日 月 周（例如 '*/15 * * * *'）")
    for part, (name, min_val, max_val) in zip(parts, _FIELD_BOUNDS, strict=True):
        _parse_cron_field(part, name=name, min_val=min_val, max_val=max_val)
    return cleaned


def cron_matches(expr: str, dt: datetime) -> bool:
    """判断指定 UTC 时间（精确到分钟）是否命中 5 段 Cron 表达式。"""
    normalized = validate_cron_expr(expr)
    parts = normalized.split(" ")
    dt_utc = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)

    minutes = _parse_cron_field(parts[0], name="minute", min_val=0, max_val=59)
    hours = _parse_cron_field(parts[1], name="hour", min_val=0, max_val=23)
    days = _parse_cron_field(parts[2], name="day", min_val=1, max_val=31)
    months = _parse_cron_field(parts[3], name="month", min_val=1, max_val=12)
    raw_dows = _parse_cron_field(parts[4], name="weekday", min_val=0, max_val=7)
    dows = {0 if d == 7 else d for d in raw_dows}

    # Python weekday(): Monday=0..Sunday=6 -> Cron: Sunday=0, Monday=1..Saturday=6
    cron_dow = (dt_utc.weekday() + 1) % 7
    return (
        dt_utc.minute in minutes
        and dt_utc.hour in hours
        and dt_utc.day in days
        and dt_utc.month in months
        and cron_dow in dows
    )

"""连接器安全守卫：local_dir 沙箱路径白名单与 web_crawl SSRF 防护。"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from backend.app.config import BACKEND_ROOT, Settings

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain"})
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost")


class ConnectorSecurityError(ValueError):
    """路径穿越、软链逃逸或 SSRF 策略拦截异常。"""


def resolve_allowed_local_roots(settings: Settings) -> list[Path]:
    """解析允许 local_dir 连接器访问的宿主机根目录白名单。"""
    configured = list(getattr(settings, "connector_local_allowed_roots", []) or [])
    if not configured:
        default_root = (BACKEND_ROOT / "data" / "connector_sources").resolve()
        return [default_root]
    roots: list[Path] = []
    for raw in configured:
        text = str(raw or "").strip()
        if not text:
            continue
        p = Path(text).expanduser()
        if not p.is_absolute():
            p = BACKEND_ROOT / p
        roots.append(p.resolve())
    return roots or [(BACKEND_ROOT / "data" / "connector_sources").resolve()]


def is_within_allowed_roots(target: Path, roots: Sequence[Path]) -> bool:
    """检查目标绝对路径是否严格位于任意允许根目录之内。"""
    for root in roots:
        if target == root or root in target.parents:
            return True
    return False


def validate_local_dir_path(raw_path: str, *, settings: Settings) -> Path:
    """校验 local_dir 路径合法性：防 .. 穿越、越界目录与软链接逃逸。"""
    cleaned = str(raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ConnectorSecurityError("本地目录路径不能为空或包含非法字符")

    raw_obj = Path(cleaned)
    if ".." in raw_obj.parts:
        raise ConnectorSecurityError("本地目录路径禁止包含 '..' 越界片段")

    roots = resolve_allowed_local_roots(settings)
    if raw_obj.is_absolute():
        if raw_obj.is_symlink():
            raise ConnectorSecurityError("禁止直接绑定软链接目录")
        resolved = raw_obj.resolve()
        if not is_within_allowed_roots(resolved, roots):
            raise ConnectorSecurityError("本地目录不在服务端允许的沙箱根目录白名单内")
    else:
        base_root = roots[0]
        candidate = base_root / raw_obj
        if candidate.is_symlink():
            raise ConnectorSecurityError("禁止直接绑定软链接目录")
        resolved = candidate.resolve()
        if not is_within_allowed_roots(resolved, [base_root]):
            raise ConnectorSecurityError("相对目录解析后越界沙箱根目录")

    if not resolved.exists() or not resolved.is_dir():
        raise ConnectorSecurityError("目标本地目录不存在或不是有效目录")
    return resolved


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判定 IP 是否为可安全访问的公网单播地址（拦截内网/回环/保留/CGNAT/元数据）。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return False
    return True


def _domain_matches(hostname: str, allowed_domains: Sequence[str]) -> bool:
    host = hostname.lower().rstrip(".")
    for raw_domain in allowed_domains:
        dom = str(raw_domain or "").strip().lower().lstrip("*.").rstrip(".")
        if not dom:
            continue
        if host == dom or host.endswith(f".{dom}"):
            return True
    return False


def validate_safe_public_url(
    url: str,
    *,
    allowed_domains: Sequence[str] = (),
    resolve_dns: bool = True,
) -> str:
    """校验 URL 协议、域名白名单与 SSRF（包括 DNS 解析后的真实 IP 检查）。"""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        raise ConnectorSecurityError("无效的目标 URL")
    parsed = urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ConnectorSecurityError(f"仅支持 http/https 协议，当前为: {scheme or '<empty>'}")
    if parsed.username is not None or parsed.password is not None:
        raise ConnectorSecurityError("URL 禁止内嵌用户名或密码凭据")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ConnectorSecurityError("URL 缺少有效主机名")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ConnectorSecurityError(f"禁止访问本地或内网保留域名: {hostname}")

    if allowed_domains and not _domain_matches(hostname, allowed_domains):
        raise ConnectorSecurityError(f"目标域名 {hostname} 不在允许白名单内")

    port = parsed.port or (443 if scheme == "https" else 80)

    try:
        literal_ip = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not is_public_ip(literal_ip):
            raise ConnectorSecurityError(f"禁止访问非公网 IP 地址: {literal_ip}")
    elif resolve_dns:
        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ConnectorSecurityError(f"无法解析目标主机 {hostname}: {exc}") from exc
        if not addr_infos:
            raise ConnectorSecurityError(f"目标主机 {hostname} 无有效 DNS 解析结果")
        for info in addr_infos:
            raw_ip = str(info[4][0]).split("%", 1)[0]
            try:
                resolved_ip = ipaddress.ip_address(raw_ip)
            except ValueError as exc:
                raise ConnectorSecurityError(f"无效的解析 IP 地址: {raw_ip}") from exc
            if not is_public_ip(resolved_ip):
                raise ConnectorSecurityError(
                    f"目标主机 {hostname} 解析到受限内网/保留 IP: {resolved_ip}"
                )

    return urlunsplit((scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))

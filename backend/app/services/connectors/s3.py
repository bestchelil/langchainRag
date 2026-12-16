"""S3 / MinIO 对象存储连接器：AWS SigV4 签名、ETag 增量游标与 SSRF 防护。"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import mimetypes
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlsplit, urlunsplit

from backend.app.config import Settings
from backend.app.services.connectors.base import ConnectorFetchResult, ConnectorItem
from backend.app.services.connectors.security import (
    ConnectorSecurityError,
    validate_safe_public_url,
)
from backend.docparser import SUPPORTED_EXTENSIONS

_DEFAULT_EXTENSIONS = (
    ".txt",
    ".md",
    ".markdown",
    ".pdf",
    ".docx",
    ".xlsx",
    ".html",
    ".htm",
)
_METADATA_HOST = "169.254.169.254"


@dataclass(frozen=True)
class S3ObjectInfo:
    key: str
    etag: str
    size: int
    last_modified: str | None = None


@dataclass(frozen=True)
class S3ListPage:
    objects: list[S3ObjectInfo]
    next_continuation_token: str | None = None


class S3Transport(Protocol):
    """可注入 S3 传输协议（默认走标准库 SigV4 HTTP，单测可 Mock）。"""

    def list_objects_v2(
        self,
        *,
        bucket: str,
        prefix: str,
        continuation_token: str | None = None,
    ) -> S3ListPage: ...

    def get_object(self, *, bucket: str, key: str) -> bytes: ...


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sign_aws_v4(
    *,
    method: str,
    url: str,
    region: str,
    access_key: str,
    secret_key: str,
    session_token: str = "",
    payload_hash: str | None = None,
) -> dict[str, str]:
    parsed = urlsplit(url)
    now = datetime.now(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    p_hash = payload_hash or hashlib.sha256(b"").hexdigest()

    headers_to_sign: dict[str, str] = {
        "host": parsed.netloc,
        "x-amz-content-sha256": p_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers_to_sign["x-amz-security-token"] = session_token

    signed_keys = sorted(headers_to_sign.keys())
    canonical_headers = "".join(f"{k}:{headers_to_sign[k].strip()}\n" for k in signed_keys)
    signed_headers = ";".join(signed_keys)

    q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(q_pairs)
    )
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            p_hash,
        ]
    )
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_date = _hmac_sha256(f"AWS4{secret_key}".encode(), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    out = dict(headers_to_sign)
    out.pop("host", None)
    out["Authorization"] = auth
    return out


class SigV4S3Transport:
    """基于标准库 urllib + AWS SigV4 的轻量 S3/MinIO 只读客户端。"""

    def __init__(
        self,
        *,
        region: str,
        endpoint_url: str = "",
        access_key: str,
        secret_key: str,
        session_token: str = "",
        timeout_sec: int = 15,
    ) -> None:
        self.region = region
        self.endpoint_url = endpoint_url.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.session_token = session_token
        self.timeout_sec = timeout_sec

    def _build_url(self, bucket: str, key: str = "", query: dict[str, str] | None = None) -> str:
        if self.endpoint_url:
            parsed = urlsplit(self.endpoint_url)
            base_path = parsed.path.rstrip("/")
            obj_path = f"{base_path}/{bucket}"
            if key:
                obj_path = f"{obj_path}/{quote(key.lstrip('/'), safe='/')}"
            q_str = urllib.parse.urlencode(sorted((query or {}).items()))
            return urlunsplit((parsed.scheme, parsed.netloc, obj_path, q_str, ""))
        host = f"{bucket}.s3.{self.region}.amazonaws.com"
        obj_path = f"/{quote(key.lstrip('/'), safe='/')}" if key else "/"
        q_str = urllib.parse.urlencode(sorted((query or {}).items()))
        return urlunsplit(("https", host, obj_path, q_str, ""))

    def _request(self, url: str) -> bytes:
        headers = _sign_aws_v4(
            method="GET",
            url=url,
            region=self.region,
            access_key=self.access_key,
            secret_key=self.secret_key,
            session_token=self.session_token,
        )
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return resp.read()

    def list_objects_v2(
        self,
        *,
        bucket: str,
        prefix: str,
        continuation_token: str | None = None,
    ) -> S3ListPage:
        query: dict[str, str] = {"list-type": "2"}
        if prefix:
            query["prefix"] = prefix
        if continuation_token:
            query["continuation-token"] = continuation_token
        url = self._build_url(bucket, query=query)
        raw_xml = self._request(url)
        root = ET.fromstring(raw_xml)
        ns = ""
        if root.tag.startswith("{"):
            ns = root.tag.split("}", 1)[0] + "}"

        objects: list[S3ObjectInfo] = []
        for elem in root.findall(f"{ns}Contents"):
            key = (elem.findtext(f"{ns}Key") or "").strip()
            if not key:
                continue
            etag = (elem.findtext(f"{ns}ETag") or "").strip().strip('"')
            size = int(elem.findtext(f"{ns}Size") or 0)
            last_mod = elem.findtext(f"{ns}LastModified")
            objects.append(
                S3ObjectInfo(key=key, etag=etag, size=size, last_modified=last_mod)
            )

        is_trunc = (root.findtext(f"{ns}IsTruncated") or "").lower() == "true"
        next_tok = root.findtext(f"{ns}NextContinuationToken") if is_trunc else None
        return S3ListPage(objects=objects, next_continuation_token=next_tok)

    def get_object(self, *, bucket: str, key: str) -> bytes:
        url = self._build_url(bucket, key=key)
        return self._request(url)


def _validate_endpoint_url(raw_url: str, *, settings: Settings) -> str:
    cleaned = str(raw_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ConnectorSecurityError("S3 endpoint_url 仅支持 http/https 协议")
    if parsed.username is not None or parsed.password is not None:
        raise ConnectorSecurityError("S3 endpoint_url 禁止内嵌凭据")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ConnectorSecurityError("S3 endpoint_url 缺少主机名")
    if host == _METADATA_HOST:
        raise ConnectorSecurityError("禁止访问云元数据地址")
    try:
        ip_obj = ipaddress.ip_address(host.strip("[]"))
        if ip_obj.is_link_local:
            raise ConnectorSecurityError("禁止访问链路本地地址")
    except ValueError:
        pass

    if not getattr(settings, "connector_s3_allow_private_endpoints", False):
        return validate_safe_public_url(cleaned, resolve_dns=True).rstrip("/")
    return urlunsplit((scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _normalize_extensions(raw: Any) -> list[str]:
    if raw is None:
        return list(_DEFAULT_EXTENSIONS)
    if not isinstance(raw, list) or not raw:
        raise ValueError("extensions 必须是非空扩展名列表")
    out: list[str] = []
    for item in raw:
        ext = str(item or "").strip().lower()
        if not ext.startswith("."):
            ext = f".{ext}"
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"不支持的文件扩展名: {ext}")
        if ext not in out:
            out.append(ext)
    return out


def _safe_external_id(key: str) -> str:
    if len(key) <= 255:
        return key
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"{key[:238]}_{digest}"


class S3Connector:
    """S3 / MinIO 只读增量连接器。"""

    connector_type = "s3"

    def __init__(
        self,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any] | None = None,
        *,
        settings: Settings,
        transport: S3Transport | None = None,
    ) -> None:
        self.settings = settings
        self.secrets = dict(secrets or {})
        self.config = self.validate_config(config, self.secrets, settings=settings)
        self.transport = transport or SigV4S3Transport(
            region=self.config["region"],
            endpoint_url=self.config["endpoint_url"],
            access_key=str(self.secrets.get("access_key_id") or ""),
            secret_key=str(self.secrets.get("secret_access_key") or ""),
            session_token=str(self.secrets.get("session_token") or ""),
        )

    @classmethod
    def validate_config(
        cls,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        *,
        settings: Settings,
    ) -> dict[str, Any]:
        del secrets
        bucket = str(config.get("bucket") or "").strip()
        if not bucket:
            raise ValueError("S3 bucket 不能为空")
        prefix = str(config.get("prefix") or "").strip().lstrip("/")
        region = str(config.get("region") or "us-east-1").strip() or "us-east-1"
        endpoint_url = _validate_endpoint_url(
            str(config.get("endpoint_url") or ""), settings=settings
        )
        extensions = _normalize_extensions(config.get("extensions"))
        max_cap = int(getattr(settings, "connector_max_items_per_sync", 200))
        raw_max = config.get("max_objects", min(200, max_cap))
        max_objects = int(raw_max)
        if max_objects < 1 or max_objects > max_cap:
            raise ValueError(f"max_objects 必须在 1 到 {max_cap} 之间")
        return {
            "bucket": bucket,
            "prefix": prefix,
            "region": region,
            "endpoint_url": endpoint_url,
            "extensions": extensions,
            "max_objects": max_objects,
        }

    def fetch_items(self, *, cursor: Mapping[str, Any] | None = None) -> ConnectorFetchResult:
        prev_objects = dict((cursor or {}).get("objects") or {})
        next_objects: dict[str, dict[str, str]] = {}
        allowed_exts = set(self.config["extensions"])
        max_objects = int(self.config["max_objects"])
        max_bytes = int(getattr(self.settings, "kb_max_upload_bytes", 20 * 1024 * 1024))
        bucket = self.config["bucket"]
        prefix = self.config["prefix"]

        items: list[ConnectorItem] = []
        skipped_unchanged: set[str] = set()
        fetch_errors: list[dict[str, str]] = []
        scanned_count = 0
        token: str | None = None

        while scanned_count < max_objects:
            page = self.transport.list_objects_v2(
                bucket=bucket,
                prefix=prefix,
                continuation_token=token,
            )
            for obj in page.objects:
                if scanned_count >= max_objects:
                    break
                if obj.key.endswith("/"):
                    continue
                ext = Path(obj.key).suffix.lower()
                if ext not in allowed_exts:
                    continue

                scanned_count += 1
                ext_id = _safe_external_id(obj.key)
                filename = Path(obj.key).name
                if obj.size > max_bytes:
                    fetch_errors.append(
                        {
                            "external_id": ext_id,
                            "filename": filename,
                            "error": f"对象大小 {obj.size} 超过上限 {max_bytes} 字节",
                        }
                    )
                    continue

                prev_meta = prev_objects.get(ext_id)
                if (
                    isinstance(prev_meta, Mapping)
                    and obj.etag
                    and prev_meta.get("etag") == obj.etag
                ):
                    skipped_unchanged.add(ext_id)
                    next_objects[ext_id] = {"etag": obj.etag}
                    continue

                try:
                    data = self.transport.get_object(bucket=bucket, key=obj.key)
                except Exception as exc:
                    fetch_errors.append(
                        {"external_id": ext_id, "filename": filename, "error": str(exc)}
                    )
                    continue

                next_objects[ext_id] = {"etag": obj.etag}
                mime, _ = mimetypes.guess_type(filename)
                items.append(
                    ConnectorItem(
                        external_id=ext_id,
                        filename=filename,
                        content=data,
                        mime_type=mime or "application/octet-stream",
                        metadata={"bucket": bucket, "key": obj.key},
                        etag=obj.etag or None,
                        last_modified=obj.last_modified,
                    )
                )

            if not page.next_continuation_token:
                break
            token = page.next_continuation_token

        return ConnectorFetchResult(
            items=items,
            new_cursor={
                "last_synced_at": datetime.now(UTC).isoformat(),
                "objects": next_objects,
            },
            scanned_count=scanned_count,
            skipped_unchanged_ids=skipped_unchanged,
            fetch_errors=fetch_errors,
        )

"""web_crawl 受控网页抓取连接器：SSRF 全链路防护、手动重定向验证与 ETag 增量游标。"""

from __future__ import annotations

import hashlib
import re
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from backend.app.config import Settings
from backend.app.services.connectors.base import ConnectorFetchResult, ConnectorItem
from backend.app.services.connectors.security import (
    ConnectorSecurityError,
    validate_safe_public_url,
)
from backend.docparser import SUPPORTED_EXTENSIONS

_MAX_REDIRECTS = 5
_CONTENT_TYPE_EXT_MAP = {
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "text/markdown": ".md",
    "text/x-markdown": ".md",
    "text/plain": ".txt",
    "application/pdf": ".pdf",
}


class ConnectorFetchError(RuntimeError):
    """外部数据源抓取失败（网络超时、上游不可达或全部种子均失败）。"""


@dataclass(frozen=True)
class WebFetchResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes
    final_url: str


WebFetcher = Callable[[str, dict[str, str], int], WebFetchResponse]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


class _LinkExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for key, val in attrs:
            if key.lower() == "href" and val:
                self.links.append(val.strip())


def _normalize_url_key(url: str) -> str:
    parsed = urlsplit(url.strip())
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", parsed.query, "")
    )


def _safe_external_id(url: str) -> str:
    norm = _normalize_url_key(url)
    if len(norm) <= 255:
        return norm
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return f"{norm[:238]}_{digest}"


def _derive_filename(url: str, content_type: str) -> str:
    parsed = urlsplit(url)
    base_name = Path(parsed.path or "").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base_name).strip("._")
    if not cleaned:
        cleaned = "index"

    ext = Path(cleaned).suffix.lower()
    mime = content_type.split(";", 1)[0].strip().lower()
    mapped_ext = _CONTENT_TYPE_EXT_MAP.get(mime, "")
    if ext not in SUPPORTED_EXTENSIONS:
        chosen_ext = mapped_ext or ".html"
        cleaned = f"{cleaned}{chosen_ext}"
    if len(cleaned) > 120:
        suffix = Path(cleaned).suffix
        cleaned = f"{cleaned[: 120 - len(suffix)]}{suffix}"
    return cleaned


def _default_single_request(
    url: str, headers: dict[str, str], timeout_sec: int
) -> tuple[int, dict[str, str], bytes]:
    opener = urllib.request.build_opener(_NoRedirectHandler)
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            status_code = int(getattr(resp, "status", 200))
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read()
            return status_code, resp_headers, body
    except urllib.error.HTTPError as exc:
        resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        body = exc.read() if exc.fp else b""
        return int(exc.code), resp_headers, body


def _fetch_with_safe_redirects(
    url: str,
    *,
    headers: dict[str, str],
    timeout_sec: int,
    allowed_domains: list[str],
    resolve_dns: bool,
    single_fetcher: WebFetcher | None = None,
) -> WebFetchResponse:
    current_url = validate_safe_public_url(
        url, allowed_domains=allowed_domains, resolve_dns=resolve_dns
    )
    current_headers = dict(headers)
    initial_host = (urlsplit(current_url).hostname or "").lower()

    for _ in range(_MAX_REDIRECTS + 1):
        if single_fetcher is not None:
            resp = single_fetcher(current_url, current_headers, timeout_sec)
            status_code = resp.status_code
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.body
        else:
            status_code, resp_headers, body = _default_single_request(
                current_url, current_headers, timeout_sec
            )

        if status_code in {301, 302, 303, 307, 308}:
            location = resp_headers.get("location", "").strip()
            if not location:
                raise ConnectorFetchError(f"重定向响应缺少 Location 头: {current_url}")
            next_raw = urljoin(current_url, location)
            current_url = validate_safe_public_url(
                next_raw,
                allowed_domains=allowed_domains,
                resolve_dns=resolve_dns,
            )
            next_host = (urlsplit(current_url).hostname or "").lower()
            if next_host != initial_host:
                current_headers = {
                    k: v
                    for k, v in current_headers.items()
                    if k.lower() not in {"authorization", "cookie"}
                }
            continue

        return WebFetchResponse(
            status_code=status_code,
            headers=resp_headers,
            body=body,
            final_url=current_url,
        )

    raise ConnectorFetchError(f"重定向次数超过上限 ({_MAX_REDIRECTS}): {url}")


class WebCrawlConnector:
    """受控公网网页抓取连接器（含 SSRF 防护、同域深度爬取与 ETag 增量游标）。"""

    connector_type = "web_crawl"

    def __init__(
        self,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any] | None = None,
        *,
        settings: Settings,
        fetcher: WebFetcher | None = None,
        resolve_dns: bool = True,
    ) -> None:
        self.settings = settings
        self.secrets = dict(secrets or {})
        self.fetcher = fetcher
        self.resolve_dns = resolve_dns
        self.config = self.validate_config(
            config, self.secrets, settings=settings, resolve_dns=resolve_dns
        )

    @classmethod
    def validate_config(
        cls,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        *,
        settings: Settings,
        resolve_dns: bool = True,
    ) -> dict[str, Any]:
        del secrets
        raw_urls = config.get("urls")
        if not isinstance(raw_urls, list) or not raw_urls:
            raise ValueError("urls 必须是非空 URL 列表")
        if len(raw_urls) > 20:
            raise ValueError("单次最多配置 20 个起始 URL")

        raw_domains = config.get("allowed_domains") or []
        if not isinstance(raw_domains, list):
            raise ValueError("allowed_domains 必须是域名列表")
        allowed_domains = [str(d).strip().lower() for d in raw_domains if str(d or "").strip()]

        clean_urls: list[str] = []
        for u in raw_urls:
            safe_u = validate_safe_public_url(
                str(u or ""),
                allowed_domains=allowed_domains,
                resolve_dns=resolve_dns,
            )
            if safe_u not in clean_urls:
                clean_urls.append(safe_u)

        max_pages_cap = int(getattr(settings, "connector_web_max_pages", 50))
        max_timeout_cap = int(getattr(settings, "connector_web_timeout_sec", 10))
        max_pages = int(config.get("max_pages", min(20, max_pages_cap)))
        max_depth = int(config.get("max_depth", 1))
        timeout_sec = int(config.get("timeout_sec", min(10, max_timeout_cap)))

        if max_pages < 1 or max_pages > max_pages_cap:
            raise ValueError(f"max_pages 必须在 1 到 {max_pages_cap} 之间")
        if max_depth < 0 or max_depth > 3:
            raise ValueError("max_depth 必须在 0 到 3 之间")
        if timeout_sec < 1 or timeout_sec > 60:
            raise ValueError("timeout_sec 必须在 1 到 60 之间")

        include_patterns = [
            str(p).strip() for p in (config.get("include_patterns") or []) if str(p or "").strip()
        ]
        exclude_patterns = [
            str(p).strip() for p in (config.get("exclude_patterns") or []) if str(p or "").strip()
        ]
        return {
            "urls": clean_urls,
            "allowed_domains": allowed_domains,
            "max_pages": max_pages,
            "max_depth": max_depth,
            "timeout_sec": timeout_sec,
            "include_patterns": include_patterns,
            "exclude_patterns": exclude_patterns,
        }

    def _build_request_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"User-Agent": "langchainRag-Connector/1.0"}
        extra_headers = self.secrets.get("headers")
        if isinstance(extra_headers, Mapping):
            for k, v in extra_headers.items():
                if k and v is not None:
                    headers[str(k)] = str(v)
        bearer = str(self.secrets.get("bearer_token") or "").strip()
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        return headers

    def _matches_patterns(self, url: str) -> bool:
        includes = self.config["include_patterns"]
        excludes = self.config["exclude_patterns"]
        if includes and not any(re.search(pat, url) for pat in includes):
            return False
        if excludes and any(re.search(pat, url) for pat in excludes):
            return False
        return True

    def fetch_items(self, *, cursor: Mapping[str, Any] | None = None) -> ConnectorFetchResult:
        prev_pages = dict((cursor or {}).get("pages") or {})
        next_pages: dict[str, dict[str, str]] = {}
        allowed_domains: list[str] = list(self.config["allowed_domains"])
        seed_hosts = {(urlsplit(u).hostname or "").lower() for u in self.config["urls"]}
        effective_domains = allowed_domains or sorted(h for h in seed_hosts if h)

        max_pages = int(self.config["max_pages"])
        max_depth = int(self.config["max_depth"])
        timeout_sec = int(self.config["timeout_sec"])
        base_headers = self._build_request_headers()

        queue: deque[tuple[str, int]] = deque((u, 0) for u in self.config["urls"])
        visited: set[str] = set()
        items: list[ConnectorItem] = []
        skipped_unchanged: set[str] = set()
        fetch_errors: list[dict[str, str]] = []
        scanned_count = 0

        while queue and len(visited) < max_pages:
            raw_url, depth = queue.popleft()
            norm_url = _normalize_url_key(raw_url)
            if norm_url in visited:
                continue
            visited.add(norm_url)
            scanned_count += 1

            ext_id = _safe_external_id(norm_url)
            req_headers = dict(base_headers)
            cached = prev_pages.get(ext_id)
            if isinstance(cached, Mapping):
                if cached.get("etag"):
                    req_headers["If-None-Match"] = str(cached["etag"])
                if cached.get("last_modified"):
                    req_headers["If-Modified-Since"] = str(cached["last_modified"])

            try:
                resp = _fetch_with_safe_redirects(
                    norm_url,
                    headers=req_headers,
                    timeout_sec=timeout_sec,
                    allowed_domains=effective_domains,
                    resolve_dns=self.resolve_dns,
                    single_fetcher=self.fetcher,
                )
            except (ConnectorSecurityError, ConnectorFetchError, Exception) as exc:
                fetch_errors.append(
                    {
                        "external_id": ext_id,
                        "filename": _derive_filename(norm_url, "text/html"),
                        "error": str(exc),
                    }
                )
                continue

            if resp.status_code == 304:
                skipped_unchanged.add(ext_id)
                if isinstance(cached, Mapping):
                    next_pages[ext_id] = {
                        "etag": str(cached.get("etag") or ""),
                        "last_modified": str(cached.get("last_modified") or ""),
                    }
                continue

            if resp.status_code >= 400:
                fetch_errors.append(
                    {
                        "external_id": ext_id,
                        "filename": _derive_filename(resp.final_url, "text/html"),
                        "error": f"HTTP {resp.status_code}",
                    }
                )
                continue

            content_type = resp.headers.get("content-type", "text/html")
            filename = _derive_filename(resp.final_url, content_type)
            etag = resp.headers.get("etag")
            last_modified = resp.headers.get("last-modified")
            next_pages[ext_id] = {
                "etag": etag or "",
                "last_modified": last_modified or "",
            }
            items.append(
                ConnectorItem(
                    external_id=ext_id,
                    filename=filename,
                    content=resp.body,
                    mime_type=content_type.split(";", 1)[0].strip().lower() or "text/html",
                    metadata={"url": resp.final_url, "depth": depth},
                    etag=etag,
                    last_modified=last_modified,
                )
            )

            mime_only = content_type.split(";", 1)[0].strip().lower()
            if depth < max_depth and mime_only in {"text/html", "application/xhtml+xml", ""}:
                extractor = _LinkExtractor()
                try:
                    extractor.feed(resp.body.decode("utf-8", errors="ignore"))
                except Exception:
                    extractor.links = []
                for href in extractor.links:
                    candidate = urljoin(resp.final_url, href)
                    if not self._matches_patterns(candidate):
                        continue
                    try:
                        safe_next = validate_safe_public_url(
                            candidate,
                            allowed_domains=effective_domains,
                            resolve_dns=self.resolve_dns,
                        )
                    except ConnectorSecurityError:
                        continue
                    norm_next = _normalize_url_key(safe_next)
                    if norm_next not in visited:
                        queue.append((norm_next, depth + 1))

        if not items and not skipped_unchanged and fetch_errors:
            raise ConnectorFetchError(f"网页抓取全部失败: {fetch_errors[0]['error']}")

        return ConnectorFetchResult(
            items=items,
            new_cursor={
                "last_crawled_at": datetime.now(UTC).isoformat(),
                "pages": next_pages,
            },
            scanned_count=scanned_count,
            skipped_unchanged_ids=skipped_unchanged,
            fetch_errors=fetch_errors,
        )

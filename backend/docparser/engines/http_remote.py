"""WeKnora 外部 HTTP 解析引擎适配器：MinerU / MinerU Cloud / PaddleOCR-VL。"""

from __future__ import annotations

import base64
import io
import ipaddress
import json
import mimetypes
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from typing import Any

from backend.docparser.config import ParserConfig
from backend.docparser.exceptions import RemoteParserError
from backend.docparser.models import ParsedDocument, ParsedImage, SourceSpan
from backend.docparser.normalizer import normalize_html_tables
from backend.docparser.validator import ValidatedInput

_DATA_URI_IMG_RE = re.compile(
    r"!\[([^\]]*)\]\((data:image/([a-zA-Z0-9+.-]+);base64,([^)]+))\)"
)
_MD_LOCAL_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_METADATA_HOSTS = frozenset({"metadata.google.internal", "169.254.169.254", "100.100.100.200"})


def validate_outbound_url(raw_url: str, *, allow_private: bool = True) -> str:
    url = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise RemoteParserError(f"非法的解析服务地址: {raw_url}")
    host = parsed.hostname.lower()
    if host in _METADATA_HOSTS:
        raise RemoteParserError("出于安全策略禁止访问云厂商元数据地址")
    if not allow_private:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError as exc:
            raise RemoteParserError(f"无法解析服务域名: {host}") from exc
        for info in infos:
            addr = ipaddress.ip_address(info[4][0])
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                raise RemoteParserError(f"出于安全策略禁止访问内网地址: {host}")
    return url


def _extract_data_uri_images(
    markdown: str,
) -> tuple[str, list[ParsedImage]]:
    images: list[ParsedImage] = []
    idx = 0

    def _repl(match: re.Match[str]) -> str:
        nonlocal idx
        alt = match.group(1)
        subtype = match.group(3).lower().split("+")[0]
        b64 = match.group(4).strip()
        try:
            raw = base64.b64decode(b64, validate=False)
        except Exception:
            return match.group(0)
        idx += 1
        ext = "jpg" if subtype == "jpeg" else subtype
        fname = f"inline_{idx:04d}.{ext}"
        ref = f"images/{fname}"
        images.append(
            ParsedImage(
                filename=fname,
                original_ref=ref,
                mime_type=f"image/{subtype}",
                storage_key="",
                data=raw,
            )
        )
        return f"![{alt}]({ref})"

    cleaned = _DATA_URI_IMG_RE.sub(_repl, markdown)
    return cleaned, images


def _multipart_form_data(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content: bytes,
    content_type: str = "application/pdf",
) -> tuple[bytes, str]:
    boundary = f"----docparser-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    chunks.append(f"--{boundary}\r\n".encode())
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode()
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            detail = str(exc.reason)
        raise RemoteParserError(f"远端解析服务返回 HTTP {exc.code}: {detail}") from exc
    except OSError as exc:
        raise RemoteParserError(f"远端解析服务通信失败: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise RemoteParserError("远端解析服务返回非 JSON 响应") from exc
    if not isinstance(data, dict):
        raise RemoteParserError("远端解析服务响应必须是 JSON 对象")
    return data


def _extract_markdown_and_images_from_zip(zip_bytes: bytes) -> tuple[str, list[ParsedImage]]:
    images: list[ParsedImage] = []
    md_text = ""
    img_by_rel: dict[str, ParsedImage] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in sorted(zf.namelist()):
            low = name.lower()
            if low.endswith(".md") and not md_text:
                md_text = zf.read(name).decode("utf-8", errors="replace")
            elif low.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
                raw = zf.read(name)
                mime, _ = mimetypes.guess_type(name)
                fname = name.rsplit("/", 1)[-1]
                parsed_img = ParsedImage(
                    filename=fname,
                    original_ref=name,
                    mime_type=mime or "image/png",
                    storage_key="",
                    data=raw,
                )
                img_by_rel[name] = parsed_img
                img_by_rel[f"images/{fname}"] = parsed_img
                images.append(parsed_img)
    if not md_text:
        raise RemoteParserError("MinerU 结果压缩包中未找到 Markdown 文件")
    return md_text, images


class MinerUEngine:
    """自建 MinerU HTTP 服务解析引擎（支持 V1 /api/v1/tasks 与传统 /file_parse）。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        overrides = config.engine_overrides
        raw_endpoint = overrides.get("mineru_endpoint", "").strip()
        if not raw_endpoint:
            raise RemoteParserError("MinerU endpoint 未配置")
        endpoint = validate_outbound_url(raw_endpoint)
        api_key = overrides.get("mineru_server_api_key", "").strip()
        timeout = min(float(config.docreader_timeout), 1000.0)
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        mime, _ = mimetypes.guess_type(item.filename)
        payload, ctype = _multipart_form_data(
            {
                "parse_method": overrides.get("mineru_parse_method", "auto"),
                "lang_list": overrides.get("mineru_language", "ch"),
                "return_md": "true",
                "return_images": "true",
            },
            "files",
            item.filename,
            item.content,
            content_type=mime or "application/octet-stream",
        )
        req_headers = {**headers, "Content-Type": ctype}
        data = _http_json(
            f"{endpoint}/file_parse",
            method="POST",
            body=payload,
            headers=req_headers,
            timeout=timeout,
        )

        md_content = ""
        raw_images: dict[str, str] = {}
        results = data.get("results")
        if isinstance(results, dict) and results:
            first_entry = next(iter(results.values()))
            if isinstance(first_entry, dict):
                md_content = str(first_entry.get("md_content") or "")
                imgs = first_entry.get("images")
                if isinstance(imgs, dict):
                    raw_images = {str(k): str(v) for k, v in imgs.items()}
        elif isinstance(data.get("md_content"), str):
            md_content = data["md_content"]

        if not md_content.strip():
            raise RemoteParserError("MinerU 未返回有效的 Markdown 内容")

        md_content = normalize_html_tables(md_content)
        md_content, inline_imgs = _extract_data_uri_images(md_content)
        images: list[ParsedImage] = list(inline_imgs)
        for ref_key, b64_val in raw_images.items():
            raw_b64 = b64_val.split(",", 1)[-1]
            try:
                img_bytes = base64.b64decode(raw_b64)
            except Exception:
                continue
            fname = ref_key.rsplit("/", 1)[-1]
            ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else "png"
            mime_t = "image/jpeg" if ext in {"jpg", "jpeg"} else f"image/{ext}"
            images.append(
                ParsedImage(
                    filename=fname,
                    original_ref=ref_key,
                    mime_type=mime_t,
                    storage_key="",
                    data=img_bytes,
                )
            )

        span = SourceSpan(0, len(md_content), json.dumps({"type": "mineru", "page": 1}))
        return ParsedDocument(
            markdown=md_content,
            metadata={"engine": "mineru"},
            sources=(span,),
            images=tuple(images),
            source_sha256=item.sha256,
        )


class MinerUCloudEngine:
    """MinerU Cloud API v4 解析引擎（上传 -> 轮询 -> 解压 Markdown）。"""

    BASE_URL = "https://mineru.net/api/v4"

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        overrides = config.engine_overrides
        api_key = overrides.get("mineru_api_key", "").strip()
        if not api_key:
            raise RemoteParserError("MinerU Cloud API Key 未配置")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        batch_req = json.dumps(
            {
                "enable_formula": True,
                "enable_table": True,
                "language": overrides.get("mineru_language", "ch"),
                "files": [{"name": item.filename, "is_ocr": False}],
            }
        ).encode("utf-8")
        init_res = _http_json(
            f"{self.BASE_URL}/file-urls/batch",
            method="POST",
            body=batch_req,
            headers=headers,
            timeout=60.0,
        )
        data = init_res.get("data") or {}
        batch_id = data.get("batch_id")
        file_urls = data.get("file_urls") or []
        if not batch_id or not file_urls:
            raise RemoteParserError("MinerU Cloud 未返回有效的上传链接")

        put_req = urllib.request.Request(file_urls[0], data=item.content, method="PUT")
        try:
            with urllib.request.urlopen(put_req, timeout=120.0):
                pass
        except OSError as exc:
            raise RemoteParserError(f"MinerU Cloud 上传文件失败: {exc}") from exc

        deadline = time.monotonic() + min(float(config.docreader_timeout), 900.0)
        zip_url = ""
        while time.monotonic() < deadline:
            poll = _http_json(
                f"{self.BASE_URL}/extract-results/batch/{batch_id}",
                headers=headers,
                timeout=30.0,
            )
            items = (poll.get("data") or {}).get("extract_result") or []
            if items:
                state = str(items[0].get("state", "")).lower()
                if state == "done":
                    zip_url = str(items[0].get("full_zip_url") or "")
                    break
                if state == "failed":
                    raise RemoteParserError(f"MinerU Cloud 解析失败: {items[0].get('err_msg')}")
            time.sleep(2.0)

        if not zip_url:
            raise RemoteParserError("MinerU Cloud 轮询结果超时")
        validate_outbound_url(zip_url)
        try:
            with urllib.request.urlopen(zip_url, timeout=120.0) as resp:
                zip_bytes = resp.read()
        except OSError as exc:
            raise RemoteParserError(f"下载 MinerU Cloud 结果包失败: {exc}") from exc

        md_content, images = _extract_markdown_and_images_from_zip(zip_bytes)
        md_content = normalize_html_tables(md_content)
        span = SourceSpan(0, len(md_content), json.dumps({"type": "mineru_cloud", "page": 1}))
        return ParsedDocument(
            markdown=md_content,
            metadata={"engine": "mineru_cloud"},
            sources=(span,),
            images=tuple(images),
            source_sha256=item.sha256,
        )


class PaddleOCRVLEngine:
    """自建 / 云端 PaddleOCR-VL /layout-parsing 解析引擎（对齐 WeKnora paddleocr_vl_converter）。"""

    def __init__(self, *, cloud: bool = False) -> None:
        self.cloud = cloud

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument:
        overrides = config.engine_overrides
        if self.cloud:
            endpoint = validate_outbound_url(
                overrides.get("paddleocr_vl_cloud_endpoint")
                or "https://paddleocr.aistudio-app.com/api/v2/ocr/layout-parsing"
            )
            token = overrides.get("paddleocr_vl_cloud_token", "").strip()
            if not token:
                raise RemoteParserError("PaddleOCR-VL Cloud Token 未配置")
            headers = {"Authorization": f"token {token}", "Content-Type": "application/json"}
        else:
            raw_ep = overrides.get("paddleocr_vl_endpoint", "").strip()
            if not raw_ep:
                raise RemoteParserError("PaddleOCR-VL endpoint 未配置")
            endpoint = validate_outbound_url(raw_ep) + "/layout-parsing"
            headers = {"Content-Type": "application/json"}

        ext = item.resolved_ext().lstrip(".")
        file_type_code = 0 if ext == "pdf" else 1
        body = json.dumps(
            {
                "file": base64.b64encode(item.content).decode("ascii"),
                "fileType": file_type_code,
                "useLayoutDetection": True,
                "mergeTables": True,
                "relevelTitles": True,
                "restructurePages": True,
            }
        ).encode("utf-8")

        resp = _http_json(
            endpoint,
            method="POST",
            body=body,
            headers=headers,
            timeout=min(float(config.docreader_timeout), 1000.0),
        )
        result = resp.get("result") or resp.get("data") or resp
        layout_results = (result or {}).get("layoutParsingResults") or []
        if not isinstance(layout_results, list) or not layout_results:
            raise RemoteParserError("PaddleOCR-VL 未返回有效的 layoutParsingResults")

        md_parts: list[str] = []
        images: list[ParsedImage] = []
        spans: list[SourceSpan] = []
        cursor = 0
        for page_idx, entry in enumerate(layout_results, start=1):
            md_obj = entry.get("markdown") if isinstance(entry, dict) else None
            if not isinstance(md_obj, dict):
                continue
            page_md = normalize_html_tables(str(md_obj.get("text") or "").strip())
            raw_imgs = md_obj.get("images")
            if isinstance(raw_imgs, dict):
                for ref_key, b64_val in raw_imgs.items():
                    if not isinstance(b64_val, str):
                        continue
                    try:
                        img_bytes = base64.b64decode(b64_val.split(",", 1)[-1])
                    except Exception:
                        continue
                    fname = str(ref_key).rsplit("/", 1)[-1]
                    ext_i = fname.rsplit(".", 1)[-1].lower() if "." in fname else "png"
                    mime_i = "image/jpeg" if ext_i in {"jpg", "jpeg"} else f"image/{ext_i}"
                    images.append(
                        ParsedImage(
                            filename=fname,
                            original_ref=str(ref_key),
                            mime_type=mime_i,
                            storage_key="",
                            data=img_bytes,
                        )
                    )
            if page_md:
                if md_parts:
                    md_parts.append("\n\n")
                    cursor += 2
                start = cursor
                md_parts.append(page_md)
                cursor += len(page_md)
                spans.append(
                    SourceSpan(
                        start,
                        cursor,
                        json.dumps({"type": "paddleocr_vl", "page": page_idx}),
                    )
                )

        markdown = "".join(md_parts)
        if not markdown.strip() and not images:
            raise RemoteParserError("PaddleOCR-VL 未提取到有效内容")
        engine_label = "paddleocr_vl_cloud" if self.cloud else "paddleocr_vl"
        return ParsedDocument(
            markdown=markdown,
            metadata={"engine": engine_label, "page_count": str(len(layout_results))},
            sources=tuple(spans),
            images=tuple(images),
            source_sha256=item.sha256,
        )

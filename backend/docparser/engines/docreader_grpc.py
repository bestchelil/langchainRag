"""外部 WeKnora / Python docreader gRPC 引擎适配器。"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Iterable
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

from backend.docparser.config import ParserConfig
from backend.docparser.exceptions import RemoteParserError
from backend.docparser.models import ParsedDocument, ParsedImage, SourceSpan
from backend.docparser.validator import ValidatedInput

_SUPPORTED_REMOTE_ENGINES = frozenset(
    {"builtin", "markitdown", "opendataloader", "local", "simple"}
)


class StreamFrame(Protocol):
    """ReadStreamResponse protobuf 帧最小接口。"""

    meta: Any
    image: Any

    def WhichOneof(self, name: str) -> str | None: ...


@lru_cache(maxsize=4)
def _load_protocol_cached(proto_dir_resolved: str) -> ModuleType:
    path = Path(proto_dir_resolved) / "docreader_pb2.py"
    if not path.is_file():
        raise RemoteParserError(f"找不到 docreader 协议文件: {path}")
    spec = importlib.util.spec_from_file_location("_weknora_docreader_pb2", path)
    if spec is None or spec.loader is None:
        raise RemoteParserError("无法加载 docreader 协议模块")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_protocol(proto_dir: Path) -> ModuleType:
    """按受信任的本地目录加载并缓存 docreader_pb2。"""
    return _load_protocol_cached(str(proto_dir.resolve()))


def decode_read_stream(
    frames: Iterable[StreamFrame],
    *,
    max_image_count: int = 2000,
    max_image_bytes: int = 256 * 1024 * 1024,
    max_markdown_bytes: int = 32 * 1024 * 1024,
    max_source_blocks: int = 200_000,
    max_locator_bytes: int = 4096,
    max_metadata_bytes: int = 1024 * 1024,
    max_image_ref_bytes: int = 8192,
) -> ParsedDocument:
    """消费 gRPC ReadStream：首帧必须为 meta，后续帧为 image；严格校验偏移与容量上限。"""
    if (
        min(
            max_image_count,
            max_image_bytes,
            max_markdown_bytes,
            max_source_blocks,
            max_locator_bytes,
            max_metadata_bytes,
            max_image_ref_bytes,
        )
        <= 0
    ):
        raise ValueError("响应限制必须为正数")
    header = None
    image_bytes = 0
    images: list[ParsedImage] = []
    sources: list[SourceSpan] = []

    for frame in frames:
        kind = frame.WhichOneof("payload")
        if kind == "meta":
            if header is not None:
                raise RemoteParserError("重复的 metadata 帧")
            header = frame.meta
            if header.error:
                raise RemoteParserError(f"docreader 服务端返回解析错误: {header.error}")
            if len(header.markdown_content.encode("utf-8")) > max_markdown_bytes:
                raise RemoteParserError("返回 markdown 超过大小上限")
            metadata_size = sum(
                len(k.encode("utf-8")) + len(v.encode("utf-8")) for k, v in header.metadata.items()
            )
            if metadata_size > max_metadata_bytes:
                raise RemoteParserError("返回 metadata 超过大小上限")
            if len(header.source_blocks) > max_source_blocks:
                raise RemoteParserError("source_blocks 数量超过上限")

            md_len = len(header.markdown_content)
            for block in header.source_blocks:
                if len(block.locator_json.encode("utf-8")) > max_locator_bytes:
                    raise RemoteParserError("source locator 超过大小上限")
                if not 0 <= block.start < block.end <= md_len:
                    raise RemoteParserError("source span 超出 markdown 字符范围")
                try:
                    locator = json.loads(block.locator_json)
                except (ValueError, TypeError) as exc:
                    raise RemoteParserError("非法的 source locator JSON") from exc
                if not isinstance(locator, dict) or not locator.get("type"):
                    raise RemoteParserError("source locator 必须为包含 type 的 JSON 对象")
                sources.append(SourceSpan(block.start, block.end, block.locator_json))

        elif kind == "image":
            if header is None:
                raise RemoteParserError("收到 image 帧之前缺少 metadata 帧")
            image = frame.image
            if not image.image_data and not image.storage_key:
                raise RemoteParserError("image 帧既无字节数据也无 storage_key")
            ref_size = sum(
                len(v.encode("utf-8"))
                for v in (image.filename, image.original_ref, image.mime_type, image.storage_key)
            )
            if ref_size > max_image_ref_bytes:
                raise RemoteParserError("image 元数据超过大小上限")
            image_bytes += len(image.image_data)
            if len(images) >= max_image_count or image_bytes > max_image_bytes:
                raise RemoteParserError("返回图片数量或总字节超过上限")
            images.append(
                ParsedImage(
                    filename=image.filename,
                    original_ref=image.original_ref,
                    mime_type=image.mime_type,
                    storage_key=image.storage_key,
                    data=bytes(image.image_data),
                )
            )
        else:
            raise RemoteParserError("收到未知或空流帧")

    if header is None:
        raise RemoteParserError("缺少 metadata 帧")
    if not header.markdown_content.strip() and not images:
        raise RemoteParserError("docreader 返回空解析结果")

    return ParsedDocument(
        markdown=header.markdown_content,
        metadata=dict(header.metadata),
        sources=tuple(sources),
        images=tuple(images),
    )


def _open_channel(config: ParserConfig):
    import grpc

    address = config.docreader_address.strip()
    proto_dir = config.docreader_proto_dir.strip()
    if not address or not proto_dir:
        raise RemoteParserError("docreader_address 与 docreader_proto_dir 未配置")
    if config.docreader_timeout <= 0:
        raise RemoteParserError("docreader_timeout 必须为正数")
    if config.docreader_auth_token and not config.docreader_tls:
        raise RemoteParserError("启用 docreader_auth_token 时必须开启 TLS")

    protocol = load_protocol(Path(proto_dir))
    max_msg = config.max_file_bytes + 1024 * 1024
    options = [
        ("grpc.max_send_message_length", max_msg),
        ("grpc.max_receive_message_length", max_msg),
    ]
    channel = (
        grpc.secure_channel(address, grpc.ssl_channel_credentials(), options=options)
        if config.docreader_tls
        else grpc.insecure_channel(address, options=options)
    )
    metadata = (
        (("authorization", f"Bearer {config.docreader_auth_token}"),)
        if config.docreader_auth_token
        else ()
    )
    return protocol, channel, metadata


def list_remote_engines(config: ParserConfig, *, timeout: float = 3.0) -> list[dict[str, Any]]:
    """调用远程 docreader ListEngines RPC 获取远端可用引擎列表（对齐 WeKnora）。"""
    import grpc

    protocol, channel, metadata = _open_channel(config)
    req = protocol.ListEnginesRequest(config_overrides=dict(config.engine_overrides or {}))
    try:
        with channel:
            call = channel.unary_unary(
                "/docreader.DocReader/ListEngines",
                request_serializer=protocol.ListEnginesRequest.SerializeToString,
                response_deserializer=protocol.ListEnginesResponse.FromString,
            )
            resp = call(req, timeout=min(timeout, config.docreader_timeout), metadata=metadata)
    except grpc.RpcError as exc:
        raise RemoteParserError(f"docreader ListEngines 失败: {exc.code()}") from exc
    except Exception as exc:
        raise RemoteParserError(f"docreader ListEngines 异常: {type(exc).__name__}") from exc

    return [
        {
            "name": eng.name,
            "description": eng.description,
            "file_types": list(eng.file_types),
            "available": bool(eng.available),
            "unavailable_reason": eng.unavailable_reason,
        }
        for eng in resp.engines
    ]


class DocReaderGrpcEngine:
    """调用外部 WeKnora / Python docreader gRPC 服务的引擎实现。"""

    def parse(
        self,
        item: ValidatedInput,
        config: ParserConfig,
        *,
        remote_engine_override: str | None = None,
    ) -> ParsedDocument:
        import grpc

        remote_engine = (
            remote_engine_override
            or ("builtin" if config.engine == "auto" else config.engine)
        )
        if remote_engine not in _SUPPORTED_REMOTE_ENGINES:
            raise RemoteParserError(f"不支持的远程引擎: {remote_engine}")

        protocol, channel, metadata = _open_channel(config)
        overrides = dict(config.engine_overrides or {})
        if config.pdf_force_scanned:
            overrides.setdefault("pdf_force_scanned", "true")

        request = protocol.ReadRequest(
            file_content=item.content,
            file_name=item.filename,
            file_type=item.resolved_ext().lstrip("."),
            config=protocol.ReadConfig(
                parser_engine=remote_engine,
                parser_engine_overrides=overrides,
            ),
        )
        try:
            with channel:
                call = channel.unary_stream(
                    "/docreader.DocReader/ReadStream",
                    request_serializer=protocol.ReadRequest.SerializeToString,
                    response_deserializer=protocol.ReadStreamResponse.FromString,
                )
                doc = decode_read_stream(
                    call(request, timeout=config.docreader_timeout, metadata=metadata)
                )
        except RemoteParserError:
            raise
        except grpc.RpcError as exc:
            raise RemoteParserError(f"docreader gRPC 调用失败: {exc.code()}") from exc
        except Exception as exc:
            raise RemoteParserError(f"docreader 调用异常: {type(exc).__name__}") from exc

        return replace(
            doc,
            metadata={**doc.metadata, "engine": f"docreader:{remote_engine}"},
            source_sha256=item.sha256,
        )

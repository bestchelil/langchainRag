"""Python gRPC 流式 DocReader 服务端（实现 WeKnora docreader.proto 契约）。"""

from __future__ import annotations

import hmac
import logging
import os
import re
import signal
from collections.abc import Iterator
from concurrent import futures
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import grpc

from backend.docparser.config import ParserConfig
from backend.docparser.engines.docreader_grpc import load_protocol
from backend.docparser.engines.office_text import OfficeTextLocalEngine, SimpleFormatEngine
from backend.docparser.engines.optional_local import (
    MarkItDownEngine,
    OpenDataLoaderEngine,
    markitdown_available,
    opendataloader_available,
)
from backend.docparser.engines.pdf_local import PdfLocalEngine
from backend.docparser.models import ParsedDocument, ParsedImage
from backend.docparser.normalizer import normalize_html_tables
from backend.docparser.validator import ValidatedInput, validate_and_sniff

logger = logging.getLogger(__name__)
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def to_valid_utf8_text(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _SURROGATE_RE.sub("\ufffd", text)
    return cleaned.encode("utf-8", errors="replace").decode("utf-8")


@dataclass(frozen=True)
class DocReaderServerConfig:
    host: str = "0.0.0.0"
    port: int = 50051
    max_workers: int = 4
    max_file_size_mb: int = 50
    proto_dir: str = str(Path(__file__).resolve().parents[1] / "proto" / "docreader")
    auth_token: str = ""
    tls_cert_path: str = ""
    tls_key_path: str = ""
    pdf_render_dpi: int = 200
    pdf_jpeg_quality: int = 85

    @classmethod
    def from_env(cls) -> DocReaderServerConfig:
        return cls(
            host=os.environ.get("DOCREADER_GRPC_HOST", "0.0.0.0"),
            port=int(os.environ.get("DOCREADER_GRPC_PORT", "50051")),
            max_workers=max(1, int(os.environ.get("DOCREADER_GRPC_MAX_WORKERS", "4"))),
            max_file_size_mb=max(1, int(os.environ.get("MAX_FILE_SIZE_MB", "50"))),
            proto_dir=os.environ.get(
                "DOCREADER_PROTO_DIR",
                str(Path(__file__).resolve().parents[1] / "proto" / "docreader"),
            ),
            auth_token=os.environ.get("DOCREADER_AUTH_TOKEN", "").strip(),
            tls_cert_path=os.environ.get("DOCREADER_TLS_CERT", "").strip(),
            tls_key_path=os.environ.get("DOCREADER_TLS_KEY", "").strip(),
            pdf_render_dpi=max(72, int(os.environ.get("DOCREADER_PDF_RENDER_DPI", "200"))),
            pdf_jpeg_quality=min(
                95, max(1, int(os.environ.get("DOCREADER_PDF_JPEG_QUALITY", "85")))
            ),
        )


class _BearerAuthInterceptor(grpc.ServerInterceptor):
    def __init__(self, expected_token: str) -> None:
        self._expected = f"Bearer {expected_token}".encode()

    def intercept_service(self, continuation: Any, handler_call_details: Any) -> Any:
        method = getattr(handler_call_details, "method", "")
        if method.startswith("/grpc.health."):
            return continuation(handler_call_details)
        md = dict(handler_call_details.invocation_metadata or ())
        auth = str(md.get("authorization", "")).encode("utf-8")
        if not hmac.compare_digest(auth, self._expected):
            def _deny_unary(_request: Any, context: grpc.ServicerContext) -> None:
                context.abort(grpc.StatusCode.UNAUTHENTICATED, "invalid auth token")

            def _deny_stream(_request: Any, context: grpc.ServicerContext) -> Iterator[Any]:
                context.abort(grpc.StatusCode.UNAUTHENTICATED, "invalid auth token")
                return iter(())

            if "ReadStream" not in method:
                return grpc.unary_unary_rpc_method_handler(_deny_unary)
            return grpc.unary_stream_rpc_method_handler(_deny_stream)
        return continuation(handler_call_details)


def _source_blocks_to_proto(protocol: Any, doc: ParsedDocument) -> list[Any]:
    out = []
    for sp in doc.sources:
        out.append(
            protocol.SourceBlock(
                start=sp.start,
                end=sp.end,
                locator_json=sp.locator_json,
            )
        )
    return out


def _image_to_proto(protocol: Any, img: ParsedImage) -> Any:
    return protocol.ImageRef(
        filename=img.filename,
        original_ref=img.original_ref,
        mime_type=img.mime_type,
        storage_key=img.storage_key,
        image_data=img.data,
    )


class PythonDocReaderServicer:
    """实现 WeKnora DocReader gRPC 服务接口（Read / ReadStream / ListEngines / GetInfo）。"""

    def __init__(self, server_config: DocReaderServerConfig) -> None:
        self.config = server_config
        self.protocol = load_protocol(Path(server_config.proto_dir))
        self._pdf = PdfLocalEngine()
        self._office = OfficeTextLocalEngine()
        self._simple = SimpleFormatEngine()
        self._markitdown = MarkItDownEngine()
        self._opendataloader = OpenDataLoaderEngine()

    def _build_parser_config(self, request: Any) -> tuple[str, ParserConfig]:
        cfg = request.config
        engine = (cfg.parser_engine if cfg else "") or "builtin"
        overrides = dict(cfg.parser_engine_overrides) if cfg else {}
        force_scanned = str(overrides.get("pdf_force_scanned", "")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        max_bytes = self.config.max_file_size_mb * 1024 * 1024
        parser_cfg = ParserConfig(
            engine=engine,  # type: ignore[arg-type]
            max_file_bytes=max_bytes,
            pdf_force_scanned=force_scanned,
            pdf_render_dpi=self.config.pdf_render_dpi,
            pdf_jpeg_quality=self.config.pdf_jpeg_quality,
            engine_overrides=overrides,
        )
        return engine.strip().lower(), parser_cfg

    def _validate_request(self, request: Any, parser_cfg: ParserConfig) -> ValidatedInput:
        if request.url:
            raise ValueError("当前 Python DocReader 暂不直接抓取 URL，请通过连接器抓取内容后传入")
        filename = request.file_name or (
            f"document.{request.file_type}" if request.file_type else ""
        )
        return validate_and_sniff(
            bytes(request.file_content),
            filename=filename,
            max_file_bytes=parser_cfg.max_file_bytes,
        )

    def _parse_stream_or_full(
        self, engine: str, item: ValidatedInput, parser_cfg: ParserConfig
    ) -> tuple[ParsedDocument, int, Iterator[ParsedImage]]:
        ext = item.resolved_ext()
        if engine == "simple":
            doc = self._simple.parse(item, parser_cfg)
            return doc, len(doc.images), iter(doc.images)
        if engine == "markitdown":
            doc = self._markitdown.parse(item, parser_cfg)
            return doc, len(doc.images), iter(doc.images)
        if engine == "opendataloader":
            doc = self._opendataloader.parse(item, parser_cfg)
            return doc, len(doc.images), iter(doc.images)

        # builtin / local 默认对 PDF 启用惰性流式逐页路由
        if ext == ".pdf":
            stream = self._pdf.parse_stream(item, parser_cfg)
            return stream.document, stream.image_count, stream.images

        if ext in {".ppt", ".pptx"}:
            doc = self._markitdown.parse(item, parser_cfg)
            return doc, len(doc.images), iter(doc.images)

        doc = self._office.parse(item, parser_cfg)
        return doc, len(doc.images), iter(doc.images)

    def Read(self, request: Any, _context: grpc.ServicerContext) -> Any:
        try:
            engine, parser_cfg = self._build_parser_config(request)
            item = self._validate_request(request, parser_cfg)
            doc, _, image_iter = self._parse_stream_or_full(engine, item, parser_cfg)
            all_images = list(image_iter)
            md = normalize_html_tables(to_valid_utf8_text(doc.markdown))
            return self.protocol.ReadResponse(
                markdown_content=md,
                image_refs=[_image_to_proto(self.protocol, img) for img in all_images],
                image_dir_path="",
                metadata={str(k): to_valid_utf8_text(str(v)) for k, v in doc.metadata.items()},
                source_blocks=(
                    _source_blocks_to_proto(self.protocol, doc) if md == doc.markdown else []
                ),
            )
        except Exception as exc:
            logger.exception("DocReader Read 执行失败：%s", exc)
            return self.protocol.ReadResponse(error=str(exc))

    def ReadStream(self, request: Any, _context: grpc.ServicerContext) -> Iterator[Any]:
        try:
            engine, parser_cfg = self._build_parser_config(request)
            item = self._validate_request(request, parser_cfg)
            doc, image_count, image_iter = self._parse_stream_or_full(engine, item, parser_cfg)
            md = normalize_html_tables(to_valid_utf8_text(doc.markdown))
            source_blocks = (
                _source_blocks_to_proto(self.protocol, doc) if md == doc.markdown else []
            )
        except Exception as exc:
            logger.exception("DocReader ReadStream 初始化失败：%s", exc)
            yield self.protocol.ReadStreamResponse(
                meta=self.protocol.ReadStreamMeta(error=str(exc))
            )
            return

        yield self.protocol.ReadStreamResponse(
            meta=self.protocol.ReadStreamMeta(
                markdown_content=md,
                image_dir_path="",
                metadata={str(k): to_valid_utf8_text(str(v)) for k, v in doc.metadata.items()},
                image_count=image_count,
                source_blocks=source_blocks,
            )
        )
        for img in image_iter:
            yield self.protocol.ReadStreamResponse(
                image=_image_to_proto(self.protocol, img)
            )

    def ListEngines(self, _request: Any, _context: grpc.ServicerContext) -> Any:
        mk_ok, mk_reason = markitdown_available()
        odl_ok, odl_reason = opendataloader_available()
        engines = [
            self.protocol.ParserEngineInfo(
                name="builtin",
                description="Python DocReader 内置流式解析引擎（逐页 PDF 路由 + Office/文本）",
                file_types=["pdf", "docx", "xlsx", "xlsm", "txt", "md", "csv", "json", "html"],
                available=True,
                unavailable_reason="",
            ),
            self.protocol.ParserEngineInfo(
                name="markitdown",
                description="MarkItDown 解析引擎（PPT/PPTX/CSV/Office）",
                file_types=[
                    "md", "markdown", "pdf", "docx", "doc",
                    "pptx", "ppt", "xlsx", "xls", "csv",
                ],
                available=mk_ok,
                unavailable_reason=mk_reason,
            ),
            self.protocol.ParserEngineInfo(
                name="opendataloader",
                description="OpenDataLoader PDF 版面解析引擎（需 Java 11+）",
                file_types=["pdf"],
                available=odl_ok,
                unavailable_reason=odl_reason,
            ),
        ]
        return self.protocol.ListEnginesResponse(engines=engines)

    def PreprocessImage(self, _request: Any, _context: grpc.ServicerContext) -> Any:
        return self.protocol.PreprocessImageResponse(
            fallback_needed=True,
            status="not_configured",
        )

    def GetInfo(self, _request: Any, _context: grpc.ServicerContext) -> Any:
        return self.protocol.GetInfoResponse(
            version=os.environ.get("DOCREADER_VERSION", "python-docreader-1.0"),
            commit_id=os.environ.get("DOCREADER_COMMIT_ID", "local"),
        )


def build_generic_handler(servicer: PythonDocReaderServicer) -> grpc.GenericRpcHandler:
    p = servicer.protocol
    handlers = {
        "Read": grpc.unary_unary_rpc_method_handler(
            servicer.Read,
            request_deserializer=p.ReadRequest.FromString,
            response_serializer=p.ReadResponse.SerializeToString,
        ),
        "ReadStream": grpc.unary_stream_rpc_method_handler(
            servicer.ReadStream,
            request_deserializer=p.ReadRequest.FromString,
            response_serializer=p.ReadStreamResponse.SerializeToString,
        ),
        "ListEngines": grpc.unary_unary_rpc_method_handler(
            servicer.ListEngines,
            request_deserializer=p.ListEnginesRequest.FromString,
            response_serializer=p.ListEnginesResponse.SerializeToString,
        ),
        "PreprocessImage": grpc.unary_unary_rpc_method_handler(
            servicer.PreprocessImage,
            request_deserializer=p.PreprocessImageRequest.FromString,
            response_serializer=p.PreprocessImageResponse.SerializeToString,
        ),
        "GetInfo": grpc.unary_unary_rpc_method_handler(
            servicer.GetInfo,
            request_deserializer=p.GetInfoRequest.FromString,
            response_serializer=p.GetInfoResponse.SerializeToString,
        ),
    }
    return grpc.method_handlers_generic_handler("docreader.DocReader", handlers)


def create_grpc_server(
    server_config: DocReaderServerConfig | None = None,
) -> tuple[grpc.Server, int]:
    cfg = server_config or DocReaderServerConfig.from_env()
    servicer = PythonDocReaderServicer(cfg)
    max_msg = cfg.max_file_size_mb * 1024 * 1024 + 1024 * 1024
    interceptors: list[grpc.ServerInterceptor] = (
        [_BearerAuthInterceptor(cfg.auth_token)] if cfg.auth_token else []
    )
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=cfg.max_workers),
        options=[
            ("grpc.max_send_message_length", max_msg),
            ("grpc.max_receive_message_length", max_msg),
        ],
        interceptors=interceptors,
    )
    server.add_generic_rpc_handlers((build_generic_handler(servicer),))

    bind_target = f"{cfg.host}:{cfg.port}"
    if cfg.tls_cert_path and cfg.tls_key_path:
        cert = Path(cfg.tls_cert_path).read_bytes()
        key = Path(cfg.tls_key_path).read_bytes()
        creds = grpc.ssl_server_credentials([(key, cert)])
        bound_port = server.add_secure_port(bind_target, creds)
    else:
        bound_port = server.add_insecure_port(bind_target)
    return server, bound_port


def main() -> None:
    logging.basicConfig(
        level=getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    cfg = DocReaderServerConfig.from_env()
    server, bound_port = create_grpc_server(cfg)
    server.start()
    logger.info("Python DocReader gRPC 服务已启动，监听地址 %s:%d", cfg.host, bound_port)
    signal.signal(signal.SIGTERM, lambda _sig, _frame: server.stop(0))
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        logger.info("正在停止 Python DocReader gRPC 服务...")
        server.stop(0).wait()


if __name__ == "__main__":
    main()

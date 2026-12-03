"""Explicit, opt-in gRPC transport using a trusted upstream generated module."""

import hashlib
import importlib.util
from dataclasses import replace
from pathlib import Path
from types import ModuleType

from backend.app.services.weknora_reader import ParsedDocument, decode_read_stream


def load_protocol(proto_dir: Path) -> ModuleType:
    """Load trusted local generated code, never a user-uploaded directory."""
    path = proto_dir.resolve() / "docreader_pb2.py"
    spec = importlib.util.spec_from_file_location("_weknora_docreader_pb2", path)
    if spec is None or spec.loader is None:
        raise ValueError("cannot load docreader protocol")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse_bytes(
    address: str, content: bytes, *, file_name: str, protocol: ModuleType,
    timeout: float = 1800, tls: bool = False, token: str = "",
    max_file_bytes: int = 50 * 1024 * 1024, engine: str = "builtin",
) -> ParsedDocument:
    """Call ReadStream with in-memory source bytes; no fallback on failures.

    The caller supplies the original filename for protocol metadata. The exact
    bytes sent to the trusted parser are hashed into ``source_sha256``.
    """
    import grpc

    if not address.strip() or timeout <= 0 or max_file_bytes <= 0:
        raise ValueError("address, positive timeout and file limit are required")
    if engine not in {"builtin", "opendataloader", "markitdown"}:
        raise ValueError("unsupported explicit parser engine")
    if token and not tls:
        raise ValueError("docreader token requires TLS")
    if not isinstance(content, bytes) or not content or len(content) > max_file_bytes:
        raise ValueError("source is empty or exceeds configured file limit")
    request = protocol.ReadRequest(
        file_content=content, file_name=file_name,
        file_type=Path(file_name).suffix.lstrip(".").lower(),
        config=protocol.ReadConfig(parser_engine=engine),
    )
    options = [("grpc.max_send_message_length", max_file_bytes + 1024 * 1024),
               ("grpc.max_receive_message_length", max_file_bytes + 1024 * 1024)]
    channel = (grpc.secure_channel(address, grpc.ssl_channel_credentials(), options=options)
               if tls else grpc.insecure_channel(address, options=options))
    with channel:
        call = channel.unary_stream(
            "/docreader.DocReader/ReadStream",
            request_serializer=lambda message: message.SerializeToString(),
            response_deserializer=protocol.ReadStreamResponse.FromString,
        )
        metadata = (("authorization", f"Bearer {token}"),) if token else ()
        result = decode_read_stream(call(request, timeout=timeout, metadata=metadata))
        return replace(result, source_sha256=hashlib.sha256(content).hexdigest())


def parse_file(
    address: str, source: Path, *, protocol: ModuleType, timeout: float = 1800,
    tls: bool = False, token: str = "", max_file_bytes: int = 50 * 1024 * 1024,
    engine: str = "builtin",
) -> ParsedDocument:
    """Read a local source and delegate to :func:`parse_bytes`."""
    if not address.strip() or timeout <= 0 or max_file_bytes <= 0:
        raise ValueError("address, positive timeout and file limit are required")
    if engine not in {"builtin", "opendataloader", "markitdown"}:
        raise ValueError("unsupported explicit parser engine")
    if token and not tls:
        raise ValueError("docreader token requires TLS")
    with source.open("rb") as incoming:
        content = incoming.read(max_file_bytes + 1)
    return parse_bytes(
        address, content, file_name=source.name, protocol=protocol,
        timeout=timeout, tls=tls, token=token, max_file_bytes=max_file_bytes,
        engine=engine,
    )


def preprocess_image(
    address: str,
    image_data: bytes,
    *,
    protocol: ModuleType,
    timeout: float = 30,
    tls: bool = False,
    token: str = "",
    max_image_bytes: int = 20 * 1024 * 1024,
) -> bytes:
    """Call WeKnora DocReader.PreprocessImage RPC for OCR/orientation preprocessing."""
    import grpc

    if not address.strip() or timeout <= 0 or max_image_bytes <= 0:
        raise ValueError("address, positive timeout and size limit are required")
    if token and not tls:
        raise ValueError("docreader token requires TLS")
    if not isinstance(image_data, bytes) or not image_data or len(image_data) > max_image_bytes:
        raise ValueError("image is empty or exceeds configured limit")

    req_cls = getattr(protocol, "PreprocessImageRequest", None)
    resp_cls = getattr(protocol, "PreprocessImageResponse", None)
    if req_cls is None or resp_cls is None:
        raise ValueError("docreader protocol does not define PreprocessImage")

    request = req_cls(image_data=image_data)
    options = [
        ("grpc.max_send_message_length", max_image_bytes + 1024 * 1024),
        ("grpc.max_receive_message_length", max_image_bytes + 1024 * 1024),
    ]
    channel = (
        grpc.secure_channel(address, grpc.ssl_channel_credentials(), options=options)
        if tls
        else grpc.insecure_channel(address, options=options)
    )
    with channel:
        call = channel.unary_unary(
            "/docreader.DocReader/PreprocessImage",
            request_serializer=lambda msg: msg.SerializeToString(),
            response_deserializer=resp_cls.FromString,
        )
        metadata = (("authorization", f"Bearer {token}"),) if token else ()
        response = call(request, timeout=timeout, metadata=metadata)
        processed = getattr(response, "processed_image", b"")
        return bytes(processed) if processed else image_data

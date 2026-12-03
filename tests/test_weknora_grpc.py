import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.app.services.knowledge_isolation import validate_snapshot
from backend.app.services.parse_artifacts import save_parse_artifact
from backend.app.services.weknora_grpc import load_protocol, parse_bytes, parse_file

PROTO_DIR = Path(__file__).resolve().parents[2] / "WeKnora" / "docreader" / "proto"


@pytest.mark.parametrize("engine", ["builtin", "opendataloader"])
def test_real_protobuf_grpc_roundtrip(tmp_path, engine):
    grpc = pytest.importorskip("grpc")
    if not (PROTO_DIR / "docreader_pb2.py").exists():
        pytest.skip("upstream generated protocol not available")
    protocol = load_protocol(PROTO_DIR)
    seen = []

    def read(request, context):
        seen.append(request)
        yield protocol.ReadStreamResponse(meta=protocol.ReadStreamMeta(
            markdown_content="中文😀", metadata={"engine": "builtin"},
            source_blocks=[protocol.SourceBlock(
                start=0, end=3, locator_json='{"type":"pdf","page":1}',
            )],
        ))
        yield protocol.ReadStreamResponse(image=protocol.ImageRef(
            filename="page.png", original_ref="page.png", image_data=b"image",
        ))

    server = grpc.server(ThreadPoolExecutor(max_workers=1))
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
        "docreader.DocReader", {"ReadStream": grpc.unary_stream_rpc_method_handler(
            read, request_deserializer=protocol.ReadRequest.FromString,
            response_serializer=lambda response: response.SerializeToString(),
        )},
    ),))
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        source = tmp_path / "sample.pdf"
        source.write_bytes(b"sample")
        result = parse_file(f"127.0.0.1:{port}", source, protocol=protocol, timeout=5,
                            engine=engine)
        direct = parse_bytes(f"127.0.0.1:{port}", b"sample", file_name="sample.pdf",
                             protocol=protocol, timeout=5, engine=engine)
        assert result.markdown == "中文😀"
        assert direct.source_sha256 == result.source_sha256
        assert result.images[0].data == b"image"
        assert seen[0].config.parser_engine == engine
        assert seen[0].file_content == b"sample"
        assert result.source_sha256 == hashlib.sha256(seen[0].file_content).hexdigest()
        source.write_bytes(b"different after parsing")
        run = save_parse_artifact(tmp_path / "snapshots", result, engine=engine)
        assert validate_snapshot(run.parent, run.name).source_sha256 == result.source_sha256
        assert seen[0].file_type == "pdf"
    finally:
        server.stop(0).wait()


def test_rejects_token_without_tls_before_reading_file():
    with pytest.raises(ValueError, match="requires TLS"):
        parse_file("localhost:50051", Path("missing.pdf"), protocol=None, token="secret")


class _FakeMessage:
    def __init__(self, **fields):
        self.__dict__.update(fields)

    def SerializeToString(self):
        return b"request"


class _FakeProtocol:
    class ReadConfig(_FakeMessage):
        pass

    class ReadRequest(_FakeMessage):
        pass

    class ReadStreamResponse:
        @staticmethod
        def FromString(_payload):
            return None


class _FakeGrpc:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.channels = []

    def ssl_channel_credentials(self):
        return "TLS-CREDENTIALS"

    def insecure_channel(self, address, options=()):
        return self._channel("insecure", address, options)

    def secure_channel(self, address, credentials, options=()):
        return self._channel("secure", address, options, credentials)

    def _channel(self, kind, address, options, credentials=None):
        channel = _FakeChannel(self, kind, address, options, credentials)
        self.channels.append(channel)
        return channel


class _FakeChannel:
    def __init__(self, grpc, kind, address, options, credentials):
        self.grpc = grpc
        self.kind = kind
        self.address = address
        self.options = options
        self.credentials = credentials

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def unary_stream(self, _path, request_serializer, response_deserializer):
        def call(request, timeout, metadata):
            self.grpc.calls.append((request, timeout, metadata,
                                    request_serializer, response_deserializer))
            return iter(self.grpc.response)

        return call


def _fake_response():
    meta = _FakeMessage(
        error="", markdown_content="parsed", metadata={"kind": "fake"},
        source_blocks=[_FakeMessage(start=0, end=6, locator_json='{"type":"txt"}')],
    )
    return [_FakeMessage(WhichOneof=lambda name: "meta", meta=meta)]


def test_parse_bytes_uses_exact_request_metadata_and_hash(monkeypatch):
    fake_grpc = _FakeGrpc(_fake_response())
    monkeypatch.setitem(__import__("sys").modules, "grpc", fake_grpc)

    content = b"exact\\x00bytes"
    result = parse_bytes(
        "parser.invalid:443", content, file_name="Report.PDF",
        protocol=_FakeProtocol, engine="opendataloader", max_file_bytes=100,
    )

    request, timeout, metadata, *_ = fake_grpc.calls[0]
    assert request.file_content == content
    assert request.file_name == "Report.PDF"
    assert request.file_type == "pdf"
    assert request.config.parser_engine == "opendataloader"
    assert timeout == 1800
    assert metadata == ()
    assert result.source_sha256 == hashlib.sha256(content).hexdigest()
    assert fake_grpc.channels[0].kind == "insecure"


def test_parse_bytes_tls_and_token_are_configured_on_fake_grpc(monkeypatch):
    fake_grpc = _FakeGrpc(_fake_response())
    monkeypatch.setitem(__import__("sys").modules, "grpc", fake_grpc)

    parse_bytes(
        "parser.invalid:443", b"payload", file_name="x.txt",
        protocol=_FakeProtocol, tls=True, token="secret", max_file_bytes=100,
    )

    assert fake_grpc.channels[0].kind == "secure"
    assert fake_grpc.channels[0].credentials == "TLS-CREDENTIALS"
    assert fake_grpc.calls[0][2] == (("authorization", "Bearer secret"),)


def test_parse_bytes_rejects_over_limit_before_creating_channel(monkeypatch):
    fake_grpc = _FakeGrpc(_fake_response())
    monkeypatch.setitem(__import__("sys").modules, "grpc", fake_grpc)

    with pytest.raises(ValueError, match="exceeds configured file limit"):
        parse_bytes("parser.invalid:443", b"1234", file_name="x.txt",
                    protocol=_FakeProtocol, max_file_bytes=3)
    assert fake_grpc.channels == []


@pytest.mark.parametrize("kwargs", [
    {"address": "", "timeout": 1},
    {"address": "parser.invalid:443", "timeout": 0},
    {"address": "parser.invalid:443", "engine": "unknown"},
    {"address": "parser.invalid:443", "token": "secret"},
])
def test_parse_file_preflights_invalid_options_before_opening(kwargs):
    class NoOpenPath:
        name = "never-opened.txt"

        def open(self, *_args, **_kwargs):
            raise AssertionError("parse_file opened the source before preflight")

    with pytest.raises(ValueError):
        parse_file(protocol=_FakeProtocol, source=NoOpenPath(), **kwargs)

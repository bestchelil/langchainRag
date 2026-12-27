"""FastAPI 可选的 OpenTelemetry 链路追踪初始化（兼容 OTLP/Jaeger）。"""

from __future__ import annotations

import logging

from fastapi import FastAPI

from backend.app.config import Settings

logger = logging.getLogger(__name__)


def setup_telemetry(app: FastAPI, settings: Settings) -> bool:
    """在 `otel_enabled=True` 且已安装 OpenTelemetry 依赖时为 FastAPI 接入追踪。"""
    if not settings.otel_enabled:
        return False
    try:
        from opentelemetry import trace  # type: ignore[missing-import]
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (  # type: ignore[missing-import]
            OTLPSpanExporter,
        )
        from opentelemetry.instrumentation.fastapi import (  # type: ignore[missing-import]
            FastAPIInstrumentor,
        )
        from opentelemetry.sdk.resources import Resource  # type: ignore[missing-import]
        from opentelemetry.sdk.trace import TracerProvider  # type: ignore[missing-import]
        from opentelemetry.sdk.trace.export import (  # type: ignore[missing-import]
            BatchSpanProcessor,
        )
    except ImportError:
        logger.warning("未安装 OpenTelemetry 依赖包，跳过链路追踪接入")
        return False

    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint, insecure=True)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app)
    return True

"""Optional OpenTelemetry tracing setup for FastAPI (OTLP/Jaeger compatible)."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from backend.app.config import Settings

logger = logging.getLogger(__name__)


def setup_telemetry(app: FastAPI, settings: Settings) -> bool:
    """Instrument FastAPI when `otel_enabled=True` and OpenTelemetry packages exist."""
    if not settings.otel_enabled:
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning("OpenTelemetry packages not installed; skipping instrumentation")
        return False

    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint, insecure=True)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app)
    return True

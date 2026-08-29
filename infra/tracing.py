"""OpenTelemetry -> Cloud Trace export (flag-guarded Should-have)."""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def setup_tracing(project_id: str) -> None:
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider()
        provider.add_span_processor(
            BatchSpanProcessor(CloudTraceSpanExporter(project_id=project_id or None))
        )
        trace.set_tracer_provider(provider)
        log.info("Cloud Trace export enabled")
    except ImportError:
        log.warning("ENABLE_TRACING set but tracing extras not installed; skipping")

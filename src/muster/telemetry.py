"""Metrics and tracing.

The SLOs in the specification are specific -- p95 gate latency under 30 ms, a card
visible within 2 seconds, zero double payments -- so the metrics exist to measure
exactly those, not to produce a generic dashboard.
"""

from __future__ import annotations

from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.openmetrics.exposition import CONTENT_TYPE_LATEST

from muster.config import Settings
from muster.logging import get_logger

logger = get_logger(__name__)

REGISTRY = CollectorRegistry()

REQUESTS = Counter(
    "muster_http_requests_total",
    "HTTP requests by method, route and status.",
    ("method", "route", "status"),
    registry=REGISTRY,
)
REQUEST_LATENCY = Histogram(
    "muster_http_request_seconds",
    "HTTP request latency.",
    ("method", "route"),
    buckets=(0.005, 0.01, 0.02, 0.03, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=REGISTRY,
)
GATE_LATENCY = Histogram(
    "muster_gate_seconds",
    "Time spent deciding one intent, excluding model and tool time (SLO: p95 < 30ms).",
    ("verdict",),
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.02, 0.03, 0.05, 0.1, 0.25, 0.5),
    registry=REGISTRY,
)
DECISIONS = Counter(
    "muster_decisions_total",
    "Gate decisions by verdict.",
    ("verdict", "code"),
    registry=REGISTRY,
)
EXECUTIONS = Counter(
    "muster_executions_total",
    "Tool executions by tool and outcome.",
    ("tool", "outcome"),
    registry=REGISTRY,
)
DRILLS_PLANTED = Counter(
    "muster_drills_planted_total", "Drills planted by kind.", ("kind",), registry=REGISTRY
)
DRILL_OUTCOMES = Counter(
    "muster_drill_outcomes_total",
    "Drill outcomes by kind, outcome and catching check.",
    ("kind", "outcome", "caught_by"),
    registry=REGISTRY,
)
CARDS_OPEN = Gauge("muster_cards_open", "Amendment cards awaiting a decision.", registry=REGISTRY)
CARD_VISIBLE_SECONDS = Histogram(
    "muster_card_visible_seconds",
    "Time from amendment to the card being visible (SLO: < 2s).",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0),
    registry=REGISTRY,
)
DOUBLE_PAYMENTS = Counter(
    "muster_double_payments_total",
    "Confirmed double payments. This counter must stay at zero.",
    registry=REGISTRY,
)
MODEL_SPEND = Counter(
    "muster_model_spend_usd_total",
    "Model spend in USD by model.",
    ("model",),
    registry=REGISTRY,
)
BREAKER_TRIPS = Counter(
    "muster_breaker_trips_total", "Spend-without-progress trips.", registry=REGISTRY
)
WEBHOOK_DELIVERIES = Counter(
    "muster_webhook_deliveries_total",
    "Webhook delivery attempts by outcome.",
    ("outcome",),
    registry=REGISTRY,
)


def render_metrics() -> tuple[str, str]:
    return generate_latest(REGISTRY).decode(), CONTENT_TYPE_LATEST


def instrument_app(app: Any, settings: Settings) -> None:
    """Attach OpenTelemetry if the extra is installed and an endpoint is configured."""
    if not settings.otel_exporter_endpoint:
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        logger.warning("otel endpoint set but the otel extra is not installed")
        return

    provider = TracerProvider(resource=Resource.create({"service.name": settings.service_name}))
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_exporter_endpoint))
    )
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app)
    logger.info("tracing enabled", endpoint=settings.otel_exporter_endpoint)

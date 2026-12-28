import logging
import os
from importlib.metadata import version
from urllib.parse import urlsplit

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent, InstrumentationSettings

log = logging.getLogger(__name__)

ENDPOINT_VARIABLES = ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT")


def find_trace_endpoint() -> str | None:
	"""The OTLP endpoint for traces, from the standard OpenTelemetry
	variables; None when traces are off."""
	if os.environ.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
		return None
	for name in ENDPOINT_VARIABLES:
		endpoint = os.environ.get(name, "").strip()
		if endpoint:
			return endpoint
	return None


def instrument_agents(processor: SpanProcessor) -> TracerProvider:
	"""Trace every run of every LLM agent through `processor`, with
	prompts and answers but never images."""
	resource = Resource.create({"service.name": "webcomply", "service.version": version("webcomply")})
	provider = TracerProvider(resource=resource)
	provider.add_span_processor(processor)
	settings = InstrumentationSettings(tracer_provider=provider, include_binary_content=False)
	Agent.instrument_all(settings)
	return provider


def start_traces() -> TracerProvider | None:
	"""Send LLM traces to the OTLP endpoint set in the environment, if
	any. The exporter reads the endpoint and headers itself; the last
	spans are sent when the program exits."""
	endpoint = find_trace_endpoint()
	if endpoint is None:
		return None
	log.info("LLM traces are sent to %s (OpenTelemetry)", urlsplit(endpoint).hostname or endpoint)
	return instrument_agents(BatchSpanProcessor(OTLPSpanExporter()))

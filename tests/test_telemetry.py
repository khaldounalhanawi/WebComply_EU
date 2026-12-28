import base64
from collections.abc import Generator

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent
from pydantic_ai.models.test import TestModel

from webcomply.gate_llm import create_gate_agent
from webcomply.telemetry import find_trace_endpoint, instrument_agents, start_traces

FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"screenshot-bytes" * 20


@pytest.fixture
def otel_env(monkeypatch: pytest.MonkeyPatch) -> Generator[pytest.MonkeyPatch]:
	"""No OpenTelemetry variables set, and agents left uninstrumented
	afterwards."""
	for name in ("OTEL_SDK_DISABLED", "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
		monkeypatch.delenv(name, raising=False)
	yield monkeypatch
	Agent.instrument_all(False)


def test_traces_are_off_without_an_endpoint(otel_env: pytest.MonkeyPatch) -> None:
	assert find_trace_endpoint() is None
	assert start_traces() is None


def test_the_traces_endpoint_wins_over_the_general_one(otel_env: pytest.MonkeyPatch) -> None:
	otel_env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://general.example")
	assert find_trace_endpoint() == "https://general.example"
	otel_env.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "https://traces.example/v1/traces")
	assert find_trace_endpoint() == "https://traces.example/v1/traces"


def test_the_standard_off_switch_wins(otel_env: pytest.MonkeyPatch) -> None:
	otel_env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://general.example")
	otel_env.setenv("OTEL_SDK_DISABLED", "true")
	assert find_trace_endpoint() is None


def test_an_endpoint_starts_traces(otel_env: pytest.MonkeyPatch) -> None:
	otel_env.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
	provider = start_traces()
	assert provider is not None
	provider.shutdown()


async def test_every_agent_is_traced_with_prompts_but_without_images(otel_env: pytest.MonkeyPatch) -> None:
	exporter = InMemorySpanExporter()
	instrument_agents(SimpleSpanProcessor(exporter))
	await create_gate_agent(TestModel()).run("Host: shop.example")
	await Agent(TestModel()).run([BinaryContent(data=FAKE_PNG, media_type="image/png"), "Screenshot: 1366x768"])
	spans = exporter.get_finished_spans()
	recorded = " ".join(str(dict(span.attributes or {})) for span in spans)
	assert {span.resource.attributes["service.name"] for span in spans} == {"webcomply"}
	assert "Host: shop.example" in recorded
	assert "Screenshot: 1366x768" in recorded
	assert base64.b64encode(FAKE_PNG).decode() not in recorded
	assert "screenshot-bytes" not in recorded

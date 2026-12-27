import time

from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from webcomply.gate_llm import create_gate_agent
from webcomply.llm import describe_llm_error, describe_model, measure_usage, ping_model
from webcomply.vision_llm import create_vision_agent


async def test_startup_check_passes_with_a_working_model() -> None:
	problem, usage = await ping_model(create_gate_agent(TestModel()))
	assert problem is None
	assert usage.requests == 1
	assert usage.input_tokens > 0


async def test_startup_check_reports_an_unusable_model() -> None:
	problem, _ = await ping_model(create_gate_agent("anthropic:claude-haiku-5-5"))
	assert problem is not None  # no key here, and real requests are blocked in tests


async def test_startup_check_works_for_any_agent() -> None:
	vision_problem, _ = await ping_model(create_vision_agent(TestModel()))
	plain_problem, _ = await ping_model(Agent(TestModel()))
	assert vision_problem is None
	assert plain_problem is None


def test_model_name_from_a_string_or_a_model() -> None:
	assert describe_model(create_gate_agent("anthropic:claude-haiku-5-5")) == "anthropic:claude-haiku-5-5"
	assert describe_model(create_gate_agent(TestModel())) == "test:test"


def test_error_is_one_short_line() -> None:
	line = describe_llm_error(ValueError("bad\nanswer   " + "x" * 300))
	assert line.startswith("ValueError: bad answer ")
	assert "\n" not in line
	assert len(line) == 200


def test_usage_is_copied_from_pydantic_ai_with_the_seconds() -> None:
	usage = measure_usage(RunUsage(requests=2, input_tokens=100, output_tokens=10), time.monotonic() - 1.5)
	assert (usage.requests, usage.input_tokens, usage.output_tokens) == (2, 100, 10)
	assert usage.duration_s >= 1.5

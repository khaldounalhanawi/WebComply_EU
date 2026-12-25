import time

from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from webcomply.gate_llm import create_gate_agent
from webcomply.llm import (
	PING_STEP,
	count_run_usage,
	describe_llm_error,
	describe_model,
	note_usage,
	ping_model,
	run_usage,
)
from webcomply.vision_llm import create_vision_agent


async def test_startup_check_passes_with_a_working_model() -> None:
	assert await ping_model(create_gate_agent(TestModel())) is None


async def test_startup_check_reports_an_unusable_model() -> None:
	problem = await ping_model(create_gate_agent("anthropic:claude-haiku-5-5"))
	assert problem is not None  # no key here, and real requests are blocked in tests


async def test_startup_check_works_for_any_agent() -> None:
	assert await ping_model(create_vision_agent(TestModel())) is None
	assert await ping_model(Agent(TestModel())) is None


def test_model_name_from_a_string_or_a_model() -> None:
	assert describe_model(create_gate_agent("anthropic:claude-haiku-5-5")) == "anthropic:claude-haiku-5-5"
	assert describe_model(create_gate_agent(TestModel())) == "test:test"


def test_error_is_one_short_line() -> None:
	line = describe_llm_error(ValueError("bad\nanswer   " + "x" * 300))
	assert line.startswith("ValueError: bad answer ")
	assert "\n" not in line
	assert len(line) == 200


async def test_startup_check_counts_toward_the_run_usage() -> None:
	with count_run_usage() as totals:
		await ping_model(create_gate_agent(TestModel()))
	assert [(row.step, row.model, row.calls) for row in totals] == [(PING_STEP, "test:test", 1)]
	assert totals[0].usage.requests == 1
	assert totals[0].usage.input_tokens > 0
	assert run_usage.get() is None


async def test_a_failed_startup_check_is_counted_too() -> None:
	with count_run_usage() as totals:
		await ping_model(create_gate_agent("anthropic:claude-haiku-5-5"))
	assert totals[0].calls == 1


def test_usage_adds_up_per_step_and_model() -> None:
	two_requests = RunUsage(requests=2, input_tokens=100, output_tokens=10)
	with count_run_usage() as totals, count_run_usage() as inner:
		assert inner is totals
		first = note_usage("gate V5", "a:model", two_requests, time.monotonic())
		note_usage("gate V5", "a:model", two_requests, time.monotonic())
		note_usage("gate V5", "b:model", two_requests, time.monotonic())
	assert first.requests == 2
	assert first.input_tokens == 100
	rows = [(row.model, row.calls, row.usage.input_tokens) for row in totals]
	assert rows == [("a:model", 2, 200), ("b:model", 1, 100)]


def test_usage_outside_a_run_is_only_returned() -> None:
	usage = note_usage("gate V5", "a:model", RunUsage(requests=1, output_tokens=5), time.monotonic())
	assert usage.output_tokens == 5
	assert run_usage.get() is None

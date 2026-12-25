from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from webcomply.gate_llm import create_gate_agent
from webcomply.llm import describe_llm_error, describe_model, ping_model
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

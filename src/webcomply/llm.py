import re
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModelSettings
from pydantic_ai.usage import RunUsage

from webcomply.records import LlmStepUsage, LlmUsage

NO_THINKING = AnthropicModelSettings(anthropic_thinking={"type": "disabled"}, anthropic_effort="low")
PING_PROMPT = "Reply with the single word OK."
PING_STEP = "startup check"
PING_SETTINGS = AnthropicModelSettings(max_tokens=10, timeout=15, max_retries=0, **NO_THINKING)

HIDDEN_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
DELIMITER = re.compile(r"</?\s*website_content\s*>", re.IGNORECASE)

run_usage: ContextVar[list[LlmStepUsage] | None] = ContextVar("run_usage", default=None)


def describe_model(agent: Agent[None, Any]) -> str:
	"""The model's name for the evidence, e.g. `anthropic:claude-haiku-5-5`."""
	model = agent.model
	if isinstance(model, Model):
		return f"{model.system}:{model.model_name}"
	return str(model)


def describe_llm_error(error: Exception) -> str:
	"""One line about a failed call. Provider messages don't contain the key."""
	message = " ".join(str(error).split())
	return f"{type(error).__name__}: {message}"[:200]


@contextmanager
def count_run_usage() -> Generator[list[LlmStepUsage]]:
	"""Add up the usage of every LLM call made inside the block, per step and model. Inside an outer block, the
	outer totals are used."""
	totals = run_usage.get()
	if totals is not None:
		yield totals
		return
	totals = []
	previous = run_usage.set(totals)
	try:
		yield totals
	finally:
		run_usage.reset(previous)


def note_usage(step: str, model: str, usage: RunUsage, started: float) -> LlmUsage:
	"""The usage of one LLM step (all attempts, since the monotonic time `started`), also added to the run's
	totals when they are counted."""
	call_usage = LlmUsage(
		requests=usage.requests,
		input_tokens=usage.input_tokens,
		output_tokens=usage.output_tokens,
		duration_s=round(time.monotonic() - started, 2),
	)
	totals = run_usage.get()
	if totals is None:
		return call_usage
	matches = [row for row in totals if row.step == step and row.model == model]
	if matches:
		row = matches[0]
	else:
		row = LlmStepUsage(step=step, model=model)
		totals.append(row)
	row.calls += 1
	row.usage = row.usage.plus(call_usage)
	return call_usage


async def ping_model(agent: Agent[None, Any]) -> str | None:
	"""Startup check: one tiny call to the agent's model. None if it answered, else why not."""
	usage = RunUsage()
	started = time.monotonic()
	problem = None
	try:
		ping_agent = Agent(agent.model, model_settings=PING_SETTINGS)
		await ping_agent.run(PING_PROMPT, usage=usage)
	except Exception as error:  # wrong model name, no or wrong key, no credit, local model missing, ...
		problem = describe_llm_error(error)
	note_usage(PING_STEP, describe_model(agent), usage, started)
	return problem

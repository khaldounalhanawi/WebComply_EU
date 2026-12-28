import re
import time
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModelSettings
from pydantic_ai.usage import RunUsage

from webcomply.records import LlmUsage

NO_THINKING = AnthropicModelSettings(anthropic_thinking={"type": "disabled"}, anthropic_effort="low")
PING_PROMPT = "Reply with the single word OK."
PING_SETTINGS = AnthropicModelSettings(max_tokens=10, timeout=15, max_retries=0, **NO_THINKING)

HIDDEN_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
DELIMITER = re.compile(r"</?\s*website_content\s*>", re.IGNORECASE)


def describe_model(agent: Agent[None, Any]) -> str:
	"""The model's name for the evidence, e.g.
	`anthropic:claude-haiku-5-5`."""
	model = agent.model
	if isinstance(model, Model):
		return f"{model.system}:{model.model_name}"
	return str(model)


def describe_llm_error(error: Exception) -> str:
	"""One line about a failed call. Provider messages don't contain
	the key."""
	message = " ".join(str(error).split())
	return f"{type(error).__name__}: {message}"[:200]


def measure_usage(usage: RunUsage, started: float) -> LlmUsage:
	"""The usage of one LLM step for its record: Pydantic AI's counts
	for all attempts, and the seconds since the monotonic time
	`started`."""
	return LlmUsage(
		requests=usage.requests,
		input_tokens=usage.input_tokens,
		output_tokens=usage.output_tokens,
		duration_s=round(time.monotonic() - started, 2),
	)


async def ping_model(agent: Agent[None, Any]) -> tuple[str | None, LlmUsage]:
	"""Startup check: one tiny call to the agent's model. Returns why
	it failed (None if it answered) and the call's usage, which counts
	toward the bill either way."""
	usage = RunUsage()
	started = time.monotonic()
	problem = None
	try:
		ping_agent = Agent(agent.model, model_settings=PING_SETTINGS)
		await ping_agent.run(PING_PROMPT, usage=usage)
	except Exception as error:  # wrong model name, no or wrong key, no credit, local model missing, ...
		problem = describe_llm_error(error)
	return problem, measure_usage(usage, started)

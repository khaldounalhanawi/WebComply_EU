import re
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModelSettings

# Shared by every LLM step (gate V5, vision V6, and later ones): settings, text cleaning, naming, errors, startup ping.

# Claude Haiku 5.5 thinks by default, and thinking tokens count against `max_tokens`: with thinking on, a small cap is
# used up before any answer is written. So thinking is off and effort is low (thinking can only be turned off at effort
# `high` or below). No `temperature`: Haiku 5.5 rejects non-default sampling values. The `anthropic_` settings are
# ignored by other providers.
NO_THINKING = AnthropicModelSettings(anthropic_thinking={"type": "disabled"}, anthropic_effort="low")
PING_PROMPT = "Reply with the single word OK."  # the startup check's tiny call
PING_SETTINGS = AnthropicModelSettings(max_tokens=10, timeout=15, max_retries=0, **NO_THINKING)

# Control characters and invisible direction / zero-width marks, which can hide text from a human reader.
HIDDEN_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
DELIMITER = re.compile(r"</?\s*website_content\s*>", re.IGNORECASE)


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


async def ping_model(agent: Agent[None, Any]) -> str | None:
	"""Startup check: one tiny call to the agent's model. None if it answered, else why not."""
	try:
		ping_agent = Agent(agent.model, model_settings=PING_SETTINGS)
		await ping_agent.run(PING_PROMPT)
	except Exception as error:  # wrong model name, no or wrong key, no credit, local model missing, ...
		return describe_llm_error(error)
	return None

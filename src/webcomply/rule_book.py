from functools import cache
from importlib.resources import files
from typing import Literal

import yaml
from pydantic import BaseModel

# What must exist before a rule is judged (`rules.yaml`, `needs`); `judge.check_need` tells why one is missing.
Need = Literal["banner", "first_layer", "reject", "accept", "reject_closed", "settings", "save_clicked"]


class RuleSource(BaseModel):
	"""A legal or technical source of a rule: a passage ID (later the
	legal knowledge base's) and its readable name."""

	id: str
	text: str


class RuleEntry(BaseModel):
	"""One rule of `rules.yaml`: what turns the law into a check."""

	id: str
	name: str
	needs: list[Need] = []
	threshold: dict[str, float] = {}
	rationale: str
	exemptions: list[str] = []
	sources: list[RuleSource]


class RuleBook(BaseModel):
	"""Every rule the judge decides, in the order they are shown."""

	version: int
	rules: list[RuleEntry]


@cache
def load_rule_book() -> RuleBook:
	"""`rules.yaml` from the package, checked; read once per run."""
	text = (files("webcomply") / "rules" / "rules.yaml").read_text(encoding="utf-8")
	data = yaml.safe_load(text)
	return RuleBook.model_validate(data)

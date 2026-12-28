import hashlib
import json
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

RULES_FILE = "rules.json"
LOCK_FILE = "lock.json"


class CmpRulesError(Exception):
	"""The shipped autoconsent rules can't be used; the message says
	why."""


@dataclass(frozen=True, eq=False)
class CmpRules:
	"""The pinned autoconsent rules (detection parts only), loaded
	once per run. Rules for a site (`urlPattern`) come first, then the
	general ones, as in autoconsent."""

	version: str  # the release tag, e.g. "v18.9.0"
	commit: str
	sha256: str  # of `rules.json`, as approved in `lock.json`
	page_rules: list[dict[str, Any]]  # rules that run in the page itself
	frame_rules: list[dict[str, Any]]  # rules that run inside iframes

	@property
	def label(self) -> str:
		return f"autoconsent {self.version}"


def load_cmp_rules() -> CmpRules:
	"""Read the shipped rules and refuse them if their SHA-256 is not
	the one approved in `lock.json`."""
	folder = files("webcomply") / "rules" / "autoconsent"
	try:
		lock = json.loads((folder / LOCK_FILE).read_text(encoding="utf-8"))
		data = (folder / RULES_FILE).read_bytes()
	except (OSError, ValueError) as error:
		raise CmpRulesError(f"the autoconsent rules can't be read: {error}") from error
	digest = hashlib.sha256(data).hexdigest()
	if digest != lock["sha256"]:
		message = f"{RULES_FILE} has SHA-256 {digest}, but {LOCK_FILE} approves {lock['sha256']}"
		raise CmpRulesError(f"the autoconsent rules were changed: {message}; run scripts/update_autoconsent.py")

	rules = json.loads(data)
	rules.sort(key=lambda rule: not rule.get("runContext", {}).get("urlPattern"))
	page_rules = [rule for rule in rules if rule.get("runContext", {}).get("main", True)]
	frame_rules = [rule for rule in rules if rule.get("runContext", {}).get("frame", False)]
	return CmpRules(
		version=lock["version"],
		commit=lock["commit"],
		sha256=digest,
		page_rules=page_rules,
		frame_rules=frame_rules,
	)

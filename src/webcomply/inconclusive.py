from datetime import UTC, datetime

from webcomply.records import CaptchaOutcome, GateResult, ReasonCode, RuleResult, ScanRecord, ScanResult
from webcomply.rule_book import load_rule_book

# How a captcha site that was never solved ends: reason code and readable reason.
CAPTCHA_ENDINGS: dict[CaptchaOutcome, tuple[ReasonCode, str]] = {
	"skipped": ("captcha_skipped", "captcha not solved: skipped (--captcha skip)"),
	"no_human": ("captcha_skipped", "captcha not solved: no one to solve it (headless or no terminal)"),
	"not_solved_in_time": ("captcha_unsolved", "captcha not solved in time"),
	"window_closed": ("captcha_window_closed", "browser window closed during the captcha wait"),
	"captcha_after_human": ("captcha_after_human", "captcha still there after the human step"),
	"deferred": ("captcha_deferred", "captcha site deferred to a later run"),
}


def find_gate_reason(gate: GateResult) -> ReasonCode | None:
	"""The reason code of a gate that blocked the page; None when the
	gate did not block it."""
	if gate.status != "blocked":
		return None
	if gate.rule is None:
		return "not_loaded"
	if gate.rule == "V1":
		return "http_error"
	if gate.rule == "V2":
		return "bot_wall"
	if gate.rule == "V5" and gate.llm is not None and gate.llm.label == "blocked":
		return "bot_wall"
	return "error_page"  # V3 error phrase, V5 `error`


def find_reason(record: ScanRecord, gate: GateResult) -> tuple[ReasonCode | None, str]:
	"""Why the scan never saw the real site: reason code and readable
	reason. The code is None when it did see it, or its captcha step
	has not ended yet."""
	step = record.captcha
	if step is not None and step.outcome in CAPTCHA_ENDINGS:
		reason_code, text = CAPTCHA_ENDINGS[step.outcome]
		return reason_code, f"{text} ({gate.reason})"
	gate_reason = find_gate_reason(gate)
	vision = record.banner.vision if record.banner is not None else None
	answer = vision.answer if vision is not None and vision.unsure is None else None  # an unsure answer can't decide
	if gate_reason is None and answer is not None and answer.verdict == "error_page":  # V6: no real page after all
		return "vision_error_page", f"V6: vision check saw an error page ({answer.short_reason})"
	return gate_reason, gate.reason


def mark_inconclusive(reason: str) -> dict[str, RuleResult]:
	"""Every rule of `rules.yaml` INCONCLUSIVE for the same reason."""
	rules = {}
	for rule in load_rule_book().rules:
		sources = [source.id for source in rule.sources]
		rules[rule.id] = RuleResult(state="INCONCLUSIVE", reason=reason, sources=sources)
	return rules


def build_inconclusive(record: ScanRecord) -> ScanResult | None:
	"""Node 4: the verdict on a scan that never saw the real site
	(INCONCLUSIVE, every rule of `rules.yaml` INCONCLUSIVE), or on a
	deferred captcha site (pending). None when the scan saw the real
	site, or its captcha step has not ended yet."""
	gate = record.gate
	if gate is None:
		return None
	reason_code, reason = find_reason(record, gate)
	if reason_code is None:
		return None
	step = record.captcha
	look = record.first_look
	pending = reason_code == "captcha_deferred"
	book = load_rule_book()
	rules = {} if pending else mark_inconclusive(reason)
	return ScanResult(
		scan_id=record.scan_id,
		url=record.url,
		status="pending" if pending else "INCONCLUSIVE",
		reason_code=reason_code,
		reason=reason,
		rules=rules,
		rules_version=None if pending else book.version,
		decided_at=datetime.now(UTC),
		screenshot_file=look.screenshot_file if look is not None else None,
		gate_rule=gate.rule,
		vendor=gate.vendor,
		llm_label=gate.llm.label if gate.llm is not None else None,
		captcha_outcome=step.outcome if step is not None else None,
	)

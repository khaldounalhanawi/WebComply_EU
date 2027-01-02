from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from webcomply.inconclusive import build_inconclusive
from webcomply.records import (
	BannerSearch,
	CaptchaOutcome,
	CaptchaStep,
	FirstLook,
	GateResult,
	LlmCallRecord,
	ScanRecord,
	VisionAnswer,
	VisionResult,
	VisionUnsure,
)
from webcomply.rule_book import load_rule_book

CAPTCHA_GATE = GateResult(status="captcha", rule="V2", reason="V2: Cloudflare challenge page", vendor="Cloudflare")


def make_record(gate: GateResult | None, captcha: CaptchaStep | None = None) -> ScanRecord:
	look = FirstLook(attempts=1, status=403, screenshot_file="screenshots/01_first_look.png")
	return ScanRecord(
		scan_id="20261223T100000Z_example.com",
		url="https://example.com/",
		site_domain="example.com",
		scan_dir=Path("unused"),
		started_at=datetime.now(UTC),
		first_look=look,
		gate=gate,
		captcha=captcha,
	)


def make_llm_call(label: Literal["error", "blocked"]) -> LlmCallRecord:
	return LlmCallRecord(model="test", prompt_hash="0", prompt="", label=label, short_reason="test")


@pytest.mark.parametrize(
	("gate", "reason_code"),
	[
		(GateResult(status="blocked", reason="page not loaded: connection refused"), "not_loaded"),
		(GateResult(status="blocked", rule="V1", reason="V1: HTTP 503"), "http_error"),
		(GateResult(status="blocked", rule="V2", reason="V2: Akamai block page", vendor="Akamai"), "bot_wall"),
		(GateResult(status="blocked", rule="V3", reason='V3: error phrase "bad gateway"'), "error_page"),
		(GateResult(status="blocked", rule="V5", reason="V5: blocked", llm=make_llm_call("blocked")), "bot_wall"),
		(GateResult(status="blocked", rule="V5", reason="V5: error", llm=make_llm_call("error")), "error_page"),
	],
)
def test_blocked_gate_gives_inconclusive(gate: GateResult, reason_code: str) -> None:
	result = build_inconclusive(make_record(gate))
	assert result is not None
	assert result.status == "INCONCLUSIVE"
	assert result.reason_code == reason_code
	assert result.reason == gate.reason
	assert result.seal_hash is None  # set by `finish_site` after the seal
	rule_ids = [rule.id for rule in load_rule_book().rules]
	assert list(result.rules) == rule_ids
	assert {rule.state for rule in result.rules.values()} == {"INCONCLUSIVE"}
	assert result.rules["C2"].reason == gate.reason


def test_result_points_to_the_evidence() -> None:
	gate = GateResult(status="blocked", rule="V5", reason="V5: blocked", vendor=None, llm=make_llm_call("blocked"))
	result = build_inconclusive(make_record(gate))
	assert result is not None
	assert result.screenshot_file == "screenshots/01_first_look.png"
	assert result.gate_rule == "V5"
	assert result.llm_label == "blocked"
	assert result.captcha_outcome is None


@pytest.mark.parametrize(
	("outcome", "reason_code"),
	[
		("skipped", "captcha_skipped"),
		("no_human", "captcha_skipped"),
		("not_solved_in_time", "captcha_unsolved"),
		("window_closed", "captcha_window_closed"),
		("captcha_after_human", "captcha_after_human"),
	],
)
def test_unsolved_captcha_gives_inconclusive(outcome: CaptchaOutcome, reason_code: str) -> None:
	step = CaptchaStep(outcome=outcome, first_gate=CAPTCHA_GATE)
	result = build_inconclusive(make_record(CAPTCHA_GATE, step))
	assert result is not None
	assert result.status == "INCONCLUSIVE"
	assert result.reason_code == reason_code
	assert result.reason.endswith("(V2: Cloudflare challenge page)")
	assert result.vendor == "Cloudflare"
	assert result.captcha_outcome == outcome


def test_deferred_captcha_is_pending_not_a_verdict() -> None:
	step = CaptchaStep(outcome="deferred", first_gate=CAPTCHA_GATE)
	result = build_inconclusive(make_record(CAPTCHA_GATE, step))
	assert result is not None
	assert result.status == "pending"
	assert result.reason_code == "captcha_deferred"
	assert result.rules == {}  # not judged yet: the later run carries the verdict


@pytest.mark.parametrize(
	"gate",
	[
		GateResult(status="valid", reason="no sign of a block, captcha or error page"),
		GateResult(status="valid", rule="V4", reason="V4: no cookies", gate_unsure=True),
		CAPTCHA_GATE,  # captcha step not ended yet: the captcha round finishes the site
		None,
	],
)
def test_no_verdict_from_node_4(gate: GateResult | None) -> None:
	assert build_inconclusive(make_record(gate)) is None


def test_solved_captcha_is_judged_by_the_page_after_it() -> None:
	valid = GateResult(status="valid", reason="no sign of a block, captcha or error page")
	step = CaptchaStep(outcome="solved", first_gate=CAPTCHA_GATE)
	assert build_inconclusive(make_record(valid, step)) is None
	blocked = GateResult(status="blocked", rule="V1", reason="V1: HTTP 403")
	result = build_inconclusive(make_record(blocked, step))
	assert result is not None
	assert result.reason_code == "http_error"
	assert result.captcha_outcome == "solved"


def test_reload_without_captcha_is_judged_by_the_new_look() -> None:
	blocked = GateResult(status="blocked", rule="V2", reason="V2: Imperva block page", vendor="Imperva")
	step = CaptchaStep(outcome="no_captcha_on_reload", first_gate=CAPTCHA_GATE)
	result = build_inconclusive(make_record(blocked, step))
	assert result is not None
	assert result.reason_code == "bot_wall"
	assert result.vendor == "Imperva"


def make_vision_record(verdict: Literal["error_page", "no_consent_banner"], unsure: VisionUnsure | None) -> ScanRecord:
	"""A scan whose gate passed and whose vision check (node 7)
	answered `verdict`."""
	answer = VisionAnswer(seen="a white page with a message", verdict=verdict, short_reason="Access denied page")
	vision = VisionResult(model="test", prompt_hash="0", prompt="", answer=answer, unsure=unsure)
	record = make_record(GateResult(status="valid", reason="V5: normal"))
	record.banner = BannerSearch(started_at=datetime.now(UTC), vision=vision, banner_unsure=unsure)
	return record


def test_vision_error_page_gives_inconclusive() -> None:
	result = build_inconclusive(make_vision_record("error_page", None))
	assert result is not None
	assert result.reason_code == "vision_error_page"
	assert result.reason == "V6: vision check saw an error page (Access denied page)"


@pytest.mark.parametrize(("verdict", "unsure"), [("error_page", "disagreed"), ("no_consent_banner", None)])
def test_unsure_or_other_vision_answer_gives_no_verdict(
	verdict: Literal["error_page", "no_consent_banner"], unsure: VisionUnsure | None
) -> None:
	assert build_inconclusive(make_vision_record(verdict, unsure)) is None

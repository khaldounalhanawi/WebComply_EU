import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from webcomply.banner_checks import check_c2, check_c3a, check_c3b, check_c3c, check_i1, check_n2, find_button
from webcomply.consent_checks import (
	check_after_lookup,
	check_c1,
	check_c4,
	check_c5,
	check_c6,
	check_c8,
	check_v5u,
)
from webcomply.evidence import SUMS_FILE
from webcomply.inconclusive import build_inconclusive
from webcomply.records import RuleResult, ScanRecord, ScanResult, ScanStatus
from webcomply.rule_book import Need, RuleEntry, load_rule_book
from webcomply.writer import RECORD_FILE, write_result

log = logging.getLogger(__name__)

type Check = Callable[[ScanRecord, RuleEntry], RuleResult]

# One check per rule ID of `rules.yaml`; each runs only once the rule's `needs` are met.
CHECKS: dict[str, Check] = {
	"C1": check_c1,
	"C2": check_c2,
	"C3a": check_c3a,
	"C3b": check_c3b,
	"C3c": check_c3c,
	"C4": check_c4,
	"C5": check_c5,
	"C6": check_c6,
	"C7a": check_after_lookup,
	"C7b": check_after_lookup,
	"C8": check_c8,
	"I1": check_i1,
	"N2": check_n2,
	"V5u": check_v5u,
}


def check_banner_need(record: ScanRecord) -> RuleResult | None:
	"""Why a rule that needs the banner can't be judged; None when a
	banner was on the screen."""
	search = record.banner
	if search is None or search.error is not None:
		reason = search.error if search is not None else "not run"
		return RuleResult(state="INCONCLUSIVE", reason=f"the banner search did not finish: {reason}")
	if search.hit is not None:
		return None
	if search.hidden_banner is not None:
		return RuleResult(state="INCONCLUSIVE", reason="the banner is in the page code but not on the screen (N2)")
	return RuleResult(state="N/A", reason="no banner on the screen")


def check_reject_closed(record: ScanRecord) -> RuleResult | None:
	"""Why a rule that needs the reject click can't be judged; None
	when the click closed the banner."""
	action_log = record.action_log
	if action_log is None or not action_log.actions:
		error = action_log.error if action_log is not None else None
		return RuleResult(state="INCONCLUSIVE", reason=f"no reject click was made (N1): {error or 'no click'}")
	if not action_log.banner_closed:
		error = action_log.actions[-1].error or action_log.error or "the banner stayed on the screen"
		return RuleResult(state="INCONCLUSIVE", reason=f"the reject click did not close the banner (N1): {error}")
	return None


def check_save_clicked(record: ScanRecord) -> RuleResult | None:
	"""Why a rule that needs the save test can't be judged; None when
	"Save" was clicked in the settings layer."""
	layer = record.settings_layer
	if layer is None:
		return RuleResult(state="INCONCLUSIVE", reason="the settings layer was not opened")
	click = layer.save_click
	if click is not None and click.clicked:
		return None
	error = layer.error
	if error is None and click is not None:
		error = click.error
	return RuleResult(state="INCONCLUSIVE", reason=f"save not clicked: {error or 'no save button in the layer'}")


def check_need(record: ScanRecord, need: Need) -> RuleResult | None:
	"""Why a rule with this need can't be judged: N/A when the thing
	does not exist, INCONCLUSIVE when it could not be looked at; None
	when the need is met."""
	layer = record.first_layer
	match need:
		case "banner":
			return check_banner_need(record)
		case "first_layer":
			if layer is None or layer.error is not None:
				error = layer.error if layer is not None else "not read"
				return RuleResult(
					state="INCONCLUSIVE", reason=f"banner seen, but its buttons were not read (N1): {error}"
				)
		case "reject" | "accept" | "settings":
			if find_button(record, need) is None:
				return RuleResult(state="N/A", reason=f"no {need} button on the first layer")
		case "reject_closed":
			return check_reject_closed(record)
		case "save_clicked":
			return check_save_clicked(record)
	return None


def judge_rule(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""One rule's decision: its first unmet need, else its check; with
	the rule's threshold and source IDs."""
	result = None
	for need in rule.needs:
		result = check_need(record, need)
		if result is not None:
			break
	if result is None:
		check = CHECKS[rule.id]
		result = check(record, rule)
	sources = [source.id for source in rule.sources]
	return result.model_copy(update={"threshold": rule.threshold, "sources": sources})


def find_status(record: ScanRecord) -> tuple[ScanStatus, str]:
	"""`partial` with its reason when a banner was seen but the scan
	could not act on it (N1); `complete` otherwise."""
	missing = check_banner_need(record)
	if missing is not None and missing.state == "N/A":
		return "complete", "the scan saw the real site; no banner on the screen"
	if missing is None:
		missing = check_need(record, "first_layer")
	if missing is None and find_button(record, "reject") is not None:
		missing = check_reject_closed(record)
	if missing is not None:
		return "partial", missing.reason
	return "complete", "the scan saw the real site"


def judge_scan(record: ScanRecord) -> ScanResult | None:
	"""The verdict on a finished scan: node 4's when it never saw the
	real site or is pending, else every rule of `rules.yaml` judged.
	None when its captcha step has not ended yet."""
	inconclusive = build_inconclusive(record)
	gate = record.gate
	if inconclusive is not None or gate is None or gate.status != "valid":
		return inconclusive
	book = load_rule_book()
	rules = {rule.id: judge_rule(record, rule) for rule in book.rules}
	status, reason = find_status(record)
	look = record.first_look
	return ScanResult(
		scan_id=record.scan_id,
		url=record.url,
		status=status,
		reason=reason,
		rules=rules,
		rules_version=book.version,
		decided_at=datetime.now(UTC),
		screenshot_file=look.screenshot_file if look is not None else None,
		gate_rule=gate.rule,
		llm_label=gate.llm.label if gate.llm is not None else None,
		captcha_outcome=record.captcha.outcome if record.captcha is not None else None,
	)


def judge_folder(folder: Path) -> ScanResult | None:
	"""Judge a saved scan folder again, without a browser, and write
	its `result.json`, citing the seal hash of its `SHA256SUMS` (none
	when it was never sealed). None when it has no verdict yet."""
	text = (folder / RECORD_FILE).read_text(encoding="utf-8")
	saved = ScanRecord.model_validate_json(text)
	record = saved.model_copy(update={"scan_dir": folder})
	result = judge_scan(record)
	if result is None:
		return None
	sums = folder / SUMS_FILE
	if sums.is_file():
		result.seal_hash = hashlib.sha256(sums.read_bytes()).hexdigest()
	write_result(result, folder)
	return result


def log_result(result: ScanResult) -> None:
	"""Tell the user the verdict: one line, then one per rule (FAIL
	and WARN as warnings)."""
	if result.status in ("INCONCLUSIVE", "pending"):
		log.warning("result: %s, %s (%s)", result.status, result.reason_code, result.reason)
		return
	log.info("result: %s (%s), rules.yaml v%s", result.status, result.reason, result.rules_version)
	for rule_id, rule in result.rules.items():
		level = logging.WARNING if rule.state in ("FAIL", "WARN") else logging.INFO
		log.log(level, "%s %s: %s", rule_id, rule.state, rule.reason)

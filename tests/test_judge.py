import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from webcomply.banner_checks import measure_contrast
from webcomply.cli import app
from webcomply.judge import CHECKS, judge_folder, judge_scan
from webcomply.records import (
	ActionLog,
	BannerDom,
	BannerHit,
	BannerSearch,
	BoundingBox,
	ButtonMeaning,
	ConsentMode,
	ConsentModeType,
	ConsentRecord,
	ControlStyle,
	CookieEntry,
	FirstLayer,
	FirstLook,
	GateResult,
	GoogleSignal,
	LayerButton,
	NavAction,
	NetworkSnapshot,
	RuleResult,
	ScanRecord,
	ScanResult,
	SettingsLayer,
	SettingsTarget,
	SnapshotName,
)
from webcomply.rule_book import load_rule_book

NOW = datetime.now(UTC)
BOX = BoundingBox(x=100, y=600, width=120, height=40)
BLACK = "rgb(0, 0, 0)"
WHITE = "rgb(255, 255, 255)"
VALID = GateResult(status="valid", rule=None, reason="no sign of a block, captcha or error page; V5: normal")


def make_button(meaning: ButtonMeaning, name: str, on_screen: bool = True, box: BoundingBox = BOX) -> LayerButton:
	return LayerButton(role="button", name=name, text=name, meaning=meaning, box=box, on_screen=on_screen)


def make_style(
	button: LayerButton, color: str = WHITE, background: str | None = BLACK, filled: bool = True, border: float = 0
) -> ControlStyle:
	return ControlStyle(
		role=button.role,
		name=button.name,
		tag="button",
		text=button.text,
		color=color,
		background_color=background,
		background_from="self" if filled else "div#banner",
		background_image=False,
		border_width=border,
		border_style="solid" if border else "none",
		border_color=BLACK,
		padding=[8, 16, 8, 16],
		font_size=14,
		font_weight="400",
		opacity=1,
		on_top=True,
	)


def make_record(tmp_path: Path, cookies: int = 0, gate: GateResult = VALID) -> ScanRecord:
	cookie_list = [
		CookieEntry(
			name=f"c{number}",
			value="1",
			domain="example.com",
			path="/",
			expires=None,
			http_only=False,
			secure=True,
			same_site="Lax",
			third_party=False,
		)
		for number in range(cookies)
	]
	look = FirstLook(attempts=1, status=200, cookies=cookie_list, screenshot_file="screenshots/01_first_look.png")
	return ScanRecord(
		scan_id="20270101T100000Z_example.com",
		url="https://example.com/",
		site_domain="example.com",
		scan_dir=tmp_path,
		started_at=NOW,
		first_look=look,
		gate=gate,
		banner=BannerSearch(started_at=NOW),
	)


def add_banner(record: ScanRecord, buttons: list[LayerButton], styles: list[ControlStyle] | None = None) -> ScanRecord:
	"""A banner on the screen with these first-layer buttons and their
	styles (by default a black filled button with white text each)."""
	hit = BannerHit(found_by="detector", method="keywords", element="div#banner", bounding_box=BOX, text="Cookies")
	search = BannerSearch(started_at=NOW, hit=hit, screenshot_file="screenshots/04_banner.png")
	layer = FirstLayer(measured_at=NOW, read_from="page_tree", buttons=buttons)
	if styles is None:
		styles = [make_style(button) for button in buttons]
	dom = BannerDom(measured_at=NOW, controls=styles)
	return record.model_copy(update={"banner": search, "first_layer": layer, "banner_dom": dom})


def add_reject_click(record: ScanRecord, closed: bool = True) -> ScanRecord:
	click = NavAction(action="click", target="Reject all", meaning="reject", method="coordinates", at=NOW, clicked=True)
	log = ActionLog(actions=[click], banner_closed=closed)
	return record.model_copy(update={"action_log": log})


def make_snapshot(name: SnapshotName, mode: ConsentMode | None = None) -> NetworkSnapshot:
	return NetworkSnapshot(name=name, taken_at=NOW, consent_mode=mode)


def judge(record: ScanRecord) -> ScanResult:
	result = judge_scan(record)
	assert result is not None
	return result


def states(result: ScanResult) -> dict[str, str]:
	return {rule_id: rule.state for rule_id, rule in result.rules.items()}


def test_every_rule_of_the_rule_book_has_a_check() -> None:
	book = load_rule_book()
	assert [rule.id for rule in book.rules] == list(CHECKS)
	for rule in book.rules:
		assert rule.sources, rule.id


def test_contrast_follows_wcag() -> None:
	button = make_button("reject", "Reject all")
	assert measure_contrast(make_style(button, color=BLACK, background=WHITE)) == 21
	assert measure_contrast(make_style(button, color=WHITE, background=WHITE)) == 1
	grey_text = make_style(button, color="rgb(118, 118, 118)", background=WHITE)
	assert measure_contrast(grey_text) == pytest.approx(4.54, 0.01)
	half_white_text = make_style(button, color="rgba(255, 255, 255, 0.5)", background=BLACK)
	assert measure_contrast(half_white_text) == pytest.approx(5.28, 0.01)  # drawn as rgb(127.5, …) over black
	assert measure_contrast(make_style(button, background=None)) is None


def test_no_banner_and_no_traffic_passes_c1_and_leaves_banner_rules_not_applicable(tmp_path: Path) -> None:
	result = judge(make_record(tmp_path))
	found = states(result)
	assert result.status == "complete"
	assert result.rules_version == load_rule_book().version
	assert found["C1"] == "PASS"
	for rule_id in ("C2", "C3a", "C3b", "C3c", "C5", "C6", "C8"):
		assert found[rule_id] == "N/A", rule_id
		assert result.rules[rule_id].reason == "no banner on the screen"
	assert found["C4"] == "INCONCLUSIVE"  # the first look's traffic waits for the lookup
	assert found["N2"] == "N/A"


def test_no_banner_with_cookies_waits_for_the_lookup(tmp_path: Path) -> None:
	result = judge(make_record(tmp_path, cookies=3))
	assert result.rules["C1"].state == "INCONCLUSIVE"
	assert result.rules["C1"].measured == {"cookies": 3, "third_party_requests": 0}
	assert result.rules["C2"].state == "N/A"


def test_banner_without_reject_fails_c2_and_leaves_the_reject_rules_not_applicable(tmp_path: Path) -> None:
	record = add_banner(make_record(tmp_path), [make_button("accept", "Accept all")])
	result = judge(record)
	found = states(result)
	assert found["C2"] == "FAIL"
	assert result.rules["C2"].evidence == ['accept "Accept all"', "screenshots/04_banner.png"]
	for rule_id in ("C3a", "C3b", "C3c", "C5"):
		assert found[rule_id] == "N/A", rule_id
		assert result.rules[rule_id].reason == "no reject button on the first layer"
	assert found["C6"] == "N/A"
	assert result.status == "complete"  # nothing to click is no failure of the scan


def test_reject_reached_only_by_scrolling_is_a_warning(tmp_path: Path) -> None:
	buttons = [make_button("reject", "Reject all", on_screen=False), make_button("accept", "Accept all")]
	result = judge(add_banner(make_record(tmp_path), buttons))
	assert result.rules["C2"].state == "WARN"


def test_grey_reject_fails_c3a_with_the_measured_contrast(tmp_path: Path) -> None:
	reject = make_button("reject", "Reject all")
	accept = make_button("accept", "Accept all")
	styles = [make_style(reject, color="rgb(170, 170, 170)", background=WHITE), make_style(accept)]
	result = judge(add_banner(make_record(tmp_path), [reject, accept], styles))
	rule = result.rules["C3a"]
	assert rule.state == "FAIL"
	assert rule.measured["contrast"] == pytest.approx(2.32, 0.01)
	assert rule.threshold == {"min_contrast": 4.5}
	assert "wcag22#1.4.3" in rule.sources


def test_reject_over_an_image_is_not_decided(tmp_path: Path) -> None:
	reject = make_button("reject", "Reject all")
	style = make_style(reject).model_copy(update={"background_image": True})
	result = judge(add_banner(make_record(tmp_path), [reject], [style]))
	assert result.rules["C3a"].state == "INCONCLUSIVE"


def test_plain_text_reject_next_to_filled_accept_fails_c3b(tmp_path: Path) -> None:
	reject = make_button("reject", "Reject all")
	accept = make_button("accept", "Accept all")
	plain = make_style(reject, color=BLACK, background=WHITE, filled=False)
	result = judge(add_banner(make_record(tmp_path), [reject, accept], [plain, make_style(accept)]))
	assert result.rules["C3b"].state == "FAIL"
	outlined = make_style(reject, color=BLACK, background=WHITE, filled=False, border=1)
	result = judge(add_banner(make_record(tmp_path), [reject, accept], [outlined, make_style(accept)]))
	assert result.rules["C3b"].state == "PASS"


def test_big_accept_fails_c3c(tmp_path: Path) -> None:
	reject = make_button("reject", "Reject all")
	accept = make_button("accept", "Accept all", box=BoundingBox(x=0, y=600, width=400, height=60))
	result = judge(add_banner(make_record(tmp_path), [reject, accept]))
	rule = result.rules["C3c"]
	assert rule.state == "FAIL"
	assert rule.measured == {"area_ratio": 5.0, "contrast_ratio": 1.0}


def test_reject_click_that_did_not_close_the_banner_makes_a_partial_scan(tmp_path: Path) -> None:
	record = add_banner(make_record(tmp_path), [make_button("reject", "Reject all")])
	result = judge(add_reject_click(record, closed=False))
	assert result.status == "partial"
	assert result.rules["C5"].state == "INCONCLUSIVE"
	assert "did not close the banner (N1)" in result.rules["C5"].reason
	assert result.rules["C2"].state == "PASS"  # the first layer was still measured


def test_first_layer_not_read_makes_a_partial_scan(tmp_path: Path) -> None:
	record = add_banner(make_record(tmp_path), [])
	broken = FirstLayer(measured_at=NOW, error="none of the buttons the vision check named was found in the page")
	result = judge(record.model_copy(update={"first_layer": broken}))
	assert result.status == "partial"
	assert result.rules["C2"].state == "INCONCLUSIVE"
	assert result.rules["C1"].state == "PASS"


def test_banner_with_no_buttons_fails_c2(tmp_path: Path) -> None:
	result = judge(add_banner(make_record(tmp_path), []))
	assert result.rules["C2"].state == "FAIL"
	assert result.status == "complete"


def test_consent_mode_granted_before_the_click_fails_c4(tmp_path: Path) -> None:
	granted = ConsentMode(store_found=True, types={"analytics_storage": ConsentModeType(default=True)})
	record = add_banner(make_record(tmp_path), [make_button("reject", "Reject all")])
	record.snapshots = [make_snapshot("before_click", granted)]
	result = judge(record)
	assert result.rules["C4"].state == "FAIL"
	assert result.rules["C4"].evidence == ["before_click: analytics_storage granted in the page's consent store"]


def test_update_overrules_the_default_and_a_gcs_signal_still_counts(tmp_path: Path) -> None:
	denied = ConsentMode(store_found=True, types={"ad_storage": ConsentModeType(default=True, update=False)})
	record = add_banner(make_record(tmp_path), [make_button("reject", "Reject all")])
	record.snapshots = [make_snapshot("before_click", denied)]
	assert judge(record).rules["C4"].state == "INCONCLUSIVE"
	signal = GoogleSignal(url="https://www.google-analytics.com/g/collect?gcs=G101", gcs="G101", analytics_storage=True)
	record.snapshots = [make_snapshot("before_click", ConsentMode(signals=[signal]))]
	assert judge(record).rules["C4"].state == "FAIL"


def test_consent_mode_still_granted_after_the_reject_fails_c5(tmp_path: Path) -> None:
	granted = ConsentMode(store_found=True, types={"ad_storage": ConsentModeType(default=False, update=True)})
	with_banner = add_banner(make_record(tmp_path), [make_button("reject", "Reject all")])
	record = add_reject_click(with_banner)
	after_reload = make_snapshot("after_reload", granted)
	record.snapshots = [make_snapshot("before_click"), make_snapshot("after_reject"), after_reload]
	result = judge(record)
	assert result.rules["C5"].state == "FAIL"
	assert result.rules["C5"].evidence == ["after_reload: ad_storage granted in the page's consent store"]


def make_settings_layer(records: list[ConsentRecord], clicked: bool = True) -> SettingsLayer:
	target = SettingsTarget(role="button", name="Settings", banner_found_by="detector")
	save = NavAction(action="click", target="Save", meaning="save", method="coordinates", at=NOW, clicked=clicked)
	return SettingsLayer(
		target=target,
		started_at=NOW,
		loaded_url="https://example.com/",
		save_click=save,
		consent_records=records,
		screenshot_file="screenshots/10_settings_layer.png",
	)


def judge_save_test(tmp_path: Path, layer: SettingsLayer | None) -> RuleResult:
	buttons = [make_button("reject", "Reject all"), make_button("settings", "Settings")]
	record = add_banner(make_record(tmp_path), buttons)
	return judge(record.model_copy(update={"settings_layer": layer})).rules["C6"]


def test_consent_after_saving_without_changes_fails_c6(tmp_path: Path) -> None:
	onetrust = ConsentRecord(tool="onetrust", purposes={"C0001": True, "C0002": True, "C0004": False}, raw="")
	rule = judge_save_test(tmp_path, make_settings_layer([onetrust]))
	assert rule.state == "FAIL"
	assert rule.evidence[0] == "onetrust: C0002"


def test_necessary_and_non_purpose_groups_do_not_fail_c6(tmp_path: Path) -> None:
	# CNBC: OneTrust's older numbering (1 = strictly necessary) and groups that are not purposes
	onetrust = ConsentRecord(tool="onetrust", purposes={"1": True, "USP": True, "OOF": True, "4": False}, raw="")
	cookiebot = ConsentRecord(tool="cookiebot", purposes={"necessary": True, "marketing": False}, raw="")
	rule = judge_save_test(tmp_path, make_settings_layer([onetrust, cookiebot]))
	assert rule.state == "INCONCLUSIVE"
	assert "gives no consent" in rule.reason


def test_save_test_not_made_is_inconclusive_and_no_settings_button_not_applicable(tmp_path: Path) -> None:
	assert judge_save_test(tmp_path, None).reason == "the settings layer was not opened"
	rule = judge_save_test(tmp_path, make_settings_layer([], clicked=False))
	assert rule.state == "INCONCLUSIVE"
	assert rule.reason.startswith("save not clicked")
	record = add_banner(make_record(tmp_path), [make_button("reject", "Reject all")])
	assert judge(record).rules["C6"].state == "N/A"


def test_privacy_link_is_read_from_links_not_scripts(tmp_path: Path) -> None:
	page = '<script>var a = "<a href=x>Datenschutz</a>";</script><a href="/p">Impressum</a>'
	(tmp_path / "first_look.html.txt").write_text(page, encoding="utf-8")
	record = make_record(tmp_path)
	record.first_look = FirstLook(attempts=1, html_file="first_look.html.txt")
	assert judge(record).rules["I1"].state == "WARN"
	page += '<a href="/privacy"><span>Privacy &amp; Cookies</span></a>'
	(tmp_path / "first_look.html.txt").write_text(page, encoding="utf-8")
	rule = judge(record).rules["I1"]
	assert rule.state == "PASS"
	assert rule.measured["page_link"] == "Privacy & Cookies"


def test_hidden_banner_warns_and_leaves_banner_rules_inconclusive(tmp_path: Path) -> None:
	hidden = BannerHit(
		found_by="detector",
		method="cmp_selector",
		element="aside#consent",
		bounding_box=BOX,
		text="",
		hidden="invisible",
	)
	record = make_record(tmp_path)
	record.banner = BannerSearch(started_at=NOW, hidden_banner=hidden)
	result = judge(record)
	assert result.rules["N2"].state == "WARN"
	assert result.rules["C2"].state == "INCONCLUSIVE"


def test_unsure_gate_warns(tmp_path: Path) -> None:
	unsure = VALID.model_copy(update={"gate_unsure": True, "reason": "V4: no cookies and no third-party requests"})
	assert judge(make_record(tmp_path, gate=unsure)).rules["V5u"].state == "WARN"


def test_blocked_page_is_judged_by_node_4(tmp_path: Path) -> None:
	blocked = GateResult(status="blocked", rule="V1", reason="V1: HTTP 503")
	result = judge(make_record(tmp_path, gate=blocked))
	assert result.status == "INCONCLUSIVE"
	assert set(states(result).values()) == {"INCONCLUSIVE"}
	assert list(result.rules) == list(CHECKS)


def write_scan_folder(folder: Path) -> None:
	folder.mkdir()
	record = make_record(folder)
	(folder / "scan_record.json").write_text(record.model_dump_json(), encoding="utf-8")
	(folder / "SHA256SUMS").write_text("abc  scan_record.json\n", encoding="utf-8")


def test_judge_folder_writes_result_with_the_seal_hash(tmp_path: Path) -> None:
	folder = tmp_path / "20270101T100000Z_example.com"
	write_scan_folder(folder)
	result = judge_folder(folder)
	assert result is not None
	written = json.loads((folder / "result.json").read_text(encoding="utf-8"))
	assert written["seal_hash"] == hashlib.sha256(b"abc  scan_record.json\n").hexdigest()
	assert written["rules"]["C1"]["state"] == "PASS"


def test_judge_command_shows_each_rule_and_skips_other_folders(tmp_path: Path) -> None:
	folder = tmp_path / "20270101T100000Z_example.com"
	write_scan_folder(folder)
	other = tmp_path / "runs"
	other.mkdir()
	result = CliRunner().invoke(app, ["judge", str(folder), str(other)])
	assert result.exit_code == 0
	assert "C1" in result.output
	assert "PASS" in result.output
	assert "not a scan folder" in result.output

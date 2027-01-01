import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.async_api import Browser
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from webcomply.button_llm import create_button_agent
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.pipeline import create_scan_record, scan
from webcomply.records import FirstLayer, ScanRecord, SettingsTarget
from webcomply.settings_layer import open_settings_layer
from webcomply.settings_save import NO_SAVE
from webcomply.writer import AFTER_SAVE_SCREENSHOT, SAVE_NOT_CLICKED_SCREENSHOT

pytestmark = pytest.mark.browser


def make_record(url: str, settings: WebComplySettings, name: str = "Cookie-Einstellungen") -> ScanRecord:
	record = create_scan_record(url, settings.scans_dir)
	target = SettingsTarget(
		role="button",
		name=name,
		banner_found_by="detector",
		tag="button",
		element_id="onetrust-pc-btn-handler",
		classes=["cookie-setting-link"],
	)
	record.first_layer = FirstLayer(measured_at=datetime.now(UTC), settings_target=target)
	return record


async def test_settings_layer_opens_from_the_recorded_button(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{site_url}/settings-layer.html", ScannerSetup(settings=settings), browser)
	assert record.action_log is not None
	assert record.action_log.banner_closed is True  # the reject path ran first, in its own context
	layer = record.settings_layer
	assert layer is not None
	assert layer.error is None
	assert layer.gate is not None
	assert layer.gate.status == "valid"
	assert (layer.matched_by, layer.opened_as, layer.layer_frame_url) == ("recorded", "dialog", None)
	assert layer.click is not None
	assert (layer.click.target, layer.click.meaning, layer.click.clicked) == ("Cookie-Einstellungen", "settings", True)
	assert layer.screenshot_file == "screenshots/10_settings_layer.png"
	assert layer.har_file == "network/settings-attempt-1.har"
	assert (record.scan_dir / layer.screenshot_file).is_file()
	assert (record.scan_dir / layer.har_file).is_file()
	assert layer.save_click is not None  # "Auswahl speichern", which stores nothing here
	assert (layer.save_click.target, layer.save_found_by) == ("Auswahl speichern", "labels")
	assert layer.after_save is not None
	assert layer.consent_records == []


async def test_recorded_button_wins_over_a_footer_button_with_the_same_name(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{site_url}/settings-layer.html?footer", ScannerSetup(settings=settings), browser)
	layer = record.settings_layer
	assert layer is not None
	assert (layer.matched_by, layer.opened_as) == ("recorded", "dialog")
	assert layer.click is not None
	assert layer.click.point is not None
	assert layer.click.point[1] > 768 - 120  # in the banner at the bottom of the screen, not the footer far below


async def test_settings_link_is_loaded_directly(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	record = await scan(f"{site_url}/settings-layer.html?link", ScannerSetup(settings=settings), browser)
	assert record.first_layer is not None
	assert record.first_layer.settings_target is not None
	assert record.first_layer.settings_target.href == f"{site_url}/ok.html"
	layer = record.settings_layer
	assert layer is not None
	assert (layer.loaded_url, layer.final_url) == (f"{site_url}/ok.html", f"{site_url}/ok.html")
	assert (layer.matched_by, layer.opened_as, layer.click) == ("href", "navigation", None)
	assert layer.error == NO_SAVE  # the page the link leads to has no save button


async def test_changed_name_falls_back_to_the_full_search(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-layer.html", settings, name="Datenschutz-Einstellungen")
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert (layer.matched_by, layer.opened_as) == ("full_search", "dialog")
	assert layer.click is not None
	assert layer.click.target == "Cookie-Einstellungen"


async def test_covered_settings_button_is_not_clicked(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-layer.html?cover", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert layer.click is not None
	assert layer.click.clicked is False
	assert layer.opened_as is None
	assert layer.error is not None
	assert "would not reach it" in layer.error
	assert layer.screenshot_file is not None  # the screen shows what covers it


async def test_blocked_second_load_leaves_the_reject_path_alone(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{site_url}/settings-blocks-third?id=8d", ScannerSetup(settings=settings), browser)
	assert record.action_log is not None
	assert record.action_log.banner_closed is True
	assert record.action_log.reload is not None
	assert record.action_log.reload.gate is not None
	assert record.action_log.reload.gate.status == "valid"
	layer = record.settings_layer
	assert layer is not None
	assert layer.gate is not None
	assert layer.gate.status == "blocked"
	assert layer.error is not None
	assert layer.error.startswith("settings layer not reached: ")
	assert (layer.matched_by, layer.click, layer.screenshot_file) == (None, None, None)


async def test_no_settings_button_means_no_settings_layer(
	browser: Browser, site_url: str, settings: WebComplySettings, tmp_path: Path
) -> None:
	record = await scan(f"{site_url}/reject-store.html?store=rejected", ScannerSetup(settings=settings), browser)
	assert record.first_layer is not None
	assert record.first_layer.settings_target is None
	assert record.settings_layer is None


def answer_save_for(label: str, prompts: list[str]) -> FunctionModel:
	"""A stand-in button LLM that calls the button shown as `label`
	save and records each prompt."""

	def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
		request = messages[-1]
		assert isinstance(request, ModelRequest)
		prompt = next(str(part.content) for part in request.parts if isinstance(part, UserPromptPart))
		prompts.append(prompt)
		found = re.search(rf'\[(\d+)\] \w+: shown "{label}"', prompt)
		buttons = [{"number": int(found.group(1)), "meaning": "save"}] if found else []
		tool_name = info.output_tools[0].name
		return ModelResponse(parts=[ToolCallPart(tool_name, {"buttons": buttons, "short_reason": "confirms"})])

	return FunctionModel(answer)


async def test_save_is_clicked_and_what_the_site_stored_is_read(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-save.html", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert layer.error is None
	assert layer.save_click is not None
	assert (layer.save_click.target, layer.save_click.clicked) == ("Auswahl speichern", True)
	assert layer.save_found_by == "labels"
	assert layer.save_llm is None
	assert layer.after_save is not None
	assert layer.after_save.name == "after_save"
	assert layer.after_save.screenshot_file == AFTER_SAVE_SCREENSHOT
	assert (record.scan_dir / AFTER_SAVE_SCREENSHOT).is_file()
	urls = [request.url for request in layer.after_save.requests]
	assert f"{site_url}/tracker-after-save" in urls  # the pre-ticked "Statistik" fires after the save
	tools = {consent.tool: consent for consent in layer.consent_records}
	assert set(tools) == {"tcf", "onetrust"}
	assert tools["onetrust"].purposes == {"C0001": True, "C0002": True, "C0004": False}
	assert tools["tcf"].purposes == {"1": True, "3": False, "7": True}
	assert (tools["tcf"].cmp_id, tools["tcf"].vendor_consents, tools["tcf"].raw) == (28, 1, "CTEST")


async def test_cookiebot_record_is_read(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	record = make_record(f"{site_url}/settings-save.html?cookiebot", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	tools = {consent.tool: consent for consent in layer.consent_records}
	assert set(tools) == {"tcf", "cookiebot"}
	assert tools["cookiebot"].purposes["statistics"] is True
	assert tools["cookiebot"].purposes["marketing"] is False


async def test_accept_all_and_reject_all_are_never_clicked(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	prompts: list[str] = []
	agent = create_button_agent(answer_save_for("Allem zustimmen", prompts))
	record = make_record(f"{site_url}/settings-save.html?nosave", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings, button_agent=agent))
	assert layer is not None
	assert layer.error == NO_SAVE
	assert (layer.save_click, layer.after_save, layer.consent_records) == (None, None, [])
	assert prompts == []  # no button of unknown meaning, so the LLM is not asked


async def test_unknown_save_label_is_read_by_the_llm(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	prompts: list[str] = []
	agent = create_button_agent(answer_save_for("Weiter mit meiner Wahl", prompts))
	record = make_record(f"{site_url}/settings-save.html?unknown", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings, button_agent=agent))
	assert layer is not None
	assert layer.error is None
	assert layer.save_click is not None
	assert (layer.save_click.target, layer.save_found_by) == ("Weiter mit meiner Wahl", "llm")
	assert layer.save_llm is not None
	assert layer.save_llm.error is None
	assert len(prompts) == 1
	assert "Alle akzeptieren" not in prompts[0]  # the banner's buttons were there before the settings click
	assert re.search(r'\[\d+\] accept: shown "Allem zustimmen"', prompts[0])
	assert {consent.tool for consent in layer.consent_records} == {"tcf", "onetrust"}


async def test_no_llm_means_no_save_for_an_unknown_label(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-save.html?unknown", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert layer.error == NO_SAVE
	assert layer.save_click is None


async def test_covered_save_names_what_is_on_top_and_keeps_the_screen(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-save.html?popup", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert layer.save_click is not None
	assert layer.save_click.clicked is False
	assert layer.error == (
		"save not clicked: a click at the button's middle would not reach it"
		' (on top there: div#newsletter.backdrop.fade-in ("10 € Rabatt auf Ihre nächste Bestellung"))'
	)
	assert layer.save_click_screenshot == SAVE_NOT_CLICKED_SCREENSHOT
	assert (record.scan_dir / SAVE_NOT_CLICKED_SCREENSHOT).is_file()
	assert (layer.after_save, layer.consent_records) == (None, [])


async def test_save_with_the_same_name_as_a_banner_button_is_found(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-save.html?twin", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert layer.error is None
	assert layer.save_click is not None
	assert (layer.save_click.target, layer.save_found_by) == ("Auswahl speichern", "labels")
	assert layer.save_click.point is not None
	assert layer.save_click.point[1] < 768 - 120  # the layer's button, not the banner's at the bottom of the screen


async def test_banner_button_that_turns_into_save_is_found(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = make_record(f"{site_url}/settings-save.html?relabel", settings)
	layer = await open_settings_layer(browser, record, ScannerSetup(settings=settings))
	assert layer is not None
	assert layer.error is None
	assert layer.save_click is not None
	assert (layer.save_click.target, layer.save_click.clicked) == ("Auswahl speichern", True)
	assert {consent.tool for consent in layer.consent_records} == {"tcf", "onetrust"}

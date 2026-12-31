from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.async_api import Browser

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.pipeline import create_scan_record, scan
from webcomply.records import FirstLayer, ScanRecord, SettingsTarget
from webcomply.settings_layer import open_settings_layer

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
	assert layer.error is None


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

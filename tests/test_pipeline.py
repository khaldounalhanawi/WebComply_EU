from pathlib import Path

import pytest
from playwright.async_api import Browser

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.pipeline import create_scan_record, scan, scan_batch


def test_create_scan_record(tmp_path: Path) -> None:
	record = create_scan_record("https://shop.example.co.uk/", tmp_path)
	assert record.scan_id.endswith("Z_shop.example.co.uk")
	assert record.site_domain == "example.co.uk"
	assert record.scan_dir == tmp_path / record.scan_id
	assert record.scan_dir.is_dir()


def test_create_scan_record_same_second_gets_new_folder(tmp_path: Path) -> None:
	first = create_scan_record("https://example.com/", tmp_path)
	(tmp_path / f"{first.scan_id}-2").mkdir()  # also taken
	second = create_scan_record("https://example.com/", tmp_path)
	assert second.scan_dir != first.scan_dir
	assert second.scan_dir.is_dir()


@pytest.mark.browser
async def test_scan_records_first_look(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	record = await scan(f"{site_url}/ok.html", ScannerSetup(settings=settings), browser)
	assert record.url == f"{site_url}/ok.html"
	assert record.scan_dir.parent == settings.scans_dir
	assert record.first_look is not None
	assert record.first_look.status == 200


@pytest.mark.browser
async def test_unreachable_site_still_gives_record(
	browser: Browser, closed_port_url: str, settings: WebComplySettings
) -> None:
	record = await scan(closed_port_url, ScannerSetup(settings=settings), browser)
	assert record.first_look is not None
	assert record.first_look.error == "connection refused"
	assert record.scan_dir.is_dir()  # the folder stays, so the failed attempt is on record


@pytest.mark.browser
async def test_scan_batch_scans_each_url_in_one_browser(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	urls = [f"{site_url}/ok.html", f"{site_url}/missing.html"]
	records = await scan_batch(urls, ScannerSetup(settings=settings), browser)
	statuses = [record.first_look.status for record in records if record.first_look]
	assert statuses == [200, 404]

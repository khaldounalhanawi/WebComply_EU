import hashlib
import json
from pathlib import Path

import pytest
from playwright.async_api import Browser
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.pipeline import create_scan_record, finish_site, scan, scan_multiple
from webcomply.records import FirstLook, GateResult
from webcomply.vision_llm import create_vision_agent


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


def test_finish_site_writes_the_verdict(tmp_path: Path) -> None:
	record = create_scan_record("https://example.com/", tmp_path)
	record.first_look = FirstLook(attempts=1, status=503)
	record.gate = GateResult(status="blocked", rule="V1", reason="V1: HTTP 503")
	finish_site(record, WebComplySettings(), "test-browser")
	saved = json.loads((record.scan_dir / "result.json").read_text(encoding="utf-8"))
	assert saved["status"] == "INCONCLUSIVE"
	assert saved["reason_code"] == "http_error"
	sums = (record.scan_dir / "SHA256SUMS").read_bytes()
	assert saved["seal_hash"] == hashlib.sha256(sums).hexdigest()


def test_finish_site_judges_a_valid_site_after_the_seal(tmp_path: Path) -> None:
	record = create_scan_record("https://example.com/", tmp_path)
	record.gate = GateResult(status="valid", reason="no sign of a block, captcha or error page")
	finish_site(record, WebComplySettings(), "test-browser")
	sums = (record.scan_dir / "SHA256SUMS").read_bytes()  # every finished site is sealed, valid ones too
	saved = json.loads((record.scan_dir / "result.json").read_text(encoding="utf-8"))
	assert saved["seal_hash"] == hashlib.sha256(sums).hexdigest()
	assert saved["rules_version"] == 1
	assert saved["rules"]["V5u"]["state"] == "PASS"


@pytest.mark.browser
async def test_blocked_site_gets_an_inconclusive_result(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	[record] = await scan_multiple([f"{site_url}/missing.html"], ScannerSetup(settings=settings), browser)
	saved = json.loads((record.scan_dir / "result.json").read_text(encoding="utf-8"))
	assert saved["status"] == "INCONCLUSIVE"
	assert saved["reason_code"] == "http_error"
	assert saved["screenshot_file"] == "screenshots/01_first_look.png"
	sums = (record.scan_dir / "SHA256SUMS").read_text(encoding="utf-8")
	assert "network/attempt-1.har" in sums  # the HAR is written before the seal
	for line in sums.splitlines():  # nothing was written to a sealed file after the seal
		digest, relative = line.split("  ", 1)
		assert hashlib.sha256((record.scan_dir / relative).read_bytes()).hexdigest() == digest


@pytest.mark.browser
async def test_scan_records_first_look(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	record = await scan(f"{site_url}/ok.html", ScannerSetup(settings=settings), browser)
	assert record.url == f"{site_url}/ok.html"
	assert record.scan_dir.parent == settings.scans_dir
	assert record.first_look is not None
	assert record.first_look.status == 200
	assert not (record.scan_dir / "result.json").exists()  # saw the real site: no verdict from node 4
	assert record.banner is not None  # node 5 ran on the valid page
	assert record.banner.hit is None
	assert not (record.scan_dir / "screenshots" / "04_banner.png").exists()


@pytest.mark.browser
async def test_scan_finds_the_banner(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	[record] = await scan_multiple([f"{site_url}/banner.html"], ScannerSetup(settings=settings), browser)
	assert record.banner is not None
	assert record.banner.hit is not None
	assert record.banner.hit.cmp == "OneTrust"
	saved = json.loads((record.scan_dir / "scan_record.json").read_text(encoding="utf-8"))
	assert saved["banner"]["hit"]["selector"] == "#onetrust-banner-sdk"
	sums = (record.scan_dir / "SHA256SUMS").read_text(encoding="utf-8")
	assert "screenshots/04_banner.png" in sums  # the banner screenshot is sealed with the rest
	assert "accessibility/01_page.yaml" in sums
	manifest = json.loads((record.scan_dir / "manifest.json").read_text(encoding="utf-8"))
	assert manifest["cmp_rules"] == "autoconsent v18.9.0"


@pytest.mark.browser
async def test_scan_measures_the_first_layer(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	[record] = await scan_multiple([f"{site_url}/banner.html"], ScannerSetup(settings=settings), browser)
	saved = json.loads((record.scan_dir / "scan_record.json").read_text(encoding="utf-8"))
	meanings = [button["meaning"] for button in saved["first_layer"]["buttons"]]
	assert meanings == ["accept", "reject"]
	assert [control["name"] for control in saved["banner_dom"]["controls"]] == ["Alle akzeptieren", "Ablehnen"]
	assert [snapshot["name"] for snapshot in saved["snapshots"]] == ["before_click"]
	assert saved["snapshots"][0]["requests"][0]["url"] == f"{site_url}/banner.html"
	sums = (record.scan_dir / "SHA256SUMS").read_text(encoding="utf-8")
	assert "banner.html.txt" in sums  # the banner's page code is sealed with the rest
	assert "screenshots/06_before_click.png" in sums


@pytest.mark.browser
async def test_page_without_a_banner_has_no_first_layer(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{site_url}/ok.html", ScannerSetup(settings=settings), browser)
	assert record.banner is not None
	assert record.first_layer is None
	assert record.banner_dom is None
	assert record.snapshots == []


@pytest.mark.browser
async def test_no_vision_check_when_the_search_found_a_banner(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	received: list[list[ModelMessage]] = []

	def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
		received.append(messages)
		raise RuntimeError("the vision check must not run")

	setup = ScannerSetup(settings=settings, vision_agent=create_vision_agent(FunctionModel(answer)))
	record = await scan(f"{site_url}/banner.html", setup, browser)
	assert record.banner is not None
	assert record.banner.hit is not None
	assert record.banner.vision is None
	assert record.banner.banner_unsure is None
	assert received == []


@pytest.mark.browser
async def test_blocked_site_gets_no_banner_search(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	record = await scan(f"{site_url}/missing.html", ScannerSetup(settings=settings), browser)
	assert record.banner is None


@pytest.mark.browser
async def test_unreachable_site_still_gives_record(
	browser: Browser, closed_port_url: str, settings: WebComplySettings
) -> None:
	record = await scan(closed_port_url, ScannerSetup(settings=settings), browser)
	assert record.first_look is not None
	assert record.first_look.error == "connection refused"
	assert record.scan_dir.is_dir()  # the folder stays, so the failed attempt is on record


@pytest.mark.browser
async def test_scan_multiple_scans_each_url_in_one_browser(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	urls = [f"{site_url}/ok.html", f"{site_url}/missing.html"]
	records = await scan_multiple(urls, ScannerSetup(settings=settings), browser)
	statuses = [record.first_look.status for record in records if record.first_look]
	assert statuses == [200, 404]
	index_files = list((settings.scans_dir / "runs").glob("*.json"))
	assert len(index_files) == 1
	run = json.loads(index_files[0].read_text(encoding="utf-8"))
	assert run["ended_at"] is not None
	assert [site["status"] for site in run["sites"]] == ["complete", "INCONCLUSIVE"]
	assert [site["folder"] for site in run["sites"]] == [record.scan_dir.name for record in records]
	blocked_result = json.loads((records[1].scan_dir / "result.json").read_text(encoding="utf-8"))
	assert run["sites"][1]["seal_hash"] == blocked_result["seal_hash"]
	assert run["sites"][1]["reason_code"] == "http_error"

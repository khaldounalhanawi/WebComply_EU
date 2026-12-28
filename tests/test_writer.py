import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.async_api import Browser

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.network_recorder import NetworkRecorder
from webcomply.pipeline import scan
from webcomply.records import DownloadEntry, FirstLook, ScanRecord
from webcomply.writer import save_downloads, write_page_files, write_record


def make_record(scan_dir: Path, first_look: FirstLook | None) -> ScanRecord:
	return ScanRecord(
		scan_id="20261218T120000Z_example.com",
		url="https://example.com/",
		site_domain="example.com",
		scan_dir=scan_dir,
		started_at=datetime.now(UTC),
		first_look=first_look,
	)


def test_record_json_has_loaded_flag_but_no_page_code(tmp_path: Path) -> None:
	first_look = FirstLook(attempts=1, status=200, html="<html>secret page</html>", screenshot=b"png")
	path = write_record(make_record(tmp_path, first_look))
	data = json.loads(path.read_text(encoding="utf-8"))
	assert data["first_look"]["loaded"] is True
	assert "html" not in data["first_look"]
	assert "secret page" not in path.read_text(encoding="utf-8")


def test_page_files_are_written_as_text_and_png(tmp_path: Path) -> None:
	first_look = FirstLook(attempts=1, html="<script>alert(1)</script>", screenshot=b"\x89PNG data")
	write_page_files(first_look, tmp_path)
	assert first_look.html_file == "first_look.html.txt"  # a double-click opens text, not a live page
	assert (tmp_path / "first_look.html.txt").read_text(encoding="utf-8") == "<script>alert(1)</script>"
	assert first_look.screenshot_file == "screenshots/01_first_look.png"
	assert (tmp_path / "screenshots" / "01_first_look.png").read_bytes() == b"\x89PNG data"


def test_no_page_files_for_a_failed_page(tmp_path: Path) -> None:
	first_look = FirstLook(attempts=2, error="connection refused")
	write_page_files(first_look, tmp_path)
	assert first_look.html_file is None
	assert list(tmp_path.iterdir()) == []


class FakeDownload:
	"""Stands in for Playwright's Download: `save_as` writes fixed
	bytes."""

	def __init__(self, data: bytes) -> None:
		self.data = data

	async def save_as(self, path: Path) -> None:
		path.write_bytes(self.data)  # noqa: ASYNC240 -- tiny test file


async def test_download_name_from_the_site_cannot_leave_the_folder(tmp_path: Path) -> None:
	recorder = NetworkRecorder(allow_downloads=True)
	entry = DownloadEntry(file_name="../../evil.exe", url="https://x.example/f", time=datetime.now(UTC), kept=True)
	recorder.kept_downloads.append((FakeDownload(b"MZ"), entry))  # ty: ignore[invalid-argument-type]
	await save_downloads(recorder, tmp_path)
	assert entry.file == "downloads/01_evil.exe.download"
	assert (tmp_path / "downloads" / "01_evil.exe.download").read_bytes() == b"MZ"


async def test_download_name_keeps_only_safe_characters(tmp_path: Path) -> None:
	recorder = NetworkRecorder(allow_downloads=True)
	entry = DownloadEntry(file_name="my file\nb\\x.pdf", url="https://x.example/f", time=datetime.now(UTC), kept=True)
	recorder.kept_downloads.append((FakeDownload(b"%PDF"), entry))  # ty: ignore[invalid-argument-type]
	await save_downloads(recorder, tmp_path)
	assert entry.file == "downloads/01_my_file_b_x.pdf.download"  # a newline or backslash would break SHA256SUMS
	assert not (tmp_path.parent / "evil.exe").exists()


@pytest.mark.browser
async def test_scan_writes_record_page_files_and_har(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{site_url}/third-party.html", ScannerSetup(settings=settings), browser)
	files = {path.relative_to(record.scan_dir).as_posix() for path in record.scan_dir.rglob("*")}
	assert {"scan_record.json", "first_look.html.txt", "screenshots/01_first_look.png"} <= files
	assert "network/attempt-1.har" in files
	har = json.loads((record.scan_dir / "network" / "attempt-1.har").read_text(encoding="utf-8"))
	urls = [entry["request"]["url"] for entry in har["log"]["entries"]]
	assert f"{site_url}/third-party.html" in urls
	body_files = [name for name in files if name.startswith("network/") and not name.endswith(".har")]
	assert body_files  # response bodies saved next to the HAR
	data = json.loads((record.scan_dir / "scan_record.json").read_text(encoding="utf-8"))
	assert data["first_look"]["har_file"] == "network/attempt-1.har"
	assert data["first_look"]["html_file"] == "first_look.html.txt"


@pytest.mark.browser
async def test_failed_scan_keeps_its_evidence(
	browser: Browser, closed_port_url: str, settings: WebComplySettings
) -> None:
	record = await scan(closed_port_url, ScannerSetup(settings=settings), browser)
	data = json.loads((record.scan_dir / "scan_record.json").read_text(encoding="utf-8"))
	first_look = data["first_look"]
	assert first_look["loaded"] is False
	assert first_look["error"] == "connection refused"
	assert first_look["attempts"] == 2
	assert first_look["redirect_chain"] == [closed_port_url]
	assert first_look["requests"][0]["failure"] is not None  # the refused request itself
	assert first_look["har_file"] == "network/attempt-2.har"
	assert (record.scan_dir / "network" / "attempt-1.har").exists()  # the first try is kept too
	assert (record.scan_dir / "network" / "attempt-2.har").exists()
	assert not (record.scan_dir / "first_look.html.txt").exists()


@pytest.mark.browser
async def test_blocked_jump_keeps_requests_and_chain(
	mapped_browser: Browser, public_site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{public_site_url}/js-to-local", ScannerSetup(settings=settings), mapped_browser)
	assert record.first_look is not None
	assert not record.first_look.loaded
	requested = [entry.url for entry in record.first_look.requests]
	assert f"{public_site_url}/js-to-local" in requested
	assert record.first_look.redirect_chain[-1].startswith("http://127.0.0.1:")
	assert record.first_look.requests[0].third_party is False  # first party = the typed site


@pytest.mark.browser
async def test_allowed_download_is_saved_with_hash(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.allow_downloads = True
	record = await scan(f"{site_url}/auto-download.html", ScannerSetup(settings=settings), browser)
	assert record.first_look is not None
	entry = record.first_look.downloads[0]
	assert entry.file == "downloads/01_data.bin.download"
	assert entry.size == 16
	assert entry.sha256 == hashlib.sha256(b"0" * 16).hexdigest()
	assert (record.scan_dir / entry.file).read_bytes() == b"0" * 16

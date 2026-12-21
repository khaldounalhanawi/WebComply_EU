from datetime import UTC, datetime

import pytest
from playwright.async_api import Browser, Cookie

from webcomply.browser import BrowserSession
from webcomply.config import WebComplySettings
from webcomply.loader import WINDOW_CLOSED, load_site
from webcomply.records import FirstLook, RequestEntry
from webcomply.snapshot import list_cookies, mark_requests, take_snapshot


def make_request(url: str, domain: str) -> RequestEntry:
	return RequestEntry(url=url, domain=domain, resource_type="script", method="GET", time=datetime.now(UTC))


def test_mark_requests_against_final_site() -> None:
	requests = [
		make_request("https://www.shop.de/", "shop.de"),
		make_request("https://www.google-analytics.com/g/collect", "google-analytics.com"),
	]
	marked = mark_requests(requests, "shop.de")
	assert [entry.third_party for entry in marked] == [False, True]
	assert requests[0].third_party is None  # the recorder's own entries stay unmarked


def test_list_cookies_marks_party_and_expiry() -> None:
	cookies: list[Cookie] = [
		{"name": "sid", "value": "abc", "domain": ".shop.de", "path": "/", "expires": -1},
		{"name": "_ga", "value": "GA1.1", "domain": "shop.de", "path": "/", "expires": 1893456000},
		{"name": "IDE", "value": "x", "domain": ".doubleclick.net", "path": "/", "expires": 1893456000, "secure": True},
	]
	entries = list_cookies(cookies, "shop.de")
	assert [entry.third_party for entry in entries] == [False, False, True]
	assert entries[0].expires is None  # session cookie
	assert entries[1].expires == datetime(2030, 1, 1, tzinfo=UTC)
	assert entries[1].value == "GA1.1"  # raw value kept (user's choice)
	assert entries[2].secure


def test_third_party_counts() -> None:
	first_look = FirstLook(attempts=1)
	first_look.requests = mark_requests(
		[
			make_request("https://shop.de/", "shop.de"),
			make_request("https://a.tracker.com/1", "tracker.com"),
			make_request("https://b.tracker.com/2", "tracker.com"),
			make_request("https://cdn.other.net/x.js", "other.net"),
		],
		"shop.de",
	)
	assert first_look.third_party_requests == 3
	assert first_look.third_party_domains == ["other.net", "tracker.com"]


def test_html_and_screenshot_stay_out_of_the_json() -> None:
	first_look = FirstLook(attempts=1, html="<html></html>", screenshot=b"png")
	data = first_look.model_dump()
	assert "html" not in data
	assert "screenshot" not in data
	assert data["third_party_requests"] == 0


async def load_and_snapshot(
	browser: Browser, url: str, settings: WebComplySettings
) -> tuple[BrowserSession, FirstLook]:
	session, first_look = await load_site(browser, url, settings)
	await take_snapshot(session, first_look, settings)
	return session, first_look


@pytest.mark.browser
async def test_snapshot_reads_shadow_roots_and_frames(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_and_snapshot(browser, f"{site_url}/hidden-banners.html", settings)
	await session.close()
	assert first_look.text is not None
	assert "Main page text" in first_look.text
	assert "Shadow banner" in first_look.text
	assert "Accept all" in first_look.text
	assert "Hidden shadow text" not in first_look.text
	assert "color: red" not in first_look.text  # style tags are not text
	assert len(first_look.frames) == 1
	assert first_look.frames[0].text is not None
	assert "Frame banner text" in first_look.frames[0].text


@pytest.mark.browser
async def test_snapshot_keeps_html_and_screenshot(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_and_snapshot(browser, f"{site_url}/ok.html", settings)
	await session.close()
	assert first_look.html is not None
	assert "<html" in first_look.html
	assert first_look.screenshot is not None
	assert first_look.screenshot.startswith(b"\x89PNG")
	assert first_look.t_snapshot is not None


@pytest.mark.browser
async def test_snapshot_records_requests_and_cookies(
	mapped_browser: Browser, public_site_url: str, settings: WebComplySettings
) -> None:
	url = f"{public_site_url}/third-party.html"
	session, first_look = await load_and_snapshot(mapped_browser, url, settings)
	await session.close()
	by_url = {entry.url: entry for entry in first_look.requests}
	assert by_url[url].status == 200
	assert by_url[url].resource_type == "document"
	assert by_url[url].third_party is False
	assert by_url[f"{public_site_url}/missing.png"].status == 404
	assert first_look.third_party_domains == ["other.test"]
	assert first_look.third_party_requests == 1
	cookie_names = [cookie.name for cookie in first_look.cookies]
	assert cookie_names == ["first"]
	assert first_look.cookies[0].third_party is False


@pytest.mark.browser
async def test_failed_request_is_recorded(
	mapped_browser: Browser, public_site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_and_snapshot(mapped_browser, f"{public_site_url}/js-to-local", settings)
	await session.close()
	assert first_look.error is not None  # the guard blocked the jump to 127.0.0.1
	blocked = [entry for entry in session.recorder.requests if entry.failure]
	assert blocked
	assert "127.0.0.1" in blocked[0].url


@pytest.mark.browser
@pytest.mark.parametrize("allow_downloads", [False, True])
async def test_download_attempt_is_recorded(
	browser: Browser, site_url: str, settings: WebComplySettings, allow_downloads: bool
) -> None:
	settings.allow_downloads = allow_downloads
	session, first_look = await load_and_snapshot(browser, f"{site_url}/auto-download.html", settings)
	await session.close()
	assert len(first_look.downloads) == 1
	assert first_look.downloads[0].file_name == "data.bin"
	assert first_look.downloads[0].kept is allow_downloads
	assert len(session.recorder.kept_downloads) == (1 if allow_downloads else 0)


@pytest.mark.browser
async def test_window_closed_before_snapshot(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, f"{site_url}/ok.html", settings)
	await session.page.close()  # the user closes the window
	await take_snapshot(session, first_look, settings)
	await session.close()
	assert first_look.error == WINDOW_CLOSED


@pytest.mark.browser
async def test_snapshot_reads_large_overlays_and_title(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_and_snapshot(browser, f"{site_url}/overlays.html", settings)
	await session.close()
	assert first_look.title == "Overlays"
	overlay = first_look.overlay_text
	assert overlay is not None
	assert overlay.count("Big overlay text") == 1  # nested overlay read once
	assert "Shadow overlay text" in overlay
	assert "Small cookie bar" not in overlay  # under 30% of the viewport
	assert "Hidden overlay text" not in overlay
	assert "Article text" not in overlay


@pytest.mark.browser
async def test_snapshot_without_large_overlay(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_and_snapshot(browser, f"{site_url}/no-overlay.html", settings)
	await session.close()
	assert first_look.overlay_text is None

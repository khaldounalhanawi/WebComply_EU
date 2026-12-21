import asyncio

import pytest
from playwright.async_api import Browser

from webcomply.config import WebComplySettings
from webcomply.loader import load_site
from webcomply.snapshot import take_snapshot


@pytest.mark.browser
async def test_popups_without_a_click_are_blocked_and_recorded(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_site(browser, f"{site_url}/popups.html", settings)
	await take_snapshot(session, first_look, settings)
	await session.close()
	targets = [
		f"{site_url}/form-popup.html",
		f"{site_url}/frame-popup.html",
		f"{site_url}/link-popup.html",
		f"{site_url}/open-popup.html",
	]
	urls = sorted(popup.url for popup in first_look.popups)
	assert urls == targets
	assert all(popup.blocked for popup in first_look.popups)
	requested = {entry.url for entry in session.recorder.requests}
	assert requested.isdisjoint(targets)  # no popup loaded anything
	assert len(session.context.pages) <= 1


@pytest.mark.browser
async def test_popup_after_a_real_click_is_closed(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, _ = await load_site(browser, f"{site_url}/popups.html", settings)
	await session.page.click("#real")
	await asyncio.sleep(0.5)
	pages = len(session.context.pages)
	await session.close()
	opened = [popup for popup in session.popups.popups if not popup.blocked]
	assert len(opened) == 1
	assert "real-click" in opened[0].url
	assert pages == 1  # closed at once


@pytest.mark.browser
async def test_links_in_the_same_window_still_work(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	session, _ = await load_site(browser, f"{site_url}/popups.html", settings)
	await session.page.evaluate('document.getElementById("same-window").click()')
	await session.page.wait_for_url("**/ok.html?same-window")
	await session.close()

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from playwright.async_api import Browser, Page

from webcomply import banner_detector
from webcomply.banner_detector import search_banner
from webcomply.config import WebComplySettings

pytestmark = pytest.mark.browser

COOKIE_BAR = (
	'<div class="cookie-bar" style="position: fixed; bottom: 0; left: 0; right: 0; height: 100px">'
	"Wir verwenden Cookies. <button>Alle akzeptieren</button> <button>Ablehnen</button></div>"
)


@pytest.fixture
async def page(browser: Browser) -> AsyncGenerator[Page]:
	context = await browser.new_context(viewport={"width": 1366, "height": 768})
	yield await context.new_page()
	await context.close()


async def test_known_consent_tool_found_by_its_selector(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<div id="CybotCookiebotDialog" style="position: fixed; bottom: 0; width: 100%; height: 150px">'
		"This website uses cookies. <button>Allow all</button></div>"
	)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.method == "cmp_selector"
	assert search.hit.cmp == "Cookiebot"
	assert search.hit.selector == "#CybotCookiebotDialog"
	assert search.hit.element == "div#CybotCookiebotDialog"
	assert search.hit.bounding_box.height == 150
	assert search.hit.text.startswith("This website uses cookies.")
	assert search.screenshot_file == "screenshots/04_banner.png"
	assert search.found_after_s == 0
	assert search.phase == "quick"
	assert search.ended_at is not None
	assert (tmp_path / "screenshots" / "04_banner.png").stat().st_size > 0


async def test_unknown_banner_found_by_its_words(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(f"<main>Artikel</main>{COOKIE_BAR}")
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.method == "keywords"
	assert search.hit.cmp is None
	assert search.hit.element == "div.cookie-bar"


async def test_innermost_floating_element_is_the_banner(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(f'<div id="app" style="position: fixed; inset: 0"><main>Artikel</main>{COOKIE_BAR}</div>')
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.element == "div.cookie-bar"  # not the full-page wrapper around it


async def test_banner_in_an_open_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="host"></div><script>document.getElementById("host").attachShadow({ mode: "open" }).innerHTML ='
		" '<div role=\"dialog\">Datenschutz-Einstellungen <button>Akzeptieren</button></div>';</script>"
	)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.method == "keywords"
	assert search.hit.text.startswith("Datenschutz-Einstellungen")


async def test_banner_inside_an_iframe(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		' srcdoc="<p>Nous utilisons des cookies.</p><button>Tout accepter</button>"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.frame_url == "about:srcdoc"
	assert search.hit.bounding_box.width == 600  # the iframe's box on the screen


@pytest.mark.parametrize(
	"html",
	[
		"<h1>A plain page</h1><p>No banner here.</p>",
		# a footer link about cookies is not a banner: not floating, and no consent answer
		'<footer><a href="/cookies">Cookie-Richtlinie</a> <a href="/privacy">Datenschutz</a></footer>',
		# a sticky header with a privacy link but no consent button
		'<header style="position: sticky; top: 0">Shop <a href="/privacy">Datenschutz</a> <a href="/cart">Warenkorb</a>'
		"</header><p>Text</p>",
		# a known tool's banner that is hidden or off the screen (N2, step 2)
		'<div id="onetrust-banner-sdk" style="display: none">Cookies <button>Accept</button></div>',
		'<div id="onetrust-banner-sdk" style="position: fixed; top: -500px; height: 100px">Cookies'
		" <button>Accept</button></div>",
		'<div class="cookie-bar" style="position: fixed; bottom: 0; opacity: 0">Cookies <button>Accept</button></div>',
	],
)
async def test_no_banner_seen(page: Page, tmp_path: Path, settings: WebComplySettings, html: str) -> None:
	await page.set_content(html)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.error is None
	assert search.screenshot_file is None
	assert not (tmp_path / "screenshots").exists()


async def test_page_gone_is_recorded_not_raised(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.close()
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.error is not None


# the banner is added 1.2 s after the page, like a consent tool's script that loads late
LATE_BANNER = (
	"<main>Artikel</main><script>setTimeout(() =>"
	f" document.body.insertAdjacentHTML('beforeend', `{COOKIE_BAR}`), 1200);</script>"
)


async def test_banner_that_comes_late_is_found_by_the_wait(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	settings.banner_long_wait_s = 4
	await page.set_content(LATE_BANNER)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.found_after_s is not None
	assert 1 <= search.found_after_s <= 2.5  # checked every 0.5 s
	assert search.phase == "quick"


async def test_banner_after_the_quick_phase_is_in_the_long_phase(
	page: Page, tmp_path: Path, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(banner_detector, "QUICK_PHASE_S", 0.5)
	settings.banner_long_wait_s = 4
	await page.set_content(LATE_BANNER)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.phase == "long"


async def test_no_wait_means_one_look(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 0
	await page.set_content(LATE_BANNER)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None  # the banner comes after the one look


async def test_no_banner_waits_the_whole_time(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 1.5
	await page.set_content("<h1>A plain page</h1>")
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.found_after_s is None
	assert search.phase is None
	assert search.ended_at is not None
	waited = (search.ended_at - search.started_at).total_seconds()
	assert 1 <= waited <= 2.5


async def test_page_closed_during_the_wait_ends_it(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 10
	await page.set_content("<h1>A plain page</h1>")
	asyncio.get_running_loop().call_later(0.7, lambda: asyncio.ensure_future(page.close()))
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.error is not None
	assert search.ended_at is not None
	assert (search.ended_at - search.started_at).total_seconds() < 3

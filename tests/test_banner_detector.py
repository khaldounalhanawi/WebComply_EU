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
	],
)
async def test_no_banner_seen(page: Page, tmp_path: Path, settings: WebComplySettings, html: str) -> None:
	await page.set_content(html)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.hidden_banner is None
	assert search.error is None
	assert search.screenshot_file is None
	assert not (tmp_path / "screenshots").exists()


HIDDEN_BUTTON = "Cookies <button>Accept</button></div>"


@pytest.mark.parametrize(
	("html", "method", "reason"),
	[
		(f'<div id="onetrust-banner-sdk" style="display: none">{HIDDEN_BUTTON}', "cmp_selector", "not_rendered"),
		(
			f'<div style="display: none"><div id="onetrust-banner-sdk">{HIDDEN_BUTTON}</div>',
			"cmp_selector",
			"not_rendered",
		),
		(f'<div id="CybotCookiebotDialog" style="visibility: hidden">{HIDDEN_BUTTON}', "cmp_selector", "invisible"),
		(f'<div id="didomi-notice" style="position: fixed; opacity: 0">{HIDDEN_BUTTON}', "cmp_selector", "transparent"),
		(
			f'<div id="cmpbox" style="position: fixed; top: -500px; height: 100px">{HIDDEN_BUTTON}',
			"cmp_selector",
			"off_screen",
		),
		(
			f'<div class="cookie-bar" style="position: fixed; bottom: 0; opacity: 0">{HIDDEN_BUTTON}',
			"keywords",
			"transparent",
		),
		(
			f'<div class="cookie-bar" style="position: fixed; left: -2000px; width: 300px">{HIDDEN_BUTTON}',
			"keywords",
			"off_screen",
		),
	],
)
async def test_hidden_banner_is_noted_for_n2(
	page: Page, tmp_path: Path, settings: WebComplySettings, html: str, method: str, reason: str
) -> None:
	await page.set_content(f"<h1>Shop</h1>{html}")
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.hidden_banner is not None
	assert search.hidden_banner.method == method
	assert search.hidden_banner.hidden == reason
	assert search.hidden_banner.text.startswith("Cookies")
	assert search.screenshot_file is None


async def test_visible_box_with_hidden_cookie_text_is_not_a_banner(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<div style="position: fixed; bottom: 0; width: 100%; height: 50px">'
		'<div style="visibility: hidden">Cookies <button>Accept</button></div></div>'
	)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None  # judged by the text it shows: none


async def test_visible_banner_has_no_hidden_one(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(f'{COOKIE_BAR}<div id="onetrust-banner-sdk" style="display: none">{HIDDEN_BUTTON}')
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.hidden is None
	assert search.hidden_banner is None  # N2 is only looked for when no banner is on the screen


async def test_accessibility_tree_kept_per_frame(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		f"<h1>Shop</h1>{COOKIE_BAR}"
		'<iframe srcdoc="<p>Nous utilisons des cookies.</p><button>Tout accepter</button>"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search = await search_banner(page, tmp_path, settings)
	files = search.accessibility_files
	assert [entry.file for entry in files] == ["accessibility/01_page.yaml", "accessibility/02_frame.yaml"]
	assert files[0].frame_url is None
	assert files[1].frame_url == "about:srcdoc"
	page_tree = (tmp_path / files[0].file).read_text(encoding="utf-8")
	assert 'button "Alle akzeptieren"' in page_tree
	assert "Tout accepter" not in page_tree  # the page's tree does not go into the iframe
	frame_tree = (tmp_path / files[1].file).read_text(encoding="utf-8")
	assert 'button "Tout accepter"' in frame_tree


async def test_accessibility_tree_kept_without_banner(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content("<h1>A plain page</h1>")
	search = await search_banner(page, tmp_path, settings)
	assert [entry.file for entry in search.accessibility_files] == ["accessibility/01_page.yaml"]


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
	assert search.accessibility_files == []
	assert search.ended_at is not None
	assert (search.ended_at - search.started_at).total_seconds() < 3


IN_FLOW_BANNER = (
	'<div class="notice">Diese Website verwendet Cookies. <button>OK</button></div>'
	"<main><h1>Shop</h1><p>Unsere Produkte.</p></main>"
)


async def test_banner_in_the_page_flow_is_found_by_the_deep_search(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(IN_FLOW_BANNER)
	search = await search_banner(page, tmp_path, settings)  # wait 0: the one check is also the last, so deep
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.hit.element == "div.notice"
	assert search.hit.text.startswith("Diese Website verwendet Cookies.")


async def test_deep_search_waits_for_the_long_phase(
	page: Page, tmp_path: Path, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(banner_detector, "QUICK_PHASE_S", 1.0)
	settings.banner_long_wait_s = 4
	await page.set_content(IN_FLOW_BANNER)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.found_after_s is not None
	assert 1 <= search.found_after_s <= 2  # not in the quick rounds before
	assert search.phase == "long"


async def test_deep_search_also_runs_at_the_last_check(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 1.5  # shorter than the quick phase: no long phase at all
	await page.set_content(IN_FLOW_BANNER)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.found_after_s is not None
	assert search.found_after_s >= 1


async def test_deep_search_in_an_open_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="host"></div><script>document.getElementById("host").attachShadow({ mode: "open" }).innerHTML ='
		" '<section>We use cookies. <button>Reject all</button></section>';</script>"
	)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.hit.element == "section"


@pytest.mark.parametrize(
	"html",
	[
		# the OK button and the privacy word only meet in a page-long container: not a banner
		f"<form><input><button>OK</button></form><p>{'Text. ' * 700}</p><p>Datenschutz</p>",
		# a page section larger than 60% of the viewport
		'<section style="height: 700px">Unsere Cookies sind lecker. <button>OK</button></section>',
		# a hidden banner in the page flow is N2, not a deep-search hit
		'<div style="display: none">Wir verwenden Cookies. <button>OK</button></div>',
	],
)
async def test_deep_search_ignores_big_or_hidden_parts(
	page: Page, tmp_path: Path, settings: WebComplySettings, html: str
) -> None:
	await page.set_content(html)
	search = await search_banner(page, tmp_path, settings)
	assert search.hit is None

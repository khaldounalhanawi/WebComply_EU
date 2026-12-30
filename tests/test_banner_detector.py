import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from playwright.async_api import Browser, CDPSession, Page

from webcomply import banner_detector
from webcomply.banner_detector import find_banner, search_for_banner
from webcomply.cmp_rules import CmpRules, load_cmp_rules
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


@pytest.fixture
async def cdp(page: Page) -> CDPSession:
	return await page.context.new_cdp_session(page)


async def test_known_consent_tool_found_by_its_selector(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<div id="CybotCookiebotDialog" style="position: fixed; bottom: 0; width: 100%; height: 150px">'
		"This website uses cookies. <button>Allow all</button></div>"
	)
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.method == "keywords"
	assert search.hit.cmp is None
	assert search.hit.element == "div.cookie-bar"


async def test_innermost_floating_element_is_the_banner(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(f'<div id="app" style="position: fixed; inset: 0"><main>Artikel</main>{COOKIE_BAR}</div>')
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.element == "div.cookie-bar"  # not the full-page wrapper around it


# Like Upwork's (Transcend): a full-screen dialog over the page, a transparent full-width strip and a transparent
# wrapper inside it, and the banner itself, the first box with a background (one that ends in ", 0)" like a clear
# rgba colour), which does not float on its own.
OVERLAY_BANNER = (
	'<main><h1>Shop</h1><nav><a href="/login">Log in</a></nav></main>'
	'<dialog open class="banner__overlay" style="position: fixed; inset: 0; width: 100vw; height: 100vh;'
	" max-width: none; max-height: none; margin: 0; padding: 0; border: 0; background: transparent; display: flex;"
	' flex-direction: column; justify-content: flex-end">'
	'<div class="padded" style="width: 100%; display: flex; justify-content: center; padding: 16px 0;'
	' box-sizing: border-box">'
	'<div class="padded-content" style="width: 900px">'
	'<div class="banner__container" style="height: 270px; background: rgb(0, 80, 0); border: 1px solid transparent;'
	' box-sizing: border-box"><h2>Data Collection Preferences</h2><p>We use cookies.</p>'
	"<button>Accept All</button><button>Reject All</button></div></div></div>"
	'<div class="locale-picker"></div></dialog>'
)


async def test_full_screen_overlay_is_not_the_banner(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(OVERLAY_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.element == "div.banner__container"  # the box inside, not the overlay over the whole screen
	box = search.hit.bounding_box
	assert (box.x, box.y, box.width, box.height) == (233, 482, 900, 270)  # not the transparent strip around it


async def test_banner_in_an_open_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="host"></div><script>document.getElementById("host").attachShadow({ mode: "open" }).innerHTML ='
		" '<div role=\"dialog\">Datenschutz-Einstellungen <button>Akzeptieren</button></div>';</script>"
	)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.method == "keywords"
	assert search.hit.text.startswith("Datenschutz-Einstellungen")


async def test_banner_inside_an_iframe(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		' srcdoc="<p>Nous utilisons des cookies.</p><button>Tout accepter</button>"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None  # judged by the text it shows: none


async def test_visible_banner_has_no_hidden_one(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(f'{COOKIE_BAR}<div id="onetrust-banner-sdk" style="display: none">{HIDDEN_BUTTON}')
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.hidden is None
	assert search.hidden_banner is None  # N2 is only looked for when no banner is on the screen


async def test_accessibility_tree_kept_per_frame(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		f"<h1>Shop</h1>{COOKIE_BAR}"
		'<iframe srcdoc="<p>Nous utilisons des cookies.</p><button>Tout accepter</button>"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert [entry.file for entry in search.accessibility_files] == ["accessibility/01_page.yaml"]


async def test_page_gone_is_recorded_not_raised(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.close()
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.phase == "long"


async def test_no_wait_means_one_look(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 0
	await page.set_content(LATE_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None  # the banner comes after the one look


async def test_no_banner_waits_the_whole_time(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 1.5
	await page.set_content("<h1>A plain page</h1>")
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)  # wait 0: the one check is also the last, so deep
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.hit.element == "div.notice"
	assert search.hit.text.startswith("Diese Website verwendet Cookies.")


async def test_deep_search_runs_in_the_first_check(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	settings.banner_long_wait_s = 4
	await page.set_content(IN_FLOW_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.found_after_s == 0
	assert search.phase == "quick"


# the in-flow banner is added 0.7 s after the page: the first heavy check is over, the quick checks can't see it
LATE_IN_FLOW_BANNER = (
	"<main>Artikel</main><script>setTimeout(() =>"
	f" document.body.insertAdjacentHTML('afterbegin', `{IN_FLOW_BANNER}`), 700);</script>"
)


async def test_heavy_steps_run_again_at_the_start_of_the_long_phase(
	page: Page, tmp_path: Path, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(banner_detector, "QUICK_PHASE_S", 2.0)
	settings.banner_long_wait_s = 4
	await page.set_content(LATE_IN_FLOW_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.found_after_s is not None
	assert 2 <= search.found_after_s <= 2.6  # not in the quick checks before
	assert search.phase == "long"


async def test_heavy_steps_run_only_twice(
	page: Page, tmp_path: Path, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(banner_detector, "QUICK_PHASE_S", 0.2)  # both heavy checks are over before the banner comes
	settings.banner_long_wait_s = 2
	await page.set_content(LATE_IN_FLOW_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None


async def test_deep_search_in_an_open_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="host"></div><script>document.getElementById("host").attachShadow({ mode: "open" }).innerHTML ='
		" '<section>We use cookies. <button>Reject all</button></section>';</script>"
	)
	search, _ = await search_for_banner(page, tmp_path, settings)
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
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None


# a static bar in the page flow, without consent words: only the shipped autoconsent rule `cookieacceptbar` knows it
RULE_ONLY_BAR = (
	'<div id="cookieAcceptBar" class="cookieAcceptBar">Wir nutzen Tracking. <button>Weiter</button></div>'
	"<main><h1>Shop</h1></main>"
)
BOX = '<div id="box" style="height: 80px">Hinweis <button id="go">Weiter</button></div>'
# a consent tool's dimmed layer over the whole screen, the banner a drawn box inside a wrapper (Didomi, Yahoo)
BACKDROP = (
	'<div id="{id}" style="position: fixed; inset: 0; background: rgba(0, 0, 0, 0.5)"><div class="border">'
	'<div role="dialog" class="dialog" style="background: white; width: 600px; height: 300px; margin: 100px auto">'
	"Wir verwenden Cookies. <button>Alle akzeptieren</button> <button>Alle ablehnen</button></div></div></div>"
)


def make_rules(page_rules: list[dict], frame_rules: list[dict] | None = None) -> CmpRules:
	return CmpRules(version="v0.0.0", commit="0" * 40, sha256="", page_rules=page_rules, frame_rules=frame_rules or [])


def make_rule(detect_cmp: list[dict], detect_popup: list[dict] | None = None, **extra: object) -> dict:
	popup = detect_popup if detect_popup is not None else [{"visible": "#box"}]
	return {"name": "test-rule", "detectCmp": detect_cmp, "detectPopup": popup, **extra}


async def test_banner_known_only_to_autoconsent_is_found_by_its_rule(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(RULE_ONLY_BAR)
	cmp_rules = load_cmp_rules()
	search, _ = await search_for_banner(page, tmp_path, settings, cmp_rules)
	assert search.hit is not None
	assert search.hit.found_by == "cmp_rules"
	assert search.hit.method == "cmp_rule"
	assert search.hit.cmp == "cookieacceptbar"
	assert search.hit.selector == "#cookieAcceptBar.cookieAcceptBar"
	assert search.hit.element == "div#cookieAcceptBar.cookieAcceptBar"
	assert search.cmp_rules == "autoconsent v18.9.0"
	assert search.screenshot_file == "screenshots/04_banner.png"


async def test_without_rules_that_bar_is_not_found(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(RULE_ONLY_BAR)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None
	assert search.cmp_rules is None


async def test_rules_are_a_heavy_step(page: Page, cdp: CDPSession) -> None:
	await page.set_content(BOX)
	cmp_rules = make_rules([make_rule([{"exists": "#go"}])])
	assert await find_banner(page, cdp, deep=False, cmp_rules=cmp_rules) is None  # not in the quick rounds
	found = await find_banner(page, cdp, deep=True, cmp_rules=cmp_rules)
	assert found is not None
	hit = found.hit
	assert hit.found_by == "cmp_rules"


@pytest.mark.parametrize(
	("rule", "found"),
	[
		(make_rule([{"exists": "#go"}]), True),
		(make_rule([{"exists": "#missing"}]), False),  # the consent tool is not on the page
		(make_rule([{"exists": "#go"}], [{"visible": "#missing"}]), False),  # the tool is there, its popup is not
		(make_rule([{"exists": "#go", "negated": True}]), False),
		(make_rule([{"exists": "#missing", "negated": True}]), True),
		(make_rule([{"exists": "#missing", "optional": True}, {"exists": "#go"}]), True),
		(make_rule([{"any": [{"exists": "#missing"}, {"exists": "#go"}]}]), True),
		(make_rule([{"visible": ".item"}]), False),  # check "all": one of the two is hidden
		(make_rule([{"visible": ".item", "check": "any"}]), True),
		(make_rule([{"visible": ".gone", "check": "none"}]), True),
		(make_rule([{"waitForVisible": ".item"}]), True),  # waits are checked at once; its default check is "any"
		(make_rule([{"if": {"exists": "#no"}, "then": [{"exists": "#no"}], "else": [{"exists": "#go"}]}]), True),
		(make_rule([{"exists": "xpath///button[@id='go']"}]), True),
		(make_rule([{"exists": ["#host", ".inner"]}]), True),  # a chain into an open shadow root
		(make_rule([{"exists": ["#host", ".missing"]}]), False),
		(make_rule([{"eval": "EVAL_SOMETHING"}]), False),  # autoconsent's own scripts are never run
		(make_rule([{"eval": "EVAL_SOMETHING", "negated": True}]), False),
		(make_rule([{"click": "#go"}]), False),  # not a detection step: unknown, fails, and nothing is clicked
		(make_rule([{"exists": "#go"}], runContext={"urlPattern": "^https://shop\\.example/"}), False),
		(make_rule([{"exists": "#go"}], runContext={"urlPattern": "^about:"}), True),
	],
)
async def test_rule_steps_are_checked_like_autoconsent(page: Page, cdp: CDPSession, rule: dict, found: bool) -> None:
	await page.set_content(
		f"{BOX}<span class='item'>a</span><span class='item' style='display: none'>b</span>"
		"<span class='gone' style='display: none'>c</span><div id='host'></div>"
		"<script>document.getElementById('host').attachShadow({ mode: 'open' }).innerHTML ="
		" '<i class=\"inner\">x</i>';"
		" document.getElementById('go').onclick = () => { window.clicked = true; };</script>"
	)
	hit = await find_banner(page, cdp, deep=True, cmp_rules=make_rules([rule]))
	assert (hit is not None) == found
	assert await page.evaluate("window.clicked === undefined")


async def test_cookie_step_reads_the_page_cookies(page: Page, cdp: CDPSession) -> None:
	# served from a made-up address by Playwright itself (no network), because about:blank has no cookies
	await page.route("https://shop.example/", lambda route: route.fulfill(content_type="text/html", body=BOX))
	await page.goto("https://shop.example/")
	await page.evaluate("document.cookie = 'seen=1'")
	assert await find_banner(page, cdp, deep=True, cmp_rules=make_rules([make_rule([{"cookieContains": "seen=1"}])]))
	assert not await find_banner(page, cdp, deep=True, cmp_rules=make_rules([make_rule([{"cookieContains": "other"}])]))


async def test_rule_banner_off_the_screen_does_not_count(page: Page, cdp: CDPSession) -> None:
	# autoconsent calls a transparent element visible; a hit must be a banner on the screen
	await page.set_content('<div id="box" style="opacity: 0">Hinweis <button id="go">Weiter</button></div>')
	assert await find_banner(page, cdp, deep=True, cmp_rules=make_rules([make_rule([{"exists": "#go"}])])) is None


async def test_broken_rule_is_passed_over(page: Page, cdp: CDPSession) -> None:
	await page.set_content(BOX)
	broken = make_rule([{"exists": "div[[["}]) | {"name": "broken"}
	working = make_rule([{"exists": "#go"}]) | {"name": "working"}
	found = await find_banner(page, cdp, deep=True, cmp_rules=make_rules([broken, working]))
	assert found is not None
	hit = found.hit
	assert hit.cmp == "working"


async def test_frame_rule_finds_a_banner_inside_an_iframe(page: Page, cdp: CDPSession) -> None:
	await page.set_content(
		f"<main>Artikel</main><iframe style='border: 0' width='600' height='200' srcdoc='{BOX}'></iframe>"
	)
	page_only = make_rules([make_rule([{"exists": "#go"}])])
	assert await find_banner(page, cdp, deep=True, cmp_rules=page_only) is None  # page rules don't run in iframes
	in_frames = make_rules([], [make_rule([{"exists": "#go"}])])
	found = await find_banner(page, cdp, deep=True, cmp_rules=in_frames)
	assert found is not None
	hit = found.hit
	assert hit.frame_url == "about:srcdoc"
	assert hit.bounding_box.width == 600  # the iframe's box


# gov.uk: a bar in the page flow, its autoconsent rule's popup check names the accept button, not the bar
BUTTON_RULE_BAR = (
	'<div id="bar"><div class="message"><h2>Cookies on GOV.UK</h2><p>We use some essential cookies.</p>'
	'<div class="buttons"><button class="answer">Accept additional cookies</button>'
	'<button class="answer">Reject additional cookies</button><a href="#">View cookies</a></div></div></div>'
	"<main><h1>Welcome</h1><p>Services and information.</p></main>"
)


@pytest.mark.parametrize("selector", [".message .answer", ".message h2"])
async def test_rule_naming_a_part_of_the_banner_finds_the_whole_banner(
	page: Page, cdp: CDPSession, selector: str
) -> None:
	await page.set_content(BUTTON_RULE_BAR)
	rule = make_rule([{"exists": ".message"}], [{"exists": selector}])
	found = await find_banner(page, cdp, deep=True, cmp_rules=make_rules([rule]))
	assert found is not None
	assert found.hit.found_by == "cmp_rules"
	assert found.hit.element == "div.message"
	assert "Reject additional cookies" in found.hit.text


async def test_rule_naming_a_button_without_a_banner_around_it_keeps_the_button(page: Page, cdp: CDPSession) -> None:
	await page.set_content(f"<main><p>{'Text. ' * 700}</p><p>Cookies</p><button id='go'>OK</button></main>")
	rule = make_rule([{"exists": "#go"}], [{"visible": "#go"}])
	found = await find_banner(page, cdp, deep=True, cmp_rules=make_rules([rule]))
	assert found is not None
	assert found.hit.element == "button#go"


async def test_rule_naming_an_iframe_finds_the_banner_in_it(page: Page, cdp: CDPSession) -> None:
	await page.set_content(
		f"<main>Artikel</main><iframe id='consent' width='600' height='200' srcdoc='{BOX}'></iframe>"
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	rule = make_rule([{"exists": "#consent"}], [{"visible": "#consent"}])
	found = await find_banner(page, cdp, deep=True, cmp_rules=make_rules([rule]))
	assert found is not None
	assert found.hit.frame_url == "about:srcdoc"
	assert found.node is None


# a bar in the page flow whose buttons say "cookies": the bar is the banner, not its button row
COOKIE_LABEL_ROW = (
	'<div class="bar"><p>{message} <a href="#">Einstellungen</a></p>'
	'<div class="row"><button>Accept all cookies</button><button>Reject all cookies</button></div></div>'
	"<main><h1>Shop</h1><p>Unsere Produkte.</p></main>"
)


@pytest.mark.parametrize(
	("message", "element"),
	[
		("Wir nutzen Cookies für Statistik.", "div.bar"),
		("Wir messen die Nutzung.", "div.row"),  # cookie words only on the buttons: the row, as before
	],
)
async def test_deep_search_climbs_past_a_row_of_cookie_buttons(
	page: Page, tmp_path: Path, settings: WebComplySettings, message: str, element: str
) -> None:
	await page.set_content(COOKIE_LABEL_ROW.format(message=message))
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "deep_search"
	assert search.hit.element == element


async def test_tree_climbs_past_a_row_of_cookie_buttons(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		closed_root(
			'<section aria-label="Hinweis" style="position: fixed; bottom: 0; width: 100%; height: 150px">'
			"<p>Wir nutzen Cookies für Statistik. <a href='#'>Einstellungen</a></p>"
			"<div><button>Nur notwendige Cookies</button><button>Alle akzeptieren</button></div></section>"
		)
	)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "accessibility_tree"
	assert search.hit.element == 'region "Hinweis"'
	assert [button.name for button in search.hit.buttons] == [
		"Einstellungen",
		"Nur notwendige Cookies",
		"Alle akzeptieren",
	]


def closed_root(inner_html: str, host_style: str = "position: fixed; z-index: 2147483647") -> str:
	"""A page whose banner is drawn in a closed shadow root, like
	Transcend's: the page's own scripts can't see it."""
	return (
		f'<main><h1>Shop</h1><p>Unsere Produkte.</p></main><div id="host" style="{host_style}"></div>'
		'<script>document.getElementById("host").attachShadow({ mode: "closed" }).innerHTML = `'
		f"{inner_html}`;</script>"
	)


CLOSED_BANNER = closed_root(
	'<section aria-label="Banner zur Cookie-Zustimmung" style="position: fixed; bottom: 0; left: 383px; width: 600px;'
	' height: 200px; background: white">'
	"<h2>Wir verwenden Cookies</h2><p>Analyse- und Marketing-Cookies setzen wir nur mit Ihrer Zustimmung.</p>"
	"<button>Alle akzeptieren</button><button>Alle ablehnen</button>"
	'<a href="#" aria-label="Klicken Sie hier, um mehr Auswahlmöglichkeiten anzuzeigen">Mehr</a></section>'
)


async def test_banner_in_a_closed_shadow_root_is_found_in_the_accessibility_tree(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(CLOSED_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "accessibility_tree"
	assert search.hit.method == "accessibility_tree"
	assert search.hit.element == 'region "Banner zur Cookie-Zustimmung"'
	assert search.hit.selector is None
	assert search.hit.text.startswith("Wir verwenden Cookies")
	box = search.hit.bounding_box
	assert (box.x, box.y, box.width, box.height) == (383, 568, 600, 200)
	assert search.found_after_s == 0
	assert search.phase == "quick"


async def test_tree_hit_keeps_the_buttons_with_their_boxes(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(CLOSED_BANNER)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	buttons = [(button.role, button.name) for button in search.hit.buttons]
	assert buttons == [
		("button", "Alle akzeptieren"),
		("button", "Alle ablehnen"),
		("link", "Klicken Sie hier, um mehr Auswahlmöglichkeiten anzuzeigen"),  # the accessible name, not the text
	]
	reject = search.hit.buttons[1].box
	assert search.hit.bounding_box.y <= reject.y <= search.hit.bounding_box.y + 200
	assert reject.width > 0


async def test_tree_finds_a_plain_div_banner(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		closed_root(
			'<div style="position: fixed; bottom: 0; width: 100%; height: 120px">'
			"We use cookies. <button>Accept</button> <button>Reject</button></div>"
		)
	)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "accessibility_tree"
	assert search.hit.text.startswith("We use cookies.")
	assert search.hit.bounding_box.height == 120


async def test_tree_is_a_heavy_step(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(CLOSED_BANNER)
	tree = await page.context.new_cdp_session(page)
	assert await find_banner(page, tree, deep=False) is None  # not in the quick checks
	found = await find_banner(page, tree, deep=True)
	assert found is not None
	hit = found.hit
	assert hit.found_by == "accessibility_tree"


@pytest.mark.parametrize(
	"inner_html",
	[
		# a settings link without a consent answer is no banner
		'<div style="position: fixed; bottom: 0; height: 50px"><a href="#">Cookie-Einstellungen</a></div>',
		# a consent block larger than 60% of the viewport
		'<div style="position: fixed; inset: 0">Wir verwenden Cookies. <button>OK</button></div>',
		# a hidden banner
		'<div style="display: none">Wir verwenden Cookies. <button>Akzeptieren</button></div>',
		# a transparent banner: in the tree, but not on the screen (N2), judged like every other hit
		'<div style="position: fixed; bottom: 0; height: 80px; opacity: 0">Cookies <button>Accept</button></div>',
		# below the window
		'<div style="position: absolute; top: 2000px; height: 100px">Wir verwenden Cookies. <button>OK</button></div>',
	],
)
async def test_tree_ignores_non_banners(
	page: Page, tmp_path: Path, settings: WebComplySettings, inner_html: str
) -> None:
	await page.set_content(closed_root(inner_html))
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None


async def test_tree_ignores_answer_and_cookie_words_far_apart(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		closed_root(f"<form><button>OK</button></form><p>{'Text. ' * 700}</p><p>Datenschutz</p>", host_style="")
	)
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is None


async def test_known_tool_backdrop_is_narrowed_to_its_banner(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(BACKDROP.format(id="didomi-popup"))
	search, _ = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert (search.hit.cmp, search.hit.selector) == ("Didomi", "#didomi-popup")
	assert search.hit.element == "div.dialog"
	assert (search.hit.bounding_box.width, search.hit.bounding_box.height) == (600, 300)


async def test_rule_backdrop_is_narrowed_to_its_banner(page: Page, cdp: CDPSession) -> None:
	not_floating = BACKDROP.replace("position: fixed", "position: absolute").replace(' role="dialog"', "")
	await page.set_content(not_floating.format(id="layer"))
	assert await find_banner(page, cdp) is None  # only the rule knows it
	rule = make_rule([{"exists": "#layer"}], [{"visible": "#layer"}])
	found = await find_banner(page, cdp, deep=True, cmp_rules=make_rules([rule]))
	assert found is not None
	assert found.hit.found_by == "cmp_rules"
	assert found.hit.element == "div.dialog"

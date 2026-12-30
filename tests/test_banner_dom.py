from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from playwright.async_api import Browser, CDPSession, Page

from webcomply import accessibility_tree
from webcomply.banner_detector import search_for_banner
from webcomply.banner_dom import measure_banner_dom
from webcomply.config import WebComplySettings
from webcomply.navigator import measure_first_layer
from webcomply.records import BannerDom

pytestmark = pytest.mark.browser

STYLED_BANNER = (
	'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; left: 0; right: 0; height: 120px;'
	' background: rgb(250, 250, 250)">'
	"<p>Wir verwenden Cookies.</p>"
	'<button style="background: rgb(0, 100, 0); color: rgb(255, 255, 255); border: 0; padding: 10px 20px;'
	' font-size: 18px; font-weight: 700">Alle akzeptieren</button>'
	'<button style="background: none; color: rgb(150, 150, 150); border: 0; padding: 0; font-size: 12px">'
	"Alle ablehnen</button>"
	'<button style="background: none; border: 2px solid rgb(0, 0, 255); padding: 4px">Einstellungen</button>'
	"</div>"
)


@pytest.fixture
async def page(browser: Browser) -> AsyncGenerator[Page]:
	context = await browser.new_context(viewport={"width": 1366, "height": 768})
	yield await context.new_page()
	await context.close()


async def measure(page: Page, html: str, tmp_path: Path, settings: WebComplySettings) -> BannerDom:
	"""Search the banner on `html`, read its first layer, then
	measure it."""
	await page.set_content(html)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	_, handles = await measure_first_layer(page, search, banner_node_id)
	dom = await measure_banner_dom(page, handles, tmp_path)
	assert dom is not None
	return dom


async def test_button_styles_are_measured(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(page, STYLED_BANNER, tmp_path, settings)
	assert dom.error is None
	assert dom.missing == []
	accept, reject, settings_button = dom.controls
	assert (accept.name, accept.tag, accept.text) == ("Alle akzeptieren", "button", "Alle akzeptieren")
	assert accept.color == "rgb(255, 255, 255)"
	# ends in ", 0)" like a transparent rgba colour, but is solid green
	assert (accept.background_color, accept.background_from) == ("rgb(0, 100, 0)", "self")
	assert accept.padding == [10, 20, 10, 20]
	assert (accept.font_size, accept.font_weight) == (18, "700")
	assert accept.on_top
	assert accept.opacity == 1
	assert reject.color == "rgb(150, 150, 150)"
	assert reject.background_color == "rgb(250, 250, 250)"  # no background of its own: the banner's behind it
	assert reject.background_from == "div#onetrust-banner-sdk"
	assert (reject.border_width, reject.border_style) == (0, "none")
	assert reject.font_size == 12
	assert (settings_button.border_width, settings_button.border_style) == (2, "solid")
	assert settings_button.border_color == "rgb(0, 0, 255)"


async def test_banner_html_is_kept(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(page, STYLED_BANNER, tmp_path, settings)
	assert dom.html_file == "banner.html.txt"
	html = (tmp_path / "banner.html.txt").read_text(encoding="utf-8")
	assert html.startswith('<div id="onetrust-banner-sdk"')
	assert "Alle ablehnen" in html
	assert dom.opacity == 1


async def test_no_background_anywhere_is_none(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(
		page,
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px">'
		"Wir verwenden Cookies. <button style='background: none'>Ablehnen</button></div>",
		tmp_path,
		settings,
	)
	[reject] = dom.controls
	assert reject.background_color is None
	assert reject.background_from is None
	assert not reject.background_image


async def test_gradient_behind_a_button_is_flagged(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(
		page,
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px;'
		' background: linear-gradient(red, blue)">Wir verwenden Cookies. <button style="background: none">'
		"Ablehnen</button></div>",
		tmp_path,
		settings,
	)
	[reject] = dom.controls
	assert reject.background_image


async def test_opacity_includes_the_parents(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(
		page,
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px; opacity: 0.8">'
		'Wir verwenden Cookies. <button style="opacity: 0.5">Ablehnen</button></div>',
		tmp_path,
		settings,
	)
	assert dom.opacity == pytest.approx(0.8)
	assert dom.controls[0].opacity == pytest.approx(0.4)


async def test_covered_button_is_not_on_top(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(
		page,
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; left: 0; width: 600px; height: 100px">'
		"Wir verwenden Cookies. <button>Alle akzeptieren</button>"
		'<button style="position: absolute; right: 10px; top: 10px">Ablehnen</button></div>'
		'<div style="position: fixed; bottom: 0; left: 450px; width: 150px; height: 100px; z-index: 5"></div>',
		tmp_path,
		settings,
	)
	on_top = {control.name: control.on_top for control in dom.controls}
	assert on_top == {"Alle akzeptieren": True, "Ablehnen": False}


@pytest.mark.parametrize("mode", ["open", "closed"])
async def test_web_component_buttons_with_a_slot_are_on_top(
	page: Page, tmp_path: Path, settings: WebComplySettings, mode: str
) -> None:
	component = (
		"<script>customElements.define('wb-button', class extends HTMLElement { constructor() { super();"
		f" this.attachShadow({{ mode: '{mode}' }}).innerHTML = '<button><slot></slot></button>'; }} }});</script>"
	)
	dom = await measure(
		page,
		component + '<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px">'
		"Wir verwenden Cookies. <wb-button>Alle akzeptieren</wb-button>"
		"<wb-button><span>Alle ablehnen</span></wb-button></div>",
		tmp_path,
		settings,
	)
	on_top = {control.name: control.on_top for control in dom.controls}
	assert on_top == {"Alle akzeptieren": True, "Alle ablehnen": True}


async def test_slotted_button_takes_the_background_it_is_drawn_on(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	dom = await measure(
		page,
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px;'
		' background: rgb(255, 255, 255)">Wir verwenden Cookies. '
		'<x-panel><button style="background: none">Alle ablehnen</button></x-panel></div>'
		'<script>document.querySelector("x-panel").attachShadow({ mode: "open" }).innerHTML ='
		' \'<div id="panel" style="background: rgb(9, 9, 9); opacity: 0.5"><slot></slot></div>\';</script>',
		tmp_path,
		settings,
	)
	[reject] = dom.controls
	assert (reject.background_color, reject.background_from) == ("rgb(9, 9, 9)", "div#panel")
	assert reject.opacity == pytest.approx(0.5)


async def test_banner_in_a_closed_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	dom = await measure(
		page,
		'<div id="host" style="position: fixed; z-index: 10"></div>'
		'<script>document.getElementById("host").attachShadow({ mode: "closed" }).innerHTML = `'
		'<section aria-label="Cookie-Zustimmung" style="position: fixed; bottom: 0; left: 383px; width: 600px;'
		' height: 200px; background: rgb(1, 2, 3)">Wir verwenden Cookies. <button>Alle akzeptieren</button>'
		"<button>Alle ablehnen</button></section>`;</script>",
		tmp_path,
		settings,
	)
	assert [control.name for control in dom.controls] == ["Alle akzeptieren", "Alle ablehnen"]
	assert dom.controls[1].on_top
	assert dom.html_file is not None
	html = (tmp_path / dom.html_file).read_text(encoding="utf-8")
	assert html.startswith('<section aria-label="Cookie-Zustimmung"')


async def test_banner_in_an_iframe(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0; opacity: 0.9"'
		" srcdoc=\"<p>Wir verwenden Cookies.</p><button style='color: rgb(9, 9, 9)'>Akzeptieren</button>"
		'<button>Ablehnen</button>"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	_, handles = await measure_first_layer(page, search, banner_node_id)
	dom = await measure_banner_dom(page, handles, tmp_path)
	assert dom is not None
	assert dom.error is None
	assert [control.name for control in dom.controls] == ["Akzeptieren", "Ablehnen"]
	assert dom.controls[0].color == "rgb(9, 9, 9)"
	assert all(control.frame_url == "about:srcdoc" for control in dom.controls)
	assert dom.opacity == pytest.approx(0.9)  # the iframe element's
	html = (tmp_path / "banner.html.txt").read_text(encoding="utf-8")
	assert "Wir verwenden Cookies." in html


async def test_button_gone_before_measuring_is_missing(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(STYLED_BANNER)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	_, handles = await measure_first_layer(page, search, banner_node_id)
	await page.evaluate("document.querySelectorAll('button')[2].remove()")
	dom = await measure_banner_dom(page, handles, tmp_path)
	assert dom is not None
	assert [control.name for control in dom.controls] == ["Alle akzeptieren", "Alle ablehnen"]
	assert dom.missing == ["Einstellungen"]


async def test_nothing_to_measure_without_a_first_layer(page: Page, tmp_path: Path) -> None:
	assert await measure_banner_dom(page, None, tmp_path) is None


async def test_measures_the_elements_8a_found(
	page: Page, tmp_path: Path, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	await page.set_content(STYLED_BANNER)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	tree_reads = []
	read_tree = accessibility_tree.read_tree

	async def count_reads(cdp: CDPSession) -> dict:
		tree_reads.append(cdp)
		return await read_tree(cdp)

	monkeypatch.setattr(accessibility_tree, "read_tree", count_reads)
	_, handles = await measure_first_layer(page, search, banner_node_id)
	# a new name would hide the button from a second search by role and name; the handed-over node still reaches it
	await page.evaluate("document.querySelectorAll('button')[1].setAttribute('aria-label', 'Something else')")
	dom = await measure_banner_dom(page, handles, tmp_path)
	assert len(tree_reads) == 1  # 8a's read only
	assert dom is not None
	assert dom.missing == []
	assert dom.controls[1].name == "Alle ablehnen"
	assert dom.controls[1].text == "Alle ablehnen"


async def test_page_gone_is_recorded_not_raised(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(STYLED_BANNER)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	_, handles = await measure_first_layer(page, search, banner_node_id)
	await page.close()
	dom = await measure_banner_dom(page, handles, tmp_path)
	assert dom is not None
	assert dom.error is not None
	assert dom.html_file is None


async def test_banner_html_found_after_it_changed_size(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(STYLED_BANNER)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	await page.evaluate("document.getElementById('onetrust-banner-sdk').style.height = '200px'")
	_, handles = await measure_first_layer(page, search, banner_node_id)
	dom = await measure_banner_dom(page, handles, tmp_path)
	assert dom is not None
	assert dom.html_file is not None
	html = (tmp_path / dom.html_file).read_text()
	assert html.startswith('<div id="onetrust-banner-sdk"')

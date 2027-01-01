from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from playwright.async_api import Browser, Page

from webcomply.banner_detector import search_for_banner
from webcomply.clicker import click_reject
from webcomply.config import WebComplySettings
from webcomply.navigator import ButtonHandle, measure_first_layer, pick_button
from webcomply.records import ActionLog, BoundingBox, LayerButton

REMOVE_BANNER = "document.getElementById('onetrust-banner-sdk').remove()"


def make_banner(reject_onclick: str = REMOVE_BANNER) -> str:
	"""A OneTrust-like banner whose reject button runs
	`reject_onclick`."""
	return (
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; left: 0; right: 0; height: 120px;'
		' background: white"><p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button>'
		f'<button onclick="{reject_onclick}">Alle ablehnen</button></div>'
	)


def make_component_banner(mode: str, label: str, cover: str = "") -> str:
	"""A OneTrust-like banner whose buttons are web components: the
	real <button> sits in the component's shadow root (`mode`) and
	shows the page's `label` through a <slot>, as on mercedes-benz.de.
	Its reject button removes the banner."""
	component = (
		"<script>customElements.define('wb-button', class extends HTMLElement { constructor() { super();"
		f" this.attachShadow({{ mode: '{mode}' }}).innerHTML ="
		" '<button style=\"padding: 10px 20px\"><slot></slot></button>'; } });</script>"
	)
	return (
		component + '<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; left: 0; right: 0;'
		' height: 120px; background: white"><p>Wir verwenden Cookies.</p><wb-button>Alle akzeptieren</wb-button>'
		f'<wb-button onclick="{REMOVE_BANNER}">{label}</wb-button></div>' + cover
	)


@pytest.fixture
async def page(browser: Browser) -> AsyncGenerator[Page]:
	context = await browser.new_context(viewport={"width": 1366, "height": 768})
	yield await context.new_page()
	await context.close()


async def search_and_click(page: Page, tmp_path: Path, settings: WebComplySettings) -> ActionLog:
	"""Search the banner on the open page, read its first layer, then
	click reject."""
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	_, handles = await measure_first_layer(page, search, banner_node_id)
	assert handles is not None
	return await click_reject(page, handles, tmp_path, settings.timeout_s)


def make_handle(name: str, on_screen: bool) -> ButtonHandle:
	box = BoundingBox(x=0, y=0, width=10, height=10)
	button = LayerButton(role="button", name=name, meaning="reject", box=box, on_screen=on_screen)
	return ButtonHandle(button, 1)


def test_reject_on_the_screen_is_picked_first() -> None:
	below = make_handle("Ablehnen", on_screen=False)
	shown = make_handle("Nur notwendige", on_screen=True)
	assert pick_button([below, shown], "reject") == shown
	assert pick_button([below], "reject") == below
	assert pick_button([], "reject") is None


@pytest.mark.browser
async def test_reject_click_closes_the_banner(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(make_banner())
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.banner_closed is True
	assert action_log.clicks_to_reject == 1
	assert action_log.clicks_to_accept == 1
	assert action_log.error is None
	(action,) = action_log.actions
	assert (action.target, action.meaning, action.method, action.clicked) == (
		"Alle ablehnen",
		"reject",
		"coordinates",
		True,
	)
	assert action.point is not None
	assert action_log.screenshot_file == "screenshots/07_after_click.png"
	assert (tmp_path / "screenshots/07_after_click.png").exists()


@pytest.mark.browser
async def test_banner_that_stays_open_is_recorded(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(make_banner(reject_onclick=""))
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.actions[0].clicked
	assert action_log.banner_closed is False
	assert action_log.clicks_to_reject is None
	assert action_log.checked_at is not None


@pytest.mark.browser
async def test_banner_that_fades_out_counts_as_closed(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	hide_later = "setTimeout(() => document.getElementById('onetrust-banner-sdk').style.opacity = 0, 800)"
	await page.set_content(make_banner(reject_onclick=hide_later))
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.banner_closed is True


@pytest.mark.browser
async def test_reject_below_the_window_is_scrolled_to(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(  # YouTube-like: the dialog scrolls inside, its buttons lie below the window
		'<div id="dialog" role="dialog" style="position: fixed; top: 0; left: 333px; width: 700px; height: 100vh;'
		' overflow-y: auto; background: white"><p>Wir verwenden Cookies und Daten.</p>'
		'<div style="height: 1200px">Mehr dazu</div>'
		"<button onclick=\"document.getElementById('dialog').hidden = true\">Alle ablehnen</button>"
		"<button>Alle akzeptieren</button></div>"
	)
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.actions[0].clicked
	assert action_log.banner_closed is True


@pytest.mark.browser
async def test_reject_in_a_closed_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="host" style="position: fixed; z-index: 10"></div>'
		'<script>const root = document.getElementById("host").attachShadow({ mode: "closed" }); root.innerHTML = `'
		'<section aria-label="Cookie-Zustimmung" style="position: fixed; bottom: 0; left: 383px; width: 600px;'
		' height: 200px; background: white">Wir verwenden Cookies. <button>Alle akzeptieren</button>'
		"<button>Alle ablehnen</button></section>`;"
		'root.querySelectorAll("button")[1].onclick = () => root.querySelector("section").remove();</script>'
	)
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.actions[0].method == "coordinates"
	assert action_log.banner_closed is True


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["open", "closed"])
@pytest.mark.parametrize("label", ["Alle ablehnen", "<span>Alle ablehnen</span>"])
async def test_reject_in_a_web_component_with_a_slot(
	page: Page, tmp_path: Path, settings: WebComplySettings, mode: str, label: str
) -> None:
	await page.set_content(make_component_banner(mode, label))
	action_log = await search_and_click(page, tmp_path, settings)
	(action,) = action_log.actions
	assert (action.target, action.method, action.clicked, action.error) == ("Alle ablehnen", "coordinates", True, None)
	assert action_log.banner_closed is True


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["open", "closed"])
async def test_covered_reject_in_a_web_component_is_not_clicked(
	page: Page, tmp_path: Path, settings: WebComplySettings, mode: str
) -> None:
	cover = '<div style="position: fixed; inset: 0; z-index: 99"></div>'
	await page.set_content(make_component_banner(mode, "<span>Alle ablehnen</span>", cover))
	action_log = await search_and_click(page, tmp_path, settings)
	(action,) = action_log.actions
	assert not action.clicked
	assert action.error is not None
	assert action.error.endswith("would not reach it (on top there: div)")
	assert await page.locator("#onetrust-banner-sdk").count() == 1


@pytest.mark.browser
async def test_reject_in_an_iframe(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		' srcdoc="<p>Wir verwenden Cookies.</p><button>Akzeptieren</button>'
		"<button onclick='parent.document.querySelector(&quot;iframe&quot;).remove()'>Ablehnen</button>\"></iframe>"
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	action_log = await search_and_click(page, tmp_path, settings)
	(action,) = action_log.actions
	assert (action.method, action.clicked) == ("locator", True)
	assert action_log.banner_closed is True


@pytest.mark.browser
async def test_covered_reject_is_not_clicked(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	cover = '<div style="position: fixed; inset: 0; z-index: 99"></div>'
	await page.set_content(make_banner() + cover)
	action_log = await search_and_click(page, tmp_path, settings)
	(action,) = action_log.actions
	assert not action.clicked
	assert action.error is not None
	assert action.error.endswith("would not reach it (on top there: div)")
	assert action_log.banner_closed is None
	assert await page.locator("#onetrust-banner-sdk").count() == 1


@pytest.mark.browser
async def test_no_reject_button_no_click(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px">'
		"Wir verwenden Cookies. <button>OK</button> <button>Mehr Optionen</button></div>"
	)
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.actions == []
	assert action_log.banner_closed is None
	assert action_log.error == "no reject button on the first layer"
	assert action_log.clicks_to_accept == 1
	assert action_log.screenshot_file is None


@pytest.mark.browser
async def test_reject_that_is_a_clickable_div_is_clicked(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; left: 0; right: 0; height: 120px;'
		' background: white"><p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button>'
		f'<div style="cursor: pointer; display: inline-block" onclick="{REMOVE_BANNER}">Ablehnen</div></div>'
	)
	action_log = await search_and_click(page, tmp_path, settings)
	assert action_log.banner_closed is True

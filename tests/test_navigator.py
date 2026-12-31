from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.async_api import Browser, Page

from webcomply.banner_detector import search_for_banner
from webcomply.config import WebComplySettings
from webcomply.navigator import describe_settings_target, measure_first_layer, read_meaning
from webcomply.records import BannerHit, BannerSearch, BoundingBox, SettingsTarget, VisionResult

ONETRUST_BANNER = (
	'<nav><a href="/shop">Shop</a> <a href="/settings">Einstellungen</a></nav>'
	'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; left: 0; right: 0; height: 120px">'
	"<p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button> <button>Alle ablehnen</button>"
	' <button>Cookie-Einstellungen</button> <a href="/datenschutz">Datenschutzerklärung</a></div>'
)


@pytest.mark.parametrize(
	("name", "meaning"),
	[
		("Alle ablehnen", "reject"),
		("Reject all", "reject"),
		("Decline", "reject"),
		("Nur notwendige Cookies", "reject"),
		("Nur notwendige akzeptieren", "reject"),  # an accept word, but the reject meaning wins
		("Accept only necessary", "reject"),
		("Necessary cookies only", "reject"),
		("Ich lehne ab", "reject"),
		("Weiter ohne Einwilligung", "reject"),
		("Continue without accepting", "reject"),
		("Don’t accept", "reject"),  # curly apostrophe
		("Alle nicht notwendigen Cookies ablehnen", "reject"),
		("Reject additional cookies", "reject"),
		("CONTINUE WITHOUT ACCEPTING", "reject"),
		("Nur technisch notwendige", "reject"),
		("Accept additional cookies", "accept"),
		("Accept and Close", "accept"),
		("Einstellungen ändern >", "settings"),  # punctuation at the ends is trimmed
		("Entscheidungen verwalten", "settings"),
		("Cookie-Präferenzen festlegen", "settings"),
		("AKTIVIEREN", "other"),  # EDEKA's accept: left to the button LLM, not guessed
		("Speichern von oder Zugriff auf Informationen auf einem Endgerät", "other"),  # a purpose, not save
		("Mit diesem Button wird der Dialog geschlossen. Nur notwendige Cookies", "other"),  # a sentence
		("& Cookie Policy", "privacy"),
		("Learn more about our cookie policy", "privacy"),  # the privacy list matches anywhere
		("Impressum", "privacy"),
		("Cookies verbieten", "reject"),  # BMW
		("Cookies untersagen", "reject"),
		("Zurückweisen", "reject"),
		("Alle widersprechen", "reject"),
		("Nicht zulassen", "reject"),  # an accept word, but the reject meaning wins
		("Nicht erlauben", "reject"),
		("Ich stimme nicht zu", "reject"),
		("Ich willige nicht ein", "reject"),
		("Nein, danke", "reject"),
		("Ohne Cookies fortfahren", "reject"),
		("Keine Cookies", "reject"),
		("Nur funktionale Cookies", "reject"),
		("No thanks", "reject"),
		("No, thank you", "reject"),
		("Don't allow", "reject"),
		("Disallow all", "reject"),
		("Block all", "reject"),
		("Browse without cookies", "reject"),
		("Functional cookies only", "reject"),
		("Auswahl erlauben", "save"),  # Cookiebot: an accept word, but it confirms the boxes ticked
		("Einstellungen speichern", "save"),
		("Save my choices", "save"),
		("Cookie-Einstellungen", "settings"),
		("Manage options", "settings"),
		("Klicken Sie hier, um mehr Auswahlmöglichkeiten anzuzeigen", "other"),  # a sentence: left to the button LLM
		("Datenschutz-Einstellungen", "settings"),  # a privacy word, but it opens the settings
		("Alle akzeptieren", "accept"),
		("Accept all cookies", "accept"),
		("Alle zulassen", "accept"),
		("Zustimmen und weiter", "accept"),
		("Ich stimme zu", "accept"),
		("OK", "accept"),
		("Got it!", "accept"),
		("Datenschutzerklärung", "privacy"),
		("Privacy policy", "privacy"),
		("Cookie-Richtlinie", "privacy"),
		("Mehr Informationen", "other"),
		("Schließen", "other"),
		("Cookies", "other"),
	],
)
def test_button_meaning_from_its_label(name: str, meaning: str) -> None:
	assert read_meaning(name) == meaning


@pytest.fixture
async def page(browser: Browser) -> AsyncGenerator[Page]:
	context = await browser.new_context(viewport={"width": 1366, "height": 768})
	yield await context.new_page()
	await context.close()


@pytest.mark.parametrize(
	("name", "text", "meaning"),
	[
		# YouTube: the accessible name holds "Zwecken" (a settings word), the button shows "Alle akzeptieren"
		(
			"Verwendung von Cookies und anderen Daten zu den beschriebenen Zwecken akzeptieren",
			"Alle akzeptieren",
			"accept",
		),
		("Cookie-Einstellungen", "", "settings"),  # an icon: no text, so its name
		("Mehr Optionen anzeigen", "Weiter", "other"),  # it shows text, so its name is not read
	],
)
def test_button_meaning_from_its_text_first(name: str, text: str, meaning: str) -> None:
	assert read_meaning(name, text) == meaning


LABELLED_BUTTONS = (
	"<p>Wir verwenden Cookies.</p>"
	'<button aria-label="Verwendung von Cookies zu den beschriebenen Zwecken ablehnen">Alle ablehnen</button>'
	'<button aria-label="Verwendung von Cookies zu den beschriebenen Zwecken akzeptieren">Alle akzeptieren</button>'
)


@pytest.mark.browser
async def test_first_layer_reads_the_text_a_button_shows(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px">'
		f"{LABELLED_BUTTONS}</div>"
	)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	found = [(button.text, button.meaning) for button in layer.buttons]
	assert found == [("Alle ablehnen", "reject"), ("Alle akzeptieren", "accept")]


@pytest.mark.browser
async def test_first_layer_in_an_iframe_reads_the_text_a_button_shows(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	frame_html = LABELLED_BUTTONS.replace('"', "'")
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		f' srcdoc="{frame_html}"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	found = [(button.text, button.meaning) for button in layer.buttons]
	assert found == [("Alle ablehnen", "reject"), ("Alle akzeptieren", "accept")]


@pytest.mark.browser
async def test_first_layer_buttons_with_their_meaning(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(ONETRUST_BANNER)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	assert layer.error is None
	assert layer.read_from == "page_tree"
	found = [(button.role, button.name, button.meaning) for button in layer.buttons]
	assert found == [  # the page's own links outside the banner are left out
		("button", "Alle akzeptieren", "accept"),
		("button", "Alle ablehnen", "reject"),
		("button", "Cookie-Einstellungen", "settings"),
		("link", "Datenschutzerklärung", "privacy"),
	]
	assert all(button.on_screen and button.frame_url is None for button in layer.buttons)
	assert layer.buttons[1].box.y >= 768 - 120


@pytest.mark.browser
async def test_button_below_the_window_is_not_on_the_screen(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<div id="onetrust-banner-sdk" style="position: absolute; top: 0; left: 0; width: 600px; height: 1400px">'
		"<p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button>"
		'<button style="position: absolute; top: 1200px">Alle ablehnen</button></div>'
	)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	on_screen = {button.name: button.on_screen for button in layer.buttons}
	assert on_screen == {"Alle akzeptieren": True, "Alle ablehnen": False}


SCROLLING_DIALOG = (
	'<header style="position: fixed; top: 0; left: 0; right: 0; height: 60px">'
	'<button style="margin-left: 700px">Anmelden</button> <button>Suche</button></header>'
	'<div role="dialog" style="position: fixed; top: 0; left: 333px; width: 700px; height: 100vh; overflow-y: auto;'
	' background: white; z-index: 5"><p>Wir verwenden Cookies und Daten, um Dienste bereitzustellen.</p>'
	'<div style="height: 1200px">Mehr dazu</div><button>Alle ablehnen</button> <button>Alle akzeptieren</button></div>'
)


@pytest.mark.browser
async def test_buttons_scrolled_inside_the_banner_belong_to_it(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(SCROLLING_DIALOG)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.bounding_box.height == 768
	assert banner_node_id is not None
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	found = [(button.name, button.meaning, button.on_screen) for button in layer.buttons]
	assert found == [  # the page's header behind the dialog is left out, though inside its box
		("Alle ablehnen", "reject", False),
		("Alle akzeptieren", "accept", False),
	]


@pytest.mark.browser
async def test_every_control_of_the_banner_iframe_belongs_to_it(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		" srcdoc=\"<p>Wir verwenden Cookies.</p><div style='height: 400px'></div>"
		'<button>Akzeptieren</button><button>Ablehnen</button>"></iframe>'
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	assert banner_node_id is None
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	found = [(button.name, button.on_screen) for button in layer.buttons]
	assert found == [("Akzeptieren", False), ("Ablehnen", False)]


@pytest.mark.browser
async def test_first_layer_inside_an_iframe(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		' srcdoc="<p>Wir verwenden Cookies.</p><button>Akzeptieren</button><button>Ablehnen</button>'
		"<a href='/privacy'>Datenschutz</a>\"></iframe>"
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	assert layer.error is None
	assert layer.read_from == "iframe"
	found = [(button.name, button.meaning) for button in layer.buttons]
	assert found == [("Akzeptieren", "accept"), ("Ablehnen", "reject"), ("Datenschutz", "privacy")]
	assert all(button.frame_url == "about:srcdoc" for button in layer.buttons)
	assert layer.buttons[0].box.y >= 768 - 200  # a box on the page's screen, not inside the iframe


@pytest.mark.browser
async def test_first_layer_in_a_closed_shadow_root(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="host" style="position: fixed; z-index: 10"></div>'
		'<script>document.getElementById("host").attachShadow({ mode: "closed" }).innerHTML = `'
		'<section aria-label="Cookie-Zustimmung" style="position: fixed; bottom: 0; left: 383px; width: 600px;'
		' height: 200px">Wir verwenden Cookies. <button>Alle akzeptieren</button><button>Alle ablehnen</button>'
		'<a href="#" aria-label="Klicken Sie hier, um mehr Auswahlmöglichkeiten anzuzeigen">Mehr Optionen</a>'
		"</section>`;"
		"</script>"
	)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.found_by == "accessibility_tree"
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	meanings = [button.meaning for button in layer.buttons]
	assert meanings == ["accept", "reject", "settings"]


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["open", "closed"])
async def test_buttons_shown_through_the_banners_slot_belong_to_it(
	page: Page, tmp_path: Path, settings: WebComplySettings, mode: str
) -> None:
	await page.set_content(
		"<x-consent><p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button><button>Alle ablehnen</button>"
		f'</x-consent><script>document.querySelector("x-consent").attachShadow({{ mode: "{mode}" }}).innerHTML ='
		' \'<div role="dialog" aria-label="Cookies" style="position: fixed; bottom: 0; left: 0; right: 0;'
		" height: 120px; background: white\"><slot></slot></div>';</script>"
	)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert search.hit.element == 'dialog "Cookies"'
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	assert [(button.name, button.meaning) for button in layer.buttons] == [
		("Alle akzeptieren", "accept"),
		("Alle ablehnen", "reject"),
	]


@pytest.mark.browser
async def test_banner_without_a_reject_label(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="onetrust-banner-sdk" style="position: fixed; bottom: 0; width: 100%; height: 100px">'
		"Wir verwenden Cookies. <button>OK</button> <button>Mehr Optionen</button></div>"
	)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	assert [button.meaning for button in layer.buttons] == ["accept", "settings"]


@pytest.mark.browser
async def test_hidden_banner_is_not_measured(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<div id="onetrust-banner-sdk" style="display: none">Wir verwenden Cookies. <button>Ablehnen</button></div>'
	)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	assert search.hidden_banner is not None
	assert await measure_first_layer(page, search, banner_node_id) == (None, None)


@pytest.mark.browser
async def test_vision_hit_without_located_buttons_is_not_measured(page: Page) -> None:
	await page.set_content("<p>A page</p>")
	hit = BannerHit(
		found_by="llm_vision",
		method="vision",
		element="seen on the screenshot",
		bounding_box=BoundingBox(x=0, y=0, width=1366, height=768),
		text="a cookie banner",
	)
	vision = VisionResult(model="test", prompt_hash="x", prompt="x")
	search = BannerSearch(started_at=datetime.now(UTC), hit=hit, vision=vision)
	layer, _ = await measure_first_layer(page, search, None)
	assert layer is not None
	assert layer.buttons == []
	assert layer.read_from is None
	assert layer.error == "none of the buttons the vision check named was found in the page"


@pytest.mark.browser
async def test_page_gone_is_recorded_not_raised(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(ONETRUST_BANNER)
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	await page.close()
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	assert layer.error is not None
	assert layer.buttons == []


# Sourcepoint: the known tool's selector names the iframe that holds the banner
SOURCEPOINT_IFRAME = (
	'<main>Artikel</main><iframe id="sp_message_iframe_1" style="position: fixed; bottom: 0; width: 800px;'
	' height: 200px; border: 0" srcdoc="<p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button>'
	"<button>Ablehnen</button><a href='#'>Einstellungen</a>\"></iframe>"
)


@pytest.mark.browser
async def test_known_tools_iframe_is_read_as_the_banners_iframe(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(SOURCEPOINT_IFRAME)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	assert search.hit is not None
	assert (search.hit.cmp, search.hit.frame_url) == ("Sourcepoint", "about:srcdoc")
	assert banner_node_id is None
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	assert layer.read_from == "iframe"
	found = [(button.name, button.meaning) for button in layer.buttons]
	assert found == [("Alle akzeptieren", "accept"), ("Ablehnen", "reject"), ("Einstellungen", "settings")]


@pytest.mark.browser
async def test_iframe_buttons_with_a_state_are_kept(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		'<iframe style="position: fixed; bottom: 0; width: 600px; height: 200px; border: 0"'
		' srcdoc="<p>Wir verwenden Cookies.</p><button>Alle akzeptieren</button><button disabled>Ablehnen</button>'
		"<button aria-expanded='true'>Einstellungen</button><button aria-pressed='true'>Statistik</button>\"></iframe>"
	)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	names = [button.name for button in layer.buttons]
	assert names == ["Alle akzeptieren", "Ablehnen", "Einstellungen", "Statistik"]


def code_banner(inner_html: str, banner_attributes: str = "") -> str:
	"""A OneTrust banner with `inner_html` after its text."""
	return (
		f'<div id="onetrust-banner-sdk" {banner_attributes} style="position: fixed; bottom: 0; left: 0; right: 0;'
		f' height: 150px; background: white"><p>Wir verwenden Cookies.</p>{inner_html}</div>'
	)


async def read_found(page: Page, tmp_path: Path, settings: WebComplySettings) -> list[tuple[str, str, str]]:
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, _ = await measure_first_layer(page, search, banner_node_id)
	assert layer is not None
	return [(button.name, button.meaning, button.found_in) for button in layer.buttons]


@pytest.mark.browser
async def test_banner_hidden_from_the_tree_is_read_from_the_page_code(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	buttons = "<button>Alle akzeptieren</button><button>Ablehnen</button><a href='#'>Einstellungen</a>"
	await page.set_content(code_banner(buttons, 'aria-hidden="true"'))
	assert await read_found(page, tmp_path, settings) == [
		("Alle akzeptieren", "accept", "page_code"),
		("Ablehnen", "reject", "page_code"),
		("Einstellungen", "settings", "page_code"),
	]


@pytest.mark.browser
async def test_clickable_elements_without_a_role_are_read_from_the_page_code(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		code_banner(
			"<button>Alle akzeptieren</button>"
			'<div onclick="1">Ablehnen</div>'
			'<span style="cursor: pointer">Cookie-<b>Einstellungen</b></span>'  # its <b> inherits the cursor
			'<span tabindex="0">Mehr erfahren</span>'
			'<label style="cursor: pointer"><input type="checkbox"> Statistik</label>'  # a choice, not an answer
			'<button><span style="cursor: pointer">OK</span></button>'  # the span is the button: counted once
		)
	)
	assert await read_found(page, tmp_path, settings) == [
		("Alle akzeptieren", "accept", "tree"),
		("OK", "accept", "tree"),
		("Ablehnen", "reject", "page_code"),
		("Cookie-Einstellungen", "settings", "page_code"),
		("Mehr erfahren", "other", "page_code"),
	]


@pytest.mark.browser
async def test_page_code_is_not_read_when_the_tree_has_reject_and_settings(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		code_banner(
			"<button>Alle akzeptieren</button><button>Ablehnen</button><button>Einstellungen</button>"
			'<div onclick="1">Partner</div>'
		)
	)
	found = await read_found(page, tmp_path, settings)
	assert [found_in for _, _, found_in in found] == ["tree", "tree", "tree"]


async def find_settings_target(page: Page, tmp_path: Path, settings: WebComplySettings) -> SettingsTarget | None:
	search, banner_node_id = await search_for_banner(page, tmp_path, settings)
	layer, handles = await measure_first_layer(page, search, banner_node_id)
	layer = await describe_settings_target(page, layer, handles, search.hit)
	assert layer is not None
	return layer.settings_target


@pytest.mark.browser
async def test_settings_button_is_described_for_the_settings_layer(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		ONETRUST_BANNER.replace(
			"<button>Cookie-Einstellungen</button>",
			'<button id="onetrust-pc-btn-handler" class="cookie-setting-link">Cookie-Einstellungen</button>',
		)
	)
	target = await find_settings_target(page, tmp_path, settings)
	assert target is not None
	assert (target.role, target.name, target.text) == ("button", "Cookie-Einstellungen", "Cookie-Einstellungen")
	assert (target.frame_name, target.frame_url) == (None, None)
	assert (target.banner_found_by, target.banner_cmp) == ("detector", "OneTrust")
	assert target.banner_selector is not None
	assert (target.tag, target.element_id, target.classes) == (
		"button",
		"onetrust-pc-btn-handler",
		["cookie-setting-link"],
	)
	assert target.href is None


@pytest.mark.parametrize(
	("href", "kept"),
	[
		("https://example.com/cookie-settings", "https://example.com/cookie-settings"),
		("#", None),
		("javascript:void(0)", None),
	],
)
@pytest.mark.browser
async def test_settings_link_keeps_only_a_real_address(
	page: Page, tmp_path: Path, settings: WebComplySettings, href: str, kept: str | None
) -> None:
	await page.set_content(
		ONETRUST_BANNER.replace("<button>Cookie-Einstellungen</button>", f'<a href="{href}">Cookie-Einstellungen</a>')
	)
	target = await find_settings_target(page, tmp_path, settings)
	assert target is not None
	assert (target.role, target.tag, target.href) == ("link", "a", kept)


@pytest.mark.browser
async def test_settings_button_on_the_screen_is_chosen(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(
		ONETRUST_BANNER.replace(
			"<button>Cookie-Einstellungen</button>",
			'<button style="position: absolute; left: -2000px">Einstellungen verwalten</button>'
			"<button>Cookie-Einstellungen</button>",
		)
	)
	target = await find_settings_target(page, tmp_path, settings)
	assert target is not None
	assert target.name == "Cookie-Einstellungen"


@pytest.mark.browser
async def test_no_settings_button_means_no_target(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(ONETRUST_BANNER.replace("<button>Cookie-Einstellungen</button>", ""))
	assert await find_settings_target(page, tmp_path, settings) is None


@pytest.mark.browser
async def test_settings_link_in_an_iframe_names_its_frame(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(SOURCEPOINT_IFRAME)
	await page.wait_for_function("document.querySelector('iframe').contentDocument.body?.innerText")
	target = await find_settings_target(page, tmp_path, settings)
	assert target is not None
	assert (target.role, target.name, target.tag, target.href) == ("link", "Einstellungen", "a", None)
	assert (target.frame_name, target.frame_url) == ("sp_message_iframe_1", "about:srcdoc")
	assert target.banner_cmp == "Sourcepoint"

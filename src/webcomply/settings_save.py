import logging
from collections.abc import Sequence
from pathlib import Path

from playwright.async_api import Frame, Page

from webcomply.accessibility_tree import list_controls
from webcomply.after_reject import WATCH_S, sleep_until
from webcomply.banner_detector import find_child_frame
from webcomply.browser import BrowserSession
from webcomply.button_llm import ButtonAgent, apply_meanings, ask_button_llm
from webcomply.clicker import click_button
from webcomply.config import ScannerSetup
from webcomply.consent_records import read_consent_records
from webcomply.navigator import ButtonHandle, ElementRef, list_frame_controls, place_buttons
from webcomply.records import BannerButton, BoundingBox, SettingsLayer
from webcomply.snapshot import save_screenshot, take_network_snapshot
from webcomply.urls import find_site_domain
from webcomply.writer import AFTER_SAVE_SCREENSHOT, SAVE_NOT_CLICKED_SCREENSHOT

log = logging.getLogger(__name__)

MAX_ASKED = 30  # buttons sent to the button LLM at most (a settings page can hold the site's whole menu)
NO_SAVE = "no save button in the settings layer"

type ControlsBefore = frozenset[tuple[int, str]]  # the page's controls before the settings click: DOM node, name


async def read_frame_buttons(page: Page, frame: Frame) -> list[ButtonHandle]:
	"""The named buttons and links of a frame, each once, with its
	meaning, whether it is on the screen, and its element: the
	accessibility tree in the page (closed shadow roots included),
	the snapshot in an iframe."""
	controls: Sequence[tuple[BannerButton, ElementRef]]
	if frame == page.main_frame:
		cdp = await page.context.new_cdp_session(page)
		try:
			controls = await list_controls(cdp)
		finally:
			await cdp.detach()
	else:
		controls = await list_frame_controls(frame)
	size = page.viewport_size or {"width": 0, "height": 0}
	viewport = BoundingBox(x=0, y=0, width=size["width"], height=size["height"])
	return place_buttons(controls, viewport, None if frame == page.main_frame else frame.url)


def find_layer_frame(page: Page, layer: SettingsLayer) -> Frame | None:
	"""Where the layer opened: the page (a dialog in it, or the page a
	link led to), else the iframe it is in."""
	if layer.opened_as == "navigation" or layer.layer_frame_url is None:
		return page.main_frame
	return find_child_frame(page, {"name": "", "src": layer.layer_frame_url})


async def list_layer_buttons(page: Page, layer: SettingsLayer, controls_before: ControlsBefore) -> list[ButtonHandle]:
	"""The layer's buttons: for a dialog in the page, the buttons that
	came with it (no element with the same name there before the
	settings click); in an iframe or on the page a link led to, all of
	them."""
	frame = find_layer_frame(page, layer)
	if frame is None:
		return []
	handles = await read_frame_buttons(page, frame)
	if layer.opened_as != "dialog" or frame != page.main_frame:
		return handles
	buttons = [handle for handle in handles if handle.button.role == "button"]
	return [handle for handle in buttons if (handle.element, handle.button.name) not in controls_before]


async def ask_for_save(
	layer: SettingsLayer, handles: list[ButtonHandle], agent: ButtonAgent | None
) -> tuple[SettingsLayer, ButtonHandle | None]:
	"""The button LLM on the layer's buttons no list knew or that
	several share the save meaning: the one it calls save, when it
	calls exactly one so. Accept all and reject all are never asked
	about, so they can't become save."""
	asked = handles[:MAX_ASKED]
	buttons = [handle.button for handle in asked]
	unsure = {number for number, button in enumerate(buttons, start=1) if button.meaning in ("other", "save")}
	if agent is None or not unsure:
		return layer, None
	button_call = await ask_button_llm(agent, buttons, unsure, "")
	answered = apply_meanings(buttons, button_call)
	layer = layer.model_copy(update={"save_llm": button_call})
	saves = [ButtonHandle(button, handle.element) for button, handle in zip(answered, asked, strict=True)]
	saves = [handle for handle in saves if handle.button.meaning == "save"]
	if len(saves) != 1:
		return layer, None
	return layer.model_copy(update={"save_found_by": "llm"}), saves[0]


async def find_save_button(
	page: Page, layer: SettingsLayer, controls_before: ControlsBefore, agent: ButtonAgent | None
) -> tuple[SettingsLayer, ButtonHandle | None]:
	"""The layer's "Save": the one button the save list knows, or the
	one of several on the screen; else the button LLM's choice. None:
	no save button."""
	handles = await list_layer_buttons(page, layer, controls_before)
	saves = [handle for handle in handles if handle.button.meaning == "save"]
	shown = [handle for handle in saves if handle.button.on_screen]
	if len(saves) == 1 or len(shown) == 1:
		chosen = saves[0] if len(saves) == 1 else shown[0]
		return layer.model_copy(update={"save_found_by": "labels"}), chosen
	return await ask_for_save(layer, handles, agent)


async def run_save_test(
	session: BrowserSession,
	layer: SettingsLayer,
	controls_before: ControlsBefore,
	setup: ScannerSetup,
	scan_dir: Path,
) -> SettingsLayer:
	"""Node 8d-3: click "Save" in the opened layer without changing
	anything, then the `after_save` snapshot 5 s later (its requests
	from the click on) and the consent records the tools stored; a
	click that can't be made leaves a screenshot instead. Never
	clicks accept all or reject all."""
	page = session.page
	layer, handle = await find_save_button(page, layer, controls_before, setup.button_agent)
	if handle is None:
		return layer.model_copy(update={"error": NO_SAVE})
	session.recorder.end_window()  # after_save's requests start at the click; the HAR keeps the earlier ones
	action = await click_button(page, handle)
	layer = layer.model_copy(update={"save_click": action})
	timeout_s = setup.settings.timeout_s
	if not action.clicked:
		screenshot, _ = await save_screenshot(page, scan_dir, SAVE_NOT_CLICKED_SCREENSHOT, timeout_s)
		update = {"save_click_screenshot": screenshot, "error": f"save not clicked: {action.error}"}
		return layer.model_copy(update=update)

	await sleep_until(action.at, WATCH_S)
	site = find_site_domain(page.url)
	after_save = await take_network_snapshot(session, "after_save", site, scan_dir, AFTER_SAVE_SCREENSHOT, timeout_s)
	records = await read_consent_records(page, after_save.cookies)
	return layer.model_copy(update={"after_save": after_save, "consent_records": records})


def log_save_test(layer: SettingsLayer) -> None:
	"""One line for the user about the save test."""
	if layer.save_click is None or not layer.save_click.clicked:
		return
	tools = ", ".join(record.tool for record in layer.consent_records) or "none"
	log.info(
		"settings layer: '%s' clicked (found by %s); consent records: %s",
		layer.save_click.target,
		layer.save_found_by,
		tools,
	)

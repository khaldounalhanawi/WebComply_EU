import asyncio
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from playwright.async_api import Browser, Frame, Page, Request
from playwright.async_api import Error as PlaywrightError

from webcomply.accessibility_tree import read_tree
from webcomply.banner_detector import find_banner, find_child_frame
from webcomply.browser import BrowserSession
from webcomply.clicker import click_button
from webcomply.cmp_rules import CmpRules
from webcomply.config import ScannerSetup
from webcomply.gate import check_validity
from webcomply.loader import load_site, wait_for_state
from webcomply.navigator import (
	SNAPSHOT_TIMEOUT_MS,
	ButtonHandle,
	pick_button,
	read_layer,
	read_target_element,
)
from webcomply.records import (
	FirstLook,
	NavAction,
	ScanRecord,
	SettingsLayer,
	SettingsTarget,
)
from webcomply.settings_save import ControlsBefore, log_save_test, read_frame_buttons, run_save_test
from webcomply.snapshot import save_screenshot, take_snapshot
from webcomply.urls import check_page_address, is_local_host
from webcomply.writer import SETTINGS_HAR_PREFIX, SETTINGS_LAYER_SCREENSHOT, save_downloads

log = logging.getLogger(__name__)

MATCH_POLL_S = 0.5  # like the banner search's checks
LAYER_WAIT_S = 3.0
LAYER_POLL_S = 0.25
LAYER_SETTLE_S = 0.5  # layers often slide or fade in: the screenshot waits for that
MIN_IFRAME_AREA = 100 * 100  # in CSS pixels: a smaller new iframe is a tracker or an ad, not a layer
# The controls a visitor can choose: when they change, a layer opened. Links are left out, as a page's own teasers
# and tickers change them all the time.
LAYER_ROLES = ("dialog", "alertdialog", "checkbox", "switch", "radio", "tab", "button")
LAYER_LINE = re.compile(r"^\s*- (?:dialog|alertdialog|checkbox|switch|radio|tab|button)\b.*$", re.MULTILINE)
NOT_REACHED = "settings layer not reached: "


class LayerOpened(NamedTuple):
	"""What a click on the settings button opened."""

	kind: Literal["dialog", "iframe", "navigation", "none"]
	frame_url: str | None  # the iframe the layer is in; None: the page itself
	controls_before: ControlsBefore = frozenset()


def find_button_frame(page: Page, frame_name: str | None, frame_url: str | None) -> Frame | None:
	"""The page, or the iframe with this name, else this address."""
	if frame_url is None:
		return page.main_frame
	return find_child_frame(page, {"name": frame_name or "", "src": frame_url})


async def list_matches(page: Page, target: SettingsTarget) -> list[ButtonHandle]:
	"""The controls in the target's frame with its exact role and
	name, each with its element (in the page: closed shadow roots
	included)."""
	frame = find_button_frame(page, target.frame_name, target.frame_url)
	if frame is None:
		return []
	buttons = await read_frame_buttons(page, frame)
	return [handle for handle in buttons if (handle.button.role, handle.button.name) == (target.role, target.name)]


async def wait_for_matches(page: Page, target: SettingsTarget, wait_s: float) -> list[ButtonHandle]:
	"""`list_matches`, again every 0.5 s until some appear or `wait_s`
	has passed (banners load late). A check that fails while the page
	is still open (it was navigating) counts as none."""
	deadline = time.monotonic() + wait_s
	while True:
		try:
			matches = await list_matches(page, target)
		except PlaywrightError as error:
			if page.is_closed():
				raise
			log.debug("settings button not checked: %s", error.message)
			matches = []
		if matches or time.monotonic() >= deadline:
			return matches
		await asyncio.sleep(MATCH_POLL_S)


async def choose_match(page: Page, target: SettingsTarget, matches: list[ButtonHandle]) -> ButtonHandle | None:
	"""One match: it. Several (e.g. a footer link with the same name):
	those whose id and classes are still the recorded ones, then the
	one on the screen. None: none, or still more than one."""
	if len(matches) <= 1:
		return matches[0] if matches else None
	alike = []
	for handle in matches:
		try:
			found = await read_target_element(page, handle.element)
		except PlaywrightError:
			continue
		if found.get("element_id") == target.element_id and found.get("classes") == target.classes:
			alike.append(handle)
	pool = alike or matches
	if len(pool) == 1:
		return pool[0]
	on_screen = [handle for handle in pool if handle.button.on_screen]
	return on_screen[0] if len(on_screen) == 1 else None


async def find_by_full_search(page: Page, cmp_rules: CmpRules | None) -> ButtonHandle | None:
	"""The fallback: one check of the banner search, heavy steps
	included, then 8a's reading of its first layer; its settings
	button."""
	cdp = await page.context.new_cdp_session(page)
	try:
		found = await find_banner(page, cdp, deep=True, cmp_rules=cmp_rules)
	finally:
		await cdp.detach()
	if found is None:
		return None
	_, handles = await read_layer(page, found.hit, None, found.node)
	return None if handles is None else pick_button(handles.buttons, "settings")


async def find_settings_button(
	page: Page, target: SettingsTarget, setup: ScannerSetup
) -> tuple[ButtonHandle | None, Literal["recorded", "full_search"] | None]:
	"""The settings button in the fresh context, and how it was found:
	by its recorded role and name, else by the full search."""
	matches = await wait_for_matches(page, target, setup.settings.banner_long_wait_s)
	chosen = await choose_match(page, target, matches)
	if chosen is not None:
		button = chosen.button.model_copy(update={"meaning": "settings"})
		return ButtonHandle(button, chosen.element), "recorded"
	problem = "not unique" if matches else "not found"
	log.info("settings layer: the recorded button was %s; searching for the banner again", problem)
	found = await find_by_full_search(page, setup.cmp_rules)
	return found, "full_search" if found is not None else None


async def read_layer_state(page: Page, frame: Frame) -> tuple[str, ControlsBefore]:
	"""The controls a visitor can choose in `frame`, one per line, to
	see whether a click opened a layer: the accessibility tree in the
	page (closed shadow roots included), the snapshot in an iframe.
	Also, in the page, each one's DOM node and name (none in an
	iframe)."""
	if frame != page.main_frame:
		snapshot = await frame.locator("body").aria_snapshot(timeout=SNAPSHOT_TIMEOUT_MS)
		return "\n".join(match.group(0).strip() for match in LAYER_LINE.finditer(snapshot)), frozenset()
	cdp = await page.context.new_cdp_session(page)
	try:
		nodes = await read_tree(cdp)
	finally:
		await cdp.detach()
	controls = [node for node in nodes.values() if node.role in LAYER_ROLES and not node.ignored]
	lines = [f"{node.role} {node.name}" for node in controls]
	pairs = frozenset((node.backend_id, node.name) for node in controls if node.backend_id is not None)
	return "\n".join(lines), pairs


async def find_new_iframe(page: Page, before: set[Frame]) -> Frame | None:
	"""An iframe of the page that was not there before and is big
	enough to hold a layer."""
	for frame in page.frames:
		if frame in before or frame.parent_frame != page.main_frame or frame.is_detached():
			continue
		try:
			element = await frame.frame_element()
			box = await element.bounding_box()
		except PlaywrightError:
			continue
		if box is not None and box["width"] * box["height"] >= MIN_IFRAME_AREA:
			return frame
	return None


async def wait_for_layer(
	page: Page, frame: Frame, before: tuple[str, set[Frame]], navigated: asyncio.Event, timeout_s: float
) -> LayerOpened:
	"""What the click opened, checked every 0.25 s for up to 3 s: a
	new page, a new iframe, or changed controls in the button's frame
	(a new or grown dialog or banner). `before`: the controls and
	frames right before the click."""
	before_state, before_frames = before
	deadline = time.monotonic() + LAYER_WAIT_S
	while time.monotonic() < deadline:
		await asyncio.sleep(LAYER_POLL_S)
		if navigated.is_set():
			await wait_for_state(page, "load", timeout_s)
			return LayerOpened("navigation", None)
		try:
			iframe = await find_new_iframe(page, before_frames)
			if iframe is not None:
				await asyncio.sleep(LAYER_SETTLE_S)
				return LayerOpened("iframe", iframe.url)
			if frame.is_detached():
				continue
			state, _ = await read_layer_state(page, frame)
			if state != before_state:
				await asyncio.sleep(LAYER_SETTLE_S)
				return LayerOpened("dialog", None if frame == page.main_frame else frame.url)
		except PlaywrightError as error:
			log.debug("settings layer not checked: %s", error.message)  # the page was navigating
	return LayerOpened("none", None)


async def click_and_watch(page: Page, handle: ButtonHandle, timeout_s: float) -> tuple[NavAction, LayerOpened | None]:
	"""Click the settings button the way 8b clicks (with its check
	that the click reaches it) and wait for what it opens; None when
	the click was not made."""
	frame = find_button_frame(page, None, handle.button.frame_url) or page.main_frame
	before_state, controls_before = await read_layer_state(page, frame)
	before = (before_state, set(page.frames))
	navigated = asyncio.Event()

	def note_navigation(request: Request) -> None:
		if request.is_navigation_request() and request.frame == page.main_frame:
			navigated.set()

	page.on("request", note_navigation)
	try:
		action = await click_button(page, handle)
		opened = await wait_for_layer(page, frame, before, navigated, timeout_s) if action.clicked else None
	finally:
		page.remove_listener("request", note_navigation)
	if opened is None:
		return action, None
	return action, opened._replace(controls_before=controls_before)


async def open_layer(page: Page, layer: SettingsLayer, setup: ScannerSetup) -> tuple[SettingsLayer, ControlsBefore]:
	"""Find the settings button again and click it, or keep the page
	its link led to; `error` when the layer was not reached. Also the
	page's controls (DOM node, name) right before the click (none
	without a click, or for a button in an iframe)."""
	if layer.target.href is not None:
		return layer.model_copy(update={"matched_by": "href", "opened_as": "navigation"}), frozenset()
	handle, matched_by = await find_settings_button(page, layer.target, setup)
	if handle is None:
		return layer.model_copy(update={"error": NOT_REACHED + "the settings button was not found again"}), frozenset()
	action, opened = await click_and_watch(page, handle, setup.settings.timeout_s)
	layer = layer.model_copy(update={"matched_by": matched_by, "click": action})
	if opened is None:
		return layer.model_copy(update={"error": NOT_REACHED + (action.error or "the click was not made")}), frozenset()
	update = {"opened_as": opened.kind, "layer_frame_url": opened.frame_url}
	return layer.model_copy(update=update), opened.controls_before


async def reach_settings_layer(
	session: BrowserSession, look: FirstLook, layer: SettingsLayer, setup: ScannerSetup, scan_dir: Path
) -> SettingsLayer:
	"""In the fresh context: the gate's plain checks (V1–V4, no LLM;
	not valid: not reached, no human step), then the layer opened, its
	screen kept, and the save test (8d-3)."""
	settings = setup.settings
	await take_snapshot(session, look, settings)
	gate = check_validity(look)
	layer = layer.model_copy(update={"final_url": look.final_url, "status": look.status, "gate": gate})
	if gate.status != "valid":
		return layer.model_copy(update={"error": NOT_REACHED + gate.reason})

	layer, controls_before = await open_layer(session.page, layer, setup)
	screenshot_file, error = await save_screenshot(
		session.page, scan_dir, SETTINGS_LAYER_SCREENSHOT, settings.timeout_s
	)
	layer = layer.model_copy(update={"screenshot_file": screenshot_file, "error": layer.error or error})
	if layer.error is not None or layer.opened_as in (None, "none"):
		return layer
	return await run_save_test(session, layer, controls_before, setup, scan_dir)


async def open_settings_layer(browser: Browser, record: ScanRecord, setup: ScannerSetup) -> SettingsLayer | None:
	"""Node 8d: after the reject path's context has closed and a pause,
	open the settings layer from 8a's description of its button, in a
	fresh context with its own HAR, then click "Save" there without
	changing anything (8d-3); never accept all or reject all. None
	when the first layer had no settings button."""
	target = record.first_layer.settings_target if record.first_layer is not None else None
	if target is None:
		return None
	settings = setup.settings
	log.info("settings layer: pausing %gs, then loading the site again in a fresh context", settings.pause_s)
	await asyncio.sleep(settings.pause_s)
	url = target.href or record.url
	layer = SettingsLayer(target=target, started_at=datetime.now(UTC), loaded_url=url)
	start_host = urlsplit(record.url).hostname or ""
	refused = check_page_address(url, is_local_host(start_host))
	if refused is not None:
		layer = layer.model_copy(update={"error": NOT_REACHED + refused})
		log_settings_layer(layer)
		return layer

	session, look = await load_site(browser, url, settings, record.scan_dir, SETTINGS_HAR_PREFIX)
	try:
		layer = await reach_settings_layer(session, look, layer, setup, record.scan_dir)
	except PlaywrightError as error:
		layer = layer.model_copy(update={"error": NOT_REACHED + error.message.splitlines()[0]})
	finally:
		await save_downloads(session.recorder, record.scan_dir, SETTINGS_HAR_PREFIX)
		await session.close()  # also writes this context's HAR
	extras = {"har_file": look.har_file, "downloads": session.recorder.downloads, "popups": session.popups.popups}
	layer = layer.model_copy(update=extras)
	log_settings_layer(layer)
	return layer


def log_settings_layer(layer: SettingsLayer) -> None:
	"""One line for the user about the settings layer."""
	if layer.error is not None:
		log.warning("%s", layer.error)
	elif layer.opened_as == "none":
		log.warning("settings layer: the settings button was clicked, but nothing opened within 3 s")
	else:
		log.info("settings layer opened (%s; button found: %s)", layer.opened_as, layer.matched_by)
	log_save_test(layer)

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, NamedTuple

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Locator, Page

from webcomply.accessibility_tree import list_code_controls, list_controls, list_descendants, run_on_node
from webcomply.banner_scripts import READ_TARGET_JS
from webcomply.banner_words import (
	ACCEPT_LABELS,
	LABEL_ENDS,
	PRIVACY_LABELS,
	REJECT_LABELS,
	SAVE_LABELS,
	SETTINGS_LABELS,
)
from webcomply.records import (
	BannerButton,
	BannerHit,
	BannerSearch,
	BoundingBox,
	ButtonMeaning,
	FirstLayer,
	LayerButton,
	SettingsTarget,
	VisionResult,
)

log = logging.getLogger(__name__)

# What reaches an element again on the open page: in the page, its DOM node's backend ID in Chromium's tree; in an
# iframe, a Playwright locator.
ElementRef = int | Locator


class ButtonHandle(NamedTuple):
	"""A first-layer button and the live reference to its element."""

	button: LayerButton
	element: ElementRef


@dataclass
class LayerHandles:
	"""Live references to the first layer on the open page, so the
	steps after 8a (10a, 8b) act on the elements 8a found. In memory
	only: never written to the record."""

	frame: Frame
	frame_url: str | None  # None: the page itself
	banner_box: BoundingBox
	banner_node_id: int | None  # backend ID of the banner's DOM node in the page; None in an iframe or for a vision hit
	buttons: list[ButtonHandle]  # in the order of `FirstLayer.buttons`


LABELS: list[tuple[ButtonMeaning, re.Pattern[str]]] = [
	("reject", re.compile("|".join(REJECT_LABELS))),
	("save", re.compile("|".join(SAVE_LABELS))),
	("settings", re.compile("|".join(SETTINGS_LABELS))),
	("accept", re.compile("|".join(ACCEPT_LABELS))),
	("privacy", re.compile("|".join(PRIVACY_LABELS))),
]
# `- button "Ablehnen" [disabled]: Ablehnen`: role, name, states such as [disabled] / [expanded] / [pressed], text
SNAPSHOT_CONTROL = re.compile(r'^\s*- (button|link) "((?:[^"\\]|\\.)*)"(?: \[[^\]]*\])*(?::(?: (.+))?)?$', re.MULTILINE)
SNAPSHOT_TIMEOUT_MS = 5000
LOCATE_TIMEOUT_MS = 1000  # per element: reading the box of an element that is already there
LOGGED_MEANINGS = ("reject", "accept", "settings", "save", "privacy")


def read_meaning(name: str, text: str = "") -> ButtonMeaning:
	"""What a button or link does, from the label lists: by the text
	it shows, by its accessible name only when it shows none (an
	icon); `other` when no list knows it."""
	label = text if text.strip(LABEL_ENDS) else name
	cleaned = " ".join(label.lower().replace("’", "'").split()).strip(LABEL_ENDS)
	for meaning, pattern in LABELS:
		if cleaned and pattern.search(cleaned):
			return meaning
	return "other"


def read_quoted(text: str) -> str:
	"""A name as the accessibility snapshot quotes it, unescaped; as
	written when it isn't valid JSON."""
	try:
		return json.loads(f'"{text}"')
	except ValueError:
		return text


async def list_frame_controls(frame: Frame) -> list[tuple[BannerButton, Locator]]:
	"""The named buttons and links of an iframe, each with its
	locator, read from its accessibility snapshot and found by role
	and exact name for their boxes. A control with no box is left
	out."""
	snapshot = await frame.locator("body").aria_snapshot(timeout=SNAPSHOT_TIMEOUT_MS)
	controls = []
	seen = set()
	for match in SNAPSHOT_CONTROL.finditer(snapshot):
		role: Literal["button", "link"] = "button" if match.group(1) == "button" else "link"
		name = read_quoted(match.group(2))
		text = match.group(3) or ""
		if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
			text = read_quoted(text[1:-1])
		if (role, name) in seen:
			continue
		seen.add((role, name))
		locator = frame.get_by_role(role, name=name, exact=True).first
		box = await locator.bounding_box(timeout=LOCATE_TIMEOUT_MS)
		if box is not None:
			controls.append((BannerButton(role=role, name=name, box=BoundingBox(**box), text=text), locator))
	return controls


def holds_middle(area: BoundingBox, box: BoundingBox) -> bool:
	"""Whether the middle of `box` lies inside `area`."""
	middle_x = box.x + box.width / 2
	middle_y = box.y + box.height / 2
	return area.x <= middle_x <= area.x + area.width and area.y <= middle_y <= area.y + area.height


def place_buttons(
	controls: Sequence[tuple[BannerButton, ElementRef]], viewport: BoundingBox, frame_url: str | None
) -> list[ButtonHandle]:
	"""The banner's controls, each once, with its meaning, whether it
	is on the screen, and its element."""
	handles = []
	seen = set()
	for control, element in controls:
		key = (control.role, control.name, control.box.x, control.box.y)
		if key in seen:
			continue
		seen.add(key)
		button = LayerButton(
			role=control.role,
			name=control.name,
			text=control.text,
			meaning=read_meaning(control.name, control.text),
			box=control.box,
			on_screen=holds_middle(viewport, control.box),
			frame_url=frame_url,
			found_in=control.found_in,
		)
		handles.append(ButtonHandle(button, element))
	return handles


def find_banner_frame(page: Page, hit: BannerHit, vision: VisionResult | None) -> tuple[Frame | None, str | None]:
	"""The frame the banner is in, with its URL (None for the page
	itself); a vision hit is in the frame of its first located
	button. The frame is None when that iframe is gone."""
	frame_url = hit.frame_url

	if vision is not None and vision.buttons_found:
		frame_url = vision.buttons_found[0].frame_url
	if frame_url is None:
		return page.main_frame, None

	for frame in page.frames:
		if frame.url == frame_url and not frame.is_detached():
			return frame, frame_url

	return None, frame_url


async def list_page_controls(
	page: Page, banner_node_id: int | None, banner_box: BoundingBox
) -> list[tuple[BannerButton, int]]:
	"""The page's named buttons and links inside the banner, with
	their DOM nodes: those inside the banner's DOM node (closed shadow
	roots too), on the screen or not, and when they hold no reject or
	no settings button, the clickable elements the tree misses;
	without a DOM node (a vision hit), those whose middle is inside
	its box."""
	cdp = await page.context.new_cdp_session(page)
	try:
		controls = await list_controls(cdp)
		if banner_node_id is None:
			return [(button, node) for button, node in controls if holds_middle(banner_box, button.box)]
		inside = await list_descendants(cdp, banner_node_id)
		found = [(button, node) for button, node in controls if node in inside]
		meanings = {read_meaning(button.name, button.text) for button, _ in found}
		if not {"reject", "settings"} <= meanings:
			found += await list_code_controls(cdp, banner_node_id, {node for _, node in found})
	finally:
		await cdp.detach()
	return found


async def read_layer(
	page: Page, hit: BannerHit, vision: VisionResult | None, banner_node_id: int | None
) -> tuple[FirstLayer, LayerHandles | None]:
	"""The banner's first layer: its controls from the page's
	accessibility tree, or every control of the banner's iframe; with
	the live references to them (None when the iframe is gone)."""
	controls: Sequence[tuple[BannerButton, ElementRef]]
	read_from: Literal["page_tree", "iframe"]
	measured_at = datetime.now(UTC)

	frame, frame_url = find_banner_frame(page, hit, vision)
	if frame is None:
		return FirstLayer(measured_at=measured_at, error=f"the banner's iframe is gone: {frame_url}"), None

	if frame == page.main_frame:
		controls = await list_page_controls(page, banner_node_id, hit.bounding_box)
		read_from = "page_tree"
	else:
		controls = await list_frame_controls(frame)
		read_from = "iframe"

	size = page.viewport_size or {"width": 0, "height": 0}
	viewport = BoundingBox(x=0, y=0, width=size["width"], height=size["height"])
	buttons = place_buttons(controls, viewport, frame_url)
	layer = FirstLayer(measured_at=measured_at, read_from=read_from, buttons=[handle.button for handle in buttons])
	handles = LayerHandles(
		frame=frame, frame_url=frame_url, banner_box=hit.bounding_box, banner_node_id=banner_node_id, buttons=buttons
	)

	return layer, handles


async def measure_first_layer(
	page: Page, search: BannerSearch, banner_node_id: int | None
) -> tuple[FirstLayer | None, LayerHandles | None]:
	"""Node 8a: the buttons and links inside the banner on the screen
	(`banner_node_id`: its DOM node in the page, from the search), with
	what each one does, before any click; with the live references to
	them for 10a and 8b (None when the layer could not be read). Both
	None when no banner is on the screen."""
	handles = None
	hit = search.hit
	if hit is None:
		return None, None

	unlocated = search.vision is None or not search.vision.buttons_found
	if hit.found_by == "llm_vision" and unlocated:
		layer = FirstLayer(
			measured_at=datetime.now(UTC),
			error="none of the buttons the vision check named was found in the page",
		)
	else:
		try:
			layer, handles = await read_layer(page, hit, search.vision, banner_node_id)
		except PlaywrightError as error:
			layer = FirstLayer(measured_at=datetime.now(UTC), error=error.message)

	log_first_layer(layer)
	return layer, handles


def pick_button(buttons: list[ButtonHandle], meaning: ButtonMeaning) -> ButtonHandle | None:
	"""The button with `meaning` to act on: the first one on the
	screen, else the first one; None when there is none."""
	matching = [handle for handle in buttons if handle.button.meaning == meaning]
	on_screen = [handle for handle in matching if handle.button.on_screen]
	if on_screen:
		return on_screen[0]
	return matching[0] if matching else None


async def read_target_element(page: Page, element: ElementRef) -> dict[str, Any]:
	"""Tag, id, classes and real link of a button's element; empty
	when it is gone from the page."""
	if isinstance(element, Locator):
		return await element.evaluate(READ_TARGET_JS, timeout=LOCATE_TIMEOUT_MS)
	cdp = await page.context.new_cdp_session(page)
	try:
		found = await run_on_node(cdp, element, READ_TARGET_JS)
	finally:
		await cdp.detach()
	return found or {}


async def describe_settings_target(
	page: Page, layer: FirstLayer | None, handles: LayerHandles | None, hit: BannerHit | None
) -> FirstLayer | None:
	"""8d's start: the first layer with its settings button described
	(the first one on the screen, else the first), so the settings
	layer can be opened again in a fresh context; unchanged when there
	is none."""
	if layer is None or handles is None or hit is None:
		return layer
	settings = pick_button(handles.buttons, "settings")
	if settings is None:
		log.info("no settings button on the first layer: the settings layer is not checked")
		return layer

	button, element = settings
	in_iframe = handles.frame != page.main_frame
	try:
		found = await read_target_element(page, element)
	except PlaywrightError:
		found = {}
	target = SettingsTarget(
		role=button.role,
		name=button.name,
		text=button.text,
		frame_name=handles.frame.name if in_iframe else None,
		frame_url=handles.frame_url,
		banner_found_by=hit.found_by,
		banner_cmp=hit.cmp,
		banner_selector=hit.selector,
		**found,
	)
	log.info("settings button for the settings layer: %s '%s'", target.role, target.name)
	return layer.model_copy(update={"settings_target": target})


def log_first_layer(layer: FirstLayer) -> None:
	"""One line for the user about the banner's first layer."""
	if layer.error is not None:
		log.warning("first layer not measured: %s", layer.error)
		return
	names: dict[str, str] = {}
	for button in layer.buttons:
		names.setdefault(button.meaning, button.name)
	parts = [f"{meaning} '{names[meaning]}'" for meaning in LOGGED_MEANINGS if meaning in names]
	known = ", ".join(parts) or "none with a known label"
	log.info("first layer: %d buttons and links; %s", len(layer.buttons), known)
	from_code = sum(button.found_in == "page_code" for button in layer.buttons)
	if from_code:
		log.info("first layer: %d of them only in the page code, not buttons in the accessibility tree", from_code)
	if "reject" not in names:
		log.warning("first layer: no reject button found by its label")

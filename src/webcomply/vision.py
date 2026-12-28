import logging
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from webcomply.records import (
	BannerHit,
	BannerSearch,
	BoundingBox,
	ButtonFound,
	ButtonSeen,
	FirstLook,
	VisionAnswer,
	VisionResult,
)
from webcomply.snapshot import take_screenshot
from webcomply.vision_llm import TreeText, VisionAgent, ask_vision_llm, read_png_size
from webcomply.writer import VISION_SCREENSHOT, write_screenshot

log = logging.getLogger(__name__)

NOT_CONFIRMED = "no banner found, not confirmed; a human checks the screenshot"
LOCATE_TIMEOUT_MS = 1000  # per element: reading the box of an element that is already there
MAX_MATCHES = 5  # elements with the same role and name looked at per frame


def read_trees(search: BannerSearch, scan_dir: Path) -> list[TreeText]:
	"""The accessibility files the banner search saved, in their order
	(the page first)."""
	trees = []
	for entry in search.accessibility_files:
		text = (scan_dir / entry.file).read_text(encoding="utf-8")
		trees.append(TreeText(entry.file, text))
	return trees


def list_buttons(answer: VisionAnswer) -> list[tuple[str, ButtonSeen]]:
	"""The buttons the model named, with their role (accept, reject,
	settings)."""
	named = {"accept": answer.accept, "reject": answer.reject, "settings": answer.settings}
	return [(role, button) for role, button in named.items() if button is not None]


async def find_in_frame(frame: Frame, name: str, viewport: BoundingBox) -> BoundingBox | None:
	"""The box of the first button or link in `frame` with exactly
	this accessible name that is on the screen."""
	for locator in (
		frame.get_by_role("button", name=name, exact=True),
		frame.get_by_role("link", name=name, exact=True),
	):
		count = await locator.count()
		for index in range(min(count, MAX_MATCHES)):
			box = await locator.nth(index).bounding_box(timeout=LOCATE_TIMEOUT_MS)
			if box is None or box["width"] <= 0 or box["height"] <= 0:
				continue
			inside = box["x"] < viewport.width and box["y"] < viewport.height
			if inside and box["x"] + box["width"] > 0 and box["y"] + box["height"] > 0:
				return BoundingBox(**box)
	return None


async def locate_buttons(page: Page, answer: VisionAnswer, size: tuple[int, int]) -> list[ButtonFound]:
	"""The named buttons of a consent banner, found in the page (and
	its iframes) by role and exact name, with their real boxes. A
	button without a name, or not found, is left out: its box stays
	the model's."""
	found = []
	width, height = size
	viewport = BoundingBox(x=0, y=0, width=width, height=height)
	for role, button in list_buttons(answer):
		if button.name is None:
			continue
		for frame in page.frames:
			try:
				box = await find_in_frame(frame, button.name, viewport)
			except PlaywrightError as error:  # a frame that is gone or navigating
				log.debug("button %r not looked up in %s: %s", button.name, frame.url, error.message)
				continue
			if box is not None:
				frame_url = None if frame == page.main_frame else frame.url
				found.append(
					ButtonFound.model_validate({"role": role, "name": button.name, "box": box, "frame_url": frame_url})
				)
				break
	return found


def build_vision_hit(answer: VisionAnswer, found: list[ButtonFound], size: tuple[int, int]) -> BannerHit:
	"""A `BannerHit` for a banner only the vision check saw: its box
	spans the named buttons (real boxes where found, else the model's;
	the whole screenshot when none), its text is the model's
	`seen`."""
	boxes = {role: button.box for role, button in list_buttons(answer)}
	boxes.update({button.role: button.box for button in found})
	width, height = size
	box = BoundingBox(x=0, y=0, width=width, height=height)
	if boxes:
		left = min(entry.x for entry in boxes.values())
		top = min(entry.y for entry in boxes.values())
		right = max(entry.x + entry.width for entry in boxes.values())
		bottom = max(entry.y + entry.height for entry in boxes.values())
		box = BoundingBox(x=left, y=top, width=right - left, height=bottom - top)
	return BannerHit(
		found_by="llm_vision", method="vision", element="seen on the screenshot", bounding_box=box, text=answer.seen
	)


def log_vision(vision: VisionResult) -> None:
	"""One line for the user about what the vision check said."""
	answer = vision.answer
	if answer is None:
		log.warning("vision check not available (%s): %s", vision.error, NOT_CONFIRMED)
		return
	said = f"{answer.verdict} ({answer.short_reason})"
	if vision.unsure == "tree_disagrees":
		log.warning(
			"vision check saw no consent banner, but the page code has one (%s); %s", vision.tree_hint, NOT_CONFIRMED
		)
	elif vision.unsure is not None:
		log.warning("vision check not sure (%s): said %s; %s", vision.unsure, said, NOT_CONFIRMED)
	elif answer.verdict == "consent_banner":
		parts = []
		found = {button.role for button in vision.buttons_found}
		for role, button in list_buttons(answer):
			where = " (found in the page)" if role in found else ""
			parts.append(f"{role} '{button.label}'{where}")
		log.info("banner found by llm vision: %s; buttons: %s", answer.seen, ", ".join(parts) or "none named")
	elif answer.verdict == "error_page":
		log.warning("vision check: error page (%s)", answer.short_reason)
	else:
		log.info("vision check: no consent banner (%s; seen: %s)", answer.short_reason, answer.seen)


async def note_vision_banner(
	page: Page, search: BannerSearch, vision: VisionResult, screenshot: bytes, started: datetime
) -> None:
	"""A sure consent banner becomes the search's hit, with its named
	buttons looked up in the page."""
	answer = vision.answer
	if vision.unsure is not None or answer is None or answer.verdict != "consent_banner":
		return
	size = read_png_size(screenshot)
	vision.buttons_found = await locate_buttons(page, answer, size)
	search.hit = build_vision_hit(answer, vision.buttons_found, size)
	search.found_after_s = round((started - search.started_at).total_seconds(), 1)
	search.phase = "vision"
	search.screenshot_file = vision.screenshot_file


async def run_vision_check(
	page: Page, search: BannerSearch, scan_dir: Path, first_look: FirstLook, agent: VisionAgent | None, timeout_s: float
) -> None:
	"""Node 7: one vision call with a screenshot (`05_vision.png`) and
	the saved accessibility trees. A sure `consent_banner` becomes the
	search's hit; anything unsure, or AI off, sets `banner_unsure`."""
	if agent is None:
		search.banner_unsure = "ai_off"
		log.warning("vision check skipped (AI off): %s", NOT_CONFIRMED)
		return
	started = datetime.now(UTC)
	screenshot = await take_screenshot(page, timeout_s)
	if screenshot is None:
		search.banner_unsure = "not_available"
		log.warning("vision check not available (no screenshot): %s", NOT_CONFIRMED)
		return
	trees = read_trees(search, scan_dir)
	vision = await ask_vision_llm(agent, screenshot, trees, first_look)
	vision.screenshot_file = write_screenshot(screenshot, scan_dir, VISION_SCREENSHOT)
	search.vision = vision
	search.banner_unsure = vision.unsure
	await note_vision_banner(page, search, vision, screenshot, started)
	search.ended_at = datetime.now(UTC)
	log_vision(vision)

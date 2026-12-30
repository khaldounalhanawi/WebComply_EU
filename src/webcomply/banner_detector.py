import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

from playwright.async_api import CDPSession, Frame, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.accessibility_tree import evaluate_on_page, find_consent_block
from webcomply.banner_scripts import (
	CMP_RULES_JS,
	DEEP_SEARCH_JS,
	KEYWORD_SEARCH_JS,
	READ_ELEMENT_JS,
	SELECTOR_SEARCH_JS,
)
from webcomply.banner_words import ANSWER_WORDS, TOPIC_WORDS
from webcomply.cmp_rules import CmpRules
from webcomply.config import WebComplySettings
from webcomply.records import AccessibilityFile, BannerHit, BannerSearch, BoundingBox
from webcomply.snapshot import take_screenshot
from webcomply.writer import ACCESSIBILITY_FILE, BANNER_SCREENSHOT, write_screenshot, write_text_file

log = logging.getLogger(__name__)


class CmpSelector(NamedTuple):
	"""A known consent tool's banner element."""

	cmp: str
	selector: str


# The banner (first layer) of common consent tools, from their public markup; checked against the test pages only,
# not against live sites. Order matters only when a page carries two tools: the first one on screen wins.
CMP_SELECTORS = [
	CmpSelector("OneTrust", "#onetrust-banner-sdk"),
	CmpSelector("Cookiebot", "#CybotCookiebotDialog"),
	CmpSelector("Usercentrics", "#usercentrics-cmp-ui"),
	CmpSelector("Usercentrics", "#usercentrics-root"),
	CmpSelector("Didomi", "#didomi-notice"),
	CmpSelector("Didomi", "#didomi-popup"),
	CmpSelector("Sourcepoint", "iframe[id^='sp_message_iframe']"),
	CmpSelector("TrustArc", "#truste-consent-track"),
	CmpSelector("TrustArc", ".truste_popframe"),
	CmpSelector("Quantcast", ".qc-cmp2-container"),
	CmpSelector("Google Funding Choices", ".fc-consent-root"),
	CmpSelector("consentmanager", "#cmpbox"),
	CmpSelector("Borlabs Cookie", "#BorlabsCookieBox"),
	CmpSelector("Complianz", ".cmplz-cookiebanner"),
	CmpSelector("CookieYes", ".cky-consent-container"),
	CmpSelector("Klaro", ".klaro .cookie-notice"),
	CmpSelector("Klaro", ".klaro .cookie-modal"),
	CmpSelector("Osano", ".osano-cm-dialog"),
	CmpSelector("iubenda", "#iubenda-cs-banner"),
	CmpSelector("Cookie Notice", "#cookie-notice"),
]

TEXT_CHARS = 500  # the start of the banner's text kept in the record
QUICK_PHASE_S = 5.0  # the heavy steps run at the start of the wait and once more after this (user)
POLL_INTERVAL_S = 0.5  # the quick check runs again this often
ACCESSIBILITY_TIMEOUT_S = 5.0  # per frame: a frame that can't give its tree in time is passed over

DEEP_MAX_SHARE = 0.6  # a banner in the page flow covers at most 60% of the viewport
DEEP_MAX_TEXT_CHARS = 3000  # and has at most this much text

KEYWORD_ARGS = {
	"topic": TOPIC_WORDS,
	"answer": ANSWER_WORDS,
	"textChars": TEXT_CHARS,
	"maxShare": DEEP_MAX_SHARE,
	"maxTextChars": DEEP_MAX_TEXT_CHARS,
}


class FoundBanner(NamedTuple):
	"""A banner on the screen, with the live reference to its element.
	In memory only: the record keeps the hit."""

	hit: BannerHit
	node: int | None  # backend ID of its DOM node in the page; None for a banner in an iframe


def build_hit(found: dict[str, Any], **fields: Any) -> BannerHit:
	"""A `BannerHit` from what a script read about the element, plus
	the fields only Python knows."""
	box = BoundingBox(**found["box"])
	fields.setdefault("found_by", "detector")
	return BannerHit(
		element=found["element"],
		text=found["text"],
		bounding_box=box,
		hidden=found["hidden"],
		**fields,
	)


def find_child_frame(page: Page, iframe: dict[str, str]) -> Frame | None:
	"""The frame of an iframe element in the page, by its name or id
	(Playwright's `frame.name`), else by its address."""
	children = [frame for frame in page.frames if frame.parent_frame == page.main_frame and not frame.is_detached()]
	for frame in children:
		if iframe["name"] and frame.name == iframe["name"]:
			return frame
	for frame in children:
		if iframe["src"] and frame.url == iframe["src"]:
			return frame
	return None


def enter_iframe(page: Page, hit: BannerHit, node: int | None, iframe: dict[str, str] | None) -> FoundBanner:
	"""A known tool's selector or rule can name the iframe that holds
	the banner (Sourcepoint): then the banner is in that frame, so 8a
	reads the frame's buttons instead of the page's."""
	if iframe is None:
		return FoundBanner(hit, node)
	frame = find_child_frame(page, iframe)
	frame_url = frame.url if frame is not None else iframe["src"]
	return FoundBanner(hit.model_copy(update={"frame_url": frame_url}), None)


async def find_by_selectors(page: Page, cdp: CDPSession, want_hidden: bool = False) -> FoundBanner | None:
	"""The first known consent tool's banner that is on the screen,
	searched in the page (and its open shadow roots). `want_hidden`
	(N2): the first one that is in the page code but not on the
	screen."""
	args = {**KEYWORD_ARGS, "selectors": CMP_SELECTORS, "wantHidden": want_hidden}
	found, node = await evaluate_on_page(cdp, SELECTOR_SEARCH_JS, args)
	if found is None:
		return None
	hit = build_hit(found, method="cmp_selector", cmp=found["cmp"], selector=found["selector"])
	return enter_iframe(page, hit, node, found["iframe"])


async def read_iframe_box(frame: Frame) -> dict[str, float] | None:
	"""The box of the iframe element that holds `frame`, when that
	iframe is on the screen; else None."""
	frame_element = await frame.frame_element()
	frame_box = await frame_element.evaluate(READ_ELEMENT_JS, 0)
	return frame_box["box"] if frame_box["hidden"] is None else None


async def find_in_iframe(frame: Frame) -> BannerHit | None:
	"""Keyword hit inside one iframe, when the iframe itself is on the
	screen; its box stands for the banner's."""
	args = {**KEYWORD_ARGS, "wholeDocument": True, "wantHidden": False}
	found = await frame.evaluate(KEYWORD_SEARCH_JS, args)
	if found is None:
		return None
	found["box"] = await read_iframe_box(frame)
	if found["box"] is None:
		return None
	return build_hit(found, method="keywords", frame_url=frame.url)


async def search_iframes(page: Page, look: Callable[[Frame], Awaitable[BannerHit | None]]) -> FoundBanner | None:
	"""Run `look` in each iframe until one finds a banner. A frame
	that can't be read (gone, or navigating) is passed over."""
	for frame in page.frames:
		if frame == page.main_frame or frame.is_detached():
			continue
		try:
			hit = await look(frame)
		except PlaywrightError as error:
			log.debug("could not search frame %s: %s", frame.url, error.message)
			continue
		if hit is not None:
			return FoundBanner(hit, None)
	return None


async def find_by_keywords(page: Page, cdp: CDPSession) -> FoundBanner | None:
	"""A banner by its words: first in the page itself, then in each
	iframe."""
	args = {**KEYWORD_ARGS, "wholeDocument": False, "wantHidden": False}
	found, node = await evaluate_on_page(cdp, KEYWORD_SEARCH_JS, args)
	if found is not None:
		return FoundBanner(build_hit(found, method="keywords"), node)
	return await search_iframes(page, find_in_iframe)


async def find_rule_in_iframe(frame: Frame, rules: list[dict[str, Any]]) -> BannerHit | None:
	"""An autoconsent frame rule's banner inside one iframe, when the
	iframe is on the screen; its box is recorded."""
	found = await frame.evaluate(CMP_RULES_JS, {**KEYWORD_ARGS, "rules": rules})
	if found is None:
		return None
	found["box"] = await read_iframe_box(frame)
	if found["box"] is None:
		return None
	return build_hit(
		found,
		method="cmp_rule",
		found_by="cmp_rules",
		cmp=found["rule"],
		selector=found["selector"],
		frame_url=frame.url,
	)


async def find_by_cmp_rules(page: Page, cdp: CDPSession, cmp_rules: CmpRules) -> FoundBanner | None:
	"""Node 6 step 1: the first autoconsent rule whose banner is on
	the screen, in the page, then in each iframe (only the rules meant
	for iframes)."""
	args = {**KEYWORD_ARGS, "rules": cmp_rules.page_rules}
	found, node = await evaluate_on_page(cdp, CMP_RULES_JS, args)
	if found is not None:
		hit = build_hit(found, method="cmp_rule", found_by="cmp_rules", cmp=found["rule"], selector=found["selector"])
		return enter_iframe(page, hit, node, found["iframe"])
	look = partial(find_rule_in_iframe, rules=cmp_rules.frame_rules)
	return await search_iframes(page, look)


async def find_by_deep_search(cdp: CDPSession) -> FoundBanner | None:
	"""Node 6 step 2: a banner in the page flow (see `DEEP_SEARCH_JS`
	in `banner_scripts.py`), in the page and its open shadow roots."""
	found, node = await evaluate_on_page(cdp, DEEP_SEARCH_JS, KEYWORD_ARGS)
	if found is None:
		return None
	return FoundBanner(build_hit(found, method="keywords", found_by="deep_search"), node)


async def find_in_accessibility_tree(page: Page, cdp: CDPSession) -> FoundBanner | None:
	"""Node 6 step 3: cookie words with a consent button in Chromium's
	own accessibility tree of the page, which also holds banners in
	closed shadow roots (Transcend) that the page's JavaScript can't
	see."""
	block = await find_consent_block(page, cdp, DEEP_MAX_SHARE, DEEP_MAX_TEXT_CHARS)
	if block is None:
		return None
	hit = BannerHit(
		found_by="accessibility_tree",
		method="accessibility_tree",
		element=block.element,
		bounding_box=block.box,
		text=block.text[:TEXT_CHARS],
		buttons=block.buttons,
	)
	return FoundBanner(hit, block.backend_id)


async def find_banner(
	page: Page, cdp: CDPSession, deep: bool = False, cmp_rules: CmpRules | None = None
) -> FoundBanner | None:
	"""One check: known consent tools first, then cookie words with a
	consent button on a floating element; `deep` adds the heavier
	steps of node 6 (autoconsent rules, the deep search, then the
	accessibility tree). A check that fails while the page is still
	open (it was navigating) counts as nothing found; a closed page
	raises."""
	try:
		found = await find_by_selectors(page, cdp)
		if found is None:
			found = await find_by_keywords(page, cdp)
		if found is None and deep and cmp_rules is not None:
			found = await find_by_cmp_rules(page, cdp, cmp_rules)
		if found is None and deep:
			found = await find_by_deep_search(cdp)
		if found is None and deep:
			found = await find_in_accessibility_tree(page, cdp)
	except PlaywrightError as error:
		if page.is_closed():
			raise
		log.debug("banner check failed, trying again: %s", error.message)
		return None
	return found


async def check_for_banner(
	page: Page, cdp: CDPSession, search: BannerSearch, long_wait_s: float, cmp_rules: CmpRules | None = None
) -> int | None:
	"""Repeat the quick check every 0.5 s until a banner is on the
	screen or `long_wait_s` has passed; the heavy steps (node 6) join
	the first check and the first check of the long phase, nothing
	more. Notes the hit, when its check began and the phase in
	`search`; returns the banner's DOM node in the page, if any."""
	heavy_runs = 0
	start = time.monotonic()
	while True:
		check_started_s = time.monotonic() - start
		last_check = check_started_s + POLL_INTERVAL_S > long_wait_s
		deep = heavy_runs == 0 or (heavy_runs == 1 and check_started_s >= QUICK_PHASE_S)
		found = await find_banner(page, cdp, deep, cmp_rules)
		if deep:
			heavy_runs += 1
		if found is not None:
			search.hit = found.hit
			search.found_after_s = round(check_started_s, 1)
			search.phase = "quick" if check_started_s <= QUICK_PHASE_S else "long"
			return found.node
		if last_check:
			return None
		await asyncio.sleep(POLL_INTERVAL_S)


async def find_hidden_banner(page: Page, cdp: CDPSession) -> BannerHit | None:
	"""N2: a banner in the page code that is not on the screen: a
	known tool's element, or a floating element with cookie words and
	a consent button, in the page and its open shadow roots (not in
	iframes)."""
	found = await find_by_selectors(page, cdp, want_hidden=True)
	if found is not None:
		return found.hit
	args = {**KEYWORD_ARGS, "wholeDocument": False, "wantHidden": True}
	hidden, _ = await evaluate_on_page(cdp, KEYWORD_SEARCH_JS, args)
	if hidden is None:
		return None
	return build_hit(hidden, method="keywords")


async def save_accessibility(page: Page, scan_dir: Path) -> list[AccessibilityFile]:
	"""The accessibility tree of the page and of each iframe (a page's
	tree does not go into its iframes), written as
	`accessibility/NN_page.yaml` / `NN_frame.yaml`. A frame that is
	gone, empty or too slow is passed over."""
	files = []
	for number, frame in enumerate(page.frames, start=1):
		if frame.is_detached():
			continue
		try:
			tree = await frame.locator("body").aria_snapshot(timeout=ACCESSIBILITY_TIMEOUT_S * 1000)
		except PlaywrightError as error:
			log.debug("no accessibility tree for frame %s: %s", frame.url, error.message)
			continue
		if not tree.strip():
			continue
		is_page = frame == page.main_frame
		relative = ACCESSIBILITY_FILE.format(number=number, place="page" if is_page else "frame")
		write_text_file(tree, scan_dir, relative)
		files.append(AccessibilityFile(frame_url=None if is_page else frame.url, file=relative))
	return files


async def record_banner_page(
	page: Page, cdp: CDPSession, search: BannerSearch, scan_dir: Path, timeout_s: float
) -> None:
	"""After the wait: the screen when a banner was found, else a
	banner hidden in the page code (N2); then the accessibility tree
	of every frame, which the vision check reads (node 7)."""
	if search.hit is not None:
		screenshot = await take_screenshot(page, timeout_s)
		search.screenshot_file = write_screenshot(screenshot, scan_dir, BANNER_SCREENSHOT)
	else:
		search.hidden_banner = await find_hidden_banner(page, cdp)
	search.accessibility_files = await save_accessibility(page, scan_dir)


async def search_for_banner(
	page: Page, scan_dir: Path, settings: WebComplySettings, cmp_rules: CmpRules | None = None
) -> tuple[BannerSearch, int | None]:
	"""Nodes 5–6: look for a consent banner on the screen for up to
	`banner_long_wait_s` (autoconsent rules only if `cmp_rules` is
	given). Found: the screen is kept as `screenshots/04_banner.png`;
	not found: a hidden one is looked for (N2). The accessibility
	trees are kept either way; a Playwright error ends the search in
	`error`. Also returns the banner's DOM node in the page, for node
	8 (None: none found, or in an iframe)."""
	search = BannerSearch(started_at=datetime.now(UTC), cmp_rules=cmp_rules.label if cmp_rules else None)
	node = None
	try:
		cdp = await page.context.new_cdp_session(page)
		node = await check_for_banner(page, cdp, search, settings.banner_long_wait_s, cmp_rules)
		await record_banner_page(page, cdp, search, scan_dir, settings.timeout_s)
	except PlaywrightError as error:
		search.error = error.message
	search.ended_at = datetime.now(UTC)
	log_banner(search, settings.banner_long_wait_s)
	return search, node


def log_banner(search: BannerSearch, long_wait_s: float) -> None:
	"""One line for the user about what the detector saw, and when."""
	hit = search.hit
	if search.error is not None:
		log.warning("banner search stopped: %s", search.error)
		return
	hidden = search.hidden_banner
	if hit is None and hidden is not None:
		name = hidden.cmp or hidden.element
		log.warning("banner in the page code but not on the screen (N2): %s, %s", name, hidden.hidden)
	if hit is None:
		log.info("banner: none seen in %gs by the detector, the rules, the deep search or the tree", long_wait_s)
		return
	finder = hit.found_by.replace("_", " ")
	when = f"after {search.found_after_s:g}s, {search.phase} phase"
	if hit.method in ("cmp_selector", "cmp_rule"):
		log.info("banner found by %s %s: %s (%s)", finder, when, hit.cmp, hit.selector)
	else:
		where = f" in iframe {hit.frame_url}" if hit.frame_url else ""
		log.info("banner found by %s %s: cookie words and a consent button on %s%s", finder, when, hit.element, where)

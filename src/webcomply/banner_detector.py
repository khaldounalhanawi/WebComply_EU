import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from webcomply.config import WebComplySettings
from webcomply.records import BannerHit, BannerSearch, BoundingBox
from webcomply.snapshot import take_screenshot
from webcomply.writer import BANNER_SCREENSHOT, write_screenshot

log = logging.getLogger(__name__)


class CmpSelector(NamedTuple):
	"""A known consent tool's banner element. Playwright's CSS also looks inside open shadow roots."""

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

# Keyword hit: an element floating over the page that talks about cookies or consent (DE / EN / FR) and holds a
# button or link with a consent answer. Both are needed: a footer link "Cookie settings" alone is not a banner.
TOPIC_WORDS = r"cookie|consent|einwilligung|zustimmung|datenschutz|privacy|privatsphäre|confidentialité|traceurs"
ANSWER_WORDS = (
	r"\b(akzeptieren|annehmen|zustimmen|einverstanden|ablehnen|verstanden|ok|accept|agree|allow|reject|decline|deny"
	r"|refuse|got it|accepter|refuser)\b"
)
TEXT_CHARS = 500  # the start of the banner's text kept in the record
QUICK_PHASE_S = 5.0  # node 5's part of the wait; the rest of `banner_long_wait_s` is node 6's (user)
POLL_INTERVAL_S = 0.5  # the quick check runs again this often

# Shared by both scripts: on the screen = rendered, not transparent, not hidden, inside the viewport.
ON_SCREEN_JS = """
	const onScreen = (element) => {
		if (!element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
		const box = element.getBoundingClientRect();
		return box.width > 0 && box.height > 0 && box.right > 0 && box.bottom > 0
			&& box.left < window.innerWidth && box.top < window.innerHeight;
	};
	const describe = (element, textChars) => {
		const id = element.id ? `#${element.id}` : "";
		const classes = [...element.classList].slice(0, 3).map((name) => `.${name}`).join("");
		const box = element.getBoundingClientRect();
		return {
			element: element.tagName.toLowerCase() + id + classes,
			text: (element.innerText || "").trim().slice(0, textChars),
			box: { x: box.x, y: box.y, width: box.width, height: box.height },
		};
	};
"""

# One element found by a selector: its description, or null when it is not on the screen.
READ_ELEMENT_JS = (
	"(element, textChars) => {" + ON_SCREEN_JS + "return onScreen(element) ? describe(element, textChars) : null; }"
)

# The innermost floating element (fixed, sticky, layered, or a dialog) with topic words and an answer button, also
# inside open shadow roots; innermost, so a full-page wrapper never counts as the banner. `wholeDocument`: in an
# iframe the banner often is the whole document, so its body counts too.
KEYWORD_SEARCH_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ """
	const topic = new RegExp(args.topic, "i");
	const answer = new RegExp(args.answer, "i");
	const controls = "button, a, [role=button], input[type=button], input[type=submit]";
	const isFloating = (element, style) => style.position === "fixed" || style.position === "sticky"
		|| (style.position === "absolute" && parseInt(style.zIndex, 10) >= 10)
		|| element.tagName === "DIALOG" || ["dialog", "alertdialog"].includes(element.getAttribute("role"));
	const hasAnswer = (element) => [...element.querySelectorAll(controls)]
		.some((control) => answer.test(control.innerText || control.value || ""));
	const isBanner = (element) => topic.test(element.innerText || "") && hasAnswer(element);
	const found = [];
	const visit = (root) => {
		for (const element of root.querySelectorAll("*")) {
			if (element.shadowRoot) visit(element.shadowRoot);
			if (isFloating(element, getComputedStyle(element)) && onScreen(element) && isBanner(element)) {
				found.push(element);
			}
		}
	};
	visit(document);
	if (found.length === 0 && args.wholeDocument && document.body && isBanner(document.body)) found.push(document.body);
	const inner = found.filter((element) => !found.some((other) => other !== element && element.contains(other)));
	return inner.length ? describe(inner[0], args.textChars) : null;
}"""
)


def build_hit(found: dict[str, Any], **fields: Any) -> BannerHit:
	"""A `BannerHit` from what a script read about the element, plus the fields only Python knows."""
	box = BoundingBox(**found["box"])
	return BannerHit(found_by="detector", element=found["element"], text=found["text"], bounding_box=box, **fields)


async def find_by_selectors(page: Page) -> BannerHit | None:
	"""The first known consent tool's banner that is on the screen, searched in the page (and its shadow roots)."""
	for entry in CMP_SELECTORS:
		locator = page.locator(entry.selector).first
		if await locator.count() == 0:
			continue
		found = await locator.evaluate(READ_ELEMENT_JS, TEXT_CHARS)
		if found is not None:
			return build_hit(found, method="cmp_selector", cmp=entry.cmp, selector=entry.selector)
	return None


async def search_frame(frame: Frame, whole_document: bool) -> dict[str, Any] | None:
	"""Run the keyword search in one frame; None when it finds nothing."""
	args = {"topic": TOPIC_WORDS, "answer": ANSWER_WORDS, "textChars": TEXT_CHARS, "wholeDocument": whole_document}
	return await frame.evaluate(KEYWORD_SEARCH_JS, args)


async def find_in_iframe(frame: Frame) -> BannerHit | None:
	"""Keyword hit inside one iframe, when the iframe itself is on the screen; its box stands for the banner's."""
	found = await search_frame(frame, whole_document=True)
	if found is None:
		return None
	frame_element = await frame.frame_element()
	on_screen = await frame_element.evaluate(READ_ELEMENT_JS, 0)
	if on_screen is None:
		return None
	found["box"] = on_screen["box"]
	return build_hit(found, method="keywords", frame_url=frame.url)


async def find_by_keywords(page: Page) -> BannerHit | None:
	"""A banner by its words: first in the page itself, then in each iframe. A frame that can't be read (gone, or
	navigating) is passed over."""
	found = await search_frame(page.main_frame, whole_document=False)
	if found is not None:
		return build_hit(found, method="keywords")
	for frame in page.frames:
		if frame == page.main_frame or frame.is_detached():
			continue
		try:
			hit = await find_in_iframe(frame)
		except PlaywrightError as error:
			log.debug("could not search frame %s: %s", frame.url, error.message)
			continue
		if hit is not None:
			return hit
	return None


async def find_banner(page: Page) -> BannerHit | None:
	"""One quick check: known consent tools first, then cookie words with a consent button. A check that fails while
	the page is still open (it was navigating) counts as nothing found; a closed page raises."""
	try:
		hit = await find_by_selectors(page)
		if hit is None:
			hit = await find_by_keywords(page)
	except PlaywrightError as error:
		if page.is_closed():
			raise
		log.debug("banner check failed, trying again: %s", error.message)
		return None
	return hit


async def wait_for_banner(page: Page, search: BannerSearch, long_wait_s: float) -> None:
	"""Repeat the quick check every 0.5 s until a banner is on the screen or `long_wait_s` has passed. Notes the hit,
	how many seconds after the start its check began, and the phase: quick (node 5) or long (node 6)."""
	start = time.monotonic()
	while True:
		check_started_s = time.monotonic() - start
		hit = await find_banner(page)
		if hit is not None:
			search.hit = hit
			search.found_after_s = round(check_started_s, 1)
			search.phase = "quick" if check_started_s <= QUICK_PHASE_S else "long"
			return
		if time.monotonic() - start + POLL_INTERVAL_S > long_wait_s:
			return
		await asyncio.sleep(POLL_INTERVAL_S)


async def search_banner(page: Page, scan_dir: Path, settings: WebComplySettings) -> BannerSearch:
	"""Nodes 5–6: look for a consent banner on the screen, again every 0.5 s for up to `banner_long_wait_s`. When
	one is found, the screen is kept as `screenshots/04_banner.png`."""
	search = BannerSearch(started_at=datetime.now(UTC))
	try:
		await wait_for_banner(page, search, settings.banner_long_wait_s)
		if search.hit is not None:
			screenshot = await take_screenshot(page, settings.timeout_s)
			search.screenshot_file = write_screenshot(screenshot, scan_dir, BANNER_SCREENSHOT)
	except PlaywrightError as error:
		search.error = error.message
	search.ended_at = datetime.now(UTC)
	log_banner(search, settings.banner_long_wait_s)
	return search


def log_banner(search: BannerSearch, long_wait_s: float) -> None:
	"""One line for the user about what the detector saw, and when."""
	hit = search.hit
	if search.error is not None:
		log.warning("banner search stopped: %s", search.error)
		return
	if hit is None:
		log.info("banner: none seen in %gs (the deeper search, node 6, is not built yet)", long_wait_s)
		return
	when = f"after {search.found_after_s:g}s, {search.phase} phase"
	if hit.method == "cmp_selector":
		log.info("banner found by detector %s: %s (%s)", when, hit.cmp, hit.selector)
	else:
		where = f" in iframe {hit.frame_url}" if hit.frame_url else ""
		log.info("banner found by detector %s: cookie words and a consent button on %s%s", when, hit.element, where)

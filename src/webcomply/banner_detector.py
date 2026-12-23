import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from webcomply.config import WebComplySettings
from webcomply.records import AccessibilityFile, BannerHit, BannerSearch, BoundingBox
from webcomply.snapshot import take_screenshot
from webcomply.writer import ACCESSIBILITY_FILE, BANNER_SCREENSHOT, write_screenshot, write_text_file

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
ACCESSIBILITY_TIMEOUT_S = 5.0  # per frame: a frame that can't give its tree in time is passed over

# Shared by both scripts. On the screen = rendered, not hidden, not transparent, has a size, inside the viewport;
# otherwise the reason it is not (`HiddenReason`, for N2).
ON_SCREEN_JS = """
	const hiddenReason = (element) => {
		if (!element.checkVisibility()) return "not_rendered";
		if (!element.checkVisibility({ visibilityProperty: true })) return "invisible";
		if (!element.checkVisibility({ opacityProperty: true })) return "transparent";
		const box = element.getBoundingClientRect();
		if (box.width === 0 || box.height === 0) return "zero_size";
		const inside = box.right > 0 && box.bottom > 0 && box.left < window.innerWidth && box.top < window.innerHeight;
		return inside ? null : "off_screen";
	};
	// innerText is empty for text that is not shown (visibility hidden): then the plain text of the page code
	const readText = (element) => (element.innerText || "").trim() || (element.textContent || "").trim();
	const describe = (element, textChars) => {
		const id = element.id ? `#${element.id}` : "";
		const classes = [...element.classList].slice(0, 3).map((name) => `.${name}`).join("");
		const box = element.getBoundingClientRect();
		return {
			element: element.tagName.toLowerCase() + id + classes,
			text: readText(element).slice(0, textChars),
			box: { x: box.x, y: box.y, width: box.width, height: box.height },
			hidden: hiddenReason(element),
		};
	};
"""

# One element found by a selector: its description, with `hidden` null when it is on the screen.
READ_ELEMENT_JS = "(element, textChars) => {" + ON_SCREEN_JS + "return describe(element, textChars); }"

# The innermost floating element (fixed, sticky, layered, or a dialog) with topic words and an answer button, also
# inside open shadow roots; innermost, so a full-page wrapper never counts as the banner. `wholeDocument`: in an
# iframe the banner often is the whole document, so its body counts too. `wantHidden` (N2): only elements that are
# not on the screen count, instead of only those that are.
KEYWORD_SEARCH_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ """
	const topic = new RegExp(args.topic, "i");
	const answer = new RegExp(args.answer, "i");
	const controls = "button, a, [role=button], input[type=button], input[type=submit]";
	// a banner on the screen is judged by the text it shows; a hidden one (N2) by the text in its page code
	const textOf = (element) => (args.wantHidden ? readText(element) : element.innerText || "");
	const isFloating = (element, style) => style.position === "fixed" || style.position === "sticky"
		|| (style.position === "absolute" && parseInt(style.zIndex, 10) >= 10)
		|| element.tagName === "DIALOG" || ["dialog", "alertdialog"].includes(element.getAttribute("role"));
	const hasAnswer = (element) => [...element.querySelectorAll(controls)]
		.some((control) => answer.test(textOf(control) || control.value || ""));
	const isBanner = (element) => topic.test(textOf(element)) && hasAnswer(element);
	const found = [];
	const visit = (root) => {
		for (const element of root.querySelectorAll("*")) {
			if (element.shadowRoot) visit(element.shadowRoot);
			const shown = hiddenReason(element) === null;
			if (isFloating(element, getComputedStyle(element)) && shown !== args.wantHidden && isBanner(element)) {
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


# Deep search (node 6, phase 2): a banner that sits in the page flow instead of floating over it, e.g. a bar at the
# top. Starts from each consent button on the screen (page and open shadow roots) and climbs to the nearest parent
# whose text has a topic word; that parent counts if it is on the screen, at most `maxShare` of the viewport and at
# most `maxTextChars` long, so a page section or the whole page never counts. Climbing from the buttons keeps it
# cheap on big pages (no text read for every element).
DEEP_SEARCH_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ """
	const topic = new RegExp(args.topic, "i");
	const answer = new RegExp(args.answer, "i");
	const controls = "button, a, [role=button], input[type=button], input[type=submit]";
	const viewArea = window.innerWidth * window.innerHeight;
	const parentOf = (node) => {
		if (node.parentElement) return node.parentElement;
		const root = node.getRootNode();
		return root instanceof ShadowRoot ? root.host : null;
	};
	const bannerAround = (control) => {
		for (let node = parentOf(control); node && node !== document.documentElement; node = parentOf(node)) {
			const text = node.innerText || "";
			if (text.length > args.maxTextChars) return null;
			if (!topic.test(text)) continue;
			const box = node.getBoundingClientRect();
			const small = box.width * box.height <= args.maxShare * viewArea;
			return hiddenReason(node) === null && small ? node : null;
		}
		return null;
	};
	const roots = [document];
	for (let index = 0; index < roots.length; index++) {
		for (const element of roots[index].querySelectorAll("*")) {
			if (element.shadowRoot) roots.push(element.shadowRoot);
		}
	}
	for (const root of roots) {
		for (const control of root.querySelectorAll(controls)) {
			if (hiddenReason(control) !== null || !answer.test(control.innerText || control.value || "")) continue;
			const banner = bannerAround(control);
			if (banner) return describe(banner, args.textChars);
		}
	}
	return null;
}"""
)
DEEP_MAX_SHARE = 0.6  # a banner in the page flow covers at most 60% of the viewport
DEEP_MAX_TEXT_CHARS = 3000  # and has at most this much text


def build_hit(found: dict[str, Any], **fields: Any) -> BannerHit:
	"""A `BannerHit` from what a script read about the element, plus the fields only Python knows."""
	box = BoundingBox(**found["box"])
	fields.setdefault("found_by", "detector")
	return BannerHit(
		element=found["element"],
		text=found["text"],
		bounding_box=box,
		hidden=found["hidden"],
		**fields,
	)


async def find_by_selectors(page: Page, want_hidden: bool = False) -> BannerHit | None:
	"""The first known consent tool's banner that is on the screen, searched in the page (and its shadow roots).
	`want_hidden` (N2): the first one that is in the page code but not on the screen."""
	for entry in CMP_SELECTORS:
		locator = page.locator(entry.selector).first
		if await locator.count() == 0:
			continue
		found = await locator.evaluate(READ_ELEMENT_JS, TEXT_CHARS)
		if (found["hidden"] is not None) == want_hidden:
			return build_hit(found, method="cmp_selector", cmp=entry.cmp, selector=entry.selector)
	return None


async def search_frame(frame: Frame, whole_document: bool, want_hidden: bool = False) -> dict[str, Any] | None:
	"""Run the keyword search in one frame; None when it finds nothing."""
	args = {
		"topic": TOPIC_WORDS,
		"answer": ANSWER_WORDS,
		"textChars": TEXT_CHARS,
		"wholeDocument": whole_document,
		"wantHidden": want_hidden,
	}
	return await frame.evaluate(KEYWORD_SEARCH_JS, args)


async def find_in_iframe(frame: Frame) -> BannerHit | None:
	"""Keyword hit inside one iframe, when the iframe itself is on the screen; its box stands for the banner's."""
	found = await search_frame(frame, whole_document=True)
	if found is None:
		return None
	frame_element = await frame.frame_element()
	frame_box = await frame_element.evaluate(READ_ELEMENT_JS, 0)
	if frame_box["hidden"] is not None:
		return None
	found["box"] = frame_box["box"]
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


async def find_by_deep_search(page: Page) -> BannerHit | None:
	"""Node 6 step 2: a banner in the page flow (see `DEEP_SEARCH_JS`), in the page and its open shadow roots."""
	args = {
		"topic": TOPIC_WORDS,
		"answer": ANSWER_WORDS,
		"textChars": TEXT_CHARS,
		"maxShare": DEEP_MAX_SHARE,
		"maxTextChars": DEEP_MAX_TEXT_CHARS,
	}
	found = await page.main_frame.evaluate(DEEP_SEARCH_JS, args)
	if found is None:
		return None
	return build_hit(found, method="keywords", found_by="deep_search")


async def find_banner(page: Page, deep: bool = False) -> BannerHit | None:
	"""One check: known consent tools first, then cookie words with a consent button on a floating element; `deep`
	adds the heavier steps of node 6 (deep search). A check that fails while the page is still open (it was
	navigating) counts as nothing found; a closed page raises."""
	try:
		hit = await find_by_selectors(page)
		if hit is None:
			hit = await find_by_keywords(page)
		if hit is None and deep:
			hit = await find_by_deep_search(page)
	except PlaywrightError as error:
		if page.is_closed():
			raise
		log.debug("banner check failed, trying again: %s", error.message)
		return None
	return hit


async def wait_for_banner(page: Page, search: BannerSearch, long_wait_s: float) -> None:
	"""Repeat the quick check every 0.5 s until a banner is on the screen or `long_wait_s` has passed. The heavy
	steps (node 6) join twice: at the first check of the long phase and at the last check, never in every round.
	Notes the hit, how many seconds after the start its check began, and the phase: quick (node 5) or long."""
	start = time.monotonic()
	deep_searched = False
	while True:
		check_started_s = time.monotonic() - start
		last_check = check_started_s + POLL_INTERVAL_S > long_wait_s
		deep = last_check or (check_started_s >= QUICK_PHASE_S and not deep_searched)
		hit = await find_banner(page, deep)
		deep_searched = deep_searched or deep
		if hit is not None:
			search.hit = hit
			search.found_after_s = round(check_started_s, 1)
			search.phase = "quick" if check_started_s <= QUICK_PHASE_S else "long"
			return
		if last_check:
			return
		await asyncio.sleep(POLL_INTERVAL_S)


async def find_hidden_banner(page: Page) -> BannerHit | None:
	"""N2: a banner in the page code that is not on the screen: a known tool's element, or a floating element with
	cookie words and a consent button, in the page and its open shadow roots (not in iframes)."""
	hit = await find_by_selectors(page, want_hidden=True)
	if hit is not None:
		return hit
	found = await search_frame(page.main_frame, whole_document=False, want_hidden=True)
	if found is None:
		return None
	return build_hit(found, method="keywords")


async def save_accessibility(page: Page, scan_dir: Path) -> list[AccessibilityFile]:
	"""The accessibility tree of the page and of each iframe (a page's tree does not go into its iframes), written
	as `accessibility/NN_page.yaml` / `NN_frame.yaml`. A frame that is gone, empty or too slow is passed over."""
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


async def record_banner_page(page: Page, search: BannerSearch, scan_dir: Path, timeout_s: float) -> None:
	"""After the wait: the screen when a banner was found, else a banner hidden in the page code (N2); then the
	accessibility tree of every frame, which later steps read (node 6 step 3)."""
	if search.hit is not None:
		screenshot = await take_screenshot(page, timeout_s)
		search.screenshot_file = write_screenshot(screenshot, scan_dir, BANNER_SCREENSHOT)
	else:
		search.hidden_banner = await find_hidden_banner(page)
	search.accessibility_files = await save_accessibility(page, scan_dir)


async def search_banner(page: Page, scan_dir: Path, settings: WebComplySettings) -> BannerSearch:
	"""Nodes 5–6: look for a consent banner on the screen, again every 0.5 s for up to `banner_long_wait_s`. When
	one is found, the screen is kept as `screenshots/04_banner.png`; when none is, a hidden one is looked for (N2).
	The accessibility tree is kept either way."""
	search = BannerSearch(started_at=datetime.now(UTC))
	try:
		await wait_for_banner(page, search, settings.banner_long_wait_s)
		await record_banner_page(page, search, scan_dir, settings.timeout_s)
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
	hidden = search.hidden_banner
	if hit is None and hidden is not None:
		name = hidden.cmp or hidden.element
		log.warning("banner in the page code but not on the screen (N2): %s, %s", name, hidden.hidden)
	if hit is None:
		log.info("banner: none seen in %gs (the LLM steps, node 6 step 3 and node 7, are not built yet)", long_wait_s)
		return
	when = f"after {search.found_after_s:g}s, {search.phase} phase"
	finder = hit.found_by.replace("_", " ")
	if hit.method == "cmp_selector":
		log.info("banner found by %s %s: %s (%s)", finder, when, hit.cmp, hit.selector)
	else:
		where = f" in iframe {hit.frame_url}" if hit.frame_url else ""
		log.info("banner found by %s %s: cookie words and a consent button on %s%s", finder, when, hit.element, where)

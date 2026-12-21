import logging
from datetime import UTC, datetime

from playwright.async_api import Cookie, Frame, Page
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from webcomply.browser import BrowserSession
from webcomply.config import WebComplySettings
from webcomply.loader import describe_navigation_error
from webcomply.records import CookieEntry, FirstLook, FrameEntry, RequestEntry
from webcomply.urls import find_site_domain

log = logging.getLogger(__name__)

# Visible text of a document, including open shadow roots: `innerText` alone skips them, and banners like
# Usercentrics live in one. Shadow-root text is added after the page text, not at its place on the page.
VISIBLE_TEXT_JS = """() => {
	const skipped = new Set(["SCRIPT", "STYLE", "TEMPLATE", "NOSCRIPT", "LINK"]);
	const parts = [document.body ? document.body.innerText : ""];
	const readShadowRoots = (root) => {
		for (const host of root.querySelectorAll("*")) {
			if (!host.shadowRoot) continue;
			for (const child of host.shadowRoot.children) {
				if (!skipped.has(child.tagName) && child.checkVisibility()) parts.push(child.innerText);
			}
			readShadowRoots(host.shadowRoot);
		}
	};
	readShadowRoots(document);
	return parts.filter((part) => part && part.trim()).join("\\n");
}"""


async def read_frame_text(frame: Frame) -> str | None:
	"""Visible text of one frame; None if it can't be read (detached, or navigating right now)."""
	try:
		return await frame.evaluate(VISIBLE_TEXT_JS)
	except PlaywrightError as error:
		log.debug("could not read the text of frame %s: %s", frame.url, error.message)
		return None


async def read_frames(page: Page) -> list[FrameEntry]:
	"""Every iframe on the page (nested ones too), with its address and text."""
	frames = []
	for frame in page.frames:
		if frame == page.main_frame or frame.is_detached():
			continue
		text = await read_frame_text(frame)
		frames.append(FrameEntry(url=frame.url, text=text))
	return frames


async def take_screenshot(page: Page, timeout_s: float) -> bytes | None:
	"""PNG of the viewport only: a full-page shot resizes the page and can load more content (C4 window)."""
	try:
		return await page.screenshot(timeout=timeout_s * 1000)
	except PlaywrightTimeoutError:
		log.warning("no screenshot: the page did not allow one within %g s", timeout_s)
		return None


def list_cookies(cookies: list[Cookie], site: str) -> list[CookieEntry]:
	"""The browser's cookies as entries; a cookie is third party when its domain is not on `site`."""
	entries = []
	for cookie in cookies:
		host = cookie.get("domain", "").lstrip(".")
		cookie_site = find_site_domain(f"https://{host}/")
		expires = cookie.get("expires", -1)
		expiry = datetime.fromtimestamp(expires, UTC) if expires > 0 else None  # -1: session cookie
		entry = CookieEntry(
			name=cookie.get("name", ""),
			value=cookie.get("value", ""),
			domain=cookie.get("domain", ""),
			path=cookie.get("path", "/"),
			expires=expiry,
			http_only=cookie.get("httpOnly", False),
			secure=cookie.get("secure", False),
			same_site=cookie.get("sameSite", "Lax"),
			third_party=cookie_site != site,
		)
		entries.append(entry)
	return entries


def mark_requests(requests: list[RequestEntry], site: str) -> list[RequestEntry]:
	"""Copies of the requests so far, each marked first or third party against `site`."""
	marked = []
	for entry in requests:
		copy = entry.model_copy(update={"third_party": entry.domain != site})
		marked.append(copy)
	return marked


async def collect_network(session: BrowserSession, first_look: FirstLook, site: str) -> None:
	"""Cookies and requests read at the same moment, plus popup and download attempts, marked against `site`."""
	cookies = await session.context.cookies()
	first_look.t_snapshot = datetime.now(UTC)
	first_look.requests = mark_requests(session.recorder.requests, site)
	first_look.cookies = list_cookies(cookies, site)
	first_look.downloads = list(session.recorder.downloads)
	first_look.popups = list(session.popups.popups)


async def take_snapshot(session: BrowserSession, first_look: FirstLook, settings: WebComplySettings) -> None:
	"""Fill the light snapshot the gate needs into `first_look`. The network part is kept even when the page
	failed (evidence of what happened up to the failure); text, frames, HTML and screenshot only for a loaded page.
	First party = the final site; for a failed page, the typed one."""
	page = session.page
	start_url = first_look.redirect_chain[0] if first_look.redirect_chain else page.url
	site = find_site_domain(first_look.final_url or start_url)
	loaded = first_look.loaded
	try:
		await collect_network(session, first_look, site)
		if loaded:
			first_look.text = await read_frame_text(page.main_frame)
			first_look.frames = await read_frames(page)
			first_look.html = await page.content()
			first_look.screenshot = await take_screenshot(page, settings.timeout_s)
	except PlaywrightError as error:
		log.debug("snapshot error: %s", error.message)
		if loaded:  # keep the original reason of a page that failed to load
			first_look.error = describe_navigation_error(error, settings.timeout_s)


def log_snapshot(first_look: FirstLook) -> None:
	"""One line for the user about what the first look holds; details go to the scan log."""
	if first_look.t_snapshot is None:
		return
	log.info(
		"first look: %d requests (%d to %d other sites), %d cookies, %d frames",
		len(first_look.requests),
		first_look.third_party_requests,
		len(first_look.third_party_domains),
		len(first_look.cookies),
		len(first_look.frames),
	)
	log.debug("other sites contacted: %s", ", ".join(first_look.third_party_domains) or "none")
	if first_look.downloads:
		log.warning("the site tried to send %d file(s)", len(first_look.downloads))

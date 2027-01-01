import logging
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import BrowserContext, Cookie, Frame, Page
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from webcomply.browser import BrowserSession
from webcomply.config import WebComplySettings
from webcomply.consent_mode import describe_consent_mode, read_consent_mode
from webcomply.loader import describe_navigation_error
from webcomply.records import CookieEntry, FirstLook, FrameEntry, NetworkSnapshot, RequestEntry, SnapshotName
from webcomply.urls import find_site_domain
from webcomply.writer import write_screenshot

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

# Visible text of large overlays: elements that float over the page (fixed, sticky, or absolute with a z-index)
# and cover at least `minShare` of the viewport, also inside open shadow roots. Only the outermost of nested
# overlays is read. Returns null when there is none. Text inside an iframe in the overlay is not included.
OVERLAY_TEXT_JS = """(minShare) => {
	const viewArea = window.innerWidth * window.innerHeight;
	const found = [];
	const isLayered = (style) => style.position === "fixed" || style.position === "sticky"
		|| (style.position === "absolute" && parseInt(style.zIndex, 10) >= 10);
	const visit = (root) => {
		for (const element of root.querySelectorAll("*")) {
			if (element.shadowRoot) visit(element.shadowRoot);
			if (!isLayered(getComputedStyle(element))) continue;
			if (!element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
			const box = element.getBoundingClientRect();
			const width = Math.min(box.right, window.innerWidth) - Math.max(box.left, 0);
			const height = Math.min(box.bottom, window.innerHeight) - Math.max(box.top, 0);
			if (width > 0 && height > 0 && width * height >= minShare * viewArea) found.push(element);
		}
	};
	visit(document);
	const outer = found.filter((element) => !found.some((other) => other !== element && other.contains(element)));
	if (outer.length === 0) return null;
	return outer.map((element) => (element.innerText || "").trim()).filter((text) => text).join("\\n");
}"""
OVERLAY_SHARE = 0.3  # an overlay counts as large from 30% of the viewport (user's choice)


async def read_frame_text(frame: Frame) -> str | None:
	"""Visible text of one frame; None if it can't be read (detached,
	or navigating right now)."""
	try:
		return await frame.evaluate(VISIBLE_TEXT_JS)
	except PlaywrightError as error:
		log.debug("could not read the text of frame %s: %s", frame.url, error.message)
		return None


async def read_frames(page: Page) -> list[FrameEntry]:
	"""Every iframe on the page (nested ones too), with its address
	and text."""
	frames = []
	for frame in page.frames:
		if frame == page.main_frame or frame.is_detached():
			continue
		text = await read_frame_text(frame)
		frames.append(FrameEntry(url=frame.url, text=text))
	return frames


async def take_screenshot(page: Page, timeout_s: float) -> bytes | None:
	"""PNG of the viewport only: a full-page shot resizes the page and
	can load more content (C4 window)."""
	try:
		return await page.screenshot(timeout=timeout_s * 1000)
	except PlaywrightTimeoutError:
		log.warning("no screenshot: the page did not allow one within %g s", timeout_s)
		return None


def list_cookies(cookies: list[Cookie], site: str) -> list[CookieEntry]:
	"""The browser's cookies as entries; a cookie is third party when
	its domain is not on `site`."""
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
	"""Copies of the requests so far, each marked first or third party
	against `site`."""
	marked = []
	for entry in requests:
		copy = entry.model_copy(update={"third_party": entry.domain != site})
		marked.append(copy)
	return marked


async def collect_network(session: BrowserSession, first_look: FirstLook, site: str) -> None:
	"""Fill in cookies and requests (read at the same moment, marked
	first or third party against `site`), plus download and popup
	attempts."""
	cookies = await session.context.cookies()
	first_look.t_snapshot = datetime.now(UTC)
	first_look.requests = mark_requests(session.recorder.look_requests, site)
	first_look.cookies = list_cookies(cookies, site)
	first_look.downloads = list(session.recorder.downloads)
	first_look.popups = list(session.popups.popups)


async def take_snapshot(session: BrowserSession, first_look: FirstLook, settings: WebComplySettings) -> None:
	"""Fill the light snapshot the gate needs into `first_look`: the
	network part always, text, frames, HTML and screenshot only for a
	loaded page. First party is the final site, or the typed one for a
	failed page."""
	page = session.page
	loaded = first_look.loaded
	start_url = first_look.redirect_chain[0] if first_look.redirect_chain else page.url
	site = find_site_domain(first_look.final_url or start_url)
	try:
		await collect_network(session, first_look, site)
		if loaded:
			first_look.title = await page.title()
			first_look.text = await read_frame_text(page.main_frame)
			first_look.overlay_text = await page.evaluate(OVERLAY_TEXT_JS, OVERLAY_SHARE)
			first_look.frames = await read_frames(page)
			first_look.html = await page.content()
			first_look.screenshot = await take_screenshot(page, settings.timeout_s)
	except PlaywrightError as error:
		log.debug("snapshot error: %s", error.message)
		if loaded:  # keep the original reason of a page that failed to load
			first_look.error = describe_navigation_error(error, settings.timeout_s)


def log_snapshot(first_look: FirstLook) -> None:
	"""One line for the user about what the first look holds; details
	go to the scan log."""
	if first_look.t_snapshot is None:
		return
	log.info(
		"first look: %d requests (%d to %d other sites), %d cookies, %d frames, %s",
		len(first_look.requests),
		first_look.third_party_requests,
		len(first_look.third_party_domains),
		len(first_look.cookies),
		len(first_look.frames),
		"no large overlay" if first_look.overlay_text is None else "large overlay",
	)
	log.debug("other sites contacted: %s", ", ".join(first_look.third_party_domains) or "none")
	if first_look.downloads:
		log.warning("the site tried to send %d file(s)", len(first_look.downloads))


async def read_cookies(context: BrowserContext, site: str) -> tuple[list[CookieEntry], str | None]:
	"""The browser's cookies as entries, marked against `site`; or
	none and why they could not be read."""
	try:
		cookies = await context.cookies()
	except PlaywrightError as error:
		return [], error.message
	return list_cookies(cookies, site), None


async def save_screenshot(page: Page, scan_dir: Path, relative: str, timeout_s: float) -> tuple[str | None, str | None]:
	"""Write a viewport screenshot to `relative` in the scan folder;
	returns its path (None without one) and an error, if any."""
	try:
		screenshot = await take_screenshot(page, timeout_s)
	except PlaywrightError as error:
		return None, error.message
	return write_screenshot(screenshot, scan_dir, relative), None


async def take_network_snapshot(
	session: BrowserSession, name: SnapshotName, site: str, scan_dir: Path, screenshot_file: str, timeout_s: float
) -> NetworkSnapshot:
	"""Node 11: read the cookies and end the request window at the
	same moment, both marked first or third party against `site`,
	then Google Consent Mode's state and a viewport screenshot to
	`screenshot_file`."""
	cookies, error = await read_cookies(session.context, site)
	taken_at = datetime.now(UTC)
	requests = session.recorder.end_window()
	for entry in requests:
		entry.third_party = entry.domain != site  # the recorder's own entries: each is in one window only
	consent_mode = await read_consent_mode(session.page, requests)
	screenshot_path = None
	if error is None:
		screenshot_path, error = await save_screenshot(session.page, scan_dir, screenshot_file, timeout_s)
	snapshot = NetworkSnapshot(
		name=name,
		taken_at=taken_at,
		requests=requests,
		cookies=cookies,
		screenshot_file=screenshot_path,
		consent_mode=consent_mode,
		error=error,
	)
	log_network_snapshot(snapshot)
	return snapshot


def log_network_snapshot(snapshot: NetworkSnapshot) -> None:
	"""One line for the user about a snapshot."""
	third_party = [entry for entry in snapshot.requests if entry.third_party]
	log.info(
		"snapshot %s: %d requests since the last one (%d to other sites), %d cookies",
		snapshot.name,
		len(snapshot.requests),
		len(third_party),
		len(snapshot.cookies),
	)
	consent_mode = snapshot.consent_mode
	if consent_mode is not None and (consent_mode.store_found or consent_mode.signals):
		log.info("snapshot %s: Google consent mode: %s", snapshot.name, describe_consent_mode(consent_mode))
	if snapshot.error is not None:
		log.warning("snapshot %s is incomplete: %s", snapshot.name, snapshot.error)
	if snapshot.refused_requests:
		log.warning(
			"snapshot %s: the site refused %d of its own requests (HTTP 403 / 429): its bot protection may have"
			" flagged the scanner, so the traffic from then on may be incomplete",
			snapshot.name,
			snapshot.refused_requests,
		)

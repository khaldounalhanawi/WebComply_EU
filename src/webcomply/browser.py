import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from playwright.async_api import Browser, BrowserContext, Page, ViewportSize, async_playwright
from playwright.async_api import Error as PlaywrightError

from webcomply.config import WebComplySettings
from webcomply.guard import NavigationGuard

log = logging.getLogger(__name__)

# Browser conduct: an ordinary German desktop browser, nothing hidden (no stealth plugins, no proxies).
LOCALE = "de-DE"
TIMEZONE = "Europe/Berlin"
VIEWPORT: ViewportSize = {"width": 1366, "height": 768}


class BrowserUnavailableError(RuntimeError):
	"""Chromium could not be started, or was closed while scans were still running."""


@dataclass
class BrowserSession:
	"""One site's own browser context (cookies, storage, cache), its page, and the guard on its addresses.

	Never serialised.
	"""

	context: BrowserContext
	page: Page
	guard: NavigationGuard

	async def close(self) -> None:
		"""Close the context; harmless if the browser or window is already gone."""
		try:
			await self.context.close()
		except PlaywrightError as error:
			log.debug("closing the browser context failed: %s", error)


def explain_launch_error(message: str, headless: bool) -> str:
	"""Turn Playwright's launch error into one line that says what to do."""
	if "Executable doesn't exist" in message:
		return "Chromium is not installed. Run: uv run playwright install chromium"
	if not headless and ("DISPLAY" in message or "X server" in message):
		return "No screen available for a visible browser. Run again with --headless."
	first_line = message.strip().splitlines()[0]
	return f"Could not start Chromium: {first_line}"


@asynccontextmanager
async def open_browser(settings: WebComplySettings) -> AsyncGenerator[Browser]:
	"""Start Chromium once for a whole run (visible unless `headless`); close it when the run ends."""
	async with async_playwright() as playwright:
		try:
			browser = await playwright.chromium.launch(headless=settings.headless)
		except PlaywrightError as error:
			reason = explain_launch_error(error.message, settings.headless)
			raise BrowserUnavailableError(reason) from error
		mode = "headless" if settings.headless else "visible"
		log.info("browser started (%s, Chromium %s)", mode, browser.version)
		if settings.allow_downloads:
			log.warning("downloads are allowed (WEBCOMPLY_ALLOW_DOWNLOADS=true): files that sites send are accepted")
		try:
			yield browser
		finally:
			await browser.close()


async def open_session(browser: Browser, url: str, allow_downloads: bool = False) -> BrowserSession:
	"""Open a fresh context for the site at `url`: no cookies or storage carry over, downloads are cancelled
	unless `allow_downloads`, and every address the page opens is checked by a `NavigationGuard`."""
	if not browser.is_connected():
		raise BrowserUnavailableError("The browser was closed, so no further sites can be scanned.")
	context = await browser.new_context(
		locale=LOCALE,
		timezone_id=TIMEZONE,
		viewport=VIEWPORT,
		accept_downloads=allow_downloads,
	)
	page = await context.new_page()
	guard = NavigationGuard(url)
	await guard.attach(context, page)
	return BrowserSession(context=context, page=page, guard=guard)

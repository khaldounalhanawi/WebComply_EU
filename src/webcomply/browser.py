import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page, ViewportSize, async_playwright
from playwright.async_api import Error as PlaywrightError

from webcomply.config import WebComplySettings
from webcomply.guard import NavigationGuard
from webcomply.network_recorder import NetworkRecorder
from webcomply.popups import PopupBlocker

log = logging.getLogger(__name__)

# Browser conduct: an ordinary German desktop browser, nothing hidden (no stealth plugins, no proxies).
LOCALE = "de-DE"
TIMEZONE = "Europe/Berlin"
VIEWPORT: ViewportSize = {"width": 1366, "height": 768}
# A visible window on a Retina screen draws at scale 2 while pages are told 1; an iframe from another site runs in its
# own process, takes the window's 2 and lays itself out at twice the viewport (cinestar.de: buttons out of reach).
LAUNCH_ARGS = ["--force-device-scale-factor=1"]


class BrowserUnavailableError(RuntimeError):
	"""Chromium could not be started, or was closed while scans were
	still running."""


@dataclass
class BrowserSession:
	"""One site's own browser context (cookies, storage, cache), its
	page, the guard on its addresses, the popup blocker, and the
	recorder of its network traffic.

	Never serialised.
	"""

	context: BrowserContext
	page: Page
	guard: NavigationGuard
	popups: PopupBlocker
	recorder: NetworkRecorder

	async def close(self) -> None:
		"""Close the context; harmless if the browser or window is
		already gone."""
		try:
			await self.context.close()
		except PlaywrightError as error:
			log.debug("closing the browser context failed: %s", error)


def explain_launch_error(message: str, headless: bool) -> str:
	"""Turn Playwright's launch error into one line that says what to
	do."""
	if "Executable doesn't exist" in message:
		return "Chromium is not installed. Run: uv run playwright install chromium"
	if "No usable sandbox" in message or "without --no-sandbox" in message:
		return "Chromium's sandbox can't start here (common in Docker and newer Ubuntu). Set WEBCOMPLY_SANDBOX=false."
	if not headless and ("DISPLAY" in message or "X server" in message):
		return "No screen available for a visible browser. Run again with --headless."
	first_line = message.strip().splitlines()[0]
	return f"Could not start Chromium: {first_line}"


@asynccontextmanager
async def open_browser(settings: WebComplySettings) -> AsyncGenerator[Browser]:
	"""Start Chromium once for a whole run (visible unless
	`headless`); close it when the run ends."""
	async with async_playwright() as playwright:
		try:
			browser = await playwright.chromium.launch(
				headless=settings.headless, chromium_sandbox=settings.sandbox, args=LAUNCH_ARGS
			)
		except PlaywrightError as error:
			reason = explain_launch_error(error.message, settings.headless)
			raise BrowserUnavailableError(reason) from error
		mode = "headless" if settings.headless else "visible"
		sandbox = "sandbox on" if settings.sandbox else "sandbox off"
		log.info("browser started (%s, %s, Chromium %s)", mode, sandbox, browser.version)
		if not settings.sandbox:
			log.warning("Chromium's sandbox is off (WEBCOMPLY_SANDBOX=false): scanned pages are less isolated")
		if settings.allow_downloads:
			log.warning("downloads are allowed (WEBCOMPLY_ALLOW_DOWNLOADS=true): files that sites send are accepted")

		try:
			yield browser
		finally:
			await browser.close()


async def open_session(
	browser: Browser, url: str, allow_downloads: bool = False, har_path: Path | None = None
) -> BrowserSession:
	"""Open a fresh context and page for the site at `url`, with the
	address guard, popup blocker and network recorder attached.
	Downloads are cancelled unless `allow_downloads`; with `har_path`,
	traffic is also written as a HAR file when the session closes.
	Raises BrowserUnavailableError if the browser is gone."""
	if not browser.is_connected():
		raise BrowserUnavailableError("The browser was closed, so no further sites can be scanned.")
	context = await browser.new_context(
		locale=LOCALE,
		timezone_id=TIMEZONE,
		viewport=VIEWPORT,
		accept_downloads=allow_downloads,
		record_har_path=har_path,
		record_har_content="attach",
	)
	page = await context.new_page()
	recorder = NetworkRecorder(allow_downloads)
	recorder.attach(context, page)
	guard = NavigationGuard(url)
	await guard.attach(context, page)
	popups = PopupBlocker()
	await popups.attach(context, page)
	return BrowserSession(context=context, page=page, guard=guard, popups=popups, recorder=recorder)

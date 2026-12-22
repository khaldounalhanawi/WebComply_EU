import asyncio
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from playwright.async_api import Browser, Page, Response
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from webcomply.browser import BrowserSession, open_session
from webcomply.config import WebComplySettings
from webcomply.records import FirstLook
from webcomply.urls import find_site_domain

log = logging.getLogger(__name__)

# Chromium's network error codes, as plain reasons for the record.
NET_ERRORS = {
	"ERR_NAME_NOT_RESOLVED": "domain not found (DNS)",
	"ERR_CONNECTION_REFUSED": "connection refused",
	"ERR_CONNECTION_RESET": "connection reset by the site",
	"ERR_CONNECTION_CLOSED": "connection closed by the site",
	"ERR_CONNECTION_TIMED_OUT": "connection timed out",
	"ERR_TIMED_OUT": "connection timed out",
	"ERR_ADDRESS_UNREACHABLE": "address unreachable",
	"ERR_INTERNET_DISCONNECTED": "no internet connection",
	"ERR_SSL_PROTOCOL_ERROR": "TLS (https) error",
	"ERR_TOO_MANY_REDIRECTS": "too many redirects",
	"ERR_UNSAFE_PORT": "port blocked by the browser",
	"ERR_EMPTY_RESPONSE": "the site sent an empty response",
}
DOWNLOAD = "the address is a file download, not a web page"
BAD_CERTIFICATE = "invalid TLS certificate"
WINDOW_CLOSED = "the browser window was closed by the user"
# Not retried: a second try cannot fix these, or the user closed the window on purpose.
NOT_RETRIED = {
	WINDOW_CLOSED,
	DOWNLOAD,
	BAD_CERTIFICATE,
	NET_ERRORS["ERR_TOO_MANY_REDIRECTS"],
	NET_ERRORS["ERR_UNSAFE_PORT"],
}

LoadState = Literal["load", "networkidle"]


def describe_navigation_error(error: PlaywrightError, timeout_s: float) -> str:
	"""Turn a Playwright navigation error into a short reason for the record."""
	if isinstance(error, PlaywrightTimeoutError):
		return f"page did not respond within {timeout_s:g} s"
	message = error.message
	if "Download is starting" in message:
		return DOWNLOAD
	if "has been closed" in message:
		return WINDOW_CLOSED
	match = re.search(r"net::(ERR_[A-Z_]+)", message)
	if match is None:
		return message.strip().splitlines()[0]
	code = match.group(1)
	if code.startswith("ERR_CERT_"):
		return BAD_CERTIFICATE
	return NET_ERRORS.get(code, code)


async def wait_for_state(page: Page, state: LoadState, timeout_s: float) -> bool:
	"""Wait for a load state; False if it did not come in time. 0 means don't wait (Playwright reads 0 as forever)."""
	if timeout_s <= 0:
		return False
	try:
		await page.wait_for_load_state(state, timeout=timeout_s * 1000)
	except PlaywrightTimeoutError:
		return False
	return True


def list_redirect_chain(session: BrowserSession) -> list[str]:
	"""Every address the main page was sent to (server steps, then script redirects), ending with the address the
	guard refused, if any. Built from the recorder, so it is also there when loading failed."""
	chain = list(session.recorder.look_route)
	blocked_url = session.guard.blocked_url
	if blocked_url is not None and (not chain or chain[-1] != blocked_url):
		chain.append(blocked_url)  # a refused redirect step is never requested, so the recorder can't see it
	return chain


async def settle_page(page: Page, url: str, settings: WebComplySettings, first_look: FirstLook) -> Response | None:
	"""Open `url` and wait: the document, then the load event, then a quiet network (at most `traffic_wait_s`)."""
	deadline = time.monotonic() + settings.timeout_s
	response = await page.goto(url, wait_until="domcontentloaded", timeout=settings.timeout_s * 1000)
	if response is None:
		return None
	remaining_s = max(deadline - time.monotonic(), 0.001)
	first_look.load_event_fired = await wait_for_state(page, "load", remaining_s)
	first_look.t_load = datetime.now(UTC)
	first_look.network_idle = await wait_for_state(page, "networkidle", settings.traffic_wait_s)
	return response


async def visit(session: BrowserSession, url: str, settings: WebComplySettings, attempt: int) -> FirstLook:
	"""Go to `url` and note how it went. A failure is recorded in `error`, with the route up to it."""
	first_look = FirstLook(attempts=attempt)
	response = None
	try:
		response = await settle_page(session.page, url, settings, first_look)
		if response is None:
			first_look.error = "the site sent no response"
	except PlaywrightError as error:
		log.debug("navigation error: %s", error.message)
		first_look.error = describe_navigation_error(error, settings.timeout_s)
	first_look.redirect_chain = list_redirect_chain(session)
	if session.guard.blocked_reason is not None:  # refused address, before or after loading
		first_look.error = session.guard.blocked_reason
	if first_look.error is not None or response is None:
		return first_look
	final_site = find_site_domain(session.page.url)
	first_look.status = response.status
	first_look.final_url = session.page.url
	first_look.redirected_to_site = final_site if final_site != find_site_domain(url) else None
	return first_look


async def look_again(session: BrowserSession, url: str, settings: WebComplySettings) -> FirstLook:
	"""A new first look at the page as it is now, without opening it (node 3, after a captcha): wait for the load
	event and a quiet network like a normal load, then note status and address. The recorder must already have
	started the new look (`NetworkRecorder.start_look`), so the redirect chain and requests begin there."""
	page = session.page
	first_look = FirstLook(attempts=1)
	first_look.load_event_fired = await wait_for_state(page, "load", settings.timeout_s)
	first_look.t_load = datetime.now(UTC)
	first_look.network_idle = await wait_for_state(page, "networkidle", settings.traffic_wait_s)
	first_look.redirect_chain = list_redirect_chain(session) or [page.url]
	if session.guard.blocked_reason is not None:
		first_look.error = session.guard.blocked_reason
		return first_look
	main_document = session.recorder.main_document
	final_site = find_site_domain(page.url)
	first_look.status = None if main_document is None else main_document.status
	first_look.final_url = page.url
	first_look.redirected_to_site = final_site if final_site != find_site_domain(url) else None
	return first_look


def log_first_look(first_look: FirstLook) -> None:
	"""Tell the user how loading went, and warn about what later steps and the report must know."""
	if first_look.error is not None:
		log.warning("page could not be opened after %d attempt(s): %s", first_look.attempts, first_look.error)
		return
	log.info("loaded: HTTP %s, %s", first_look.status, first_look.final_url)
	if len(first_look.redirect_chain) > 1:
		log.info("redirects: %s", " -> ".join(first_look.redirect_chain))
	if first_look.redirected_to_site is not None:
		log.warning("IMPORTANT: %s", describe_redirect(first_look))
	if not first_look.load_event_fired:
		log.warning("the page did not finish loading in time; continuing with what is there")
	if not first_look.network_idle:
		log.debug("network still busy when the first look was taken")


def describe_redirect(first_look: FirstLook) -> str:
	"""One line for the terminal and the report: where the site sent the visitor."""
	chain = first_look.redirect_chain
	return f"site was redirected from {chain[0]} to {chain[-1]} (another site: {first_look.redirected_to_site})"


async def open_attempt(
	browser: Browser, url: str, settings: WebComplySettings, scan_dir: Path | None, attempt: int, har_prefix: str
) -> tuple[BrowserSession, FirstLook]:
	"""One try in a fresh context; with `scan_dir`, its network recording goes to `network/<prefix>attempt-N.har`."""
	har_file = f"network/{har_prefix}attempt-{attempt}.har"
	har_path = None if scan_dir is None else scan_dir / har_file
	session = await open_session(browser, url, settings.allow_downloads, har_path)
	first_look = await visit(session, url, settings, attempt)
	if har_path is not None:
		first_look.har_file = har_file
	return session, first_look


async def load_site(
	browser: Browser, url: str, settings: WebComplySettings, scan_dir: Path | None = None, har_prefix: str = ""
) -> tuple[BrowserSession, FirstLook]:
	"""Open `url` in a fresh context. If it cannot be opened, try once more in a new context after a pause.
	`har_prefix` keeps the recordings of a later load of the same site apart (node 3: `captcha-`)."""
	session, first_look = await open_attempt(browser, url, settings, scan_dir, 1, har_prefix)
	blocked = session.guard.blocked_reason is not None
	if first_look.error is None or first_look.error in NOT_RETRIED or blocked:
		return session, first_look
	log.warning("could not open the page (%s); retrying in %g s", first_look.error, settings.pause_s)
	await session.close()
	await asyncio.sleep(settings.pause_s)
	return await open_attempt(browser, url, settings, scan_dir, 2, har_prefix)

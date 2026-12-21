import asyncio
import logging
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.async_api import BrowserContext, CDPSession, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.urls import check_page_address, is_local_host

log = logging.getLogger(__name__)

# Pause every page document (main page and frames) twice: before its request is sent (catches script navigations)
# and when its response arrives (catches a redirect before the browser follows it).
DOCUMENT_STAGES = [
	{"resourceType": "Document", "requestStage": "Request"},
	{"resourceType": "Document", "requestStage": "Response"},
]


class NavigationGuard:
	"""Checks every page address the browser is about to open and blocks the unsafe ones.

	Uses Chromium's own interception (CDP `Fetch`), so pages still load through the browser's normal network stack.
	Playwright's `page.route` is not enough: it never sees the steps of a server redirect.
	"""

	def __init__(self, start_url: str) -> None:
		start_host = urlsplit(start_url).hostname or ""
		self.allow_local = is_local_host(start_host)  # a scan of a local test page may stay local
		self.blocked_reason: str | None = None
		self.blocked_url: str | None = None  # the refused address, the last step of the redirect chain
		self.cdp: CDPSession | None = None
		self.pending: set[asyncio.Task] = set()  # keeps the decision tasks alive until they finish

	async def attach(self, context: BrowserContext, page: Page) -> None:
		"""Start checking every document `page` loads."""
		self.cdp = await context.new_cdp_session(page)
		self.cdp.on("Fetch.requestPaused", self.on_paused)
		await self.cdp.send("Fetch.enable", {"patterns": DOCUMENT_STAGES})

	def on_paused(self, event: dict[str, Any]) -> None:
		task = asyncio.create_task(self.decide(event))
		self.pending.add(task)
		task.add_done_callback(self.pending.discard)

	async def decide(self, event: dict[str, Any]) -> None:
		"""Let the request go on, or stop it if the address it is about to open is refused."""
		target = find_next_address(event)
		reason = None if target is None else check_page_address(target, self.allow_local)
		if reason is not None and self.blocked_reason is None:
			self.blocked_reason = reason
			self.blocked_url = target
			log.warning("%s", reason)
		command = "Fetch.continueRequest" if reason is None else "Fetch.failRequest"
		params: dict[str, Any] = {"requestId": event["requestId"]}
		if reason is not None:
			params["errorReason"] = "BlockedByClient"
		if self.cdp is None:
			return  # only happens if `attach` was never called
		try:
			await self.cdp.send(command, params)
		except PlaywrightError as error:
			log.debug("page closed before the address check finished: %s", error)


def find_next_address(event: dict[str, Any]) -> str | None:
	"""The address the browser will open next: the request URL, or for a redirect response its target."""
	request_url = event["request"]["url"]
	if "responseStatusCode" not in event and "responseErrorReason" not in event:
		return request_url  # request stage: about to be sent
	headers = event.get("responseHeaders") or []
	for header in headers:
		if header["name"].lower() == "location":
			return urljoin(request_url, header["value"])
	return None  # an ordinary response or a network error: nothing new to open

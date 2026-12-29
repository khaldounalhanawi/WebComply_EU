import logging
from datetime import UTC, datetime

from playwright.async_api import BrowserContext, Download, Frame, Page, Request, Response
from playwright.async_api import Error as PlaywrightError

from webcomply.records import DownloadEntry, RequestEntry
from webcomply.urls import find_site_domain

log = logging.getLogger(__name__)


def read_cookie_names(cookie_headers: list[str]) -> list[str]:
	"""The cookie names in a request's Cookie headers, in order."""
	names = []
	for header in cookie_headers:
		for pair in header.split(";"):
			name = pair.split("=", 1)[0].strip()
			if name:
				names.append(name)
	return names


class NetworkRecorder:
	"""Records every request of a browser context with its answer, and
	every file the site tries to send. Attach it before the page
	opens, so nothing is missed."""

	def __init__(self, allow_downloads: bool) -> None:
		self.allow_downloads = allow_downloads
		self.requests: list[RequestEntry] = []
		self.downloads: list[DownloadEntry] = []
		self.kept_downloads: list[tuple[Download, DownloadEntry]] = []  # saved and hashed at the end of the scan
		self.route: list[str] = []  # every address the main page was sent to, redirect steps included
		self.entries: dict[Request, RequestEntry] = {}
		self.main_frame: Frame | None = None
		self.main_document: RequestEntry | None = None  # the main page's latest document request (its HTTP status)
		# Where the main page's latest navigation began, redirect steps included: (request index, route index)
		self.navigation_start: tuple[int, int] = (0, 0)
		# Node 3: a new look can begin in the same context after a captcha; earlier traffic belongs to the captcha
		self.look_start: tuple[int, int] = (0, 0)
		self.window_start = 0  # node 11: the first request not yet in a snapshot

	def attach(self, context: BrowserContext, page: Page) -> None:
		self.main_frame = page.main_frame
		context.on("request", self.on_request)
		context.on("request", self.read_sent_cookies)
		context.on("response", self.on_response)
		context.on("requestfailed", self.on_failed)
		page.on("download", self.on_download)

	def start_look(self, start: tuple[int, int]) -> None:
		"""Begin a new look at `start` (request index, route index):
		`look_requests` and `look_route` leave out everything before
		it. The HAR keeps the whole session."""
		self.look_start = start
		self.window_start = start[0]

	def mark_now(self) -> tuple[int, int]:
		"""The current end of the recording, as a start for
		`start_look`."""
		return (len(self.requests), len(self.route))

	def end_window(self) -> list[RequestEntry]:
		"""The requests since the last call (or the start of the
		look), and start a new window. They are the recorder's own
		entries, so an answer or the cookies sent that come later
		still reach them."""
		window = self.requests[self.window_start :]
		self.window_start = len(self.requests)
		return window

	@property
	def look_requests(self) -> list[RequestEntry]:
		return self.requests[self.look_start[0] :]

	@property
	def look_route(self) -> list[str]:
		return self.route[self.look_start[1] :]

	def on_request(self, request: Request) -> None:
		if not request.url.startswith(("http://", "https://")):
			return  # data: and blob: addresses never leave the browser
		main_navigation = request.is_navigation_request() and self.is_main_frame(request)
		if main_navigation and request.redirected_from is None:
			self.navigation_start = self.mark_now()
		entry = RequestEntry(
			url=request.url,
			domain=find_site_domain(request.url),
			resource_type=request.resource_type,
			method=request.method,
			time=datetime.now(UTC),
		)
		self.requests.append(entry)
		self.entries[request] = entry
		if main_navigation:
			self.route.append(request.url)
			self.main_document = entry

	async def read_sent_cookies(self, request: Request) -> None:
		"""Note the names of the cookies `request` sent. Playwright
		gives its Cookie header only once the answer came."""
		entry = self.entries.get(request)
		if entry is None:
			return
		try:
			headers = await request.headers_array()
		except PlaywrightError:
			return  # the page closed before the answer: the names stay unknown
		cookie_headers = [header["value"] for header in headers if header["name"].lower() == "cookie"]
		entry.cookies_sent = read_cookie_names(cookie_headers)

	def is_main_frame(self, request: Request) -> bool:
		try:
			return request.frame == self.main_frame
		except PlaywrightError:
			return False  # a service worker's request has no frame

	def on_response(self, response: Response) -> None:
		entry = self.entries.get(response.request)
		if entry is not None:
			entry.status = response.status

	def on_failed(self, request: Request) -> None:
		entry = self.entries.get(request)
		if entry is not None:
			entry.failure = request.failure

	def on_download(self, download: Download) -> None:
		entry = DownloadEntry(
			file_name=download.suggested_filename,
			url=download.url,
			time=datetime.now(UTC),
			kept=self.allow_downloads,
		)
		self.downloads.append(entry)
		if self.allow_downloads:
			self.kept_downloads.append((download, entry))
			log.warning("the site sent a file, kept: %s (%s)", entry.file_name, entry.url)
		else:
			log.info("the site tried to send a file, cancelled: %s (%s)", entry.file_name, entry.url)

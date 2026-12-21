import logging
from datetime import UTC, datetime

from playwright.async_api import BrowserContext, Download, Frame, Page, Request, Response
from playwright.async_api import Error as PlaywrightError

from webcomply.records import DownloadEntry, RequestEntry
from webcomply.urls import find_site_domain

log = logging.getLogger(__name__)


class NetworkRecorder:
	"""Keeps the tape running: every request of a browser context from the very first one, with its answer,
	and every file the site tries to send. Attached before the page opens, so nothing is missed."""

	def __init__(self, allow_downloads: bool) -> None:
		self.allow_downloads = allow_downloads
		self.requests: list[RequestEntry] = []
		self.downloads: list[DownloadEntry] = []
		self.kept_downloads: list[tuple[Download, DownloadEntry]] = []  # saved and hashed at the end of the scan
		self.route: list[str] = []  # every address the main page was sent to, redirect steps included
		self.entries: dict[Request, RequestEntry] = {}
		self.main_frame: Frame | None = None

	def attach(self, context: BrowserContext, page: Page) -> None:
		self.main_frame = page.main_frame
		context.on("request", self.on_request)
		context.on("response", self.on_response)
		context.on("requestfailed", self.on_failed)
		page.on("download", self.on_download)

	def on_request(self, request: Request) -> None:
		if not request.url.startswith(("http://", "https://")):
			return  # data: and blob: addresses never leave the browser
		entry = RequestEntry(
			url=request.url,
			domain=find_site_domain(request.url),
			resource_type=request.resource_type,
			method=request.method,
			time=datetime.now(UTC),
		)
		self.requests.append(entry)
		self.entries[request] = entry
		if request.is_navigation_request() and self.is_main_frame(request):
			self.route.append(request.url)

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

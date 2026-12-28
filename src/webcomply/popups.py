import asyncio
import logging
from datetime import UTC, datetime

from playwright.async_api import BrowserContext, ConsoleMessage, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.records import PopupEntry

log = logging.getLogger(__name__)

MARKER = "__webcomply_popup__ "

# Runs in every frame before the page's own scripts. Stops the ways a page opens a new window by itself:
# `window.open`, a script "click" on a link that opens a new window, and a form sent into a new window.
# Real clicks (a person, or later the navigator) are left alone; `PopupBlocker` closes those windows instead.
# Each stopped attempt is reported through the console, where `PopupBlocker` picks it up.
BLOCK_POPUPS_JS = """(() => {
	const report = (url) => console.debug("__webcomply_popup__ " + new URL(url || "about:blank", location.href).href);
	const opensWindow = (target) => {
		const name = (target || "").toLowerCase();
		if (["", "_self", "_parent", "_top"].includes(name)) return false;
		if (name === "_blank") return true;
		try { if (window.top.frames[target]) return false; } catch (error) {}
		return true;
	};
	const linkTarget = (link) => link.target || document.querySelector("base[target]")?.target || "";
	window.open = function (url) { report(url); return null; };
	window.addEventListener("click", (event) => {
		const link = event.target instanceof Element ? event.target.closest("a[href], area[href]") : null;
		if (!event.isTrusted && link && opensWindow(linkTarget(link))) { event.preventDefault(); report(link.href); }
	}, true);
	const submit = HTMLFormElement.prototype.submit;
	HTMLFormElement.prototype.submit = function () {
		if (opensWindow(this.target)) { report(this.action); return; }
		return submit.call(this);
	};
	window.addEventListener("submit", (event) => {
		const form = event.target;
		if (!event.isTrusted && opensWindow(form.target)) { event.preventDefault(); report(form.action); }
	}, true);
})();"""


class PopupBlocker:
	"""Keeps a site in its one window: blocks popup windows and
	records every attempt (address, time).

	A popup opened by the page itself is stopped before it loads
	anything. A window that opens anyway (after a real click, or by a
	trick the script misses) is closed at once; its first request may
	already have gone out.
	"""

	def __init__(self) -> None:
		self.popups: list[PopupEntry] = []
		self.pending: set[asyncio.Task] = set()  # keeps the closing tasks alive until they finish

	async def attach(self, context: BrowserContext, page: Page) -> None:
		"""Block popups in every frame of `context`; call after `page`
		exists, so it isn't taken for a popup."""
		await context.add_init_script(BLOCK_POPUPS_JS)
		page.on("console", self.on_console)
		context.on("page", self.on_page)

	def on_console(self, message: ConsoleMessage) -> None:
		if not message.text.startswith(MARKER):
			return
		url = message.text.removeprefix(MARKER)
		self.popups.append(PopupEntry(url=url, time=datetime.now(UTC), blocked=True))
		log.warning("the site tried to open a popup window without a click, blocked: %s", url)

	def on_page(self, popup: Page) -> None:
		self.popups.append(PopupEntry(url=popup.url, time=datetime.now(UTC), blocked=False))
		log.warning("a popup window opened, closed at once: %s", popup.url)
		task = asyncio.create_task(self.close(popup))
		self.pending.add(task)
		task.add_done_callback(self.pending.discard)

	async def close(self, popup: Page) -> None:
		try:
			await popup.close()
		except PlaywrightError as error:
			log.debug("popup was already gone: %s", error)

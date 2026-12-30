import logging
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import CDPSession, Locator, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.accessibility_tree import run_on_node
from webcomply.banner_scripts import FIND_BANNER_JS, MEASURE_CONTROL_JS
from webcomply.navigator import ButtonHandle, LayerHandles
from webcomply.records import BannerDom, ControlStyle
from webcomply.writer import BANNER_HTML_FILE, write_text_file

log = logging.getLogger(__name__)

LOCATE_TIMEOUT_MS = 1000  # per element: reaching a button that was there a moment ago


def list_missing(buttons: list[ButtonHandle], controls: list[ControlStyle]) -> list[str]:
	"""The names of the first-layer buttons that were not measured."""
	measured = {(control.role, control.name) for control in controls}
	return [handle.button.name for handle in buttons if (handle.button.role, handle.button.name) not in measured]


async def measure_page_controls(cdp: CDPSession, buttons: list[ButtonHandle]) -> list[tuple[int, ControlStyle]]:
	"""The styles of each first-layer button of the page, read from
	the DOM node 8a found, with that node's backend ID."""
	measured = []
	for handle in buttons:
		if not isinstance(handle.element, int):
			continue
		found = await run_on_node(cdp, handle.element, MEASURE_CONTROL_JS)
		if found is not None:
			style = ControlStyle(role=handle.button.role, name=handle.button.name, **found)
			measured.append((handle.element, style))
	return measured


async def read_page_dom(page: Page, handles: LayerHandles, measured_at: datetime) -> tuple[BannerDom, str | None]:
	"""The styles of a banner in the page (closed shadow roots too),
	with the banner's HTML: its DOM node from the search, or without
	one (a vision hit) the nearest parent of its first button still
	there whose box is the banner's."""
	cdp = await page.context.new_cdp_session(page)
	try:
		measured = await measure_page_controls(cdp, handles.buttons)
		if handles.banner_node_id is not None:
			banner = await run_on_node(cdp, handles.banner_node_id, FIND_BANNER_JS, None)
		else:
			first_id = measured[0][0] if measured else None
			banner = await run_on_node(cdp, first_id, FIND_BANNER_JS, handles.banner_box.model_dump())
	finally:
		await cdp.detach()
	controls = [style for _, style in measured]
	missing = list_missing(handles.buttons, controls)
	opacity = banner["opacity"] if banner else None
	dom = BannerDom(measured_at=measured_at, opacity=opacity, controls=controls, missing=missing)
	return dom, banner["html"] if banner else None


async def read_frame_dom(handles: LayerHandles, measured_at: datetime) -> tuple[BannerDom, str]:
	"""The styles of a banner in an iframe, each button reached by the
	locator 8a found it with, and the iframe's whole page code as the
	banner's HTML."""
	controls = []
	for handle in handles.buttons:
		if not isinstance(handle.element, Locator):
			continue
		try:
			found = await handle.element.evaluate(MEASURE_CONTROL_JS, timeout=LOCATE_TIMEOUT_MS)
		except PlaywrightError:
			continue
		button = handle.button
		controls.append(ControlStyle(role=button.role, name=button.name, frame_url=handles.frame_url, **found))
	html = await handles.frame.evaluate("document.documentElement.outerHTML")
	iframe = await handles.frame.frame_element()
	banner = await iframe.evaluate(FIND_BANNER_JS, None)
	missing = list_missing(handles.buttons, controls)
	dom = BannerDom(measured_at=measured_at, opacity=banner["opacity"], controls=controls, missing=missing)
	return dom, html


async def measure_banner_dom(page: Page, handles: LayerHandles | None, scan_dir: Path) -> BannerDom | None:
	"""Node 10a: how the first layer's buttons and links are drawn,
	and the banner's HTML (`banner.html.txt`), before any click, on
	the elements 8a found. None when 8a read no first layer."""
	if handles is None:
		return None
	measured_at = datetime.now(UTC)
	if not handles.buttons:
		dom = BannerDom(measured_at=measured_at, error="the first layer has no buttons to start from")
	else:
		try:
			if handles.frame_url is None:
				dom, html = await read_page_dom(page, handles, measured_at)
			else:
				dom, html = await read_frame_dom(handles, measured_at)
		except PlaywrightError as error:
			dom = BannerDom(measured_at=datetime.now(UTC), error=error.message)
		else:
			if html is not None:
				dom.html_file = write_text_file(html, scan_dir, BANNER_HTML_FILE)
	log_banner_dom(dom)
	return dom


def log_banner_dom(dom: BannerDom) -> None:
	"""One line for the user about what was measured."""
	if dom.error is not None:
		log.warning("banner styles not measured: %s", dom.error)
		return
	kept = f"HTML kept in {dom.html_file}" if dom.html_file else "its element not found, no HTML kept"
	log.info("banner styles: %d buttons and links measured; %s", len(dom.controls), kept)
	if dom.missing:
		log.warning("banner styles: gone when measured: %s", ", ".join(dom.missing))

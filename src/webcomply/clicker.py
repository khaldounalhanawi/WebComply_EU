import logging
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import CDPSession, Locator, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.accessibility_tree import list_descendants, read_box, read_element
from webcomply.banner_scripts import READ_ELEMENT_JS
from webcomply.navigator import ButtonHandle, ElementRef, LayerHandles
from webcomply.records import ActionLog, LayerButton, NavAction
from webcomply.snapshot import save_screenshot
from webcomply.writer import AFTER_CLICK_SCREENSHOT

log = logging.getLogger(__name__)

CLICK_TIMEOUT_MS = 3000  # Playwright's click in an iframe: waits until the button can take a click
CLOSE_WAIT_MS = 3000  # banners often fade out; well inside the 5 s before the `after_reject` snapshot (8c)
CLOSE_POLL_MS = 250


def pick_reject(buttons: list[ButtonHandle]) -> ButtonHandle | None:
	"""The reject button to click: the first one on the screen, else
	the first one; None when the first layer has none."""
	rejects = [handle for handle in buttons if handle.button.meaning == "reject"]
	on_screen = [handle for handle in rejects if handle.button.on_screen]
	if on_screen:
		return on_screen[0]
	return rejects[0] if rejects else None


async def find_click_point(cdp: CDPSession, backend_id: int) -> tuple[tuple[float, float] | None, str | None]:
	"""The middle of a DOM node's box once scrolled into view (inside
	the banner too), if a click there reaches the node; else None and
	why not."""
	await cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_id})
	box = await read_box(cdp, backend_id)
	if box is None:
		return None, "the button has no box"
	x = box.x + box.width / 2
	y = box.y + box.height / 2
	hit = await cdp.send("DOM.getNodeForLocation", {"x": int(x), "y": int(y)})
	inside = await list_descendants(cdp, backend_id)
	if hit["backendNodeId"] not in inside:
		return None, "a click at the button's middle would not reach it (covered or off the screen)"
	return (x, y), None


async def click_in_page(page: Page, button: LayerButton, backend_id: int) -> NavAction:
	"""Click a button of the page with the mouse at the middle of the
	DOM node 8a found (closed shadow roots too)."""
	point = None
	error = None
	at = datetime.now(UTC)

	cdp = await page.context.new_cdp_session(page)
	try:
		point, error = await find_click_point(cdp, backend_id)
		if point is not None:
			at = datetime.now(UTC)
			await page.mouse.click(*point)
	except PlaywrightError as failure:
		error = failure.message
	finally:
		await cdp.detach()

	clicked = point is not None and error is None
	return NavAction(
		action="click", target=button.name, meaning=button.meaning, method="coordinates", point=point, at=at,
		clicked=clicked, error=error,
	)  # fmt: skip


async def click_in_frame(button: LayerButton, locator: Locator) -> NavAction:
	"""Click a button of the banner's iframe with Playwright, on the
	locator 8a found it with."""
	error = None
	at = datetime.now(UTC)
	try:
		await locator.click(timeout=CLICK_TIMEOUT_MS)
	except PlaywrightError as failure:
		error = failure.message.splitlines()[0]  # the rest is Playwright's call log
	return NavAction(
		action="click", target=button.name, meaning=button.meaning, method="locator", at=at, clicked=error is None,
		error=error,
	)  # fmt: skip


async def is_banner_gone(page: Page, handles: LayerHandles, clicked: ElementRef) -> bool:
	"""Whether the banner is gone or no longer on the screen, by the
	banner search's own test: its DOM node in the page (for a vision
	hit, which has none, the clicked button's), or its iframe."""
	if handles.frame_url is None:
		node = handles.banner_node_id if handles.banner_node_id is not None else clicked
		cdp = await page.context.new_cdp_session(page)
		try:
			found = await read_element(cdp, node if isinstance(node, int) else None, 0)
		finally:
			await cdp.detach()
		return found is None or found["hidden"] is not None
	if handles.frame.is_detached():
		return True
	try:
		iframe = await handles.frame.frame_element()
		found = await iframe.evaluate(READ_ELEMENT_JS, 0)
	except PlaywrightError:
		return True  # its iframe element is gone
	return found["hidden"] is not None


async def wait_for_close(page: Page, handles: LayerHandles, clicked: ElementRef) -> bool:
	"""Whether the banner closes within `CLOSE_WAIT_MS` of the click."""
	for _ in range(CLOSE_WAIT_MS // CLOSE_POLL_MS):
		if await is_banner_gone(page, handles, clicked):
			return True
		await page.wait_for_timeout(CLOSE_POLL_MS)
	return await is_banner_gone(page, handles, clicked)


async def make_reject_click(
	page: Page, handles: LayerHandles, reject: ButtonHandle, scan_dir: Path, timeout_s: float
) -> ActionLog:
	"""Click `reject`, wait for the banner to close and take the
	screenshot after it."""
	closed = None
	error = None
	if isinstance(reject.element, int):
		action = await click_in_page(page, reject.button, reject.element)
	else:
		action = await click_in_frame(reject.button, reject.element)

	if action.clicked:
		try:
			closed = await wait_for_close(page, handles, reject.element)
		except PlaywrightError as failure:
			error = failure.message

	checked_at = datetime.now(UTC) if action.clicked else None
	screenshot_file, screenshot_error = await save_screenshot(page, scan_dir, AFTER_CLICK_SCREENSHOT, timeout_s)
	return ActionLog(
		actions=[action], banner_closed=closed, checked_at=checked_at, clicks_to_reject=1 if closed else None,
		screenshot_file=screenshot_file, error=error or screenshot_error,
	)  # fmt: skip


async def click_reject(page: Page, handles: LayerHandles, scan_dir: Path, timeout_s: float) -> ActionLog:
	"""Node 8b: click the reject button 8a found on the first layer,
	see whether the banner closed, and take a screenshot (node 12);
	the action log (node 9). No click without a reject button."""
	reject = pick_reject(handles.buttons)
	accept_shown = any(handle.button.meaning == "accept" for handle in handles.buttons)
	if reject is None:
		action_log = ActionLog(error="no reject button on the first layer")
	else:
		action_log = await make_reject_click(page, handles, reject, scan_dir, timeout_s)
	action_log.clicks_to_accept = 1 if accept_shown else None
	log_action_log(action_log)
	return action_log


def log_action_log(action_log: ActionLog) -> None:
	"""One line for the user about the reject click."""
	if not action_log.actions:
		log.warning("reject not clicked: %s", action_log.error)
		return
	action = action_log.actions[-1]
	if not action.clicked:
		log.warning("reject click on '%s' failed: %s; partial scan (N1)", action.target, action.error)
	elif action_log.banner_closed:
		log.info("reject clicked ('%s', by %s): the banner closed", action.target, action.method)
	elif action_log.banner_closed is False:
		log.warning("reject clicked ('%s'), but the banner is still open: partial scan (N1)", action.target)
	if action_log.error is not None:
		log.warning("action log incomplete: %s", action_log.error)

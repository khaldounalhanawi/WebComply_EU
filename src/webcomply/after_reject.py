import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from webcomply.banner_detector import find_banner
from webcomply.browser import BrowserSession
from webcomply.cmp_rules import CmpRules
from webcomply.config import WebComplySettings
from webcomply.gate import check_validity
from webcomply.loader import describe_navigation_error
from webcomply.records import BannerHit, FirstLook, GateResult, NetworkSnapshot, ReloadStep
from webcomply.snapshot import take_network_snapshot, take_snapshot
from webcomply.writer import AFTER_REJECT_SCREENSHOT, AFTER_RELOAD_SCREENSHOT

log = logging.getLogger(__name__)

WATCH_S = 5.0  # C5's window after the reject click, and again after the reload (our choice, rules.md)


async def sleep_until(start: datetime, wait_s: float) -> None:
	"""Wait until `wait_s` seconds after `start`."""
	remaining_s = wait_s - (datetime.now(UTC) - start).total_seconds()
	if remaining_s > 0:
		await asyncio.sleep(remaining_s)


async def reload_page(page: Page, timeout_s: float) -> ReloadStep:
	"""Reload the page once, up to its document (the redirect guard
	checks it like every navigation)."""
	started_at = datetime.now(UTC)
	try:
		response = await page.reload(wait_until="domcontentloaded", timeout=timeout_s * 1000)
	except PlaywrightError as error:
		return ReloadStep(started_at=started_at, error=describe_navigation_error(error, timeout_s))
	status = response.status if response is not None else None
	return ReloadStep(started_at=started_at, loaded_at=datetime.now(UTC), status=status)


async def check_reloaded_page(session: BrowserSession, status: int | None, settings: WebComplySettings) -> GateResult:
	"""The gate's plain checks (V1–V4, no LLM) on the reloaded page,
	on a light snapshot like the first look's: does the site still
	show itself, or does it refuse the scanner?"""
	look = FirstLook(attempts=1, status=status, final_url=session.page.url)
	await take_snapshot(session, look, settings)
	return check_validity(look)


async def look_for_banner(page: Page, cmp_rules: CmpRules | None) -> tuple[BannerHit | None, str | None]:
	"""One check of the banner search, heavy steps included, for a
	banner on the screen; no waiting, no click. Returns the hit and an
	error, if the check could not run."""
	try:
		cdp = await page.context.new_cdp_session(page)
		try:
			found = await find_banner(page, cdp, deep=True, cmp_rules=cmp_rules)
		finally:
			await cdp.detach()
	except PlaywrightError as error:
		return None, f"banner not checked: {error.message}"
	return (found.hit if found else None), None


async def watch_after_reject(
	session: BrowserSession, clicked_at: datetime, site: str, scan_dir: Path, timeout_s: float
) -> NetworkSnapshot:
	"""Node 8c, part 1: the `after_reject` snapshot, 5 s after the
	reject click."""
	await sleep_until(clicked_at, WATCH_S)
	return await take_network_snapshot(session, "after_reject", site, scan_dir, AFTER_REJECT_SCREENSHOT, timeout_s)


async def watch_after_reload(
	session: BrowserSession, site: str, scan_dir: Path, settings: WebComplySettings, cmp_rules: CmpRules | None
) -> tuple[NetworkSnapshot, ReloadStep]:
	"""Node 8c, part 2: reload the page once, take the `after_reload`
	snapshot 5 s after the reloaded document arrived, check that the
	site did not refuse the page (gate V1–V4), then look once for the
	banner on the screen again. Only measures: nothing is clicked."""
	timeout_s = settings.timeout_s
	reload = await reload_page(session.page, timeout_s)
	if reload.loaded_at is not None:
		await sleep_until(reload.loaded_at, WATCH_S)

	after_reload = await take_network_snapshot(
		session, "after_reload", site, scan_dir, AFTER_RELOAD_SCREENSHOT, timeout_s
	)

	if reload.error is None:
		reload.gate = await check_reloaded_page(session, reload.status, settings)
		if reload.gate.status == "valid":
			reload.banner, reload.error = await look_for_banner(session.page, cmp_rules)
	log_reload(reload)
	return after_reload, reload


def log_reload(reload: ReloadStep) -> None:
	"""One line for the user about the reload."""
	if reload.error is not None:
		log.warning("reload after reject: %s", reload.error)
	elif reload.gate is not None and reload.gate.status != "valid":
		log.warning(
			"reload after reject: the site refused the page (%s): its bot protection may have flagged the scanner;"
			" the reload is not judged",
			reload.gate.reason,
		)
	elif reload.banner is not None:
		element = reload.banner.element
		log.warning("reload after reject: the banner is back (%s): the reject was not remembered", element)
	else:
		log.info("reload after reject: no banner")

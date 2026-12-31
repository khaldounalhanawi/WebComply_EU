import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Browser, Page

from webcomply.active_scan import current_scan_dir
from webcomply.after_reject import watch_after_reject, watch_after_reload
from webcomply.banner_detector import search_for_banner
from webcomply.banner_dom import measure_banner_dom
from webcomply.browser import BrowserSession
from webcomply.button_llm import read_unknown_buttons
from webcomply.clicker import click_reject
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.evidence import seal_scan_folder
from webcomply.gate import run_gate
from webcomply.human_captcha import (
	CaptchaPrompter,
	CaptchaWatcher,
	SiteAbortedError,
	apply_human_step,
	apply_reload,
	choose_captcha_mode,
	mark_captcha_sites,
	note_unsolved,
	wait_after_reload,
)
from webcomply.inconclusive import build_inconclusive
from webcomply.loader import load_site, log_first_look
from webcomply.navigator import describe_settings_target, measure_first_layer
from webcomply.records import BannerSearch, FirstLook, GateResult, LlmStepUsage, ScanRecord
from webcomply.run_index import RejectedLine, RunIndex, add_aborted_site, add_site, end_run, start_run
from webcomply.settings_layer import open_settings_layer
from webcomply.snapshot import log_snapshot, take_network_snapshot, take_snapshot
from webcomply.urls import find_site_domain
from webcomply.vision import run_vision_check
from webcomply.writer import (
	AFTER_CAPTCHA_FILES,
	BEFORE_CLICK_SCREENSHOT,
	CAPTCHA_RELOAD_FILES,
	FIRST_LOOK_FILES,
	PageFiles,
	delete_scan_folder,
	save_downloads,
	write_page_files,
	write_record,
	write_result,
)

log = logging.getLogger(__name__)


def create_scan_record(url: str, scans_dir: Path) -> ScanRecord:
	"""Give the scan an ID like `20261215T164500Z_example.com` and
	create its folder under `scans_dir`."""
	started_at = datetime.now(UTC)
	base_id = f"{started_at:%Y%m%dT%H%M%SZ}_{urlsplit(url).hostname}"
	scan_id = base_id

	attempt = 1
	while (scans_dir / scan_id).exists():  # same site twice in one second
		attempt += 1
		scan_id = f"{base_id}-{attempt}"

	scan_dir = scans_dir / scan_id
	scan_dir.mkdir(parents=True)

	return ScanRecord(
		scan_id=scan_id,
		url=url,
		site_domain=find_site_domain(url),
		scan_dir=scan_dir,
		started_at=started_at,
	)


async def look_at_site(browser: Browser, record: ScanRecord, setup: ScannerSetup) -> tuple[BrowserSession, FirstLook]:
	"""Node 1 in a fresh context: load the site, take the first look
	and write its files. Returns the open session and the look; the
	caller closes the session."""
	files = FIRST_LOOK_FILES
	settings = setup.settings
	session, first_look = await load_site(browser, record.url, settings, record.scan_dir, files.har_prefix)
	try:
		await take_snapshot(session, first_look, settings)
		note_look(first_look, record.scan_dir, files)
	except BaseException:
		await session.close()
		raise
	record.first_look = first_look
	return session, first_look


async def handle_valid_page(session: BrowserSession, record: ScanRecord, setup: ScannerSetup) -> None:
	"""Nodes 5–12 on a page that passed the gate, while its session is
	still open: banner, first layer, reject click, then what the site
	does after it (8c, only when the click closed the banner)."""
	if record.first_look is None:
		return
	page = session.page
	scan_dir = record.scan_dir
	cmp_rules = setup.cmp_rules
	settings = setup.settings
	timeout_s = settings.timeout_s

	record.banner, banner_node_id = await detect_banner(page, record.first_look, scan_dir, setup)
	first_layer, handles = await measure_first_layer(page, record.banner, banner_node_id)
	first_layer, handles = await read_unknown_buttons(first_layer, handles, record.banner, setup.button_agent)
	record.first_layer = await describe_settings_target(page, first_layer, handles, record.banner.hit)
	record.banner_dom = await measure_banner_dom(page, handles, scan_dir)
	if handles is None:
		return

	site = find_site_domain(page.url)
	before_click = await take_network_snapshot(
		session, "before_click", site, scan_dir, BEFORE_CLICK_SCREENSHOT, timeout_s
	)
	record.snapshots.append(before_click)
	record.action_log = await click_reject(page, handles, scan_dir, timeout_s)
	if not record.action_log.banner_closed:
		return

	clicked_at = record.action_log.actions[-1].at
	after_reject = await watch_after_reject(session, clicked_at, site, scan_dir, timeout_s)
	record.snapshots.append(after_reject)
	after_reload, record.action_log.reload = await watch_after_reload(session, site, scan_dir, settings, cmp_rules)
	record.snapshots.append(after_reload)


async def detect_banner(
	page: Page, first_look: FirstLook, scan_dir: Path, setup: ScannerSetup
) -> tuple[BannerSearch, int | None]:
	"""Nodes 5–7: search for the banner, then run the vision check
	(node 7) if the search found nothing and did not stop on an
	error. Returns the search and the backend ID of the banner's DOM
	node, when the search found it in the page (None in an iframe, for
	a vision hit or no banner)."""
	settings = setup.settings
	search, banner_node_id = await search_for_banner(page, scan_dir, settings, setup.cmp_rules)
	if search.hit is not None or search.error is not None:
		return search, banner_node_id
	await run_vision_check(page, search, scan_dir, first_look, setup.vision_agent, settings.timeout_s)
	return search, None


def note_look(look: FirstLook, scan_dir: Path, files: PageFiles) -> None:
	"""Tell the user what a look found and write its page code and
	screenshot under `files`."""
	log_first_look(look)
	log_snapshot(look)
	write_page_files(look, scan_dir, files)


def finish_site(
	record: ScanRecord, settings: WebComplySettings, browser_version: str, run: RunIndex | None = None
) -> None:
	"""End one site: seal its folder (node 13), write `result.json`
	with the seal hash when there is a verdict (for now only
	INCONCLUSIVE and pending, node 4), and add the site to `run`, if
	given."""
	token = current_scan_dir.set(record.scan_dir)
	try:
		seal_hash = seal_scan_folder(record, settings, browser_version)
		log.info("scan folder sealed: %s", seal_hash)
		result = build_inconclusive(record)
		if result is not None:
			result.seal_hash = seal_hash
			write_result(result, record.scan_dir)
			log.warning("result: %s, %s (%s)", result.status, result.reason_code, result.reason)
	finally:
		current_scan_dir.reset(token)
	if run is not None:
		add_site(run, record, seal_hash, result)


async def scan(url: str, setup: ScannerSetup, browser: Browser) -> ScanRecord:
	"""Scan one clean URL (see `urls.clean_url`) in a fresh context of
	the shared `browser`: first look, gate (node 2), on a valid page
	nodes 5–12 while it is still open, then the settings layer in a
	fresh context (8d). Always writes
	`scan_record.json`; the site is finished by the caller
	(`scan_multiple`)."""
	session = None
	settings = setup.settings
	record = create_scan_record(url, settings.scans_dir)
	token = current_scan_dir.set(record.scan_dir)
	try:
		log.info("scan %s started: %s (site domain %s)", record.scan_id, url, record.site_domain)
		log.debug("timeout %gs, traffic wait %gs, dir %s", settings.timeout_s, settings.traffic_wait_s, record.scan_dir)

		session, first_look = await look_at_site(browser, record, setup)
		record.gate = await run_gate(first_look, setup.gate_agent)
		match record.gate.status:
			case "valid":
				await handle_valid_page(session, record, setup)
			case "captcha" | "blocked":
				pass  # nothing to do while the page is open

		await save_downloads(session.recorder, record.scan_dir, FIRST_LOOK_FILES.har_prefix)
		await session.close()  # writes the reject path's HAR before 8d opens its own context
		session = None
		record.settings_layer = await open_settings_layer(browser, record, setup)

		log.info("scan %s finished", record.scan_id)
	finally:
		if session is not None:
			await session.close()  # also writes the HAR file, so it comes before the seal
		write_record(record)
		current_scan_dir.reset(token)
	return record


async def solve_with_human(
	session: BrowserSession, record: ScanRecord, setup: ScannerSetup, prompter: CaptchaPrompter
) -> GateResult:
	"""Node 3: wait for a person to solve the captcha in this session,
	then take a new look at the page and run the full gate on it.
	Returns the gate result of the latest look: the new one, or the
	captcha one when unsolved. Raises `SiteAbortedError` when the
	person types `abort`."""
	step = record.captcha
	captcha_gate = record.gate
	if step is None or captcha_gate is None:
		raise ValueError("solve_with_human needs the record's captcha step and gate")
	settings = setup.settings
	watcher = CaptchaWatcher(session, prompter, settings, record.url)
	look = await watcher.watch(step)
	if look is None:
		note_unsolved(step, settings.captcha_wait_s)
		return captcha_gate
	note_look(look, record.scan_dir, AFTER_CAPTCHA_FILES)
	gate = await run_gate(look, setup.gate_agent)
	apply_human_step(record, look, gate)
	return gate


async def revisit_captcha_site(
	record: ScanRecord, setup: ScannerSetup, browser: Browser, prompter: CaptchaPrompter
) -> None:
	"""Node 3: load a captcha site again in a fresh context, give a
	self-clearing challenge 2 s, and run the gate. Still a captcha: a
	person solves it in this context. Then the latest gate result
	decides what happens next."""
	settings = setup.settings
	files = CAPTCHA_RELOAD_FILES
	session, look = await load_site(browser, record.url, settings, record.scan_dir, files.har_prefix)
	try:
		cookie_names = []
		cleared = await wait_after_reload(session, look, record.url, settings)
		if cleared is None:
			await take_snapshot(session, look, settings)
		else:
			look, cookie_names = cleared
		note_look(look, record.scan_dir, files)
		gate = await run_gate(look, setup.gate_agent)
		apply_reload(record, look, gate, cookie_names)

		if gate.status == "captcha":
			gate = await solve_with_human(session, record, setup, prompter)
		match gate.status:
			case "valid":
				await handle_valid_page(session, record, setup)
			case "captcha" | "blocked":
				pass  # finish_site gives INCONCLUSIVE with the reason
		await save_downloads(session.recorder, record.scan_dir, files.har_prefix)
	finally:
		await session.close()


async def handle_captcha_site(
	record: ScanRecord, setup: ScannerSetup, browser: Browser, prompter: CaptchaPrompter, run: RunIndex
) -> bool:
	"""Reload and finish one captcha site of the round, with its
	settings layer (8d) on a valid page. Returns False
	when the person typed `abort`: its scan folder is then deleted."""
	aborted = False
	token = current_scan_dir.set(record.scan_dir)
	try:
		log.info("captcha site %s: loading it again in a fresh context", record.url)
		await revisit_captcha_site(record, setup, browser, prompter)
		record.settings_layer = await open_settings_layer(browser, record, setup)
	except SiteAbortedError:
		aborted = True
	finally:
		if not aborted:
			write_record(record)
		current_scan_dir.reset(token)
	if aborted:
		delete_scan_folder(record.scan_dir, setup.settings.scans_dir)
		log.warning("%s skipped by human: nothing was saved for it", record.url)
		add_aborted_site(run, record)
		return False
	finish_site(record, setup.settings, browser.version, run)
	return True


async def handle_captcha_sites(
	records: list[ScanRecord],
	setup: ScannerSetup,
	browser: Browser,
	prompter: CaptchaPrompter | None,
	run: RunIndex,
) -> set[str]:
	"""Node 3, after all other sites: by `captcha_mode`, a person
	solves the captchas now, or the sites are only recorded (skip,
	deferred to the pending file, or no one to ask). Returns the IDs
	of the sites the person aborted (nothing is kept for them)."""
	settings = setup.settings
	mode = await choose_captcha_mode(len(records), settings.captcha_mode, prompter)
	if mode != "solve" or prompter is None:
		mark_captcha_sites(records, mode, settings.scans_dir)
		for record in records:
			finish_site(record, settings, browser.version, run)
		return set()
	aborted = set()
	for index, record in enumerate(records):
		await pause_between_sites(settings.pause_s)
		log.info("captcha site %d of %d", index + 1, len(records))
		if not await handle_captcha_site(record, setup, browser, prompter, run):
			aborted.add(record.scan_id)
	return aborted


async def pause_between_sites(pause_s: float) -> None:
	"""Browser conduct: slow pacing between two site visits."""
	log.info("pausing %.0fs before the next site", pause_s)
	await asyncio.sleep(pause_s)


async def scan_multiple(
	urls: list[str],
	setup: ScannerSetup,
	browser: Browser,
	prompter: CaptchaPrompter | None = None,
	rejected: list[RejectedLine] | None = None,
	startup_usage: list[LlmStepUsage] | None = None,
) -> list[ScanRecord]:
	"""Scan clean URLs one after another, pausing `pause_s` between
	sites; captcha sites are handled at the end (node 3). Writes the
	run index `scans/runs/<run_id>.json` with the `rejected` lines of
	the URL file and the LLM usage of the startup check. Returns the
	records of all sites not aborted."""
	run = start_run(setup.settings, rejected or [], startup_usage)
	log.info("run %s: index at %s", run.run_id, run.path)
	records = []
	captcha_records = []
	for index, url in enumerate(urls):
		if index > 0:
			await pause_between_sites(setup.settings.pause_s)
		log.info("site %d of %d", index + 1, len(urls))
		record = await scan(url, setup, browser)
		records.append(record)
		match record.gate:
			case GateResult(status="captcha"):
				captcha_records.append(record)  # solved after the batch, in handle_captcha_sites
			case GateResult(status="valid" | "blocked"):
				finish_site(record, setup.settings, browser.version, run)

	aborted = set()
	if captcha_records:
		aborted = await handle_captcha_sites(captcha_records, setup, browser, prompter, run)
	end_run(run)
	return [record for record in records if record.scan_id not in aborted]

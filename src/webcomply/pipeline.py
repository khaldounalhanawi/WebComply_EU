import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Browser, Page

from webcomply.active_scan import current_scan_dir
from webcomply.banner_detector import search_for_banner
from webcomply.browser import BrowserSession
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.evidence import seal_scan_folder
from webcomply.gate import log_gate, run_gate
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
from webcomply.llm import count_run_usage
from webcomply.loader import load_site, log_first_look
from webcomply.records import FirstLook, ScanRecord
from webcomply.run_index import RejectedLine, RunIndex, add_aborted_site, add_site, end_run, start_run
from webcomply.snapshot import log_snapshot, take_snapshot
from webcomply.urls import find_site_domain
from webcomply.vision import run_vision_check
from webcomply.writer import (
	AFTER_CAPTCHA_FILES,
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
	"""Give the scan an ID like `20261215T164500Z_example.com` and create its folder under `scans_dir`."""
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


async def look_at_site(browser: Browser, record: ScanRecord, setup: ScannerSetup) -> None:
	"""Nodes 1, 2 and 5–7 in one fresh context: load the site, take the first look, run the gate, and on a valid
	page look for the banner while it is still open."""
	settings = setup.settings
	files = FIRST_LOOK_FILES
	session, first_look = await load_site(browser, record.url, settings, record.scan_dir, files.har_prefix)
	try:
		await take_snapshot(session, first_look, settings)
		note_look(first_look, record.scan_dir, files)
		record.first_look = first_look
		record.gate = await run_gate(first_look, setup.gate_agent)
		log_gate(record.gate)
		await detect_banner(session.page, record, setup)
		await save_downloads(session.recorder, record.scan_dir, files.har_prefix)
	finally:
		await session.close()


async def detect_banner(page: Page, record: ScanRecord, setup: ScannerSetup) -> None:
	"""Nodes 5–7 on a page that passed the gate: search for the banner, then run the vision check (node 7) if the
	search found nothing and did not stop on an error."""
	if record.gate is None or record.gate.status != "valid" or record.first_look is None:
		return
	settings = setup.settings
	record.banner = await search_for_banner(page, record.scan_dir, settings, setup.cmp_rules)
	if record.banner.hit is not None or record.banner.error is not None:
		return
	await run_vision_check(
		page, record.banner, record.scan_dir, record.first_look, setup.vision_agent, settings.timeout_s
	)


def note_look(look: FirstLook, scan_dir: Path, files: PageFiles) -> None:
	"""Tell the user what a look found and write its page code and screenshot under `files`."""
	log_first_look(look)
	log_snapshot(look)
	write_page_files(look, scan_dir, files)


def finish_site(
	record: ScanRecord, settings: WebComplySettings, browser_version: str, run: RunIndex | None = None
) -> None:
	"""End one site: seal its folder (node 13), write `result.json` with the seal hash when there is a verdict (for
	now only INCONCLUSIVE and pending, node 4), and add the site to `run`, if given."""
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


async def scan(url: str, setup: ScannerSetup, browser: Browser, run: RunIndex | None = None) -> ScanRecord:
	"""Scan one clean URL (see `urls.clean_url`) in a fresh context of the shared `browser`. Always writes
	`scan_record.json`. A captcha site is left for `handle_captcha_sites`; any other is finished and added to `run`."""
	record = create_scan_record(url, setup.settings.scans_dir)
	token = current_scan_dir.set(record.scan_dir)
	try:
		log.info("scan %s started: %s (site domain %s)", record.scan_id, url, record.site_domain)
		settings = setup.settings
		log.debug("timeout %gs, traffic wait %gs, dir %s", settings.timeout_s, settings.traffic_wait_s, record.scan_dir)
		await look_at_site(browser, record, setup)
		log.info("scan %s finished", record.scan_id)
	finally:
		write_record(record)
		current_scan_dir.reset(token)
	if record.gate is not None and record.gate.status != "captcha":
		finish_site(record, setup.settings, browser.version, run)
	return record


async def solve_with_human(
	session: BrowserSession, record: ScanRecord, setup: ScannerSetup, prompter: CaptchaPrompter
) -> None:
	"""Node 3: wait for a person to solve the captcha in this session, then take a new look at the page and run the
	full gate on it. Raises `SiteAbortedError` when the person types `abort`."""
	step = record.captcha
	if step is None:
		return
	settings = setup.settings
	watcher = CaptchaWatcher(session, prompter, settings, record.url)
	look = await watcher.watch(step)
	if look is None:
		note_unsolved(step, settings.captcha_wait_s)
		return
	note_look(look, record.scan_dir, AFTER_CAPTCHA_FILES)
	gate = await run_gate(look, setup.gate_agent)
	log_gate(gate)
	apply_human_step(record, look, gate)


async def reload_captcha_site(
	record: ScanRecord, setup: ScannerSetup, browser: Browser, prompter: CaptchaPrompter
) -> None:
	"""Node 3: load a captcha site again in a fresh context, give a self-clearing challenge 2 s, and run the gate.
	Still a captcha: a person solves it in this context. Then the banner search runs on a valid page."""
	settings = setup.settings
	files = CAPTCHA_RELOAD_FILES
	session, look = await load_site(browser, record.url, settings, record.scan_dir, files.har_prefix)
	try:
		cleared = await wait_after_reload(session, look, record.url, settings)
		cookie_names = []
		if cleared is None:
			await take_snapshot(session, look, settings)
		else:
			look, cookie_names = cleared
		note_look(look, record.scan_dir, files)
		gate = await run_gate(look, setup.gate_agent)
		log_gate(gate)
		apply_reload(record, look, gate, cookie_names)
		if gate.status == "captcha":
			await solve_with_human(session, record, setup, prompter)
		await detect_banner(session.page, record, setup)
		await save_downloads(session.recorder, record.scan_dir, files.har_prefix)
	finally:
		await session.close()


async def handle_captcha_site(
	record: ScanRecord, setup: ScannerSetup, browser: Browser, prompter: CaptchaPrompter, run: RunIndex
) -> bool:
	"""Reload and finish one captcha site of the round. Returns False when the person typed `abort`: its scan folder
	is then deleted."""
	aborted = False
	token = current_scan_dir.set(record.scan_dir)
	try:
		log.info("captcha site %s: loading it again in a fresh context", record.url)
		await reload_captcha_site(record, setup, browser, prompter)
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
	"""Node 3, after all other sites: by `captcha_mode`, a person solves the captchas now, or the sites are only
	recorded (skip, deferred to the pending file, or no one to ask). Returns the IDs of the sites the person
	aborted (nothing is kept for them)."""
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


async def scan_batch(
	urls: list[str],
	setup: ScannerSetup,
	browser: Browser,
	prompter: CaptchaPrompter | None = None,
	rejected: list[RejectedLine] | None = None,
) -> list[ScanRecord]:
	"""Scan clean URLs one after another, pausing `pause_s` between sites; captcha sites are handled at the end
	(node 3). Writes the run index `scans/runs/<run_id>.json` with the `rejected` lines of the URL file. Returns the
	records of all sites not aborted."""
	with count_run_usage() as llm_usage:
		run = start_run(setup.settings, rejected or [], llm_usage)
		log.info("run %s: index at %s", run.run_id, run.path)
		records = []
		for index, url in enumerate(urls):
			if index > 0:
				await pause_between_sites(setup.settings.pause_s)
			log.info("site %d of %d", index + 1, len(urls))
			records.append(await scan(url, setup, browser, run))
		captcha_records = [record for record in records if record.gate is not None and record.gate.status == "captcha"]
		aborted = set()
		if captcha_records:
			aborted = await handle_captcha_sites(captcha_records, setup, browser, prompter, run)
		end_run(run)
	return [record for record in records if record.scan_id not in aborted]

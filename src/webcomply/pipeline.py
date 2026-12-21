import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Browser

from webcomply.active_scan import current_scan_dir
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.gate import log_gate, run_gate
from webcomply.loader import load_site, log_first_look
from webcomply.records import FirstLook, ScanRecord
from webcomply.snapshot import log_snapshot, take_snapshot
from webcomply.urls import find_site_domain
from webcomply.writer import save_downloads, write_page_files, write_record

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


async def take_first_look(browser: Browser, record: ScanRecord, settings: WebComplySettings) -> FirstLook:
	"""Node 1: load the site, take the light snapshot, write its files. Fills `record.first_look`."""
	session, first_look = await load_site(browser, record.url, settings, record.scan_dir)
	record.first_look = first_look
	try:
		await take_snapshot(session, first_look, settings)
		log_first_look(first_look)
		log_snapshot(first_look)
		write_page_files(first_look, record.scan_dir)
		await save_downloads(session.recorder, record.scan_dir)
	finally:
		await session.close()  # writes the HAR; later nodes will keep the session open and evidence.py closes it
	return first_look


async def scan(url: str, setup: ScannerSetup, browser: Browser) -> ScanRecord:
	"""Scan one site, given as a clean URL (see `urls.clean_url`), in its own context of the shared `browser`.
	`scan_record.json` is written at the end, whatever happened."""
	record = create_scan_record(url, setup.settings.scans_dir)
	token = current_scan_dir.set(record.scan_dir)
	try:
		log.info("scan %s started: %s (site domain %s)", record.scan_id, url, record.site_domain)
		settings = setup.settings
		log.debug("timeout %gs, traffic wait %gs, dir %s", settings.timeout_s, settings.traffic_wait_s, record.scan_dir)
		first_look = await take_first_look(browser, record, settings)
		record.gate = await run_gate(first_look, setup.gate_agent)
		log_gate(record.gate)
		log.info("scan %s finished", record.scan_id)
	finally:
		write_record(record)
		current_scan_dir.reset(token)
	return record


async def scan_batch(urls: list[str], setup: ScannerSetup, browser: Browser) -> list[ScanRecord]:
	"""Scan clean URLs one after another, pausing `pause_s` between sites (browser conduct: slow pacing)."""
	pause_s = setup.settings.pause_s
	records = []
	for index, url in enumerate(urls):
		if index > 0:
			log.info("pausing %.0fs before the next site", pause_s)
			await asyncio.sleep(pause_s)
		log.info("site %d of %d", index + 1, len(urls))
		records.append(await scan(url, setup, browser))
	return records

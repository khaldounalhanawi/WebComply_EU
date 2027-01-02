import asyncio
import io
import json
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Browser, Page

from webcomply.cli import TerminalPrompter
from webcomply.config import CaptchaMode, ScannerSetup, WebComplySettings
from webcomply.human_captcha import (
	apply_human_step,
	apply_reload,
	choose_captcha_mode,
	mark_captcha_sites,
	note_unsolved,
)
from webcomply.pipeline import scan_multiple
from webcomply.records import FirstLook, GateResult, ScanRecord
from webcomply.urls import read_url_file
from webcomply.writer import delete_scan_folder

CAPTCHA_GATE = GateResult(status="captcha", rule="V2", reason="V2: Cloudflare challenge page", vendor="Cloudflare")


HumanAction = Callable[[Page], Coroutine[Any, Any, None]]


class FakePrompter:
	"""Stands in for the person: answers the 'solve now?' question,
	does `action` in the captcha page when asked to solve it, and
	types `commands` one by one (then nothing more)."""

	def __init__(
		self,
		solve_now: bool = True,
		commands: list[str] | None = None,
		browser: Browser | None = None,
		action: HumanAction | None = None,
	) -> None:
		self.solve_now = solve_now
		self.commands = commands or []
		self.browser = browser
		self.action = action
		self.counts: list[int] = []
		self.asked: list[str] = []
		self.tasks: list[asyncio.Task] = []

	async def confirm_captcha_round(self, count: int) -> bool:
		self.counts.append(count)
		return self.solve_now

	async def ask_to_solve(self, url: str, wait_s: float) -> None:
		self.asked.append(url)
		if self.action is not None and self.browser is not None:
			page = self.browser.contexts[-1].pages[0]  # the captcha site's context is the only one open now
			self.tasks.append(asyncio.create_task(self.action(page)))

	async def read_command(self) -> str:
		if not self.commands:
			await asyncio.Event().wait()  # the person types nothing more
		await asyncio.sleep(0.3)
		return self.commands.pop(0)


async def click_solve(page: Page) -> None:
	await asyncio.sleep(0.3)
	await page.click("#solve")


async def close_window(page: Page) -> None:
	await asyncio.sleep(0.3)
	await page.close()


async def close_during_check(page: Page) -> None:
	"""The page moves on to another challenge that loads slowly; the
	window is closed while the tool checks it."""
	await asyncio.sleep(0.3)
	await page.evaluate("location.href = '/challenge-slow'")
	await asyncio.sleep(1)
	await page.close()


async def reveal_page(page: Page) -> None:
	"""A captcha that disappears without a navigation: the page shows
	its content in place."""
	await page.evaluate("document.body.innerHTML = '<h1>Welcome</h1><p>' + 'Real content. '.repeat(30) + '</p>'")


def make_record(tmp_path: Path, name: str) -> ScanRecord:
	scan_dir = tmp_path / name
	scan_dir.mkdir()
	return ScanRecord(
		scan_id=name,
		url=f"https://{name}/",
		site_domain=name,
		scan_dir=scan_dir,
		started_at=datetime.now(UTC),
		first_look=FirstLook(attempts=1, status=403),
		gate=CAPTCHA_GATE,
	)


@pytest.mark.parametrize(
	("mode", "prompter", "chosen"),
	[
		("skip", FakePrompter(True), "skip"),
		("defer", FakePrompter(True), "defer"),
		("ask", None, "no_human"),
		("ask", FakePrompter(True), "solve"),
		("ask", FakePrompter(False), "defer"),
	],
)
async def test_chosen_captcha_mode(mode: CaptchaMode, prompter: FakePrompter | None, chosen: str) -> None:
	assert await choose_captcha_mode(2, mode, prompter) == chosen


async def test_human_is_asked_once_for_all_sites() -> None:
	prompter = FakePrompter(True)
	await choose_captcha_mode(3, "ask", prompter)
	assert prompter.counts == [3]


def test_deferred_sites_go_to_a_pending_file(tmp_path: Path) -> None:
	records = [make_record(tmp_path, "a.example"), make_record(tmp_path, "b.example")]
	mark_captcha_sites(records, "defer", tmp_path)
	pending = list(tmp_path.glob("pending_captcha_*.txt"))
	assert len(pending) == 1
	assert read_url_file(pending[0]) == ["https://a.example/", "https://b.example/"]  # batch reads it again
	saved = json.loads((records[0].scan_dir / "scan_record.json").read_text(encoding="utf-8"))
	assert saved["captcha"]["outcome"] == "deferred"
	assert saved["gate"]["status"] == "captcha"


def test_skipped_sites_write_no_pending_file(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	mark_captcha_sites([record], "skip", tmp_path)
	assert list(tmp_path.glob("pending_*")) == []
	assert record.captcha is not None
	assert record.captcha.outcome == "skipped"
	assert record.captcha.first_gate == CAPTCHA_GATE


def test_reload_without_captcha_becomes_the_first_look(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	old_look = record.first_look
	new_look = FirstLook(attempts=1, status=200)
	new_gate = GateResult(status="valid", reason="V5 off", gate_unsure=True)
	apply_reload(record, new_look, new_gate, [])
	assert record.first_look is new_look
	assert record.gate is new_gate
	assert record.captcha is not None
	assert record.captcha.outcome == "no_captcha_on_reload"
	assert record.captcha.captcha_looks == [old_look]
	assert record.captcha.first_gate == CAPTCHA_GATE


def test_reload_with_captcha_stays_captcha(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	apply_reload(record, FirstLook(attempts=1, status=403), CAPTCHA_GATE, [])
	assert record.captcha is not None
	assert record.captcha.outcome == "captcha_on_reload"
	assert record.gate is not None
	assert record.gate.status == "captcha"


@pytest.mark.browser
async def test_captcha_site_is_loaded_again_at_the_end(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	prompter = FakePrompter(True)
	urls = [f"{site_url}/challenge-once?id=end", f"{site_url}/ok.html"]
	records = await scan_multiple(urls, ScannerSetup(settings=settings), browser, prompter)
	captcha_record = records[0]
	assert prompter.counts == [1]
	assert captcha_record.gate is not None
	assert captcha_record.gate.status == "valid"
	assert captcha_record.captcha is not None
	assert captcha_record.captcha.outcome == "no_captcha_on_reload"
	reload = captcha_record.first_look
	other_site = records[1].first_look
	first_pass = captcha_record.captcha.captcha_looks[0]
	assert reload is not None
	assert other_site is not None
	times = [first_pass.t_snapshot, other_site.t_snapshot, reload.t_snapshot]
	assert times == sorted(time for time in times if time is not None)  # the captcha site's reload comes last
	assert first_pass.screenshot_file == "screenshots/01_first_look.png"
	assert reload.screenshot_file == "screenshots/02_captcha_reload.png"
	assert reload.har_file == "network/captcha-attempt-1.har"
	for path in ("screenshots/01_first_look.png", "screenshots/02_captcha_reload.png", "captcha_reload.html.txt"):
		assert (captcha_record.scan_dir / path).exists()


@pytest.mark.browser
async def test_unsolved_captcha_ends_after_the_deadline(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.captcha_wait_s = 1.5
	prompter = FakePrompter(commands=["hello"])  # not a command: the wait goes on
	records = await scan_multiple([f"{site_url}/challenge"], ScannerSetup(settings=settings), browser, prompter)
	record = records[0]

	assert prompter.asked == [f"{site_url}/challenge"]
	assert record.gate is not None
	assert record.gate.status == "captcha"
	step = record.captcha
	assert step is not None
	assert step.outcome == "not_solved_in_time"
	assert step.ended_by == "timeout"
	assert record.banner is None  # still a captcha: no banner search
	assert step.human_assisted
	assert step.started_at is not None
	assert step.ended_at is not None
	assert 1.5 <= (step.ended_at - step.started_at).total_seconds() < 5
	saved = json.loads((record.scan_dir / "scan_record.json").read_text(encoding="utf-8"))
	assert saved["captcha"]["captcha_looks"][0]["screenshot_file"] == "screenshots/01_first_look.png"
	assert saved["first_look"]["screenshot_file"] == "screenshots/02_captcha_reload.png"
	result = json.loads((record.scan_dir / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "INCONCLUSIVE"
	assert result["reason_code"] == "captcha_unsolved"
	sums = (record.scan_dir / "SHA256SUMS").read_text(encoding="utf-8")
	assert "screenshots/02_captcha_reload.png" in sums  # sealed after the captcha round, not before


@pytest.mark.browser
async def test_deferred_captcha_site_is_not_loaded_again(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	url = f"{site_url}/challenge"
	records = await scan_multiple([url], ScannerSetup(settings=settings), browser, FakePrompter(False))
	record = records[0]

	assert record.captcha is not None
	assert record.captcha.outcome == "deferred"
	assert not (record.scan_dir / "screenshots/02_captcha_reload.png").exists()
	pending = list(settings.scans_dir.glob("pending_captcha_*.txt"))
	assert read_url_file(pending[0]) == [url]
	result = json.loads((record.scan_dir / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "pending"
	assert result["reason_code"] == "captcha_deferred"
	assert result["seal_hash"] is not None  # pending sites are sealed too
	index_file = next((settings.scans_dir / "runs").glob("*.json"))
	sites = json.loads(index_file.read_text(encoding="utf-8"))["sites"]
	assert sites == [
		{
			"scan_id": record.scan_id,
			"url": url,
			"status": "pending",
			"reason_code": "captcha_deferred",
			"seal_hash": result["seal_hash"],
			"folder": record.scan_dir.name,
			"llm_usage": [],
		}
	]


@pytest.mark.browser
async def test_skipped_captcha_site_is_inconclusive(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.captcha_mode = "skip"
	records = await scan_multiple([f"{site_url}/challenge"], ScannerSetup(settings=settings), browser, FakePrompter())
	result = json.loads((records[0].scan_dir / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "INCONCLUSIVE"
	assert result["reason_code"] == "captcha_skipped"
	assert result["captcha_outcome"] == "skipped"


@pytest.mark.browser
async def test_valid_sites_get_no_captcha_step(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	prompter = FakePrompter(True)
	records = await scan_multiple([f"{site_url}/ok.html"], ScannerSetup(settings=settings), browser, prompter)
	assert records[0].captcha is None
	assert prompter.counts == []  # nobody is bothered when no site needs a captcha


def test_human_step_that_solved_it(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	apply_reload(record, FirstLook(attempts=1, status=403), CAPTCHA_GATE, [])
	after = FirstLook(attempts=1, status=200)
	apply_human_step(record, after, GateResult(status="valid", reason="V5 off", gate_unsure=True))
	assert record.first_look is after
	assert record.captcha is not None
	assert record.captcha.outcome == "solved"
	assert len(record.captcha.captcha_looks) == 2  # the first pass and the reload
	assert record.captcha.reload_gate is CAPTCHA_GATE


def test_captcha_after_the_human_step_ends_the_site(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	apply_reload(record, FirstLook(attempts=1, status=403), CAPTCHA_GATE, [])
	apply_human_step(record, FirstLook(attempts=1, status=403), CAPTCHA_GATE)
	assert record.captcha is not None
	assert record.captcha.outcome == "captcha_after_human"


def test_closed_window_is_not_a_timeout(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	apply_reload(record, FirstLook(attempts=1, status=403), CAPTCHA_GATE, [])
	assert record.captcha is not None
	record.captcha.ended_by = "window_closed"
	note_unsolved(record.captcha, 180)
	assert record.captcha.outcome == "window_closed"


def test_only_scan_folders_are_deleted(tmp_path: Path) -> None:
	scans_dir = tmp_path / "scans"
	scan_dir = scans_dir / "20261222T120000Z_example.com"
	scan_dir.mkdir(parents=True)
	with pytest.raises(ValueError, match="not a scan folder"):
		delete_scan_folder(tmp_path, scans_dir)
	delete_scan_folder(scan_dir, scans_dir)
	assert not scan_dir.exists()
	assert scans_dir.exists()


async def test_terminal_prompter_reads_typed_lines() -> None:
	prompter = TerminalPrompter(io.StringIO("  Done \nabort\n"))
	assert await prompter.read_command() == "done"
	assert await prompter.read_command() == "abort"


@pytest.mark.browser
async def test_solved_captcha_gives_a_new_first_look(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.captcha_wait_s = 20
	settings.traffic_wait_s = 1.5  # long enough for the real page's own cookie to arrive
	prompter = FakePrompter(browser=browser, action=click_solve)
	records = await scan_multiple([f"{site_url}/captcha-solve"], ScannerSetup(settings=settings), browser, prompter)
	record = records[0]
	step = record.captcha

	assert step is not None
	assert step.outcome == "solved"
	assert step.ended_by == "navigation"
	assert step.human_assisted
	assert "cf_clearance" in step.cookies_from_captcha  # set by the solve
	assert "site_tracker" not in step.cookies_from_captcha  # set by the real page: counts against the site
	look = record.first_look
	assert look is not None
	assert look.final_url == f"{site_url}/real-page"
	assert look.redirect_chain == [f"{site_url}/captcha-solved", f"{site_url}/real-page"]
	request_urls = [entry.url for entry in look.requests]
	assert f"{site_url}/captcha-solve" not in request_urls  # the network log starts at the solve navigation
	assert {cookie.name for cookie in look.cookies} >= {"cf_clearance", "site_tracker"}
	assert record.gate is not None
	assert record.gate.status == "valid"
	assert len(step.captcha_looks) == 2
	assert look.screenshot_file == "screenshots/03_after_captcha.png"
	assert (record.scan_dir / "after_captcha.html.txt").exists()
	assert record.banner is not None  # node 5 looked at the solved page, in the same context
	assert record.banner.hit is None


@pytest.mark.browser
async def test_challenge_that_reloads_itself_keeps_the_wait_going(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.captcha_wait_s = 3
	records = await scan_multiple(
		[f"{site_url}/challenge-reloads"], ScannerSetup(settings=settings), browser, FakePrompter()
	)
	step = records[0].captcha
	assert step is not None
	assert step.outcome == "not_solved_in_time"  # the new page was a captcha too, so the wait went on
	assert len(step.captcha_looks) == 1  # the quick check writes nothing into the record
	assert records[0].banner is None  # still a captcha: no banner search


@pytest.mark.browser
async def test_done_without_navigation(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	settings.captcha_wait_s = 20
	prompter = FakePrompter(commands=["done"], browser=browser, action=reveal_page)
	records = await scan_multiple([f"{site_url}/captcha-solve"], ScannerSetup(settings=settings), browser, prompter)
	record = records[0]
	assert record.captcha is not None
	assert record.captcha.outcome == "solved"
	assert record.captcha.ended_by == "done"
	assert record.gate is not None
	assert record.gate.status != "captcha"


@pytest.mark.browser
async def test_done_on_a_page_still_showing_the_captcha(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.captcha_wait_s = 20
	records = await scan_multiple(
		[f"{site_url}/challenge"], ScannerSetup(settings=settings), browser, FakePrompter(commands=["done"])
	)
	record = records[0]
	assert record.captcha is not None
	assert record.captcha.outcome == "captcha_after_human"
	assert record.gate is not None
	assert record.gate.status == "captcha"


@pytest.mark.browser
async def test_abort_keeps_nothing_of_the_site(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	urls = [f"{site_url}/challenge", f"{site_url}/ok.html"]
	records = await scan_multiple(urls, ScannerSetup(settings=settings), browser, FakePrompter(commands=["abort"]))
	assert [record.url for record in records] == [f"{site_url}/ok.html"]
	folders = [path for path in settings.scans_dir.iterdir() if path.is_dir() and path.name != "runs"]
	assert folders == [records[0].scan_dir]  # the aborted site's folder is gone
	index_file = next((settings.scans_dir / "runs").glob("*.json"))
	sites = json.loads(index_file.read_text(encoding="utf-8"))["sites"]
	assert [site["status"] for site in sites] == ["complete", "aborted"]  # ok.html first: captcha sites finish last
	assert sites[1]["folder"] is None
	assert sites[1]["seal_hash"] is None


@pytest.mark.browser
async def test_closing_the_window_ends_the_wait(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	settings.captcha_wait_s = 20
	prompter = FakePrompter(browser=browser, action=close_window)
	records = await scan_multiple([f"{site_url}/challenge"], ScannerSetup(settings=settings), browser, prompter)
	assert records[0].captcha is not None
	assert records[0].captcha.outcome == "window_closed"


@pytest.mark.browser
async def test_closing_the_window_during_a_check(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	settings.captcha_wait_s = 20
	urls = [f"{site_url}/challenge", f"{site_url}/ok.html"]
	prompter = FakePrompter(browser=browser, action=close_during_check)
	records = await scan_multiple(urls, ScannerSetup(settings=settings), browser, prompter)
	step = records[0].captcha
	assert step is not None
	assert step.outcome == "window_closed"
	assert records[0].gate is not None
	assert records[0].gate.status == "captcha"


@pytest.mark.browser
async def test_challenge_that_clears_itself_after_the_reload(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	prompter = FakePrompter()
	urls = [f"{site_url}/challenge-clears?id=self"]
	records = await scan_multiple(urls, ScannerSetup(settings=settings), browser, prompter)
	record = records[0]
	assert prompter.asked == []
	step = record.captcha
	assert step is not None
	assert step.outcome == "no_captcha_on_reload"
	assert "cf_chl" in step.cookies_from_captcha  # set by the challenge, not by the site
	look = record.first_look
	assert look is not None
	assert look.final_url == f"{site_url}/real-page"
	request_urls = [entry.url for entry in look.requests]
	assert urls[0] not in request_urls  # the look starts where the challenge moved on
	assert record.gate is not None
	assert record.gate.status == "valid"


def test_reload_without_a_first_look_is_a_bug(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	record.first_look = None
	with pytest.raises(ValueError, match="first look and gate"):
		apply_reload(record, FirstLook(attempts=1, status=200), CAPTCHA_GATE, [])


def test_human_step_without_a_captcha_step_is_a_bug(tmp_path: Path) -> None:
	record = make_record(tmp_path, "a.example")
	with pytest.raises(ValueError, match="captcha step"):
		apply_human_step(record, FirstLook(attempts=1, status=200), CAPTCHA_GATE)

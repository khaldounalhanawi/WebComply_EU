import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from webcomply.browser import BrowserSession
from webcomply.config import CaptchaMode, WebComplySettings
from webcomply.gate import check_validity
from webcomply.loader import look_again
from webcomply.records import CaptchaOutcome, CaptchaStep, FirstLook, GateResult, ScanRecord
from webcomply.snapshot import take_snapshot
from webcomply.writer import write_pending_file, write_record

log = logging.getLogger(__name__)

RELOAD_WAIT_S = 2  # after the fresh load of a captcha site, time for a challenge that clears itself (user)
# The mode a run really uses for its captcha sites: `ask` turns into solve or defer by the human's answer, or into
# no_human (works like skip) when no one can be asked.
ChosenCaptchaMode = Literal["solve", "defer", "skip", "no_human"]
# What each mode that only records the sites writes into `CaptchaStep.outcome`.
RECORDED_OUTCOMES: dict[ChosenCaptchaMode, CaptchaOutcome] = {
	"defer": "deferred",
	"skip": "skipped",
	"no_human": "no_human",
}


class CaptchaPrompter(Protocol):
	"""Talks to the human about captcha sites. The CLI asks in the
	terminal; the API will use a scan status later. The pipeline never
	talks to the user itself."""

	async def confirm_captcha_round(self, count: int) -> bool:
		"""True: solve the `count` captcha sites now; False: defer
		them to the pending file."""
		...

	async def ask_to_solve(self, url: str, wait_s: float) -> None:
		"""Tell the person to solve the captcha of `url` in the
		browser window within `wait_s` seconds."""
		...

	async def read_command(self) -> str:
		"""The next line the person typed, trimmed and lowercased
		(`done`, `abort`, ...). Waits until there is one."""
		...


class SiteAbortedError(Exception):
	"""The person typed `abort`: skip this site and write nothing for
	it."""


async def choose_captcha_mode(count: int, mode: CaptchaMode, prompter: CaptchaPrompter | None) -> ChosenCaptchaMode:
	"""The mode this run uses for its `count` captcha sites. `skip`
	and `defer` stay as they are; `ask` asks the human once (solve now
	or defer), or becomes `no_human` when there is no one to ask."""
	if mode != "ask":
		return mode
	if prompter is None:
		log.warning("%d captcha site(s) recorded as captcha: no one can solve them (headless or no terminal)", count)
		return "no_human"
	if await prompter.confirm_captcha_round(count):
		return "solve"
	return "defer"


def mark_captcha_sites(records: list[ScanRecord], mode: ChosenCaptchaMode, scans_dir: Path) -> None:
	"""For a mode that only records the sites (defer, skip, no_human):
	note in each record why the captcha stays, and write the pending
	file when the sites are deferred."""
	outcome = RECORDED_OUTCOMES[mode]
	for record in records:
		if record.gate is None:
			continue
		record.captcha = CaptchaStep(outcome=outcome, first_gate=record.gate)
		write_record(record)
	if outcome != "deferred":
		return
	urls = [record.url for record in records]
	path = write_pending_file(urls, scans_dir)
	log.warning("%d captcha site(s) deferred; scan them again with: webcomply batch %s", len(urls), path)


async def take_new_look(
	session: BrowserSession, url: str, settings: WebComplySettings, start: tuple[int, int]
) -> tuple[FirstLook, list[str]] | None:
	"""Read the names of the cookies set while the captcha was solved,
	then take a new first look (snapshot taken) whose requests and
	redirect chain begin at `start`. Returns both; None if the window
	was closed meanwhile."""
	try:
		cookies = await session.context.cookies()
		cookie_names = [cookie.get("name", "") for cookie in cookies]
		session.recorder.start_look(start)
		look = await look_again(session, url, settings)
		await take_snapshot(session, look, settings)
	except PlaywrightError:
		if session.page.is_closed():
			return None
		raise
	return look, cookie_names


async def wait_after_reload(
	session: BrowserSession, look: FirstLook, url: str, settings: WebComplySettings
) -> tuple[FirstLook, list[str]] | None:
	"""Give the reloaded captcha page `RELOAD_WAIT_S`: a challenge
	that clears itself navigates away. If the main page moved on, the
	new look (and the cookies set so far) as in `take_new_look`;
	otherwise None."""
	if not look.loaded:
		return None
	navigations = len(session.recorder.route)
	await asyncio.sleep(RELOAD_WAIT_S)
	if len(session.recorder.route) == navigations:
		return None
	log.info("the page moved on by itself within %g s; the look starts there", RELOAD_WAIT_S)
	return await take_new_look(session, url, settings, session.recorder.navigation_start)


def apply_reload(record: ScanRecord, look: FirstLook, gate: GateResult, cookie_names: list[str]) -> None:
	"""Put the fresh load in the record. The earlier look moves into
	`record.captcha` as evidence, so `first_look` and `gate` describe
	the latest look; without a captcha on it, the scan goes on from
	there. `cookie_names`: set by a challenge that cleared itself, not
	by the site."""
	if record.gate is None or record.first_look is None:
		raise ValueError("apply_reload needs the record's first look and gate")
	outcome: CaptchaOutcome = "captcha_on_reload" if gate.status == "captcha" else "no_captcha_on_reload"
	record.captcha = CaptchaStep(
		outcome=outcome, first_gate=record.gate, captcha_looks=[record.first_look], cookies_from_captcha=cookie_names
	)
	record.first_look = look
	record.gate = gate
	if outcome == "no_captcha_on_reload":
		log.info("no captcha on the fresh load: the scan goes on without a human step")
	else:
		log.warning("captcha again on the fresh load: a human is needed")


class CaptchaWatcher:
	"""Watches the captcha page while a person solves it, until the
	page moves on to one without captcha signs, the person types
	`done` or `abort`, the window is closed, or the one deadline
	(`captcha_wait_s`) passes."""

	def __init__(
		self, session: BrowserSession, prompter: CaptchaPrompter, settings: WebComplySettings, url: str
	) -> None:
		self.session = session
		self.prompter = prompter
		self.settings = settings
		self.url = url
		self.navigations: asyncio.Queue[None] = asyncio.Queue()  # one item per navigation of the main page
		self.closed = asyncio.Event()

	def on_navigated(self, frame: Frame) -> None:
		if frame == self.session.page.main_frame:
			self.navigations.put_nowait(None)

	def on_closed(self, page: Page) -> None:
		self.closed.set()

	async def watch(self, step: CaptchaStep) -> FirstLook | None:
		"""Ask the person, wait, and note the human step in `step`.
		Returns the new first look (snapshot taken, no files written)
		once the captcha seems solved; None when the wait ran out or
		the window was closed (`step.ended_by` says which). Raises
		`SiteAbortedError` on `abort`."""
		page = self.session.page
		page.on("framenavigated", self.on_navigated)
		page.on("close", self.on_closed)
		step.human_assisted = True
		step.started_at = datetime.now(UTC)
		try:
			await page.bring_to_front()
			await self.prompter.ask_to_solve(self.url, self.settings.captcha_wait_s)
			return await self.wait_for_solve(step)
		finally:
			page.remove_listener("framenavigated", self.on_navigated)
			page.remove_listener("close", self.on_closed)
			step.ended_at = datetime.now(UTC)

	async def wait_for_solve(self, step: CaptchaStep) -> FirstLook | None:
		"""Wait until the captcha seems solved, within one deadline
		that nothing moves. Returns the new look, or None on timeout
		or a closed window (`step.ended_by` says which); raises
		`SiteAbortedError` on `abort`."""
		deadline = time.monotonic() + self.settings.captcha_wait_s
		while True:
			remaining_s = deadline - time.monotonic()
			event = await self.next_event(remaining_s) if remaining_s > 0 else "timeout"
			if event == "abort":
				raise SiteAbortedError
			if event == "timeout" or event == "window_closed":
				step.ended_by = event
				return None
			if event != "done" and event != "navigation":
				if event:
					log.info("type done (the captcha is solved) or abort (skip this site), then Enter")
				continue
			new_look = await self.look_at_page(event)
			if new_look is None:  # the window was closed while the page was being checked
				step.ended_by = "window_closed"
				return None
			look, cookie_names = new_look
			if event == "navigation" and still_captcha(look):
				continue
			step.ended_by = event
			step.cookies_from_captcha = cookie_names
			return look

	async def next_event(self, remaining_s: float) -> str:
		"""Whatever comes first: the window closing, a typed line
		(returned as typed), the main page navigating, or the deadline
		("timeout")."""
		command = asyncio.ensure_future(self.prompter.read_command())
		waiters = {
			asyncio.ensure_future(self.closed.wait()): "window_closed",
			command: "command",
			asyncio.ensure_future(self.navigations.get()): "navigation",
		}
		finished, pending = await asyncio.wait(waiters, timeout=remaining_s, return_when=asyncio.FIRST_COMPLETED)
		for task in pending:
			task.cancel()
		chosen = [task for task in waiters if task in finished]  # in the order above, if several came at once
		if not chosen:
			return "timeout"
		for task in chosen[1:]:
			if waiters[task] == "navigation":
				self.navigations.put_nowait(None)  # not lost: handled on the next round
		if chosen[0] is command:
			return command.result()
		return waiters[chosen[0]]

	async def look_at_page(self, event: Literal["done", "navigation"]) -> tuple[FirstLook, list[str]] | None:
		"""A new look after `done` (it starts now) or a navigation (it
		starts where that navigation began)."""
		recorder = self.session.recorder
		start = recorder.mark_now() if event == "done" else recorder.navigation_start
		return await take_new_look(self.session, self.url, self.settings, start)


def still_captcha(look: FirstLook) -> bool:
	"""Quick check after the main page navigated during the wait: the
	plain gate checks (V1–V4, no LLM, no files). A captcha there (a
	challenge that reloads itself, a wrong answer, another vendor)
	means keep waiting."""
	quick_gate = check_validity(look)
	if quick_gate.status != "captcha":
		return False
	log.info("the page changed but still shows a captcha (%s); waiting", quick_gate.reason)
	return True


def apply_human_step(record: ScanRecord, look: FirstLook, gate: GateResult) -> None:
	"""Put the look after the human step in the record: the captcha
	page moves to `captcha_looks`, and the new look is judged on its
	own from here on. A captcha on it ends the site."""
	step = record.captcha
	if step is None or record.first_look is None:
		raise ValueError("apply_human_step needs the record's captcha step and first look")
	step.captcha_looks.append(record.first_look)
	step.reload_gate = record.gate
	record.first_look = look
	record.gate = gate
	if gate.status == "captcha":
		step.outcome = "captcha_after_human"
		log.warning("captcha still there after the human step; the site stops here")
	else:
		step.outcome = "solved"
		log.info("captcha solved by a human (ended by %s); the page is scanned as a new first visit", step.ended_by)


def note_unsolved(step: CaptchaStep, wait_s: float) -> None:
	"""The wait ended without a solve: the site stays captcha."""
	if step.ended_by == "window_closed":
		step.outcome = "window_closed"
		log.warning("the browser window was closed during the captcha wait; recorded as captcha")
		return
	step.outcome = "not_solved_in_time"
	log.warning("captcha not solved in time (%g s); recorded as captcha", wait_s)

import asyncio
import logging
import os
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal, TextIO

import typer
from dotenv import load_dotenv
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from webcomply.browser import BrowserUnavailableError, open_browser
from webcomply.button_llm import create_button_agent
from webcomply.cmp_rules import CmpRulesError
from webcomply.config import CaptchaMode, ScannerSetup, WebComplySettings
from webcomply.gate_llm import create_gate_agent
from webcomply.human_captcha import CaptchaPrompter
from webcomply.judge import judge_folder
from webcomply.llm import describe_model, ping_model
from webcomply.loader import describe_redirect
from webcomply.logging_setup import setup_logging
from webcomply.pipeline import scan_multiple
from webcomply.records import LlmStepUsage, RuleState, ScanRecord, ScanResult
from webcomply.run_index import PING_STEP, RejectedLine
from webcomply.telemetry import start_traces
from webcomply.urls import clean_url, read_url_file
from webcomply.vision_llm import create_vision_agent
from webcomply.writer import RECORD_FILE

log = logging.getLogger(__name__)

app = typer.Typer(help="Check cookie-consent banners against EU rules (GDPR, ePrivacy).", no_args_is_help=True)

OutOption = Annotated[Path | None, typer.Option("--out", help="Folder for scan output (default: scans).")]
HeadlessOption = Annotated[
	bool, typer.Option("--headless", help="Run the browser without a window (no captcha help). Default: visible.")
]
NoAiOption = Annotated[
	bool,
	typer.Option("--no-ai", help="No LLM calls; pages that pass the plain gate checks are marked unsure."),
]
CaptchaOption = Annotated[
	CaptchaMode | None,
	typer.Option(
		"--captcha",
		help="Captcha sites, handled after the others: ask (solve them yourself), defer (list them in a pending "
		"file for a later run) or skip (record captcha). Default: ask.",
	),
]


STATE_STYLES: dict[RuleState, str] = {
	"PASS": "green",
	"FAIL": "bold red",
	"WARN": "yellow",
	"N/A": "dim",
	"INCONCLUSIVE": "magenta",
}


class TerminalPrompter:
	"""Asks the person at the terminal about captcha sites
	(`CaptchaPrompter` for the CLI), with the terminal bell.

	Typed lines are read by one background thread for the whole
	captcha round and handed over through a queue, so a wait that ends
	another way never swallows a line typed later."""

	def __init__(self, stream: TextIO | None = None) -> None:
		self.stream = stream or sys.stdin
		self.lines: asyncio.Queue[str] | None = None

	async def confirm_captcha_round(self, count: int) -> bool:
		typer.echo("\a", nl=False, err=True)
		sites = "1 site needs" if count == 1 else f"{count} sites need"
		answer = await asyncio.to_thread(
			typer.prompt,
			f"{sites} a captcha. Solve now (yes) or list them for a later run (defer)?",
			default="yes",
			type=Literal["yes", "defer"],  # typer asks again on any other answer
		)
		return answer == "yes"

	async def ask_to_solve(self, url: str, wait_s: float) -> None:
		lines = self.start_reading()
		while not lines.empty():
			lines.get_nowait()  # anything typed before this question is not an answer to it
		typer.echo("\a", nl=False, err=True)
		typer.secho(f"Solve the captcha for {url} in the browser window ({wait_s:g} s).", fg=typer.colors.CYAN)
		typer.echo("The scan goes on by itself once the page moves on. If it doesn't, type done + Enter.")
		typer.echo("To skip this site and keep nothing of it, type abort + Enter. Ctrl+C stops the whole run.")

	async def read_command(self) -> str:
		lines = self.start_reading()
		return await lines.get()

	def start_reading(self) -> asyncio.Queue[str]:
		"""The queue of typed lines; starts the reader thread on first
		use."""
		if self.lines is None:
			self.lines = asyncio.Queue()
			loop = asyncio.get_running_loop()
			reader = threading.Thread(target=self.read_lines, args=(loop, self.lines), daemon=True)
			reader.start()
		return self.lines

	def read_lines(self, loop: asyncio.AbstractEventLoop, lines: asyncio.Queue[str]) -> None:
		"""Runs in the reader thread until the input ends or the run
		is over."""
		for line in self.stream:
			try:
				loop.call_soon_threadsafe(lines.put_nowait, line.strip().lower())
			except RuntimeError:
				return  # the event loop is closed: the run has ended


def collect_overrides(
	out: Path | None, timeout_s: float | None, headless: bool, no_ai: bool, captcha: CaptchaMode | None
) -> dict[str, Any]:
	"""The settings the command-line options change; an option that
	was not given changes nothing."""
	overrides: dict[str, Any] = {}
	if no_ai:
		overrides["use_ai"] = False
	if captcha is not None:
		overrides["captcha_mode"] = captcha
	if out is not None:
		overrides["scans_dir"] = out
	if timeout_s is not None:
		overrides["timeout_s"] = timeout_s
	if headless:
		overrides["headless"] = True
	return overrides


def build_setup(
	out: Path | None,
	timeout_s: float | None = None,
	headless: bool = False,
	no_ai: bool = False,
	captcha: CaptchaMode | None = None,
) -> ScannerSetup:
	"""Build the `ScannerSetup`: settings from env / `.env` with the
	command-line options on top, the LLM agents unless AI is off, and
	the autoconsent rules. Exits with code 2 if a setting is invalid
	or the rules don't match their approved hash."""
	overrides = collect_overrides(out, timeout_s, headless, no_ai, captcha)
	try:
		settings = WebComplySettings(**overrides)
	except ValidationError as error:
		for problem in error.errors():
			name = ".".join(str(part) for part in problem["loc"])
			typer.echo(f"Invalid setting {name}: {problem['msg']}", err=True)
		raise typer.Exit(code=2) from error

	gate_agent = create_gate_agent(settings.gate_model) if settings.use_ai else None
	vision_agent = create_vision_agent(settings.vision_model) if settings.use_ai else None
	button_agent = create_button_agent(settings.gate_model) if settings.use_ai else None
	try:
		return ScannerSetup(
			settings=settings, gate_agent=gate_agent, vision_agent=vision_agent, button_agent=button_agent
		)
	except CmpRulesError as error:
		typer.echo(f"Cannot start: {error}", err=True)
		raise typer.Exit(code=2) from error


async def probe_ai(setup: ScannerSetup) -> tuple[ScannerSetup, list[LlmStepUsage]]:
	"""Ping the gate's LLM, and the vision LLM when it is another
	model. If one fails, the user chooses to go on without AI or to
	stop; with no one to ask (headless, or no terminal) the run stops.
	Returns the setup, without agents if the user chose to go on
	without AI, and the usage of the pings."""
	settings = setup.settings
	if setup.gate_agent is None:
		log.warning(
			"AI is off: the gate's LLM check (V5), the vision check and the button LLM are skipped; "
			"results are marked unsure"
		)
		return setup, []
	models = [("Gate LLM", setup.gate_agent, settings.gate_model)]
	if setup.vision_agent is not None and settings.vision_model != settings.gate_model:
		models.append(("Vision LLM", setup.vision_agent, settings.vision_model))

	startup_usage = []
	for name, agent, model in models:
		problem, usage = await ping_model(agent)
		startup_usage.append(LlmStepUsage(step=PING_STEP, model=describe_model(agent), calls=1, usage=usage))
		if problem is None:
			log.info("%s ready (%s)", name, model)
			continue
		typer.secho(f"{name} not reachable ({model}): {problem}", fg=typer.colors.RED, err=True)
		if settings.headless or not sys.stdin.isatty():
			typer.echo("Fix the model setting or key, or pass --no-ai to scan without the LLM checks.", err=True)
			raise typer.Exit(code=2)
		if not typer.confirm("Continue without AI?", default=False):
			raise typer.Exit(code=1)
		return replace(setup, gate_agent=None, vision_agent=None, button_agent=None), startup_usage
	return setup, startup_usage


def find_prompter(setup: ScannerSetup) -> CaptchaPrompter | None:
	"""Someone to ask about captcha sites: only in a visible run whose
	input is a terminal."""
	if setup.settings.headless or not sys.stdin.isatty():
		return None
	return TerminalPrompter()


async def scan_with_browser(urls: list[str], setup: ScannerSetup, rejected: list[RejectedLine]) -> list[ScanRecord]:
	"""Start LLM traces when AI is on, check the LLM, then start one
	browser for the whole run and scan the sites in it. The startup
	check is traced and counts toward the run's LLM usage."""
	if setup.gate_agent is not None:
		start_traces()
	setup, startup_usage = await probe_ai(setup)
	prompter = find_prompter(setup)
	async with open_browser(setup.settings) as browser:
		return await scan_multiple(urls, setup, browser, prompter, rejected, startup_usage)


def inspect_urls(urls: list[str], setup: ScannerSetup, rejected: list[RejectedLine] | None = None) -> list[ScanRecord]:
	"""Run the scans (`rejected`: URL file lines for the run index).
	Exits with code 1 if the browser can't start or was closed."""
	try:
		return asyncio.run(scan_with_browser(urls, setup, rejected or []))
	except BrowserUnavailableError as error:
		typer.echo(f"Error: {error}", err=True)
		raise typer.Exit(code=1) from error


def clean_url_list(raw_urls: list[str]) -> tuple[list[str], list[RejectedLine]]:
	"""Clean every URL of a batch. Invalid lines get a warning and are
	returned as rejected, not scanned."""
	urls = []
	rejected = []
	for raw in raw_urls:
		try:
			urls.append(clean_url(raw))
		except ValueError as error:
			log.warning("rejected, not scanned: %s", error)
			rejected.append(RejectedLine(text=raw, reason=str(error)))
	return urls, rejected


def show_rejected(rejected: list[RejectedLine]) -> None:
	"""Repeat at the end of the run the lines of the URL file that
	were not scanned, so they aren't lost above."""
	for line in rejected:
		typer.secho(f"REJECTED (not scanned): {line.reason}", fg=typer.colors.YELLOW, bold=True)


def show_important_notes(records: list[ScanRecord]) -> None:
	"""Repeat what the user must not miss at the end of the run: sites
	that could not be opened, and sites that sent the visitor to
	another site."""
	for record in records:
		first_look = record.first_look
		if first_look is None:
			continue
		if not first_look.loaded:
			typer.secho(f"NOT LOADED ({record.scan_id}): {first_look.error}", fg=typer.colors.RED, bold=True)
		if first_look.redirected_to_site is not None:
			note = describe_redirect(first_look)
			typer.secho(f"IMPORTANT ({record.scan_id}): {note}", fg=typer.colors.YELLOW, bold=True)


@app.callback()
def configure(verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug output.")] = False) -> None:
	"""Set up logging and load `.env` into the environment before any
	command runs. pydantic-settings reads `.env` itself, but provider
	keys (ANTHROPIC_API_KEY, ...) and the OpenTelemetry variables are
	read from the environment only."""
	setup_logging(verbose)
	load_dotenv(".env")  # never overrides variables that are already set
	os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")  # the CLI owns its terminal output


@app.command("scan")
def cli_scan(
	url: Annotated[str, typer.Argument(help="Address of the site to scan, e.g. example.com.")],
	out: OutOption = None,
	timeout: Annotated[float | None, typer.Option("--timeout", help="Page load timeout in seconds.")] = None,
	headless: HeadlessOption = False,
	no_ai: NoAiOption = False,
	captcha: CaptchaOption = None,
) -> None:
	"""Scan one site."""
	try:
		clean = clean_url(url)
	except ValueError as error:
		typer.secho(f"Not scanned: {error}.", fg=typer.colors.YELLOW)
		typer.echo("Give a web address such as example.com or https://example.com/page. Nothing was saved.")
		raise typer.Exit(code=1) from error
	setup = build_setup(out, timeout, headless, no_ai, captcha)
	records = inspect_urls([clean], setup)
	show_important_notes(records)
	if not records:
		typer.echo("Site skipped by the user during the captcha step: nothing was saved.")
		return
	typer.echo(f"Scan saved to {records[0].scan_dir}")


@app.command("batch")
def cli_batch(
	file: Annotated[
		Path,
		typer.Argument(
			metavar="URL_FILE",
			help="Path to a text file with one site per line (blank lines and # comments are skipped).",
			exists=True,
			dir_okay=False,
		),
	],
	out: OutOption = None,
	headless: HeadlessOption = False,
	no_ai: NoAiOption = False,
	captcha: CaptchaOption = None,
) -> None:
	"""Scan the sites listed in a text file, one at a time, with a
	pause between them. Example: webcomply batch urls.txt
	"""
	raw_urls = read_url_file(file)
	urls, rejected = clean_url_list(raw_urls)
	if not urls:
		typer.echo(f"No valid URLs in {file}: nothing was scanned.", err=True)
		raise typer.Exit(code=1)
	setup = build_setup(out, headless=headless, no_ai=no_ai, captcha=captcha)
	records = inspect_urls(urls, setup, rejected)
	show_important_notes(records)
	show_rejected(rejected)
	typer.echo(f"{len(records)} scans saved to {setup.settings.scans_dir}")


def show_result(result: ScanResult, console: Console) -> None:
	"""One table per scan: each rule's state and reason."""
	title = f"{result.scan_id}: {result.status} ({result.reason})"
	table = Table(title=title, title_justify="left", show_lines=False)
	table.add_column("Rule")
	table.add_column("State")
	table.add_column("Reason", overflow="fold")
	for rule_id, rule in result.rules.items():
		table.add_row(rule_id, f"[{STATE_STYLES[rule.state]}]{rule.state}[/]", rule.reason)
	console.print(table)


@app.command("judge")
def cli_judge(
	folders: Annotated[
		list[Path],
		typer.Argument(metavar="SCAN_FOLDER...", help="Saved scan folders (scans/*).", exists=True, file_okay=False),
	],
) -> None:
	"""Judge saved scans again against today's rules.yaml, without a
	browser or any request, and rewrite each result.json. The sealed
	evidence is not touched. Example: webcomply judge scans/*
	"""
	console = Console()
	for folder in folders:
		if not (folder / RECORD_FILE).is_file():
			typer.echo(f"Skipped {folder}: not a scan folder (no {RECORD_FILE}).")
			continue
		try:
			result = judge_folder(folder)
		except ValidationError:
			typer.secho(f"Skipped {folder}: its {RECORD_FILE} was written by an older version.", fg=typer.colors.YELLOW)
			continue
		if result is None:
			typer.echo(f"Skipped {folder}: no verdict yet (its captcha step has not ended).")
			continue
		show_result(result, console)

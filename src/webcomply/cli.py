import asyncio
import logging
import sys
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any

import typer
from dotenv import load_dotenv
from pydantic import ValidationError

from webcomply.browser import BrowserUnavailableError, open_browser
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.gate_llm import check_gate_model, create_gate_agent
from webcomply.loader import describe_redirect
from webcomply.logging_setup import setup_logging
from webcomply.pipeline import scan_batch
from webcomply.records import ScanRecord
from webcomply.urls import clean_url, read_url_file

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


def build_setup(
	out: Path | None, timeout_s: float | None = None, headless: bool = False, no_ai: bool = False
) -> ScannerSetup:
	"""Settings from env / `.env`, with the command-line options on top, and the gate's LLM agent unless AI is off.
	Exits with a message if a value is invalid."""
	overrides: dict[str, Any] = {}
	if no_ai:
		overrides["use_ai"] = False
	if out is not None:
		overrides["scans_dir"] = out
	if timeout_s is not None:
		overrides["timeout_s"] = timeout_s
	if headless:
		overrides["headless"] = True
	try:
		settings = WebComplySettings(**overrides)
	except ValidationError as error:
		for problem in error.errors():
			name = ".".join(str(part) for part in problem["loc"])
			typer.echo(f"Invalid setting {name}: {problem['msg']}", err=True)
		raise typer.Exit(code=2) from error
	gate_agent = create_gate_agent(settings.gate_model) if settings.use_ai else None
	return ScannerSetup(settings=settings, gate_agent=gate_agent)


async def ping_ai(setup: ScannerSetup) -> ScannerSetup:
	"""Before any site: make sure the gate's LLM answers. If not, the user chooses to go on without AI or to stop.
	Without a person to ask (headless, or input is not a terminal) the run stops: nothing runs without AI silently."""
	if setup.gate_agent is None:
		log.warning("AI is off: the gate's LLM check (V5) is skipped, pages that pass V1–V4 are marked unsure")
		return setup
	problem = await check_gate_model(setup.gate_agent)
	if problem is None:
		log.info("gate LLM ready (%s)", setup.settings.gate_model)
		return setup
	typer.secho(f"Gate LLM not reachable ({setup.settings.gate_model}): {problem}", fg=typer.colors.RED, err=True)
	if setup.settings.headless or not sys.stdin.isatty():
		typer.echo("Fix the model setting or key, or pass --no-ai to scan without the LLM check.", err=True)
		raise typer.Exit(code=2)
	if not typer.confirm("Continue without AI?", default=False):
		raise typer.Exit(code=1)
	return replace(setup, gate_agent=None)


async def scan_with_browser(urls: list[str], setup: ScannerSetup) -> list[ScanRecord]:
	"""Check the LLM, then start one browser for the whole run and scan the sites in it."""
	setup = await ping_ai(setup)
	async with open_browser(setup.settings) as browser:
		return await scan_batch(urls, setup, browser)


def run_scans(urls: list[str], setup: ScannerSetup) -> list[ScanRecord]:
	"""Run the scans; if the browser can't start or was closed, say why and exit instead of showing a traceback."""
	try:
		return asyncio.run(scan_with_browser(urls, setup))
	except BrowserUnavailableError as error:
		typer.echo(f"Error: {error}", err=True)
		raise typer.Exit(code=1) from error


def clean_url_list(raw_urls: list[str]) -> list[str]:
	"""Clean every URL of a batch, logging and skipping the ones that are not valid."""
	urls = []
	for raw in raw_urls:
		try:
			urls.append(clean_url(raw))
		except ValueError as error:
			log.warning("skipping invalid URL (%s)", error)
	return urls


def show_important_notes(records: list[ScanRecord]) -> None:
	"""Repeat what the user must not miss at the end of the run: sites that could not be opened, and sites that
	sent the visitor to another site."""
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
	"""Set up logging and load `.env` into the environment before any command runs. pydantic-settings reads `.env`
	itself, but provider keys (ANTHROPIC_API_KEY, ...) are read by Pydantic AI from the environment only."""
	setup_logging(verbose)
	load_dotenv(".env")  # never overrides variables that are already set


@app.command("scan")
def run_scan(
	url: Annotated[str, typer.Argument(help="Address of the site to scan, e.g. example.com.")],
	out: OutOption = None,
	timeout: Annotated[float | None, typer.Option("--timeout", help="Page load timeout in seconds.")] = None,
	headless: HeadlessOption = False,
	no_ai: NoAiOption = False,
) -> None:
	"""Scan one site."""
	try:
		clean = clean_url(url)
	except ValueError as error:
		raise typer.BadParameter(str(error), param_hint="URL") from error
	setup = build_setup(out, timeout, headless, no_ai)
	records = run_scans([clean], setup)
	show_important_notes(records)
	typer.echo(f"Scan saved to {records[0].scan_dir}")


@app.command("batch")
def run_batch(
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
) -> None:
	"""Scan the sites listed in a text file, one at a time, with a pause between them.
	Example: webcomply batch urls.txt
	"""
	raw_urls = read_url_file(file)
	urls = clean_url_list(raw_urls)
	if not urls:
		typer.echo(f"No valid URLs in {file}", err=True)
		raise typer.Exit(code=1)
	setup = build_setup(out, headless=headless, no_ai=no_ai)
	records = run_scans(urls, setup)
	show_important_notes(records)
	typer.echo(f"{len(records)} scans saved to {setup.settings.scans_dir}")

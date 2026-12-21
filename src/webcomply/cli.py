import asyncio
import logging
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from webcomply.browser import BrowserUnavailableError, open_browser
from webcomply.config import ScannerSetup, WebComplySettings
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


def build_setup(out: Path | None, timeout_s: float | None = None, headless: bool = False) -> ScannerSetup:
	"""Settings from env / `.env`, with the command-line options on top. Exits with a message if a value is invalid."""
	overrides: dict[str, Any] = {}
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
	return ScannerSetup(settings=settings)


async def scan_with_browser(urls: list[str], setup: ScannerSetup) -> list[ScanRecord]:
	"""Start one browser for the whole run and scan the sites in it."""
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
	"""Set up logging before any command runs."""
	setup_logging(verbose)


@app.command("scan")
def run_scan(
	url: Annotated[str, typer.Argument(help="Address of the site to scan, e.g. example.com.")],
	out: OutOption = None,
	timeout: Annotated[float | None, typer.Option("--timeout", help="Page load timeout in seconds.")] = None,
	headless: HeadlessOption = False,
) -> None:
	"""Scan one site."""
	try:
		clean = clean_url(url)
	except ValueError as error:
		raise typer.BadParameter(str(error), param_hint="URL") from error
	setup = build_setup(out, timeout, headless)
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
) -> None:
	"""Scan the sites listed in a text file, one at a time, with a pause between them.
	Example: webcomply batch urls.txt
	"""
	raw_urls = read_url_file(file)
	urls = clean_url_list(raw_urls)
	if not urls:
		typer.echo(f"No valid URLs in {file}", err=True)
		raise typer.Exit(code=1)
	setup = build_setup(out, headless=headless)
	records = run_scans(urls, setup)
	show_important_notes(records)
	typer.echo(f"{len(records)} scans saved to {setup.settings.scans_dir}")

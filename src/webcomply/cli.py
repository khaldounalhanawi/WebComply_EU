import asyncio
import logging
from pathlib import Path
from typing import Annotated, Any

import typer

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.logging_setup import setup_logging
from webcomply.pipeline import scan, scan_batch
from webcomply.urls import clean_url, read_url_file

log = logging.getLogger(__name__)

app = typer.Typer(help="Check cookie-consent banners against EU rules (GDPR, ePrivacy).", no_args_is_help=True)

OutOption = Annotated[Path | None, typer.Option("--out", help="Folder for scan output (default: scans).")]


def build_setup(out: Path | None, timeout_s: float | None = None) -> ScannerSetup:
	"""Settings from env / `.env`, with the command-line options on top."""
	overrides: dict[str, Any] = {}
	if out is not None:
		overrides["scans_dir"] = out
	if timeout_s is not None:
		overrides["timeout_s"] = timeout_s
	return ScannerSetup(settings=WebComplySettings(**overrides))


def clean_url_list(raw_urls: list[str]) -> list[str]:
	"""Clean every URL of a batch, logging and skipping the ones that are not valid."""
	urls = []
	for raw in raw_urls:
		try:
			urls.append(clean_url(raw))
		except ValueError as error:
			log.warning("skipping invalid URL (%s)", error)
	return urls


@app.callback()
def configure(verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug output.")] = False) -> None:
	"""Set up logging before any command runs."""
	setup_logging(verbose)


@app.command("scan")
def run_scan(
	url: Annotated[str, typer.Argument(help="Address of the site to scan, e.g. example.com.")],
	out: OutOption = None,
	timeout: Annotated[float | None, typer.Option("--timeout", help="Page load timeout in seconds.")] = None,
) -> None:
	"""Scan one site."""
	try:
		clean = clean_url(url)
	except ValueError as error:
		raise typer.BadParameter(str(error), param_hint="URL") from error
	setup = build_setup(out, timeout)
	record = asyncio.run(scan(clean, setup))
	typer.echo(f"Scan saved to {record.scan_dir}")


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
) -> None:
	"""Scan the sites listed in a text file, one at a time, with a pause between them.

	Example: webcomply batch urls.txt
	"""
	raw_urls = read_url_file(file)
	urls = clean_url_list(raw_urls)
	if not urls:
		typer.echo(f"No valid URLs in {file}", err=True)
		raise typer.Exit(code=1)
	setup = build_setup(out)
	records = asyncio.run(scan_batch(urls, setup))
	typer.echo(f"{len(records)} scans saved to {setup.settings.scans_dir}")

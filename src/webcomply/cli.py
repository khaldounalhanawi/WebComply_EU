import asyncio
from typing import Annotated

import typer

from webcomply.config import ScanResources, WebComplySettings
from webcomply.logging_setup import setup_logging
from webcomply.pipeline import scan

app = typer.Typer(help="Check cookie-consent banners against EU rules (GDPR, ePrivacy).", no_args_is_help=True)


@app.callback()
def configure(verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug output.")] = False) -> None:
	"""Set up logging before any command runs."""
	setup_logging(verbose)


@app.command("scan")
def run_scan(url: Annotated[str, typer.Argument(help="Address of the site to scan.")]) -> None:
	"""Scan one site."""
	resources = ScanResources(settings=WebComplySettings())
	asyncio.run(scan(url, resources))

import asyncio

from webcomply.browser import open_browser
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.logging_setup import setup_logging
from webcomply.pipeline import scan


async def main() -> None:
	setup = ScannerSetup(settings=WebComplySettings())
	async with open_browser(setup.settings) as browser:
		await scan("https://example.com", setup, browser)


if __name__ == "__main__":
	setup_logging(verbose=True)
	asyncio.run(main())

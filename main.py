import asyncio

from webcomply.config import ScanResources, WebComplySettings
from webcomply.logging_setup import setup_logging
from webcomply.pipeline import scan

if __name__ == "__main__":
	setup_logging(verbose=True)
	asyncio.run(scan("https://example.com", ScanResources(settings=WebComplySettings())))

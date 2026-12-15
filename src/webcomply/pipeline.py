import logging

from webcomply.config import ScanResources

log = logging.getLogger(__name__)


async def scan(url: str, resources: ScanResources) -> None:
	"""Scan one site. No nodes are wired in yet, so this only logs the request."""
	log.info("scan requested: %s", url)
	log.debug(
		"timeout %.0fs, output to %s",
		resources.settings.timeout_s,
		resources.settings.scans_dir,
	)

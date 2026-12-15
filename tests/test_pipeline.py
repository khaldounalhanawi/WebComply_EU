import logging

import pytest

from webcomply.config import ScanResources, WebComplySettings
from webcomply.pipeline import scan


async def test_scan_logs_request(caplog: pytest.LogCaptureFixture) -> None:
	with caplog.at_level(logging.INFO, logger="webcomply"):
		await scan("https://example.com", ScanResources(settings=WebComplySettings()))
	assert "scan requested: https://example.com" in caplog.text

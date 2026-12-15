import logging

import pytest
from typer.testing import CliRunner

from webcomply.cli import app

runner = CliRunner()


def test_help_lists_scan() -> None:
	result = runner.invoke(app, ["--help"])
	assert result.exit_code == 0
	assert "scan" in result.output


def test_scan_calls_pipeline(caplog: pytest.LogCaptureFixture) -> None:
	with caplog.at_level(logging.INFO, logger="webcomply"):
		result = runner.invoke(app, ["scan", "https://example.com"])
	assert result.exit_code == 0
	assert "scan requested: https://example.com" in caplog.text

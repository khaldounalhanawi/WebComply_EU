from pathlib import Path

import pytest
from typer.testing import CliRunner

from webcomply.cli import app

runner = CliRunner()


def test_help_lists_commands() -> None:
	result = runner.invoke(app, ["--help"])
	assert result.exit_code == 0
	assert "scan" in result.output
	assert "batch" in result.output


def test_scan_writes_folder_with_log(tmp_path: Path) -> None:
	result = runner.invoke(app, ["scan", "Example.com", "--out", str(tmp_path)])
	assert result.exit_code == 0
	scan_dirs = list(tmp_path.iterdir())
	assert len(scan_dirs) == 1
	scan_log = (scan_dirs[0] / "scan.log").read_text(encoding="utf-8")
	assert "started: https://example.com/" in scan_log


def test_scan_rejects_bad_url(tmp_path: Path) -> None:
	result = runner.invoke(app, ["scan", "ftp://example.com", "--out", str(tmp_path)])
	assert result.exit_code == 2
	assert list(tmp_path.iterdir()) == []


def test_batch_skips_invalid_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_BATCH_PAUSE_S", "0")
	url_file = tmp_path / "urls.txt"
	url_file.write_text("example.com\nftp://bad.example\nexample.de\n", encoding="utf-8")
	out = tmp_path / "scans"
	result = runner.invoke(app, ["batch", str(url_file), "--out", str(out)])
	assert result.exit_code == 0
	assert len(list(out.iterdir())) == 2


def test_batch_with_no_valid_urls_fails(tmp_path: Path) -> None:
	url_file = tmp_path / "urls.txt"
	url_file.write_text("# nothing here\n", encoding="utf-8")
	result = runner.invoke(app, ["batch", str(url_file)])
	assert result.exit_code == 1

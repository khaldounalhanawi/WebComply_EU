from pathlib import Path

import pytest

from webcomply.config import WebComplySettings


def test_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
	monkeypatch.chdir(tmp_path)  # no .env here
	settings = WebComplySettings()
	assert settings.scans_dir == Path("scans")
	assert settings.timeout_s == 30.0
	assert settings.headless is False
	assert settings.allow_downloads is False
	assert settings.traffic_wait_s == 5.0
	assert settings.pause_s == 10.0


def test_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_TIMEOUT_S", "5")
	assert WebComplySettings().timeout_s == 5.0

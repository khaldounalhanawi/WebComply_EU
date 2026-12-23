import os
from pathlib import Path

import pytest

from webcomply.config import WebComplySettings


def test_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
	monkeypatch.chdir(tmp_path)  # no .env here
	own_variables = [name for name in os.environ if name.startswith("WEBCOMPLY_")]
	for name in own_variables:
		monkeypatch.delenv(name)  # e.g. CI sets WEBCOMPLY_HEADLESS=true
	settings = WebComplySettings()
	assert settings.scans_dir == Path("scans")
	assert settings.timeout_s == 30.0
	assert settings.headless is False
	assert settings.sandbox is True
	assert settings.use_ai is True
	assert settings.captcha_mode == "ask"
	assert settings.gate_model == "anthropic:claude-haiku-5-5"
	assert settings.allow_downloads is False
	assert settings.traffic_wait_s == 5.0
	assert settings.banner_long_wait_s == 10.0
	assert settings.pause_s == 10.0


def test_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_TIMEOUT_S", "5")
	assert WebComplySettings().timeout_s == 5.0


def test_banner_wait_cannot_be_negative() -> None:
	with pytest.raises(ValueError, match="banner_long_wait_s"):
		WebComplySettings(banner_long_wait_s=-1)

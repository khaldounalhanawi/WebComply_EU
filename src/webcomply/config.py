from dataclasses import dataclass
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class WebComplySettings(BaseSettings):
	"""All WebComply settings. Read from `WEBCOMPLY_*` environment variables, then `.env`."""

	model_config = SettingsConfigDict(env_prefix="WEBCOMPLY_", env_file=".env", extra="ignore")
	scans_dir: Path = Path("scans")
	logs_dir: Path = Path("logs")
	timeout_s: float = 30.0
	batch_pause_s: float = 10.0


@dataclass(frozen=True)
class ScannerSetup:
	"""How the scanner is set up; shared by all scans of one CLI run or API process (later: LLM agents, models)."""

	settings: WebComplySettings

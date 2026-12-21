from dataclasses import dataclass
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from webcomply.gate_llm import GateAgent


class WebComplySettings(BaseSettings):
	"""All WebComply settings. Read from `WEBCOMPLY_*` environment variables, then `.env`."""

	model_config = SettingsConfigDict(env_prefix="WEBCOMPLY_", env_file=".env", extra="ignore")
	scans_dir: Path = Path("scans")
	logs_dir: Path = Path("logs")
	timeout_s: float = Field(default=30.0, gt=0)  # 0 would mean "wait forever" to Playwright
	pause_s: float = Field(default=10.0, ge=0)  # between sites in a batch, and before a retry (slow pacing)
	headless: bool = False
	# Chromium's own sandbox: keeps an exploit on a scanned page away from the computer. Docker and newer Ubuntu
	# often refuse it; then set false (CI does).
	sandbox: bool = True
	allow_downloads: bool = False  # true: keep files a site sends (they must then go into the evidence and report)
	traffic_wait_s: float = Field(default=5.0, ge=0)  # after the load event, wait at most this long for quiet network
	# Gate LLM (V5), any Pydantic AI model string. The key goes in the provider's own variable (ANTHROPIC_API_KEY, ...).
	gate_model: str = "anthropic:claude-haiku-5-5"
	use_ai: bool = True  # false (`--no-ai`): no LLM calls; pages that pass V1–V4 are marked unsure


@dataclass(frozen=True)
class ScannerSetup:
	"""How the scanner is set up; shared by all scans of one CLI run or API process (later: more agents, models)."""

	settings: WebComplySettings
	gate_agent: GateAgent | None = None  # None: AI is off, the gate skips V5

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from webcomply.button_llm import ButtonAgent
from webcomply.cmp_rules import CmpRules, load_cmp_rules
from webcomply.gate_llm import GateAgent
from webcomply.vision_llm import VisionAgent

CaptchaMode = Literal["ask", "defer", "skip"]  # what to do with captcha sites (node 3); see `captcha_mode`


class WebComplySettings(BaseSettings):
	"""All WebComply settings. Read from `WEBCOMPLY_*` environment
	variables, then `.env`."""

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
	# Banner search (nodes 5–6): how long to keep looking for a consent banner after the gate, in all. The first 5 s
	# are the quick phase (node 5); the rest is the long phase (node 6). 0: one look, no waiting.
	banner_long_wait_s: float = Field(default=8.0, ge=0)
	# Gate LLM (V5), any Pydantic AI model string. The key goes in the provider's own variable (ANTHROPIC_API_KEY, ...).
	# The button LLM (node 8a) uses the same model.
	gate_model: str = "anthropic:claude-haiku-5-5"
	# Vision check (node 7), any Pydantic AI model that takes images; the startup check pings it if it isn't the gate's.
	vision_model: str = "anthropic:claude-haiku-5-5"
	use_ai: bool = True  # false (`--no-ai`): no LLM calls; pages that pass V1–V4 are marked unsure
	# Captcha sites (node 3): ask = at the end of the run, a human solves them; defer = list them in a pending file for
	# a later run; skip = just record captcha. ask needs a visible browser and a terminal, otherwise it works like skip.
	captcha_mode: CaptchaMode = "ask"
	captcha_wait_s: float = Field(default=180.0, gt=0)  # the person's time to solve one captcha (one deadline)


@dataclass(frozen=True)
class ScannerSetup:
	"""How the scanner is set up; shared by all scans of one CLI run
	or API process (later: more agents, models)."""

	settings: WebComplySettings
	gate_agent: GateAgent | None = None  # None: AI is off, the gate skips V5
	vision_agent: VisionAgent | None = None  # None: AI is off, "no banner found" stays unconfirmed (node 7)
	button_agent: ButtonAgent | None = None  # None: AI is off, buttons no label list knows stay `other` (node 8a)
	cmp_rules: CmpRules = field(default_factory=load_cmp_rules)  # autoconsent rules (node 6), checked on load

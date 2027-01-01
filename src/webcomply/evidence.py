import hashlib
import platform
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from webcomply.active_scan import LOG_FILE
from webcomply.browser import LOCALE, TIMEZONE, VIEWPORT
from webcomply.config import WebComplySettings
from webcomply.records import CaptchaOutcome, GateResult, ScanRecord
from webcomply.writer import RESULT_FILE

MANIFEST_FILE = "manifest.json"
SUMS_FILE = "SHA256SUMS"  # standard format: `shasum -a 256 -c SHA256SUMS` (Linux: `sha256sum -c`) checks it
# Never sealed: the log is still written to after the seal; the judgment files sit outside it and cite the seal hash.
UNSEALED_FILES = {LOG_FILE, RESULT_FILE, "findings.json", "review.json", SUMS_FILE}
# Settings that shape what a scan sees, recorded in the manifest. Never secrets.
MANIFEST_SETTINGS = {
	"headless",
	"sandbox",
	"allow_downloads",
	"timeout_s",
	"traffic_wait_s",
	"banner_long_wait_s",
	"use_ai",
	"gate_model",
	"vision_model",
	"captcha_mode",
	"captcha_wait_s",
}


class SoftwareVersions(BaseModel):
	"""The software that made the scan."""

	webcomply: str
	python: str
	platform: str
	playwright: str
	browser: str  # Chromium version


class LlmStep(BaseModel):
	"""An LLM call that helped gather the facts. The full call
	(prompt, answer) is in `scan_record.json`."""

	step: str  # e.g. "gate V5"
	model: str
	prompt_hash: str


class ScanManifest(BaseModel):
	"""The conditions of one scan (node 13), sealed with its facts.
	The list of sealed files is `SHA256SUMS`."""

	scan_id: str
	url: str
	final_url: str | None
	started_at: datetime  # UTC
	sealed_at: datetime  # UTC
	software: SoftwareVersions
	locale: str
	timezone: str
	viewport: str  # e.g. "1366x768"
	settings: dict[str, Any]
	gate_status: str | None
	gate_reason: str | None
	llm_steps: list[LlmStep]
	human_assisted: bool  # a person was asked to solve a captcha
	captcha_outcome: CaptchaOutcome | None
	captcha_started_at: datetime | None
	captcha_ended_at: datetime | None
	cmp_rules: str | None  # the autoconsent rules the banner search checked, e.g. "autoconsent v18.9.0"


def find_versions(browser_version: str) -> SoftwareVersions:
	"""Versions of everything that took part in the scan."""
	return SoftwareVersions(
		webcomply=version("webcomply"),
		python=platform.python_version(),
		platform=platform.platform(),
		playwright=version("playwright"),
		browser=browser_version,
	)


def label_gate_calls(record: ScanRecord) -> list[tuple[str, GateResult | None]]:
	"""Each gate answer of the scan with its label, oldest first; the
	look marked `judged` is the one the verdict rests on."""
	captcha = record.captcha
	if captcha is None:
		return [("gate V5 (judged)", record.gate)]
	if captcha.first_gate is record.gate:
		return [("gate V5 (first look: captcha; not loaded again)", record.gate)]
	first = ("gate V5 (first look: captcha)", captcha.first_gate)
	if captcha.outcome == "no_captcha_on_reload":
		return [first, ("gate V5 (fresh load: captcha gone on its own; judged)", record.gate)]
	if captcha.reload_gate is None:
		return [first, ("gate V5 (fresh load: captcha still there; human asked, not solved; judged)", record.gate)]
	asked = ("gate V5 (fresh load: captcha still there; human asked to solve it)", captcha.reload_gate)
	return [first, asked, ("gate V5 (after the human step; judged)", record.gate)]


def list_llm_steps(record: ScanRecord) -> list[LlmStep]:
	"""The LLM calls behind the facts: the gate's V5 on every look
	(see `label_gate_calls`), the vision check (node 7) and the
	button LLM (node 8a, and for the settings layer's save button in
	8d)."""
	steps = []
	for label, gate in label_gate_calls(record):
		if gate is not None and gate.llm is not None:
			steps.append(LlmStep(step=label, model=gate.llm.model, prompt_hash=gate.llm.prompt_hash))
	if record.banner is not None and record.banner.vision is not None:
		vision = record.banner.vision
		steps.append(LlmStep(step="vision check V6", model=vision.model, prompt_hash=vision.prompt_hash))
	if record.first_layer is not None and record.first_layer.button_llm is not None:
		button_call = record.first_layer.button_llm
		steps.append(LlmStep(step="button meanings 8a", model=button_call.model, prompt_hash=button_call.prompt_hash))
	if record.settings_layer is not None and record.settings_layer.save_llm is not None:
		save_call = record.settings_layer.save_llm
		steps.append(LlmStep(step="save button 8d", model=save_call.model, prompt_hash=save_call.prompt_hash))
	return steps


def build_manifest(record: ScanRecord, settings: WebComplySettings, browser_version: str) -> ScanManifest:
	"""The manifest of a finished scan."""
	gate = record.gate
	step = record.captcha
	look = record.first_look
	return ScanManifest(
		scan_id=record.scan_id,
		url=record.url,
		final_url=look.final_url if look is not None else None,
		started_at=record.started_at,
		sealed_at=datetime.now(UTC),
		software=find_versions(browser_version),
		locale=LOCALE,
		timezone=TIMEZONE,
		viewport=f"{VIEWPORT['width']}x{VIEWPORT['height']}",
		settings=settings.model_dump(mode="json", include=MANIFEST_SETTINGS),
		gate_status=gate.status if gate is not None else None,
		gate_reason=gate.reason if gate is not None else None,
		llm_steps=list_llm_steps(record),
		human_assisted=step is not None and step.human_assisted,
		captcha_outcome=step.outcome if step is not None else None,
		captcha_started_at=step.started_at if step is not None else None,
		captcha_ended_at=step.ended_at if step is not None else None,
		cmp_rules=record.banner.cmp_rules if record.banner is not None else None,
	)


def list_sealed_files(scan_dir: Path) -> list[str]:
	"""Every file of the scan folder that the seal covers, as sorted
	paths relative to the folder."""
	paths = []
	for path in sorted(scan_dir.rglob("*")):
		relative = path.relative_to(scan_dir).as_posix()
		if path.is_symlink():
			raise ValueError(f"scan folder holds a link, which the seal can't cover: {relative}")
		if not path.is_file() or relative in UNSEALED_FILES:
			continue
		if "\n" in relative or "\\" in relative:
			raise ValueError(f"file name would break {SUMS_FILE}: {relative!r}")
		paths.append(relative)
	return paths


def seal_scan_folder(record: ScanRecord, settings: WebComplySettings, browser_version: str) -> str:
	"""Node 13: write `manifest.json`, then `SHA256SUMS` with the hash
	of every sealed file (the manifest included). Returns the seal
	hash (the SHA-256 of `SHA256SUMS`); raises ValueError if the
	folder is already sealed."""
	scan_dir = record.scan_dir
	sums_path = scan_dir / SUMS_FILE
	if sums_path.exists():
		raise ValueError(f"scan folder is already sealed: {scan_dir}")
	manifest = build_manifest(record, settings, browser_version)
	(scan_dir / MANIFEST_FILE).write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
	lines = []
	for relative in list_sealed_files(scan_dir):
		with (scan_dir / relative).open("rb") as file:
			digest = hashlib.file_digest(file, "sha256")
		lines.append(f"{digest.hexdigest()}  {relative}\n")
	sums = "".join(lines).encode("utf-8")
	sums_path.write_bytes(sums)
	return hashlib.sha256(sums).hexdigest()

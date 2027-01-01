import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field

from webcomply.config import WebComplySettings
from webcomply.evidence import MANIFEST_SETTINGS
from webcomply.records import LlmStepUsage, LlmUsage, ReasonCode, ScanRecord, ScanResult, ScanStatus

log = logging.getLogger(__name__)

RUNS_DIR = "runs"  # inside the scans folder: `scans/runs/<run_id>.json`
PING_STEP = "startup check"
GATE_STEP = "gate V5"
VISION_STEP = "vision check V6"
BUTTON_STEP = "button meanings 8a"
SAVE_STEP = "save button 8d"

# A site's status in the index: the verdict's status, or `aborted` (the person typed `abort` during the captcha wait;
# the site has no folder and no result, and is listed here only).
SiteStatus = ScanStatus | Literal["aborted"]


class SiteEntry(BaseModel):
	"""One site of a run: where its folder is and what came out. No
	evidence is copied here."""

	scan_id: str
	url: str
	status: SiteStatus | None  # None: no verdict yet (a site that saw the real page waits for nodes 5–16)
	reason_code: ReasonCode | None = None
	seal_hash: str | None = None  # None: aborted, nothing was kept
	folder: str | None = None  # the scan folder's name inside the scans folder; None: aborted
	llm_usage: list[LlmStepUsage] = []  # this site's LLM calls, per step and model


class RejectedLine(BaseModel):
	"""A line of the URL file that is not a web address WebComply can
	scan: never opened, listed so it isn't lost."""

	text: str  # the line as written
	reason: str  # e.g. "spaces are not allowed in a URL: 'example .com'"


class RunIndex(BaseModel):
	"""The index of one `scan` / `batch` run,
	`scans/runs/<run_id>.json`. Written at the start and again after
	each finished site, so a crash keeps what was done (`ended_at`
	stays empty)."""

	run_id: str  # UTC start time, e.g. `20261223T101500Z`
	started_at: datetime
	ended_at: datetime | None = None
	settings: dict[str, Any]  # what shapes the scans; never secrets
	sites: list[SiteEntry] = []
	rejected: list[RejectedLine] = []  # lines of the URL file that were not scanned, and why
	llm_usage: list[LlmStepUsage] = []
	path: Path = Field(exclude=True)

	@computed_field
	@property
	def llm_total(self) -> LlmUsage:
		"""The LLM usage of the whole run."""
		total = LlmUsage()
		for row in self.llm_usage:
			total = total.plus(row.usage)
		return total


def write_run_index(run: RunIndex) -> None:
	"""Write the index in one step (a temporary file, then a rename),
	so a crash never leaves half a file."""
	temporary = run.path.with_suffix(".json.tmp")
	temporary.write_text(run.model_dump_json(indent=2), encoding="utf-8")
	temporary.replace(run.path)


def start_run(
	settings: WebComplySettings, rejected: list[RejectedLine], startup_usage: list[LlmStepUsage] | None = None
) -> RunIndex:
	"""Create the run's index in `scans/runs/`, named after the UTC
	start time (`-2`, `-3` … if taken), with the lines of the URL file
	that were `rejected` and the LLM usage of the startup check, both
	from before the run."""
	started_at = datetime.now(UTC)
	runs_dir = settings.scans_dir / RUNS_DIR
	runs_dir.mkdir(parents=True, exist_ok=True)
	attempt = 1
	base_id = f"{started_at:%Y%m%dT%H%M%SZ}"
	run_id = base_id
	while (runs_dir / f"{run_id}.json").exists():  # two runs in one second
		attempt += 1
		run_id = f"{base_id}-{attempt}"

	run = RunIndex(
		run_id=run_id,
		started_at=started_at,
		settings=settings.model_dump(mode="json", include=MANIFEST_SETTINGS),
		rejected=rejected,
		llm_usage=startup_usage or [],
		path=runs_dir / f"{run_id}.json",
	)
	write_run_index(run)
	return run


def add_llm_usage(rows: list[LlmStepUsage], new: LlmStepUsage) -> None:
	"""Add `new` to the row of the same step and model in `rows`, or
	append a copy of it."""
	matches = [row for row in rows if row.step == new.step and row.model == new.model]
	if not matches:
		rows.append(new.model_copy())
		return
	row = matches[0]
	row.calls += new.calls
	row.usage = row.usage.plus(new.usage)


def list_site_usage(record: ScanRecord) -> list[LlmStepUsage]:
	"""The LLM calls the site's record holds, per step and model: the
	gate on every look, the vision check and the button LLM (first
	layer, settings layer's save button)."""
	gates = [record.gate]
	if record.captcha is not None:
		gates.extend([record.captcha.first_gate, record.captcha.reload_gate])
	gate_calls = {}
	for gate in gates:
		if gate is not None and gate.llm is not None:
			gate_calls[id(gate.llm)] = gate.llm  # a captcha site not loaded again has one gate in two places
	rows = []
	for llm_call in gate_calls.values():
		add_llm_usage(rows, LlmStepUsage(step=GATE_STEP, model=llm_call.model, calls=1, usage=llm_call.usage))
	vision = record.banner.vision if record.banner is not None else None
	if vision is not None:
		add_llm_usage(rows, LlmStepUsage(step=VISION_STEP, model=vision.model, calls=1, usage=vision.usage))
	button_call = record.first_layer.button_llm if record.first_layer is not None else None
	if button_call is not None:
		add_llm_usage(rows, LlmStepUsage(step=BUTTON_STEP, model=button_call.model, calls=1, usage=button_call.usage))
	save_call = record.settings_layer.save_llm if record.settings_layer is not None else None
	if save_call is not None:
		add_llm_usage(rows, LlmStepUsage(step=SAVE_STEP, model=save_call.model, calls=1, usage=save_call.usage))
	return rows


def append_site(run: RunIndex, site: SiteEntry) -> None:
	"""Add the site's line, add its LLM usage to the run's totals, and
	write the index again."""
	run.sites.append(site)
	for row in site.llm_usage:
		add_llm_usage(run.llm_usage, row)
	write_run_index(run)


def add_site(run: RunIndex, record: ScanRecord, seal_hash: str, result: ScanResult | None) -> None:
	"""Add a finished, sealed site with its verdict (None: no verdict
	yet) and its LLM usage."""
	site = SiteEntry(
		scan_id=record.scan_id,
		url=record.url,
		status=result.status if result is not None else None,
		reason_code=result.reason_code if result is not None else None,
		seal_hash=seal_hash,
		folder=record.scan_dir.name,
		llm_usage=list_site_usage(record),
	)
	append_site(run, site)


def add_aborted_site(run: RunIndex, record: ScanRecord) -> None:
	"""Add a site the person aborted during the captcha wait: no
	folder, no seal, listed here only. Its LLM calls still count."""
	site_usage = list_site_usage(record)
	site = SiteEntry(scan_id=record.scan_id, url=record.url, status="aborted", llm_usage=site_usage)
	append_site(run, site)


def end_run(run: RunIndex) -> None:
	"""Note the end of the run. A run that crashed never gets here, so
	its `ended_at` stays empty."""
	run.ended_at = datetime.now(UTC)
	write_run_index(run)
	log_llm_usage(run)


def log_llm_usage(run: RunIndex) -> None:
	"""Tell the user the run's LLM usage: one line per step and model,
	then the total."""
	for row in run.llm_usage:
		usage = row.usage
		log.info(
			"LLM usage, %s (%s): %d calls, %d requests, %s input / %s output tokens, %.1fs",
			row.step,
			row.model,
			row.calls,
			usage.requests,
			f"{usage.input_tokens:,}",
			f"{usage.output_tokens:,}",
			usage.duration_s,
		)
	total = run.llm_total
	log.info(
		"LLM usage in all: %d requests, %s input / %s output tokens",
		total.requests,
		f"{total.input_tokens:,}",
		f"{total.output_tokens:,}",
	)

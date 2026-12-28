import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from webcomply.config import WebComplySettings
from webcomply.evidence import list_llm_steps, list_sealed_files, seal_scan_folder
from webcomply.records import (
	BannerSearch,
	CaptchaOutcome,
	CaptchaStep,
	FirstLook,
	GateResult,
	LlmCallRecord,
	ScanRecord,
	VisionResult,
)


def make_record(scan_dir: Path) -> ScanRecord:
	"""Creates a finished scan folder (fact files, a log, a verdict)
	and returns its record."""
	scan_dir.mkdir()
	(scan_dir / "scan_record.json").write_text("{}", encoding="utf-8")
	(scan_dir / "screenshots").mkdir()
	(scan_dir / "screenshots" / "01_first_look.png").write_bytes(b"\x89PNG")
	(scan_dir / "scan.log").write_text("log line\n", encoding="utf-8")
	(scan_dir / "result.json").write_text("{}", encoding="utf-8")
	llm_call = LlmCallRecord(model="test:model", prompt_hash="abc", prompt="", label="normal")
	return ScanRecord(
		scan_id="20261223T100000Z_example.com",
		url="https://example.com/",
		site_domain="example.com",
		scan_dir=scan_dir,
		started_at=datetime.now(UTC),
		first_look=FirstLook(attempts=1, status=200, final_url="https://example.com/"),
		gate=GateResult(status="valid", reason="V5: normal", llm=llm_call),
	)


def find_check_command() -> list[str] | None:
	"""The system's own checker for `SHA256SUMS`: `shasum` (macOS) or
	`sha256sum` (Linux)."""
	if shutil.which("shasum"):
		return ["shasum", "-a", "256", "-c", "SHA256SUMS"]
	if shutil.which("sha256sum"):
		return ["sha256sum", "-c", "SHA256SUMS"]
	return None


def test_seal_covers_facts_and_manifest_only(tmp_path: Path) -> None:
	record = make_record(tmp_path / "scan")
	seal_hash = seal_scan_folder(record, WebComplySettings(), "test-browser")
	sums = (record.scan_dir / "SHA256SUMS").read_bytes()
	assert seal_hash == hashlib.sha256(sums).hexdigest()
	sealed = [line.split("  ", 1)[1] for line in sums.decode().splitlines()]
	assert sealed == ["manifest.json", "scan_record.json", "screenshots/01_first_look.png"]  # no log, no verdict


def test_seal_hashes_match_the_files(tmp_path: Path) -> None:
	record = make_record(tmp_path / "scan")
	seal_scan_folder(record, WebComplySettings(), "test-browser")
	for line in (record.scan_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
		digest, relative = line.split("  ", 1)
		assert hashlib.sha256((record.scan_dir / relative).read_bytes()).hexdigest() == digest


def test_standard_tool_checks_the_seal(tmp_path: Path) -> None:
	command = find_check_command()
	if command is None:
		pytest.skip("neither shasum nor sha256sum installed")
	record = make_record(tmp_path / "scan")
	seal_scan_folder(record, WebComplySettings(), "test-browser")
	assert subprocess.run(command, cwd=record.scan_dir, capture_output=True).returncode == 0
	(record.scan_dir / "scan_record.json").write_text('{"changed": true}', encoding="utf-8")
	assert subprocess.run(command, cwd=record.scan_dir, capture_output=True).returncode != 0


def test_manifest_records_the_conditions(tmp_path: Path) -> None:
	record = make_record(tmp_path / "scan")
	seal_scan_folder(record, WebComplySettings(gate_model="test:model"), "145.0.1")
	manifest = json.loads((record.scan_dir / "manifest.json").read_text(encoding="utf-8"))
	assert manifest["scan_id"] == record.scan_id
	assert manifest["software"]["browser"] == "145.0.1"
	assert manifest["software"]["playwright"]
	assert manifest["locale"] == "de-DE"
	assert manifest["viewport"] == "1366x768"
	assert manifest["settings"]["gate_model"] == "test:model"
	assert "scans_dir" not in manifest["settings"]  # only settings that shape what the scan sees
	assert manifest["llm_steps"] == [{"step": "gate V5 (judged)", "model": "test:model", "prompt_hash": "abc"}]
	assert manifest["human_assisted"] is False
	assert manifest["cmp_rules"] is None  # this record has no banner search


def test_manifest_names_the_cookie_rules(tmp_path: Path) -> None:
	record = make_record(tmp_path / "scan")
	record.banner = BannerSearch(started_at=datetime.now(UTC), cmp_rules="autoconsent v18.9.0")
	seal_scan_folder(record, WebComplySettings(), "145.0.1")
	manifest = json.loads((record.scan_dir / "manifest.json").read_text(encoding="utf-8"))
	assert manifest["cmp_rules"] == "autoconsent v18.9.0"


def test_folder_is_sealed_only_once(tmp_path: Path) -> None:
	record = make_record(tmp_path / "scan")
	seal_scan_folder(record, WebComplySettings(), "test-browser")
	with pytest.raises(ValueError, match="already sealed"):
		seal_scan_folder(record, WebComplySettings(), "test-browser")


def test_links_and_odd_names_are_refused(tmp_path: Path) -> None:
	scan_dir = tmp_path / "scan"
	scan_dir.mkdir()
	(scan_dir / "odd\nname.txt").write_text("x", encoding="utf-8")
	with pytest.raises(ValueError, match="break SHA256SUMS"):
		list_sealed_files(scan_dir)
	(scan_dir / "odd\nname.txt").unlink()
	(scan_dir / "link").symlink_to(tmp_path)
	with pytest.raises(ValueError, match="link"):
		list_sealed_files(scan_dir)


def test_manifest_names_the_vision_call(tmp_path: Path) -> None:
	record = make_record(tmp_path / "scan")
	vision = VisionResult(model="test:vision", prompt_hash="def", prompt="")
	record.banner = BannerSearch(started_at=datetime.now(UTC), vision=vision, banner_unsure="not_available")
	seal_scan_folder(record, WebComplySettings(vision_model="test:vision"), "145.0.1")
	manifest = json.loads((record.scan_dir / "manifest.json").read_text(encoding="utf-8"))
	assert manifest["llm_steps"][-1] == {"step": "vision check V6", "model": "test:vision", "prompt_hash": "def"}
	assert manifest["settings"]["vision_model"] == "test:vision"


def make_gate(prompt_hash: str) -> GateResult:
	llm_call = LlmCallRecord(model="test:model", prompt_hash=prompt_hash, prompt="", label="captcha")
	return GateResult(status="captcha", reason="V5: captcha", llm=llm_call)


@pytest.mark.parametrize(
	("outcome", "looks", "labels"),
	[
		("skipped", 1, ["first look: captcha; not loaded again"]),
		("no_captcha_on_reload", 2, ["first look: captcha", "fresh load: captcha gone on its own; judged"]),
		(
			"not_solved_in_time",
			2,
			["first look: captcha", "fresh load: captcha still there; human asked, not solved; judged"],
		),
		(
			"solved",
			3,
			[
				"first look: captcha",
				"fresh load: captcha still there; human asked to solve it",
				"after the human step; judged",
			],
		),
	],
)
def test_manifest_lists_each_gate_call_of_a_captcha_site_once(
	tmp_path: Path, outcome: CaptchaOutcome, looks: int, labels: list[str]
) -> None:
	record = make_record(tmp_path / "scan")
	gates = [make_gate("a"), make_gate("b"), make_gate("c")][:looks]
	record.gate = gates[-1]
	record.captcha = CaptchaStep(outcome=outcome, first_gate=gates[0])
	if looks == 3:
		record.captcha.reload_gate = gates[1]
	steps = list_llm_steps(record)
	assert [step.step for step in steps] == [f"gate V5 ({label})" for label in labels]
	assert [step.prompt_hash for step in steps] == ["a", "b", "c"][:looks]

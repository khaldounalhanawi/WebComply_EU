import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from webcomply.config import WebComplySettings
from webcomply.records import (
	BannerSearch,
	CaptchaStep,
	GateResult,
	LlmCallRecord,
	LlmStepUsage,
	LlmUsage,
	ScanRecord,
	ScanResult,
	VisionResult,
)
from webcomply.run_index import RejectedLine, add_aborted_site, add_site, end_run, start_run


def make_record(scans_dir: Path, name: str) -> ScanRecord:
	return ScanRecord(
		scan_id=name,
		url=f"https://{name}/",
		site_domain=name,
		scan_dir=scans_dir / name,
		started_at=datetime.now(UTC),
	)


def read_index(path: Path) -> dict:
	return json.loads(path.read_text(encoding="utf-8"))


def test_run_index_is_written_at_the_start(tmp_path: Path) -> None:
	settings = WebComplySettings(scans_dir=tmp_path, gate_model="test:model")
	rejected = [RejectedLine(text="example .com", reason="spaces are not allowed in a URL: 'example .com'")]
	run = start_run(settings, rejected)
	assert run.path == tmp_path / "runs" / f"{run.run_id}.json"
	saved = read_index(run.path)
	assert saved["ended_at"] is None  # stays empty if the run crashes
	assert saved["sites"] == []
	assert saved["settings"]["gate_model"] == "test:model"
	assert saved["rejected"] == [{"text": "example .com", "reason": "spaces are not allowed in a URL: 'example .com'"}]
	assert "path" not in saved
	assert list((tmp_path / "runs").iterdir()) == [run.path]  # no temporary file left behind


def test_two_runs_in_one_second_get_their_own_index(tmp_path: Path) -> None:
	settings = WebComplySettings(scans_dir=tmp_path)
	first = start_run(settings, [])
	(tmp_path / "runs" / f"{first.run_id}-2.json").write_text("{}", encoding="utf-8")  # also taken
	second = start_run(settings, [])
	assert second.path != first.path
	assert second.path.exists()


def test_sites_are_added_as_they_finish(tmp_path: Path) -> None:
	run = start_run(WebComplySettings(scans_dir=tmp_path), [])
	valid = make_record(tmp_path, "a.example")
	blocked = make_record(tmp_path, "b.example")
	result = ScanResult(
		scan_id="b.example",
		url="https://b.example/",
		status="INCONCLUSIVE",
		reason_code="bot_wall",
		reason="V2: Akamai block page",
		decided_at=datetime.now(UTC),
		seal_hash="f00",
	)

	add_site(run, valid, "abc", None)
	assert len(read_index(run.path)["sites"]) == 1  # written after each site
	add_site(run, blocked, "f00", result)
	add_aborted_site(run, make_record(tmp_path, "c.example"))
	end_run(run)

	saved = read_index(run.path)
	assert saved["ended_at"] is not None
	sites = saved["sites"]
	assert sites[0] == {
		"scan_id": "a.example",
		"url": "https://a.example/",
		"status": None,
		"reason_code": None,
		"seal_hash": "abc",
		"folder": "a.example",
		"llm_usage": [],
	}
	assert sites[1]["status"] == "INCONCLUSIVE"
	assert sites[1]["reason_code"] == "bot_wall"
	assert sites[2] == {
		"scan_id": "c.example",
		"url": "https://c.example/",
		"status": "aborted",
		"reason_code": None,
		"seal_hash": None,
		"folder": None,
		"llm_usage": [],
	}


def make_gate(model: str, requests: int) -> GateResult:
	llm_call = LlmCallRecord(model=model, prompt_hash="h", prompt="p", usage=LlmUsage(requests=requests))
	return GateResult(status="captcha", reason="V5: captcha", llm=llm_call)


def test_llm_usage_is_added_up_from_each_site_with_its_total(tmp_path: Path, caplog) -> None:
	startup_usage = [LlmStepUsage(step="startup check", model="a:model", calls=1, usage=LlmUsage(requests=1))]
	run = start_run(WebComplySettings(scans_dir=tmp_path), [], startup_usage)
	solved = make_record(tmp_path, "a.example")
	solved.captcha = CaptchaStep(outcome="solved", first_gate=make_gate("a:model", 1))
	solved.captcha.reload_gate = make_gate("a:model", 1)
	solved.gate = make_gate("a:model", 2)
	vision_usage = LlmUsage(requests=1, input_tokens=1500, output_tokens=90, duration_s=2.5)
	vision = VisionResult(model="b:model", prompt_hash="h", prompt="p", usage=vision_usage)
	solved.banner = BannerSearch(started_at=datetime.now(UTC), vision=vision)
	skipped = make_record(tmp_path, "b.example")
	skipped.gate = make_gate("a:model", 1)
	skipped.captcha = CaptchaStep(outcome="skipped", first_gate=skipped.gate)

	add_site(run, solved, "abc", None)
	add_aborted_site(run, skipped)
	with caplog.at_level(logging.INFO, logger="webcomply.run_index"):
		end_run(run)

	saved = read_index(run.path)
	rows = [(row["step"], row["model"], row["calls"], row["usage"]["requests"]) for row in saved["llm_usage"]]
	assert rows == [
		("startup check", "a:model", 1, 1),
		("gate V5", "a:model", 4, 5),  # the skipped site's one gate counted once
		("vision check V6", "b:model", 1, 1),
	]
	assert saved["llm_total"] == {"requests": 7, "input_tokens": 1500, "output_tokens": 90, "duration_s": 2.5}
	solved_rows = [(row["step"], row["calls"], row["usage"]["requests"]) for row in saved["sites"][0]["llm_usage"]]
	assert solved_rows == [("gate V5", 3, 4), ("vision check V6", 1, 1)]
	skipped_rows = [(row["step"], row["calls"]) for row in saved["sites"][1]["llm_usage"]]
	assert skipped_rows == [("gate V5", 1)]
	vision_line = "LLM usage, vision check V6 (b:model): 1 calls, 1 requests, 1,500 input / 90 output tokens, 2.5s"
	assert vision_line in caplog.text
	assert "LLM usage in all: 7 requests, 1,500 input / 90 output tokens" in caplog.text


def test_a_run_without_llm_calls_has_an_empty_total(tmp_path: Path) -> None:
	run = start_run(WebComplySettings(scans_dir=tmp_path), [])
	end_run(run)
	saved = read_index(run.path)
	assert saved["llm_usage"] == []
	assert saved["llm_total"]["requests"] == 0

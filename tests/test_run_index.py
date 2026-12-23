import json
from datetime import UTC, datetime
from pathlib import Path

from webcomply.config import WebComplySettings
from webcomply.records import ScanRecord, ScanResult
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
	}

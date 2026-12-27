import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import typer
from pydantic_ai.models.test import TestModel
from typer.testing import CliRunner

from webcomply.cli import (
	TerminalPrompter,
	app,
	build_setup,
	find_prompter,
	probe_ai,
	scan_with_browser,
	show_important_notes,
)
from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.gate_llm import create_gate_agent
from webcomply.records import FirstLook, ScanRecord
from webcomply.vision_llm import create_vision_agent

runner = CliRunner()


def test_help_lists_commands() -> None:
	result = runner.invoke(app, ["--help"])
	assert result.exit_code == 0
	assert "scan" in result.output
	assert "batch" in result.output


@pytest.mark.browser
def test_scan_writes_folder_with_log(tmp_path: Path, site_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_TRAFFIC_WAIT_S", "0")
	result = runner.invoke(app, ["scan", f"{site_url}/ok.html", "--out", str(tmp_path), "--headless"])
	assert result.exit_code == 0
	scan_dirs = [path for path in tmp_path.iterdir() if path.name != "runs"]
	assert len(scan_dirs) == 1
	assert len(list((tmp_path / "runs").glob("*.json"))) == 1  # a single scan is a run too
	scan_log = (scan_dirs[0] / "scan.log").read_text(encoding="utf-8")
	assert f"started: {site_url}/ok.html" in scan_log
	assert "loaded: HTTP 200" in scan_log


def test_scan_rejects_bad_url(tmp_path: Path) -> None:
	result = runner.invoke(app, ["scan", "ftp://example.com", "--out", str(tmp_path)])
	assert result.exit_code == 1
	assert "Not scanned: only http and https are supported" in result.output
	assert "Usage:" not in result.output  # a calm message, not a command-line error
	assert list(tmp_path.iterdir()) == []


@pytest.mark.browser
def test_batch_skips_invalid_lines(tmp_path: Path, site_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_PAUSE_S", "0")
	monkeypatch.setenv("WEBCOMPLY_TRAFFIC_WAIT_S", "0")
	monkeypatch.setenv("WEBCOMPLY_HEADLESS", "true")
	url_file = tmp_path / "urls.txt"
	url_file.write_text(f"{site_url}/ok.html\nftp://bad.example\n{site_url}/missing.html\n", encoding="utf-8")
	out = tmp_path / "scans"
	result = runner.invoke(app, ["batch", str(url_file), "--out", str(out)])
	assert result.exit_code == 0
	scan_dirs = [path for path in out.iterdir() if path.name != "runs"]
	assert len(scan_dirs) == 2
	assert "REJECTED (not scanned): only http and https are supported" in result.output  # repeated at the end
	index_file = next((out / "runs").glob("*.json"))
	run = json.loads(index_file.read_text(encoding="utf-8"))
	assert [line["text"] for line in run["rejected"]] == ["ftp://bad.example"]


def test_batch_with_no_valid_urls_fails(tmp_path: Path) -> None:
	url_file = tmp_path / "urls.txt"
	url_file.write_text("# nothing here\n", encoding="utf-8")
	result = runner.invoke(app, ["batch", str(url_file)])
	assert result.exit_code == 1


def test_headless_flag_overrides_setting(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_HEADLESS", "false")
	assert build_setup(None, headless=True).settings.headless
	assert not build_setup(None).settings.headless


@pytest.mark.parametrize("timeout", ["0", "-5"])
def test_scan_rejects_bad_timeout(tmp_path: Path, timeout: str) -> None:
	result = runner.invoke(app, ["scan", "example.com", "--out", str(tmp_path), "--timeout", timeout])
	assert result.exit_code == 2
	assert "Invalid setting timeout_s" in result.output
	assert list(tmp_path.iterdir()) == []


def test_bad_setting_in_environment_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_TRAFFIC_WAIT_S", "soon")
	result = runner.invoke(app, ["scan", "example.com", "--out", str(tmp_path)])
	assert result.exit_code == 2
	assert "Invalid setting traffic_wait_s" in result.output


def test_changed_cookie_rules_stop_the_start(tmp_path: Path, site_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr("webcomply.cmp_rules.files", lambda package: tmp_path)  # a package without the rules
	result = runner.invoke(app, ["scan", f"{site_url}/ok.html", "--out", str(tmp_path), "--no-ai"])
	assert result.exit_code == 2
	assert "Cannot start: the autoconsent rules can't be read" in result.output
	assert not list(tmp_path.glob("*_*"))  # nothing was scanned


def test_missing_chromium_exits_with_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browsers"))
	result = runner.invoke(app, ["scan", "example.com", "--out", str(tmp_path / "scans"), "--headless"])
	assert result.exit_code == 1
	assert "playwright install chromium" in result.output


def test_important_note_for_redirected_site(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
	first_look = FirstLook(
		attempts=1,
		status=200,
		final_url="https://other.example/",
		redirect_chain=["https://example.com/", "https://other.example/"],
		redirected_to_site="other.example",
	)
	record = ScanRecord(
		scan_id="20261218T120000Z_example.com",
		url="https://example.com/",
		site_domain="example.com",
		scan_dir=tmp_path,
		started_at=datetime.now(UTC),
		first_look=first_look,
	)
	show_important_notes([record])
	output = capsys.readouterr().out
	assert "IMPORTANT (20261218T120000Z_example.com): site was redirected from https://example.com/" in output
	assert "NOT LOADED" not in output


def test_not_loaded_note_for_failed_site(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
	record = ScanRecord(
		scan_id="20261218T120000Z_example.com",
		url="https://example.com/",
		site_domain="example.com",
		scan_dir=tmp_path,
		started_at=datetime.now(UTC),
		first_look=FirstLook(attempts=2, error="domain not found (DNS)"),
	)
	show_important_notes([record])
	output = capsys.readouterr().out
	assert "NOT LOADED (20261218T120000Z_example.com): domain not found (DNS)" in output


def test_no_ai_flag_builds_no_agent(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_USE_AI", "true")
	assert build_setup(None).gate_agent is not None
	assert build_setup(None, no_ai=True).gate_agent is None


def test_unreachable_llm_stops_a_headless_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_USE_AI", "true")
	monkeypatch.setenv("WEBCOMPLY_GATE_MODEL", "anthropic:claude-haiku-5-5")  # no key here; requests are blocked
	result = runner.invoke(app, ["scan", "example.com", "--out", str(tmp_path), "--headless"])
	assert result.exit_code == 2
	assert "Gate LLM not reachable" in result.output
	assert "--no-ai" in result.output
	assert list(tmp_path.iterdir()) == []  # stopped before any site


def test_unreachable_llm_stops_when_no_one_can_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_USE_AI", "true")
	result = runner.invoke(app, ["scan", "example.com", "--out", str(tmp_path)])  # visible, but input is no terminal
	assert result.exit_code == 2


class FakeTerminal:
	def isatty(self) -> bool:
		return True


@pytest.mark.parametrize(("answer", "goes_on"), [(True, True), (False, False)])
async def test_user_chooses_to_go_on_without_ai(
	monkeypatch: pytest.MonkeyPatch, settings: WebComplySettings, answer: bool, goes_on: bool
) -> None:
	settings.headless = False
	setup = ScannerSetup(settings=settings, gate_agent=create_gate_agent("anthropic:claude-haiku-5-5"))
	monkeypatch.setattr("webcomply.cli.sys.stdin", FakeTerminal())
	monkeypatch.setattr("webcomply.cli.typer.confirm", lambda *args, **kwargs: answer)
	if goes_on:
		checked, _ = await probe_ai(setup)
		assert checked.gate_agent is None
	else:
		with pytest.raises(typer.Exit):
			await probe_ai(setup)


async def test_working_llm_keeps_the_agent(settings: WebComplySettings) -> None:
	setup = ScannerSetup(settings=settings, gate_agent=create_gate_agent(TestModel()))
	checked, startup_usage = await probe_ai(setup)
	assert checked.gate_agent is setup.gate_agent
	assert [(row.step, row.model, row.calls) for row in startup_usage] == [("startup check", "test:test", 1)]


def test_no_ai_flag_builds_no_vision_agent(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_USE_AI", "true")
	assert build_setup(None).vision_agent is not None
	assert build_setup(None, no_ai=True).vision_agent is None


async def test_unreachable_vision_model_stops_a_headless_run(
	settings: WebComplySettings, capsys: pytest.CaptureFixture[str]
) -> None:
	settings.headless = True
	settings.vision_model = "anthropic:claude-sonnet-5-5"  # not the gate's model, so it is pinged; requests are blocked
	vision_agent = create_vision_agent(settings.vision_model)
	setup = ScannerSetup(settings=settings, gate_agent=create_gate_agent(TestModel()), vision_agent=vision_agent)
	with pytest.raises(typer.Exit):
		await probe_ai(setup)
	assert "Vision LLM not reachable (anthropic:claude-sonnet-5-5)" in capsys.readouterr().err


async def test_vision_model_same_as_the_gate_is_not_pinged_twice(settings: WebComplySettings) -> None:
	settings.vision_model = settings.gate_model
	vision_agent = create_vision_agent("anthropic:claude-haiku-5-5")  # would fail if pinged: requests are blocked
	setup = ScannerSetup(settings=settings, gate_agent=create_gate_agent(TestModel()), vision_agent=vision_agent)
	checked, startup_usage = await probe_ai(setup)
	assert checked.vision_agent is vision_agent
	assert len(startup_usage) == 1


def test_captcha_option_overrides_setting(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_CAPTCHA_MODE", "skip")
	assert build_setup(None).settings.captcha_mode == "skip"
	assert build_setup(None, captcha="defer").settings.captcha_mode == "defer"


def test_bad_captcha_option_is_refused(tmp_path: Path) -> None:
	result = runner.invoke(app, ["scan", "example.com", "--out", str(tmp_path), "--captcha", "solve"])
	assert result.exit_code == 2


def test_no_one_to_ask_in_headless_mode(monkeypatch: pytest.MonkeyPatch, settings: WebComplySettings) -> None:
	monkeypatch.setattr("webcomply.cli.sys.stdin", FakeTerminal())
	assert find_prompter(ScannerSetup(settings=settings)) is None  # the test settings are headless
	settings.headless = False
	assert isinstance(find_prompter(ScannerSetup(settings=settings)), TerminalPrompter)


def test_no_one_to_ask_without_a_terminal(settings: WebComplySettings) -> None:
	settings.headless = False
	assert find_prompter(ScannerSetup(settings=settings)) is None  # pytest's input is no terminal


@pytest.mark.parametrize(
	("typed", "solve_now"), [("yes\n", True), ("defer\n", False), ("\n", True), ("maybe\ndefer\n", False)]
)
async def test_terminal_prompter_asks(
	monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], typed: str, solve_now: bool
) -> None:
	monkeypatch.setattr("sys.stdin", io.StringIO(typed))  # the real typer.prompt reads these lines
	assert await TerminalPrompter().confirm_captcha_round(2) is solve_now
	output = capsys.readouterr().out
	assert output.startswith("2 sites need a captcha")
	if typed.startswith("maybe"):
		assert "is not one of" in output  # a wrong answer is asked again


@pytest.mark.browser
def test_batch_defers_captcha_sites(tmp_path: Path, site_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("WEBCOMPLY_PAUSE_S", "0")
	monkeypatch.setenv("WEBCOMPLY_TRAFFIC_WAIT_S", "0")
	url_file = tmp_path / "urls.txt"
	url_file.write_text(f"{site_url}/challenge\n{site_url}/ok.html\n", encoding="utf-8")
	out = tmp_path / "scans"
	result = runner.invoke(app, ["batch", str(url_file), "--out", str(out), "--headless", "--captcha", "defer"])
	assert result.exit_code == 0
	pending = list(out.glob("pending_captcha_*.txt"))
	assert len(pending) == 1
	assert f"{site_url}/challenge" in pending[0].read_text(encoding="utf-8")


@pytest.mark.browser
async def test_run_index_holds_the_llm_usage_with_the_startup_check(
	site_url: str, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	started = []
	monkeypatch.setattr("webcomply.cli.start_traces", lambda: started.append(True))
	setup = ScannerSetup(settings=settings, gate_agent=create_gate_agent(TestModel()))
	await scan_with_browser([f"{site_url}/ok.html"], setup, [])
	assert started == [True]
	index_file = next((settings.scans_dir / "runs").glob("*.json"))
	run = json.loads(index_file.read_text(encoding="utf-8"))
	assert [(row["step"], row["model"], row["calls"]) for row in run["llm_usage"]] == [
		("startup check", "test:test", 1),
		("gate V5", "test:test", 1),
	]
	assert run["llm_total"]["requests"] == 2
	assert run["llm_total"]["input_tokens"] > 0


@pytest.mark.browser
async def test_traces_do_not_start_with_ai_off(
	site_url: str, settings: WebComplySettings, monkeypatch: pytest.MonkeyPatch
) -> None:
	started = []
	monkeypatch.setattr("webcomply.cli.start_traces", lambda: started.append(True))
	await scan_with_browser([f"{site_url}/ok.html"], ScannerSetup(settings=settings), [])
	assert started == []

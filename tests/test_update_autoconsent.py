import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from update_autoconsent import (
	KEPT_KEYS,
	LICENSE_FILE,
	LOCK_FILE,
	RULES_FILE,
	TARGET_DIR,
	UpdateError,
	fetch_release,
	install_release,
	main,
	show_release,
)

FULL_RULE = {
	"name": "zeta-cmp",
	"vendorUrl": "https://example.com/",
	"prehideSelectors": ["#zeta"],
	"detectCmp": [{"exists": "#zeta"}],
	"detectPopup": [{"visible": "#zeta"}],
	"optIn": [{"waitForThenClick": "#zeta .accept"}],
	"optOut": [{"waitForThenClick": "#zeta .reject"}],
	"test": [{"eval": "EVAL_ZETA_TEST"}],
}
FRAME_RULE = {
	"name": "alpha-cmp",
	"runContext": {"frame": True, "main": False},
	"detectCmp": [{"exists": "#alpha"}],
	"detectPopup": [{"visible": "#alpha"}],
	"optOut": [{"hide": "#alpha"}],
}
OLD_DATE = "2026-10-01T12:00:00+00:00"


def git(folder: Path, *args: str, date: str = OLD_DATE) -> None:
	environment = os.environ | {"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date}
	command = ["git", "-C", str(folder), "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args]
	subprocess.run(command, check=True, capture_output=True, env=environment)


def make_repo(folder: Path, date: str = OLD_DATE) -> str:
	"""A tiny autoconsent look-alike with one tag; returns its file://
	address."""
	(folder / "rules" / "autoconsent").mkdir(parents=True)
	(folder / "rules" / "generated").mkdir(parents=True)
	(folder / "rules" / "autoconsent" / "zeta.json").write_text(json.dumps(FULL_RULE))
	(folder / "rules" / "generated" / "auto_DE_alpha.json").write_text(json.dumps(FRAME_RULE))
	(folder / "rules" / "build.ts").write_text("not a rule")
	(folder / LICENSE_FILE).write_text("Mozilla Public License Version 2.0\n")
	git(folder, "init", "--quiet")
	git(folder, "add", ".")
	git(folder, "commit", "--quiet", "-m", "release", date=date)
	git(folder, "tag", "v1.0.0")
	return folder.as_uri()


@pytest.fixture
def repo_url(tmp_path: Path) -> str:
	return make_repo(tmp_path / "upstream")


def write_lock(target: Path, commit: str, sha256: str) -> None:
	target.mkdir(parents=True, exist_ok=True)
	lock = {"version": "v1.0.0", "commit": commit, "sha256": sha256}
	(target / LOCK_FILE).write_text(json.dumps(lock))


def test_fetch_keeps_only_the_detection_parts(repo_url: str) -> None:
	release = fetch_release("v1.0.0", repo_url)
	rules = json.loads(release.rules)
	assert [rule["name"] for rule in rules] == ["alpha-cmp", "zeta-cmp"]
	assert rules[0]["runContext"] == {"frame": True, "main": False}
	for rule in rules:
		assert set(rule) <= set(KEPT_KEYS)
	assert b"waitForThenClick" not in release.rules
	assert b"prehide" not in release.rules
	assert release.rule_count == 2
	assert release.sha256 == hashlib.sha256(release.rules).hexdigest()
	assert len(release.commit) == 40
	assert release.license.startswith(b"Mozilla Public License")


def test_same_tag_gives_the_same_bytes(repo_url: str) -> None:
	first = fetch_release("v1.0.0", repo_url)
	second = fetch_release("v1.0.0", repo_url)
	assert first.rules == second.rules
	assert first.sha256 == second.sha256


def test_unknown_tag_is_an_update_error(repo_url: str) -> None:
	with pytest.raises(UpdateError, match="git clone failed"):
		fetch_release("v9.9.9", repo_url)


def test_show_release_prints_the_lock_values(repo_url: str, capsys: pytest.CaptureFixture[str]) -> None:
	release = fetch_release("v1.0.0", repo_url)
	show_release(release, datetime(2026, 12, 23, tzinfo=UTC))
	output = capsys.readouterr().out
	assert release.commit in output
	assert release.sha256 in output
	assert '"version": "v1.0.0"' in output
	assert "WARNING" not in output


def test_show_release_warns_about_a_young_release(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	repo_url = make_repo(tmp_path / "upstream", date="2026-12-20T12:00:00+00:00")
	release = fetch_release("v1.0.0", repo_url)
	show_release(release, datetime(2026, 12, 23, tzinfo=UTC))
	assert "WARNING: this release is only 2 days old" in capsys.readouterr().out


def test_install_writes_rules_and_license_when_approved(repo_url: str, tmp_path: Path) -> None:
	target = tmp_path / "target"
	approved = fetch_release("v1.0.0", repo_url)
	write_lock(target, approved.commit, approved.sha256)
	install_release(target, repo_url)
	assert (target / RULES_FILE).read_bytes() == approved.rules
	assert (target / LICENSE_FILE).read_bytes() == approved.license


@pytest.mark.parametrize("wrong", ["commit", "sha256"])
def test_install_refuses_a_mismatch_and_writes_nothing(repo_url: str, tmp_path: Path, wrong: str) -> None:
	approved = fetch_release("v1.0.0", repo_url)
	values = {"commit": approved.commit, "sha256": approved.sha256}
	values[wrong] = "0" * len(values[wrong])
	target = tmp_path / "target"
	write_lock(target, values["commit"], values["sha256"])
	with pytest.raises(UpdateError, match="refused v1.0.0, nothing written"):
		install_release(target, repo_url)
	assert not (target / RULES_FILE).exists()
	assert not (target / LICENSE_FILE).exists()


def test_moved_tag_is_refused(repo_url: str, tmp_path: Path) -> None:
	upstream = tmp_path / "upstream"
	approved = fetch_release("v1.0.0", repo_url)
	(upstream / "rules" / "autoconsent" / "zeta.json").write_text(json.dumps(FULL_RULE | {"name": "changed"}))
	git(upstream, "commit", "--quiet", "-am", "sneaky")
	git(upstream, "tag", "--force", "v1.0.0")
	target = tmp_path / "target"
	write_lock(target, approved.commit, approved.sha256)
	with pytest.raises(UpdateError, match="commit is .*; SHA-256 is"):
		install_release(target, repo_url)


def test_main_reports_a_refusal_with_exit_code_1(
	monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
	def refuse(target_dir: Path) -> None:
		raise UpdateError("refused v1.0.0, nothing written: SHA-256 is x, approved y")

	monkeypatch.setattr("update_autoconsent.install_release", refuse)
	assert main([]) == 1
	assert "ERROR: refused v1.0.0" in capsys.readouterr().err


def test_shipped_rules_match_the_approved_lock() -> None:
	lock = json.loads((TARGET_DIR / LOCK_FILE).read_text())
	rules = (TARGET_DIR / RULES_FILE).read_bytes()
	assert hashlib.sha256(rules).hexdigest() == lock["sha256"]
	for rule in json.loads(rules):
		assert set(rule) <= set(KEPT_KEYS)
	assert (TARGET_DIR / LICENSE_FILE).read_text().startswith("Mozilla Public License")

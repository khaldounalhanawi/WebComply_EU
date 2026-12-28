import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

REPO_URL = "https://github.com/duckduckgo/autoconsent.git"
RULE_FOLDERS = ("rules/autoconsent", "rules/generated")
KEPT_KEYS = ("name", "detectCmp", "detectPopup", "runContext")
MIN_AGE_DAYS = 21
TARGET_DIR = Path(__file__).resolve().parent.parent / "src" / "webcomply" / "rules" / "autoconsent"
RULES_FILE = "rules.json"
LICENSE_FILE = "LICENSE"
LOCK_FILE = "lock.json"


class UpdateError(Exception):
	"""The update was refused or could not run; the message says
	why."""


@dataclass
class Release:
	tag: str
	commit: str
	committed_at: datetime
	rule_count: int
	rules: bytes
	sha256: str
	license: bytes


def run_git(*args: str) -> str:
	"""Run one git command without prompts or hooks and return its
	output."""
	environment = os.environ | {"GIT_TERMINAL_PROMPT": "0"}
	command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "advice.detachedHead=false", *args]
	try:
		finished = subprocess.run(command, capture_output=True, text=True, check=True, env=environment)
	except subprocess.CalledProcessError as error:
		raise UpdateError(f"git {args[0]} failed: {error.stderr.strip()}") from error
	return finished.stdout.strip()


def cut_rules(folder: Path) -> tuple[bytes, int]:
	"""Keep only the detection parts of every rule, sorted by name, so
	the same tag always gives the same bytes."""
	rules = []
	for rule_folder in RULE_FOLDERS:
		rule_files = sorted((folder / rule_folder).glob("*.json"))
		for rule_file in rule_files:
			rule = json.loads(rule_file.read_text(encoding="utf-8"))
			kept = {key: rule[key] for key in KEPT_KEYS if key in rule}
			rules.append(kept)
	rules.sort(key=lambda rule: rule["name"])
	text = json.dumps(rules, indent=1, sort_keys=True, ensure_ascii=False)
	return (text + "\n").encode("utf-8"), len(rules)


def fetch_release(tag: str, repo_url: str = REPO_URL) -> Release:
	"""Clone the tag into a temporary folder, cut its rules and hash
	them. The folder is deleted afterwards."""
	with tempfile.TemporaryDirectory() as temp:
		folder = Path(temp) / "autoconsent"
		run_git("clone", "--quiet", "--depth", "1", "--branch", tag, repo_url, str(folder))
		commit = run_git("-C", str(folder), "rev-parse", "HEAD")
		committed_text = run_git("-C", str(folder), "log", "-1", "--format=%cI")
		rules, rule_count = cut_rules(folder)
		license_text = (folder / LICENSE_FILE).read_bytes()
	return Release(
		tag=tag,
		commit=commit,
		committed_at=datetime.fromisoformat(committed_text),
		rule_count=rule_count,
		rules=rules,
		sha256=hashlib.sha256(rules).hexdigest(),
		license=license_text,
	)


def show_release(release: Release, now: datetime) -> None:
	"""Print what a maintainer needs to decide, and the lock values to
	copy if they approve."""
	age_days = (now - release.committed_at).days
	print(f"autoconsent {release.tag}")
	print(f"  committed: {release.committed_at.isoformat()} ({age_days} days ago)")
	print(f"  commit:    {release.commit}")
	print(f"  rules:     {release.rule_count}")
	print(f"  SHA-256:   {release.sha256} (of the cut {RULES_FILE})")
	if age_days < MIN_AGE_DAYS:
		print(f"WARNING: this release is only {age_days} days old; pick one out for {MIN_AGE_DAYS}+ days.")
	lock = {"version": release.tag, "commit": release.commit, "sha256": release.sha256}
	print(f"\nTo approve it, put this in {LOCK_FILE}, then run the script without --check:")
	print(json.dumps(lock, indent="\t"))


def find_mismatches(release: Release, lock: dict[str, str]) -> list[str]:
	"""Where a fetched release differs from the approved lock values
	(commit, SHA-256); empty if it matches."""
	mismatches = []
	if release.commit != lock["commit"]:
		mismatches.append(f"commit is {release.commit}, approved {lock['commit']}")
	if release.sha256 != lock["sha256"]:
		mismatches.append(f"SHA-256 is {release.sha256}, approved {lock['sha256']}")
	return mismatches


def install_release(target_dir: Path, repo_url: str = REPO_URL) -> Release:
	"""Fetch the version named in the lock file and write it, only if
	the commit and hash match the approved ones."""
	lock = json.loads((target_dir / LOCK_FILE).read_text(encoding="utf-8"))
	release = fetch_release(lock["version"], repo_url)
	mismatches = find_mismatches(release, lock)
	if mismatches:
		raise UpdateError(f"refused {lock['version']}, nothing written: " + "; ".join(mismatches))
	(target_dir / RULES_FILE).write_bytes(release.rules)
	(target_dir / LICENSE_FILE).write_bytes(release.license)
	return release


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(
		description="Update the pinned autoconsent cookie rules (detection parts only; nothing downloaded is run).",
		epilog=f"Approve a release by copying the values --check prints into {TARGET_DIR / LOCK_FILE}.",
	)
	parser.add_argument("--check", metavar="TAG", help="show a release's commit, rule count and hash; change nothing")
	args = parser.parse_args(argv)

	try:
		if args.check:
			release = fetch_release(args.check)
			now = datetime.now(UTC)
			show_release(release, now)
			return 0
		release = install_release(TARGET_DIR)
	except UpdateError as error:
		print(f"ERROR: {error}", file=sys.stderr)
		return 1
	print(f"Installed autoconsent {release.tag}: {release.rule_count} rules, SHA-256 {release.sha256}")
	return 0


if __name__ == "__main__":
	sys.exit(main())

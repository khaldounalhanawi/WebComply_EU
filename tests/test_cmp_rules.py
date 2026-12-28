import shutil
from pathlib import Path

import pytest

from webcomply import cmp_rules
from webcomply.cmp_rules import CmpRulesError, load_cmp_rules

SHIPPED = Path(cmp_rules.__file__).parent / "rules" / "autoconsent"


@pytest.fixture
def package_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
	"""A copy of the shipped rules folder that `load_cmp_rules` reads
	instead of the package's."""
	folder = tmp_path / "rules" / "autoconsent"
	shutil.copytree(SHIPPED, folder)
	monkeypatch.setattr(cmp_rules, "files", lambda package: tmp_path)
	return folder


def test_shipped_rules_load() -> None:
	rules = load_cmp_rules()
	assert rules.version == "v18.9.0"
	assert rules.commit == "d6cf4b99c96c5209cf5a9f228209fc9612b05e8c"
	assert rules.label == "autoconsent v18.9.0"
	assert len(rules.page_rules) > 1000
	assert len(rules.frame_rules) >= 10  # most rules run only in the page
	assert all(rule.get("runContext", {}).get("frame") for rule in rules.frame_rules)
	assert all(rule.get("runContext", {}).get("main", True) for rule in rules.page_rules)


def test_rules_for_a_site_come_first() -> None:
	rules = load_cmp_rules().page_rules
	has_pattern = [bool(rule.get("runContext", {}).get("urlPattern")) for rule in rules]
	first_general = has_pattern.index(False)
	assert any(has_pattern[:first_general])
	assert not any(has_pattern[first_general:])


def test_changed_rules_are_refused(package_copy: Path) -> None:
	rules_file = package_copy / "rules.json"
	rules_file.write_bytes(rules_file.read_bytes().replace(b"cookieacceptbar", b"cookieacceptbaz"))
	with pytest.raises(CmpRulesError, match="the autoconsent rules were changed: rules.json has SHA-256"):
		load_cmp_rules()


def test_missing_rules_are_refused(package_copy: Path) -> None:
	(package_copy / "rules.json").unlink()
	with pytest.raises(CmpRulesError, match="can't be read"):
		load_cmp_rules()

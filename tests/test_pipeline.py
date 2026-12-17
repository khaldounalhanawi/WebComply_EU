from pathlib import Path

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.pipeline import create_scan_record, scan, scan_batch


def make_setup(scans_dir: Path) -> ScannerSetup:
	return ScannerSetup(settings=WebComplySettings(scans_dir=scans_dir, batch_pause_s=0))


def test_create_scan_record(tmp_path: Path) -> None:
	record = create_scan_record("https://shop.example.co.uk/", tmp_path)
	assert record.scan_id.endswith("Z_shop.example.co.uk")
	assert record.site_domain == "example.co.uk"
	assert record.scan_dir == tmp_path / record.scan_id
	assert record.scan_dir.is_dir()


def test_create_scan_record_same_second_gets_new_folder(tmp_path: Path) -> None:
	first = create_scan_record("https://example.com/", tmp_path)
	(tmp_path / f"{first.scan_id}-2").mkdir()  # also taken
	second = create_scan_record("https://example.com/", tmp_path)
	assert second.scan_dir != first.scan_dir
	assert second.scan_dir.is_dir()


async def test_scan_returns_record(tmp_path: Path) -> None:
	record = await scan("https://example.com/", make_setup(tmp_path))
	assert record.url == "https://example.com/"
	assert record.scan_dir.parent == tmp_path


async def test_scan_batch_scans_each_url(tmp_path: Path) -> None:
	records = await scan_batch(["https://example.com/", "https://example.de/"], make_setup(tmp_path))
	assert [r.site_domain for r in records] == ["example.com", "example.de"]

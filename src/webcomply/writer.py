import hashlib
import logging
from pathlib import Path

from playwright.async_api import Error as PlaywrightError

from webcomply.network_recorder import NetworkRecorder
from webcomply.records import FirstLook, ScanRecord

log = logging.getLogger(__name__)

RECORD_FILE = "scan_record.json"
# `.txt`: a double-click opens the page code as text instead of running the site's scripts again.
HTML_FILE = "first_look.html.txt"
SCREENSHOT_FILE = "screenshots/01_first_look.png"
# `.download`: a saved file is never run or opened by a double-click.
DOWNLOAD_ENDING = ".download"


def write_page_files(first_look: FirstLook, scan_dir: Path) -> None:
	"""Write the first look's page code and screenshot into the scan folder and note their paths."""
	if first_look.html is not None:
		(scan_dir / HTML_FILE).write_text(first_look.html, encoding="utf-8")
		first_look.html_file = HTML_FILE
	if first_look.screenshot is not None:
		screenshot_path = scan_dir / SCREENSHOT_FILE
		screenshot_path.parent.mkdir(exist_ok=True)
		screenshot_path.write_bytes(first_look.screenshot)
		first_look.screenshot_file = SCREENSHOT_FILE


async def save_downloads(recorder: NetworkRecorder, scan_dir: Path) -> None:
	"""Save every kept download into `downloads/` with its size and SHA-256. Call before the session closes."""
	for number, (download, entry) in enumerate(recorder.kept_downloads, start=1):
		name = Path(entry.file_name).name or "file"  # never a path: the site chooses this name
		relative = f"downloads/{number:02d}_{name}{DOWNLOAD_ENDING}"
		path = scan_dir / relative
		path.parent.mkdir(exist_ok=True)
		try:
			await download.save_as(path)
		except PlaywrightError as error:
			log.warning("download %s could not be saved: %s", entry.file_name, error.message)
			continue
		with path.open("rb") as file:
			digest = hashlib.file_digest(file, "sha256")
		entry.file = relative
		entry.size = path.stat().st_size
		entry.sha256 = digest.hexdigest()
		log.info("saved download %s (%d bytes, sha256 %s)", relative, entry.size, entry.sha256)


def write_record(record: ScanRecord) -> Path:
	"""Write the whole record as `scan_record.json`, for every scan, also one whose page could not be opened."""
	path = record.scan_dir / RECORD_FILE
	path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
	return path

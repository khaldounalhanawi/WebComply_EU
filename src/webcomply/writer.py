import hashlib
import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from playwright.async_api import Error as PlaywrightError

from webcomply.network_recorder import NetworkRecorder
from webcomply.records import FirstLook, ScanRecord, ScanResult

log = logging.getLogger(__name__)

RECORD_FILE = "scan_record.json"
RESULT_FILE = "result.json"  # the verdict: next to the sealed files, not sealed itself
PENDING_CAPTCHA_FILE = "pending_captcha_{time}.txt"  # in the scans folder; one per run, so no run overwrites another
# `.download`: a saved file is never run or opened by a double-click.
DOWNLOAD_ENDING = ".download"
# A download's name comes from the site: anything but these characters becomes `_`, so the name can't break a
# `SHA256SUMS` line (newline, backslash) or play tricks in a file browser.
UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")


class PageFiles(NamedTuple):
	"""Where one look at the page is written in the scan folder, so no
	look overwrites another."""

	html: str  # `.txt`: a double-click opens the page code as text instead of running the site's scripts again
	screenshot: str
	har_prefix: str  # network recordings: `network/<prefix>attempt-N.har`


FIRST_LOOK_FILES = PageFiles("first_look.html.txt", "screenshots/01_first_look.png", "")
# Node 3: the captcha site loaded again in a fresh context, at the end of the batch.
CAPTCHA_RELOAD_FILES = PageFiles("captcha_reload.html.txt", "screenshots/02_captcha_reload.png", "captcha-")
# Node 3: the page after the human step, in the same context as the reload (so in the same HAR).
AFTER_CAPTCHA_FILES = PageFiles("after_captcha.html.txt", "screenshots/03_after_captcha.png", "captcha-")
# Node 5: the screen when the banner detector found a banner.
BANNER_SCREENSHOT = "screenshots/04_banner.png"
VISION_SCREENSHOT = "screenshots/05_vision.png"  # the screen sent to the vision check (node 7)
BANNER_HTML_FILE = "banner.html.txt"  # the banner's page code (node 10a)
BEFORE_CLICK_SCREENSHOT = "screenshots/06_before_click.png"  # node 11a, right before the reject click
AFTER_CLICK_SCREENSHOT = "screenshots/07_after_click.png"  # node 8b, once the banner closed or the wait ended
AFTER_REJECT_SCREENSHOT = "screenshots/08_after_reject.png"  # node 8c, 5 s after the reject click
AFTER_RELOAD_SCREENSHOT = "screenshots/09_after_reload.png"  # node 8c, 5 s after the reloaded document arrived
SETTINGS_HAR_PREFIX = "settings-"  # node 8d: the settings layer's own context, `network/settings-attempt-N.har`
SETTINGS_LAYER_SCREENSHOT = "screenshots/10_settings_layer.png"  # node 8d, with the settings layer open
AFTER_SAVE_SCREENSHOT = "screenshots/11_after_save.png"  # node 8d-3, 5 s after "Save" in the settings layer
SAVE_NOT_CLICKED_SCREENSHOT = "screenshots/11_save_not_clicked.png"  # node 8d-3: what covered "Save"
# Node 5: the accessibility tree of each frame at the end of the banner search; place is `page` or `frame`.
ACCESSIBILITY_FILE = "accessibility/{number:02d}_{place}.yaml"


def write_page_files(first_look: FirstLook, scan_dir: Path, files: PageFiles = FIRST_LOOK_FILES) -> None:
	"""Write a look's page code and screenshot into the scan folder
	under `files` and note their paths."""
	if first_look.html is not None:
		(scan_dir / files.html).write_text(first_look.html, encoding="utf-8")
		first_look.html_file = files.html
	first_look.screenshot_file = write_screenshot(first_look.screenshot, scan_dir, files.screenshot)


def write_text_file(text: str, scan_dir: Path, relative: str) -> str:
	"""Write a text file into the scan folder, creating its folder;
	returns its path inside the scan folder."""
	path = scan_dir / relative
	path.parent.mkdir(exist_ok=True)
	path.write_text(text, encoding="utf-8")
	return relative


def write_screenshot(screenshot: bytes | None, scan_dir: Path, relative: str) -> str | None:
	"""Write a PNG into the scan folder; returns its path inside the
	folder, or None when there is no screenshot."""
	if screenshot is None:
		return None
	path = scan_dir / relative
	path.parent.mkdir(exist_ok=True)
	path.write_bytes(screenshot)
	return relative


async def save_downloads(recorder: NetworkRecorder, scan_dir: Path, prefix: str = "") -> None:
	"""Save every kept download into `downloads/` with its size and
	SHA-256. Call before the session closes. `prefix` keeps the files
	of a later load of the same site apart
	(`PageFiles.har_prefix`)."""
	for number, (download, entry) in enumerate(recorder.kept_downloads, start=1):
		base_name = Path(entry.file_name).name or "file"  # never a path: the site chooses this name
		name = UNSAFE_NAME_CHARS.sub("_", base_name)
		relative = f"downloads/{prefix}{number:02d}_{name}{DOWNLOAD_ENDING}"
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
	"""Write the whole record as `scan_record.json`."""
	path = record.scan_dir / RECORD_FILE
	path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
	return path


def write_result(result: ScanResult, scan_dir: Path) -> Path:
	"""Write the verdict as `result.json`, outside the sealed
	evidence."""
	path = scan_dir / RESULT_FILE
	path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
	return path


def write_pending_file(urls: list[str], scans_dir: Path) -> Path:
	"""Write the deferred captcha sites, one URL per line, as a list
	that `webcomply batch` reads again."""
	started_at = datetime.now(UTC)
	lines = [f"{url}\n" for url in urls]
	path = scans_dir / PENDING_CAPTCHA_FILE.format(time=f"{started_at:%Y%m%dT%H%M%SZ}")
	header = f"# Captcha sites deferred on {started_at:%Y-%m-%d %H:%M} UTC. Scan them again: webcomply batch {path}\n"
	scans_dir.mkdir(parents=True, exist_ok=True)
	path.write_text(header + "".join(lines), encoding="utf-8")
	return path


def delete_scan_folder(scan_dir: Path, scans_dir: Path) -> None:
	"""Delete one scan's folder (the person aborted the site). Only a
	folder directly inside `scans_dir` is touched."""
	if scan_dir.resolve().parent != scans_dir.resolve():
		raise ValueError(f"not a scan folder of this run: {scan_dir}")
	shutil.rmtree(scan_dir)

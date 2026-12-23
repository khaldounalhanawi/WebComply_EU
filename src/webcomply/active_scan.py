from contextvars import ContextVar
from pathlib import Path

LOG_FILE = "scan.log"  # in each scan folder; not sealed, it is still written to after the seal

# Folder of the scan that is running right now (None outside a scan).
# The pipeline sets it for the length of one scan; ScanLogHandler reads it to pick the right scan.log.
# A ContextVar, not a global, so scans running at the same time (API, later) each see their own folder.
current_scan_dir: ContextVar[Path | None] = ContextVar("current_scan_dir", default=None)

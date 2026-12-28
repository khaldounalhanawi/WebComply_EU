import logging

from rich.logging import RichHandler

from webcomply.active_scan import LOG_FILE, current_scan_dir


class ScanLogHandler(logging.Handler):
	"""Append every log record to `scan.log` in the folder of the
	running scan; ignore records outside a scan."""

	def emit(self, record: logging.LogRecord) -> None:
		scan_dir = current_scan_dir.get()
		if scan_dir is None:
			return
		try:
			with (scan_dir / LOG_FILE).open("a", encoding="utf-8") as log_file:
				log_file.write(self.format(record) + "\n")
		except Exception:
			self.handleError(record)


def setup_logging(verbose: bool = False) -> None:
	"""Console via rich (INFO, or DEBUG with `verbose`) and a DEBUG
	`scan.log` in each scan folder. Only our own `webcomply.*` loggers
	go down to DEBUG; libraries log only warnings and errors."""
	console = RichHandler(show_path=False, rich_tracebacks=True)
	console.setFormatter(logging.Formatter("%(message)s"))
	console.setLevel(logging.DEBUG if verbose else logging.INFO)
	scan_file = ScanLogHandler(logging.DEBUG)
	scan_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s"))
	root = logging.getLogger()
	own_handlers = [h for h in root.handlers if isinstance(h, RichHandler | ScanLogHandler)]
	for old in own_handlers:
		root.removeHandler(old)
	root.addHandler(console)
	root.addHandler(scan_file)
	root.setLevel(logging.WARNING)
	logging.getLogger("webcomply").setLevel(logging.DEBUG)

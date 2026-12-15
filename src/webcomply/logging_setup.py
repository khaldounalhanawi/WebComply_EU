import logging

from rich.logging import RichHandler


def setup_logging(verbose: bool = False) -> None:
	"""Send log records to the console via rich: INFO by default, DEBUG with `verbose`."""
	level = logging.DEBUG if verbose else logging.INFO
	handler = RichHandler(show_path=False, rich_tracebacks=True)
	handler.setFormatter(logging.Formatter("%(message)s"))
	root = logging.getLogger()
	rich_handlers = [h for h in root.handlers if isinstance(h, RichHandler)]
	for old in rich_handlers:
		root.removeHandler(old)  # calling twice must not print every line twice
	root.addHandler(handler)
	root.setLevel(level)

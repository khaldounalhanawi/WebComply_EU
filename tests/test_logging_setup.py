import logging

from webcomply.active_scan import LOG_FILE, current_scan_dir
from webcomply.logging_setup import setup_logging


def test_scan_log_keeps_own_debug_but_only_library_warnings(tmp_path, monkeypatch):
	root = logging.getLogger()
	own = logging.getLogger("webcomply")
	monkeypatch.setattr(root, "handlers", list(root.handlers))
	root_level = root.level
	own_level = own.level
	setup_logging()
	token = current_scan_dir.set(tmp_path)
	try:
		logging.getLogger("webcomply.gate").debug("own debug line")
		logging.getLogger("anthropic._base_client").debug("Request options: {huge body}")
		logging.getLogger("httpcore.http11").debug("send_request_body.started")
		logging.getLogger("httpx").warning("library warning")
	finally:
		current_scan_dir.reset(token)
		root.setLevel(root_level)
		own.setLevel(own_level)
	scan_log = (tmp_path / LOG_FILE).read_text(encoding="utf-8")
	assert "own debug line" in scan_log
	assert "library warning" in scan_log
	assert "huge body" not in scan_log
	assert "send_request_body" not in scan_log
